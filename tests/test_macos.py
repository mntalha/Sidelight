"""The macOS backend, with pyobjc faked: window lists and hit-testing, screens and coordinates, keys and hotkeys,
the Accessibility API's elements as Sidelight's fields and controls, pasting, permissions and what works without them.
These run on every OS (nothing here needs a Mac)."""

from __future__ import annotations

import ctypes
import os
import sys
import threading
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt

from sidelight.actions.fill import FieldFiller
from sidelight.config import CaptureSettings
from sidelight.geometry import Rect
from sidelight.platform import capabilities
from sidelight.platform.hotkeys import hotkey_label, parse_hotkey
from sidelight.platform.input import parse_keys
from sidelight.platform.macos import accessibility as mac_ax
from sidelight.platform.macos import api, ax, permissions
from sidelight.platform.macos import desktop as mac
from sidelight.platform.macos import hotkeys as mac_hotkeys
from sidelight.platform.macos import input as mac_input

OWN_PID = os.getpid()


def entry(number, pid, owner, rect, *, layer=0, name=None, alpha=1.0, onscreen=True):
    x, y, w, h = rect
    data = {
        "kCGWindowNumber": number, "kCGWindowOwnerPID": pid, "kCGWindowOwnerName": owner, "kCGWindowLayer": layer,
        "kCGWindowBounds": {"X": x, "Y": y, "Width": w, "Height": h}, "kCGWindowAlpha": alpha,
    }
    if onscreen:
        data["kCGWindowIsOnscreen"] = True  # Quartz leaves it out for a window off the screen
    if name is not None:
        data["kCGWindowName"] = name
    return data


# What Quartz listed on a Mac with a Retina screen and a TV to its right (front to back), as in a real session.
SCREEN = [
    entry(2, 637, "Window Server", (596, 361, 28, 40), layer=2147483630),  # the cursor
    entry(34563, 637, "Window Server", (1470, 0, 1920, 30), layer=24, name="Menubar"),
    entry(49, 1285, "Dock", (0, 0, 1470, 956), layer=20),  # the Dock's layer over the whole main screen
    entry(500, 300, "TextEdit", (300, 200, 300, 120), layer=101),  # an open menu of TextEdit
    entry(33011, 58836, "Code", (0, 33, 1470, 841)),
    entry(31286, 34275, "Google Chrome", (1470, 30, 1920, 1050), name="Inbox – Gmail"),
    entry(33719, 48719, "Safari", (8, 33, 1450, 837)),
    entry(700, 300, "TextEdit", (100, 100, 600, 400), alpha=0.0),  # an invisible helper window
    entry(40, 300, "TextEdit", (2, 2, 4, 4)),  # too small to be a window
]


class FakeQuartz:
    """Quartz's window list (and the events posted, for the input tests)."""

    kCGEventSourceStateCombinedSessionState = 0
    kCGEventSourceStateHIDSystemState = 1
    kCGMouseButtonLeft, kCGMouseButtonRight = 0, 1
    kCGEventLeftMouseDown, kCGEventLeftMouseUp, kCGEventRightMouseDown, kCGEventRightMouseUp = 1, 2, 3, 4
    kCGEventMouseMoved = 5
    kCGMouseEventClickState = 1
    kCGHIDEventTap = 0
    kCGScrollEventUnitLine = 1

    def __init__(self, windows=(), *, clicks=0, button_down=False, flags=0):
        self.windows = list(windows)
        self.posted: list[dict] = []
        self.clicks = clicks
        self.button_down = button_down
        self.flags = flags
        self.screen_recording = False

    def CGWindowListCopyWindowInfo(self, options, number):  # noqa: N802 - pyobjc's names
        if options & mac.JUST_THIS:  # as on a Mac: only a window that's on the screen
            return [w for w in self.windows if w["kCGWindowNumber"] == number and w.get("kCGWindowIsOnscreen")]
        if options & 1:  # on screen only
            return [w for w in self.windows if w.get("kCGWindowIsOnscreen", False)]
        return list(self.windows)

    def CGWindowListCreateDescriptionFromArray(self, numbers):  # noqa: N802
        return [w for w in self.windows if w["kCGWindowNumber"] in numbers]

    def CGEventCreate(self, source):  # noqa: N802
        return None

    def CGEventGetLocation(self, event):  # noqa: N802
        return SimpleNamespace(x=640.4, y=-99.6)

    def CGEventSourceButtonState(self, state, button):  # noqa: N802
        return self.button_down

    def CGEventSourceCounterForEventType(self, state, kind):  # noqa: N802
        return self.clicks

    def CGEventSourceFlagsState(self, state):  # noqa: N802
        return self.flags

    def CGEventSourceCreate(self, state):  # noqa: N802
        return "source"

    def CGEventCreateKeyboardEvent(self, source, code, down):  # noqa: N802
        return {"kind": "key", "code": code, "down": down, "flags": 0, "text": None}

    def CGEventSetFlags(self, event, flags):  # noqa: N802
        event["flags"] = flags

    def CGEventKeyboardSetUnicodeString(self, event, length, text):  # noqa: N802
        event["text"], event["length"] = text, length

    def CGPointMake(self, x, y):  # noqa: N802
        return (x, y)

    def CGEventCreateMouseEvent(self, source, kind, point, button):  # noqa: N802
        return {"kind": "mouse", "type": kind, "at": point, "button": button, "clicks": 0}

    def CGEventSetIntegerValueField(self, event, field, value):  # noqa: N802
        event["clicks"] = value

    def CGEventCreateScrollWheelEvent2(self, source, units, count, wheel1, wheel2, wheel3):  # noqa: N802
        return {"kind": "scroll", "wheel": (wheel1, wheel2), "count": count}

    def CGEventSetLocation(self, event, point):  # noqa: N802
        event["at"] = point

    def CGEventPost(self, tap, event):  # noqa: N802
        self.posted.append(event)

    def CGPreflightScreenCaptureAccess(self):  # noqa: N802
        return self.screen_recording

    def CGRequestScreenCaptureAccess(self):  # noqa: N802
        return False


@pytest.fixture
def quartz(monkeypatch):
    fake = FakeQuartz(SCREEN)
    monkeypatch.setattr(api, "quartz", lambda: fake)
    monkeypatch.setattr(ax, "trusted", lambda prompt=False: False)  # no Accessibility permission unless a test says
    mac._ax_titles.clear()
    return fake


# ---- windows ----------------------------------------------------------------------------------------------------------


def test_the_window_list_is_read_front_to_back_and_odd_entries_are_skipped():
    windows = mac.parse([*SCREEN, {"kCGWindowNumber": 9}, {"no": "bounds"}])
    assert [w.number for w in windows] == [e["kCGWindowNumber"] for e in SCREEN]
    chrome = windows[5]
    assert (chrome.pid, chrome.owner, chrome.name, chrome.rect) == (34275, "Google Chrome", "Inbox – Gmail",
                                                                   Rect(1470, 30, 1920, 1050))


def test_what_shows_at_a_point_is_the_front_app_window_not_the_dock_or_menu_bar(quartz):
    windows = mac.parse(SCREEN)
    assert mac.window_at(windows, 700, 500) == 33011  # Code, though the Dock's layer covers the whole screen
    assert mac.window_at(windows, 350, 250) == 500  # TextEdit's open menu is in front of it
    assert mac.window_at(windows, 2000, 10) == 0  # the TV's menu bar isn't an app's window
    assert mac.window_at(windows, 2000, 40) == 31286
    assert mac.window_at(windows, 700, 500, see_through={33011}) == 33719  # Sidelight's overlays: looked through
    assert mac.window_at(windows, 5000, 5000) == 0
    own = mac.parse([entry(9, OWN_PID, "Python", (600, 400, 200, 100), layer=25), *SCREEN])
    assert mac.window_at(own, 650, 450, own_pid=OWN_PID) == 9  # Sidelight's own window, whatever its level
    assert mac.root_window_at(700, 500) == 33011


