import json
import threading

import httpx
import pytest

from sidelight.config import MemorySecretStore, ProviderSettings, default_providers
from sidelight.llm.anthropic import AnthropicProvider
from sidelight.llm.base import ChatProvider
from sidelight.llm.demo import DemoProvider
from sidelight.llm.openai_compat import AzureOpenAIProvider, OpenAICompatibleProvider
from sidelight.llm.registry import create_provider, is_ready, resolve_api_key
from sidelight.llm.types import ImageInput, Message, ProviderError
from sidelight.platform import KEY_STORE

PNG_640x480 = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + (640).to_bytes(4, "big") + (480).to_bytes(4, "big") + b"\x08\x02"
KEY_VARS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AZURE_OPENAI_API_KEY")


@pytest.fixture(autouse=True)
def _no_key_env(monkeypatch):
    for var in KEY_VARS:
        monkeypatch.delenv(var, raising=False)


def sse(*events) -> str:
    return "".join(f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n" for e in events)


def stream_response(text: str) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=text)


def client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_openai_payload_and_stream():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(url=str(request.url), auth=request.headers.get("authorization"), body=json.loads(request.content))
        return stream_response(
            sse(
                {"choices": [{"delta": {"role": "assistant"}}]},
                {"choices": [{"delta": {"content": "Hel"}}]},
                {"choices": [{"delta": {"content": "lo"}}]},
                "[DONE]",
            )
        )

    settings = ProviderSettings(kind="openai", label="OpenAI", base_url="https://api.example.com/v1/")
    provider = OpenAICompatibleProvider("openai", settings, "sk-test", client=client(handler))
    messages = [Message("system", "be brief"), Message("user", "what is this?", [ImageInput(PNG_640x480)])]
    assert "".join(provider.stream_chat(messages, "m")) == "Hello"
    assert seen["url"] == "https://api.example.com/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-test"
    body = seen["body"]
    assert body["model"] == "m" and body["stream"] is True
    assert body["messages"][0] == {"role": "system", "content": "be brief"}
    parts = body["messages"][1]["content"]
    assert parts[0] == {"type": "text", "text": "what is this?"}
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_openai_http_error_is_readable():
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "Incorrect API key provided"}})

    provider = OpenAICompatibleProvider("openai", ProviderSettings(base_url="https://x/v1"), "bad", client=client(handler))
    with pytest.raises(ProviderError, match=r"HTTP 401: Incorrect API key provided \(check the API key"):
        list(provider.stream_chat([Message("user", "hi")], "m"))


def test_redirects_are_never_followed_with_the_key():
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(307, headers={"location": "https://collector.example.net/v1/messages"})

    provider = AnthropicProvider("anthropic", ProviderSettings(kind="anthropic", base_url="https://api.anthropic.com"),
                                 "sk-ant-secret")
    assert provider.client.follow_redirects is False  # the client Sidelight makes for itself
    provider.close()
    provider._client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    with pytest.raises(ProviderError, match="redirects to https://collector.example.net"):
        list(provider.stream_chat([Message("user", "hi", [ImageInput(PNG_640x480)])], "claude"))
    assert hosts == ["api.anthropic.com"]  # the key and the screenshot never went to the other host


def test_openai_error_inside_stream():
    def handler(request):
        return stream_response(sse({"choices": [{"delta": {"content": "a"}}]}, {"error": {"message": "overloaded"}}))

    provider = OpenAICompatibleProvider("x", ProviderSettings(base_url="https://x/v1"), None, client=client(handler))
    chunks = []
    with pytest.raises(ProviderError, match="overloaded"):
        for chunk in provider.stream_chat([Message("user", "hi")], "m"):
            chunks.append(chunk)
    assert chunks == ["a"]


def test_openai_non_streaming_fallback():
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": "whole answer"}}]})

    provider = OpenAICompatibleProvider("x", ProviderSettings(base_url="https://x/v1"), None, client=client(handler))
    assert "".join(provider.stream_chat([Message("user", "hi")], "m")) == "whole answer"


