"""Under a reply: the model asks to look at the user's screen, or to do a task for them (see
:mod:`sidelight.chat.asks`). Nothing happens until the user clicks one of its buttons."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from sidelight.chat.asks import DO, Ask
from sidelight.ui.icons import set_glyph


def _label(object_name: str = "", *, bold: bool = False) -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)  # the model's words, and names of apps and windows
    label.setWordWrap(True)
    if object_name:
        label.setObjectName(object_name)
    if bold:
        font = QFont(label.font())
        font.setBold(True)
        label.setFont(font)
    return label


def _button(text: str) -> QPushButton:
    button = QPushButton(text.replace("&", "&&"))  # no keyboard mnemonics from window names
    button.setAutoDefault(False)
    return button


class AskCard(QFrame):
    """``allowed(hwnd)``: yes, in that window. ``pick_requested()``: the user picks the window (picking it is the yes).
    ``declined()``: not now. The card takes one answer: then it says what happened."""

    allowed = Signal(int)
    pick_requested = Signal()
    declined = Signal()

    def __init__(
        self,
        ask: Ask,
        window: int,
        window_name: str,
        model_label: str,
        parent: QWidget | None = None,
        *,
        environment: str = "",
    ) -> None:
        super().__init__(parent)
        self.ask = ask
        self.window = window
        self.setObjectName("AskCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
        icon = QLabel()
        set_glyph(icon, "agent" if ask.kind == DO else "snip_window", "accent", 16)
        top.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        self.title = _label(bold=True)
        top.addWidget(self.title, 1)
        layout.addLayout(top)
        self.task = _label()
        layout.addWidget(self.task)
        self.detail = _label("Dim")
        layout.addWidget(self.detail)
        row = QHBoxLayout()
        row.setSpacing(6)
        if ask.kind == DO:
            self.title.setText("Sidelight can do this for you")
            self.task.setText(f"“{ask.task}”")
            where = window_name or "the window you pick"
            self.detail.setText(
                f"It works in {where}: it clicks and types there, shows you each step and asks before risky ones. "
                f"Screenshots of it go to {model_label}. Esc stops it."
                + (f" It uses the values of the environment “{environment}”." if environment else "")
            )
            yes = f"Do it in {window_name}" if window_name else ""
        else:
            self.title.setText("Sidelight would like to see your screen")
            self.task.hide()
            where = window_name or "the window you pick"
            self.detail.setText(f"It takes a screenshot of {where} and sends it to {model_label} with your question.")
            yes = f"Take a screenshot of {window_name}" if window_name else ""
        self.yes_button = _button(yes or "Yes")
        self.yes_button.setDefault(True)  # the accent button
        self.yes_button.setVisible(bool(window))
        self.yes_button.clicked.connect(lambda: self._answer(self.allowed.emit, self.window))
        self.pick_button = _button("Another window…" if window else "Pick the window…")
        self.pick_button.clicked.connect(lambda: self._answer(self.pick_requested.emit))
        self.no_button = _button("Not now")
        self.no_button.clicked.connect(lambda: self._answer(self.declined.emit))
        for button in (self.yes_button, self.pick_button, self.no_button):
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        self.result = _label("Faint")
        self.result.hide()
        layout.addWidget(self.result)
        self._open = True

    @property
    def is_open(self) -> bool:
        return self._open

    def _answer(self, emit, *args) -> None:
        if self._open:
            emit(*args)

    def reopen(self) -> None:
        """The user closed the window list without picking: they can answer again."""
        if self._open:
            for button in (self.yes_button, self.pick_button, self.no_button):
                button.setEnabled(True)

    def waiting(self) -> None:
        """A window list is open for the answer."""
        for button in (self.yes_button, self.pick_button, self.no_button):
            button.setEnabled(False)

    def resolve(self, text: str) -> None:
        """Answered (or no longer current): the buttons go, ``text`` says what happened."""
        self._open = False
        for button in (self.yes_button, self.pick_button, self.no_button):
            button.hide()
        self.result.setText(text)
        self.result.setVisible(bool(text))
