"""Under a Sidelight message in the chat: Apply's questions to the user, each answered with its buttons.

- :class:`LiveCard`: Autofill filling in the application live, one field at a time: what it's on, Stop, and the
  question it asks (a :class:`QuestionCard`) when it doesn't know an answer, a field didn't take a value, a box asks
  the user to agree, or a question about the job gets a suggested answer.
- :class:`ReviewCard`: what Sidelight would put into each field of an application. Nothing is filled until the
  user clicks Fill (and a field they untick is left as it is).
- :class:`BrowserCard`: Autofill has no browser to work in: set it up in the user's own browser, or open the
  application browser?
- :class:`ExtensionCard`: how to load Sidelight's extension in the browser (its folder and four steps), until it
  connects.
- :class:`RememberCard`: after a fill, remember the answers the user filled in themselves, so they're filled in for
  them next time. Sidelight shows what it found first, and keeps only what the user leaves ticked.

Labels, options and values come from the web page: they're always shown as plain text.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QGuiApplication
from PySide6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QCompleter,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from sidelight.apply.assistant import Review
from sidelight.apply.learning import Learned
from sidelight.apply.live import (
    ANOTHER,
    ASK,
    CONSENT,
    CONTINUE,
    FILL,
    FIX,
    LEAVE,
    POSTING,
    SUGGEST,
    Answer,
    Question,
)
from sidelight.apply.mapping import DRAFT, FILE_SOURCE, KEEP, SAVED, Proposal
from sidelight.platform import BACKEND
from sidelight.ui.icons import set_glyph
from sidelight.ui.text import plain_tooltip

SHOWN_CHARS = 160  # a longer value shows its start; the tooltip has all of it
SHOW_FOLDER = {"macos": "Show in Finder", "windows": "Show in Explorer", "linux": "Show the folder"}[BACKEND]
PASTE_PATH = {  # how a path goes into the browser's folder picker
    "macos": "In the folder picker, ⌘⇧G takes the path you copied.",
    "windows": "In the folder picker, paste the path you copied into the address bar.",
    "linux": "In the folder picker, Ctrl+L takes the path you copied.",
}[BACKEND]
EXTENSION_STEPS = (
    "1. In your browser, go to chrome://extensions (edge://extensions in Edge): type it in the address bar, Sidelight "
    "can't open it for you.\n"
    "2. Turn on Developer mode.\n"
    "3. Click Load unpacked.\n"
    "4. Choose Sidelight's extension folder: "
)
DEBUGGING_BAR = (
    "While Sidelight reads or fills a page, your browser shows a bar saying Sidelight started debugging it: that's "
    "Sidelight at work in that tab (Cancel there stops it). It goes when Sidelight is done."
)
OPTION_BUTTONS = 6  # up to this many short choices are buttons; more are a list to pick from
OPTION_BUTTON_CHARS = 40
HINTS = {  # what a text box asks for, by the kind of field on the page
    "email": "an email address", "tel": "a phone number", "url": "a link (https://…)", "number": "a number",
    "date": "a date, as 2026-12-31",
}
LEGEND = (
    "On the page, blue is the field Sidelight is on, green is filled in, purple is a draft to read, orange is left for "
    "you."
)


def _label(object_name: str = "", *, bold: bool = False) -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)  # from the web page: never markup
    label.setWordWrap(True)
    if object_name:
        label.setObjectName(object_name)
    if bold:
        font = QFont(label.font())
        font.setBold(True)
        label.setFont(font)
    return label


def _button(text: str, *, default: bool = False) -> QPushButton:
    button = QPushButton(text)
    button.setAutoDefault(False)
    if default:
        button.setDefault(True)  # the accent button, drawn bold: sized bold too, or its text is cut off
        font = QFont(button.font())
        font.setWeight(QFont.Weight.DemiBold)
        button.setFont(font)
    return button


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= SHOWN_CHARS else text[: SHOWN_CHARS - 1] + "…"


def proposal_text(proposal: Proposal) -> str:
    """What the review shows for a field: the value and where it comes from, or why the user fills it in."""
    value = _short(proposal.shown)
    if proposal.source == FILE_SOURCE:
        return f"{value} ({proposal.reason or 'your file'})"
    if proposal.source == DRAFT:
        return f"{value} · draft – check it"
    if proposal.source == SAVED:
        return f"{value} · from your saved answers"
    if proposal.source == KEEP:
        return f"Already filled in: {value}" if value else f"Left empty ({proposal.reason})"
    if proposal.fillable:
        return value
    return "You fill this" + (f" ({proposal.reason})" if proposal.reason else "")


class _Card(QFrame):
    """A titled card with a row of buttons; once answered, the buttons go and a line says what happened."""

    def __init__(self, glyph: str, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("AskCard")
        self.state = "open"  # open | busy | closed
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
        icon = QLabel()
        set_glyph(icon, glyph, "accent", 16)
        top.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        self.title = _label(bold=True)
        self.title.setText(title)
        top.addWidget(self.title, 1)
        layout.addLayout(top)
        self.body = QVBoxLayout()
        self.body.setSpacing(6)
        layout.addLayout(self.body)
        self.buttons = QHBoxLayout()
        self.buttons.setSpacing(6)
        layout.addLayout(self.buttons)
        self.status = _label("Faint")
        self.status.hide()
        layout.addWidget(self.status)

    @property
    def is_open(self) -> bool:
        return self.state == "open"

    def _add_buttons(self, *buttons: QPushButton, stacked: bool = False) -> None:
        """The card's buttons, side by side (or one above the other, when they're long: the panel is narrow)."""
        if stacked:
            self.buttons.setDirection(QBoxLayout.Direction.TopToBottom)
        for button in buttons:
            if stacked:
                self.buttons.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
            else:
                self.buttons.addWidget(button)
        if not stacked:
            self.buttons.addStretch(1)

    def _all_buttons(self) -> list[QPushButton]:
        return [self.buttons.itemAt(i).widget() for i in range(self.buttons.count()) if self.buttons.itemAt(i).widget()]

    def busy(self, text: str) -> None:
        """Working on the answer: the buttons wait, ``text`` says what's going on."""
        self.state = "busy"
        for button in self._all_buttons():
            button.setEnabled(False)
        self.status.setText(text)
        self.status.show()

    def reopen(self, text: str = "") -> None:
        """It can be answered again (``text`` says why)."""
        self.state = "open"
        for button in self._all_buttons():
            button.setEnabled(True)
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def resolve(self, text: str) -> None:
        """Answered for good (or no longer current): the buttons go, ``text`` says what happened."""
        self.state = "closed"
        for button in self._all_buttons():
            button.hide()
        self.status.setText(text)
        self.status.setVisible(bool(text))


