"""Keyboard input and clipboard pasting used to fill fields in other applications.

Key names, :class:`KeyCombo` and the clipboard checks are the same on every OS. Pressing keys, clicking and pasting
use ``SendInput`` on Windows (here) and Quartz events and NSPasteboard on a Mac
(:mod:`sidelight.platform.macos.input`); on Linux they do nothing yet (and say so: False, None).
"""

from __future__ import annotations

import ctypes
import logging
import re
import time
from collections.abc import Callable
from ctypes import wintypes as wt
from dataclasses import dataclass

from PySide6.QtCore import QByteArray, QMimeData, QTimer
from PySide6.QtGui import QGuiApplication, QImage, QPixmap

from sidelight.platform import BACKEND
from sidelight.platform.win32 import IS_WINDOWS

log = logging.getLogger(__name__)

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x0001, 0x0002
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
WHEEL_DELTA = 120
SM_SWAPBUTTON = 23
VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x10, 0x11, 0x12, 0x5B, 0x5C
VK_A, VK_V, VK_END = 0x41, 0x56, 0x23
MODIFIERS = (VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN)
# Keys a computer-use step may name (lower case), and their virtual-key codes.
MODIFIER_KEYS = {
    "ctrl": VK_CONTROL, "control": VK_CONTROL, "alt": VK_MENU, "shift": VK_SHIFT,
    "win": VK_LWIN, "windows": VK_LWIN, "meta": VK_LWIN, "cmd": VK_LWIN, "super": VK_LWIN,
}
MODIFIER_ORDER = ("ctrl", "alt", "shift", "win")
NAMED_KEYS = {
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20, "backspace": 0x08,
    "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "ins": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22, "pgdown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "arrowleft": 0x25, "arrowup": 0x26, "arrowright": 0x27, "arrowdown": 0x28,
    "apps": 0x5D, "menu": 0x5D, "contextmenu": 0x5D, "printscreen": 0x2C, "prtsc": 0x2C, "pause": 0x13,
    "capslock": 0x14, "numlock": 0x90, "scrolllock": 0x91,
    "plus": 0xBB, "minus": 0xBD, ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}
KEY_ALIASES = {"return": "enter", "escape": "esc", "del": "delete", "ins": "insert", "pgup": "pageup",
               "pgdn": "pagedown", "pgdown": "pagedown", "arrowleft": "left", "arrowup": "up",
               "arrowright": "right", "arrowdown": "down", "menu": "apps", "contextmenu": "apps", "prtsc": "printscreen",
               "=": "plus", "-": "minus", "control": "ctrl", "windows": "win", "meta": "win", "cmd": "win",
               "super": "win"}
# Keys whose scan code has the E0 prefix: without the extended flag some apps take them for the number pad's.
EXTENDED_KEYS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x6F, 0x90}
# Registered clipboard format that keeps the temporary text out of Windows clipboard history and cloud sync.
NO_HISTORY_FORMAT = 'application/x-qt-windows-mime;value="ExcludeClipboardContentFromMonitorProcessing"'
NO_HISTORY_DATA = b"\x00\x00\x00\x00"
RESTORE_FALLBACK_MS = 4000  # a paste that wasn't confirmed by then is given up on (see Paste.give_up)

# Clipboard content Sidelight can save and put back exactly: text, images and registered formats (HTML, RTF, …)
# that are plain bytes. Files, metafiles and OLE objects (Office copies) can't be, so then Sidelight doesn't paste.
CF_TEXT, CF_BITMAP, CF_OEMTEXT, CF_DIB, CF_UNICODETEXT, CF_LOCALE, CF_DIBV5 = 1, 2, 7, 8, 13, 16, 17
RESTORABLE_FORMATS = {CF_TEXT, CF_BITMAP, CF_OEMTEXT, CF_DIB, CF_UNICODETEXT, CF_LOCALE, CF_DIBV5}
FIRST_REGISTERED_FORMAT = 0xC000
NOT_RESTORABLE_NAMES = {
    "embed source", "embedded object", "link source", "link source descriptor", "object descriptor", "native",
    "ownerlink", "objectlink", "filecontents", "filegroupdescriptor", "filegroupdescriptorw", "shell idlist array",
}
QT_IMAGE_FORMAT = "application/x-qt-image"
OLE_BOOKKEEPING = ('value="DataObject"', 'value="Ole Private Data"')  # recreated by OLE itself


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


def _mac():
    from sidelight.platform.macos import input as mac_input

    return mac_input


