"""GitHub Copilot models through the GitHub Copilot SDK: the same models you pick in VS Code and Copilot CLI.

The SDK talks JSON-RPC to the Copilot CLI runtime. One :class:`CopilotService` owns a single client on a
private asyncio loop thread and is shared by every request, so the runtime starts once (~5 s) and each new
chat session takes a few milliseconds.

Sign-in, in order: a GitHub token saved in Sidelight's settings, ``COPILOT_GITHUB_TOKEN``/``GH_TOKEN``/
``GITHUB_TOKEN``, the GitHub CLI (``gh auth token``) and finally the Copilot CLI's own sign-in. With a token the
runtime runs in the SDK's isolated "empty" mode under ``%APPDATA%\\Sidelight\\copilot``, so Sidelight never touches
your Copilot CLI sessions, MCP servers or custom instructions. Sessions get no tools: the model can only read
what you send it.

The runtime writes each session to disk while it lasts, screenshots included. Sidelight deletes a conversation as soon
as it's done with it (a new chat, quitting, Delete my history), and at the next start whatever a run that ended
abruptly left behind (:class:`SessionLedger`).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.util
import json
import logging
import os
import queue
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sidelight.config import DEFAULT_SYSTEM_PROMPT, ProviderSettings, app_home
from sidelight.llm.base import ChatProvider
from sidelight.llm.types import ImageInput, Message, ProviderError

log = logging.getLogger(__name__)

TOKEN_ENV_VARS = ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")
START_TIMEOUT_S = 120.0  # includes a one-time runtime download when no Copilot CLI is installed
LIST_TIMEOUT_S = 180.0
ANSWER_TIMEOUT_S = 300.0
ABORT_GRACE_S = 5.0
# Copilot CLI system-prompt sections that only make sense for a coding agent with tools.
AGENT_SECTIONS = ("tool_efficiency", "environment_context", "code_change_rules", "guidelines", "tool_instructions")
SIGN_IN_HINT = "Sign in with the GitHub CLI (gh auth login), add a GitHub token in Settings → Model, or run `copilot login`."
LEDGER_FILE = "open-sessions.json"
_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,127}")


def sdk_available() -> bool:
    return sys.version_info >= (3, 11) and importlib.util.find_spec("copilot") is not None


# ---- conversations on disk ------------------------------------------------------------------------------------------
# The Copilot runtime writes every session to disk as it goes (screenshots included), under its home folder's
# session-state. Sidelight deletes a conversation when it's done with it (a new chat, quitting), and keeps a ledger of
# the ones it hasn't deleted yet, so the next start deletes whatever a run that ended abruptly left behind.


def runtime_home() -> Path:
    """The runtime's home when Sidelight runs it isolated (with a token): Sidelight's alone."""
    return app_home() / "copilot"


def default_runtime_home() -> Path:
    """The runtime's home otherwise: the Copilot CLI's own folder, where only Sidelight's own sessions are touched."""
    return Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")