class QuestionCard(_Card):
    """Sidelight asks about one field while it fills the application in (a :class:`sidelight.apply.live.Question`).
    ``answered(answer)``: the user's :class:`~sidelight.apply.live.Answer`. How it asks depends on the question:

    - Sidelight has no value: the page's own choices as buttons (a list to pick from when there are many), boxes to
      tick, or a text box; Fill and Skip; "Remember for next time".
    - The field didn't take a value: set it on the page, then Continue (or Skip).
    - A box that asks the user to agree: Tick it or Leave it, never remembered.
    - A question about the job: a suggested answer to edit; Fill, Another version, Skip; never remembered.
    """

    answered = Signal(object)

    def __init__(self, question: Question, parent: QWidget | None = None) -> None:
        super().__init__("person", question.label, parent)
        self.setObjectName("QuestionCard")
        self.question = question
        self.option_buttons: list[QPushButton] = []
        self.option_checks: list[QCheckBox] = []
        self.choice_box: QComboBox | None = None
        self.text_edit: QLineEdit | QPlainTextEdit | None = None
        self.posting_edit: QPlainTextEdit | None = None
        self.posting_button: QPushButton | None = None
        self.fill_button: QPushButton | None = None
        self.another_button: QPushButton | None = None
        self.note = _label("Dim")
        self.body.addWidget(self.note)
        self.problem = _label("ErrorText")
        self.problem.setVisible(False)
        self.body.addWidget(self.problem)
        self.remember_check = QCheckBox("Remember for next time")
        self.remember_check.setChecked(True)
        self.remember_check.setToolTip(plain_tooltip("Sidelight fills this answer in when a form asks the same again."))
        mode = question.mode
        if mode == SUGGEST:
            self._build_suggestion()
        elif mode == FIX:
            self._build_fix()
        elif mode == CONSENT and question.kind == "checkbox":  # neither answer is the default: it's the user's call
            self.note.setText(
                "Only you can agree to this. Sidelight ticks it only if you say so, and asks again next time."
            )
            self._tick_buttons(default=False)
        else:
            self._build_ask()
        if question.remember and mode in (ASK, FIX):
            self.body.addWidget(self.remember_check)
        else:
            self.remember_check.hide()

    # ---- the ways of asking ------------------------------------------------------------------------------------

    def _build_ask(self) -> None:
        q = self.question
        if q.mode == CONSENT:
            note = "Only you can agree to this: choose an answer only if you agree. Sidelight asks again next time."
        elif q.tried:  # what's in it now, the page says, isn't right
            note = f"The page doesn't take “{_short(q.tried)}” here. What should Sidelight put in?"
        else:
            note = "Sidelight doesn't know this one. What should it put in?"
            if not q.required:
                note += " (You can skip it.)"
        self.note.setText(note)
        self._show_problem(q.why)
        if q.kind == "checkbox":
            self._tick_buttons(default=True)
            return
        if q.kind == "checkboxes" and q.options:
            for option in q.options:
                check = QCheckBox(_short(option))
                check.setToolTip(plain_tooltip(option) if len(option) > SHOWN_CHARS else "")
                self.option_checks.append(check)
                self.body.addWidget(check)
            self._buttons(("Fill", self._fill_checks, True), ("Skip", lambda: self._answer(LEAVE), False))
            return
        if q.options:
            if len(q.options) <= OPTION_BUTTONS and all(len(option) <= OPTION_BUTTON_CHARS for option in q.options):
                self._option_buttons(q.options)
                self._buttons(("Skip", lambda: self._answer(LEAVE), False))
                return
            box = QComboBox()
            box.setEditable(True)  # type to find a choice in a long list
            box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            box.addItems(q.options)
            box.setCurrentIndex(-1)
            box.lineEdit().setPlaceholderText("Choose or type…")
            completer = QCompleter(q.options, box)
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            box.setCompleter(completer)
            box.setAccessibleName(f"Your answer: {q.label}")
            box.lineEdit().returnPressed.connect(self._fill_text)
            self.choice_box = box
            self.body.addWidget(box)
            self._buttons(("Fill", self._fill_text, True), ("Skip", lambda: self._answer(LEAVE), False))
            return
        self._text_box(multiline=q.kind == "textarea")
        if q.kind == "combobox":
            self.text_edit.setPlaceholderText("Type it as the page lists it")
        elif q.kind in HINTS:
            self.text_edit.setPlaceholderText(f"Type {HINTS[q.kind]}")
        self._buttons(("Fill", self._fill_text, True), ("Skip", lambda: self._answer(LEAVE), False))

    def _build_fix(self) -> None:
        q = self.question
        why = f" ({q.why})" if q.why else ""
        if q.kind == "file":
            self.note.setText(f"Sidelight can't attach a file here{why}. Attach one on the page yourself, then click "
                              "Continue.")
        elif q.tried:
            self.note.setText(f"Sidelight couldn't put “{_short(q.tried)}” in here{why}. Set it on the page yourself, "
                              "then click Continue.")
        else:
            self.note.setText(f"Sidelight couldn't fill this in{why}. Set it on the page yourself, then click Continue.")
        self._buttons(("Continue", lambda: self._answer(CONTINUE), True), ("Skip", lambda: self._answer(LEAVE), False))

    def _build_suggestion(self) -> None:
        q = self.question
        self.note.setText(q.basis if q.suggestion else "")
        self.note.setVisible(bool(q.suggestion))
        self._show_problem(q.why)
        self._text_box(multiline=True, lines=8)
        self.text_edit.setPlainText(q.suggestion)
        self.text_edit.setPlaceholderText("Write your answer here")
        if q.wants_posting and q.can_rewrite:
            self.posting_edit = QPlainTextEdit()
            self.posting_edit.setPlaceholderText(
                "Paste the job description here, and Sidelight writes the answer from it"
            )
            self.posting_edit.setAccessibleName("Paste the job description")
            self.posting_edit.setFixedHeight(QFontMetrics(self.posting_edit.font()).lineSpacing() * 3 + 14)
            self.body.addWidget(self.posting_edit)
            self.posting_button = _button("Write it from this")
            self.posting_button.clicked.connect(self._use_posting)
            row = QHBoxLayout()
            row.addWidget(self.posting_button)
            row.addStretch(1)
            self.body.addLayout(row)
        saved = _label("Faint")
        saved.setText("Not saved: this answer is for this job.")
        self.body.addWidget(saved)
        buttons = [("Fill", self._fill_text, True)]
        if q.can_rewrite:
            buttons.append(("Another version", lambda: self._answer(ANOTHER, self._text()), False))
        buttons.append(("Skip", lambda: self._answer(LEAVE), False))
        self._buttons(*buttons)
        self.another_button = next((b for b in self._all_buttons() if b.text() == "Another version"), None)

    # ---- parts -------------------------------------------------------------------------------------------------

    def _show_problem(self, text: str) -> None:
        self.problem.setText(text)
        self.problem.setVisible(bool(text))

    def _text_box(self, *, multiline: bool, lines: int = 4) -> None:
        if multiline:
            edit = QPlainTextEdit()
            edit.setFixedHeight(QFontMetrics(edit.font()).lineSpacing() * lines + 14)
        else:
            edit = QLineEdit()
            edit.returnPressed.connect(self._fill_text)
        edit.setAccessibleName(f"Your answer: {self.question.label}")
        if self.question.mode == ASK and self.question.tried:  # to correct, rather than type again
            edit.setPlainText(self.question.tried) if multiline else edit.setText(self.question.tried)
        self.text_edit = edit
        self.body.addWidget(edit)

    def _option_buttons(self, options: list[str]) -> None:
        row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        row.setSpacing(6)
        stacked = len(options) > 3 or any(len(option) > 14 for option in options)
        if stacked:
            row.setDirection(QBoxLayout.Direction.TopToBottom)
        for option in options:
            button = _button(option.replace("&", "&&"))  # the page's words: no keyboard mnemonics
            button.clicked.connect(lambda _checked=False, value=option: self._answer(FILL, value))
            self.option_buttons.append(button)
            if stacked:
                row.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
            else:
                row.addWidget(button)
        if not stacked:
            row.addStretch(1)
        self.body.addLayout(row)

    def _buttons(self, *specs: tuple[str, object, bool]) -> None:
        buttons = []
        for text, slot, default in specs:
            button = _button(text, default=default)
            button.clicked.connect(slot)
            buttons.append(button)
            if text in ("Fill", "Continue", "Tick it"):
                self.fill_button = button
        self._add_buttons(*buttons)

    def _text(self) -> str:
        if isinstance(self.text_edit, QPlainTextEdit):
            return self.text_edit.toPlainText()
        if self.text_edit is not None:
            return self.text_edit.text()
        return self.choice_box.currentText() if self.choice_box is not None else ""

    def _fill_text(self) -> None:
        self._answer(FILL, self._text())

    def _fill_checks(self) -> None:
        pairs = zip(self.question.options, self.option_checks, strict=True)
        self._answer(FILL, [option for option, check in pairs if check.isChecked()])

    def _tick_buttons(self, *, default: bool) -> None:
        self._buttons(("Tick it", lambda: self._answer(FILL, "Yes"), default), ("Leave it", lambda: self._answer(LEAVE), False))

    def _use_posting(self) -> None:
        if self.posting_edit is not None and self.posting_edit.toPlainText().strip():
            self._answer(POSTING, self.posting_edit.toPlainText())

    def _answer(self, action: str, value: str | list[str] = "") -> None:
        if not self.is_open:
            return
        remember = self.remember_check.isChecked() and self.question.remember
        busy = {
            FILL: "Filling it in…", LEAVE: "Leaving it as it is…", CONTINUE: "Reading what you set…",
            ANOTHER: "Writing another version…", POSTING: "Writing it from the job description…",
        }
        self.busy(busy.get(action, "One moment…"))
        self.answered.emit(Answer(self.question.number, action, value, remember))

    def _inputs(self) -> list[QWidget]:
        widgets: list[QWidget | None] = [self.choice_box, self.text_edit, self.posting_edit, self.posting_button,
                                         self.remember_check, *self.option_buttons, *self.option_checks]
        return [widget for widget in widgets if widget is not None]

    def busy(self, text: str) -> None:
        super().busy(text)
        for widget in self._inputs():
            widget.setEnabled(False)

    def resolve(self, text: str) -> None:
        super().resolve(text)
        for widget in self._inputs():
            widget.setEnabled(False)


