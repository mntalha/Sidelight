"""System-wide hotkeys via Win32 ``RegisterHotKey`` on a dedicated message-loop thread.

Using a private thread (instead of Qt's native event filter) keeps hotkeys independent of Qt internals and lets
us re-register them at any time by restarting the thread.
"""

from __future__ import annotations

import ctypes
import logging
import re
import threading

from PySide6.QtCore import QObject, Signal

from sidelight.platform.win32 import IS_WINDOWS

log = logging.getLogger(__name__)

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_MODIFIERS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "meta": MOD_WIN,
    "super": MOD_WIN,
    "cmd": MOD_WIN,
}
_NAMED_KEYS = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "ins": 0x2D,
    "insert": 0x2D,
    "del": 0x2E,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pgup": 0x21,
    "pageup": 0x21,
    "pgdown": 0x22,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "print": 0x2C,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "pause": 0x13,
}
_PUNCTUATION = {";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
                "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE}


class HotkeyError(ValueError):
    pass


def parse_hotkey(text: str, *, allow_bare: bool = False) -> tuple[int, int]:
    """Parse "Ctrl+Alt+Space"-style text (Qt PortableText) into (modifiers, virtual-key code).

    ``allow_bare`` accepts a key without modifiers (e.g. "Esc"), for a hotkey that only exists for a short while.
    """
    if not text or not text.strip():
        raise HotkeyError("No shortcut set")
    modifiers, key = 0, None
    for raw in text.split("+"):
        token = raw.strip()
        lower = token.lower()
        if not token:
            raise HotkeyError(f"Invalid shortcut '{text}'")
        if lower in _MODIFIERS:
            modifiers |= _MODIFIERS[lower]
            continue
        if key is not None:
            raise HotkeyError(f"'{text}' has more than one non-modifier key")
        if len(token) == 1 and token.isascii() and token.isalnum():
            key = ord(token.upper())
        elif lower in _NAMED_KEYS:
            key = _NAMED_KEYS[lower]
        elif m := re.fullmatch(r"f([1-9]|1\d|2[0-4])", lower):
            key = 0x70 + int(m.group(1)) - 1
        elif token in _PUNCTUATION:
            key = _PUNCTUATION[token]
        else:
            raise HotkeyError(f"Unknown key '{token}'")
    if key is None:
        raise HotkeyError(f"'{text}' needs a key besides the modifiers")
    if not modifiers and not allow_bare:
        raise HotkeyError(f"'{text}' needs at least one modifier (Ctrl, Alt, Shift or Win)")
    return modifiers, key


class HotkeyManager(QObject):
    """Registers global hotkeys and emits ``activated(action)`` on the GUI thread (queued)."""

    activated = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._errors: dict[str, str] = {}
        self.registered: dict[str, str] = {}

    def start(self, bindings: dict[str, str], *, allow_bare: bool = False) -> dict[str, str]:
        """(Re)register ``{action: "Ctrl+Alt+X"}``; returns ``{action: error}`` for bindings that failed."""
        self.stop()
        parsed, errors = [], {}
        for action, text in bindings.items():
            if not text:
                continue
            try:
                parsed.append((action, text, *parse_hotkey(text, allow_bare=allow_bare)))
            except HotkeyError as exc:
                errors[action] = str(exc)
        if not IS_WINDOWS or not parsed:
            return errors
        self._errors = {}
        self._ready.clear()
        self._thread = threading.Thread(target=self._loop, args=(parsed,), name="sidelight-hotkeys", daemon=True)
        self._thread.start()
        self._ready.wait(3.0)
        errors.update(self._errors)
        for action, error in errors.items():
            log.warning("Hotkey for %s not registered: %s", action, error)
        return errors

    def stop(self) -> None:
        thread = self._thread
        if thread and thread.is_alive() and self._thread_id:
            from sidelight.platform.win32 import user32

            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            thread.join(2.0)
        self._thread = None
        self._thread_id = 0
        self.registered = {}

    def _loop(self, parsed: list[tuple[str, str, int, int]]) -> None:
        from ctypes import wintypes as wt

        from sidelight.platform.win32 import kernel32, user32

        msg = wt.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # make sure this thread has a message queue
        self._thread_id = kernel32.GetCurrentThreadId()
        ids: dict[int, str] = {}
        for hotkey_id, (action, text, modifiers, vk) in enumerate(parsed, start=1):
            if user32.RegisterHotKey(None, hotkey_id, modifiers | MOD_NOREPEAT, vk):
                ids[hotkey_id] = action
                self.registered[action] = text
            else:
                self._errors[action] = f"{text} is already used by another application"
        self._ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in ids:
                    self.activated.emit(ids[msg.wParam])
        finally:
            for hotkey_id in ids:
                user32.UnregisterHotKey(None, hotkey_id)
