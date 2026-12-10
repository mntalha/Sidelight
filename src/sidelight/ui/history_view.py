"""The chat history, in the panel in place of the chat (like VS Code's chat history): the conversations kept on this PC,
by when they were last used, with a box to find one. Opened with the clock under the Sidelight logo, the clock in the
header, Ctrl+H, or Show all chats in an empty chat."""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sidelight.chat.history import ChatSummary, group_for, when_text
from sidelight.config import HistorySettings
from sidelight.platform import COMPUTER
from sidelight.ui.icons import glyph_pixmap, set_glyph
from sidelight.ui.popup_list import ChoiceRow, PopupList
from sidelight.ui.theme import PALETTE

BIN = 16  # px: the delete glyph at the right of a row
BIN_PAD = 6  # px around it that still count as clicking it


def detail_for(chat: ChatSummary, now: float | None = None) -> str:
    parts = [when_text(chat.updated, now), f"{chat.messages} message{'s' if chat.messages != 1 else ''}"]
    if chat.author:
        parts.append(chat.author)
    return " · ".join(part for part in parts if part)


class HistoryRow(ChoiceRow):
    """One conversation: its title, when it was used and who answered; the bin at the right (or Delete) deletes it."""

    delete_requested = Signal(str)

    def __init__(self, chat: ChatSummary, *, current: bool = False, parent: QWidget | None = None) -> None:
        detail = ("Open now · " if current else "") + detail_for(chat)  # first: a long detail is cut at the end
        super().__init__(chat.id, chat.title, detail, glyph="chat", parent=parent)
        self.chat = chat
        self.setMouseTracking(True)  # the bin turns red under the mouse
        self.setAccessibleName(chat.title)
        self.setAccessibleDescription(f"{detail}. Press Delete to delete it.")

    def bin_rect(self) -> QRectF:
        right = self.width() - 10
        return QRectF(right - BIN, 17 - BIN / 2, BIN, BIN)

    def _on_bin(self, point) -> bool:
        return self.bin_rect().adjusted(-BIN_PAD, -BIN_PAD, BIN_PAD, BIN_PAD).contains(point)

    def paint_trailing(self, painter: QPainter, right: float, center_y: float) -> float:
        if self.underMouse() or self.hasFocus():
            hot = self._on_bin(QPointF(self.mapFromGlobal(QCursor.pos())))
            painter.drawPixmap(
                self.bin_rect().topLeft(), glyph_pixmap("delete", PALETTE.danger if hot else PALETTE.text_dim, BIN)
            )
        return float(BIN)  # room kept either way, so the title doesn't move under the mouse

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._on_bin(event.position()):
            event.accept()
            self.delete_requested.emit(self.chat.id)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        self.update()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Delete:
            self.delete_requested.emit(self.chat.id)
            return
        super().keyPressEvent(event)


class RecentRow(ChoiceRow):
    """A recent conversation in an empty chat: its title, and when it was used at the right."""

    def __init__(self, chat: ChatSummary, parent: QWidget | None = None) -> None:
        super().__init__(chat.id, chat.title, glyph="chat", parent=parent)
        self.chat = chat
        self.when = when_text(chat.updated)
        self.setAccessibleName(chat.title)
        self.setAccessibleDescription(f"Last used {self.when}. Opens it, to carry on." if self.when else "")

    def paint_trailing(self, painter: QPainter, right: float, center_y: float) -> float:
        if not self.when:
            return 0.0
        small = QFont(self.font())
        small.setPointSizeF(small.pointSizeF() * 0.9)
        painter.setFont(small)
        painter.setPen(QColor(PALETTE.text_faint))
        width = QFontMetricsF(small).horizontalAdvance(self.when) + 2
        align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        painter.drawText(QRectF(right - width, center_y - 10, width, 20), align, self.when)
        return width


