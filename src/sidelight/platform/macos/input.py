"""Mouse and keyboard input and the pasteboard on a Mac (Quartz events, AppKit's NSPasteboard), behind
:mod:`sidelight.platform.input`.

Keys are named as on Windows everywhere else in Sidelight ("ctrl+s", "enter"): here Ctrl shortcuts that edit or
command an app become ⌘ ones (⌘S, ⌘C, ⌘V…), Ctrl+arrows and Ctrl+Backspace move and delete by word with ⌥, and
Ctrl+Home/End go to the start and end of the document with ⌘↑/⌘↓; Ctrl+Tab stays ⌃Tab (the next tab). Posting events
to other apps needs the Accessibility permission: without it nothing is sent and the functions say so (False).

A key event carries a key's position, and the keyboard layout decides which character that key types (on a French
keyboard, the US "A" key types "q"), so letters and signs are pressed on the key that gives them in the layout in
use (:func:`layout_table`), as Windows' virtual keys do.
"""

from __future__ import annotations

import ctypes
import logging
import re
import threading
import time
from collections.abc import Callable
from functools import cache
from typing import Any

from sidelight.platform.macos import api, ax

log = logging.getLogger(__name__)

# macOS virtual key codes (kVK_…) for the keys Sidelight presses.
LETTERS = {
    "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06, "x": 0x07, "c": 0x08, "v": 0x09,
    "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F, "y": 0x10, "t": 0x11, "o": 0x1F, "u": 0x20, "i": 0x22,
    "p": 0x23, "l": 0x25, "j": 0x26, "k": 0x28, "n": 0x2D, "m": 0x2E,
}
DIGITS = {"1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16, "5": 0x17, "9": 0x19, "7": 0x1A, "8": 0x1C, "0": 0x1D}
FUNCTION_KEYS = {
    1: 0x7A, 2: 0x78, 3: 0x63, 4: 0x76, 5: 0x60, 6: 0x61, 7: 0x62, 8: 0x64, 9: 0x65, 10: 0x6D, 11: 0x67, 12: 0x6F,
    13: 0x69, 14: 0x6B, 15: 0x71, 16: 0x6A, 17: 0x40, 18: 0x4F, 19: 0x50, 20: 0x5A,
}
NAMED = {
    "enter": 0x24, "tab": 0x30, "space": 0x31, "backspace": 0x33, "esc": 0x35, "delete": 0x75, "home": 0x73,
    "end": 0x77, "pageup": 0x74, "pagedown": 0x79, "left": 0x7B, "right": 0x7C, "down": 0x7D, "up": 0x7E,
    "plus": 0x18, "minus": 0x1B, ";": 0x29, "=": 0x18, ",": 0x2B, "-": 0x1B, ".": 0x2F, "/": 0x2C, "`": 0x32,
    "[": 0x21, "\\": 0x2A, "]": 0x1E, "'": 0x27,
}
# Windows' virtual-key codes (what sidelight.platform.hotkeys.parse_hotkey gives) as macOS key codes.
VK_NAMES = {
    0x0D: "enter", 0x09: "tab", 0x20: "space", 0x08: "backspace", 0x1B: "esc", 0x2E: "delete", 0x24: "home",
    0x23: "end", 0x21: "pageup", 0x22: "pagedown", 0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down",
    0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]",
    0xDE: "'",
}
# CGEventFlags
SHIFT, CONTROL, OPTION, COMMAND = 0x00020000, 0x00040000, 0x00080000, 0x00100000
MODIFIER_FLAGS = {"shift": SHIFT, "ctrl": CONTROL, "alt": OPTION, "win": COMMAND}
WORD_KEYS = {"left", "right", "backspace", "delete"}  # Ctrl+these: by word on Windows, ⌥ on a Mac
DOCUMENT_ENDS = {"home": "up", "end": "down"}  # Ctrl+Home/End: ⌘↑/⌘↓
STAY_CONTROL = {"tab"}  # Ctrl+Tab and Ctrl+Shift+Tab switch tabs with ⌃ on a Mac too
SAME_AS = {("ctrl", "y"): (("win", "shift"), "z"), ("alt", "f4"): (("win",), "w")}  # redo; close the window
LINES_PER_NOTCH = 3
PASTEBOARD_STRING = "public.utf8-plain-text"
TRANSIENT = "org.nspasteboard.TransientType"  # clipboard managers leave it out of their history
CONCEALED = "org.nspasteboard.ConcealedType"  # …and don't show it (a secret)
RESTORE_FALLBACK_MS = 4000
CARBON = "/System/Library/Frameworks/Carbon.framework/Carbon"
CORE_FOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
KEY_ACTION_DISPLAY, NO_DEAD_KEYS, COMMAND_STATE = 3, 1, 0x100 >> 8  # UCKeyTranslate's; cmdKey as it takes it

