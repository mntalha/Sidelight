"""Sidelight's windows on the screen, and screen capture.

People who watch your screen (a Teams or Zoom share, a recording) see what Sidelight shows on the screen like any
other window: the lines and highlights pointing at things, the notes, the bar of a task. Sidelight's own screenshots
never show them: around each one it takes they're hidden from capture for a moment, so the model sees the apps as
they are. With "Hide Sidelight from screenshots and screen sharing" on, they're hidden from every capture all the
time. Hiding a window from capture needs Windows 10 2004 or later.
"""

from __future__ import annotations

import weakref
from collections.abc import Callable

from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

from sidelight.platform import win32

HIDE_DELAY_MS = 90  # time for Windows to drop a window from captures after it's hidden from them


class CaptureShield:
    def __init__(self) -> None:
        self._windows: weakref.WeakSet[QWidget] = weakref.WeakSet()
        self._always = False
        self._holds = 0

    @property
    def always_hidden(self) -> bool:
        return self._always

    def track(self, widget: QWidget) -> None:
        """``widget`` is one of the windows Sidelight shows on the screen: call it each time it's shown."""
        self._windows.add(widget)
        self._apply(widget)

    def set_always_hidden(self, hidden: bool) -> None:
        self._always = hidden
        for widget in self._visible():
            self._apply(widget)

    def hide(self) -> tuple[Callable[[], None], bool]:
        """Hide Sidelight's windows from capture until ``restore()`` (returned) is called. The flag says whether one of
        them showed in captures until now: then wait :data:`HIDE_DELAY_MS` before capturing."""
        visible = self._visible()
        showing = bool(visible) and not self._always and self._holds == 0
        self._holds += 1
        for widget in visible:
            self._apply(widget)
        restored = False

        def restore() -> None:
            nonlocal restored
            if restored:
                return
            restored = True
            self._holds -= 1
            for widget in self._visible():
                self._apply(widget)

        return restore, showing

    def _visible(self) -> list[QWidget]:
        return [widget for widget in list(self._windows) if isValid(widget) and widget.isVisible()]

    def _apply(self, widget: QWidget) -> None:
        if isValid(widget) and widget.isVisible():
            win32.set_capture_excluded(int(widget.winId()), self._always or self._holds > 0)


shield = CaptureShield()
