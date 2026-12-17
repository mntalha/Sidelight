"""Snipping-Tool-style screenshots: a floating bar with Rectangle / Freeform / Window / Full screen modes.

One overlay per monitor shows a frozen screenshot of that monitor (so the selection matches exactly what the
user saw) and dims everything outside the selection. The bar sits at the top of the monitor under the mouse.
With "Ask instantly" on (the default) the capture is sent to the agent right away; holding Shift while
finishing a capture does the opposite for that one capture.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import partial

from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTransform,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QToolButton,
    QWidget,
)

from sidelight.capture.models import ScreenCapture
from sidelight.capture.screens import ScreenGeom, crop_physical, encode_png, grab_screen, screen_geoms
from sidelight.geometry import Rect
from sidelight.platform import desktop
from sidelight.ui.icons import set_glyph
from sidelight.ui.theme import pt, system_font

log = logging.getLogger(__name__)

MODES = ("rect", "freeform", "window")
MODE_INFO = {  # glyph, tooltip, hint
    "rect": ("snip_rect", "Rectangle (R)", "Drag to select an area"),
    "freeform": ("snip_free", "Freeform (F)", "Draw around what you want to capture"),
    "window": ("snip_window", "Window (W)", "Click a window"),
}
MODE_KEYS = {Qt.Key.Key_R: "rect", Qt.Key.Key_F: "freeform", Qt.Key.Key_W: "window"}
ACCENT = QColor("#4f8dff")
VEIL = QColor(6, 8, 14, 135)


@dataclass
class WindowSnap:
    local: QRectF  # overlay-local logical rect
    physical: Rect  # absolute physical rect, clipped to the overlay's screen
    window: desktop.WindowInfo


@dataclass
class OverlayResult:
    kind: str  # region | freeform | window | screen
    physical: Rect
    window: desktop.WindowInfo | None = None
    path: QPainterPath | None = None  # freeform outline in image pixels, relative to ``physical``'s top-left
    invert_send: bool = False  # Shift was held: do the opposite of "Ask instantly" for this capture


def mask_outside(image: QImage, path: QPainterPath, fill: QColor | None = None) -> QImage:
    """Keep only the pixels inside ``path`` (freeform snips); everything else becomes ``fill``."""
    result = QImage(image.size(), QImage.Format.Format_RGB32)
    result.fill(fill or QColor("white"))
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setClipPath(path)
    painter.drawImage(0, 0, image)
    painter.end()
    return result


def _separator() -> QFrame:
    line = QFrame()
    line.setObjectName("SnipSeparator")
    line.setFixedSize(1, 22)
    return line


class SnipBar(QFrame):
    """The floating screenshot toolbar."""

    mode_selected = Signal(str)
    full_screen_requested = Signal()
    send_toggled = Signal(bool)
    close_requested = Signal()

    def __init__(self, mode: str, send_now: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SnipBar")
        self.setCursor(Qt.CursorShape.ArrowCursor)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)
        self.mode_buttons: dict[str, QToolButton] = {}
        group = QButtonGroup(self)
        group.setExclusive(True)
        for key in MODES:
            glyph, tooltip, _hint = MODE_INFO[key]
            button = self._button(glyph, tooltip, checkable=True)
            button.setChecked(key == mode)
            button.clicked.connect(lambda _checked=False, k=key: self.mode_selected.emit(k))
            group.addButton(button)
            layout.addWidget(button)
            self.mode_buttons[key] = button
        self.screen_button = self._button("snip_screen", "Full screen (Enter)")
        self.screen_button.clicked.connect(self.full_screen_requested)
        layout.addWidget(self.screen_button)
        layout.addWidget(_separator())
        self.ask_button = self._button("bolt", "", checkable=True)
        self.ask_button.setObjectName("AskButton")
        self.ask_button.setText("Ask instantly")
        self.ask_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.ask_button.setChecked(send_now)
        self._style_ask(send_now)
        self.ask_button.toggled.connect(self._on_ask_toggled)
        layout.addWidget(self.ask_button)
        layout.addWidget(_separator())
        self.close_button = self._button("close", "Cancel (Esc)")
        self.close_button.clicked.connect(self.close_requested)
        layout.addWidget(self.close_button)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 90))
        self.setGraphicsEffect(shadow)
        self.adjustSize()

    @staticmethod
    def _button(glyph: str, tooltip: str, *, checkable: bool = False) -> QToolButton:
        button = QToolButton()
        set_glyph(button, glyph, "text", 18)
        button.setIconSize(QSize(18, 18))
        button.setToolTip(tooltip)
        if tooltip:
            button.setAccessibleName(tooltip.split(" (")[0])  # an icon alone: screen readers read this
        button.setCheckable(checkable)
        button.setAutoRaise(True)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # keep keyboard focus (Esc, R/F/W) on the overlay
        return button

    def set_mode(self, mode: str) -> None:
        if mode in self.mode_buttons:
            self.mode_buttons[mode].setChecked(True)

    def _style_ask(self, on: bool) -> None:
        set_glyph(self.ask_button, "bolt", "accent" if on else "text_dim", 18)
        self.ask_button.setToolTip(
            "On: screenshots are sent to the agent right away (hold Shift to only attach)"
            if on
            else "Off: screenshots are added to your message so you can add more before sending"
        )

    def _on_ask_toggled(self, on: bool) -> None:
        self._style_ask(on)
        self.send_toggled.emit(on)


class SelectionOverlay(QWidget):
    finished = Signal(object)  # OverlayResult | None
    mode_requested = Signal(str)  # keyboard shortcuts R / F / W

    def __init__(self, geom: ScreenGeom, snapshot: QImage, snaps: list[WindowSnap], mode: str = "rect") -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.geom = geom
        self._pixmap = QPixmap.fromImage(snapshot)
        self._pixmap.setDevicePixelRatio((snapshot.width() / max(1, geom.logical.width())) or 1.0)
        # Screenshot pixels per logical pixel: the screen's scale, or on a Mac (where geom.dpr is 1) the Retina one.
        self._image_scale = self._pixmap.devicePixelRatio() if desktop.PHYSICAL_IS_LOGICAL else geom.dpr
        self._snaps = snaps
        self._mode = mode if mode in MODES else "rect"
        self._send_now = False
        self._press: QPoint | None = None
        self._drag: QRect | None = None
        self._path: QPainterPath | None = None
        self._hover: WindowSnap | None = None
        self._done = False
        self.bar: SnipBar | None = None
        self._apply_cursor()
        self.winId()  # create the native window now so it can be pinned to its monitor
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(geom.screen)
        self.setGeometry(geom.logical)

    @property
    def mode(self) -> str:
        return self._mode

    def attach_bar(self, bar: SnipBar) -> None:
        self.bar = bar
        bar.setParent(self)
        bar.adjustSize()
        bar.move((self.width() - bar.width()) // 2, 16)
        bar.show()
        bar.raise_()

    def set_mode(self, mode: str) -> None:
        if mode in MODES:
            self._mode = mode
            self._reset()
            self._apply_cursor()
            self.update()

    def set_send_now(self, send_now: bool) -> None:
        self._send_now = send_now
        self.update()

    def capture_full_screen(self, invert: bool | None = None) -> None:
        if invert is None:
            invert = bool(QGuiApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
        self._finish(OverlayResult("screen", self.geom.physical, invert_send=invert))

    def snap_at(self, pos: QPoint) -> WindowSnap | None:
        point = QPointF(pos)
        return next((snap for snap in self._snaps if snap.local.contains(point)), None)

    def _reset(self) -> None:
        self._press, self._drag, self._path, self._hover = None, None, None, None

    def _apply_cursor(self) -> None:
        cursor = Qt.CursorShape.PointingHandCursor if self._mode == "window" else Qt.CursorShape.CrossCursor
        self.setCursor(cursor)

    def _finish(self, result: OverlayResult | None) -> None:
        if not self._done:
            self._done = True
            self.finished.emit(result)

    # ---- input -------------------------------------------------------------------------------------------

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self._finish(None)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        if self._mode in ("rect", "freeform"):
            self._press = pos.toPoint()
            self._drag = None
            self._path = QPainterPath(pos) if self._mode == "freeform" else None
        self.update()

    def mouseMoveEvent(self, event) -> None:
        pos = event.position()
        if self._mode == "rect" and self._press is not None:
            if self._drag is not None or (pos.toPoint() - self._press).manhattanLength() > 4:
                self._drag = QRect(self._press, pos.toPoint()).normalized().intersected(self.rect())
        elif self._mode == "freeform" and self._path is not None:
            self._path.lineTo(QPointF(min(max(pos.x(), 0.0), self.width()), min(max(pos.y(), 0.0), self.height())))
        elif self._mode == "window":
            self._hover = self.snap_at(pos.toPoint())
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        invert = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if self._mode == "rect":
            drag = self._drag
            self._reset()
            if drag is not None and drag.width() >= 4 and drag.height() >= 4:
                physical = self.geom.local_logical_to_physical(QRectF(drag))
                self._finish(OverlayResult("region", physical, invert_send=invert))
        elif self._mode == "freeform":
            path = self._path
            self._reset()
            if path is not None:
                path.closeSubpath()
                bounds = path.boundingRect()
                if bounds.width() >= 4 and bounds.height() >= 4:
                    physical = self.geom.local_logical_to_physical(bounds)
                    scale, per_physical = self._image_scale, self._image_scale / self.geom.dpr
                    to_image = QTransform.fromScale(scale, scale) * QTransform.fromTranslate(
                        -(physical.x - self.geom.physical.x) * per_physical,
                        -(physical.y - self.geom.physical.y) * per_physical,
                    )
                    self._finish(OverlayResult("freeform", physical, path=to_image.map(path), invert_send=invert))
        elif self._mode == "window":
            snap = self.snap_at(event.position().toPoint())
            if snap is not None:
                self._finish(OverlayResult("window", snap.physical, snap.window, invert_send=invert))
        self.update()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self._finish(None)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_S):
            self.capture_full_screen(bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
        elif key in MODE_KEYS:
            self.mode_requested.emit(MODE_KEYS[key])
        else:
            super().keyPressEvent(event)

    # ---- painting ----------------------------------------------------------------------------------------

    def _hole(self) -> QPainterPath | None:
        hole = QPainterPath()
        if self._mode == "rect" and self._drag is not None:
            hole.addRect(QRectF(self._drag))
        elif self._mode == "freeform" and self._path is not None:
            hole = QPainterPath(self._path)
            hole.closeSubpath()
        elif self._mode == "window" and self._hover is not None:
            hole.addRect(self._hover.local)
        else:
            return None
        return hole

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        everything = QPainterPath()
        everything.addRect(QRectF(self.rect()))
        hole = self._hole()
        painter.fillPath(everything.subtracted(hole) if hole is not None else everything, VEIL)
        if hole is not None:
            painter.setPen(QPen(ACCENT, 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(hole)
            bounds = hole.boundingRect()
            y = bounds.top() - 34 if bounds.top() >= 40 else bounds.bottom() + 8
            self._draw_pill(painter, self._label_text(bounds), QPointF(bounds.left(), y), centered=False)
        if self.bar is not None:
            self._draw_pill(painter, self._hint(), QPointF(self.width() / 2, self.bar.geometry().bottom() + 12))

    def _hint(self) -> str:
        parts = [MODE_INFO[self._mode][2], "Shift: only attach" if self._send_now else "", "Esc: cancel"]
        return "   •   ".join(part for part in parts if part)

    def _label_text(self, bounds: QRectF) -> str:
        size = f"{round(bounds.width() * self._image_scale)} × {round(bounds.height() * self._image_scale)}"
        if self._mode == "window" and self._hover is not None:
            title = self._hover.window.title or self._hover.window.class_name
            title = title[:67] + "..." if len(title) > 70 else title
            return f"{title}   {size}" if title else size
        return size

    def _draw_pill(self, painter: QPainter, text: str, anchor: QPointF, *, centered: bool = True) -> None:
        font = system_font()
        font.setPointSizeF(pt(10))
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        width, height = metrics.horizontalAdvance(text) + 24, metrics.height() + 12
        x = anchor.x() - width / 2 if centered else anchor.x()
        box = QRectF(min(max(x, 4), self.width() - width - 4), anchor.y(), width, height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(20, 22, 30, 225))
        painter.drawRoundedRect(box, height / 2, height / 2)
        painter.setPen(QColor("#e4e4e7"))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)


class RegionSelector(QObject):
    """Runs a screenshot session: overlays on every monitor + the snip bar; emits the resulting capture."""

    captured = Signal(object, bool)  # ScreenCapture, send to the agent now?
    cancelled = Signal()
    preferences_changed = Signal(str, bool)  # mode, ask instantly

    def __init__(self, settings, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._settings = settings  # callable -> CaptureSettings, read at capture time so settings changes apply
        self.mode = "rect"
        self.send_now = True
        self.bar: SnipBar | None = None
        self._overlays: list[SelectionOverlay] = []
        self._shots: dict[int, tuple[ScreenGeom, QImage]] = {}
        self._windows: list[desktop.WindowInfo] = []

    @property
    def active(self) -> bool:
        return bool(self._overlays)

    @property
    def overlays(self) -> list[SelectionOverlay]:
        return list(self._overlays)

    def start(self) -> None:
        if self.active:
            return
        settings = self._settings()
        self.mode = settings.snip_mode if settings.snip_mode in MODES else "rect"
        self.send_now = settings.auto_send
        self._windows = desktop.top_level_windows(exclude_pid=os.getpid())
        cursor = QCursor.pos()
        for geom in screen_geoms():
            image = grab_screen(geom)
            snaps = []
            for window in self._windows:
                clipped = window.rect.intersected(geom.physical)
                if clipped is not None:
                    snaps.append(WindowSnap(geom.physical_to_local_logical(clipped), clipped, window))
            overlay = SelectionOverlay(geom, image, snaps, self.mode)
            overlay.set_send_now(self.send_now)
            overlay.finished.connect(partial(self._on_finished, overlay))
            overlay.mode_requested.connect(self.set_mode)
            self._overlays.append(overlay)
            self._shots[id(overlay)] = (geom, image)
        target = next((o for o in self._overlays if o.geom.logical.contains(cursor)), None)
        target = target or (self._overlays[0] if self._overlays else None)
        if target is None:
            return
        self.bar = SnipBar(self.mode, self.send_now)
        self.bar.mode_selected.connect(self.set_mode)
        self.bar.full_screen_requested.connect(target.capture_full_screen)
        self.bar.send_toggled.connect(self._on_send_toggled)
        self.bar.close_requested.connect(self.cancel)
        target.attach_bar(self.bar)
        for overlay in self._overlays:
            overlay.show()
            desktop.prepare_overlay(overlay, above_menu_bar=True)  # a Mac: over the menu bar and the Dock too
        target.raise_()
        target.activateWindow()
        desktop.force_foreground(desktop.native_id(target))
        target.setFocus()

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            return
        self.mode = mode
        for overlay in self._overlays:
            overlay.set_mode(mode)
        if self.bar is not None:
            self.bar.set_mode(mode)
        self.preferences_changed.emit(self.mode, self.send_now)

    def cancel(self) -> None:
        if self.active:
            self._close_all()
            self.cancelled.emit()

    def _on_send_toggled(self, send_now: bool) -> None:
        self.send_now = send_now
        for overlay in self._overlays:
            overlay.set_send_now(send_now)
        self.preferences_changed.emit(self.mode, send_now)

    def _close_all(self) -> None:
        overlays, self._overlays = self._overlays, []
        self.bar = None
        self._shots.clear()
        for overlay in overlays:
            overlay.hide()
            overlay.close()

    def _on_finished(self, overlay: SelectionOverlay, result: OverlayResult | None) -> None:
        geom, image = self._shots.get(id(overlay), (None, None))
        self._close_all()
        if result is None or geom is None or image is None:
            self.cancelled.emit()
            return
        cropped = crop_physical(image, geom, result.physical)
        if result.path is not None:
            cropped = mask_outside(cropped, result.path)
        png, width, height = encode_png(cropped, self._settings().max_image_side)
        window = result.window
        if window is None and result.kind in ("region", "freeform"):
            cx, cy = result.physical.center
            window = next((w for w in self._windows if w.rect.contains(cx, cy)), None)
        app = desktop.process_name(window.pid) if window else ""
        title = window.title if window else ""
        capture = ScreenCapture(
            png, width, height, result.kind, result.physical, app, title, hwnd=window.hwnd if window else 0
        )
        self.captured.emit(capture, self.send_now != result.invert_send)