class LiveCard(_Card):
    """Autofill filling in an application live, in ``where`` (on ``page``): which field it's on, the question it asks
    meanwhile (:meth:`ask`), and ``stop_clicked()``."""

    stop_clicked = Signal()

    def __init__(self, where: str, page: str, note: str = "", parent: QWidget | None = None) -> None:
        super().__init__("apply", "Filling in the application", parent)
        self.where = _label("Dim")
        self.where.setText(f"{where[:1].upper()}{where[1:]}: {page}")
        self.body.addWidget(self.where)
        self.progress = _label()
        self.progress.setText("Starting…")
        self.body.addWidget(self.progress)
        self.legend = _label("Faint")
        self.legend.setText(LEGEND + (f" {note}" if note else ""))
        self.body.addWidget(self.legend)
        self.question: QuestionCard | None = None
        self.stop_button = _button("Stop")
        self.stop_button.setToolTip(plain_tooltip("Stop before the next field. What's filled in stays."))
        self.stop_button.clicked.connect(lambda: self.state != "closed" and self.stop_clicked.emit())
        self._add_buttons(self.stop_button)

    def set_progress(self, text: str) -> None:
        """What Sidelight is on now (a question that's been answered goes)."""
        self.progress.setText(text)
        if self.question is not None and self.question.state != "open":
            self._drop_question()

    def ask(self, question: Question) -> QuestionCard:
        """Show ``question`` (in place of the one before)."""
        self._drop_question()
        card = QuestionCard(question)
        self.question = card
        self.body.addWidget(card)
        if self.state == "busy":
            card.busy(self.status.text())
        return card

    def _drop_question(self) -> None:
        if self.question is not None:
            self.question.setParent(None)
            self.question.deleteLater()
            self.question = None

    def busy(self, text: str) -> None:
        super().busy(text)
        if self.question is not None and self.question.state == "open":
            self.question.busy(text)

    def finish(self, title: str, text: str) -> None:
        """Done (or stopped): ``title`` says so, ``text`` how it went."""
        self._drop_question()
        self.title.setText(title)
        self.progress.hide()
        self.resolve(text)