_layouts: dict[bool, dict[str, int]] = {}  # the layout last read on the main thread: {with ⌘: {character: key}}


def layout_table(command: bool) -> dict[str, int]:
    """{character: key code} of the keyboard layout in use, typed with ⌘ (``command``: how shortcuts are matched,
    "Dvorak - QWERTY ⌘" included) or alone; {} when it can't be read (then US positions are used). macOS's input
    sources may only be read on the main thread: elsewhere it's the layout read there last."""
    if threading.current_thread() is threading.main_thread():
        try:
            _layouts[command] = _read_layout(command)
        except Exception:  # noqa: BLE001 - never let this keep a key from going out
            log.debug("keyboard layout unreadable", exc_info=True)
    return _layouts.get(command) or {}


@cache
def _layout_api() -> tuple[Any, Any]:
    carbon, core = ctypes.CDLL(CARBON), ctypes.CDLL(CORE_FOUNDATION)
    carbon.TISCopyCurrentKeyboardLayoutInputSource.restype = ctypes.c_void_p
    carbon.TISCopyCurrentKeyboardLayoutInputSource.argtypes = []
    carbon.TISGetInputSourceProperty.restype = ctypes.c_void_p
    carbon.TISGetInputSourceProperty.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    carbon.LMGetKbdType.restype = ctypes.c_uint8
    carbon.LMGetKbdType.argtypes = []
    carbon.UCKeyTranslate.restype = ctypes.c_int32
    carbon.UCKeyTranslate.argtypes = [
        ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32), ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_uint16),
    ]
    core.CFDataGetBytePtr.restype = ctypes.c_void_p
    core.CFDataGetBytePtr.argtypes = [ctypes.c_void_p]
    core.CFRelease.argtypes = [ctypes.c_void_p]
    return carbon, core


def _read_layout(command: bool) -> dict[str, int]:
    carbon, core = _layout_api()
    source = carbon.TISCopyCurrentKeyboardLayoutInputSource()
    if not source:
        return {}
    try:
        key = ctypes.c_void_p.in_dll(carbon, "kTISPropertyUnicodeKeyLayoutData").value
        data = carbon.TISGetInputSourceProperty(source, key)
        layout = core.CFDataGetBytePtr(data) if data else None
        if not layout:
            return {}
        kind, table = carbon.LMGetKbdType(), {}
        for code in range(128):
            dead, length, chars = ctypes.c_uint32(0), ctypes.c_ulong(0), (ctypes.c_uint16 * 4)()
            status = carbon.UCKeyTranslate(
                layout, code, KEY_ACTION_DISPLAY, COMMAND_STATE if command else 0, kind, NO_DEAD_KEYS,
                ctypes.byref(dead), 4, ctypes.byref(length), chars,
            )
            if status == 0 and length.value == 1 and chr(chars[0]).isprintable() and not chr(chars[0]).isspace():
                table.setdefault(chr(chars[0]).lower(), code)  # the main keys come before the keypad's
        return table
    finally:
        core.CFRelease(source)


