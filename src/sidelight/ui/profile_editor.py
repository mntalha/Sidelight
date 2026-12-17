"""Settings → Apply: the applicant profile Autofill fills job applications from, the CV it attaches, the answers it
learned, Autofill in the user's own browser (Sidelight's extension) and the application browser.

The profile is kept in profile.json in Sidelight's settings folder when the user clicks Save; nothing in it goes
anywhere until they click Autofill (see "What gets sent" in the README).
"""

from __future__ import annotations

import copy
from datetime import date
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from sidelight import privacy
from sidelight.apply.answers import merge_saved_answers, normalize_question
from sidelight.apply.profile import (
    DECLINE,
    EEO,
    NO,
    REFERENCE,
    YES,
    Education,
    Experience,
    Profile,
    SavedAnswer,
    WorkAuthorization,
    profile_path,
    yes_no,
)
from sidelight.ui.apply_card import DEBUGGING_BAR, EXTENSION_STEPS, PASTE_PATH, SHOW_FOLDER

KIND_ROLE = Qt.ItemDataRole.UserRole
DOCUMENT_FILTER = "Documents (*.pdf *.doc *.docx *.odt *.rtf *.txt);;All files (*)"
EEO_CHOICES = {
    "gender": ("Gender", [DECLINE, "Female", "Male", "Non-binary"]),
    "race": ("Race / ethnicity", [DECLINE, "American Indian or Alaska Native", "Asian", "Black or African American",
                                  "Native Hawaiian or Other Pacific Islander", "White", "Two or More Races"]),
    "hispanic_latino": ("Hispanic or Latino", [DECLINE, YES, NO]),
    "veteran": ("Veteran status", [DECLINE, "I am not a protected veteran",
                                   "I identify as one or more of the classifications of protected veteran"]),
    "disability": ("Disability", [DECLINE, "No, I do not have a disability",
                                  "Yes, I have a disability (or previously had a disability)"]),
    "pronouns": ("Pronouns", [DECLINE, "she/her", "he/him", "they/them"]),
}
YES_NO_CHOICES = ["", YES, NO]