class SessionLedger:
    """The Copilot sessions Sidelight made and hasn't deleted yet, kept in a file next to the runtime's data."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or runtime_home() / LEDGER_FILE
        self._lock = threading.Lock()

    def ids(self) -> list[str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, str) and _SESSION_ID.fullmatch(item)]

    def add(self, session_id: str) -> None:
        if session_id and _SESSION_ID.fullmatch(session_id):
            with self._lock:
                ids = self.ids()
                if session_id not in ids:
                    self._write([*ids, session_id])

    def remove(self, session_id: str) -> None:
        with self._lock:
            ids = self.ids()
            if session_id in ids:
                self._write([item for item in ids if item != session_id])

    def _write(self, ids: list[str]) -> None:
        try:
            if not ids:
                self.path.unlink(missing_ok=True)
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".sessions-", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(ids, fh)
            os.replace(tmp, self.path)
        except OSError as exc:
            log.info("Could not update the list of open conversations: %s", exc)


def folder_size(folder: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, name)).st_size
    return total


def _remove_tree(folder: Path) -> None:
    def retry(function, path, *_args) -> None:  # a read-only file: make it writable, then delete it
        os.chmod(path, stat.S_IWRITE)
        function(path)

    if sys.version_info >= (3, 12):
        shutil.rmtree(folder, onexc=retry)
    else:
        shutil.rmtree(folder, onerror=retry)


def stored_sessions(ledger: SessionLedger | None = None) -> tuple[int, int]:
    """(conversations, bytes) the runtime has on disk for Sidelight right now."""
    ledger = ledger or SessionLedger()
    folders = {path for path in (runtime_home() / "session-state").glob("*") if path.is_dir() and not path.is_symlink()}
    folders |= {default_runtime_home() / "session-state" / sid for sid in ledger.ids()}
    folders = {folder for folder in folders if folder.is_dir()}
    return len(folders), sum(folder_size(folder) for folder in folders)


def delete_session_files(ledger: SessionLedger | None = None) -> tuple[int, int]:
    """Delete the conversations the runtime keeps on disk for Sidelight: every one in Sidelight's own runtime home,
    and in the Copilot CLI's folder only those the ledger lists (Sidelight's). Returns (conversations, bytes)."""
    ledger = ledger or SessionLedger()
    isolated, default = runtime_home(), default_runtime_home()
    deleted = size = 0

    def remove(folder: Path) -> bool:
        nonlocal deleted, size
        if not folder.is_dir() or folder.is_symlink():
            return not folder.exists()
        bytes_ = folder_size(folder)
        try:
            _remove_tree(folder)
        except OSError as exc:
            log.info("Could not delete a conversation's files (%s): %s", folder.name, exc)
            return False
        deleted, size = deleted + 1, size + bytes_
        return True

    state = isolated / "session-state"
    if state.is_dir():
        for child in state.iterdir():
            remove(child)
    for session_id in ledger.ids():
        gone = True
        for home in {isolated, default}:
            gone = remove(home / "session-state" / session_id) and gone
        if gone:
            ledger.remove(session_id)
    return deleted, size


_cleanup_lock = threading.Lock()
_cleaned_up = False


def clean_up_left_over_sessions(ledger: SessionLedger | None = None) -> None:
    """Once per run, before the runtime starts: delete the conversations an earlier run left on disk."""
    global _cleaned_up
    with _cleanup_lock:
        if _cleaned_up:
            return
        _cleaned_up = True
    count, size = delete_session_files(ledger)
    if count:
        log.info("Deleted %d conversation(s) an earlier run left on disk (%.1f MB)", count, size / 1e6)


@dataclass(frozen=True)
class CopilotModel:
    id: str
    name: str
    vision: bool = True


def default_model(models: list[CopilotModel]) -> str:
    """First vision-capable model (Sidelight sees what the user shows it, mostly screenshots), else Auto, else the
    first one."""
    for model in models:
        if model.vision and model.id != "auto":
            return model.id
    ids = [m.id for m in models]
    return "auto" if "auto" in ids else (ids[0] if ids else "")


def find_executable(name: str) -> str | None:
    """``name`` (e.g. "gh") in a folder on PATH, like ``shutil.which`` but never in the current folder: Windows looks
    there first, so a ``gh.bat`` in a downloaded folder Sidelight was started from would run. Relative PATH entries
    (".") point into the current folder too, so they're skipped as well."""
    if not sys.platform.startswith("win"):
        return shutil.which(name)
    extensions = [""] if os.path.splitext(name)[1] else [
        ext for ext in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if ext
    ]
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip().strip('"')
        if not folder or not os.path.isabs(folder):
            continue
        for ext in extensions:
            candidate = os.path.join(folder, name + ext.lower())
            if os.path.isfile(candidate):
                return candidate
    return None