def key_code(name: str, *, command: bool = False) -> int | None:
    """The macOS key code of a key named as Sidelight names keys ("a", "7", "f5", "enter", "pageup", "/"…): a letter or
    a sign on the key that types it in the layout in use (with ⌘ when ``command``)."""
    if len(name) == 1 and (code := layout_table(command).get(name)) is not None:
        return code
    if name in LETTERS:
        return LETTERS[name]
    if name in DIGITS:
        return DIGITS[name]
    if m := re.fullmatch(r"f([1-9]|1\d|20)", name):
        return FUNCTION_KEYS[int(m.group(1))]
    return NAMED.get(name)


def mac_keys(modifiers: tuple[str, ...], key: str) -> tuple[int, int] | None:
    """(key code, event flags) that do on a Mac what ``modifiers`` + ``key`` do on Windows; None for a key a Mac
    keyboard hasn't (Insert, the menu key, Print Screen…)."""
    mods = set(modifiers)
    for (mod, name), (new_mods, new_key) in SAME_AS.items():
        if mods == {mod} and key == name:
            mods, key = set(new_mods), new_key
    if "ctrl" in mods and key not in STAY_CONTROL:
        mods.discard("ctrl")
        if key in WORD_KEYS:
            mods.add("alt")
        elif key in DOCUMENT_ENDS:
            mods.add("win")
            key = DOCUMENT_ENDS[key]
        else:
            mods.add("win")
    code = key_code(key, command="win" in mods)
    if code is None:
        return None
    flags = 0
    for mod in mods:
        flags |= MODIFIER_FLAGS[mod]
    return code, flags


def hotkey_code(vk: int) -> int | None:
    """A Windows virtual-key code (from :func:`sidelight.platform.hotkeys.parse_hotkey`) as a macOS key code."""
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        return key_code(chr(vk).lower())  # the key labelled with it, as Windows' virtual keys are
    if 0x70 <= vk <= 0x83:
        return FUNCTION_KEYS.get(vk - 0x70 + 1)
    name = VK_NAMES.get(vk)
    return NAMED.get(name) if name else None


# ---- posting events ------------------------------------------------------------------------------------------------


def _post(*events: Any) -> None:
    quartz = api.quartz()
    for event in events:
        quartz.CGEventPost(quartz.kCGHIDEventTap, event)


def _allowed() -> bool:
    if not ax.trusted():
        log.info("Not sending input: Sidelight isn't allowed in Privacy & Security → Accessibility")
        return False
    return True


def _key_events(code: int, flags: int) -> list[Any]:
    quartz = api.quartz()
    source = quartz.CGEventSourceCreate(quartz.kCGEventSourceStateHIDSystemState)
    events = []
    for down in (True, False):
        event = quartz.CGEventCreateKeyboardEvent(source, code, down)
        quartz.CGEventSetFlags(event, flags)
        events.append(event)
    return events


def press(code: int, flags: int = 0) -> bool:
    """Press and release one key with the modifiers in ``flags``."""
    if not _allowed():
        return False
    _post(*_key_events(code, flags))
    return True


def press_keys(combo: Any) -> bool:
    """Press a :class:`sidelight.platform.input.KeyCombo` the Mac way (see :func:`mac_keys`)."""
    keys = mac_keys(combo.modifiers, combo.key)
    if keys is None:
        log.info("%s has no key on a Mac", combo.label)
        return False
    return press(*keys)


def _move(x: float, y: float) -> Any:
    quartz = api.quartz()
    point = quartz.CGPointMake(float(x), float(y))
    _post(quartz.CGEventCreateMouseEvent(None, quartz.kCGEventMouseMoved, point, quartz.kCGMouseButtonLeft))
    return point


