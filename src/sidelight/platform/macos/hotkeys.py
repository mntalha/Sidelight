"""Global hotkeys on a Mac with Carbon's ``RegisterEventHotKey`` (through ctypes): they need no permission, and
macOS delivers them to Sidelight's main thread whatever app is in front.

Hotkeys are written as on Windows ("Ctrl+Alt+R"): Ctrl is the Control key (⌃), Alt the Option key (⌥) and Win (or
Cmd) the Command key (⌘); :func:`sidelight.platform.hotkeys.hotkey_label` shows them the Mac way, "⌃⌥R".
"""

from __future__ import annotations

import ctypes
import itertools
import logging
import plistlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sidelight.platform.macos.input import hotkey_code

log = logging.getLogger(__name__)

CARBON = "/System/Library/Frameworks/Carbon.framework/Carbon"
SIGNATURE = int.from_bytes(b"SdLt", "big")
EVENT_CLASS_KEYBOARD = int.from_bytes(b"keyb", "big")
EVENT_HOTKEY_PRESSED = 5
PARAM_DIRECT_OBJECT = int.from_bytes(b"----", "big")
TYPE_HOTKEY_ID = int.from_bytes(b"hkid", "big")
HOTKEY_EXISTS = -9878  # eventHotKeyExistsErr: another app has it
EVENT_NOT_HANDLED = -9874  # eventNotHandledErr: Carbon passes the event on to the next handler
_ids = itertools.count(1)  # one count for every CarbonHotkeys: each sees the others' presses too
# Carbon modifier bits for Windows' MOD_ALT, MOD_CONTROL, MOD_SHIFT and MOD_WIN (see hotkeys.parse_hotkey).
CMD_KEY, SHIFT_KEY, OPTION_KEY, CONTROL_KEY = 0x0100, 0x0200, 0x0800, 0x1000
MODIFIERS = {0x0001: OPTION_KEY, 0x0002: CONTROL_KEY, 0x0004: SHIFT_KEY, 0x0008: CMD_KEY}


# macOS's own keyboard shortcuts (System Settings → Keyboard → Keyboard Shortcuts): keys macOS takes never reach an app.
SYMBOLIC_HOTKEYS = Path.home() / "Library" / "Preferences" / "com.apple.symbolichotkeys.plist"
INPUT_SOURCES = Path.home() / "Library" / "Preferences" / "com.apple.HIToolbox.plist"
NS_SHIFT, NS_CONTROL, NS_OPTION, NS_COMMAND = 1 << 17, 1 << 18, 1 << 19, 1 << 20  # NSEvent's modifier flags
NS_FLAGS = {SHIFT_KEY: NS_SHIFT, CONTROL_KEY: NS_CONTROL, OPTION_KEY: NS_OPTION, CMD_KEY: NS_COMMAND}
SPACE = 49  # kVK_Space
SYSTEM_SHORTCUTS = {  # the ones on by default that Sidelight's hotkeys can meet: (what it does, its keys)
    60: ("select the previous input source", (SPACE, NS_CONTROL)),
    61: ("select the next input source", (SPACE, NS_CONTROL | NS_OPTION)),  # ⌃⌥Space, Sidelight's default too
    64: ("show Spotlight", (SPACE, NS_COMMAND)),
    65: ("open a Finder search window", (SPACE, NS_COMMAND | NS_OPTION)),
}
INPUT_SOURCE_SHORTCUTS = {60, 61}  # they only work with two input sources or more


def _read_plist(path: Path) -> dict:
    try:
        with path.open("rb") as file:
            data = plistlib.load(file)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return {}
    return data if isinstance(data, dict) else {}


def symbolic_hotkeys() -> dict:
    """macOS's own shortcuts the user has changed or that macOS wrote down: {"61": {"enabled": …, "value": …}}."""
    entries = _read_plist(SYMBOLIC_HOTKEYS).get("AppleSymbolicHotKeys")
    return entries if isinstance(entries, dict) else {}


def input_sources() -> int:
    """How many keyboard layouts and input modes the user switches between."""
    sources = _read_plist(INPUT_SOURCES).get("AppleEnabledInputSources")
    kinds = ("Keyboard Layout", "Input Mode")
    return sum(1 for source in sources if isinstance(source, dict) and source.get("InputSourceKind") in kinds) if (
        isinstance(sources, list)) else 1


def system_shortcut(code: int, modifiers: int, *, shortcuts: dict | None = None, sources: int | None = None) -> str:
    """What macOS does itself with these keys (Carbon key code and modifier bits), "" when nothing: such a hotkey
    never reaches Sidelight."""
    flags = 0
    for carbon, ns in NS_FLAGS.items():
        if modifiers & carbon:
            flags |= ns
    wanted = (code, flags)
    shortcuts = symbolic_hotkeys() if shortcuts is None else shortcuts
    for number, entry in sorted(shortcuts.items(), key=lambda item: str(item[0])):
        if not number.isdigit() or int(number) in SYSTEM_SHORTCUTS or not isinstance(entry, dict):
            continue
        if entry.get("enabled") and _keys(entry) == wanted:
            return "do something of its own (System Settings → Keyboard → Keyboard Shortcuts)"
    for number, (what, keys) in SYSTEM_SHORTCUTS.items():
        entry = shortcuts.get(str(number))
        enabled, keys = (True, keys) if not isinstance(entry, dict) else (bool(entry.get("enabled")), _keys(entry))
        if not enabled or keys != wanted:
            continue
        if number in INPUT_SOURCE_SHORTCUTS and (input_sources() if sources is None else sources) < 2:
            continue
        return f"{what} (System Settings → Keyboard → Keyboard Shortcuts)"
    return ""


