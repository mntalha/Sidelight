"""macOS windows, screens, the pointer and the focus, behind :mod:`sidelight.platform.desktop`.

Windows come from Quartz's window list (``CGWindowListCopyWindowInfo``): front to back, with their window number,
bounds (points, top-left origin), layer and owning process. Their titles need the Screen Recording permission there;
without it they come from the Accessibility API, or the app's name stands in. Moving, raising and un-minimizing a
window goes through the Accessibility API (``AXPosition``, ``AXSize``, ``AXRaise``).
"""

from __future__ import annotations

import ctypes
import logging
import os
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from functools import cache
from typing import Any

from sidelight.geometry import Rect
from sidelight.platform.macos import api, ax
from sidelight.platform.posix import Job, process_elevated, process_handle  # noqa: F401 - part of the backend
from sidelight.platform.win32 import MOVED_TOLERANCE_PX, MonitorInfo, SavedWindow, WindowInfo

log = logging.getLogger(__name__)

# CGWindowListCopyWindowInfo options
ON_SCREEN = 1 | 16  # kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements
EVERY_WINDOW = 0 | 16  # kCGWindowListOptionAll | kCGWindowListExcludeDesktopElements
JUST_THIS = 8  # kCGWindowListOptionIncludingWindow
NORMAL_LAYER = 0
MENU_LAYER = 101  # kCGPopUpMenuWindowLevel: context menus, the menu bar's menus, pop-up buttons' lists
FIRST_SYSTEM_LAYER = 20  # the Dock (20), the menu bar (24), status items (25) and everything above but menus
SYSTEM_OWNERS = {"Window Server", "Dock"}  # the menu bar, the cursor; the Dock and its full-screen layer
LAYER_NAMES = {0: "window", 3: "floating window", 8: "panel", MENU_LAYER: "menu"}
TITLED_MIN = (100, 60)  # an untitled app window at least this big shows its app's name instead
AX_TITLES_TTL_S = 1.0
MATCH_PX = 4  # an Accessibility window this close to a Quartz window's bounds is that window
# Apps a task never works in: the system's settings and passwords, and password managers (by bundle id prefix).
PROTECTED_BUNDLES = (
    "com.apple.systempreferences", "com.apple.Settings", "com.apple.keychainaccess", "com.apple.Passwords",
    "com.apple.SecurityAgent", "com.apple.loginwindow", "com.apple.LocalAuthentication", "com.1password",
    "com.agilebits", "com.bitwarden", "com.lastpass", "com.dashlane", "org.keepassxc", "com.enpass", "in.sinew.Enpass",
    "com.nordpass", "com.keepersecurity", "com.roboform", "com.proton.pass", "me.proton.pass",
)
PROTECTED_NAMES = {
    "system settings", "system preferences", "keychain access", "passwords", "securityagent", "loginwindow",
    "coreautha", "1password", "1password 7", "bitwarden", "lastpass", "dashlane", "keepassxc", "enpass", "nordpass",
    "keeper password manager", "roboform", "proton pass",
}
NS_WINDOW_SHARING_NONE, NS_WINDOW_SHARING_READ_ONLY = 0, 1
CAN_JOIN_ALL_SPACES, MOVE_TO_ACTIVE_SPACE, FULL_SCREEN_AUXILIARY = 1 << 0, 1 << 1, 1 << 8  # NSWindowCollectionBehavior
OVER_MENU_BAR_LEVEL = 26  # NSStatusWindowLevel + 1: over the menu bar and the Dock
ACCESSORY_APP = 1  # NSApplicationActivationPolicyAccessory
FREED_MENU_ACTIONS = ("hide:", "hideOtherApplications:")  # ⌘H and ⌥⌘H: the panel's ⌘H is the chat history


@dataclass(frozen=True)
class CGWindow:
    """A window as Quartz lists it."""

    number: int
    pid: int
    owner: str
    name: str
    layer: int
    rect: Rect
    alpha: float = 1.0
    onscreen: bool = True