class _Row(QWidget):
    """A field (or a question) and its value, with a tick box when it can be left out."""

    def __init__(self, name: str, value: str, *, tickable: bool, tip: str = "") -> None:
        super().__init__()
        self.tickable = tickable
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.check = QCheckBox()
        self.check.setChecked(tickable)
        self.check.setVisible(tickable)
        self.check.setAccessibleName(f"Include {name}")
        layout.addWidget(self.check, 0, Qt.AlignmentFlag.AlignTop)
        if not tickable:
            layout.addSpacing(self.check.sizeHint().width())
        text = QVBoxLayout()
        text.setSpacing(0)
        self.name = _label()
        self.name.setText(name)
        self.value = _label("Dim")
        self.value.setText(value)
        if tip:
            self.value.setToolTip(plain_tooltip(tip))
        text.addWidget(self.name)
        text.addWidget(self.value)
        layout.addLayout(text, 1)


class ReviewCard(_Card):
    """``fill_clicked(ids)``: fill in these fields (the ticked ones). ``cancelled()``: leave the page as it is."""

    fill_clicked = Signal(list)
    cancelled = Signal()

    def __init__(self, review: Review, parent: QWidget | None = None) -> None:
        super().__init__("apply", "Fill in this application?", parent)
        self.review = review
        form = review.form
        page = " · ".join(part for part in (form.title.strip(), form.domain) if part) or form.url
        self.where = _label("Dim")
        self.where.setText(f"{review.where[:1].upper()}{review.where[1:]}: {page}")
        self.body.addWidget(self.where)
        self.rows: dict[str, _Row] = {}
        for proposal in review.proposals:
            tip = proposal.shown if proposal.fillable and len(proposal.shown) > SHOWN_CHARS else proposal.reason
            row = _Row(proposal.field.shown_label, proposal_text(proposal), tickable=proposal.fillable, tip=tip)
            self.rows[proposal.field.id] = row
            self.body.addWidget(row)
        count = sum(1 for p in review.proposals if p.fillable)
        note = (
            f"Sidelight fills these in on the page in {review.where}"
            + (" and attaches your CV" if any(p.source == FILE_SOURCE for p in review.proposals) else "")
            + ". It never submits: check the page, then submit it yourself."
        )
        if review.model_label:
            note += f" Drafts were written by {review.model_label}: read them first."
        if review.note:
            note += f" {review.note}"
        self.note = _label("Faint")
        self.note.setText(note)
        self.body.addWidget(self.note)
        self.fill_button = _button(f"Fill {count} field{'s' if count != 1 else ''}", default=True)
        self.fill_button.setEnabled(count > 0)
        self.fill_button.clicked.connect(lambda: self.is_open and self.fill_clicked.emit(self.selected()))
        self.cancel_button = _button("Cancel")
        self.cancel_button.clicked.connect(lambda: self.is_open and self.cancelled.emit())
        self._add_buttons(self.fill_button, self.cancel_button)
        for row in self.rows.values():
            row.check.toggled.connect(self._count)

    def selected(self) -> list[str]:
        return [field_id for field_id, row in self.rows.items() if row.tickable and row.check.isChecked()]

    def _count(self) -> None:
        count = len(self.selected())
        self.fill_button.setText(f"Fill {count} field{'s' if count != 1 else ''}")
        self.fill_button.setEnabled(count > 0 and self.is_open)

    def busy(self, text: str) -> None:
        super().busy(text)
        for row in self.rows.values():
            row.check.setEnabled(False)

    def resolve(self, text: str) -> None:
        super().resolve(text)
        for row in self.rows.values():
            row.check.setEnabled(False)


