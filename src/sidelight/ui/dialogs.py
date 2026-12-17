"""Helpers for windows that open from the Sidelight panel (Settings, image previews)."""

from __future__ import annotations

import sys

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QScreen
from PySide6.QtWidgets import QDialog, QWidget

GAP = 12
FRAME_ALLOWANCE = 40  # title bar and borders; a window's frame size is only known once it has been shown


def attach_to(window: QWidget, host: QWidget) -> None:
    """Make ``window`` owned by ``host``'s top-level window so it always stays in front of it.

    Qt leaves dialogs of ``Qt.Tool`` windows (like the always-on-top panel) without a transient parent, i.e. without
    a Win32 owner, and such a dialog opens *behind* the topmost panel. Owned windows of an always-on-top host also
    get the always-on-top flag: Windows keeps a non-topmost owned window below its topmost owner.
    Call this before ``window`` is shown or its native window is created.
    """
    top = host.window()
    if top.windowFlags() & Qt.WindowType.WindowStaysOnTopHint:
        window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    window.winId()
    top.winId()
    if window.windowHandle() is not None and top.windowHandle() is not None:
        window.windowHandle().setTransientParent(top.windowHandle())


def open_beside(dialog: QDialog, host: QWidget) -> None:
    """Open ``dialog`` window-modal to ``host`` (after :func:`attach_to`), as ``QDialog.open()`` does. On a Mac,
    ``open()`` would turn it into a sheet hanging off the panel (and no longer always on top): there it's shown as a
    window of its own instead, still tied to the panel."""
    if sys.platform != "darwin":
        dialog.open()
        return
    dialog.setWindowModality(Qt.WindowModality.WindowModal)
    dialog.show()
    top = host.window()
    handle, owner = dialog.windowHandle(), top.windowHandle()
    if handle is not None and owner is not None and handle.transientParent() is None:
        handle.setTransientParent(owner)


def place_beside(window: QWidget, anchor: QRect, screen: QScreen, side: str, gap: int = GAP) -> None:
    """Move top-level ``window`` next to ``anchor`` (the panel) on ``screen``, so it doesn't cover the panel.

    It goes to the left of a panel docked on the right edge and to the right of one docked on the left edge,
    vertically centred; with no room beside the panel it is centred on the screen instead.
    """
    avail = screen.availableGeometry()
    window.adjustSize()
    width, height = window.width(), window.height() + FRAME_ALLOWANCE
    x = anchor.left() - gap - width if side != "left" else anchor.right() + 1 + gap
    if x < avail.left() or x + width > avail.right() + 1:
        x = avail.left() + (avail.width() - width) // 2
    y = avail.top() + max(0, (avail.height() - height) // 2)
    x = max(avail.left(), min(x, avail.right() + 1 - width))
    y = max(avail.top(), min(y, avail.bottom() + 1 - height))
    if window.windowHandle() is not None:
        window.windowHandle().setScreen(screen)  # never read window.screen(): see DockPreview.show_at
    window.move(x, y)