def parse(entries: Iterable[Any]) -> list[CGWindow]:
    """Quartz's window list (dictionaries) as :class:`CGWindow`, in its order (front to back)."""
    found = []
    for entry in entries or []:
        try:
            bounds = entry.get("kCGWindowBounds") or {}
            x, y = float(bounds["X"]), float(bounds["Y"])
            rect = Rect.from_ltrb(round(x), round(y), round(x + float(bounds["Width"])), round(y + float(bounds["Height"])))
            found.append(
                CGWindow(
                    int(entry["kCGWindowNumber"]),
                    int(entry.get("kCGWindowOwnerPID") or 0),
                    str(entry.get("kCGWindowOwnerName") or ""),
                    str(entry.get("kCGWindowName") or ""),
                    int(entry.get("kCGWindowLayer") or 0),
                    rect,
                    float(entry.get("kCGWindowAlpha", 1.0)),
                    bool(entry.get("kCGWindowIsOnscreen", False)),  # left out for a window off the screen
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return found


def is_app_window(window: CGWindow) -> bool:
    """An app's own window or menu, not part of the system (the menu bar, the Dock, status items, the cursor)."""
    return (0 <= window.layer < FIRST_SYSTEM_LAYER or window.layer == MENU_LAYER) and window.owner not in SYSTEM_OWNERS


def shows_at(window: CGWindow, x: int, y: int, see_through: Collection[int], own_pid: int) -> bool:
    """Whether ``window`` is what's seen at (x, y), if nothing in front of it is."""
    if window.number in see_through or window.alpha <= 0.01 or not window.rect.contains(x, y):
        return False
    return is_app_window(window) or (window.pid == own_pid and window.layer < 2147483630)  # Sidelight's own


def window_at(windows: list[CGWindow], x: int, y: int, see_through: Collection[int] = (), own_pid: int = 0) -> int:
    """The front-most window of ``windows`` (front to back) seen at (x, y); 0 when there's none."""
    return next((w.number for w in windows if shows_at(w, x, y, see_through, own_pid)), 0)


def flip(frame: tuple[tuple[float, float], tuple[float, float]], main_height: float) -> Rect:
    """An AppKit screen frame ((x, y), (width, height)) – origin at the main screen's bottom-left, y up – in Quartz's
    coordinates: origin at the main screen's top-left, y down, like Qt's."""
    (x, y), (width, height) = frame
    return Rect(round(x), round(main_height - (y + height)), round(width), round(height))


def screen_rects(frames: list[tuple[Any, Any, str]]) -> list[MonitorInfo]:
    """MonitorInfo for AppKit screens given as (frame, visible frame, name), the main screen first."""
    if not frames:
        return []
    main_height = frames[0][0][1][1]
    return [
        MonitorInfo(name or f"Display {index + 1}", flip(frame, main_height), flip(visible, main_height), index == 0)
        for index, (frame, visible, name) in enumerate(frames)
    ]


def owner_of(windows: list[CGWindow], number: int) -> int:
    """The window a sheet or dialog belongs to: the next window behind it, of the same app, that it lies inside of."""
    behind = False
    target = None
    for window in windows:
        if window.number == number:
            target, behind = window, True
            continue
        if not behind or target is None or window.pid != target.pid or window.layer != NORMAL_LAYER:
            continue
        inside = window.rect.intersected(target.rect)
        if inside == target.rect and window.rect.area > target.rect.area:
            return window.number
    return 0


# ---- Quartz and AppKit ----------------------------------------------------------------------------------------------


def _windows(options: int = ON_SCREEN, relative_to: int = 0) -> list[CGWindow]:
    try:
        return parse(api.quartz().CGWindowListCopyWindowInfo(options, relative_to) or [])
    except Exception:  # noqa: BLE001 - never let the window list take a feature down
        log.debug("window list failed", exc_info=True)
        return []


def _info(number: int) -> CGWindow | None:
    """One window, also when it's off the screen (minimized, in another Space), which the window list's "including
    window" option leaves out."""
    if not number:
        return None
    try:
        found = parse(api.quartz().CGWindowListCreateDescriptionFromArray([number]) or [])
    except Exception:  # noqa: BLE001
        log.debug("window description failed", exc_info=True)
        found = _windows(JUST_THIS, number)
    return next((w for w in found if w.number == number), None)


def _cocoa() -> bool:
    """Whether Qt draws real macOS windows (not the offscreen platform tests use)."""
    try:
        from PySide6.QtGui import QGuiApplication

        return QGuiApplication.platformName() == "cocoa"
    except Exception:  # noqa: BLE001
        return False


def _running_app(pid: int) -> Any:
    try:
        return api.appkit().NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    except Exception:  # noqa: BLE001
        return None


_ax_titles: dict[int, tuple[float, list[tuple[Rect, str, bool, Any]]]] = {}


def _ax_windows(pid: int) -> list[tuple[Rect, str, bool, Any]]:
    """The windows of app ``pid`` as the Accessibility API has them: (frame, title, minimized, element); cached for a
    moment, since a window list is asked for often."""
    now = time.monotonic()
    cached = _ax_titles.get(pid)
    if cached is not None and now - cached[0] < AX_TITLES_TTL_S:
        return cached[1]
    found = []
    if ax.trusted():
        for window in ax.application(pid).get("AXWindows", []) or []:
            if not isinstance(window, ax.Node):
                continue
            values = window.get_many(["AXTitle", "AXPosition", "AXSize", "AXMinimized"])
            frame = ax.frame_of(values.get("AXPosition"), values.get("AXSize"))
            if frame is not None:
                found.append((frame, str(values.get("AXTitle") or ""), bool(values.get("AXMinimized")), window))
    _ax_titles[pid] = (now, found)
    return found


def _matching(window: CGWindow) -> tuple[Rect, str, bool, Any] | None:
    """The Accessibility API's entry for a Quartz window: the one with the same frame (and title, if two have)."""
    candidates = [
        entry for entry in _ax_windows(window.pid)
        if max(abs(entry[0].x - window.rect.x), abs(entry[0].y - window.rect.y), abs(entry[0].w - window.rect.w),
               abs(entry[0].h - window.rect.h)) <= MATCH_PX
    ]
    if len(candidates) > 1 and window.name:
        candidates = [entry for entry in candidates if entry[1] == window.name] or candidates
    return candidates[0] if candidates else None


def _title(window: CGWindow) -> str:
    if window.name:
        return window.name
    match = _matching(window) if window.layer == NORMAL_LAYER else None
    if match is not None and match[1]:
        return match[1]
    if window.layer == NORMAL_LAYER and window.rect.w >= TITLED_MIN[0] and window.rect.h >= TITLED_MIN[1]:
        return window.owner  # no permission to read titles: the app's name stands in
    return ""


def _window_info(window: CGWindow, minimized: bool = False) -> WindowInfo:
    kind = LAYER_NAMES.get(window.layer, f"level {window.layer}")
    return WindowInfo(window.number, window.rect, _title(window), kind, window.pid, minimized)


def top_level_windows(exclude_pid: int | None = None, include_minimized: bool = False) -> list[WindowInfo]:
    result = []
    numbers = set()
    for window in _windows(ON_SCREEN):
        if not is_app_window(window) or window.alpha <= 0.01 or window.rect.w < 8 or window.rect.h < 8:
            continue
        if exclude_pid is not None and window.pid == exclude_pid:
            continue
        result.append(_window_info(window))
        numbers.add(window.number)
    if include_minimized:  # minimized windows are off the screen; the Accessibility API says which they are
        for window in _windows(EVERY_WINDOW):
            if window.number in numbers or window.layer != NORMAL_LAYER or window.onscreen:
                continue
            if exclude_pid is not None and window.pid == exclude_pid:
                continue
            match = _matching(window)
            if match is not None and match[2]:
                result.append(_window_info(window, minimized=True))
    return result


def root_window_at(x: int, y: int, see_through: Collection[int] = ()) -> int:
    """Sidelight's click-through windows (lines, highlights) are seen through, as on Windows."""
    windows, own = _windows(ON_SCREEN), os.getpid()
    clicks_through = {w.number for w in windows if w.pid == own and w.number in _click_through}
    return window_at(windows, x, y, set(see_through) | clicks_through, own)


def window_rect(hwnd: int) -> Rect | None:
    window = _info(hwnd)
    return None if window is None or window.rect.is_empty() else window.rect


def outer_rect(hwnd: int) -> Rect | None:
    return window_rect(hwnd)


def window_title(hwnd: int) -> str:
    window = _info(hwnd)
    return _title(window) if window is not None else ""


def window_pid(hwnd: int) -> int:
    window = _info(hwnd)
    return window.pid if window is not None else 0


def window_owner(hwnd: int) -> int:
    return owner_of(_windows(ON_SCREEN), hwnd)


def is_window(hwnd: int) -> bool:
    return _info(hwnd) is not None


def root_of(hwnd: int) -> int:
    return hwnd or 0


def process_name(pid: int) -> str:
    """The app's name as the Dock shows it ("Safari", "Google Chrome", "Code"), else its process's."""
    if not pid:
        return ""
    app = _running_app(pid)
    name = app.localizedName() if app is not None else None
    if name:
        return str(name)
    try:
        buffer = ctypes.create_string_buffer(256)
        if ctypes.CDLL("/usr/lib/libproc.dylib").proc_name(pid, buffer, 256) > 0:
            return buffer.value.decode("utf-8", "replace")
    except OSError:
        pass
    return ""


def describe_window(hwnd: int) -> tuple[str, str]:
    if not hwnd:
        return "", ""
    window = _info(hwnd)
    if window is None:
        return "", ""
    return process_name(window.pid), _title(window)


def protected_app(pid: int) -> str:
    app = _running_app(pid)
    bundle = str(app.bundleIdentifier() or "") if app is not None else ""
    name = process_name(pid)
    if bundle.startswith(PROTECTED_BUNDLES) or name.lower() in PROTECTED_NAMES:
        return (
            f"{name or 'That app'} holds passwords or system settings, so Sidelight never works in it: do that "
            "yourself."
        )
    return ""


def foreground_window() -> int:
    """The front window of the app that has the keyboard."""
    try:
        app = api.appkit().NSWorkspace.sharedWorkspace().frontmostApplication()
        pid = int(app.processIdentifier()) if app is not None else 0
    except Exception:  # noqa: BLE001
        return 0
    if not pid:
        return 0
    windows = [w for w in _windows(ON_SCREEN) if w.pid == pid and w.alpha > 0.01 and w.rect.w >= 8 and w.rect.h >= 8]
    normal = next((w for w in windows if w.layer == NORMAL_LAYER), None)
    window = normal or next((w for w in windows if is_app_window(w) or pid == os.getpid()), None)
    return window.number if window is not None else 0


def _own_window(hwnd: int) -> Any:
    """Sidelight's own NSWindow with that number, or None."""
    if not hwnd or not _cocoa():
        return None
    try:
        return api.appkit().NSApplication.sharedApplication().windowWithWindowNumber_(hwnd)
    except Exception:  # noqa: BLE001
        return None


def force_foreground(hwnd: int) -> bool:
    window = _own_window(hwnd)
    if window is None:
        return bring_to_front(hwnd) if _info(hwnd) is not None and window_pid(hwnd) != os.getpid() else False
    app = api.appkit().NSApplication.sharedApplication()
    app.activateIgnoringOtherApps_(True)
    window.makeKeyAndOrderFront_(None)
    return True


def _ax_window(window: CGWindow) -> ax.Node | None:
    match = _matching(window)
    return match[3] if match is not None else None


def bring_to_front(hwnd: int) -> bool:
    """Un-minimize (un-hide) the window, raise it above the app's other windows and activate its app."""
    window = _info(hwnd)
    if window is None:
        return False
    if window.pid == os.getpid():
        return force_foreground(hwnd)
    _ax_titles.pop(window.pid, None)  # fresh: it may just have been minimized or moved
    raised = False
    element = _ax_window(window)
    if element is not None:
        if element.get("AXMinimized"):
            element.set("AXMinimized", False)
        raised = element.perform("AXRaise")
        element.set("AXMain", True)
        ax.application(window.pid).set("AXFrontmost", True)
    app = _running_app(window.pid)
    if app is not None:
        if app.isHidden():
            app.unhide()
        appkit = api.appkit()
        raised = bool(app.activateWithOptions_(getattr(appkit, "NSApplicationActivateIgnoringOtherApps", 2))) or raised
    return raised


def make_room(hwnd: int, area: Rect) -> SavedWindow | None:
    window = _info(hwnd)
    element = _ax_window(window) if window is not None else None
    if window is None or element is None or element.get("AXFullScreen"):
        return None  # can't be told (no Accessibility permission), or full screen in a Space of its own
    saved = SavedWindow(hwnd, b"", window.rect, False)
    _move(element, area)
    now = window_rect(hwnd)
    if now is None or abs(now.x - area.x) > MOVED_TOLERANCE_PX or abs(now.right - area.right) > MOVED_TOLERANCE_PX:
        restore_window(saved, force=True)  # it keeps its own size: leave it as it was
        return None
    saved.moved_to = now
    return saved


def _move(element: ax.Node, area: Rect) -> None:
    # Position, size, position again: macOS keeps a window on its screen, so a size that doesn't fit yet is cut short.
    # A Chromium browser woken for its page (AXEnhancedUserInterface) animates such moves and can end elsewhere:
    # that's off while it moves, as window managers do.
    app = ax.application(element.pid()) if element.pid() else None
    enhanced = app is not None and app.get("AXEnhancedUserInterface") is True
    if enhanced:
        app.set("AXEnhancedUserInterface", False)
    try:
        element.set("AXPosition", (float(area.x), float(area.y)))
        element.set("AXSize", (float(area.w), float(area.h)))
        element.set("AXPosition", (float(area.x), float(area.y)))
    finally:
        if enhanced:
            app.set("AXEnhancedUserInterface", True)


def still_moved(saved: SavedWindow) -> bool:
    window = _info(saved.hwnd)
    there = saved.moved_to
    if window is None or there is None or not window.onscreen:
        return False
    now = window.rect
    return max(abs(now.x - there.x), abs(now.y - there.y), abs(now.w - there.w), abs(now.h - there.h)) <= MOVED_TOLERANCE_PX


def restore_window(saved: SavedWindow, *, force: bool = False) -> bool:
    window = _info(saved.hwnd)
    if window is None or (not force and not still_moved(saved)):
        return False
    _ax_titles.pop(window.pid, None)
    element = _ax_window(window)
    if element is None:
        return False
    _move(element, saved.outer)
    return True


def cursor_pos() -> tuple[int, int]:
    try:
        quartz = api.quartz()
        point = quartz.CGEventGetLocation(quartz.CGEventCreate(None))
    except Exception:  # noqa: BLE001
        return 0, 0
    return round(point.x), round(point.y)


_clicks: int | None = None


def mouse_button_state() -> tuple[bool, bool]:
    """(down now, pressed since the last call): a quick click between two calls counts too."""
    global _clicks
    try:
        quartz = api.quartz()
        state = quartz.kCGEventSourceStateCombinedSessionState
        down = bool(quartz.CGEventSourceButtonState(state, quartz.kCGMouseButtonLeft))
        clicks = int(quartz.CGEventSourceCounterForEventType(state, quartz.kCGEventLeftMouseDown))
    except Exception:  # noqa: BLE001
        return False, False
    pressed = _clicks is not None and clicks != _clicks
    _clicks = clicks
    return down, pressed


def left_button_down() -> bool:
    return mouse_button_state()[0]


def monitors() -> list[MonitorInfo]:
    try:
        screens = list(api.appkit().NSScreen.screens() or [])
    except Exception:  # noqa: BLE001
        return []

    def rect(frame: Any) -> tuple[tuple[float, float], tuple[float, float]]:
        return (float(frame.origin.x), float(frame.origin.y)), (float(frame.size.width), float(frame.size.height))

    frames = []
    for screen in screens:
        name = screen.localizedName() if hasattr(screen, "localizedName") else ""
        frames.append((rect(screen.frame()), rect(screen.visibleFrame()), str(name or "")))
    return screen_rects(frames)


def set_capture_excluded(hwnd: int, excluded: bool) -> bool:
    """Leave the window out of screenshots and screen sharing (``NSWindowSharingNone``). macOS 15 and later can
    still show it to apps that capture through ScreenCaptureKit, so Sidelight also hides its drawings around its own
    screenshots (see :mod:`sidelight.ui.capture_shield`)."""
    window = _own_window(hwnd)
    if window is None:
        return False
    window.setSharingType_(NS_WINDOW_SHARING_NONE if excluded else NS_WINDOW_SHARING_READ_ONLY)
    return True


def native_id(widget: Any) -> int:
    """The window number of one of Sidelight's widgets (Qt's ``winId()`` is its NSView)."""
    if _cocoa():
        try:
            view = api.objc().objc_object(c_void_p=int(widget.winId()))
            window = view.window()
            if window is not None:
                return int(window.windowNumber())
        except Exception:  # noqa: BLE001
            log.debug("no window number", exc_info=True)
    return int(widget.winId())


def _ns_window(widget: Any) -> Any:
    if not _cocoa():
        return None
    try:
        return api.objc().objc_object(c_void_p=int(widget.winId())).window()
    except Exception:  # noqa: BLE001
        return None


def overlay_behavior(behavior: int) -> int:
    """On every Space and over full-screen apps (Qt gives tool windows "move to the active Space", which AppKit
    refuses together with "on every Space")."""
    return (behavior & ~MOVE_TO_ACTIVE_SPACE) | CAN_JOIN_ALL_SPACES | FULL_SCREEN_AUXILIARY


_click_through: set[int] = set()  # Sidelight's windows that let clicks through (WindowTransparentForInput)


def prepare_overlay(widget: Any, *, above_menu_bar: bool = False) -> None:
    window = _ns_window(widget)
    if window is None:
        return
    from PySide6.QtCore import Qt

    number = int(window.windowNumber())
    if widget.windowFlags() & Qt.WindowType.WindowTransparentForInput:
        _click_through.add(number)
    else:
        _click_through.discard(number)
    widget.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)  # Qt keeps it if it remakes the window
    window.setHidesOnDeactivate_(False)  # a Mac hides an app's tool windows once another app is active
    window.setCollectionBehavior_(overlay_behavior(int(window.collectionBehavior())))
    if above_menu_bar:
        window.setLevel_(OVER_MENU_BAR_LEVEL)


def set_app_user_model_id(app_id: str) -> None:
    """Nothing to do: that's how Windows groups an app's windows on the taskbar."""


def prepare_app(app: Any) -> None:
    """An "accessory" app: no Dock icon and no menu bar of its own (the bundled app says so in its Info.plist with
    LSUIElement; run from source, Python starts as a regular app until this). The keys of the app menu Qt makes
    (never shown) go to the panel instead, so ⌘H opens the chat history as Ctrl+H does on Windows."""
    if not _cocoa():
        return
    try:
        ns_app = api.appkit().NSApplication.sharedApplication()
        ns_app.setActivationPolicy_(ACCESSORY_APP)
        free_menu_keys(ns_app.mainMenu())
    except Exception:  # noqa: BLE001
        log.debug("couldn't make Sidelight an accessory app", exc_info=True)


_handlers: dict[str, Any] = {}  # Apple event -> its handler: kept, or it would be freed while macOS still calls it


def on_reopen(callback: Callable[[], None]) -> None:
    """Opened again while it runs (the Finder, Launchpad, Spotlight): macOS doesn't start a second Sidelight, it sends
    this one a "reopen" Apple event; then ``callback`` runs (on the main thread)."""
    _on_apple_event("rapp", callback)


def on_quit(callback: Callable[[], None]) -> None:
    """macOS asks Sidelight to quit (System Settings' Quit & Reopen once a permission is on, logging out, Activity
    Monitor): ``callback`` quits it. AppKit's own answer is no while a sheet is open, and Settings is one (on the
    panel) when Quit & Reopen comes from Settings → Permissions."""
    _on_apple_event("quit", callback)


def _on_apple_event(event_id: str, callback: Callable[[], None]) -> None:
    """``callback`` handles the core Apple event ``event_id`` instead of AppKit. It's put in now and again once the
    event loop runs: AppKit puts in its own handlers as it finishes launching, when the loop starts."""
    if not _cocoa() or event_id in _handlers:
        return
    try:
        handler = _apple_event_handler_class(api.objc()).alloc().init()
    except Exception:  # noqa: BLE001
        log.debug("couldn't make a handler for the %s Apple event", event_id, exc_info=True)
        return
    handler.callback = callback
    _handlers[event_id] = handler

    def install() -> None:
        try:
            api.appkit().NSAppleEventManager.sharedAppleEventManager().setEventHandler_andSelector_forEventClass_andEventID_(
                handler, "handleEvent:withReplyEvent:", fourcc("aevt"), fourcc(event_id)
            )
        except Exception:  # noqa: BLE001
            log.debug("couldn't handle the %s Apple event", event_id, exc_info=True)

    install()
    from PySide6.QtCore import QTimer

    QTimer.singleShot(0, install)


def fourcc(code: str) -> int:
    return int.from_bytes(code.encode("ascii"), "big")


@cache
def _apple_event_handler_class(objc: Any) -> Any:
    ns_object = objc.lookUpClass("NSObject")

    class SidelightAppleEventHandler(ns_object):  # an Objective-C class: defined once per process
        callback = None

        @objc.typedSelector(b"v@:@@")
        def handleEvent_withReplyEvent_(self, event, reply):  # noqa: N802 - the selector macOS calls
            try:
                if self.callback is not None:
                    self.callback()
            except Exception:  # noqa: BLE001 - never into AppKit
                log.exception("Handling an Apple event failed")

    return SidelightAppleEventHandler


def free_menu_keys(menu: Any) -> int:
    """Take the keys off the app menu's items in :data:`FREED_MENU_ACTIONS`; returns how many."""
    freed = 0
    for top in list(menu.itemArray() or ()) if menu is not None else ():
        submenu = top.submenu()
        for item in list(submenu.itemArray() or ()) if submenu is not None else ():
            action = item.action()
            name = action.decode() if isinstance(action, bytes) else str(action or "")
            if name in FREED_MENU_ACTIONS and item.keyEquivalent():
                item.setKeyEquivalent_("")
                freed += 1
    return freed