def gh_cli_token() -> str | None:
    exe = find_executable("gh")
    if not exe:
        return None
    try:
        result = subprocess.run(
            [exe, "auth", "token"],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    token = result.stdout.strip()
    return token if result.returncode == 0 and token else None


def find_token(saved: str | None) -> tuple[str | None, str]:
    """``(token, where it came from)``; ``(None, ...)`` means "use the Copilot CLI's own sign-in"."""
    if saved:
        return saved, "GitHub token saved in Sidelight"
    for var in TOKEN_ENV_VARS:
        if os.environ.get(var):
            return os.environ[var], f"${var}"
    token = gh_cli_token()
    if token:
        return token, "GitHub CLI sign-in"
    return None, "Copilot CLI sign-in"


def find_cli(custom: str) -> str | None:
    """Explicit path, else an installed ``copilot`` on PATH; None lets the SDK use (and fetch) its runtime."""
    custom = custom.strip().strip('"')
    if custom:
        if not os.path.isfile(custom):
            raise ProviderError(f"Copilot CLI not found at {custom}. Fix the path in Settings → Model.")
        return custom
    if os.environ.get("COPILOT_CLI_PATH"):
        return None
    return find_executable("copilot")


def fingerprint(message: Message) -> str:
    if message.key:
        return f"{message.role}:{message.key}"
    digest = hashlib.sha256(f"{message.role}\n{message.text}".encode())
    for image in message.images:
        digest.update(hashlib.sha256(image.data).digest())
    return digest.hexdigest()


def flatten(prefix: list[Message], last: Message) -> tuple[str, list[ImageInput]]:
    """Fold earlier turns into one prompt, for a fresh session that has to pick up an existing conversation."""
    images = [image for message in [*prefix, last] for image in message.images]
    if not prefix:
        return last.text, images
    lines = ["Earlier in this conversation:", ""]
    for message in prefix:
        lines += [f"{'User' if message.role == 'user' else 'Assistant'}: {message.text}", ""]
    lines += ["---", "", last.text]
    return "\n".join(lines), images


def system_message(system: str) -> dict[str, Any]:
    sections: dict[str, Any] = {name: {"action": "remove"} for name in AGENT_SECTIONS}
    sections["identity"] = {"action": "replace", "content": system.strip() or DEFAULT_SYSTEM_PROMPT}
    sections["safety"] = {"action": "preserve"}
    return {"mode": "customize", "sections": sections}


def _attachment(image: ImageInput, index: int) -> dict[str, str]:
    extension = image.mime.split("/")[-1]
    return {"type": "blob", "data": image.b64(), "mimeType": image.mime, "displayName": f"screen-{index}.{extension}"}


def describe_error(exc: BaseException) -> str:
    if isinstance(exc, ProviderError):
        return str(exc)
    text = str(exc).strip() or exc.__class__.__name__
    lowered = text.lower()
    if any(word in lowered for word in ("auth", "token", "401", "403", "not logged in", "sign in")):
        return f"GitHub Copilot sign-in failed: {text[:300]}. {SIGN_IN_HINT}"
    return f"GitHub Copilot: {text[:400]}"


@dataclass
class _Turn:
    emit: Callable[[str], None]
    done: asyncio.Event
    loop: asyncio.AbstractEventLoop
    parts: list[str] = field(default_factory=list)
    streamed: set[str] = field(default_factory=set)
    error: str | None = None

    def finish(self) -> None:
        self.loop.call_soon_threadsafe(self.done.set)


@dataclass
class _Conversation:
    session: Any
    client: Any
    model: str
    system: str
    sent: list[str] = field(default_factory=list)  # fingerprints of the messages this session has seen
    turn: _Turn | None = None
    unsubscribe: Callable[[], None] | None = None


class CopilotService:
    _instance: CopilotService | None = None
    _instance_lock = threading.Lock()

    def __init__(self, client_factory: Callable[[ProviderSettings, str | None], Any] | None = None) -> None:
        self._client_factory = client_factory or self._start_client
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="sidelight-copilot", daemon=True)
        self._thread.start()
        self._client: Any = None
        self._client_key: tuple[str, str] | None = None
        self._conversations: dict[str, _Conversation] = {}
        self._client_lock: asyncio.Lock | None = None
        self._turn_lock: asyncio.Lock | None = None
        self._ledger = SessionLedger()
        self.auth_source = ""

    @classmethod
    def instance(cls) -> CopilotService:
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def current(cls) -> CopilotService | None:
        return cls._instance

    @classmethod
    def shutdown_current(cls, timeout: float = 4.0) -> None:
        with cls._instance_lock:
            service, cls._instance = cls._instance, None
        if service is not None:
            service.shutdown(timeout)

    # ---- thread bridge -------------------------------------------------------------------------------------

    def submit(self, coro) -> Future:
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def run(self, coro, timeout: float | None = None) -> Any:
        return self.submit(coro).result(timeout)

    def shutdown(self, timeout: float = 4.0) -> None:
        if not self._loop.is_running():
            return
        with contextlib.suppress(Exception):
            self.run(self._close(timeout), timeout + 1.0)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(2.0)

    def _locks(self) -> tuple[asyncio.Lock, asyncio.Lock]:
        if self._client_lock is None:
            self._client_lock, self._turn_lock = asyncio.Lock(), asyncio.Lock()
        return self._client_lock, self._turn_lock

    # ---- client ------------------------------------------------------------------------------------------------

    async def _client_for(self, settings: ProviderSettings, saved_token: str | None) -> Any:
        client_lock, _ = self._locks()
        key = (settings.base_url.strip(), hashlib.sha256((saved_token or "").encode()).hexdigest())
        async with client_lock:
            if self._client is not None and self._client_key == key:
                return self._client
            await self._discard_client()
            self._client = await self._client_factory(settings, saved_token)
            self._client_key = key
            return self._client

    async def _start_client(self, settings: ProviderSettings, saved_token: str | None) -> Any:
        if not sdk_available():
            raise ProviderError("GitHub Copilot needs Python 3.11+ and the github-copilot-sdk package.")
        from copilot import CopilotClient, RuntimeConnection

        loop = asyncio.get_running_loop()
        token, source = await loop.run_in_executor(None, find_token, saved_token)
        await loop.run_in_executor(None, clean_up_left_over_sessions, self._ledger)
        cli = find_cli(settings.base_url)
        home = runtime_home()
        workdir = home / "workspace"
        workdir.mkdir(parents=True, exist_ok=True)
        options: dict[str, Any] = {"log_level": "error", "working_directory": str(workdir)}
        if token:
            options.update(mode="empty", base_directory=str(home), github_token=token)
        connections = ([RuntimeConnection.for_stdio(path=cli)] if cli else []) + [None]
        error: BaseException | None = None
        for connection in connections:
            client = CopilotClient(connection=connection, **options) if connection else CopilotClient(**options)
            try:
                await asyncio.wait_for(client.start(), START_TIMEOUT_S)
            except Exception as exc:  # noqa: BLE001 - try the next runtime
                error = exc
                log.warning("Copilot runtime %s failed to start: %s", cli if connection else "(SDK-managed)", exc)
                with contextlib.suppress(Exception):
                    await client.force_stop()
                continue
            status = await client.get_auth_status()
            signed_in = getattr(status, "is_authenticated", None)
            if signed_in is None:
                signed_in = getattr(status, "isAuthenticated", None)
            if signed_in is False:
                with contextlib.suppress(Exception):
                    await client.force_stop()
                raise ProviderError(f"Not signed in to GitHub Copilot. {SIGN_IN_HINT}")
            self.auth_source = source
            log.info("GitHub Copilot ready (%s, runtime %s)", source, cli if connection else "SDK-managed")
            return client
        raise ProviderError(describe_error(error) if error else "Could not start the GitHub Copilot runtime.")

    async def _discard_client(self) -> None:
        for channel in list(self._conversations):
            await self._drop_conversation(channel)
        client, self._client, self._client_key = self._client, None, None
        if client is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client.stop(), 3.0)
            with contextlib.suppress(Exception):
                await client.force_stop()
            # What the stopped runtime still has on disk: a conversation it couldn't delete, say.
            with contextlib.suppress(Exception):
                await asyncio.get_running_loop().run_in_executor(None, delete_session_files, self._ledger)

    async def _close(self, timeout: float) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._discard_client(), timeout)

    async def erase(self) -> tuple[int, int]:
        """Delete every conversation now (Delete my history): the runtime deletes its sessions and stops, then
        whatever it left on disk goes too; it starts again with the next request. Returns (conversations, bytes) that
        were on disk and are gone."""
        loop = asyncio.get_running_loop()
        client_lock, turn_lock = self._locks()
        async with turn_lock, client_lock:
            before = await loop.run_in_executor(None, stored_sessions, self._ledger)
            await self._discard_client()
            await loop.run_in_executor(None, delete_session_files, self._ledger)
            after = await loop.run_in_executor(None, stored_sessions, self._ledger)
        return max(0, before[0] - after[0]), max(0, before[1] - after[1])

    # ---- models -------------------------------------------------------------------------------------------------

    async def list_models(self, settings: ProviderSettings, saved_token: str | None) -> list[CopilotModel]:
        try:
            client = await self._client_for(settings, saved_token)
            infos = await client.list_models()
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            await self._discard_client()
            raise ProviderError(describe_error(exc)) from exc
        models = []
        for info in infos:
            policy = getattr(getattr(info, "policy", None), "state", None)
            if policy == "disabled":
                continue
            supports = getattr(getattr(info, "capabilities", None), "supports", None)
            vision = bool(getattr(supports, "vision", False)) or info.id == "auto"
            models.append(CopilotModel(str(info.id), str(getattr(info, "name", "") or info.id), vision))
        return models

    # ---- chat ---------------------------------------------------------------------------------------------------

    async def chat(
        self,
        settings: ProviderSettings,
        saved_token: str | None,
        model: str,
        messages: list[Message],
        emit: Callable[[str], None],
        cancel: threading.Event,
        channel: str = "chat",
    ) -> str:
        """``channel`` keeps independent conversations apart (the chat vs. one-off requests like filling a field)."""
        _, turn_lock = self._locks()
        async with turn_lock:
            try:
                return await self._chat(settings, saved_token, model, messages, emit, cancel, channel)
            except ProviderError:
                await self._drop_conversation(channel)
                raise
            except Exception as exc:  # noqa: BLE001
                await self._drop_conversation(channel)
                raise ProviderError(describe_error(exc)) from exc

    async def _chat(self, settings, saved_token, model, messages, emit, cancel, channel: str = "chat") -> str:
        system = "\n\n".join(m.text for m in messages if m.role == "system" and m.text)
        history = [m for m in messages if m.role != "system"]
        if not history or history[-1].role != "user":
            raise ProviderError("Nothing to send.")
        prefix, last = history[:-1], history[-1]
        keys = [fingerprint(m) for m in prefix]
        client = await self._client_for(settings, saved_token)
        conversation = self._conversations.get(channel)
        if (
            conversation is not None
            and conversation.client is client
            and conversation.model == model
            and conversation.system == system
            and conversation.sent == keys
        ):
            prompt, images = last.text, last.images
        else:
            await self._drop_conversation(channel)
            conversation = await self._new_conversation(client, model, system, channel)
            prompt, images = flatten(prefix, last)
        text, cancelled = await self._run_turn(conversation, prompt, images, emit, cancel)
        if cancelled:
            await self._drop_conversation(channel)  # the session's view of the conversation no longer matches ours
        else:
            conversation.sent = [*keys, fingerprint(last)]
            if text.strip():
                conversation.sent.append(fingerprint(Message("assistant", text)))
        return text

    async def _new_conversation(self, client: Any, model: str, system: str, channel: str = "chat") -> _Conversation:
        session = await client.create_session(
            model=model,
            streaming=True,
            available_tools=[],
            client_name="Sidelight",
            working_directory=str(runtime_home() / "workspace"),
            system_message=system_message(system),
            skip_custom_instructions=True,
            enable_config_discovery=False,
            enable_session_store=False,
        )
        self._ledger.add(str(getattr(session, "session_id", "") or ""))
        conversation = _Conversation(session, client, model, system)
        conversation.unsubscribe = session.on(lambda event: self._on_event(conversation, event))
        self._conversations[channel] = conversation
        return conversation

    @property
    def _conversation(self) -> _Conversation | None:
        """The chat's conversation."""
        return self._conversations.get("chat")

    async def _drop_conversation(self, channel: str = "chat") -> None:
        conversation = self._conversations.pop(channel, None)
        if conversation is None:
            return
        if conversation.unsubscribe is not None:
            with contextlib.suppress(Exception):
                conversation.unsubscribe()
        session_id = str(getattr(conversation.session, "session_id", "") or "")
        try:
            await asyncio.wait_for(conversation.client.delete_session(session_id), 5.0)
        except Exception as exc:  # noqa: BLE001 - the ledger keeps it: deleted from disk at the latest next start
            log.info("Could not delete a Copilot conversation now: %s", exc)
        else:
            self._ledger.remove(session_id)

    async def reset(self) -> None:
        """Forget the chat's conversation (e.g. "New chat")."""
        _, turn_lock = self._locks()
        async with turn_lock:
            await self._drop_conversation("chat")

    @staticmethod
    def _on_event(conversation: _Conversation, event: Any) -> None:
        from copilot.session_events import (
            AssistantMessageData,
            AssistantMessageDeltaData,
            SessionErrorData,
            SessionIdleData,
        )

        turn = conversation.turn
        if turn is None or getattr(event, "agent_id", None):
            return
        data = event.data
        if isinstance(data, AssistantMessageDeltaData):
            if data.delta_content:
                turn.streamed.add(data.message_id)
                turn.parts.append(data.delta_content)
                turn.emit(data.delta_content)
        elif isinstance(data, AssistantMessageData):
            if data.content and data.message_id not in turn.streamed:  # non-streaming reply
                turn.parts.append(data.content)
                turn.emit(data.content)
        elif isinstance(data, SessionErrorData):
            turn.error = data.message or data.error_type or "unknown error"
            turn.finish()
        elif isinstance(data, SessionIdleData):
            turn.finish()

    async def _run_turn(
        self,
        conversation: _Conversation,
        prompt: str,
        images: list[ImageInput],
        emit: Callable[[str], None],
        cancel: threading.Event,
    ) -> tuple[str, bool]:
        loop = asyncio.get_running_loop()
        turn = _Turn(emit, asyncio.Event(), loop)
        conversation.turn = turn
        try:
            attachments = [_attachment(image, index) for index, image in enumerate(images, 1)]
            await conversation.session.send(prompt, attachments=attachments or None)
            deadline = loop.time() + ANSWER_TIMEOUT_S
            while not turn.done.is_set():
                if cancel.is_set():
                    with contextlib.suppress(Exception):
                        await conversation.session.abort()
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(turn.done.wait(), ABORT_GRACE_S)
                    return "".join(turn.parts), True
                if loop.time() > deadline:
                    with contextlib.suppress(Exception):
                        await conversation.session.abort()
                    raise ProviderError("GitHub Copilot did not finish answering in time.")
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(turn.done.wait(), 0.2)
            if turn.error:
                raise ProviderError(f"GitHub Copilot: {turn.error}")
            return "".join(turn.parts), False
        finally:
            conversation.turn = None