def test_app_windows_take_the_apps_name_when_their_titles_cant_be_read(quartz):
    windows = mac.top_level_windows(exclude_pid=48719)  # without Sidelight's own (here: Safari's) windows
    assert [(w.hwnd, w.title, w.class_name) for w in windows] == [
        (500, "", "menu"), (33011, "Code", "window"), (31286, "Inbox – Gmail", "window"),
    ]
    assert mac.window_title(31286) == "Inbox – Gmail" and mac.window_rect(33011) == Rect(0, 33, 1470, 841)
    assert mac.window_pid(31286) == 34275 and mac.is_window(33011) and not mac.is_window(123)
    assert mac.root_of(33011) == 33011 and mac.window_rect(123) is None


def test_titles_come_from_the_accessibility_api_without_screen_recording(quartz, monkeypatch):
    monkeypatch.setattr(ax, "trusted", lambda prompt=False: True)
    window = FakeNode("AXWindow", title="notes.txt — Edited", frame=Rect(0, 33, 1470, 841), pid=58836)
    monkeypatch.setattr(ax, "application", lambda pid: FakeNode("AXApplication", windows=[window] if pid == 58836 else []))
    assert mac.window_title(33011) == "notes.txt — Edited"


def test_a_sheet_belongs_to_the_window_it_hangs_from():
    windows = mac.parse([
        entry(2, 10, "Pages", (420, 160, 400, 200)),  # the "Save changes?" sheet
        entry(1, 10, "Pages", (300, 100, 800, 600)),
        entry(3, 11, "Mail", (0, 0, 1400, 900)),
    ])
    assert mac.owner_of(windows, 2) == 1 and mac.owner_of(windows, 1) == 0 and mac.owner_of(windows, 3) == 0


def test_a_minimized_window_is_off_the_screen_and_still_found(quartz):
    quartz.windows.append(entry(900, 48719, "Safari", (8, 33, 1450, 837), name="Docs", onscreen=False))
    window = mac._info(900)
    assert window is not None and not window.onscreen and window.owner == "Safari"
    assert all(w.onscreen for w in mac.parse(SCREEN))
    assert 900 not in [w.number for w in mac._windows(mac.ON_SCREEN)]


def test_sidelights_click_through_lines_are_seen_through(quartz, monkeypatch):
    quartz.windows.insert(0, entry(5000, OWN_PID, "Python", (0, 0, 1470, 956), layer=3))  # a line over the screen
    assert mac.root_window_at(700, 500) == 5000
    monkeypatch.setattr(mac, "_click_through", {5000})
    assert mac.root_window_at(700, 500) == 33011  # what's under it, as on Windows


def test_a_chromium_browser_is_moved_without_its_animations(monkeypatch):
    calls = []

    class Window:
        def pid(self):
            return 31286

        def set(self, name, value):
            calls.append((name, value))

    class Browser:
        def get(self, name):
            return name == "AXEnhancedUserInterface"  # on: Sidelight woke it to read its page

        def set(self, name, value):
            calls.append(("app", name, value))

    monkeypatch.setattr(ax, "application", lambda pid: Browser())
    mac._move(Window(), Rect(10, 20, 300, 400))
    assert calls[0] == ("app", "AXEnhancedUserInterface", False) and calls[-1] == ("app", "AXEnhancedUserInterface", True)
    assert calls[1:-1] == [("AXPosition", (10.0, 20.0)), ("AXSize", (300.0, 400.0)), ("AXPosition", (10.0, 20.0))]


def test_sidelight_never_asks_its_own_windows_through_the_accessibility_api(monkeypatch):
    class App(ax.Node):
        __slots__ = ("number", "focus")

        def __init__(self, number, focus=None):
            super().__init__(f"app{number}")
            self.number, self.focus = number, focus

        def pid(self):
            return self.number

        def get(self, name, default=None):
            return self.focus if name == "AXFocusedUIElement" else default

    box, front = ax.Node("box"), {}
    monkeypatch.setattr(ax, "system", lambda: SimpleNamespace(get=lambda name: front["app"]))
    front["app"] = App(OWN_PID, box)
    assert ax.focused() is None  # Sidelight's panel has the keyboard: macOS would answer on this worker thread
    front["app"] = App(300, box)
    assert ax.focused() is box
    asked = []
    services = SimpleNamespace(AXUIElementCreateApplication=lambda pid: f"app{pid}",
                               AXUIElementCopyElementAtPosition=lambda *args: asked.append(args) or (0, "button"))
    monkeypatch.setattr(ax, "_ax", lambda: services)
    assert ax.element_at(5, 5, OWN_PID) is None and asked == []
    assert ax.element_at(5, 5, 300) == ax.Node("button") and asked[0][0] == "app300"  # only that app's windows


def test_the_front_window_is_the_active_apps(quartz, monkeypatch):
    front = SimpleNamespace(processIdentifier=lambda: 34275)
    workspace = SimpleNamespace(frontmostApplication=lambda: front)
    monkeypatch.setattr(api, "appkit", lambda: SimpleNamespace(
        NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace),
        NSRunningApplication=SimpleNamespace(runningApplicationWithProcessIdentifier_=lambda pid: None),
    ))
    assert mac.foreground_window() == 31286


def test_system_settings_and_password_managers_are_off_limits(monkeypatch):
    apps = {1: ("com.apple.systempreferences", "System Settings"), 2: ("com.agilebits.onepassword7", "1Password 7"),
            3: ("com.apple.TextEdit", "TextEdit"), 4: ("com.apple.keychainaccess", "Keychain Access")}

    def running(pid):
        bundle, name = apps[pid]
        return SimpleNamespace(bundleIdentifier=lambda: bundle, localizedName=lambda: name)

    monkeypatch.setattr(mac, "_running_app", running)
    assert "System Settings" in mac.protected_app(1) and "never works in it" in mac.protected_app(2)
    assert mac.protected_app(3) == "" and mac.protected_app(4)
    assert mac.process_name(3) == "TextEdit"
    assert mac.process_elevated(12345) is False  # "runs as administrator" means nothing for a Mac app


def test_the_pointer_and_clicks_between_two_looks(quartz):
    assert mac.cursor_pos() == (640, -100)  # a screen above the main one: negative points
    mac._clicks = None
    quartz.clicks = 7
    assert mac.mouse_button_state() == (False, False)
    quartz.clicks, quartz.button_down = 8, False
    assert mac.mouse_button_state() == (False, True)  # a quick click came and went in between
    quartz.button_down = True
    assert mac.mouse_button_state() == (True, False)


def test_making_room_moves_the_window_through_the_accessibility_api_and_puts_it_back(quartz, monkeypatch):
    monkeypatch.setattr(ax, "trusted", lambda prompt=False: True)
    window = FakeNode("AXWindow", title="Docs", frame=Rect(0, 33, 1470, 841), pid=58836)

    def moved(name, value):
        x, y = window.attrs["AXPosition"]
        w, h = window.attrs["AXSize"]
        if name == "AXPosition":
            x, y = value
        else:
            w, h = value
        quartz.windows = [e if e["kCGWindowNumber"] != 33011 else entry(33011, 58836, "Code", (x, y, w, h))
                          for e in quartz.windows]
        return True

    window.on_set = moved
    monkeypatch.setattr(ax, "application", lambda pid: FakeNode("AXApplication", windows=[window]))
    saved = mac.make_room(33011, Rect(0, 33, 1000, 841))
    assert saved is not None and saved.outer == Rect(0, 33, 1470, 841) and saved.moved_to == Rect(0, 33, 1000, 841)
    assert mac.still_moved(saved)
    assert mac.restore_window(saved) and mac.window_rect(33011) == Rect(0, 33, 1470, 841)
    window.attrs["AXFullScreen"] = True
    assert mac.make_room(33011, Rect(0, 33, 1000, 841)) is None  # a full-screen window keeps its own Space


