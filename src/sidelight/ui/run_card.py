"""Under a reply: a command from it, which Sidelight runs once the user has read it and clicked Run (see
:mod:`sidelight.actions.commands`). Then its output, as it comes, and what to do with it."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics, QTextCursor
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from sidelight.actions.commands import CommandResult
from sidelight.ui.icons import set_glyph

COMMAND_LINES = 8  # the command shows at most this many lines before it scrolls
OUTPUT_LINES = 12
OUTPUT_BLOCKS = 3000  # lines of output shown in the card (the whole of it goes to the model, shortened)


def _label(object_name: str = "", *, bold: bool = False) -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)  # commands, folders and output are shown as written
    label.setWordWrap(True)
    if object_name:
        label.setObjectName(object_name)
    if bold:
        font = QFont(label.font())
        font.setBold(True)
        label.setFont(font)
    return label


def _button(text: str, name: str = "", *, default: bool = False) -> QPushButton:
    button = QPushButton(text)
    button.setAutoDefault(False)
    if name:
        button.setAccessibleName(name)
    if default:
        button.setDefault(True)  # the accent button, drawn bold: sized bold too, or its text is cut off
        font = QFont(button.font())
        font.setWeight(QFont.Weight.DemiBold)
        button.setFont(font)
    return button


def _code_view(lines: int) -> QPlainTextEdit:
    view = QPlainTextEdit()
    view.setReadOnly(True)
    view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
    view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
    view.setProperty("maxLines", lines)
    _fit(view)
    return view


def _fit(view: QPlainTextEdit) -> None:
    """As tall as its lines (a long one may wrap once), up to its most; then it scrolls."""
    shown = min(int(view.property("maxLines")), view.document().blockCount() + 1)
    view.setFixedHeight(QFontMetrics(view.font()).lineSpacing() * max(2, shown) + 14)


class RunCard(QFrame):
    """``run_clicked(folder)``: the user read it and allows it. ``cancelled()``, ``stop_clicked()``; once it has run,
    ``send_clicked()`` (the output goes to the model now) or ``attach_clicked()`` (to the message being written)."""

    run_clicked = Signal(str)
    cancelled = Signal()
    stop_clicked = Signal()
    send_clicked = Signal()
    attach_clicked = Signal()

    def __init__(
        self,
        command: str,
        shell_name: str,
        folder: str,
        *,
        environment: str = "",
        risks: list[str] | None = None,
        model_label: str = "the model",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("AskCard")
        self.command = command
        self.folder = folder
        self.result: CommandResult | None = None
        self.state = "asking"  # asking | running | done | closed
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
        icon = QLabel()
        set_glyph(icon, "terminal", "accent", 16)
        top.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        self.title = _label(bold=True)
        self.title.setText("Run this command?")
        top.addWidget(self.title, 1)
        layout.addLayout(top)
        self.command_view = _code_view(COMMAND_LINES)
        self.command_view.setPlainText(command)
        _fit(self.command_view)
        self.command_view.setAccessibleName("The command")
        layout.addWidget(self.command_view)
        where = QHBoxLayout()
        where.setSpacing(6)
        self.where = _label("Dim")
        where.addWidget(self.where, 1)
        self.folder_button = _button("Change folder…", "Change the folder it runs in")
        self.folder_button.clicked.connect(self._pick_folder)
        where.addWidget(self.folder_button, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(where)
        self.shell_name = shell_name
        self._show_where()
        self.environment = _label("Dim")
        if environment:
            self.environment.setText(
                f"With the values of “{environment}” as environment variables. Its secrets go to the command, never "
                "to the model."
            )
        self.environment.setVisible(bool(environment))
        layout.addWidget(self.environment)
        self.risks = _label("ErrorText")
        if risks:
            self.risks.setText("Read it first: it " + "; it ".join(risks) + ".")
        self.risks.setVisible(bool(risks))
        layout.addWidget(self.risks)
        self.output_view = _code_view(OUTPUT_LINES)
        self.output_view.setMaximumBlockCount(OUTPUT_BLOCKS)
        self.output_view.setAccessibleName("What the command printed")
        self.output_view.hide()
        layout.addWidget(self.output_view)
        self.status = _label("Faint")
        self.status.hide()
        layout.addWidget(self.status)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.run_button = _button("Run", default=True)
        self.run_button.clicked.connect(lambda: self._answer(lambda: self.run_clicked.emit(self.folder)))
        self.cancel_button = _button("Cancel")
        self.cancel_button.clicked.connect(lambda: self._answer(self.cancelled.emit))
        self.stop_button = _button("Stop")
        self.stop_button.clicked.connect(self.stop_clicked)
        self.send_button = _button("Send the output", default=True)
        self.send_button.setToolTip(f"Send what it printed to {model_label} now, with your question if you typed one")
        self.send_button.clicked.connect(self.send_clicked)
        self.attach_button = _button("Add to my message")
        self.attach_button.setToolTip("Attach what it printed to the message you're writing, to send it with that")
        self.attach_button.clicked.connect(self.attach_clicked)
        for button in (self.run_button, self.cancel_button, self.stop_button, self.send_button, self.attach_button):
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        self._buttons(run=True)

    def _buttons(self, *, run: bool = False, stop: bool = False, after: bool = False) -> None:
        for button, shown in (
            (self.run_button, run),
            (self.cancel_button, run),
            (self.folder_button, run),
            (self.stop_button, stop),
            (self.send_button, after),
            (self.attach_button, after),
        ):
            button.setVisible(shown)

    def _show_where(self) -> None:
        self.where.setText(f"In {self.shell_name}, as you, in this folder:\n{self.folder}")

    def _pick_folder(self) -> None:
        start = self.folder if Path(self.folder).is_dir() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Run it in which folder?", start)
        if chosen:
            self.folder = str(Path(chosen))
            self._show_where()

    def _answer(self, emit) -> None:
        if self.state == "asking":
            emit()

    def running(self) -> None:
        self.state = "running"
        self.title.setText("Running…")
        self.output_view.clear()
        _fit(self.output_view)
        self.output_view.show()
        self.status.setText("Its output shows here as it comes. Stop ends it, and everything it started.")
        self.status.show()
        self._buttons(stop=True)

    def add_output(self, text: str) -> None:
        cursor = self.output_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text)
        _fit(self.output_view)
        self.output_view.verticalScrollBar().setValue(self.output_view.verticalScrollBar().maximum())

    def done(self, result: CommandResult) -> None:
        self.state = "done"
        self.result = result
        self.title.setText("It worked" if result.ok else ("Stopped" if result.outcome != "finished" else "It didn't work"))
        if not result.output.strip():
            self.output_view.setPlainText("(it printed nothing)")
        _fit(self.output_view)
        self.status.setText(result.summary())
        self._buttons(after=result.outcome != "failed")

    def resolve(self, text: str) -> None:
        """Answered for good (not run, or the output went off): the buttons go, ``text`` says what happened."""
        self.state = "closed"
        self._buttons()
        self.status.setText(text)
        self.status.setVisible(bool(text))
