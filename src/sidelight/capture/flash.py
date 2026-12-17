"""Brief click-through outline that shows what was just captured."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from sidelight.platform import desktop


class HighlightFlash(QWidget):
    _alive: set[HighlightFlash] = set()

    def __init__(self, rect: QRectF, color: QColor, duration_ms: int) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._color = QColor(color)
        self.setGeometry(rect.toAlignedRect().adjusted(-4, -4, 4, 4))
        self._anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._anim.setDuration(duration_ms)
        self._anim.setStartValue(1.0)
        self._anim.setEndValue(0.0)
        self._anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._anim.finished.connect(self.close)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fill = QColor(self._color)
        fill.setAlpha(40)
        painter.setBrush(fill)
        painter.setPen(QPen(self._color, 3))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), 6, 6)

    def closeEvent(self, event) -> None:
        HighlightFlash._alive.discard(self)
        super().closeEvent(event)

    @classmethod
    def flash(cls, rect: QRectF, color: QColor | str = "#5b9cff", duration_ms: int = 800) -> HighlightFlash:
        widget = cls(rect, QColor(color), duration_ms)
        cls._alive.add(widget)  # keep a reference until the animation closes it
        widget.show()
        desktop.prepare_overlay(widget)
        widget._anim.start()
        return widget
