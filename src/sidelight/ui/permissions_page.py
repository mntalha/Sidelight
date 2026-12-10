"""Settings → Permissions (a Mac): what macOS has to allow Sidelight, whether it does, and a button for each."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

PERMISSIONS = (  # (permission, its name in System Settings, what Sidelight does with it)
    (
        "accessibility",
        "Accessibility",
        "Reading and using other apps' windows: Do it, Fill, Show where, Put it here, point & ask, reading web pages.",
    ),
    ("screen_recording", "Screen Recording", "Seeing other apps' windows in screenshots, and their titles."),
    ("microphone", "Microphone", "Dictation. Sidelight listens only while you dictate."),
)
STATES = {  # state -> (what the row says, its look, the button: its text, or "" for none)
    "on": ("✓ On", "", ""),
    "off": ("Off", "ErrorText", "Turn on…"),
    "restart": ("Restart Sidelight once it's on", "ErrorText", "Turn on…"),
    "ask": ("macOS asks the first time you dictate", "Dim", "Ask now"),
    "blocked": ("Blocked by this Mac's administrator", "ErrorText", ""),
    "unknown": ("Can't tell", "Dim", "Open System Settings…"),
}
MICROPHONE_STATES = {"granted": "on", "denied": "off", "not asked yet": "ask", "restricted": "blocked"}
REFRESH_MS = 1000


class PermissionsPage(QWidget):
    """A row per permission: its name, what it's for, whether Sidelight has it and a button. Turn on lets macOS list
    Sidelight under it and opens System Settings there; for the microphone macOS asks right away. The page looks
    again every second while it shows, since that's where the user turns them on."""

    restart_requested = Signal()

    def __init__(self, permissions: Any = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        if permissions is None:
            from sidelight.platform.macos import permissions
        self._permissions = permissions
        self._asked: set[str] = set()  # turned on from here (Screen Recording needs a restart then)
        holder = permissions.holder()
        layout = QVBoxLayout(self)
        title = QLabel("What macOS has to allow Sidelight")
        title.setObjectName("Title")
        layout.addWidget(title)
        intro = QLabel(
            f"Click Turn on for each: System Settings opens at the right list; switch {holder} on there and come "
            "back. This page updates by itself."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        grid = QGridLayout()
        grid.setColumnStretch(0, 1)
        grid.setVerticalSpacing(4)
        self.states: dict[str, QLabel] = {}
        self.buttons: dict[str, QPushButton] = {}
        for index, (permission, name, purpose) in enumerate(PERMISSIONS):
            label = QLabel(name)
            label.setObjectName("Author")
            what = QLabel(purpose)
            what.setObjectName("Dim")
            what.setWordWrap(True)
            state = QLabel()
            state.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            button = QPushButton()
            button.clicked.connect(lambda _checked=False, permission=permission: self.turn_on(permission))
            policy = button.sizePolicy()
            policy.setRetainSizeWhenHidden(True)  # the rows stay put as permissions turn on
            button.setSizePolicy(policy)
            grid.addWidget(label, index * 3, 0)
            grid.addWidget(state, index * 3, 1)
            grid.addWidget(button, index * 3, 2)
            grid.addWidget(what, index * 3 + 1, 0, 1, 3)
            grid.setRowMinimumHeight(index * 3 + 2, 10)
            self.states[permission], self.buttons[permission] = state, button
        layout.addLayout(grid)

        restart = QHBoxLayout()
        note = QLabel("macOS gives Sidelight Screen Recording when it starts: restart it once that's on.")
        note.setObjectName("Dim")
        note.setWordWrap(True)
        self.restart_button = QPushButton("Restart Sidelight")
        self.restart_button.setToolTip("Saves your settings, closes Sidelight and starts it again")
        self.restart_button.clicked.connect(self.restart_requested)
        restart.addWidget(note, 1)
        restart.addWidget(self.restart_button)
        layout.addLayout(restart)
        if holder != "Sidelight":  # run from source, started in a Terminal
            source = QLabel(
                f"Run from source like this, macOS gives these to {holder}, not to Sidelight. To have them as "
                "Sidelight's own, make the app for this folder (.venv/bin/python scripts/make_mac_app.py) and open "
                "Sidelight from Spotlight."
            )
            source.setObjectName("Faint")
            source.setWordWrap(True)
            source.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(source)
        layout.addStretch(1)

        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        self.refresh()

    def state(self, permission: str) -> str:
        """A key of :data:`STATES`."""
        if permission == "microphone":
            return MICROPHONE_STATES.get(self._permissions.microphone_state(), "unknown")
        if self._permissions.granted(permission):
            return "on"
        return "restart" if permission == "screen_recording" and permission in self._asked else "off"

    def refresh(self) -> None:
        for permission, label in self.states.items():
            text, look, action = STATES[self.state(permission)]
            label.setText(text)
            if label.objectName() != look:
                label.setObjectName(look)
                label.style().unpolish(label)
                label.style().polish(label)
            button = self.buttons[permission]
            button.setText(action or "Turn on…")
            button.setVisible(bool(action))

    def turn_on(self, permission: str) -> None:
        """The first time, macOS asks for the microphone itself (Allow); otherwise Sidelight is put in the
        permission's list (switched off) and System Settings opens there."""
        permissions = self._permissions
        self._asked.add(permission)
        macos_asks = permission == "microphone" and permissions.microphone_state() == "not asked yet"
        permissions.request(permission)
        if not macos_asks:
            permissions.open_settings(permission)
        self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt's name
        super().showEvent(event)
        self.refresh()
        self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt's name
        self._timer.stop()
        super().hideEvent(event)
