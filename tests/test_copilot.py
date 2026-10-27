import asyncio
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("copilot")

from copilot.session_events import (  # noqa: E402
    AssistantMessageData,
    AssistantMessageDeltaData,
    SessionErrorData,
    SessionIdleData,
)

from sidelight.config import MemorySecretStore, ProviderSettings, Settings  # noqa: E402
from sidelight.llm import copilot as cp  # noqa: E402
from sidelight.llm.copilot import (  # noqa: E402
    CopilotModel,
    CopilotProvider,
    CopilotService,
    default_model,
    find_cli,
    find_token,
    fingerprint,
    flatten,
    system_message,
)
from sidelight.llm.registry import is_ready  # noqa: E402
from sidelight.llm.types import ImageInput, Message, ProviderError  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24


def reply(*chunks: str, message_id: str = "m1"):
    events = [AssistantMessageDeltaData(delta_content=c, message_id=message_id) for c in chunks]
    return [*events, AssistantMessageData(content="".join(chunks), message_id=message_id), SessionIdleData()]


class FakeSession:
    def __init__(self, session_id: str, script) -> None:
        self.session_id = session_id
        self.script = script
        self.handlers = []
        self.sent: list[tuple[str, list | None]] = []
        self.aborted = False

    def on(self, handler):
        self.handlers.append(handler)
        return lambda: self.handlers.remove(handler)

    def emit(self, data) -> None:
        for handler in list(self.handlers):
            handler(SimpleNamespace(agent_id=None, data=data))

    async def send(self, prompt, attachments=None, **_kwargs):
        self.sent.append((prompt, attachments))
        events = self.script(len(self.sent))
        asyncio.get_running_loop().call_soon(lambda: [self.emit(e) for e in events])
        return f"msg-{len(self.sent)}"

    async def abort(self):
        self.aborted = True
        self.emit(SessionIdleData(aborted=True))


class FakeClient:
    def __init__(self, script=None, models=()) -> None:
        self.script = script or (lambda _n: reply("Hel", "lo"))
        self.models = list(models)
        self.created: list[dict] = []
        self.sessions: list[FakeSession] = []
        self.deleted: list[str] = []
        self.stopped = False

    async def create_session(self, **kwargs):
        self.created.append(kwargs)
        session = FakeSession(f"s{len(self.created)}", self.script)
        self.sessions.append(session)
        return session

    async def delete_session(self, session_id):
        self.deleted.append(session_id)

    async def list_models(self):
        return self.models

    async def stop(self):
        self.stopped = True

    async def force_stop(self):
        self.stopped = True


@pytest.fixture
def fake():
    client = FakeClient()

    async def factory(_settings, _token):
        return client

    service = CopilotService(client_factory=factory)
    yield service, client
    service.shutdown()


def chat(service, messages, model="m", cancel=None, emitted=None):
    sink = emitted if emitted is not None else []
    return service.run(
        service.chat(ProviderSettings(kind="copilot"), None, model, messages, sink.append, cancel or threading.Event()),
        10,
    )


def info(model_id, name, vision=True, policy="enabled"):
    return SimpleNamespace(
        id=model_id,
        name=name,
        capabilities=SimpleNamespace(supports=SimpleNamespace(vision=vision)),
        policy=SimpleNamespace(state=policy) if policy else None,
    )


# ---- pure helpers ---------------------------------------------------------------------------------------------


def test_fingerprint_prefers_turn_keys():
    assert fingerprint(Message("user", "a", key="t1")) == fingerprint(Message("user", "changed", key="t1"))
    assert fingerprint(Message("assistant", "x")) == fingerprint(Message("assistant", "x"))
    assert fingerprint(Message("assistant", "x")) != fingerprint(Message("assistant", "y"))
    assert fingerprint(Message("user", "x", [ImageInput(PNG)])) != fingerprint(Message("user", "x"))