class BrowserCard(_Card):
    """Autofill has no browser to work in. ``setup_clicked()``: set Autofill up in the user's own browser (Sidelight's
    extension); ``open_clicked()``: start the application browser; ``cancelled()``: not now. ``set_up``: the extension
    is set up on this computer, it just isn't connected."""

    setup_clicked = Signal()
    open_clicked = Signal()
    cancelled = Signal()

    def __init__(self, reason: str = "", *, set_up: bool = False, parent: QWidget | None = None) -> None:
        super().__init__("apply", "Where should Autofill fill in the application?", parent)
        own = (
            "In your own browser (best): Autofill fills in the application in the tab you're looking at in Chrome, "
            "Edge or Brave, where you're signed in already. It needs Sidelight's extension, which you add to the "
            "browser once: Set up shows how."
        )
        if set_up:
            own += " Added it already? Then check that the browser is open and the extension is on in chrome://extensions."
        self.text = _label("Dim")
        self.text.setText(
            (f"{reason}\n\n" if reason else "")
            + own
            + "\n\nOr in Sidelight's own Chrome window (the application browser): a separate window where you sign in "
            "to job sites once and open the application yourself."
        )
        self.body.addWidget(self.text)
        self.setup_button = _button("Set up Autofill in my browser", default=True)
        self.setup_button.clicked.connect(lambda: self.is_open and self.setup_clicked.emit())
        self.open_button = _button("Open the application browser")
        self.open_button.clicked.connect(lambda: self.is_open and self.open_clicked.emit())
        self.no_button = _button("Not now")
        self.no_button.clicked.connect(lambda: self.is_open and self.cancelled.emit())
        self._add_buttons(self.setup_button, self.open_button, self.no_button, stacked=True)


