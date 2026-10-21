"""Full-screen region selector: drag a rectangle, or click a window to capture it.

One overlay per monitor shows a frozen screenshot of that monitor (so the selection matches exactly what the
user saw), dims everything except the active selection and snaps to the window under the mouse.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import partial

from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from glanceai.capture.models import ScreenCapture
from glanceai.capture.screens import ScreenGeom, crop_physical, encode_png, grab_screen, screen_geoms
from glanceai.geometry import Rect
from glanceai.platform import win32

log = logging.getLogger(__name__)

HINT = "Drag to select an area   •   Click a window   •   Enter: whole screen   •   Esc: cancel"
ACCENT = QColor("#5b9cff")


@dataclass
class WindowSnap:
    local: QRectF  # overlay-local logical rect
    physical: Rect  # absolute physical rect, clipped to the overlay's screen
    window: win32.WindowInfo


@dataclass
class OverlayResult:
    kind: str  # region | window | screen
    physical: Rect
    window: win32.WindowInfo | None = None


class SelectionOverlay(QWidget):
    finished = Signal(object)  # OverlayResult | None

    def __init__(self, geom: ScreenGeom, snapshot: QImage, snaps: list[WindowSnap], show_hint: bool) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.geom = geom
        self._pixmap = QPixmap.fromImage(snapshot)
        self._pixmap.setDevicePixelRatio(snapshot.width() / max(1, geom.logical.width()))
        self._snaps = snaps
        self._show_hint = show_hint
        self._press: QPoint | None = None
        self._drag: QRect | None = None
        self._hover: WindowSnap | None = None
        self._done = False
        self.winId()  # create the native window now so it can be pinned to its monitor
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(geom.screen)
        self.setGeometry(geom.logical)

    # ---- input -------------------------------------------------------------------------------------------

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self._finish(None)
        elif event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position().toPoint()
            self._drag = None
            self.update()

    def mouseMoveEvent(self, event) -> None:
        pos = event.position().toPoint()
        if self._press is not None:
            if self._drag is not None or (pos - self._press).manhattanLength() > 4:
                self._drag = QRect(self._press, pos).normalized().intersected(self.rect())
        else:
            self._hover = self.snap_at(pos)
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        drag = self._drag
        self._press, self._drag = None, None
        if drag is not None and drag.width() >= 4 and drag.height() >= 4:
            self._finish(OverlayResult("region", self.geom.local_logical_to_physical(QRectF(drag))))
            return
        snap = self.snap_at(event.position().toPoint())
        if snap is not None:
            self._finish(OverlayResult("window", snap.physical, snap.window))
        else:
            self._finish(OverlayResult("screen", self.geom.physical))

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._finish(None)
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._finish(OverlayResult("screen", self.geom.physical))
        else:
            super().keyPressEvent(event)

    def snap_at(self, pos: QPoint) -> WindowSnap | None:
        point = QPointF(pos)
        return next((snap for snap in self._snaps if snap.local.contains(point)), None)

    def _finish(self, result: OverlayResult | None) -> None:
        if not self._done:
            self._done = True
            self.finished.emit(result)

    # ---- painting ----------------------------------------------------------------------------------------

    def _active_rect(self) -> QRectF | None:
        if self._drag is not None:
            return QRectF(self._drag)
        if self._press is None and self._hover is not None:
            return self._hover.local
        return None

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._pixmap)
        veil = QColor(6, 8, 14, 140)
        everything = QPainterPath()
        everything.addRect(QRectF(self.rect()))
        active = self._active_rect()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if active is None:
            painter.fillPath(everything, veil)
        else:
            hole = QPainterPath()
            hole.addRect(active)
            painter.fillPath(everything.subtracted(hole), veil)
            painter.setPen(QPen(ACCENT, 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(active.adjusted(1, 1, -1, -1))
            self._draw_pill(painter, self._label_text(active), active)
        if self._show_hint:
            self._draw_pill(painter, HINT, None)

    def _label_text(self, rect: QRectF) -> str:
        size = f"{round(rect.width() * self.geom.dpr)} × {round(rect.height() * self.geom.dpr)}"
        if self._drag is None and self._hover is not None:
            title = self._hover.window.title or self._hover.window.class_name
            if len(title) > 70:
                title = title[:67] + "..."
            return f"{title}   {size}" if title else size
        return size

    def _draw_pill(self, painter: QPainter, text: str, anchor: QRectF | None) -> None:
        font = QFont("Segoe UI", 10)
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        width, height = metrics.horizontalAdvance(text) + 24, metrics.height() + 12
        if anchor is None:  # instruction banner, top centre
            box = QRectF((self.width() - width) / 2, 28, width, height)
        else:
            y = anchor.top() - height - 6 if anchor.top() - height - 6 >= 0 else anchor.top() + 6
            x = min(max(anchor.left(), 4), self.width() - width - 4)
            box = QRectF(x, y, width, height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(20, 22, 30, 225))
        painter.drawRoundedRect(box, height / 2, height / 2)
        painter.setPen(QColor("#e4e4e7"))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)


class RegionSelector(QObject):
    """Shows one :class:`SelectionOverlay` per monitor and turns the selection into a :class:`ScreenCapture`."""

    captured = Signal(object)
    cancelled = Signal()

    def __init__(self, max_side, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._max_side = max_side  # callable -> int, read at capture time so settings changes apply
        self._overlays: list[SelectionOverlay] = []
        self._shots: dict[int, tuple[ScreenGeom, QImage]] = {}
        self._windows: list[win32.WindowInfo] = []

    @property
    def active(self) -> bool:
        return bool(self._overlays)

    def start(self) -> None:
        if self.active:
            return
        self._windows = win32.top_level_windows(exclude_pid=os.getpid())
        cursor = QCursor.pos()
        for geom in screen_geoms():
            image = grab_screen(geom)
            snaps = []
            for window in self._windows:
                clipped = window.rect.intersected(geom.physical)
                if clipped is not None:
                    snaps.append(WindowSnap(geom.physical_to_local_logical(clipped), clipped, window))
            overlay = SelectionOverlay(geom, image, snaps, show_hint=geom.logical.contains(cursor))
            overlay.finished.connect(partial(self._on_finished, overlay))
            self._overlays.append(overlay)
            self._shots[id(overlay)] = (geom, image)
        for overlay in self._overlays:
            overlay.show()
        target = next((o for o in self._overlays if o.geom.logical.contains(cursor)), None)
        target = target or (self._overlays[0] if self._overlays else None)
        if target is not None:
            target.raise_()
            target.activateWindow()
            win32.force_foreground(int(target.winId()))
            target.setFocus()

    def cancel(self) -> None:
        if self.active:
            self._close_all()
            self.cancelled.emit()

    def _close_all(self) -> None:
        overlays, self._overlays = self._overlays, []
        for overlay in overlays:
            overlay.hide()
            overlay.close()

    def _on_finished(self, overlay: SelectionOverlay, result: OverlayResult | None) -> None:
        geom, image = self._shots.pop(id(overlay), (None, None))
        self._shots.clear()
        self._close_all()
        if result is None or geom is None or image is None:
            self.cancelled.emit()
            return
        png, width, height = encode_png(crop_physical(image, geom, result.physical), self._max_side())
        window = result.window
        if window is None and result.kind == "region":
            cx, cy = result.physical.center
            window = next((w for w in self._windows if w.rect.contains(cx, cy)), None)
        app = win32.process_name(window.pid) if window else ""
        title = window.title if window else ""
        self.captured.emit(ScreenCapture(png, width, height, result.kind, result.physical, app, title))