class HistoryView(QWidget):
    """The conversations kept, by when they were last used (Today, Yesterday, …), with a box to find one.

    ``chosen(id)`` opens one; ``delete_requested(id)`` asks to delete one (the app does, then calls :meth:`remove`);
    ``back_requested`` goes back to the chat; ``settings_requested`` goes to Settings → Privacy.
    """

    chosen = Signal(str)
    delete_requested = Signal(str)
    back_requested = Signal()
    settings_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.chats: list[ChatSummary] = []
        self.current = ""
        self.rows: list[HistoryRow] = []
        self.groups: list[QLabel] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(4)
        self.back = QToolButton()
        set_glyph(self.back, "chevron_left", "text_dim", 16)
        self.back.setAutoRaise(True)
        self.back.setToolTip("Back to the chat (Esc)")
        self.back.setAccessibleName("Back to the chat")
        self.back.clicked.connect(self.back_requested)
        top.addWidget(self.back)
        self.title = QLabel("Chat history")
        self.title.setObjectName("Title")
        top.addWidget(self.title)
        top.addStretch(1)
        layout.addLayout(top)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search chats")
        self.search.setAccessibleName("Search chats")
        self.search.setClearButtonEnabled(True)
        for button in self.search.findChildren(QToolButton):  # the clear button Qt adds: its name, for screen readers
            button.setAccessibleName("Clear the search")
        self.search.textChanged.connect(lambda _text: self._show_rows())
        self.search.returnPressed.connect(self._open_first)
        self.search.installEventFilter(self)  # Down goes into the list
        layout.addWidget(self.search)

        self.status = QLabel()
        self.status.setObjectName("Faint")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setContentsMargins(4, 6, 4, 6)
        self.status.setVisible(False)
        layout.addWidget(self.status)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("ChipStrip")  # transparent
        self._list = QVBoxLayout(holder)
        self._list.setContentsMargins(0, 0, 4, 0)
        self._list.setSpacing(2)
        self._list.addStretch(1)
        self.scroll.setWidget(holder)
        layout.addWidget(self.scroll, 1)

        self.footer = QLabel()  # rich text (it has a link): nothing from a conversation goes in it
        self.footer.setObjectName("Faint")
        self.footer.setWordWrap(True)
        self.footer.setTextFormat(Qt.TextFormat.RichText)
        self.footer.setContentsMargins(4, 4, 4, 0)
        self.footer.linkActivated.connect(lambda _href: self.settings_requested.emit())
        layout.addWidget(self.footer)

    # ---- content ---------------------------------------------------------------------------------------------------

    def begin(self, settings: HistorySettings, *, current: str = "", keeping: bool = True) -> None:
        """About to list the conversations: what the footer says about keeping them, and "Loading…" meanwhile."""
        self.current = current
        if not keeping:
            note = "Nothing is kept now: Sidelight is in demo mode."
        elif not settings.enabled:
            note = "Sidelight doesn't keep new conversations: turn that on in"
        elif settings.keep_days:
            note = f"Kept on {COMPUTER}, secrets hidden. A conversation not used for {settings.keep_days} days is deleted."
        else:
            note = f"Kept on {COMPUTER}, secrets hidden, until you delete them."
        self.footer.setText(f"{note} {PopupList.link('settings', 'Privacy settings…')}")
        if self.chats:
            self._show_rows()  # the last listing, right away (which one is open may have changed), until the new one
        else:
            self._set_status("Loading…")

    def set_chats(self, chats: list[ChatSummary]) -> None:
        self.chats = list(chats)
        self._show_rows()

    def set_error(self, text: str) -> None:
        self.chats = []
        self._show_rows()
        self._set_status(text)

    def remove(self, chat_id: str) -> None:
        """Take a deleted conversation out of the list; the keyboard stays where it was."""
        index = next((i for i, row in enumerate(self.rows) if row.value == chat_id), -1)
        self.chats = [chat for chat in self.chats if chat.id != chat_id]
        self._show_rows(focus_index=index)

    def matching(self) -> list[ChatSummary]:
        words = self.search.text().casefold().split()
        return [chat for chat in self.chats if all(word in chat.search for word in words)]

    def clear_search(self) -> bool:
        """Empty the search box; False when it was empty already."""
        if not self.search.text():
            return False
        self.search.clear()
        return True

    def focus_search(self) -> None:
        self.search.setFocus(Qt.FocusReason.OtherFocusReason)

    def _set_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def _show_rows(self, focus_index: int = -1) -> None:
        for widget in [*self.rows, *self.groups]:
            widget.setParent(None)
            widget.deleteLater()
        self.rows, self.groups = [], []
        chats = self.matching()
        group = None
        for chat in chats:  # newest first, so each group comes once
            name = group_for(chat.updated)
            if name != group:
                group = name
                label = QLabel(name)
                label.setObjectName("Dim")
                label.setContentsMargins(6, 8 if self.groups else 2, 0, 2)
                bold = QFont(label.font())
                bold.setBold(True)
                label.setFont(bold)
                self.groups.append(label)
                self._list.insertWidget(self._list.count() - 1, label)
                label.show()  # now, not on the next pass of the event loop: so a row can take the focus right away
            row = HistoryRow(chat, current=chat.id == self.current)
            row.clicked.connect(lambda _checked=False, value=chat.id: self.chosen.emit(value))
            row.delete_requested.connect(self.delete_requested)
            row.installEventFilter(self)  # Up and Down, and typing to search
            self.rows.append(row)
            self._list.insertWidget(self._list.count() - 1, row)
            row.show()
        if not self.chats:
            self._set_status("No conversations yet. They show here once you've sent a message.")
        elif not chats:
            self._set_status("No conversation has all of those words.")
        else:
            self._set_status("")
        if self.rows and focus_index >= 0:
            row = self.rows[min(focus_index, len(self.rows) - 1)]
            row.setFocus(Qt.FocusReason.OtherFocusReason)
            self.scroll.ensureWidgetVisible(row, 0, 0)

    def _open_first(self) -> None:
        if self.rows:
            self.chosen.emit(self.rows[0].value)

    # ---- keyboard: Up and Down go through the conversations, typing on one searches -------------------------------

    def eventFilter(self, watched, event) -> bool:
        if event.type() != QEvent.Type.KeyPress:
            return super().eventFilter(watched, event)
        key = event.key()
        if watched is self.search:
            if key == Qt.Key.Key_Down and self.rows:
                self._focus_row(self.rows[0])
                return True
            return False
        if watched in self.rows:  # a row is a button in a scroll area: both would take the arrows for themselves
            index = self.rows.index(watched)
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                step = -1 if key == Qt.Key.Key_Up else 1
                if index + step < 0:
                    self.focus_search()
                else:
                    self._focus_row(self.rows[min(index + step, len(self.rows) - 1)])
                return True
            text = event.text()
            if text and (text.isprintable() or key == Qt.Key.Key_Backspace):
                self.focus_search()
                QCoreApplication.sendEvent(self.search, event)
                return True
        return super().eventFilter(watched, event)

    def _focus_row(self, row: HistoryRow) -> None:
        row.setFocus(Qt.FocusReason.OtherFocusReason)
        self.scroll.ensureWidgetVisible(row, 0, 24)