class ExtensionCard(_Card):
    """How to load Sidelight's extension (in ``folder``) in the user's browser, once Sidelight has set its side up
    for ``browsers``. ``show_clicked()``: show the folder; ``closed_clicked()``: done. :meth:`connected` once the
    extension is there."""

    show_clicked = Signal()
    closed_clicked = Signal()

    def __init__(self, folder: str, browsers: list[str], parent: QWidget | None = None) -> None:
        super().__init__("globe", "Set up Autofill in your browser", parent)
        self.folder = folder
        intro = _label("Dim")
        if browsers:
            intro.setText(f"Sidelight is ready for {', '.join(browsers)}. Now load its extension in your browser, once:")
        else:
            intro.setText(
                "Sidelight didn't find Chrome, Edge, Brave, Chromium or Arc on this computer. Install one and open it "
                "once, then set Autofill up again. Then load Sidelight's extension in it:"
            )
        self.body.addWidget(intro)
        steps = _label()
        steps.setText(EXTENSION_STEPS)
        self.body.addWidget(steps)
        self.path = _label()
        self.path.setText(folder.replace("/", "/\u200b").replace("\\", "\\\u200b"))  # it may wrap after a separator
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.addWidget(self.path)
        after = _label("Faint")
        after.setText(
            f"{PASTE_PATH} Sidelight connects to the extension by itself. Then click Autofill on a job application, "
            f"here or with Sidelight's button in the browser's toolbar. {DEBUGGING_BAR}"
        )
        self.body.addWidget(after)
        self.copy_button = _button("Copy path", default=True)
        self.copy_button.clicked.connect(self._copy)
        self.show_button = _button(SHOW_FOLDER)
        self.show_button.clicked.connect(lambda: self.is_open and self.show_clicked.emit())
        self.close_button = _button("Close")
        self.close_button.clicked.connect(lambda: self.is_open and self.closed_clicked.emit())
        self._add_buttons(self.copy_button, self.show_button, self.close_button)
        self.reopen("Waiting for the extension…")

    def _copy(self) -> None:
        if self.is_open:
            QGuiApplication.clipboard().setText(self.folder)
            self.reopen("Copied. Waiting for the extension…")

    def connected(self, browser: str) -> None:
        self.resolve(
            f"Connected to {browser or 'your browser'}. Open a job application there, then click Autofill (here, or "
            "Sidelight's button in the browser's toolbar)."
        )