def mouse_click(x: int, y: int, *, button: str = "left", count: int = 1) -> bool:
    """Move the pointer to (x, y) (points) and click there; ``count`` 2 is a double click."""
    if not _allowed():
        return False
    quartz = api.quartz()
    point = _move(x, y)
    if button == "right":
        kinds, cg_button = (quartz.kCGEventRightMouseDown, quartz.kCGEventRightMouseUp), quartz.kCGMouseButtonRight
    else:
        kinds, cg_button = (quartz.kCGEventLeftMouseDown, quartz.kCGEventLeftMouseUp), quartz.kCGMouseButtonLeft
    for click in range(1, max(1, count) + 1):
        for kind in kinds:
            event = quartz.CGEventCreateMouseEvent(None, kind, point, cg_button)
            quartz.CGEventSetIntegerValueField(event, quartz.kCGMouseEventClickState, click)
            _post(event)
    return True


def click_at(x: int, y: int) -> bool:
    return mouse_click(x, y)


def scroll_at(x: int, y: int, *, notches: int, horizontal: bool = False) -> bool:
    """Scroll over (x, y): positive ``notches`` scroll down (or right), three lines a notch as on Windows."""
    if not notches or not _allowed():
        return False
    quartz = api.quartz()
    point = _move(x, y)
    lines = -int(notches) * LINES_PER_NOTCH  # a Mac counts towards the top (and the left) as positive
    if horizontal:
        event = quartz.CGEventCreateScrollWheelEvent2(None, quartz.kCGScrollEventUnitLine, 2, 0, lines, 0)
    else:
        event = quartz.CGEventCreateScrollWheelEvent2(None, quartz.kCGScrollEventUnitLine, 1, lines, 0, 0)
    quartz.CGEventSetLocation(event, point)
    _post(event)
    return True


def type_text(text: str) -> bool:
    """Type ``text`` as key presses carrying the characters themselves (any language, emoji included)."""
    if not text or not _allowed():
        return False
    quartz = api.quartz()
    source = quartz.CGEventSourceCreate(quartz.kCGEventSourceStateHIDSystemState)
    chunk: list[str] = []

    def flush() -> None:
        piece = "".join(chunk)
        units = len(piece.encode("utf-16-le")) // 2
        for down in (True, False):
            event = quartz.CGEventCreateKeyboardEvent(source, 0, down)
            quartz.CGEventKeyboardSetUnicodeString(event, units, piece)
            _post(event)
        chunk.clear()

    for character in text:
        chunk.append(character)
        if len(chunk) >= 16:  # events carry 20 UTF-16 units at most
            flush()
    if chunk:
        flush()
    return True


def modifiers_down() -> bool:
    """True while ⇧, ⌃, ⌥ or ⌘ is held (the user is still holding the hotkey, say)."""
    try:
        quartz = api.quartz()
        flags = int(quartz.CGEventSourceFlagsState(quartz.kCGEventSourceStateCombinedSessionState))
    except Exception:  # noqa: BLE001
        return False
    return bool(flags & (SHIFT | CONTROL | OPTION | COMMAND))


# ---- the pasteboard ------------------------------------------------------------------------------------------------


def _pasteboard() -> Any:
    return api.appkit().NSPasteboard.generalPasteboard()


def save_pasteboard(board: Any) -> list[list[tuple[str, bytes]]] | None:
    """Everything on the pasteboard, item by item, as (type, data); None when part of it can't be read now (data an
    app only promised), so it couldn't be put back exactly."""
    saved = []
    for item in board.pasteboardItems() or []:
        entries = []
        for kind in item.types() or []:
            data = item.dataForType_(kind)
            if data is None:
                return None
            entries.append((str(kind), bytes(data)))
        saved.append(entries)
    return saved


def restore_pasteboard(board: Any, saved: list[list[tuple[str, bytes]]]) -> None:
    """Put back what :func:`save_pasteboard` saved, marked so clipboard managers don't count it as a new copy."""
    appkit = api.appkit()
    board.clearContents()
    items = []
    for entries in saved:
        item = appkit.NSPasteboardItem.alloc().init()
        for kind, data in entries:
            item.setData_forType_(appkit.NSData.dataWithBytes_length_(data, len(data)), kind)
        item.setData_forType_(appkit.NSData.data(), TRANSIENT)
        items.append(item)
    if items:
        board.writeObjects_(items)