# ---- screens and coordinates ------------------------------------------------------------------------------------------


def test_appkit_screens_are_turned_into_top_left_coordinates_like_quartz_and_qt():
    main = ((0.0, 0.0), (1470.0, 956.0))
    frames = [
        (main, ((0.0, 86.0), (1470.0, 837.0)), "Built-in Retina Display"),  # menu bar 33 pt, Dock 86 pt
        (((1470.0, -124.0), (1920.0, 1080.0)), ((1470.0, -124.0), (1920.0, 1050.0)), "TV"),  # right, tops aligned
        (((-2560.0, 0.0), (2560.0, 1440.0)), ((-2560.0, 0.0), (2560.0, 1415.0)), ""),  # left, bottoms aligned
        (((0.0, 956.0), (1920.0, 1080.0)), ((0.0, 956.0), (1920.0, 1080.0)), "Above"),  # above the main one
    ]
    main_info, tv, left, above = mac.screen_rects(frames)
    assert main_info.primary and main_info.rect == Rect(0, 0, 1470, 956) and main_info.work == Rect(0, 33, 1470, 837)
    assert tv.rect == Rect(1470, 0, 1920, 1080) and tv.work == Rect(1470, 30, 1920, 1050) and not tv.primary
    assert left.rect == Rect(-2560, -484, 2560, 1440) and left.device == "Display 3"
    assert above.rect == Rect(0, -1080, 1920, 1080)


def test_monitors_come_from_appkit(monkeypatch):
    def rect(x, y, w, h):
        return SimpleNamespace(origin=SimpleNamespace(x=x, y=y), size=SimpleNamespace(width=w, height=h))

    screens = [
        SimpleNamespace(frame=lambda: rect(0, 0, 1470, 956), visibleFrame=lambda: rect(0, 86, 1470, 837),
                        localizedName=lambda: "Built-in Retina Display"),
        SimpleNamespace(frame=lambda: rect(1470, -124, 1920, 1080), visibleFrame=lambda: rect(1470, -124, 1920, 1050),
                        localizedName=lambda: "TV"),
    ]
    monkeypatch.setattr(api, "appkit", lambda: SimpleNamespace(NSScreen=SimpleNamespace(screens=lambda: screens)))
    assert [(m.device, m.rect, m.work) for m in mac.monitors()] == [
        ("Built-in Retina Display", Rect(0, 0, 1470, 956), Rect(0, 33, 1470, 837)),
        ("TV", Rect(1470, 0, 1920, 1080), Rect(1470, 30, 1920, 1050)),
    ]


# ---- keys and hotkeys -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ("ctrl+c", (mac_input.LETTERS["c"], mac_input.COMMAND)),  # Windows' Ctrl shortcuts are ⌘ ones on a Mac
        ("ctrl+shift+s", (mac_input.LETTERS["s"], mac_input.COMMAND | mac_input.SHIFT)),
        ("ctrl+y", (mac_input.LETTERS["z"], mac_input.COMMAND | mac_input.SHIFT)),  # redo
        ("alt+f4", (mac_input.LETTERS["w"], mac_input.COMMAND)),  # close the window
        ("ctrl+left", (mac_input.NAMED["left"], mac_input.OPTION)),  # by word
        ("ctrl+backspace", (mac_input.NAMED["backspace"], mac_input.OPTION)),
        ("ctrl+end", (mac_input.NAMED["down"], mac_input.COMMAND)),  # the end of the document
        ("ctrl+tab", (mac_input.NAMED["tab"], mac_input.CONTROL)),  # the next tab, with ⌃ on a Mac too
        ("ctrl+shift+tab", (mac_input.NAMED["tab"], mac_input.CONTROL | mac_input.SHIFT)),
        ("enter", (0x24, 0)), ("esc", (0x35, 0)), ("delete", (0x75, 0)), ("f5", (0x60, 0)), ("pagedown", (0x79, 0)),
        ("shift+tab", (0x30, mac_input.SHIFT)), ("alt+down", (0x7D, mac_input.OPTION)), ("ctrl+plus", (0x18, mac_input.COMMAND)),
        ("insert", None), ("printscreen", None), ("apps", None),  # keys a Mac keyboard hasn't
    ],
)
def test_keys_named_the_windows_way_are_pressed_the_mac_way(keys, expected):
    combo = parse_keys(keys)
    assert mac_input.mac_keys(combo.modifiers, combo.key) == expected


@pytest.mark.parametrize(
    ("hotkey", "code", "modifiers"),
    [
        ("Ctrl+Alt+R", 0x0F, mac_hotkeys.CONTROL_KEY | mac_hotkeys.OPTION_KEY),
        ("Ctrl+Alt+Space", 0x31, mac_hotkeys.CONTROL_KEY | mac_hotkeys.OPTION_KEY),
        ("Ctrl+Alt+7", 0x1A, mac_hotkeys.CONTROL_KEY | mac_hotkeys.OPTION_KEY),
        ("Win+Shift+F12", 0x6F, mac_hotkeys.CMD_KEY | mac_hotkeys.SHIFT_KEY),
        ("Ctrl+/", 0x2C, mac_hotkeys.CONTROL_KEY),
        ("Esc", 0x35, 0),
    ],
)
def test_hotkeys_written_as_on_windows_are_registered_with_mac_keys(hotkey, code, modifiers):
    mods, vk = parse_hotkey(hotkey, allow_bare=True)
    assert mac_input.hotkey_code(vk) == code and mac_hotkeys.carbon_modifiers(mods) == modifiers


class FakeCarbon:
    """Carbon's hotkey functions: what was registered, and one hotkey another app already has."""

    def __init__(self, taken=()):
        self.taken = set(taken)
        self.registered: dict[int, tuple[int, int]] = {}
        self.handlers = []

    def press(self, hotkey_id):
        """Carbon calls the handlers of the app's event target, the newest first, until one takes the event."""
        for handler in reversed(self.handlers):
            if handler(None, hotkey_id, None) != mac_hotkeys.EVENT_NOT_HANDLED:
                return True
        return False

    def id_of(self, code):
        return next(number for number, (registered, _modifiers) in self.registered.items() if registered == code)

    def GetApplicationEventTarget(self):  # noqa: N802
        return 1

    def InstallEventHandler(self, target, handler, count, spec, data, ref):  # noqa: N802
        self.handlers.append(handler)
        return 0

    def RegisterEventHotKey(self, code, modifiers, hotkey_id, target, options, ref):  # noqa: N802
        if (code, modifiers) in self.taken:
            return mac_hotkeys.HOTKEY_EXISTS
        self.registered[hotkey_id.id] = (code, modifiers)
        ref._obj.value = hotkey_id.id  # the EventHotKeyRef Carbon hands back
        return 0

    def UnregisterEventHotKey(self, ref):  # noqa: N802
        self.registered.pop(ref.value, None)
        return 0

    def GetEventParameter(self, event, name, kind, actual, size, out_size, out):  # noqa: N802
        hotkey = ctypes.cast(out, ctypes.POINTER(mac_hotkeys.EventHotKeyID))[0]
        hotkey.signature, hotkey.id = mac_hotkeys.SIGNATURE, event
        return 0


