"""Global hotkeys on a Mac with Carbon's ``RegisterEventHotKey`` (through ctypes): they need no permission, and
macOS delivers them to Sidelight's main thread whatever app is in front.

Hotkeys are written as on Windows ("Ctrl+Alt+R"): Ctrl is the Control key (⌃), Alt the Option key (⌥) and Win (or
Cmd) the Command key (⌘); :func:`sidelight.platform.hotkeys.hotkey_label` shows them the Mac way, "⌃⌥R".
"""

from __future__ import annotations

import ctypes
import logging
from collections.abc import Callable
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
# Carbon modifier bits for Windows' MOD_ALT, MOD_CONTROL, MOD_SHIFT and MOD_WIN (see hotkeys.parse_hotkey).
CMD_KEY, SHIFT_KEY, OPTION_KEY, CONTROL_KEY = 0x0100, 0x0200, 0x0800, 0x1000
MODIFIERS = {0x0001: OPTION_KEY, 0x0002: CONTROL_KEY, 0x0004: SHIFT_KEY, 0x0008: CMD_KEY}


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
            ) == 0:
                action = self._actions.get(hotkey.id)
                if action:
                    try:
                        self._on_activated(action)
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
        carbon = self._library()
        target = carbon.GetApplicationEventTarget()
        for number, (action, text, modifiers, vk) in enumerate(parsed, start=1):
            code = hotkey_code(vk)
            if code is None:
                errors[action] = f"{text} has a key a Mac keyboard doesn't have"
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
                errors[action] = f"{text} is already used by another application"
            else:
                errors[action] = f"{text} couldn't be registered ({status})"
        return registered, errors

    def stop(self) -> None:
        if self._refs and self._carbon is not None:
            for ref in self._refs.values():
                self._carbon.UnregisterEventHotKey(ref)
        self._refs.clear()
        self._actions.clear()
