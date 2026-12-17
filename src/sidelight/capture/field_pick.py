"""Pick a text box by clicking it: a light layer over every monitor shows what to do, outlines the text box under
the mouse (once the boxes on screen are known), and reports the click. Esc or a right-click cancels."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from sidelight.capture.screens import ScreenGeom, screen_geoms
from sidelight.geometry import Rect
from sidelight.platform import desktop
from sidelight.ui.theme import pt

OUTLINE = QColor("#2f7cf6")
VEIL = QColor(15, 23, 42, 26)  # light enough to see through; not transparent, so the layer gets the clicks


@dataclass(frozen=True)
class PickTarget:
    rect: Rect  # physical pixels
    label: str


class PickLayer(QWidget):
    """The layer over one monitor."""

    def __init__(self, geom: ScreenGeom, picker: FieldPicker) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.geom = geom
        self._picker = picker
        self.winId()
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(geom.screen)
        self.setGeometry(geom.logical)

    def to_physical(self, position: QPointF) -> tuple[int, int]:
        return (
            round(self.geom.physical.x + position.x() * self.geom.dpr),
            round(self.geom.physical.y + position.y() * self.geom.dpr),
        )

    def mouseMoveEvent(self, event) -> None:
        self._picker.hover(*self.to_physical(event.position()))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self._picker.pick(*self.to_physical(event.position()), shift)
        elif event.button() == Qt.MouseButton.RightButton:
            self._picker.cancel()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._picker.cancel()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), VEIL)
        font = QFont(self.font())
        font.setPointSizeF(max(pt(10.0), font.pointSizeF()))
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        target = self._picker.hovered
        if target is not None and target.rect.intersected(self.geom.physical) is not None:
            box = self.geom.physical_to_local_logical(target.rect).adjusted(-3, -3, 3, 3)
            fill = QColor(OUTLINE)
            fill.setAlpha(36)
            painter.setBrush(fill)
            painter.setPen(QPen(OUTLINE, 2.5))
            painter.drawRoundedRect(box, 6, 6)
            if target.label:
                text = metrics.elidedText(target.label, Qt.TextElideMode.ElideRight, 320)
                tag = QRectF(box.left(), box.top() - 26, metrics.horizontalAdvance(text) + 16, 22)
                if tag.top() < 0:
                    tag.moveTop(box.bottom() + 4)
                self._pill(painter, tag, text, OUTLINE, QColor("white"))
        hint = self._picker.hint
        if hint and self.geom.logical.contains(QCursor.pos()):
            width = metrics.horizontalAdvance(hint) + 32
            pill = QRectF((self.width() - width) / 2, 24, width, 36)
            self._pill(painter, pill, hint, QColor(20, 24, 32, 230), QColor("white"))
        painter.end()

    @staticmethod
    def _pill(painter: QPainter, rect: QRectF, text: str, background: QColor, color: QColor) -> None:
        path = QPainterPath()
        path.addRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        painter.fillPath(path, background)
        painter.setPen(color)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)


class FieldPicker(QObject):
    """Shows the layers; ``picked(x, y, shift)`` reports the click in physical pixels, then the layers are gone."""

    picked = Signal(int, int, bool)
    cancelled = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._layers: list[PickLayer] = []
        self.hint = ""
        self.targets: list[PickTarget] = []
        self.hovered: PickTarget | None = None

    @property
    def active(self) -> bool:
        return bool(self._layers)

    def window_ids(self) -> list[int]:
        """The layers' native windows, to look through when checking what's on show under them."""
        return [desktop.native_id(layer) for layer in self._layers]

    def start(self, hint: str) -> None:
        self._close_all()
        self.hint = hint
        self.targets = []
        self.hovered = None
        cursor = QCursor.pos()
        self._layers = [PickLayer(geom, self) for geom in screen_geoms()]
        for layer in self._layers:
            layer.show()
            desktop.prepare_overlay(layer, above_menu_bar=True)
        front = next((layer for layer in self._layers if layer.geom.logical.contains(cursor)), None)
        front = front or (self._layers[0] if self._layers else None)
        if front is not None:
            front.raise_()
            front.activateWindow()
            desktop.force_foreground(desktop.native_id(front))  # so Esc reaches it
            front.setFocus()

    def set_targets(self, targets: list[PickTarget]) -> None:
        """The text boxes on screen (found in the background): the one under the mouse gets outlined."""
        self.targets = targets
        if self.active:
            self.hover(*desktop.cursor_pos())

    def hover(self, x: int, y: int) -> None:
        under = [target for target in self.targets if target.rect.contains(x, y)]
        best = min(under, key=lambda target: target.rect.area) if under else None
        if best != self.hovered:
            self.hovered = best
            for layer in self._layers:
                layer.update()

    def pick(self, x: int, y: int, shift: bool = False) -> None:
        self._close_all()
        self.picked.emit(x, y, shift)

    def cancel(self) -> None:
        if self.active:
            self._close_all()
            self.cancelled.emit()

    def _close_all(self) -> None:
        layers, self._layers = self._layers, []
        for layer in layers:
            layer.hide()
            layer.close()