def _keys(entry: dict) -> tuple[int, int] | None:
    parameters = (entry.get("value") or {}).get("parameters") or []
    if len(parameters) < 3:
        return None
    return int(parameters[1]), int(parameters[2]) & (NS_SHIFT | NS_CONTROL | NS_OPTION | NS_COMMAND)


class EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


class EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)


def carbon_modifiers(modifiers: int) -> int:
    """Windows' MOD_* flags as Carbon's modifier bits."""
    bits = 0
    for flag, carbon in MODIFIERS.items():
        if modifiers & flag:
            bits |= carbon
    return bits


def load_carbon() -> Any:
    library = ctypes.CDLL(CARBON)
    library.GetApplicationEventTarget.restype = ctypes.c_void_p
    library.GetApplicationEventTarget.argtypes = []
    library.RegisterEventHotKey.restype = ctypes.c_int32
    library.RegisterEventHotKey.argtypes = [
        ctypes.c_uint32, ctypes.c_uint32, EventHotKeyID, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)
    ]
    library.UnregisterEventHotKey.restype = ctypes.c_int32
    library.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
    library.InstallEventHandler.restype = ctypes.c_int32
    library.InstallEventHandler.argtypes = [
        ctypes.c_void_p, HANDLER, ctypes.c_ulong, ctypes.POINTER(EventTypeSpec), ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    library.GetEventParameter.restype = ctypes.c_int32
    library.GetEventParameter.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    return library


class CarbonHotkeys:
    """Registers hotkeys; ``on_activated(action)`` runs on the main thread when one is pressed."""

    def __init__(self, on_activated: Callable[[str], None], carbon: Any = None) -> None:
        self._on_activated = on_activated
        self._carbon = carbon
        self._handler: Any = None  # the C callback: kept, or it would be freed while Carbon still calls it
        self._refs: dict[int, Any] = {}
        self._actions: dict[int, str] = {}

    def _library(self) -> Any:
        if self._carbon is None:
            self._carbon = load_carbon()
        return self._carbon

    def _install(self) -> None:
        if self._handler is not None:
            return
        carbon = self._library()

        def handle(_next_handler, event, _data) -> int:
            hotkey = EventHotKeyID()
            if carbon.GetEventParameter(
                event, PARAM_DIRECT_OBJECT, TYPE_HOTKEY_ID, None, ctypes.sizeof(hotkey), None, ctypes.byref(hotkey)
            ) != 0 or hotkey.signature != SIGNATURE or hotkey.id not in self._actions:
                return EVENT_NOT_HANDLED  # another CarbonHotkeys' (the Esc stop key's), or not Sidelight's
            try:
                self._on_activated(self._actions[hotkey.id])
            except Exception:  # noqa: BLE001 - an exception must never cross into Carbon
                log.exception("Hotkey handler failed")
            return 0

        self._handler = HANDLER(handle)
        spec = EventTypeSpec(EVENT_CLASS_KEYBOARD, EVENT_HOTKEY_PRESSED)
        ref = ctypes.c_void_p()
        status = carbon.InstallEventHandler(
            carbon.GetApplicationEventTarget(), self._handler, 1, ctypes.byref(spec), None, ctypes.byref(ref)
        )
        if status != 0:
            self._handler = None
            raise OSError(f"Carbon didn't take the hotkey handler ({status})")

    def start(self, parsed: list[tuple[str, str, int, int]]) -> tuple[dict[str, str], dict[str, str]]:
        """Register ``(action, text, modifiers, virtual key)``s; returns ({action: text} registered,
        {action: error})."""
        self.stop()
        registered: dict[str, str] = {}
        errors: dict[str, str] = {}
        try:
            self._install()
        except OSError as exc:
            return registered, {action: str(exc) for action, *_ in parsed}
        from sidelight.platform.hotkeys import hotkey_label

        carbon = self._library()
        target = carbon.GetApplicationEventTarget()
        for action, text, modifiers, vk in parsed:
            number = next(_ids)
            code, label = hotkey_code(vk), hotkey_label(text)
            if code is None:
                errors[action] = f"{label} has a key a Mac keyboard doesn't have"
                continue
            taken = system_shortcut(code, carbon_modifiers(modifiers))
            if taken:
                errors[action] = f"{label} is the macOS shortcut to {taken}"
                continue
            ref = ctypes.c_void_p()
            status = carbon.RegisterEventHotKey(
                code, carbon_modifiers(modifiers), EventHotKeyID(SIGNATURE, number), target, 0, ctypes.byref(ref)
            )
            if status == 0:
                self._refs[number] = ref
                self._actions[number] = action
                registered[action] = text
            elif status == HOTKEY_EXISTS:
                errors[action] = f"{label} is already used by another application"
            else:
                errors[action] = f"{label} couldn't be registered ({status})"
        return registered, errors

    def stop(self) -> None:
        if self._refs and self._carbon is not None:
            for ref in self._refs.values():
                self._carbon.UnregisterEventHotKey(ref)
        self._refs.clear()
        self._actions.clear()