def test_flatten_folds_history_into_one_prompt():
    image = ImageInput(PNG)
    prompt, images = flatten(
        [Message("user", "first", [image]), Message("assistant", "answer")], Message("user", "second")
    )
    assert prompt.startswith("Earlier in this conversation:") and "User: first" in prompt
    assert "Assistant: answer" in prompt and prompt.endswith("second") and images == [image]
    assert flatten([], Message("user", "only")) == ("only", [])


def test_system_message_keeps_safety_and_drops_agent_sections():
    config = system_message("Be Sidelight.")
    sections = config["sections"]
    assert config["mode"] == "customize" and sections["identity"] == {"action": "replace", "content": "Be Sidelight."}
    assert sections["safety"] == {"action": "preserve"} and sections["tool_instructions"] == {"action": "remove"}
    assert sections["environment_context"] == {"action": "remove"}


def test_default_model_prefers_vision():
    models = [CopilotModel("auto", "Auto"), CopilotModel("text", "Text", False), CopilotModel("eye", "Eye")]
    assert default_model(models) == "eye"
    assert default_model([CopilotModel("auto", "Auto"), CopilotModel("text", "T", False)]) == "auto"
    assert default_model([]) == ""


def test_find_token_order(monkeypatch):
    for var in cp.TOKEN_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(cp, "gh_cli_token", lambda: "gh-token")
    assert find_token("saved") == ("saved", "GitHub token saved in Sidelight")
    assert find_token(None) == ("gh-token", "GitHub CLI sign-in")
    monkeypatch.setenv("GH_TOKEN", "env-token")
    assert find_token(None) == ("env-token", "$GH_TOKEN")
    monkeypatch.delenv("GH_TOKEN")
    monkeypatch.setattr(cp, "gh_cli_token", lambda: None)
    assert find_token(None) == (None, "Copilot CLI sign-in")


def test_find_cli(monkeypatch, tmp_path):
    with pytest.raises(ProviderError, match="not found"):
        find_cli(str(tmp_path / "missing.exe"))
    exe = tmp_path / "copilot.exe"
    exe.write_bytes(b"")
    assert find_cli(f'"{exe}"') == str(exe)
    monkeypatch.delenv("COPILOT_CLI_PATH", raising=False)
    monkeypatch.setattr(cp, "find_executable", lambda name: r"C:\bin\copilot.exe" if name == "copilot" else None)
    assert find_cli("") == r"C:\bin\copilot.exe"
    monkeypatch.setenv("COPILOT_CLI_PATH", r"C:\other\copilot.exe")
    assert find_cli("") is None  # the SDK picks COPILOT_CLI_PATH up itself


@pytest.mark.skipif(sys.platform != "win32", reason="Windows looks in the current folder first")
def test_programs_are_never_run_from_the_current_folder(monkeypatch, tmp_path):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "gh.bat").write_text("@echo planted")
    monkeypatch.chdir(downloads)
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    monkeypatch.setenv("PATH", os.pathsep.join([".", "tools"]))  # relative entries point into the current folder
    assert cp.find_executable("gh") is None
    installed = tmp_path / "GitHub CLI"
    installed.mkdir()
    (installed / "gh.exe").write_bytes(b"")
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(installed)]))
    assert cp.find_executable("gh") == str(installed / "gh.exe")
    assert os.environ.get("NoDefaultCurrentDirectoryInExePath") == "1"  # set when sidelight is imported


# ---- service ---------------------------------------------------------------------------------------------------


def test_chat_streams_and_configures_a_tool_less_session(fake):
    service, client = fake
    emitted: list[str] = []
    text = chat(service, [Message("system", "Be Sidelight."), Message("user", "hi", [ImageInput(PNG)], key="u1")],
                emitted=emitted)
    assert text == "Hello" and emitted == ["Hel", "lo"]
    (options,) = client.created
    assert options["available_tools"] == [] and options["streaming"] is True and options["model"] == "m"
    assert options["system_message"]["sections"]["identity"]["content"] == "Be Sidelight."
    prompt, attachments = client.sessions[0].sent[0]
    assert prompt == "hi" and attachments[0]["type"] == "blob" and attachments[0]["mimeType"] == "image/png"


