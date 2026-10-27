"""A small popup list next to a button: rows with a title, a detail line and an icon or radio dot, chosen by click or
keyboard. Used to pick a microphone, a web page to read and the window "Show where" looks at."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QGraphicsDropShadowEffect,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from sidelight.ui.icons import glyph_pixmap
from sidelight.ui.text import plain_tooltip
from sidelight.ui.theme import PALETTE

POPUP_WIDTH = 390
SHADOW = (14, 10, 14, 18)  # room around the card for its drop shadow: left, top, right, bottom
GAP = 6  # between the card and what it opens from
MAX_LIST_HEIGHT = 360


class ChoiceRow(QAbstractButton):
    """One choice: a radio dot (``radio``) or a glyph, a title, an optional detail line, and room on the right for
    subclasses (:meth:`paint_trailing`)."""

    def __init__(
        self,
        value: object,
        title: str,
        detail: str = "",
        *,
        glyph: str = "",
        radio: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.value = value
        self.title = title
        self.detail = detail
        self.glyph = glyph
        self.radio = radio
        self.setCheckable(radio)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setToolTip(plain_tooltip(f"{title}\n{detail}" if detail else title))  # page and window titles
        self.setMinimumHeight(self.sizeHint().height())

    def sizeHint(self) -> QSize:
        return QSize(POPUP_WIDTH - 2 * 20, 48 if self.detail else 34)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(event)

    def paint_trailing(self, painter: QPainter, right: float, center_y: float) -> float:
        """Draw at the right edge (``right``); returns the width used."""
        return 0.0

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        if self.underMouse() or self.hasFocus():
            hover = QColor(PALETTE.text)
            hover.setAlpha(20)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(hover)
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 6, 6)
        cy = 17.0
        accent, faint = QColor(PALETTE.accent), QColor(PALETTE.text_faint)
        if self.radio:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(accent if self.isChecked() else faint, 1.5))
            painter.drawEllipse(QPointF(16, cy), 6.5, 6.5)
            if self.isChecked():
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(accent)
                painter.drawEllipse(QPointF(16, cy), 3.5, 3.5)
        elif self.glyph:
            painter.drawPixmap(QPointF(8, cy - 8), glyph_pixmap(self.glyph, PALETTE.text_dim, 16))

        right = rect.width() - 10
        used = self.paint_trailing(painter, right, cy)
        text_right = right - (used + 10 if used else 0)
        width = max(10.0, text_right - 32)
        font = QFont(self.font())
        painter.setFont(font)
        painter.setPen(QColor(PALETTE.text))
        title = QFontMetricsF(font).elidedText(self.title, Qt.TextElideMode.ElideRight, width)
        painter.drawText(QRectF(32, cy - 10, width, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        if self.detail:
            small = QFont(font)
            small.setPointSizeF(font.pointSizeF() * 0.9)
            painter.setFont(small)
            painter.setPen(QColor(PALETTE.text_dim))
            detail = QFontMetricsF(small).elidedText(self.detail, Qt.TextElideMode.ElideRight, width)
            painter.drawText(QRectF(32, cy + 8, width, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, detail)
        painter.end()


class PopupList(QWidget):
    """The popup: a title, a scrollable list of :class:`ChoiceRow`, a status line and a footer note.

    Clicking a row (or Enter) emits ``chosen(row.value)`` and closes it; Esc or a click outside closes it.
    """

    chosen = Signal(object)
    link_activated = Signal(str)  # a link in the footer
    closed = Signal()

    def __init__(self, title: str, parent: QWidget | None = None, *, footer: str = "", width: int = POPUP_WIDTH) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.rows: list[ChoiceRow] = []
        self._anchor: QWidget | None = None
        self._anchor_rect: QRect | None = None
        self._closed = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(*SHADOW)
        self.card = QFrame()
        self.card.setObjectName("SnipBar")
        outer.addWidget(self.card)
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 90))
        self.card.setGraphicsEffect(shadow)
        layout = QVBoxLayout(self.card)
        layout.setContentsMargins(6, 10, 6, 10)
        layout.setSpacing(2)
        self.title = QLabel(title)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        bold = QFont(self.title.font())
        bold.setBold(True)
        self.title.setFont(bold)
        self.title.setContentsMargins(10, 0, 10, 4)
        layout.addWidget(self.title)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("ChipStrip")  # transparent
        self._rows_layout = QVBoxLayout(holder)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(2)
        self.scroll.setWidget(holder)
        self.scroll.setVisible(False)
        layout.addWidget(self.scroll)
        self.status = QLabel()
        self.status.setObjectName("Faint")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setContentsMargins(10, 6, 10, 6)
        layout.addWidget(self.status)
        self.footer = QLabel(footer)  # rich text (it has links): callers escape what they put in it
        self.footer.setObjectName("Faint")
        self.footer.setWordWrap(True)
        self.footer.setTextFormat(Qt.TextFormat.RichText)
        self.footer.setContentsMargins(10, 0, 10, 0)
        self.footer.linkActivated.connect(self._on_link)
        self._separator = QFrame()
        self._separator.setObjectName("SnipSeparator")
        self._separator.setFixedHeight(1)
        layout.addSpacing(4)
        layout.addWidget(self._separator)
        layout.addSpacing(4)
        layout.addWidget(self.footer)
        self._separator.setVisible(bool(footer))
        self.footer.setVisible(bool(footer))
        self.setFixedWidth(width)

    @staticmethod
    def link(href: str, text: str) -> str:
        return f'<a href="{href}" style="color: {PALETTE.accent}; text-decoration: none;">{text}</a>'

    # ---- content ------------------------------------------------------------------------------------------------

    def set_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))
        self.adjustSize()

    def set_rows(self, rows: list[ChoiceRow], *, focus: ChoiceRow | None = None) -> None:
        """Show ``rows``; the keyboard starts at ``focus``, else at the checked row, else at the first."""
        for row in self.rows:
            row.setParent(None)
            row.deleteLater()
        self.rows = rows
        for row in rows:
            row.clicked.connect(lambda _checked=False, value=row.value: self._choose(value))
            self._rows_layout.addWidget(row)
            row.show()  # now, not on the next event loop pass, so the new size is known right away
        height = sum(row.sizeHint().height() for row in rows) + self._rows_layout.spacing() * max(0, len(rows) - 1)
        self.scroll.setFixedHeight(min(height, MAX_LIST_HEIGHT))
        self.scroll.setVisible(bool(rows))
        self.adjustSize()  # resizeEvent keeps it next to what it opened from
        if rows:
            first = focus or next((row for row in rows if row.isChecked()), rows[0])
            self._focus_row(first)

    def _focus_row(self, row: ChoiceRow) -> None:
        row.setFocus(Qt.FocusReason.PopupFocusReason)
        self.scroll.ensureWidgetVisible(row, 0, 0)

    def _choose(self, value: object) -> None:
        self.close()
        self.chosen.emit(value)

    def _on_link(self, href: str) -> None:
        self.close()
        self.link_activated.emit(href)

    # ---- showing ------------------------------------------------------------------------------------------------

    def show_at(self, anchor: QWidget) -> None:
        """Open above ``anchor`` (below it when there's no room), inside its monitor's work area."""
        self._anchor = anchor
        self._anchor_rect = None
        self.adjustSize()
        self._reposition()
        self.show()

    def show_near(self, rect: QRect) -> None:
        """Open above (or below) ``rect``, in global logical coordinates, e.g. the spot that was clicked."""
        self._anchor = None
        self._anchor_rect = QRect(rect)
        self.adjustSize()
        self._reposition()
        self.show()

    def anchor_rect(self) -> QRect | None:
        if self._anchor is not None:
            return QRect(self._anchor.mapToGlobal(QPoint(0, 0)), self._anchor.size())
        return self._anchor_rect

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reposition()

    def _reposition(self) -> None:
        anchor = self.anchor_rect()
        if anchor is None:
            return
        left, top, right, bottom = SHADOW
        screen = QGuiApplication.screenAt(anchor.center()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        x = anchor.left() - left - 30  # the card's left edge a little left of what it opens from
        y = anchor.top() - GAP - (self.height() - bottom)  # above it
        if y + top < area.top():
            y = anchor.top() + anchor.height() + GAP - top  # no room above: below it
        x = max(area.left() - left, min(x, area.right() + 1 - self.width() + right))
        y = max(area.top() - top, min(y, area.bottom() + 1 - self.height() + bottom))
        self.winId()
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(screen)  # never read widget.screen(): see DockPreview.show_at
        self.move(x, y)

    # ---- events -------------------------------------------------------------------------------------------------

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.close()
            return
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and self.rows:
            current = self.focusWidget()
            focused = next((i for i, row in enumerate(self.rows) if row is current), -1)
            step = -1 if key == Qt.Key.Key_Up else 1
            self._focus_row(self.rows[(focused + step) % len(self.rows)])
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        if not self.card.geometry().contains(event.position().toPoint()):
            anchor = self.anchor_rect()
            if anchor is not None and anchor.contains(event.globalPosition().toPoint()):
                self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)  # its button closes it rather than reopening it
            self.close()
            return
        super().mousePressEvent(event)

    def closeEvent(self, event) -> None:
        if not self._closed:
            self._closed = True
            self.on_closed()
            self.closed.emit()
        super().closeEvent(event)

    def on_closed(self) -> None:
        """For subclasses: clean up when the popup closes."""

    @property
    def is_closed(self) -> bool:
        return self._closed