def test_carbon_hotkeys_register_say_which_are_taken_and_report_presses(monkeypatch):
    monkeypatch.setattr(mac_hotkeys, "system_shortcut", lambda code, modifiers: "")
    pressed = []
    carbon = FakeCarbon(taken={(0x23, mac_hotkeys.CONTROL_KEY | mac_hotkeys.OPTION_KEY)})  # ⌃⌥P: another app's
    keys = CarbonHotkeys = mac_hotkeys.CarbonHotkeys(pressed.append, carbon)
    bindings = [(action, text, *parse_hotkey(text)) for action, text in
                [("region", "Ctrl+Alt+R"), ("point", "Ctrl+Alt+P"), ("toggle", "Ctrl+Alt+Space")]]
    registered, errors = CarbonHotkeys.start(bindings)
    assert registered == {"region": "Ctrl+Alt+R", "toggle": "Ctrl+Alt+Space"}
    assert errors == {"point": f"{hotkey_label('Ctrl+Alt+P')} is already used by another application"}
    region = carbon.id_of(0x0F)  # ⌃⌥R
    assert carbon.press(region) and pressed == ["region"]
    keys.stop()
    assert carbon.registered == {}


def test_the_esc_stop_key_and_the_hotkeys_each_get_their_own_presses(monkeypatch):
    monkeypatch.setattr(mac_hotkeys, "system_shortcut", lambda code, modifiers: "")
    carbon, pressed = FakeCarbon(), []
    hotkeys = mac_hotkeys.CarbonHotkeys(lambda action: pressed.append(("hotkeys", action)), carbon)
    stop_key = mac_hotkeys.CarbonHotkeys(lambda action: pressed.append(("stop key", action)), carbon)
    hotkeys.start([(action, text, *parse_hotkey(text)) for action, text in
                   [("toggle", "Ctrl+Alt+Space"), ("agent", "Ctrl+Alt+A")]])
    stop_key.start([("stop", "Esc", *parse_hotkey("Esc", allow_bare=True))])  # while a task runs: its handler is the newest
    assert carbon.press(carbon.id_of(0x31)) and carbon.press(carbon.id_of(0x35))  # ⌃⌥Space, then Esc
    stop_key.stop()  # the task is over: its handler stays, and lets the hotkeys' presses through
    assert carbon.press(carbon.id_of(0x00))  # ⌃⌥A
    assert pressed == [("hotkeys", "toggle"), ("stop key", "stop"), ("hotkeys", "agent")]


def test_a_hotkey_macos_keeps_for_itself_is_reported_not_registered(monkeypatch):
    ctrl_option = mac_hotkeys.CONTROL_KEY | mac_hotkeys.OPTION_KEY
    space = mac_hotkeys.SPACE
    # Nothing written down: macOS's defaults, and ⌃⌥Space switches input sources only with two or more of them.
    assert mac_hotkeys.system_shortcut(space, ctrl_option, shortcuts={}, sources=1) == ""
    assert "next input source" in mac_hotkeys.system_shortcut(space, ctrl_option, shortcuts={}, sources=2)
    assert "Spotlight" in mac_hotkeys.system_shortcut(space, mac_hotkeys.CMD_KEY, shortcuts={}, sources=1)
    turned_off = {"61": {"enabled": False, "value": {"parameters": [32, 49, 786432], "type": "standard"}}}
    assert mac_hotkeys.system_shortcut(space, ctrl_option, shortcuts=turned_off, sources=2) == ""
    mission_control = {"32": {"enabled": True, "value": {"parameters": [114, 15, 786432], "type": "standard"}}}
    assert "Keyboard Shortcuts" in mac_hotkeys.system_shortcut(15, ctrl_option, shortcuts=mission_control)  # ⌃⌥R
    assert mac_hotkeys.system_shortcut(35, ctrl_option, shortcuts=mission_control, sources=2) == ""  # ⌃⌥P is free

    monkeypatch.setattr(mac_hotkeys, "system_shortcut", lambda code, modifiers: "select the next input source"
                        if code == space else "")
    carbon = FakeCarbon(taken=set())
    registered, errors = mac_hotkeys.CarbonHotkeys(lambda action: None, carbon).start(
        [(action, text, *parse_hotkey(text)) for action, text in [("toggle", "Ctrl+Alt+Space"), ("region", "Ctrl+Alt+R")]])
    assert registered == {"region": "Ctrl+Alt+R"}
    assert errors == {"toggle": f"{hotkey_label('Ctrl+Alt+Space')} is the macOS shortcut to select the next input source"}


def test_an_app_started_from_the_finder_takes_the_path_a_terminal_has(monkeypatch):
    from sidelight.platform import posix

    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin"]))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        login = os.pathsep.join(["/opt/homebrew/bin", "/usr/bin", "/bin"])
        return SimpleNamespace(stdout=f"Last login: today\n{posix.PATH_MARK}{login}{posix.PATH_MARK}")

    monkeypatch.setattr(posix.subprocess, "run", run)
    assert posix.adopt_login_path() == ["/opt/homebrew/bin"]  # gh, copilot and Run's tools are found again
    assert os.environ["PATH"] == os.pathsep.join(["/opt/homebrew/bin", "/usr/bin", "/bin"])
    assert calls[0][:2] == ["/bin/zsh", "-i"] and posix.adopt_login_path() == []


# ---- input and the pasteboard -----------------------------------------------------------------------------------------


@pytest.fixture
def events(quartz, monkeypatch):
    monkeypatch.setattr(ax, "trusted", lambda prompt=False: True)
    return quartz.posted


def test_clicks_scrolls_and_keys_go_out_as_quartz_events(events):
    assert mac_input.mouse_click(10, 20, count=2)
    clicks = [e for e in events if e["kind"] == "mouse" and e["type"] != FakeQuartz.kCGEventMouseMoved]
    assert [(e["type"], e["clicks"]) for e in clicks] == [(1, 1), (2, 1), (1, 2), (2, 2)]  # a double click
    events.clear()
    assert mac_input.scroll_at(10, 20, notches=5)
    assert events[-1]["wheel"] == (-15, 0) and events[-1]["at"] == (10.0, 20.0)  # down: negative on a Mac
    assert mac_input.scroll_at(10, 20, notches=-1, horizontal=True) and events[-1]["wheel"] == (0, 3)
    events.clear()
    assert mac_input.press_keys(parse_keys("ctrl+s"))
    assert [(e["code"], e["down"], e["flags"]) for e in events] == [(1, True, mac_input.COMMAND),
                                                                   (1, False, mac_input.COMMAND)]
    assert not mac_input.press_keys(parse_keys("insert"))


def test_text_can_be_typed_as_unicode_in_pieces(events):
    assert mac_input.type_text("Grüße 👋 " * 3)
    typed = "".join(e["text"] for e in events if e["down"])
    assert typed == "Grüße 👋 " * 3 and all(e["length"] <= 20 for e in events)


def test_without_the_accessibility_permission_nothing_is_sent(quartz):
    assert not mac_input.mouse_click(1, 1) and not mac_input.press_keys(parse_keys("enter"))
    assert quartz.posted == []


class FakeItem:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def types(self):
        return list(self.data)

    def dataForType_(self, kind):  # noqa: N802
        return self.data.get(kind)

    def setData_forType_(self, data, kind):  # noqa: N802
        self.data[kind] = bytes(data)
        return True

    def setString_forType_(self, text, kind):  # noqa: N802
        self.data[kind] = text.encode("utf-8")
        return True