def test_follow_up_reuses_the_session(fake):
    service, client = fake
    first = [Message("system", "S"), Message("user", "q1", [ImageInput(PNG)], key="u1")]
    answer = chat(service, first)
    # build_messages may rewrite older turns (e.g. drop their images); the turn key keeps them identifiable
    second = [Message("system", "S"), Message("user", "q1 (image shown earlier)", key="u1"),
              Message("assistant", answer), Message("user", "q2", key="u2")]
    chat(service, second)
    assert len(client.created) == 1 and client.sessions[0].sent[1] == ("q2", None)


def test_model_change_or_new_chat_starts_a_new_session_with_history(fake):
    service, client = fake
    answer = chat(service, [Message("user", "q1", key="u1")])
    history = [Message("user", "q1", key="u1"), Message("assistant", answer), Message("user", "q2", key="u2")]
    chat(service, history, model="other")
    assert len(client.created) == 2 and client.created[1]["model"] == "other" and client.deleted == ["s1"]
    prompt, _ = client.sessions[1].sent[0]
    assert prompt.startswith("Earlier in this conversation:") and "Assistant: Hello" in prompt
    chat(service, [Message("user", "fresh", key="u9")], model="other")  # new chat: history no longer matches
    assert len(client.created) == 3 and client.sessions[2].sent[0][0] == "fresh"


def test_errors_surface_and_drop_the_session(fake):
    service, client = fake
    client.script = lambda _n: [SessionErrorData(error_type="quota", message="Rate limit exceeded")]
    with pytest.raises(ProviderError, match="Rate limit exceeded"):
        chat(service, [Message("user", "hi", key="u1")])
    assert client.deleted == ["s1"] and service._conversation is None


def test_non_streamed_reply_is_emitted_once(fake):
    service, client = fake
    client.script = lambda _n: [AssistantMessageData(content="whole", message_id="x"), SessionIdleData()]
    emitted: list[str] = []
    assert chat(service, [Message("user", "hi", key="u1")], emitted=emitted) == "whole" and emitted == ["whole"]


def test_cancel_aborts_the_turn(fake):
    service, client = fake
    client.script = lambda _n: [AssistantMessageDeltaData(delta_content="partial", message_id="m")]  # never idles
    cancel, emitted = threading.Event(), []
    future = service.submit(
        service.chat(ProviderSettings(kind="copilot"), None, "m", [Message("user", "hi", key="u")], emitted.append, cancel)
    )
    deadline = time.time() + 5
    while not emitted and time.time() < deadline:
        time.sleep(0.01)
    cancel.set()
    assert future.result(5) == "partial"
    assert client.sessions[0].aborted and client.deleted == ["s1"]


def test_list_models_hides_disabled_and_keeps_names(fake):
    service, client = fake
    client.models = [
        info("auto", "Auto", vision=False, policy=None),
        info("claude-sonnet-5", "Claude Sonnet 5"),
        info("off", "Disabled model", policy="disabled"),
        info("text", "Text only", vision=False),
    ]
    models = service.run(service.list_models(ProviderSettings(kind="copilot"), None), 5)
    assert [(m.id, m.name, m.vision) for m in models] == [
        ("auto", "Auto", True),
        ("claude-sonnet-5", "Claude Sonnet 5", True),
        ("text", "Text only", False),
    ]


def test_provider_bridges_the_async_service(fake, monkeypatch):
    service, client = fake
    client.models = [info("claude-sonnet-5", "Claude Sonnet 5")]
    monkeypatch.setattr(CopilotService, "instance", classmethod(lambda cls: service))
    provider = CopilotProvider("copilot", ProviderSettings(kind="copilot"))
    assert list(provider.stream_chat([Message("user", "hi", key="u1")], "m")) == ["Hel", "lo"]
    assert provider.list_models() == ["claude-sonnet-5"]
    assert provider.settings.model_names == {"claude-sonnet-5": "Claude Sonnet 5"}
    client.script = lambda _n: [SessionErrorData(error_type="x", message="boom")]
    with pytest.raises(ProviderError, match="boom"):
        list(provider.stream_chat([Message("user", "again", key="u2")], "m"))