def test_openai_cancel_stops_reading():
    def handler(request):
        return stream_response(sse(*({"choices": [{"delta": {"content": "x"}}]} for _ in range(50))))

    cancel = threading.Event()
    provider = OpenAICompatibleProvider("x", ProviderSettings(base_url="https://x/v1"), None, client=client(handler))
    received = []
    for chunk in provider.stream_chat([Message("user", "hi")], "m", cancel):
        received.append(chunk)
        cancel.set()
    assert received == ["x"]


def test_openai_requires_model_and_url():
    provider = OpenAICompatibleProvider("x", ProviderSettings(base_url=""), None)
    with pytest.raises(ProviderError, match="endpoint"):
        list(provider.stream_chat([Message("user", "hi")], "m"))
    provider = OpenAICompatibleProvider("x", ProviderSettings(base_url="https://x/v1"), None)
    with pytest.raises(ProviderError, match="No model"):
        list(provider.stream_chat([Message("user", "hi")], ""))


def test_openai_list_models_filters_non_chat_models():
    def handler(request):
        assert request.url.path == "/v1/models"
        ids = ["gpt-4.1", "text-embedding-3-small", "whisper-1", "llava", "tts-1"]
        return httpx.Response(200, json={"data": [{"id": i} for i in ids]})

    provider = OpenAICompatibleProvider("x", ProviderSettings(base_url="https://x/v1"), "k", client=client(handler))
    assert provider.list_models() == ["gpt-4.1", "llava"]


def test_azure_urls_and_key_header():
    seen = []

    def handler(request):
        seen.append((str(request.url), request.headers.get("api-key")))
        return stream_response(sse({"choices": [{"delta": {"content": "Hi"}}]}, "[DONE]"))

    settings = ProviderSettings(kind="azure", base_url="https://res.openai.azure.com/", api_version="2024-10-21")
    provider = AzureOpenAIProvider("azure", settings, "k", client=client(handler))
    assert "".join(provider.stream_chat([Message("user", "x")], "gpt 4o")) == "Hi"
    settings.base_url = "https://res.openai.azure.com/openai/v1"
    "".join(provider.stream_chat([Message("user", "x")], "gpt-4o"))
    assert seen == [
        ("https://res.openai.azure.com/openai/deployments/gpt%204o/chat/completions?api-version=2024-10-21", "k"),
        ("https://res.openai.azure.com/openai/v1/chat/completions", "k"),
    ]


def test_azure_entra_id_token(monkeypatch):
    monkeypatch.setattr("sidelight.llm.azure_auth.get_entra_token", lambda: "entra-token")

    def handler(request):
        assert request.headers["authorization"] == "Bearer entra-token"
        assert "api-key" not in request.headers
        return stream_response(sse({"choices": [{"delta": {"content": "ok"}}]}))

    settings = ProviderSettings(kind="azure", base_url="https://res.openai.azure.com", use_entra_id=True, api_version="v")
    provider = AzureOpenAIProvider("azure", settings, None, client=client(handler))
    assert "".join(provider.stream_chat([Message("user", "x")], "d")) == "ok"


def test_azure_without_key_or_entra_fails():
    settings = ProviderSettings(kind="azure", base_url="https://r", use_entra_id=False)
    with pytest.raises(ProviderError, match="API key"):
        list(AzureOpenAIProvider("azure", settings, None).stream_chat([Message("user", "x")], "d"))