def chord_inputs(*keys: int) -> list[INPUT]:
    """Key-down events in order, then key-up events in reverse order (e.g. Ctrl down, V down, V up, Ctrl up)."""
    events = []
    for vk, flags in [(vk, 0) for vk in keys] + [(vk, KEYEVENTF_KEYUP) for vk in reversed(keys)]:
        event = INPUT(type=INPUT_KEYBOARD)
        event.u.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
        events.append(event)
    return events


def send_inputs(events: list[INPUT]) -> bool:
    """Send all events in one SendInput call, so no other input can come in between them."""
    if not IS_WINDOWS or not events:
        return False
    array = (INPUT * len(events))(*events)
    sent = ctypes.windll.user32.SendInput(len(events), array, ctypes.sizeof(INPUT))
    return sent == len(events)


def _swapped_buttons() -> bool:
    """Left-handed mouse settings: the primary (click) button is the right one."""
    return bool(ctypes.windll.user32.GetSystemMetrics(SM_SWAPBUTTON))


def _button_flags(button: str) -> tuple[int, int]:
    """SendInput's button flags name the physical buttons: a "left" (primary) click is the right button when swapped."""
    primary = button != "right"
    if _swapped_buttons():
        primary = not primary
    return (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP) if primary else (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)


def click_at(x: int, y: int) -> bool:
    """A left click at physical point (x, y): puts the caret where the user clicked while picking a text box."""
    if BACKEND == "macos":
        return _mac().click_at(x, y)
    if not IS_WINDOWS:
        return False
    ctypes.windll.user32.SetCursorPos(x, y)
    events = []
    for flags in _button_flags("left"):
        event = INPUT(type=INPUT_MOUSE)
        event.u.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
        events.append(event)
    return send_inputs(events)


def _mouse_event(flags: int, data: int = 0) -> INPUT:
    event = INPUT(type=INPUT_MOUSE)
    event.u.mi = MOUSEINPUT(dx=0, dy=0, mouseData=data & 0xFFFFFFFF, dwFlags=flags, time=0, dwExtraInfo=0)
    return event


def mouse_click(x: int, y: int, *, button: str = "left", count: int = 1) -> bool:
    """Move the pointer to physical point (x, y) and click there (``count`` 2: a double click), in one SendInput.
    "left" is the primary button and "right" the secondary one, whichever physical buttons those are."""
    if BACKEND == "macos":
        return _mac().mouse_click(x, y, button=button, count=count)
    if not IS_WINDOWS:
        return False
    down, up = _button_flags(button)
    ctypes.windll.user32.SetCursorPos(x, y)
    return send_inputs([_mouse_event(flags) for _ in range(max(1, count)) for flags in (down, up)])


def scroll_at(x: int, y: int, *, notches: int, horizontal: bool = False) -> bool:
    """Turn the mouse wheel over physical point (x, y): positive ``notches`` scroll down (or right)."""
    if BACKEND == "macos":
        return _mac().scroll_at(x, y, notches=notches, horizontal=horizontal)
    if not IS_WINDOWS or not notches:
        return False
    ctypes.windll.user32.SetCursorPos(x, y)
    if horizontal:
        return send_inputs([_mouse_event(MOUSEEVENTF_HWHEEL, notches * WHEEL_DELTA)])
    return send_inputs([_mouse_event(MOUSEEVENTF_WHEEL, -notches * WHEEL_DELTA)])


@dataclass(frozen=True)
class KeyCombo:
    """A key with the modifiers held for it, e.g. Ctrl+Shift+S: ``modifiers`` ("ctrl", "alt", "shift", "win" in that
    order) and ``key`` ("s", "enter", "f5", "plus", ...), both lower case."""

    modifiers: tuple[str, ...]
    key: str

    @property
    def label(self) -> str:
        names = [m.capitalize() for m in self.modifiers]
        key = self.key.upper() if len(self.key) == 1 else self.key.capitalize()
        return "+".join([*names, {"Esc": "Esc", "Pageup": "PageUp", "Pagedown": "PageDown"}.get(key, key)])

    @property
    def vks(self) -> tuple[int, ...]:
        return (*(MODIFIER_KEYS[m] for m in self.modifiers), key_vk(self.key))


def key_vk(name: str) -> int:
    if len(name) == 1 and name.isascii() and name.isalnum():
        return ord(name.upper())
    if m := re.fullmatch(r"f([1-9]|1\d|2[0-4])", name):
        return 0x70 + int(m.group(1)) - 1
    if name in NAMED_KEYS:
        return NAMED_KEYS[name]
    raise ValueError(f"Unknown key '{name}'")


