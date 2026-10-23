"""Thin ctypes bindings for the Win32 APIs GlanceAI needs (no pywin32 dependency).

All coordinates are physical pixels on the virtual desktop; Qt makes the process per-monitor DPI aware (v2).
Every function degrades to a harmless default on other platforms.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from collections.abc import Collection
from ctypes import wintypes as wt
from dataclasses import dataclass

from glanceai.geometry import Rect

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

GWL_EXSTYLE = -20
GWL_STYLE = -16
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
LWA_ALPHA = 0x2
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
GA_ROOT = 2
GW_HWNDNEXT = 2
SW_RESTORE = 9
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
WDA_NONE = 0x00
WDA_EXCLUDEFROMCAPTURE = 0x11
MONITORINFOF_PRIMARY = 0x1
DESKTOP_CLASSES = {"Progman", "WorkerW"}


@dataclass(frozen=True)
class MonitorInfo:
    device: str
    rect: Rect
    work: Rect
    primary: bool


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    rect: Rect
    title: str
    class_name: str
    pid: int
    minimized: bool = False


if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi")
    shell32 = ctypes.WinDLL("shell32")

    WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    MONITORENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("rcMonitor", wt.RECT),
            ("rcWork", wt.RECT),
            ("dwFlags", wt.DWORD),
            ("szDevice", wt.WCHAR * 32),
        ]

    def _sig(fn, restype, *argtypes):
        fn.restype = restype
        fn.argtypes = list(argtypes)

    _sig(user32.GetCursorPos, wt.BOOL, ctypes.POINTER(wt.POINT))
    _sig(user32.EnumWindows, wt.BOOL, WNDENUMPROC, wt.LPARAM)
    _sig(user32.IsWindowVisible, wt.BOOL, wt.HWND)
    _sig(user32.IsIconic, wt.BOOL, wt.HWND)
    _sig(user32.GetWindowTextLengthW, ctypes.c_int, wt.HWND)
    _sig(user32.GetWindowTextW, ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
    _sig(user32.GetClassNameW, ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
    _sig(user32.GetWindowThreadProcessId, wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
    _sig(user32.GetWindowRect, wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
    _sig(user32.GetWindowLongPtrW, ctypes.c_ssize_t, wt.HWND, ctypes.c_int)
    _sig(
        user32.GetLayeredWindowAttributes,
        wt.BOOL,
        wt.HWND,
        ctypes.POINTER(wt.DWORD),
        ctypes.POINTER(ctypes.c_ubyte),
        ctypes.POINTER(wt.DWORD),
    )
    _sig(user32.WindowFromPoint, wt.HWND, wt.POINT)
    _sig(user32.GetWindow, wt.HWND, wt.HWND, wt.UINT)
    _sig(user32.ShowWindow, wt.BOOL, wt.HWND, ctypes.c_int)
    _sig(user32.IsWindow, wt.BOOL, wt.HWND)
    _sig(user32.GetAncestor, wt.HWND, wt.HWND, wt.UINT)
    _sig(user32.GetForegroundWindow, wt.HWND)
    _sig(user32.SetForegroundWindow, wt.BOOL, wt.HWND)
    _sig(user32.BringWindowToTop, wt.BOOL, wt.HWND)
    _sig(user32.AttachThreadInput, wt.BOOL, wt.DWORD, wt.DWORD, wt.BOOL)
    _sig(user32.SetWindowDisplayAffinity, wt.BOOL, wt.HWND, wt.DWORD)
    _sig(user32.EnumDisplayMonitors, wt.BOOL, wt.HDC, ctypes.POINTER(wt.RECT), MONITORENUMPROC, wt.LPARAM)
    _sig(user32.GetMonitorInfoW, wt.BOOL, wt.HMONITOR, ctypes.POINTER(MONITORINFOEXW))
    _sig(user32.RegisterHotKey, wt.BOOL, wt.HWND, ctypes.c_int, wt.UINT, wt.UINT)
    _sig(user32.UnregisterHotKey, wt.BOOL, wt.HWND, ctypes.c_int)
    _sig(user32.GetMessageW, ctypes.c_int, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
    _sig(user32.PeekMessageW, wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT)
    _sig(user32.PostThreadMessageW, wt.BOOL, wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM)
    _sig(kernel32.GetCurrentThreadId, wt.DWORD)
    _sig(kernel32.OpenProcess, wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
    _sig(kernel32.QueryFullProcessImageNameW, wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD))
    _sig(kernel32.CloseHandle, wt.BOOL, wt.HANDLE)
    _sig(dwmapi.DwmGetWindowAttribute, ctypes.c_long, wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD)
    _sig(shell32.SetCurrentProcessExplicitAppUserModelID, ctypes.c_long, wt.LPCWSTR)


def cursor_pos() -> tuple[int, int]:
    if not IS_WINDOWS:
        return 0, 0
    pt = wt.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def monitors() -> list[MonitorInfo]:
    if not IS_WINDOWS:
        return []
    found: list[MonitorInfo] = []

    def _cb(hmon, _hdc, _rect, _lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            m, w = info.rcMonitor, info.rcWork
            found.append(
                MonitorInfo(
                    device=info.szDevice,
                    rect=Rect.from_ltrb(m.left, m.top, m.right, m.bottom),
                    work=Rect.from_ltrb(w.left, w.top, w.right, w.bottom),
                    primary=bool(info.dwFlags & MONITORINFOF_PRIMARY),
                )
            )
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), 0)
    return found


def window_title(hwnd: int) -> str:
    if not IS_WINDOWS or not hwnd:
        return ""
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def class_name(hwnd: int) -> str:
    if not IS_WINDOWS or not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_style(hwnd: int) -> int:
    if not IS_WINDOWS or not hwnd:
        return 0
    return int(user32.GetWindowLongPtrW(hwnd, GWL_STYLE))


def window_pid(hwnd: int) -> int:
    if not IS_WINDOWS or not hwnd:
        return 0
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def window_rect(hwnd: int) -> Rect | None:
    """Visible window bounds (DWM extended frame, i.e. without the invisible resize borders)."""
    if not IS_WINDOWS or not hwnd:
        return None
    r = wt.RECT()
    if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
    rect = Rect.from_ltrb(r.left, r.top, r.right, r.bottom)
    return None if rect.is_empty() else rect


def is_cloaked(hwnd: int) -> bool:
    if not IS_WINDOWS:
        return False
    cloaked = wt.DWORD()
    hr = dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return hr == 0 and cloaked.value != 0


def _is_invisible_overlay(hwnd: int) -> bool:
    exstyle = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    if not exstyle & WS_EX_LAYERED:
        return False
    if exstyle & WS_EX_TRANSPARENT:
        return True  # click-through overlays (game bars, highlighters, ...)
    alpha, flags = ctypes.c_ubyte(), wt.DWORD()
    if user32.GetLayeredWindowAttributes(hwnd, None, ctypes.byref(alpha), ctypes.byref(flags)):
        return bool(flags.value & LWA_ALPHA) and alpha.value == 0
    return False


def process_name(pid: int) -> str:
    if not IS_WINDOWS or not pid:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
    finally:
        kernel32.CloseHandle(handle)
    return ""


def top_level_windows(exclude_pid: int | None = None, include_minimized: bool = False) -> list[WindowInfo]:
    """Visible top-level windows in z-order (topmost first); minimized ones only with ``include_minimized``."""
    if not IS_WINDOWS:
        return []
    result: list[WindowInfo] = []

    def _cb(hwnd, _lparam):
        try:
            if not hwnd or not user32.IsWindowVisible(hwnd) or is_cloaked(hwnd):
                return True
            minimized = bool(user32.IsIconic(hwnd))
            if minimized and not include_minimized:
                return True
            if _is_invisible_overlay(hwnd):
                return True
            cls = class_name(hwnd)
            if cls in DESKTOP_CLASSES:
                return True
            pid = window_pid(hwnd)
            if exclude_pid is not None and pid == exclude_pid:
                return True
            rect = window_rect(hwnd)
            if rect is None or rect.w < 8 or rect.h < 8:
                return True
            result.append(WindowInfo(int(hwnd), rect, window_title(hwnd), cls, pid, minimized))
        except Exception:  # noqa: BLE001 - never let one odd window abort enumeration
            log.debug("window enumeration error", exc_info=True)
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return result


def root_window_at(x: int, y: int, see_through: Collection[int] = ()) -> int:
    """The top-level window at (x, y). Windows in ``see_through`` (e.g. Glance's own overlays) are looked through."""
    if not IS_WINDOWS:
        return 0
    hwnd = user32.WindowFromPoint(wt.POINT(x, y))
    if not hwnd:
        return 0
    root = int(user32.GetAncestor(hwnd, GA_ROOT) or hwnd)
    if root not in see_through:
        return root
    below = user32.GetWindow(root, GW_HWNDNEXT)  # down the z-order: the first window shown at that point
    while below:
        if (
            int(below) not in see_through
            and user32.IsWindowVisible(below)
            and not user32.IsIconic(below)
            and not is_cloaked(below)
            and not _is_invisible_overlay(below)
        ):
            rect = window_rect(below)
            if rect is not None and rect.contains(x, y):
                return int(below)
        below = user32.GetWindow(below, GW_HWNDNEXT)
    return 0


def root_of(hwnd: int) -> int:
    """The top-level window that ``hwnd`` belongs to."""
    if not IS_WINDOWS or not hwnd:
        return 0
    return int(user32.GetAncestor(hwnd, GA_ROOT) or hwnd)


def describe_window(hwnd: int) -> tuple[str, str]:
    """(process executable, window title) for a top-level window."""
    if not hwnd:
        return "", ""
    return process_name(window_pid(hwnd)), window_title(hwnd)


def foreground_window() -> int:
    if not IS_WINDOWS:
        return 0
    return int(user32.GetForegroundWindow() or 0)


def force_foreground(hwnd: int) -> bool:
    """Bring one of our windows to the foreground even when another app currently owns it."""
    if not IS_WINDOWS or not hwnd or not user32.IsWindow(hwnd):
        return False
    if user32.GetForegroundWindow() == hwnd or user32.SetForegroundWindow(hwnd):
        return True
    foreground = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
    this_thread = kernel32.GetCurrentThreadId()
    attached = bool(fg_thread and fg_thread != this_thread and user32.AttachThreadInput(this_thread, fg_thread, True))
    try:
        user32.BringWindowToTop(hwnd)
        return bool(user32.SetForegroundWindow(hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(this_thread, fg_thread, False)


def bring_to_front(hwnd: int) -> bool:
    """Show a window in front of the others: restored if it's minimized, then made the foreground window."""
    if not IS_WINDOWS or not hwnd or not user32.IsWindow(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    return force_foreground(hwnd)


def set_capture_excluded(hwnd: int, excluded: bool) -> bool:
    """Hide a window from screenshots/screen sharing (Windows 10 2004+). Returns False if unsupported."""
    if not IS_WINDOWS or not hwnd or not user32.IsWindow(hwnd):
        return False
    return bool(user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE if excluded else WDA_NONE))


def set_app_user_model_id(app_id: str) -> None:
    if IS_WINDOWS:
        shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