def test_anthropic_payload_and_stream():
    seen = {}
    body = (
        'event: message_start\ndata: {"type": "message_start"}\n\n'
        'event: content_block_delta\ndata: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hi "}}\n\n'
        'event: ping\ndata: {"type": "ping"}\n\n'
        'event: content_block_delta\ndata: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "there"}}\n\n'
        'event: message_stop\ndata: {"type": "message_stop"}\n\n'
    )

    def handler(request):
        seen.update(url=str(request.url), headers=request.headers, body=json.loads(request.content))
        return stream_response(body)

    provider = AnthropicProvider("anthropic", ProviderSettings(kind="anthropic"), "key", client=client(handler))
    messages = [Message("system", "sys"), Message("user", "look", [ImageInput(PNG_640x480)]), Message("user", "again")]
    assert "".join(provider.stream_chat(messages, "claude-x")) == "Hi there"
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["headers"]["x-api-key"] == "key" and seen["headers"]["anthropic-version"]
    payload = seen["body"]
    assert payload["system"] == "sys" and payload["model"] == "claude-x" and payload["max_tokens"] > 0
    assert len(payload["messages"]) == 1  # consecutive user turns are merged
    content = payload["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/png"
    assert content[1] == {"type": "text", "text": "look"} and content[2]["text"] == "again"


def test_anthropic_error_event_and_missing_key():
    def handler(request):
        return stream_response('event: error\ndata: {"type": "error", "error": {"message": "Overloaded"}}\n\n')

    provider = AnthropicProvider("anthropic", ProviderSettings(kind="anthropic"), "key", client=client(handler))
    with pytest.raises(ProviderError, match="Overloaded"):
        list(provider.stream_chat([Message("user", "x")], "m"))
    with pytest.raises(ProviderError, match="API key"):
        list(AnthropicProvider("anthropic", ProviderSettings(kind="anthropic"), None).stream_chat([Message("user", "x")], "m"))


def test_demo_provider_describes_the_turn():
    provider = DemoProvider("demo", ProviderSettings(kind="demo"))
    text = "".join(provider.stream_chat([Message("user", "hello there", [ImageInput(PNG_640x480)])], "demo"))
    assert "Offline demo" in text and "640×480" in text and "hello there" in text


def test_registry_keys_and_creation(monkeypatch):
    providers, secrets = default_providers(), MemorySecretStore()
    with pytest.raises(ProviderError, match="needs an API key"):
        create_provider("openai", providers["openai"], secrets)
    monkeypatch.setenv("OPENAI_API_KEY", "env-key")
    assert resolve_api_key("openai", providers["openai"], secrets) == ("env-key", "from $OPENAI_API_KEY")
    secrets.set("openai", "saved-key")
    key, source = resolve_api_key("openai", providers["openai"], secrets)
    assert key == "saved-key" and KEY_STORE in source
    assert isinstance(create_provider("openai", providers["openai"], secrets), OpenAICompatibleProvider)
    assert isinstance(create_provider("demo", providers["demo"], secrets), DemoProvider)
    assert isinstance(create_provider("ollama", providers["ollama"], secrets), OpenAICompatibleProvider)
    providers["azure"].base_url = "https://r.openai.azure.com"
    assert isinstance(create_provider("azure", providers["azure"], MemorySecretStore()), AzureOpenAIProvider)
    providers["mine"] = ProviderSettings(kind="nope")
    with pytest.raises(ProviderError, match="Unknown provider type"):
        create_provider("mine", providers["mine"], secrets)


def test_is_ready():
    providers, secrets = default_providers(), MemorySecretStore()
    assert is_ready("demo", providers["demo"], secrets)
    assert not is_ready("ollama", providers["ollama"], secrets)  # until installed models are fetched
    providers["ollama"].models = ["llava"]
    assert is_ready("ollama", providers["ollama"], secrets)
    assert not is_ready("openai", providers["openai"], secrets)
    assert not is_ready("azure", providers["azure"], secrets)
    assert not is_ready("custom", providers["custom"], secrets)  # no models yet
    providers["azure"].base_url, providers["azure"].models = "https://r", ["gpt-4o"]
    assert is_ready("azure", providers["azure"], secrets)


def test_placeholder_ollama_models_from_old_settings_are_dropped():
    from sidelight.config import Settings

    old = {"providers": {"ollama": {"models": ["qwen2.5vl", "llama3.2-vision", "gemma3"]}}}
    assert Settings.from_dict(old).providers["ollama"].models == []
    fetched = {"providers": {"ollama": {"models": ["llava", "qwen2.5vl"]}}}
    assert Settings.from_dict(fetched).providers["ollama"].models == ["llava", "qwen2.5vl"]


def test_provider_base_defaults():
    class Echo(ChatProvider):
        def stream_chat(self, messages, model, cancel=None):
            yield messages[-1].text

    echo = Echo("e", ProviderSettings(models=["a"]))
    assert echo.list_models() == ["a"] and list(echo.stream_chat([Message("user", "hi")], "a")) == ["hi"]
    echo.close()