def parse_keys(text: str) -> KeyCombo:
    """Parse "ctrl+shift+s", "Enter" or "Alt + F4" into a :class:`KeyCombo`; raises ValueError for anything else."""
    raw = text.strip().lower()
    if not raw or len(raw) > 40:
        raise ValueError("No key given")
    parts = [part.strip() for part in raw.split("+")]
    if raw.endswith("+"):  # "ctrl++": the key is the plus key
        parts = [*[p for p in parts if p], "plus"]
    modifiers: set[str] = set()
    key = ""
    for part in parts:
        name = KEY_ALIASES.get(part, part)
        if name in MODIFIER_ORDER:
            modifiers.add(name)
        elif key:
            raise ValueError(f"'{text}' presses more than one key")
        elif not part:
            raise ValueError(f"'{text}' isn't a key")
        else:
            key_vk(name)
            key = name
    if not key:
        raise ValueError(f"'{text}' has no key besides the modifiers")
    return KeyCombo(tuple(m for m in MODIFIER_ORDER if m in modifiers), key)


def key_inputs(combo: KeyCombo) -> list[INPUT]:
    """Key-down events for the modifiers and the key, then key-up events in reverse order."""
    events = []
    vks = combo.vks
    for vk, up in [(vk, False) for vk in vks] + [(vk, True) for vk in reversed(vks)]:
        flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_KEYS else 0)
        event = INPUT(type=INPUT_KEYBOARD)
        event.u.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
        events.append(event)
    return events


def press_keys(combo: KeyCombo) -> bool:
    """Press ``combo`` in one SendInput call, so nothing the user types can come in between (on a Mac: the Mac's
    keys for it, see :func:`sidelight.platform.macos.input.mac_keys`)."""
    if BACKEND == "macos":
        return _mac().press_keys(combo)
    return send_inputs(key_inputs(combo))


def modifiers_down() -> bool:
    """True while Shift, Ctrl, Alt or Win is held (e.g. the user is still holding the hotkey)."""
    if BACKEND == "macos":
        return _mac().modifiers_down()
    if not IS_WINDOWS:
        return False
    state = ctypes.windll.user32.GetAsyncKeyState
    return any(state(vk) & 0x8000 for vk in MODIFIERS)


def clipboard_formats() -> list[tuple[int, str]] | None:
    """Formats on the Windows clipboard as (id, registered name or ""); None while it can't be opened (another app
    holds it open, or the session is locked)."""
    if not IS_WINDOWS:
        return []
    user32 = ctypes.windll.user32
    for attempt in range(3):  # clipboard managers open it for a moment after every change
        if user32.OpenClipboard(None):
            break
        if attempt < 2:
            time.sleep(0.03)
    else:
        return None
    try:
        formats, fmt = [], 0
        while True:
            fmt = user32.EnumClipboardFormats(fmt)
            if not fmt:
                break
            name = ""
            if fmt >= FIRST_REGISTERED_FORMAT:
                buffer = ctypes.create_unicode_buffer(256)
                if user32.GetClipboardFormatNameW(fmt, buffer, len(buffer)):
                    name = buffer.value
            formats.append((fmt, name))
        return formats
    finally:
        user32.CloseClipboard()


def restorable(formats: list[tuple[int, str]]) -> bool:
    """Whether clipboard content with these formats can be saved and put back exactly after a paste."""
    for fmt, name in formats:
        if fmt in RESTORABLE_FORMATS:
            continue
        if fmt >= FIRST_REGISTERED_FORMAT and name.lower() not in NOT_RESTORABLE_NAMES:
            continue
        return False
    return True


def snapshot(data: QMimeData | None) -> tuple[QMimeData, bool]:
    """Copy of the clipboard content, and whether the copy is complete (otherwise it mustn't replace the original)."""
    copy = QMimeData()
    if data is None:
        return copy, True
    for fmt in data.formats():
        if fmt.endswith(OLE_BOOKKEEPING):
            continue
        if fmt == QT_IMAGE_FORMAT:  # images only come back as a QImage, not as bytes
            image = data.imageData()
            if isinstance(image, QPixmap):
                image = image.toImage()
            if not isinstance(image, QImage) or image.isNull():
                return copy, False
            copy.setImageData(image)
            continue
        raw = data.data(fmt)
        if raw.isEmpty():
            return copy, False
        copy.setData(fmt, raw)
    return copy, True


