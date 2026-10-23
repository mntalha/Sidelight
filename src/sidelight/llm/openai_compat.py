"""OpenAI Chat Completions (OpenAI, Ollama, LM Studio, vLLM, ...) and Azure OpenAI / Foundry."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from urllib.parse import quote

from sidelight.llm.base import ChatProvider, error_message, raise_for_response
from sidelight.llm.sse import iter_sse
from sidelight.llm.types import Message, ProviderError

_NON_CHAT_MODELS = ("embedding", "tts", "whisper", "dall-e", "moderation", "transcribe", "audio", "realtime", "image")


class OpenAICompatibleProvider(ChatProvider):
    kind = "openai"

    def chat_url(self, model: str) -> str:
        return self.settings.base_url.rstrip("/") + "/chat/completions"

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def build_payload(self, messages: list[Message], model: str) -> dict:
        return {"model": model, "stream": True, "messages": [self.convert(m) for m in messages]}

    @staticmethod
    def convert(message: Message) -> dict:
        if not message.images or message.role != "user":
            return {"role": message.role, "content": message.text}
        parts: list[dict] = [{"type": "text", "text": message.text}]
        parts += [
            {"type": "image_url", "image_url": {"url": image.data_url(), "detail": "high"}}
            for image in message.images
        ]
        return {"role": message.role, "content": parts}

    def stream_chat(
        self, messages: list[Message], model: str, cancel: threading.Event | None = None
    ) -> Iterator[str]:
        if not self.settings.base_url:
            raise ProviderError(f"{self.settings.label or 'This provider'} has no endpoint URL. Set it in Settings.")
        if not model:
            raise ProviderError("No model selected. Pick one in the model menu or add one in Settings.")
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream", **self.auth_headers()}
        payload = self.build_payload(messages, model)
        with self.client.stream("POST", self.chat_url(model), json=payload, headers=headers) as response:
            raise_for_response(response)
            if "text/event-stream" not in response.headers.get("content-type", ""):
                # Some servers ignore stream=true and answer with a single JSON document.
                yield from _choice_texts(json.loads(response.read()), delta=False)
                return
            for _event, data in iter_sse(response.iter_lines()):
                if cancel is not None and cancel.is_set():
                    return
                data = data.strip()
                if data == "[DONE]":
                    return
                if not data:
                    continue
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                if isinstance(chunk, dict) and chunk.get("error"):
                    raise ProviderError(error_message(chunk))
                yield from _choice_texts(chunk, delta=True)

    def list_models(self) -> list[str]:
        response = self.client.get(self.settings.base_url.rstrip("/") + "/models", headers=self.auth_headers())
        raise_for_response(response)
        data = response.json()
        items = data.get("data", []) if isinstance(data, dict) else data
        ids = {str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")}
        return sorted(i for i in ids if not any(word in i.lower() for word in _NON_CHAT_MODELS))


def _choice_texts(chunk: dict, *, delta: bool) -> Iterator[str]:
    choices = chunk.get("choices") if isinstance(chunk, dict) else None
    for choice in choices or []:
        if not isinstance(choice, dict):
            continue
        part = (choice.get("delta") if delta else choice.get("message")) or {}
        content = part.get("content")
        if isinstance(content, str) and content:
            yield content


class AzureOpenAIProvider(OpenAICompatibleProvider):
    """Azure OpenAI / Microsoft Foundry. The *model* is the deployment name.

    ``base_url`` may be the resource endpoint (``https://<name>.openai.azure.com``), which uses the
    ``/openai/deployments/<deployment>`` API, or a v1 endpoint ending in ``/openai/v1``.
    """

    kind = "azure"

    def chat_url(self, model: str) -> str:
        base = self.settings.base_url.rstrip("/")
        if base.endswith("/openai/v1"):
            return base + "/chat/completions"
        version = self.settings.api_version or "2024-10-21"
        return f"{base}/openai/deployments/{quote(model, safe='')}/chat/completions?api-version={version}"

    def auth_headers(self) -> dict[str, str]:
        if self.api_key:
            return {"api-key": self.api_key}
        if self.settings.use_entra_id:
            from sidelight.llm.azure_auth import get_entra_token

            return {"Authorization": f"Bearer {get_entra_token()}"}
        raise ProviderError("Azure OpenAI needs an API key, or enable Microsoft Entra ID sign-in in Settings.")

    def list_models(self) -> list[str]:
        if self.settings.base_url.rstrip("/").endswith("/openai/v1"):
            return super().list_models()
        return list(self.settings.models)  # deployments are only listable through the management plane