# ---- settings, registry and app --------------------------------------------------------------------------------


def test_copilot_provider_settings_round_trip(tmp_path):
    settings = Settings()
    assert next(iter(settings.providers)) == "copilot"
    copilot = settings.providers["copilot"]
    assert copilot.kind == "copilot" and not copilot.requires_key and not is_ready("copilot", copilot, None)
    copilot.models, copilot.model_names = ["a"], {"a": "Model A"}
    assert is_ready("copilot", copilot, None)
    path = tmp_path / "settings.json"
    settings.save(path)
    assert Settings.load(path).providers["copilot"].model_names == {"a": "Model A"}


@pytest.fixture
def sidelight(qtbot, monkeypatch):
    from sidelight.app import SidelightApp

    settings = Settings()
    settings.panel.auto_hide = False
    app = SidelightApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=False)
    qtbot.addWidget(app.panel)
    app.start()
    yield app
    app.streamer.reset()
    app.pointer.shutdown()


MODELS = [CopilotModel("auto", "Auto"), CopilotModel("claude-sonnet-5", "Claude Sonnet 5"), CopilotModel("x", "X", False)]


def test_first_discovery_switches_from_the_demo_to_copilot(sidelight):
    sidelight._on_copilot_models(MODELS, None)
    assert (sidelight.settings.provider, sidelight.settings.model) == ("copilot", "claude-sonnet-5")
    combo = sidelight.panel.header.model
    labels = [combo.itemText(i) for i in range(combo.count())]
    assert "GITHUB COPILOT" in labels and "Claude Sonnet 5" in labels and "OFFLINE" in labels
    header = labels.index("GITHUB COPILOT")
    assert not combo.model().item(header).isEnabled() and combo.currentText() == "Claude Sonnet 5"
    assert "Connected to GitHub Copilot" in sidelight.panel.content.status.text()


def test_later_discoveries_respect_the_users_choice(sidelight):
    sidelight._on_copilot_models(MODELS, None)
    sidelight._on_model_selected("demo", "demo")
    sidelight._on_copilot_models(MODELS, None)
    assert sidelight.settings.provider == "demo"
    sidelight._on_model_selected("copilot", "gone-model")
    sidelight._on_copilot_models(MODELS, None)
    assert sidelight.settings.model == "claude-sonnet-5"  # a model that disappeared falls back to the default


def test_discovery_failure_is_shown_only_when_copilot_is_active(sidelight):
    sidelight._on_copilot_models(None, ProviderError("Not signed in to GitHub Copilot."))
    assert sidelight.settings.provider == "demo" and not sidelight.panel.content.status.isVisible()
    sidelight.settings.provider = "copilot"
    sidelight._on_copilot_models(None, ProviderError("Not signed in to GitHub Copilot."))
    assert "Not signed in" in sidelight.panel.content.status.text()


def test_send_through_copilot_end_to_end(sidelight, qtbot, fake, monkeypatch, make_capture):
    service, client = fake
    monkeypatch.setattr(CopilotService, "instance", classmethod(lambda cls: service))
    sidelight._on_copilot_models(MODELS, None)
    with qtbot.waitSignal(sidelight.streamer.finished, timeout=10000):
        sidelight.send("What is this?", [make_capture("region")])
    user, assistant = sidelight.panel.chat.messages()
    assert assistant.text == "Hello" and client.created[0]["model"] == "claude-sonnet-5"
    prompt, attachments = client.sessions[0].sent[0]
    assert "[Screen capture 1: Selected region" in prompt and len(attachments) == 1
    with qtbot.waitSignal(sidelight.streamer.finished, timeout=10000):
        sidelight.send("And now?", [])
    assert len(client.created) == 1 and client.sessions[0].sent[1][0] == "And now?"