class FakePasteboard:
    def __init__(self, items):
        self.items = items
        self.change = 1

    def pasteboardItems(self):  # noqa: N802
        return self.items

    def clearContents(self):  # noqa: N802
        self.items = []
        self.change += 1

    def writeObjects_(self, items):  # noqa: N802
        self.items = list(items)
        self.change += 1
        return True

    def stringForType_(self, kind):  # noqa: N802
        data = next((item.data[kind] for item in self.items if kind in item.data), None)
        return data.decode("utf-8") if data is not None else None

    def changeCount(self):  # noqa: N802
        return self.change


@pytest.fixture
def pasteboard(events, monkeypatch):
    board = FakePasteboard([FakeItem({"public.html": b"<b>mine</b>", "public.utf8-plain-text": b"mine"})])
    appkit = SimpleNamespace(
        NSPasteboard=SimpleNamespace(generalPasteboard=lambda: board),
        NSPasteboardItem=SimpleNamespace(alloc=lambda: SimpleNamespace(init=lambda: FakeItem())),
        NSData=SimpleNamespace(dataWithBytes_length_=lambda data, size: bytes(data), data=lambda: b""),
    )
    monkeypatch.setattr(api, "appkit", lambda: appkit)
    monkeypatch.setattr(mac_input.time, "sleep", lambda s: None)
    return board


def test_pasting_borrows_the_pasteboard_and_puts_everything_back(pasteboard, events):
    pending = mac_input.paste("Suggested text", select_all=True, restore_fallback_ms=60000)
    assert pasteboard.stringForType_("public.utf8-plain-text") == "Suggested text"
    assert mac_input.TRANSIENT in pasteboard.items[0].data  # clipboard managers leave it out of their history
    pressed = [(e["code"], e["flags"]) for e in events if e["kind"] == "key" and e["down"]]
    assert pressed == [(mac_input.LETTERS["a"], mac_input.COMMAND), (mac_input.LETTERS["v"], mac_input.COMMAND)]
    pending.restore()
    (item,) = pasteboard.items
    assert item.data["public.html"] == b"<b>mine</b>" and item.data["public.utf8-plain-text"] == b"mine"


def test_keys_go_on_the_key_that_types_them_in_the_layout_in_use(pasteboard, events, monkeypatch):
    azerty = {"q": 0x00, "a": 0x0C, "z": 0x0D, "w": 0x06, "v": 0x09}  # a French keyboard: US "A" types "q"
    monkeypatch.setattr(mac_input, "_read_layout", lambda command: azerty)
    assert mac_input.mac_keys(("ctrl",), "a") == (0x0C, mac_input.COMMAND)  # ⌘A, never ⌘Q
    assert mac_input.mac_keys(("ctrl",), "z") == (0x0D, mac_input.COMMAND)  # ⌘Z, never ⌘W
    assert mac_input.mac_keys((), "enter") == (0x24, 0) and mac_input.hotkey_code(ord("A")) == 0x0C
    mac_input.paste("Suggested text", select_all=True, restore_fallback_ms=60000).restore()
    assert [e["code"] for e in events if e["kind"] == "key" and e["down"]] == [0x0C, 0x09]
    off_main = []
    worker = threading.Thread(target=lambda: off_main.append(mac_input.key_code("a", command=True)))
    worker.start()
    worker.join()
    assert off_main == [0x0C]  # macOS's input sources are read on the main thread: the layout read there last


def test_a_pasteboard_that_cant_be_put_back_is_never_borrowed(pasteboard, events):
    pasteboard.items = [FakeItem({"com.apple.promised-file": None})]  # data an app only promised
    assert mac_input.paste("x") is None and events == []


def test_the_user_copying_something_meanwhile_keeps_their_copy(pasteboard, events):
    pending = mac_input.paste("x", restore_fallback_ms=60000)
    pasteboard.writeObjects_([FakeItem({"public.utf8-plain-text": b"new"})])
    pending.restore()
    assert pasteboard.stringForType_("public.utf8-plain-text") == "new"


# ---- elements of other apps ---------------------------------------------------------------------------------------------


class FakeNode(ax.Node):
    """An accessibility element of a made-up app."""

    def __init__(self, role, *, subrole="", title="", description="", value=None, frame=None, children=(), pid=300,
                 settable=False, enabled=True, classes=(), windows=None, **attrs):
        super().__init__(id(self))
        self.attrs = {"AXRole": role, "AXSubrole": subrole, "AXTitle": title, "AXDescription": description,
                      "AXValue": value, "AXEnabled": enabled, **attrs}
        if frame is not None:
            self.attrs["AXPosition"], self.attrs["AXSize"] = (float(frame.x), float(frame.y)), (float(frame.w),
                                                                                                float(frame.h))
        if classes:
            self.attrs["AXDOMClassList"] = list(classes)
        if windows is not None:
            self.attrs["AXWindows"] = windows
        self.kids = list(children)
        self.up = None
        for child in self.kids:
            child.up = self
        self._pid = pid
        self._settable = settable
        self.on_set = None
        self.pressed = 0

    def __eq__(self, other):
        return self is other

    def __hash__(self):
        return id(self)

    def get(self, name, default=None):
        if name == "AXChildren":
            return list(self.kids)
        if name == "AXParent":
            return self.up
        value = self.attrs.get(name)
        return default if value in (None, "") else value

    def get_many(self, names):
        return {name: value for name in names if (value := self.get(name)) is not None}

    def set(self, name, value):
        if self.on_set is not None and not self.on_set(name, value):
            return False
        self.attrs[name] = value
        return True

    def settable(self, name):
        return self._settable

    def perform(self, action):
        self.pressed += 1
        return True

    def param(self, name, argument):
        return None

    def pid(self):
        return self._pid


def field(name="", **kwargs):
    return FakeNode("AXTextField", settable=True, title=name, **kwargs)


def test_accessibility_roles_become_the_control_types_sidelight_knows():
    for node, kind in [
        (FakeNode("AXButton"), "Button"), (FakeNode("AXLink"), "Hyperlink"), (FakeNode("AXPopUpButton"), "ComboBox"),
        (FakeNode("AXRadioButton", subrole="AXTabButton"), "TabItem"), (FakeNode("AXCheckBox", subrole="AXSwitch"),
                                                                        "CheckBox"),
        (FakeNode("AXRow", subrole="AXOutlineRow"), "TreeItem"), (FakeNode("AXTextArea"), "Edit"),
        (FakeNode("AXWebArea"), "Document"), (FakeNode("AXSomethingNew"), "Custom"),
    ]:
        assert mac_ax.look(node).control_type == kind
    check = mac_ax.look(FakeNode("AXCheckBox", title="Remember me", value=1))
    assert mac_ax.state_of(check) == "checked"
    assert mac_ax.state_of(mac_ax.look(FakeNode("AXButton", enabled=False))) == "disabled"
    assert mac_ax.state_of(mac_ax.look(FakeNode("AXRow", AXSelected=True, AXExpanded=True))) == "selected, expanded"


def test_text_boxes_are_editable_locked_or_not_text_boxes():
    assert mac_ax.field_state(mac_ax.look(field("Name"))) == "editable"
    assert mac_ax.field_state(mac_ax.look(FakeNode("AXTextField", settable=False))) == "locked"  # read-only
    assert mac_ax.field_state(mac_ax.look(field("Name", enabled=False))) == "locked"
    assert mac_ax.field_state(mac_ax.look(FakeNode("AXButton", settable=True))) == ""