def _title(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("Title")
    return label


def _note(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("Faint")
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class _Table(QWidget):
    """A small editable table with Add and Remove: columns of text, Yes/No choices, tick boxes or read-only text."""

    def __init__(
        self,
        name: str,
        columns: list[str],
        rows: list[list[str]],
        *,
        choices: dict[int, list[str]] | None = None,
        checks: frozenset[int] = frozenset(),
        read_only: frozenset[int] = frozenset(),
        stretch: tuple[int, ...] = (0,),
        height: int = 120,
    ) -> None:
        super().__init__()
        self.choices = choices or {}
        self.checks = checks
        self.read_only = read_only
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.table = QTableWidget(0, len(columns))
        self.table.setHorizontalHeaderLabels(columns)
        self.table.setAccessibleName(name)
        self.table.verticalHeader().setVisible(False)
        self.table.setCornerButtonEnabled(False)
        for corner in self.table.findChildren(QAbstractButton):
            corner.setAccessibleName(f"Select all: {name}")
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setMinimumHeight(height)
        header = self.table.horizontalHeader()
        for column in range(len(columns)):
            mode = QHeaderView.ResizeMode.Stretch if column in stretch else QHeaderView.ResizeMode.ResizeToContents
            header.setSectionResizeMode(column, mode)
        layout.addWidget(self.table)
        buttons = QHBoxLayout()
        self.add_button = QPushButton("Add")
        self.add_button.setAccessibleName(f"Add to {name}")
        self.add_button.clicked.connect(lambda: self.add_row())
        self.remove_button = QPushButton("Remove")
        self.remove_button.setAccessibleName(f"Remove from {name}")
        self.remove_button.clicked.connect(self.remove_selected)
        buttons.addWidget(self.add_button)
        buttons.addWidget(self.remove_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        for row in rows:
            self.add_row(row, edit=False)

    def add_row(self, values: list[str] | None = None, *, edit: bool = True, kind: str = "") -> int:
        values = list(values or [])
        row = self.table.rowCount()
        self.table.insertRow(row)
        for column in range(self.table.columnCount()):
            value = values[column] if column < len(values) else ""
            if column in self.choices:
                combo = QComboBox()
                combo.addItems(self.choices[column])
                combo.setCurrentIndex(max(0, combo.findText(value)))
                combo.setAccessibleName(self.table.horizontalHeaderItem(column).text())
                self.table.setCellWidget(row, column, combo)
                continue
            item = QTableWidgetItem("" if column in self.checks else value)
            if column in self.checks:
                item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                item.setCheckState(Qt.CheckState.Checked if value else Qt.CheckState.Unchecked)
            elif column in self.read_only:
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            if column == 0 and kind:
                item.setData(KIND_ROLE, kind)
            self.table.setItem(row, column, item)
        if edit:
            self.table.setCurrentCell(row, 0)
            self.table.editItem(self.table.item(row, 0))
        return row

    def remove_selected(self) -> None:
        for row in sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(row)

    def cell(self, row: int, column: int) -> str:
        widget = self.table.cellWidget(row, column)
        if isinstance(widget, QComboBox):
            return widget.currentText()
        item = self.table.item(row, column)
        if item is None:
            return ""
        if column in self.checks:
            return "yes" if item.checkState() == Qt.CheckState.Checked else ""
        return item.text().replace("\x00", "").strip()

    def kind(self, row: int) -> str:
        item = self.table.item(row, 0)
        return str(item.data(KIND_ROLE) or "") if item is not None else ""

    def rows(self) -> list[list[str]]:
        """Every row that has something in it."""
        found = []
        for row in range(self.table.rowCount()):
            values = [self.cell(row, column) for column in range(self.table.columnCount())]
            if any(value for column, value in enumerate(values) if column not in self.choices and column not in self.checks):
                found.append(values)
        return found


class ProfileEditor(QWidget):
    """``browser_requested()``: Open application browser was clicked. ``extension_setup_requested()``: Use Autofill
    in my own browser (or Set it up again); ``extension_remove_requested()``: Remove it. ``live_check``: Autofill
    fills in one field at a time (``live``), or shows every value first."""

    browser_requested = Signal()
    extension_setup_requested = Signal()
    extension_remove_requested = Signal()

    def __init__(self, profile: Profile, parent: QWidget | None = None, *, live: bool = True) -> None:
        super().__init__(parent)
        self._profile = copy.deepcopy(profile)
        p = self._profile
        self.edits: dict[str, QLineEdit] = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        scroll.setWidget(content)
        outer.addWidget(scroll)

        intro = QLabel(
            "Autofill fills job applications in from what you save here: on an application in your browser (see "
            "Autofill in your browser, below) or in the application browser, click Autofill (next to Do it). It "
            "attaches your CV and never submits. Kept on this computer only, in " + str(profile_path()) + "."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(intro)
        self.live_check = QCheckBox("Fill live, one field at a time, and ask me when Sidelight doesn't know")
        self.live_check.setChecked(live)
        layout.addWidget(self.live_check)
        layout.addWidget(_note(
            "You watch Sidelight fill in the page field by field, and answer its questions in the panel; it can "
            "remember your answers for next time. Off: Sidelight shows every value first, and fills them all in when "
            "you click Fill."
        ))

        def form(title: str) -> QFormLayout:
            layout.addWidget(_title(title))
            rows = QFormLayout()
            rows.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            layout.addLayout(rows)
            return rows

        def line(rows: QFormLayout, path: str, label: str, placeholder: str = "") -> QLineEdit:
            edit = QLineEdit(self._get(path))
            edit.setPlaceholderText(placeholder)
            edit.setAccessibleName(label)
            rows.addRow(label, edit)
            self.edits[path] = edit
            return edit

        about = form("About you")
        line(about, "first_name", "First name")
        line(about, "last_name", "Last name")
        line(about, "preferred_name", "Preferred name", "if you go by another name")
        line(about, "email", "Email")
        line(about, "phone", "Phone", "+1 415 555 0100")
        line(about, "address_line1", "Address line 1", "street and number")
        line(about, "address_line2", "Address line 2", "apartment, suite or unit (optional)")
        line(about, "city", "City")
        line(about, "region", "State / province")
        line(about, "country", "Country", "United States")
        line(about, "postal_code", "Postal code")

        links = form("Links")
        line(links, "links.linkedin", "LinkedIn", "https://www.linkedin.com/in/…")
        line(links, "links.github", "GitHub", "https://github.com/…")
        line(links, "links.website", "Website", "your portfolio or home page")
        line(links, "links.scholar", "Google Scholar")

        work = form("Work")
        line(work, "current_title", "Current title")
        line(work, "current_company", "Current company")
        line(work, "years_experience", "Years of experience")
        self.relocate_combo = QComboBox()
        self.relocate_combo.addItems(["Not said", YES, NO])
        self.relocate_combo.setCurrentIndex(max(0, self.relocate_combo.findText(p.willing_to_relocate)))
        self.relocate_combo.setAccessibleName("Willing to relocate")
        work.addRow("Willing to relocate", self.relocate_combo)
        line(work, "earliest_start", "Earliest start", "e.g. 4 weeks after an offer")
        line(work, "salary_expectation", "Salary expectation", "optional")

        layout.addWidget(_title("Work authorization"))
        layout.addWidget(_note(
            "Where you may work, and whether you'd need visa sponsorship there. Sidelight answers those questions only "
            "for a country listed here."
        ))
        self.work_table = _Table(
            "Work authorization",
            ["Country", "Authorized to work", "Needs sponsorship"],
            [[w.country, w.authorized, w.needs_sponsorship] for w in p.work_authorization],
            choices={1: YES_NO_CHOICES, 2: YES_NO_CHOICES},
            height=90,
        )
        layout.addWidget(self.work_table)

        layout.addWidget(_title("Education"))
        layout.addWidget(_note(
            "In the order forms ask for them: Sidelight fills a form's first education group from the first row, the "
            "second from the second. Location is where the school is (City, State, Country): Sidelight finds it from "
            "the school's name when it's empty, and keeps it here."
        ))
        self.education_table = _Table(
            "Education",
            ["School", "Degree", "Field of study", "Start", "End", "GPA", "Location"],
            [[e.school, e.degree, e.field, e.start, e.end, e.gpa, e.location] for e in p.education],
            stretch=(0, 2, 6),
            height=90,
        )
        layout.addWidget(self.education_table)

        layout.addWidget(_title("Experience"))
        self.experience_table = _Table(
            "Experience",
            ["Company", "Title", "Location", "Start", "End"],
            [[e.company, e.title, e.location, e.start, e.end] for e in p.experience],
            stretch=(0, 1),
            height=90,
        )
        layout.addWidget(self.experience_table)

        eeo = form("Voluntary self-identification")
        self.eeo_combos: dict[str, QComboBox] = {}
        for key, (label, choices) in EEO_CHOICES.items():
            combo = QComboBox()
            combo.setEditable(True)
            combo.addItems(choices)
            combo.setCurrentText(getattr(p.eeo, key) or DECLINE)
            combo.setAccessibleName(label)
            eeo.addRow(label, combo)
            self.eeo_combos[key] = combo
        eeo.addRow("", _note(
            "Sidelight answers these itself (never the model) and picks the choice that says you'd rather not say, "
            "unless you choose another answer here."
        ))
        layout.addWidget(_title("Other answers about you"))
        layout.addWidget(_note(
            "What you answered to other questions about yourself (citizenship, say) while applying. Sidelight fills "
            "these in itself when a form asks again, and never sends them to the model."
        ))
        self.eeo_other_table = _Table(
            "Other answers about you",
            ["Question", "Answer", "Updated"],
            [[a.question, a.answer, a.updated] for a in p.eeo.other],
            read_only=frozenset({2}),
            stretch=(0, 1),
            height=80,
        )
        layout.addWidget(self.eeo_other_table)

        documents = form("Documents")
        self.cv_edit = self._file_row(documents, "documents.cv_path", "CV", "Choose CV…")
        self.cover_edit = self._file_row(documents, "documents.cover_letter_path", "Cover letter", "Choose…")

        layout.addWidget(_title("About you, for drafted answers"))
        layout.addWidget(_note(
            "A few lines about yourself: highlights, what you're looking for. The model drafts answers such as "
            "“Why do you want to work here?” from them, your CV and the job posting, and you check every draft."
        ))
        self.summary_edit = QPlainTextEdit(p.summary)
        self.summary_edit.setAccessibleName("About you, for drafted answers")
        self.summary_edit.setMinimumHeight(90)
        layout.addWidget(self.summary_edit)

        layout.addWidget(_title("Saved answers"))
        layout.addWidget(_note(
            "Answers Sidelight learned from what you filled in yourself (or that you add here). When a form asks the "
            "same question, Sidelight fills the answer in. One for a company (\"Have you worked for …?\") is only used "
            "for that company. Ones for reference only (written for one company) are never filled in as they are: "
            "the model may draw on them for drafts."
        ))
        self.answers_table = _Table(
            "Saved answers",
            ["Question", "Answer", "For company", "Reference only", "Updated"],
            [],
            checks=frozenset({3}),
            read_only=frozenset({4}),
            stretch=(0, 1),
            height=130,
        )
        self._load_answers(p.saved_answers)
        layout.addWidget(self.answers_table)

        layout.addWidget(_title("Autofill in your browser"))
        layout.addWidget(_note(
            "With Sidelight's extension, Autofill fills in the application in the tab you're looking at, in Chrome, "
            "Edge, Brave or another Chromium browser, where you're signed in already. The extension talks only to "
            "Sidelight on this computer, and only while you use Autofill."
        ))
        self.extension_status = _note("")
        layout.addWidget(self.extension_status)
        extension_row = QHBoxLayout()
        self.extension_button = QPushButton("Use Autofill in my own browser")
        self.extension_button.clicked.connect(self.extension_setup_requested)
        self.extension_remove_button = QPushButton("Remove")
        self.extension_remove_button.setAccessibleName("Remove Autofill in my own browser")
        self.extension_remove_button.clicked.connect(self.extension_remove_requested)
        extension_row.addWidget(self.extension_button)
        extension_row.addWidget(self.extension_remove_button)
        extension_row.addStretch(1)
        layout.addLayout(extension_row)
        self.extension_steps = QWidget()
        steps = QVBoxLayout(self.extension_steps)
        steps.setContentsMargins(0, 0, 0, 0)
        steps.addWidget(_note("Then, once, in your browser:\n" + EXTENSION_STEPS.rstrip()))
        folder_row = QHBoxLayout()
        self.extension_folder = QLineEdit()
        self.extension_folder.setReadOnly(True)
        self.extension_folder.setAccessibleName("Sidelight's extension folder")
        self.copy_path_button = QPushButton("Copy path")
        self.copy_path_button.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.extension_folder.text()))
        show_folder = QPushButton(SHOW_FOLDER)
        show_folder.clicked.connect(lambda: privacy.reveal(Path(self.extension_folder.text())))
        folder_row.addWidget(self.extension_folder, 1)
        folder_row.addWidget(self.copy_path_button)
        folder_row.addWidget(show_folder)
        steps.addLayout(folder_row)
        steps.addWidget(_note(f"{PASTE_PATH} {DEBUGGING_BAR}"))
        layout.addWidget(self.extension_steps)
        self.set_extension_state("off", "")

        layout.addWidget(_title("Application browser"))
        layout.addWidget(_note(
            "Or Autofill works in a Chrome window of its own (Microsoft Edge on Windows when there's no Chrome), with "
            "its own profile, so your everyday browser stays as it is. Sign in to job sites there once."
        ))
        browser_row = QHBoxLayout()
        self.browser_button = QPushButton("Open application browser")
        self.browser_button.clicked.connect(self.browser_requested)
        browser_row.addWidget(self.browser_button)
        browser_row.addStretch(1)
        layout.addLayout(browser_row)
        self.browser_note = _note("")
        self.browser_note.hide()
        layout.addWidget(self.browser_note)
        layout.addStretch(1)

    # ---- helpers -----------------------------------------------------------------------------------------------

    def _get(self, path: str) -> str:
        target: object = self._profile
        for part in path.split("."):
            target = getattr(target, part)
        return str(target)

    def _set(self, profile: Profile, path: str, value: str) -> None:
        target: object = profile
        *parents, name = path.split(".")
        for part in parents:
            target = getattr(target, part)
        setattr(target, name, value)

    def _file_row(self, rows: QFormLayout, path: str, label: str, choose: str) -> QLineEdit:
        edit = QLineEdit(self._get(path))
        edit.setReadOnly(True)
        edit.setPlaceholderText("No file chosen")
        edit.setAccessibleName(label)
        row = QHBoxLayout()
        row.addWidget(edit, 1)
        button = QPushButton(choose)
        button.setObjectName(f"choose-{path}")
        button.clicked.connect(lambda: self._choose_file(edit, label))
        clear = QPushButton("Clear")
        clear.setAccessibleName(f"Clear the {label.lower()}")
        clear.clicked.connect(edit.clear)
        row.addWidget(button)
        row.addWidget(clear)
        rows.addRow(label, row)
        self.edits[path] = edit
        return edit

    def _choose_file(self, edit: QLineEdit, label: str) -> None:
        current = Path(edit.text()).parent if edit.text() else Path.home()
        path, _ = QFileDialog.getOpenFileName(self, f"Choose your {label.lower()}", str(current), DOCUMENT_FILTER)
        if path:
            edit.setText(str(Path(path)))

    def _load_answers(self, answers: list[SavedAnswer]) -> None:
        self.answers_table.table.setRowCount(0)
        for answer in answers:
            self.answers_table.add_row(
                [answer.question, answer.answer, answer.company.title(), "yes" if answer.reference_only else "",
                 answer.updated],
                edit=False,
                kind=answer.kind,
            )

    # ---- results -----------------------------------------------------------------------------------------------

    def set_browser_status(self, text: str) -> None:
        self.browser_note.setText(text)
        self.browser_note.setVisible(bool(text))

    def set_extension_state(self, state: str, text: str, folder: str = "") -> None:
        """Autofill in the user's own browser: ``state`` is "off" (not set up), "waiting" (set up, the extension
        isn't connected) or "connected"; ``text`` says so; ``folder`` is the extension's."""
        self.extension_state = state
        self.extension_status.setText(text)
        self.extension_status.setVisible(bool(text))
        set_up = state != "off"
        self.extension_button.setText("Set it up again" if set_up else "Use Autofill in my own browser")
        self.extension_remove_button.setVisible(set_up)
        if folder:
            self.extension_folder.setText(folder)
        self.extension_steps.setVisible(state == "waiting")

    def add_saved_answers(self, answers: list[SavedAnswer]) -> None:
        """Answers Sidelight just learned, while this is open: they show in the table (and are kept on Save)."""
        current = self.result()
        merge_saved_answers(current, answers)
        self._load_answers(current.saved_answers)

    def problem(self) -> str | None:
        """Why the profile can't be saved as it is (a document that isn't there); None if it can."""
        for edit, what in ((self.cv_edit, "CV"), (self.cover_edit, "cover letter")):
            path = edit.text().strip()
            if path and not Path(path).is_file():
                return f"Your {what} isn't at {path} anymore. Choose it again, or clear it."
        return None

    def result(self) -> Profile:
        profile = copy.deepcopy(self._profile)
        for path, edit in self.edits.items():
            self._set(profile, path, edit.text().replace("\x00", "").strip())
        relocate = self.relocate_combo.currentText()
        profile.willing_to_relocate = yes_no(relocate)
        profile.work_authorization = [
            WorkAuthorization(country, yes_no(authorized), yes_no(sponsorship))
            for country, authorized, sponsorship in self.work_table.rows()
        ]
        profile.education = [Education(*row) for row in self.education_table.rows()]
        profile.experience = [Experience(*row) for row in self.experience_table.rows()]
        other = [SavedAnswer(question, answer, "", updated or date.today().isoformat())
                 for question, answer, updated in self.eeo_other_table.rows() if question and answer]
        profile.eeo = EEO(**{key: combo.currentText().strip() or DECLINE for key, combo in self.eeo_combos.items()},
                          other=other)
        profile.summary = self.summary_edit.toPlainText().replace("\x00", "").strip()
        answers = []
        table = self.answers_table
        for row in range(table.table.rowCount()):
            question, answer = table.cell(row, 0), table.cell(row, 1)
            if not question or not answer:
                continue
            kind = table.kind(row)
            if table.cell(row, 3):
                kind = REFERENCE
            elif kind == REFERENCE:
                kind = "text"
            company = normalize_question(table.cell(row, 2))
            answers.append(SavedAnswer(question, answer, kind, table.cell(row, 4) or date.today().isoformat(), company))
        profile.saved_answers = answers
        return profile
