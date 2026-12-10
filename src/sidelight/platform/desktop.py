"""Windows, monitors, the mouse pointer and the keyboard focus, the same way on every OS.

The rest of Sidelight talks to the desktop through these functions; each one calls the backend of the system it runs
on (see :data:`sidelight.platform.BACKEND`) at the moment it's called:

- Windows: :mod:`sidelight.platform.win32` (Win32 and DWM through ctypes),
- macOS: :mod:`sidelight.platform.macos.desktop` (Quartz window lists and events, AppKit, Accessibility),
- Linux: :mod:`sidelight.platform.linux.desktop`, a stub that finds no windows, so the features that need them say
  they aren't available there yet.

A window is identified by an ``int``: its handle (HWND) on Windows, its window number (CGWindowID) on a Mac.
Positions are physical pixels of the virtual desktop on Windows. On a Mac they are points, the unit Quartz, the
Accessibility API and Qt's logical coordinates all use (:data:`PHYSICAL_IS_LOGICAL`): a Retina screenshot has two
pixels per point, which :func:`sidelight.capture.screens.crop_physical` takes care of.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Collection
from functools import cache
from types import ModuleType
from typing import Any

from sidelight.geometry import Rect
from sidelight.platform import BACKEND
from sidelight.platform.win32 import MonitorInfo, SavedWindow, WindowInfo

__all__ = [
    "BACKEND", "CAPTURE_EXCLUSION_RELIABLE", "PHYSICAL_IS_LOGICAL", "Job", "MonitorInfo", "SavedWindow", "WindowInfo", "backend", "bring_to_front",
    "cursor_pos", "describe_window", "force_foreground", "foreground_window", "is_window", "left_button_down",
    "make_room", "monitors", "mouse_button_state", "native_id", "outer_rect", "prepare_overlay", "process_elevated",
    "process_handle", "process_name", "protected_app", "restore_window", "root_of", "root_window_at",
    "set_app_user_model_id", "set_capture_excluded", "still_moved", "top_level_windows", "window_owner",
    "window_pid", "window_rect", "window_title",
]

BACKENDS = {
    "windows": "sidelight.platform.win32",
    "macos": "sidelight.platform.macos.desktop",
    "linux": "sidelight.platform.linux.desktop",
}
# On a Mac the desktop's coordinates are points, like Qt's logical ones: there a "physical" pixel is a point.
PHYSICAL_IS_LOGICAL = BACKEND == "macos"
# Whether a window hidden from capture is hidden from every screenshot. macOS 15 and later still show it to apps that
# record through ScreenCaptureKit, so there Sidelight also makes its windows invisible while it takes a screenshot.
CAPTURE_EXCLUSION_RELIABLE = BACKEND != "macos"


@cache
def backend() -> ModuleType:
    """The module that does the work on this system."""
    return importlib.import_module(BACKENDS[BACKEND])


# ---- windows -------------------------------------------------------------------------------------------------------


def top_level_windows(exclude_pid: int | None = None, include_minimized: bool = False) -> list[WindowInfo]:
    """The windows on show, the one in front first; minimized ones too with ``include_minimized``."""
    return backend().top_level_windows(exclude_pid=exclude_pid, include_minimized=include_minimized)


def root_window_at(x: int, y: int, see_through: Collection[int] = ()) -> int:
    """The window shown at (x, y), looking through the windows in ``see_through`` (Sidelight's own overlays)."""
    return backend().root_window_at(x, y, see_through)


def window_rect(hwnd: int) -> Rect | None:
    """Where a window is on the screen (its visible frame)."""
    return backend().window_rect(hwnd)


def outer_rect(hwnd: int) -> Rect | None:
    """The rect the system moves and sizes (on Windows with its invisible resize borders)."""
    return backend().outer_rect(hwnd)


def window_title(hwnd: int) -> str:
    return backend().window_title(hwnd)


def window_pid(hwnd: int) -> int:
    """The process that owns a window."""
    return backend().window_pid(hwnd)


def window_owner(hwnd: int) -> int:
    """The window a dialog (or a Mac sheet) belongs to, or 0."""
    return backend().window_owner(hwnd)


def is_window(hwnd: int) -> bool:
    """Whether ``hwnd`` is (still) a window."""
    return backend().is_window(hwnd)


def root_of(hwnd: int) -> int:
    """The top-level window ``hwnd`` belongs to."""
    return backend().root_of(hwnd)


def describe_window(hwnd: int) -> tuple[str, str]:
    """(app, window title): the app is its executable on Windows ("msedge.exe"), its name on a Mac ("Safari")."""
    return backend().describe_window(hwnd)


def process_name(pid: int) -> str:
    """The app a process is: "msedge.exe" on Windows, "Safari" on a Mac."""
    return backend().process_name(pid)


def foreground_window() -> int:
    """The window that has the keyboard (on a Mac: the front window of the active app)."""
    return backend().foreground_window()


def force_foreground(hwnd: int) -> bool:
    """Give one of Sidelight's windows the keyboard, even when another app has it."""
    return backend().force_foreground(hwnd)


def bring_to_front(hwnd: int) -> bool:
    """Show a window in front of the others (restored if it's minimized) and give it the keyboard."""
    return backend().bring_to_front(hwnd)


def make_room(hwnd: int, area: Rect) -> SavedWindow | None:
    """Move and size a window to fill ``area``; what :func:`restore_window` needs to put it back, or None when it
    can't be moved (then it's left as it was)."""
    return backend().make_room(hwnd, area)


def still_moved(saved: SavedWindow) -> bool:
    """Whether a window from :func:`make_room` is still where Sidelight put it."""
    return backend().still_moved(saved)


def restore_window(saved: SavedWindow, *, force: bool = False) -> bool:
    """Put a window from :func:`make_room` back, unless the user moved it since (or ``force``)."""
    return backend().restore_window(saved, force=force)


def set_capture_excluded(hwnd: int, excluded: bool) -> bool:
    """Hide one of Sidelight's windows from screenshots and screen sharing; False where that can't be done."""
    return backend().set_capture_excluded(hwnd, excluded)


def native_id(widget: Any) -> int:
    """The window number other functions here take, for one of Sidelight's own top-level widgets."""
    return backend().native_id(widget)


def prepare_overlay(widget: Any, *, above_menu_bar: bool = False) -> None:
    """Let one of Sidelight's always-on-top windows show over every app, also full-screen ones (on a Mac: on every
    Space; with ``above_menu_bar``, also over the menu bar and the Dock). Call it once its native window exists."""
    backend().prepare_overlay(widget, above_menu_bar=above_menu_bar)


# ---- the pointer ---------------------------------------------------------------------------------------------------


def cursor_pos() -> tuple[int, int]:
    return backend().cursor_pos()


def mouse_button_state() -> tuple[bool, bool]:
    """(down now, pressed since the last call) for the primary mouse button."""
    return backend().mouse_button_state()


def left_button_down() -> bool:
    return mouse_button_state()[0]


def monitors() -> list[MonitorInfo]:
    return backend().monitors()


# ---- processes -----------------------------------------------------------------------------------------------------


def process_elevated(pid: int) -> bool | None:
    """Whether a process runs as administrator (root); None when the system won't say."""
    return backend().process_elevated(pid)


def protected_app(pid: int) -> str:
    """Why a task must never work in this process's windows ("" when it may): on a Mac, System Settings, Keychain
    Access and password managers. On Windows, apps running as administrator are refused instead."""
    return backend().protected_app(pid)


def set_app_user_model_id(app_id: str) -> None:
    backend().set_app_user_model_id(app_id)


def prepare_app(app: Any) -> None:
    """Once the QApplication exists. On a Mac: no Dock icon or menu bar of Sidelight's own, as it has no taskbar
    button on Windows (it lives at the screen's edge and in the menu bar)."""
    backend().prepare_app(app)


def on_reopen(callback: Callable[[], None]) -> None:
    """Call ``callback`` when Sidelight is opened again while it runs and the system tells this one instead of
    starting another (a Mac: the app opened from the Finder, Launchpad or Spotlight). Elsewhere a second start
    finds this one through :mod:`sidelight.single_instance`."""
    backend().on_reopen(callback)


def on_quit(callback: Callable[[], None]) -> None:
    """Call ``callback`` (which quits Sidelight) when the system asks Sidelight to quit (a Mac: System Settings' Quit
    & Reopen, logging out, Activity Monitor), even with Settings open. Windows closes it in its own ways."""
    backend().on_quit(callback)


def process_handle(process: Any) -> int:
    """What :class:`Job` takes for a started ``subprocess.Popen``: its handle on Windows, its process id elsewhere."""
    return backend().process_handle(process)


def Job() -> Any:  # noqa: N802 - used like the class it makes
    """A command Sidelight runs goes in one: a Windows job object, a process group elsewhere. ``terminate()`` ends
    the command with everything it started."""
    return backend().Job()