def form() -> tuple[FakeNode, FakeNode, FakeNode, FakeNode]:
    """A sign-in form in a window: a label, an email box, a password box and a button."""
    email = field("Email", value="dana@contoso.com", frame=Rect(120, 140, 300, 24))
    password = field("Password", subrole="AXSecureTextField", value="••••", frame=Rect(120, 180, 300, 24))
    send = FakeNode("AXButton", title="Sign in", frame=Rect(120, 220, 90, 28))
    label = FakeNode("AXStaticText", value="Your email", frame=Rect(20, 140, 90, 24))
    group = FakeNode("AXGroup", frame=Rect(0, 100, 600, 300), children=[label, email, password, send])
    window = FakeNode("AXWindow", title="Contoso", frame=Rect(0, 0, 800, 600), children=[group])
    return window, email, password, send


@pytest.fixture
def service(monkeypatch):
    window, email, password, send = form()
    monkeypatch.setattr(mac, "_info", lambda hwnd: mac.CGWindow(hwnd, 300, "TextEdit", "Contoso", 0, Rect(0, 0, 800, 600)))
    monkeypatch.setattr(mac, "_ax_window", lambda info: window)
    monkeypatch.setattr(mac, "root_window_at", lambda x, y, see_through=(): 7 if Rect(0, 0, 800, 600).contains(x, y) else 0)
    monkeypatch.setattr(mac, "top_level_windows", lambda exclude_pid=None, include_minimized=False: [
        mac.WindowInfo(7, Rect(0, 0, 800, 600), "Contoso", "window", 300)])
    monkeypatch.setattr(mac, "process_name", lambda pid: "TextEdit")
    monkeypatch.setattr(mac, "window_pid", lambda hwnd: 300)
    monkeypatch.setattr(mac, "window_title", lambda hwnd: "Contoso")
    monkeypatch.setattr(mac, "is_window", lambda hwnd: True)
    monkeypatch.setattr(mac, "_running_app", lambda pid: None)
    monkeypatch.setattr(ax, "focused", lambda: email)
    monkeypatch.setattr(ax, "application", lambda pid: FakeNode("AXApplication"))
    monkeypatch.setattr(mac_ax.time, "sleep", lambda s: None)
    svc = mac_ax.MacAccessibilityService()
    svc.nodes = SimpleNamespace(window=window, email=email, password=password, send=send)
    yield svc
    svc.shutdown()


def test_a_task_sees_the_text_boxes_and_buttons_but_never_a_password_field(service):
    places = service.list_elements([7]).result(timeout=10)
    assert [(p.kind, p.control_type, p.name, p.value) for p in places] == [
        ("field", "Edit", "Email", "dana@contoso.com"), ("control", "Button", "Sign in", ""),
    ]
    assert places[0].focused and places[0].rect == Rect(120, 140, 300, 24) and places[0].hwnd == 7
    assert service.click_target(places[1].token).result(timeout=10)[0] == Rect(120, 220, 90, 28)


def test_a_field_under_the_pointer_or_next_to_its_label_is_found(service, monkeypatch):
    monkeypatch.setattr(ax, "element_at", lambda x, y, pid=0: service.nodes.email)
    info = service.inspect_field(130, 150).result(timeout=10)
    assert (info.name, info.control_type, info.value, info.multiline, info.is_password) == (
        "Email", "Edit", "dana@contoso.com", False, False)
    assert "Your email" in info.context and not info.in_page
    label = service.nodes.window.kids[0].kids[0]
    monkeypatch.setattr(ax, "element_at", lambda x, y, pid=0: label)  # pointing at the label: the box next to it
    assert service.inspect_field(40, 150).result(timeout=10).name == "Email"


def test_a_password_field_is_reported_as_one_and_never_filled(service, monkeypatch, qtbot):
    monkeypatch.setattr(ax, "element_at", lambda x, y, pid=0: service.nodes.password)
    info = service.inspect_field(130, 190).result(timeout=10)
    assert info.is_password and info.value == ""  # its dots aren't read either
    assert service.set_field_value(info.token, "hunter2").result(timeout=10) is False
    filler = FieldFiller(service, lambda: CaptureSettings())
    with qtbot.waitSignal(filler.failed) as failed:
        filler.put(info, "hunter2", hwnd=7, app="TextEdit", window_title="Contoso", insert=False)
    assert failed.args == ["Sidelight doesn't fill password fields."] and service.nodes.password.attrs["AXValue"] == "••••"


def test_filling_selects_through_the_accessibility_api(service):
    info = service.adopt_place(service.list_elements([7]).result(timeout=10)[0].token).result(timeout=10)
    state = service.prepare_fill(info.token, True).result(timeout=10)
    assert state == {"focused": True, "selected": True}
    assert service.nodes.email.attrs["AXSelectedTextRange"] == (0, len("dana@contoso.com"))
    assert service.set_field_value(info.token, "lee@contoso.com").result(timeout=10)
    assert service.field_value(info.token).result(timeout=10) == "lee@contoso.com"


def test_show_where_lists_the_boxes_the_buttons_a_step_names_and_the_window(service):
    places = service.list_places(OWN_PID + 1, steps=["Click the Sign in button"]).result(timeout=10)
    assert [(p.kind, p.name) for p in places] == [("field", "Email"), ("control", "Sign in"), ("window", "Contoso")]


def test_what_is_under_the_pointer_comes_with_its_container_and_text(service, monkeypatch):
    monkeypatch.setattr(ax, "element_at", lambda x, y, pid=0: service.nodes.send)
    pointed = service.inspect(150, 230, min_size=(240, 80)).result(timeout=10)
    assert pointed.leaf.control_type == "Button" and pointed.leaf.name == "Sign in"
    assert pointed.target.control_type == "Group" and pointed.text_at_point == "Sign in"
    assert "Your email" in pointed.visible_text and "dana@contoso.com" in pointed.visible_text
    assert "Password" in pointed.visible_text and "••••" not in pointed.visible_text
    assert pointed.path[0].startswith("Window")


def browser() -> tuple[FakeNode, list[FakeNode]]:
    """A Safari window with two tabs, its page and a search box on it (and the address bar, which isn't the page's)."""
    tabs = [FakeNode("AXRadioButton", subrole="AXTabButton", title="Pricing · Contoso", value=1),
            FakeNode("AXRadioButton", subrole="AXTabButton", title="Docs - Memory usage - 80 MB", value=0)]
    tab_bar = FakeNode("AXTabGroup", children=tabs)
    address = field("Address and search", frame=Rect(200, 40, 600, 24))
    search = field("Search the docs", frame=Rect(100, 200, 400, 30))
    heading = FakeNode("AXStaticText", value="Plans and pricing")
    page = FakeNode("AXWebArea", title="Pricing · Contoso", frame=Rect(0, 80, 1200, 700),
                    AXURL="https://contoso.com/pricing", children=[heading, search])
    scroll = FakeNode("AXScrollArea", frame=Rect(0, 80, 1200, 700), children=[page])
    window = FakeNode("AXWindow", title="Pricing · Contoso", frame=Rect(0, 0, 1200, 800),
                      children=[tab_bar, address, scroll])
    return window, tabs


def test_in_a_browser_only_the_pages_boxes_count_and_its_text_and_tabs_are_read(service, monkeypatch):
    window, tabs = browser()
    monkeypatch.setattr(mac, "_ax_window", lambda info: window)
    monkeypatch.setattr(mac, "process_name", lambda pid: "Safari")
    monkeypatch.setattr(mac, "root_window_at", lambda x, y, see_through=(): 7)
    places = service.list_elements([7]).result(timeout=10)
    assert [p.name for p in places if p.kind == "field"] == ["Search the docs"]  # never the address bar
    page = service.read_page(7).result(timeout=10)
    assert (page.title, page.url) == ("Pricing · Contoso", "https://contoso.com/pricing")
    assert "Plans and pricing" in page.text
    listed = service.list_tabs([(7, "Safari", False)]).result(timeout=10)
    assert [(t.title, t.selected) for t in listed] == [("Pricing · Contoso", True), ("Docs", False)]
    service.read_tab(listed[1].token).result(timeout=10)
    assert tabs[1].pressed == 1 and tabs[0].pressed == 1  # shown for a moment, then the user's tab again