class RememberCard(_Card):
    """``check_clicked()``: read the user's own answers from the page. Then ``remember_clicked(answers)``: keep these
    (:class:`sidelight.apply.learning.Learned`); ``declined()``: not now."""

    check_clicked = Signal()
    remember_clicked = Signal(list)
    declined = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("history", "Remember your answers?", parent)
        self.answers: list[Learned] = []
        self.rows: list[_Row] = []
        self.intro = _label("Dim")
        self.intro.setText(
            "Fill in what's left on the page yourself. Then Sidelight can remember your answers, and fills them in for "
            "you the next time a form asks the same."
        )
        self.body.addWidget(self.intro)
        self.check_button = _button("Remember my answers", default=True)
        self.check_button.clicked.connect(lambda: self.is_open and self.check_clicked.emit())
        self.yes_button = _button("Yes, remember them", default=True)
        self.yes_button.clicked.connect(self._remember)
        self.yes_button.hide()
        self.no_button = _button("Not now")
        self.no_button.clicked.connect(lambda: self.is_open and self.declined.emit())
        self._add_buttons(self.check_button, self.yes_button, self.no_button)

    def show_answers(self, answers: list[Learned]) -> None:
        """What the user filled in themselves: ask whether to remember it (each one can be unticked)."""
        for row in self.rows:
            row.setParent(None)
            row.deleteLater()
        self.answers, self.rows = list(answers), []
        count = len(answers)
        self.title.setText(f"You filled {count} field{'s' if count != 1 else ''} yourself. Remember them for next time?")
        self.intro.setText(
            "Sidelight fills them in when a form asks the same. Free text written for this company is kept for "
            "reference only: Sidelight never fills it in as it is, and the model may draw on it for drafts."
        )
        for answer in answers:
            value = _short(answer.answer) + (" · for reference only" if answer.reference_only else "")
            value += f" · {answer.place}" if answer.place else ""
            row = _Row(answer.question, value, tickable=True, tip=answer.answer if len(answer.answer) > SHOWN_CHARS else "")
            self.rows.append(row)
            self.body.insertWidget(self.body.count(), row)
        self.check_button.hide()
        self.yes_button.show()
        self.reopen()

    def nothing(self, text: str) -> None:
        """Nothing new to remember yet: it can be asked again later."""
        self.check_button.show()
        self.yes_button.hide()
        self.reopen(text)

    def _remember(self) -> None:
        if self.is_open:
            chosen = [a for a, row in zip(self.answers, self.rows, strict=True) if row.tickable and row.check.isChecked()]
            self.remember_clicked.emit(chosen)

    def resolve(self, text: str) -> None:
        super().resolve(text)
        for row in self.rows:
            row.check.setEnabled(False)
