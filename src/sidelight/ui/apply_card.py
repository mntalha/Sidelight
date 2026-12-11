"""Under a Sidelight message in the chat: Apply's questions to the user, each answered with its buttons.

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
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from sidelight.apply.assistant import Review
from sidelight.apply.mapping import DRAFT, FILE_SOURCE, KEEP, SAVED, Proposal
from sidelight.apply.profile import SavedAnswer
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
        return f"Already filled in: {value}"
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
    (:class:`sidelight.apply.profile.SavedAnswer`); ``declined()``: not now."""

    check_clicked = Signal()
    remember_clicked = Signal(list)
    declined = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("history", "Remember your answers?", parent)
        self.answers: list[SavedAnswer] = []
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

    def show_answers(self, answers: list[SavedAnswer]) -> None:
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