# ---- permissions and what works without them ------------------------------------------------------------------------


def test_a_mac_says_which_permission_a_feature_needs_and_where_to_turn_it_on():
    none = capabilities.Capabilities("macos", "macOS Accessibility", {"accessibility": False, "screen_recording": False},
                                     "Terminal")
    message = none.missing("do_it")
    assert "Accessibility and Screen Recording permission for Terminal" in message
    assert "Privacy & Security → Accessibility" in message and "start Sidelight again" in message
    assert none.missing("page_reading").count("Screen Recording") == 0
    assert none.missing("hotkeys") == "" and none.available("commands")  # Carbon hotkeys need no permission
    granted = capabilities.Capabilities("macos", "macOS Accessibility", {"accessibility": True, "screen_recording": True})
    assert all(granted.available(feature) for feature in capabilities.FEATURES)
    assert granted.shells == ("zsh", "bash", "sh")
    no_pyobjc = capabilities.Capabilities("macos", "", {}, "Terminal", "pyobjc isn't installed")
    assert not no_pyobjc.supports("do_it") and "pyobjc" in no_pyobjc.missing("fill") and no_pyobjc.supports("hotkeys")


def test_linux_runs_chat_voice_screenshots_and_commands_and_says_what_isnt_there_yet():
    linux = capabilities.Capabilities("linux")
    assert linux.available("screenshots") and linux.available("commands") and not linux.supports("do_it")
    assert "isn't available on Linux yet" in linux.missing("show_where")
    windows = capabilities.Capabilities("windows", "UI Automation")
    assert all(windows.missing(feature) == "" for feature in capabilities.FEATURES)


def test_asking_for_a_feature_opens_system_settings_once(monkeypatch):
    monkeypatch.setattr(capabilities, "current", lambda: capabilities.Capabilities(
        "macos", "macOS Accessibility", {"accessibility": False, "screen_recording": True}, "Terminal"))
    monkeypatch.setattr(capabilities, "_opened", set())
    opened, requested = [], []
    monkeypatch.setattr(permissions, "open_settings", lambda permission: opened.append(permission) or True)
    monkeypatch.setattr(permissions, "request", requested.append)
    assert "System Settings is open there" in capabilities.ask_for("fill")
    assert "System Settings is open there" not in capabilities.ask_for("do_it")  # once is enough
    assert opened == requested == ["accessibility"]


def test_the_permissions_belong_to_the_app_sidelight_runs_from(monkeypatch, quartz):
    monkeypatch.setenv("__CFBundleIdentifier", "com.googlecode.iterm2")  # macOS names the app a process runs in
    monkeypatch.setenv("TERM_PROGRAM", "iTerm.app")
    assert permissions.holder() == "iTerm"
    monkeypatch.setenv("__CFBundleIdentifier", "com.sidelight.desktop.source")  # the app made for the source folder
    assert permissions.holder() == "Sidelight"
    monkeypatch.delenv("__CFBundleIdentifier")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert permissions.holder() == "Sidelight"
    quartz.screen_recording = True
    assert permissions.screen_recording() and permissions.PANES["screen_recording"].endswith("Privacy_ScreenCapture")


def test_dictation_says_when_macos_keeps_the_microphone_from_sidelight(monkeypatch):
    class AVCaptureDevice:
        status = 2  # denied
        asked = []

        @classmethod
        def authorizationStatusForMediaType_(cls, media):
            assert media == "soun"
            return cls.status

        @classmethod
        def requestAccessForMediaType_completionHandler_(cls, media, handler):
            cls.asked.append(media)
            handler(True)

    bundle = SimpleNamespace(load=lambda: True)
    monkeypatch.setattr(api, "appkit", lambda: SimpleNamespace(NSBundle=SimpleNamespace(bundleWithPath_=lambda p: bundle)))
    monkeypatch.setattr(api, "objc", lambda: SimpleNamespace(
        lookUpClass=lambda name: AVCaptureDevice, registerMetaDataForSelector=lambda *args: None))
    monkeypatch.setattr(capabilities, "BACKEND", "macos")
    monkeypatch.setattr(capabilities, "_opened", set())
    monkeypatch.setenv("TERM_PROGRAM", "Apple_Terminal")
    opened = []
    monkeypatch.setattr(permissions, "open_settings", lambda permission: opened.append(permission) or True)
    assert permissions.microphone_state() == "denied" and not permissions.granted("microphone")
    message = capabilities.microphone_problem()
    assert "keeps the microphone from Terminal" in message and "Privacy & Security → Microphone" in message
    assert "is open there" in message and "is open there" not in capabilities.microphone_problem()
    assert opened == ["microphone"]
    AVCaptureDevice.status = 0  # not asked yet: macOS asks when dictation first listens
    assert capabilities.microphone_problem() == "" and permissions.granted("microphone")
    permissions.request("microphone")  # or right away, from Settings → Permissions
    assert AVCaptureDevice.asked == ["soun"]
    monkeypatch.setattr(capabilities, "BACKEND", "windows")
    AVCaptureDevice.status = 2
    assert capabilities.microphone_problem() == ""  # Windows says so in its own way, as before


def test_the_hidden_app_menu_lets_cmd_h_through_to_the_panel():
    class Item:
        def __init__(self, action, key):
            self._action, self.key = action, key

        def action(self):
            return self._action

        def keyEquivalent(self):  # noqa: N802
            return self.key

        def setKeyEquivalent_(self, key):  # noqa: N802
            self.key = key

        def submenu(self):
            return None

    hide, others, quit_item = Item(b"hide:", "h"), Item("hideOtherApplications:", "h"), Item(b"terminate:", "q")
    app_menu = SimpleNamespace(itemArray=lambda: [hide, others, quit_item])
    menu = SimpleNamespace(itemArray=lambda: [SimpleNamespace(submenu=lambda: app_menu)])
    assert mac.free_menu_keys(menu) == 2 and mac.free_menu_keys(None) == 0
    assert hide.key == others.key == "" and quit_item.key == "q"  # ⌘Q still quits (and tidies up first)


def test_opening_the_app_again_shows_the_sidelight_that_runs_and_quitting_it_quits_even_from_settings(monkeypatch):
    class NSObject:
        @classmethod
        def alloc(cls):
            return cls()

        def init(self):
            return self

    class ObjC:
        lookUpClass = staticmethod(lambda name: NSObject)  # noqa: N815
        typedSelector = staticmethod(lambda signature: lambda method: method)  # noqa: N815

    registered, shown = [], []
    manager = SimpleNamespace(setEventHandler_andSelector_forEventClass_andEventID_=lambda *args: registered.append(args))
    monkeypatch.setattr(api, "objc", lambda: ObjC())
    monkeypatch.setattr(api, "appkit", lambda: SimpleNamespace(
        NSAppleEventManager=SimpleNamespace(sharedAppleEventManager=lambda: manager)))
    monkeypatch.setattr(mac, "_cocoa", lambda: True)
    monkeypatch.setattr(mac, "_handlers", {})
    quit_calls = []
    mac.on_reopen(lambda: shown.append(True))
    mac.on_quit(lambda: quit_calls.append(True))
    (reopen, selector, event_class, event_id), (quit_handler, _selector, _class, quit_id) = registered
    assert selector == "handleEvent:withReplyEvent:" and (event_class, event_id) == (0x61657674, 0x72617070)
    reopen.handleEvent_withReplyEvent_(None, None)  # what macOS calls: the Finder opened Sidelight.app again
    assert shown == [True]
    assert quit_id == 0x71756974  # "quit": AppKit's own answer is no while Settings (a sheet) is open
    quit_handler.handleEvent_withReplyEvent_(None, None)
    assert quit_calls == [True]