def put_text(board: Any, text: str, *, marker: str = TRANSIENT) -> int:
    """Put ``text`` on the pasteboard (with ``marker``, so clipboard managers leave it alone); its change count, or
    -1 when it didn't take."""
    appkit = api.appkit()
    board.clearContents()
    item = appkit.NSPasteboardItem.alloc().init()
    item.setString_forType_(text, PASTEBOARD_STRING)
    item.setData_forType_(appkit.NSData.data(), marker)
    if not board.writeObjects_([item]) or board.stringForType_(PASTEBOARD_STRING) != text:
        return -1
    return int(board.changeCount())


def copy_text(text: str, *, secret: bool = False) -> bool:
    """Copy ``text``; a ``secret`` is kept out of clipboard managers' history."""
    try:
        return put_text(_pasteboard(), text, marker=CONCEALED if secret else TRANSIENT) >= 0
    except Exception:  # noqa: BLE001
        log.debug("copy failed", exc_info=True)
        return False


class MacPaste:
    """Text Sidelight borrowed the pasteboard for (see :class:`sidelight.platform.input.Paste`)."""

    def __init__(self, text: str, saved: list[list[tuple[str, bytes]]], change: int, *, sandboxed: bool = True) -> None:
        self.text = text
        self._saved = saved
        self._change = change
        self.sandboxed = sandboxed
        self.restored = False

    def restore(self) -> None:
        """The paste landed: put the user's clipboard back (once), unless they copied something else meanwhile."""
        if self.restored:
            return
        self.restored = True
        board = _pasteboard()
        if int(board.changeCount()) != self._change:
            return
        if self._saved:
            restore_pasteboard(board, self._saved)
        else:
            board.clearContents()

    def give_up(self) -> None:
        """See :meth:`sidelight.platform.input.Paste.give_up`: a web page keeps the pasted text."""
        if self.sandboxed:
            self.restored = True
            return
        self.restore()


def paste(
    text: str,
    *,
    select_all: bool = False,
    to_end: bool = False,
    allowed: Callable[[], bool] = lambda: True,
    sandboxed: bool = True,
    restore_fallback_ms: int = RESTORE_FALLBACK_MS,
) -> MacPaste | None:
    """Put ``text`` on the pasteboard and press ⌘V (⌘A first with ``select_all``, ⌘↓ with ``to_end``), as
    :meth:`sidelight.platform.input.Keyboard.paste` does on Windows; None when nothing was pressed."""
    if not _allowed():
        return None
    try:
        board = _pasteboard()
        saved = save_pasteboard(board)
        if saved is None:
            log.info("Not pasting: the clipboard holds content Sidelight couldn't put back exactly")
            return None
        change = put_text(board, text)
    except Exception:  # noqa: BLE001
        log.info("Not pasting: the pasteboard couldn't be used", exc_info=True)
        return None
    if change < 0:
        log.info("Not pasting: could not put the text on the clipboard")
        return None
    pending = MacPaste(text, saved, change, sandboxed=sandboxed)
    keys = ([(key_code("a", command=True), COMMAND)] if select_all else []) + (
        [(NAMED["down"], COMMAND)] if to_end else [])
    if not allowed():
        pending.restore()  # no keys went out: nothing can paste the user's clipboard
        return None
    for code, flags in [*keys, (key_code("v", command=True), COMMAND)]:
        _post(*_key_events(code, flags))
        time.sleep(0.01)
    try:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(restore_fallback_ms, lambda: pending.give_up())  # a lambda keeps `pending` alive
    except Exception:  # noqa: BLE001 - no Qt event loop: the caller restores it
        pass
    return pending
