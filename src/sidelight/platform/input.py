"""Keyboard input and clipboard pasting used to fill fields in other applications."""

from __future__ import annotations

import ctypes
import logging
import time
from collections.abc import Callable
from ctypes import wintypes as wt

from PySide6.QtCore import QByteArray, QMimeData, QTimer
from PySide6.QtGui import QGuiApplication, QImage, QPixmap

from sidelight.platform.win32 import IS_WINDOWS

log = logging.getLogger(__name__)

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x10, 0x11, 0x12, 0x5B, 0x5C
VK_A, VK_V, VK_END = 0x41, 0x56, 0x23
MODIFIERS = (VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN)
# Registered clipboard format that keeps the temporary text out of Windows clipboard history and cloud sync.
NO_HISTORY_FORMAT = 'application/x-qt-windows-mime;value="ExcludeClipboardContentFromMonitorProcessing"'
NO_HISTORY_DATA = b"\x00\x00\x00\x00"
RESTORE_FALLBACK_MS = 4000  # normally the clipboard is put back as soon as the field shows the text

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


def click_at(x: int, y: int) -> bool:
    """A left click at physical point (x, y): puts the caret where the user clicked while picking a text box."""
    if not IS_WINDOWS:
        return False
    ctypes.windll.user32.SetCursorPos(x, y)
    events = []
    for flags in (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP):
        event = INPUT(type=INPUT_MOUSE)
        event.u.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
        events.append(event)
    return send_inputs(events)


def modifiers_down() -> bool:
    """True while Shift, Ctrl, Alt or Win is held (e.g. the user is still holding the hotkey)."""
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
    """Text Sidelight borrowed the clipboard for; :meth:`restore` puts the user's clipboard back (once)."""

    def __init__(self, text: str, saved: QMimeData) -> None:
        self.text = text
        self._saved = saved
        self.restored = False

    def restore(self) -> None:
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
    ) -> Paste | None:
        """Put ``text`` on the clipboard and press Ctrl+V (Ctrl+A first with ``select_all``, Ctrl+End with ``to_end``).

        Returns None without pressing anything when the clipboard holds content that couldn't be put back exactly
        (files, Office objects), when the text can't be put on the clipboard, or when ``allowed()``, checked right
        before the keys go out, says no. Call ``restore()`` on the result once the paste has landed; the clipboard is
        put back after a few seconds anyway.
        """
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
        pending = Paste(text, saved)
        keys = (
            (chord_inputs(VK_CONTROL, VK_A) if select_all else [])
            + (chord_inputs(VK_CONTROL, VK_END) if to_end else [])
            + chord_inputs(VK_CONTROL, VK_V)
        )
        if not allowed() or not send_inputs(keys):
            pending.restore()
            return None
        QTimer.singleShot(self.restore_fallback_ms, lambda: pending.restore())  # a lambda keeps `pending` alive
        return pending
