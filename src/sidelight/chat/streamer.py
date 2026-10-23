"""Run a provider stream on a worker thread and re-emit its output on the GUI thread."""

from __future__ import annotations

import contextlib
import logging
import threading

import httpx
from PySide6.QtCore import QObject, Qt, Signal

from sidelight.llm.base import ChatProvider
from sidelight.llm.types import Message, ProviderError

log = logging.getLogger(__name__)


def describe_error(exc: BaseException) -> str:
    if isinstance(exc, ProviderError):
        return str(exc)
    if isinstance(exc, httpx.ConnectError):
        return f"Could not connect to the model endpoint ({exc}). Check the URL and your network."
    if isinstance(exc, httpx.TimeoutException):
        return "The model did not respond in time. Please try again."
    if isinstance(exc, httpx.HTTPError):
        return f"Network error: {exc}"
    return f"{exc.__class__.__name__}: {exc}"


class ChatStreamer(QObject):
    delta = Signal(str)
    finished = Signal(str, bool)  # full text, cancelled
    failed = Signal(str, str)  # error message, partial text

    _delta = Signal(int, str)
    _done = Signal(int, str, bool)
    _error = Signal(int, str, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._generation = 0
        self._cancel = threading.Event()
        self._busy = False
        queued = Qt.ConnectionType.QueuedConnection
        self._delta.connect(self._on_delta, queued)
        self._done.connect(self._on_done, queued)
        self._error.connect(self._on_error, queued)

    @property
    def busy(self) -> bool:
        return self._busy

    def start(self, provider: ChatProvider, messages: list[Message], model: str) -> None:
        if self._busy:
            raise RuntimeError("A response is already streaming")
        self._generation += 1
        self._cancel = threading.Event()
        self._busy = True
        threading.Thread(
            target=self._run,
            args=(self._generation, provider, messages, model, self._cancel),
            name="sidelight-chat",
            daemon=True,
        ).start()

    def cancel(self) -> None:
        self._cancel.set()

    def reset(self) -> None:
        """Abandon any in-flight stream (e.g. "new chat"); its late output is ignored."""
        self._cancel.set()
        self._generation += 1
        self._busy = False

    def _run(
        self, generation: int, provider: ChatProvider, messages: list[Message], model: str, cancel: threading.Event
    ) -> None:
        parts: list[str] = []
        try:
            for piece in provider.stream_chat(messages, model, cancel):
                parts.append(piece)
                self._delta.emit(generation, piece)
                if cancel.is_set():
                    break
            self._done.emit(generation, "".join(parts), cancel.is_set())
        except Exception as exc:  # noqa: BLE001 - surfaced in the chat
            log.warning("Model request failed: %s", exc, exc_info=not isinstance(exc, ProviderError))
            self._error.emit(generation, describe_error(exc), "".join(parts))
        finally:
            with contextlib.suppress(Exception):
                provider.close()

    def _on_delta(self, generation: int, text: str) -> None:
        if generation == self._generation:
            self.delta.emit(text)

    def _on_done(self, generation: int, text: str, cancelled: bool) -> None:
        if generation == self._generation:
            self._busy = False
            self.finished.emit(text, cancelled)

    def _on_error(self, generation: int, message: str, partial: str) -> None:
        if generation == self._generation:
            self._busy = False
            self.failed.emit(message, partial)
