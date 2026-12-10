"""Linux, for now: no other apps' windows are known (so features that need them say they aren't available), and the
pointer and monitors come from Qt. See :mod:`sidelight.platform.desktop` for what each function does."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from sidelight.geometry import Rect
from sidelight.platform.posix import Job, process_elevated, process_handle  # noqa: F401 - part of the backend
from sidelight.platform.win32 import MonitorInfo, SavedWindow, WindowInfo


def top_level_windows(exclude_pid: int | None = None, include_minimized: bool = False) -> list[WindowInfo]:
    return []


def root_window_at(x: int, y: int, see_through: Collection[int] = ()) -> int:
    return 0


def window_rect(hwnd: int) -> Rect | None:
    return None


def outer_rect(hwnd: int) -> Rect | None:
    return None


def window_title(hwnd: int) -> str:
    return ""


def window_pid(hwnd: int) -> int:
    return 0


def window_owner(hwnd: int) -> int:
    return 0


def is_window(hwnd: int) -> bool:
    return False


def root_of(hwnd: int) -> int:
    return hwnd or 0


def describe_window(hwnd: int) -> tuple[str, str]:
    return "", ""


def process_name(pid: int) -> str:
    try:
        with open(f"/proc/{int(pid)}/comm", encoding="utf-8") as file:
            return file.read().strip()
    except (OSError, ValueError):
        return ""


def protected_app(pid: int) -> str:
    return ""


def foreground_window() -> int:
    return 0


def force_foreground(hwnd: int) -> bool:
    return False


def bring_to_front(hwnd: int) -> bool:
    return False


def make_room(hwnd: int, area: Rect) -> SavedWindow | None:
    return None


def still_moved(saved: SavedWindow) -> bool:
    return False


def restore_window(saved: SavedWindow, *, force: bool = False) -> bool:
    return False


def set_capture_excluded(hwnd: int, excluded: bool) -> bool:
    return False


def native_id(widget: Any) -> int:
    return int(widget.winId())


def prepare_overlay(widget: Any, *, above_menu_bar: bool = False) -> None:
    return None


def cursor_pos() -> tuple[int, int]:
    """The pointer in physical pixels (Qt's position, times its screen's scale)."""
    from PySide6.QtGui import QCursor, QGuiApplication

    point = QCursor.pos()
    screen = QGuiApplication.screenAt(point)
    if screen is None:
        return point.x(), point.y()
    origin, dpr = screen.geometry().topLeft(), screen.devicePixelRatio() or 1.0
    return round(origin.x() + (point.x() - origin.x()) * dpr), round(origin.y() + (point.y() - origin.y()) * dpr)


def mouse_button_state() -> tuple[bool, bool]:
    return False, False


def left_button_down() -> bool:
    return False


def monitors() -> list[MonitorInfo]:
    return []


def set_app_user_model_id(app_id: str) -> None:
    return None


def prepare_app(app: Any) -> None:
    return None


def on_reopen(callback: Any) -> None:
    return None


def on_quit(callback: Any) -> None:
    return None
