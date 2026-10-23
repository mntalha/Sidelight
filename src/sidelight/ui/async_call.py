"""Run a blocking call on a worker thread and deliver the result on the GUI thread."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal


class _Relay(QObject):
    done = Signal(object, object)

    def __init__(self, callback: Callable[[Any, BaseException | None], None], parent: QObject | None) -> None:
        super().__init__(parent)
        self._callback = callback
        self.done.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def _deliver(self, result: Any, error: BaseException | None) -> None:
        try:
            self._callback(result, error)
        finally:
            self.deleteLater()


def run_async(fn: Callable[[], Any], callback: Callable[[Any, BaseException | None], None], parent: QObject) -> None:
    relay = _Relay(callback, parent)

    def target() -> None:
        try:
            result = fn()
        except BaseException as exc:  # noqa: BLE001 - handed to the callback
            relay.done.emit(None, exc)
        else:
            relay.done.emit(result, None)

    threading.Thread(target=target, name="sidelight-async", daemon=True).start()
