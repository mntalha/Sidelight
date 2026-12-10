"""Settings → Environments: named sets of values (endpoints, IDs, names, keys), like .env files.

Values that aren't secret are saved in settings.json; a secret's value goes to Windows Credential Manager when the
user clicks Save, and is shown here only as dots.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from sidelight.config import ENV_NAME, Environment, EnvVariable, SecretStore, environment_name
from sidelight.environments import parse_dotenv, secret_key
from sidelight.platform import BACKEND, KEY_STORE

VALUE_ROLE = Qt.ItemDataRole.UserRole
NAME_COLUMN, VALUE_COLUMN, SECRET_COLUMN = 0, 1, 2
DOTS = "●●●●●●●●"


@dataclass
class _Variable:
    name: str
    value: str
    secret: bool


@dataclass
class _Draft:
    name: str
    original: str  # its name when the dialog opened ("" for a new one)
    variables: list[_Variable] = field(default_factory=list)


class _ValueDelegate(QStyledItemDelegate):
    """A secret's value is typed (and shown) as dots; the real value stays in the item's VALUE_ROLE."""

    def __init__(self, table: QTableWidget) -> None:
        super().__init__(table)
        self._table = table

    def _secret(self, row: int) -> bool:
        item = self._table.item(row, SECRET_COLUMN)
        return item is not None and item.checkState() == Qt.CheckState.Checked

    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        if self._secret(index.row()):
            editor.setEchoMode(QLineEdit.EchoMode.Password)
        return editor

    def setEditorData(self, editor, index) -> None:
        editor.setText(index.data(VALUE_ROLE) or "")

    def setModelData(self, editor, model, index) -> None:
        value = editor.text().replace("\x00", "")
        model.setData(index, value, VALUE_ROLE)
        model.setData(index, (DOTS if value else "") if self._secret(index.row()) else value, Qt.ItemDataRole.DisplayRole)


class EnvironmentsEditor(QWidget):
    def __init__(
        self, environments: list[Environment], active: str, secrets: SecretStore, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._secrets = secrets
        self._loaded: dict[str, str] = {}  # secret key -> value, as saved when the dialog opened
        self._drafts: list[_Draft] = []
        for environment in copy.deepcopy(environments):
            draft = _Draft(environment.name, environment.name)
            for variable in environment.variables:
                value = variable.value
                if variable.secret:
                    key = secret_key(environment.name, variable.name)
                    value = secrets.get(key) or ""
                    if value:
                        self._loaded[key] = value
                draft.variables.append(_Variable(variable.name, value, variable.secret))
            self._drafts.append(draft)
        self._active = active  # the environment in use, by its current name
        self._current = -1
        self._filling = False

        layout = QVBoxLayout(self)
        intro = QLabel(
            "Values you use in your work, such as endpoints, IDs, names and keys, saved as sets like Dev or Prod. The "
            "environment in use goes with your messages, Fill, Do it and the commands Sidelight runs. A secret's "
            "value never goes to the model, which only learns its name. Commands get it as an environment variable "
            f"({'$env:NAME' if BACKEND == 'windows' else '$NAME'}), and it's hidden wherever it shows on your screen."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        top = QHBoxLayout()
        self.combo = QComboBox()
        self.combo.setAccessibleName("Environment")
        self.combo.currentIndexChanged.connect(self._show)
        top.addWidget(self.combo, 1)
        self.new_button = QPushButton("New…")
        self.new_button.clicked.connect(self._new)
        self.rename_button = QPushButton("Rename…")
        self.rename_button.clicked.connect(self._rename)
        self.delete_button = QPushButton("Delete")
        self.delete_button.clicked.connect(self._delete)
        for button in (self.new_button, self.rename_button, self.delete_button):
            top.addWidget(button)
        layout.addLayout(top)
        self.in_use = QCheckBox("Use this environment now")
        self.in_use.toggled.connect(self._on_in_use)
        layout.addWidget(self.in_use)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Name", "Value", "Secret"])
        self.table.setAccessibleName("Values")
        self.table.verticalHeader().setVisible(False)
        self.table.setCornerButtonEnabled(False)
        for corner in self.table.findChildren(QAbstractButton):  # Qt's own "select all" corner: named for readers
            corner.setAccessibleName("Select all values")
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(NAME_COLUMN, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(VALUE_COLUMN, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(SECRET_COLUMN, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(NAME_COLUMN, 180)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setItemDelegateForColumn(VALUE_COLUMN, _ValueDelegate(self.table))
        self.table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.table, 1)
        rows = QHBoxLayout()
        self.add_button = QPushButton("Add a value")
        self.add_button.clicked.connect(self._add_row)
        self.remove_button = QPushButton("Remove")
        self.remove_button.clicked.connect(self._remove_rows)
        self.import_button = QPushButton("Import a .env file…")
        self.import_button.clicked.connect(self._import)
        for button in (self.add_button, self.remove_button, self.import_button):
            rows.addWidget(button)
        rows.addStretch(1)
        layout.addLayout(rows)
        self.note = QLabel()
        self.note.setObjectName("Faint")
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self._reload_combo(next((i for i, d in enumerate(self._drafts) if d.name == active), 0))

    # ---- the environment shown -----------------------------------------------------------------------------------

    def _reload_combo(self, index: int) -> None:
        self._store()
        self._current = -1
        self.combo.blockSignals(True)
        self.combo.clear()
        for draft in self._drafts:
            self.combo.addItem(draft.name)
        self.combo.blockSignals(False)
        has = bool(self._drafts)
        for widget in (self.combo, self.rename_button, self.delete_button, self.in_use, self.table, self.add_button,
                       self.remove_button, self.import_button):
            widget.setEnabled(has)
        if has:
            self.combo.setCurrentIndex(max(0, min(index, len(self._drafts) - 1)))
            self._show(self.combo.currentIndex())
        else:
            self.table.setRowCount(0)
            self.in_use.setChecked(False)
            self.note.setText("No environments yet. Click New… to add one (Dev, Staging, Prod, …).")

    def _show(self, index: int) -> None:
        self._store()
        self._current = index
        if not 0 <= index < len(self._drafts):
            return
        draft = self._drafts[index]
        self._filling = True
        self.table.setRowCount(0)
        for variable in draft.variables:
            self._append(variable)
        self._filling = False
        self.in_use.blockSignals(True)
        self.in_use.setChecked(draft.name == self._active)
        self.in_use.blockSignals(False)
        secrets = sum(1 for v in draft.variables if v.secret)
        self.note.setText(
            f"{len(draft.variables)} value(s), {secrets} of them secret. Secret values are saved in {KEY_STORE} "
            "when you click Save."
        )

    def _append(self, variable: _Variable) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        name = QTableWidgetItem(variable.name)
        value = QTableWidgetItem((DOTS if variable.value else "") if variable.secret else variable.value)
        value.setData(VALUE_ROLE, variable.value)
        secret = QTableWidgetItem()
        secret.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        secret.setCheckState(Qt.CheckState.Checked if variable.secret else Qt.CheckState.Unchecked)
        self.table.setItem(row, NAME_COLUMN, name)
        self.table.setItem(row, VALUE_COLUMN, value)
        self.table.setItem(row, SECRET_COLUMN, secret)

    def _store(self) -> None:
        """What the table shows, back into the environment it belongs to."""
        if not 0 <= self._current < len(self._drafts):
            return
        variables = []
        for row in range(self.table.rowCount()):
            name, value, secret = (self.table.item(row, column) for column in range(3))
            variables.append(
                _Variable(
                    name.text().strip() if name else "",
                    (value.data(VALUE_ROLE) or "") if value else "",
                    secret is not None and secret.checkState() == Qt.CheckState.Checked,
                )
            )
        self._drafts[self._current].variables = variables

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != SECRET_COLUMN:
            return
        value = self.table.item(item.row(), VALUE_COLUMN)
        if value is not None:
            real = value.data(VALUE_ROLE) or ""
            secret = item.checkState() == Qt.CheckState.Checked
            self._filling = True
            value.setText((DOTS if real else "") if secret else real)
            self._filling = False

    def _on_in_use(self, on: bool) -> None:
        if 0 <= self._current < len(self._drafts):
            name = self._drafts[self._current].name
            if on:
                self._active = name
            elif self._active == name:
                self._active = ""

    # ---- buttons ---------------------------------------------------------------------------------------------------

    def _ask_name(self, title: str, current: str = "") -> str | None:
        text, ok = QInputDialog.getText(self, title, "Name (for example Dev, Staging or Prod):", text=current)
        if not ok:
            return None
        name = environment_name(text)
        taken = {d.name.casefold() for d in self._drafts if d.name != current}
        if not name:
            QMessageBox.warning(self, title, "Give the environment a name.")
            return None
        if name.casefold() in taken:
            QMessageBox.warning(self, title, f"There's already an environment called “{name}”.")
            return None
        return name

    def _new(self) -> None:
        name = self._ask_name("New environment")
        if name:
            self._store()
            self._drafts.append(_Draft(name, ""))
            if not self._active:
                self._active = name
            self._reload_combo(len(self._drafts) - 1)
            self._add_row()

    def _rename(self) -> None:
        if not 0 <= self._current < len(self._drafts):
            return
        draft = self._drafts[self._current]
        name = self._ask_name("Rename environment", draft.name)
        if name and name != draft.name:
            if self._active == draft.name:
                self._active = name
            draft.name = name
            self._reload_combo(self._current)

    def _delete(self) -> None:
        if not 0 <= self._current < len(self._drafts):
            return
        draft = self._drafts[self._current]
        answer = QMessageBox.question(
            self, "Delete environment", f"Delete “{draft.name}” and its values (secrets too) when you click Save?"
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self._active == draft.name:
            self._active = ""
        index = self._current
        self._current = -1  # nothing to store back
        del self._drafts[index]
        self._reload_combo(index - 1)

    def _add_row(self) -> None:
        if not 0 <= self._current < len(self._drafts):
            return
        self._append(_Variable("", "", False))
        row = self.table.rowCount() - 1
        self.table.setCurrentCell(row, NAME_COLUMN)
        self.table.editItem(self.table.item(row, NAME_COLUMN))

    def _remove_rows(self) -> None:
        for row in sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(row)

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import a .env file", str(Path.home()), "All files (*)")
        if path:
            try:
                text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
            except OSError as exc:
                QMessageBox.warning(self, "Import a .env file", f"Couldn't read it: {exc}")
                return
            self.import_text(text)

    def import_text(self, text: str) -> int:
        """Add the values of a .env file's ``text`` (one with a name already here replaces its value)."""
        found = parse_dotenv(text)
        if not found or not 0 <= self._current < len(self._drafts):
            self.note.setText("No NAME=value lines found there.")
            return 0
        self._store()
        draft = self._drafts[self._current]
        by_name = {v.name: v for v in draft.variables}
        for variable in found:
            if variable.name in by_name:
                by_name[variable.name].value = variable.value
            else:
                draft.variables.append(_Variable(variable.name, variable.value, variable.secret))
        self._current = -1
        self._show(self.combo.currentIndex())
        secrets = sum(1 for v in found if v.secret)
        self.note.setText(
            f"Imported {len(found)} value(s); {secrets} with names like KEY, TOKEN or PASSWORD became secrets. "
            "Check the Secret column, then click Save."
        )
        return len(found)

    # ---- saving ------------------------------------------------------------------------------------------------------

    def problem(self) -> str | None:
        """Why the environments can't be saved as they are (a name that can't be a variable's, say); None if they can."""
        self._store()
        for draft in self._drafts:
            names = set()
            for variable in draft.variables:
                if not variable.name and not variable.value:
                    continue
                if not ENV_NAME.fullmatch(variable.name):
                    return (
                        f"“{variable.name or '(no name)'}” in {draft.name} can't be a variable's name: use letters, "
                        "digits and _, starting with a letter."
                    )
                if variable.name in names:
                    return f"{draft.name} has two values called {variable.name}."
                names.add(variable.name)
        return None

    def result(self) -> tuple[list[Environment], str, dict[str, str], set[str]]:
        """(environments as saved in settings.json, the one in use, secrets to save {key: value}, keys to delete)."""
        self._store()
        environments: list[Environment] = []
        keep: dict[str, str] = {}
        for draft in self._drafts:
            variables = []
            for variable in draft.variables:
                if not variable.name and not variable.value:
                    continue
                variables.append(EnvVariable(variable.name, "" if variable.secret else variable.value, variable.secret))
                if variable.secret and variable.value:
                    keep[secret_key(draft.name, variable.name)] = variable.value
            environments.append(Environment(draft.name, variables))
        changed = {key: value for key, value in keep.items() if self._loaded.get(key) != value}
        removed = set(self._loaded) - set(keep)
        active = self._active if any(e.name == self._active for e in environments) else ""
        return environments, active, changed, removed