class CopilotProvider(ChatProvider):
    kind = "copilot"

    def __init__(self, provider_id: str, settings: ProviderSettings, api_key: str | None = None, **kwargs) -> None:
        super().__init__(provider_id, settings, api_key, **kwargs)
        self.models_info: list[CopilotModel] = []
        self.channel = "chat"  # "fill" for one-off requests that must not disturb the chat's session

    @staticmethod
    def _service() -> CopilotService:
        if not sdk_available():
            raise ProviderError("GitHub Copilot needs Python 3.11+ and the github-copilot-sdk package.")
        return CopilotService.instance()

    def stream_chat(
        self, messages: list[Message], model: str, cancel: threading.Event | None = None
    ) -> Iterator[str]:
        service = self._service()
        cancel = cancel or threading.Event()
        chunks: queue.Queue[str] = queue.Queue()
        future = service.submit(
            service.chat(self.settings, self.api_key, model or "auto", messages, chunks.put, cancel, self.channel)
        )
        try:
            while True:
                try:
                    yield chunks.get(timeout=0.1)
                except queue.Empty:
                    if future.done():
                        break
            while not chunks.empty():
                yield chunks.get_nowait()
            future.result()
        finally:
            if not future.done():
                cancel.set()

    def list_models(self) -> list[str]:
        service = self._service()
        self.models_info = service.run(service.list_models(self.settings, self.api_key), LIST_TIMEOUT_S)
        self.settings.model_names = {m.id: m.name for m in self.models_info}
        return [m.id for m in self.models_info]

    def close(self) -> None:
        """The shared runtime stays up between requests; :meth:`CopilotService.shutdown_current` stops it."""