def test_sidelights_windows_show_on_every_space_and_stay_when_another_app_is_active(monkeypatch):
    qt_tool_window = 1 << 1 | 1 << 8  # what Qt gives a tool window: move to the active Space, full-screen auxiliary
    behavior = mac.overlay_behavior(qt_tool_window)
    assert behavior & mac.CAN_JOIN_ALL_SPACES and behavior & mac.FULL_SCREEN_AUXILIARY
    assert not behavior & mac.MOVE_TO_ACTIVE_SPACE  # AppKit refuses both at once

    class Window:
        def __init__(self):
            self.calls = []

        def collectionBehavior(self):
            return qt_tool_window

        def windowNumber(self):  # noqa: N802
            return 77

        def __getattr__(self, name):
            return lambda *args: self.calls.append((name, *args))

    window, attributes = Window(), []
    widget = SimpleNamespace(setAttribute=lambda attribute, on: attributes.append(on),
                             windowFlags=lambda: Qt.WindowType.WindowTransparentForInput)  # a line: clicks go through
    monkeypatch.setattr(mac, "_ns_window", lambda w: window)
    monkeypatch.setattr(mac, "_click_through", set())
    mac.prepare_overlay(widget, above_menu_bar=True)
    assert ("setHidesOnDeactivate_", False) in window.calls and ("setLevel_", mac.OVER_MENU_BAR_LEVEL) in window.calls
    assert ("setCollectionBehavior_", behavior) in window.calls and attributes == [True]
    assert mac._click_through == {77}  # what's under it is found through it, as on Windows


# ---- Do it's rules on a Mac --------------------------------------------------------------------------------------------


def test_a_task_on_a_mac_never_opens_spotlight_and_asks_before_hiding_the_app():
    from sidelight.actions.agent import agent_system_prompt, is_program_file, key_verdict

    assert key_verdict(parse_keys("ctrl+space"), None, terminal=False, mac=True).level == "block"
    assert key_verdict(parse_keys("ctrl+space"), None, terminal=False).level == "ok"  # Windows: as it always was
    assert key_verdict(parse_keys("ctrl+h"), None, terminal=False, mac=True).level == "ask"
    assert key_verdict(parse_keys("win+q"), None, terminal=False, mac=True).level == "block"  # ⌘ itself, never
    assert is_program_file("Installer.pkg", mac=True) and is_program_file("https://x.example/Tool.dmg?a=1", mac=True)
    assert not is_program_file("Installer.pkg", mac=False) and is_program_file("setup.exe", mac=True)
    prompt = agent_system_prompt(mac=True)
    assert "the user's Mac" in prompt and "⌘S" in prompt and "Windows computer" not in prompt
    assert agent_system_prompt(mac=False) == agent_system_prompt.__globals__["AGENT_SYSTEM_PROMPT"]


def test_a_task_never_starts_in_system_settings_or_a_password_manager(qtbot, monkeypatch):
    from sidelight.actions import agent as agent_module

    monkeypatch.setattr(agent_module.desktop, "is_window", lambda hwnd: True)
    monkeypatch.setattr(agent_module.desktop, "window_pid", lambda hwnd: 4242)
    monkeypatch.setattr(agent_module.desktop, "process_elevated", lambda pid: False)
    monkeypatch.setattr(agent_module.desktop, "protected_app", lambda pid: "System Settings holds passwords or system "
                        "settings, so Sidelight never works in it: do that yourself.")
    filler = SimpleNamespace(filled=SimpleNamespace(connect=lambda slot: None),
                             failed=SimpleNamespace(connect=lambda slot: None))
    overlay = SimpleNamespace(stop_requested=SimpleNamespace(connect=lambda slot: None))
    agent = agent_module.ComputerAgent(object(), filler, overlay, lambda: None)
    problem = agent.start("Turn on dark mode", 77, provider_factory=lambda: None, model="m")
    assert "never works in it" in problem and not agent.busy


class FakePermissions:
    """The Mac's permissions as Settings → Permissions sees them, turned on by the test instead of System Settings."""

    def __init__(self, holder: str = "Sidelight") -> None:
        self.given = {"accessibility": False, "screen_recording": False}
        self.mic = "not asked yet"
        self.requested, self.opened = [], []
        self._holder = holder

    def holder(self) -> str:
        return self._holder

    def granted(self, permission: str) -> bool:
        return self.given[permission]

    def microphone_state(self) -> str:
        return self.mic

    def request(self, permission: str) -> None:
        self.requested.append(permission)

    def open_settings(self, permission: str) -> bool:
        self.opened.append(permission)
        return True


def test_settings_turns_on_each_permission_from_one_page(qtbot):
    from PySide6.QtWidgets import QLabel

    from sidelight.ui.permissions_page import PermissionsPage

    mac = FakePermissions()
    page = PermissionsPage(mac)
    qtbot.addWidget(page)
    assert {p: label.text() for p, label in page.states.items()} == {
        "accessibility": "Off", "screen_recording": "Off", "microphone": "macOS asks the first time you dictate"}
    page.buttons["microphone"].click()  # macOS asks right away: nothing to switch on in System Settings
    page.buttons["accessibility"].click()
    page.buttons["screen_recording"].click()
    assert mac.requested == ["microphone", "accessibility", "screen_recording"]
    assert mac.opened == ["accessibility", "screen_recording"]
    assert page.states["screen_recording"].text() == "Restart Sidelight once it's on"  # macOS gives it at a start
    mac.given["accessibility"], mac.mic = True, "denied"  # switched on in System Settings; the microphone refused
    page.refresh()
    assert page.states["accessibility"].text() == "✓ On" and page.buttons["accessibility"].isHidden()
    page.buttons["microphone"].click()  # only System Settings can change a "Don't Allow"
    assert mac.opened[-1] == "microphone"
    with qtbot.waitSignal(page.restart_requested, timeout=1000):
        page.restart_button.click()
    assert not any("make_mac_app.py" in label.text() for label in page.findChildren(QLabel))
    from_terminal = PermissionsPage(FakePermissions(holder="Terminal"))
    qtbot.addWidget(from_terminal)
    assert any("make_mac_app.py" in label.text() for label in from_terminal.findChildren(QLabel))


def test_restarting_starts_sidelight_again_the_way_it_was_started(monkeypatch):
    monkeypatch.setattr(permissions, "app_bundle", lambda: "/Applications/Sidelight.app")
    assert permissions.relaunch_command(42)[3:] == ["42", "/usr/bin/open", "/Applications/Sidelight.app"]
    monkeypatch.setattr(permissions, "app_bundle", lambda: "")  # run from a Terminal
    assert permissions.relaunch_command(42)[3:] == ["42", sys.executable, "-m", "sidelight"]


@pytest.mark.skipif(sys.platform == "win32", reason="the restart waits in a POSIX shell")
def test_the_restart_waits_for_sidelight_to_have_closed(tmp_path):
    import subprocess
    import time

    started = tmp_path / "started"
    sidelight = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"])
    wait = permissions.relaunch_command(sidelight.pid)[:4]  # what comes after it starts Sidelight again
    restart = subprocess.Popen([*wait, sys.executable, "-c", f"open({str(started)!r}, 'w').close()"])
    time.sleep(0.5)
    assert not started.exists()
    sidelight.wait()  # closed (a process not yet reaped would still count as running)
    assert restart.wait(timeout=10) == 0 and started.exists()