class Paste:
    """Text Sidelight borrowed the clipboard for. :meth:`restore` puts the user's clipboard back once the paste is
    confirmed; :meth:`give_up` ends a paste that couldn't be."""

    def __init__(self, text: str, saved: QMimeData, *, sandboxed: bool = True) -> None:
        self.text = text
        self._saved = saved
        self.sandboxed = sandboxed  # the text went to a web page, which can't read the clipboard on its own
        self.restored = False

    def restore(self) -> None:
        """The paste landed: put the user's clipboard back (once)."""
        if self.restored:
            return
        self.restored = True
        clipboard = QGuiApplication.clipboard()
        if clipboard.text() != self.text:
            return  # the user copied something else in the meantime; keep it
        if self._saved.formats():
            self._saved.setData(NO_HISTORY_FORMAT, QByteArray(NO_HISTORY_DATA))  # not a new copy: keep it out of history
            clipboard.setMimeData(self._saved)
        else:
            clipboard.clear()

    def give_up(self) -> None:
        """The paste couldn't be confirmed, so Ctrl+V may still be waiting to be handled. A web page can hold it back
        until the user's own clipboard is back and then read that (a password, say), so for a page the clipboard keeps
        the pasted text. An app could read the clipboard whenever it likes anyway: for an app it comes back."""
        if self.sandboxed:
            self.restored = True
            return
        self.restore()


class Keyboard:
    """Paste text into the focused control of another application, then put the user's clipboard back."""

    def __init__(self, restore_fallback_ms: int = RESTORE_FALLBACK_MS) -> None:
        self.restore_fallback_ms = restore_fallback_ms

    @staticmethod
    def modifiers_down() -> bool:
        return modifiers_down()

    def paste(
        self,
        text: str,
        *,
        select_all: bool = False,
        to_end: bool = False,
        allowed: Callable[[], bool] = lambda: True,
        sandboxed: bool = True,
    ) -> Paste | None:
        """Put ``text`` on the clipboard and press Ctrl+V (Ctrl+A first with ``select_all``, Ctrl+End with ``to_end``).

        Returns None without pressing anything when the clipboard holds content that couldn't be put back exactly
        (files, Office objects), when the text can't be put on the clipboard, or when ``allowed()``, checked right
        before the keys go out, says no. Call ``restore()`` on the result once the paste has landed, or ``give_up()``
        when it can't be told; after a few seconds it gives up on its own. ``sandboxed``: the text goes to a web page
        (see :meth:`Paste.give_up`). On a Mac: ⌘A, ⌘↓ and ⌘V, with the whole pasteboard saved and put back.
        """
        if BACKEND == "macos":
            return _mac().paste(
                text, select_all=select_all, to_end=to_end, allowed=allowed, sandboxed=sandboxed,
                restore_fallback_ms=self.restore_fallback_ms,
            )
        formats = clipboard_formats()
        if formats is None or not restorable(formats):
            log.info("Not pasting: the clipboard holds content Sidelight couldn't put back exactly")
            return None
        clipboard = QGuiApplication.clipboard()
        saved, complete = snapshot(clipboard.mimeData())
        if not complete:
            log.info("Not pasting: part of the clipboard content can't be saved")
            return None
        data = QMimeData()
        data.setText(text)
        data.setData(NO_HISTORY_FORMAT, QByteArray(NO_HISTORY_DATA))
        clipboard.setMimeData(data)
        if clipboard.text() != text:  # another app held the clipboard open: Ctrl+V would paste the old content
            log.info("Not pasting: could not put the text on the clipboard")
            return None
        pending = Paste(text, saved, sandboxed=sandboxed)
        keys = (
            (chord_inputs(VK_CONTROL, VK_A) if select_all else [])
            + (chord_inputs(VK_CONTROL, VK_END) if to_end else [])
            + chord_inputs(VK_CONTROL, VK_V)
        )
        if not allowed() or not send_inputs(keys):
            pending.restore()  # no keys went out: nothing can paste the user's clipboard
            return None
        QTimer.singleShot(self.restore_fallback_ms, lambda: pending.give_up())  # a lambda keeps `pending` alive
        return pending


def copy_text(text: str, *, secret: bool = False) -> None:
    """Put ``text`` on the clipboard. A ``secret`` is kept out of Windows clipboard history and cloud sync (on a Mac:
    out of clipboard managers)."""
    if BACKEND == "macos" and _mac().copy_text(text, secret=secret):
        return
    clipboard = QGuiApplication.clipboard()
    if not secret:
        clipboard.setText(text)
        return
    data = QMimeData()
    data.setText(text)
    data.setData(NO_HISTORY_FORMAT, QByteArray(NO_HISTORY_DATA))  # kept out of clipboard history and sync
    clipboard.setMimeData(data)
