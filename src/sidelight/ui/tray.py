"""System tray icon and menu."""

from __future__ import annotations

import sys

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from sidelight.platform.hotkeys import hotkey_label

# On a Mac a click on a menu bar icon opens its menu (Show / tuck away is its first item); on Windows it toggles.
CLICK_OPENS_MENU = sys.platform == "darwin"


class Tray(QSystemTrayIcon):
    toggle_requested = Signal()
    region_requested = Signal()
    new_chat_requested = Signal()
    settings_requested = Signal()
    quit_requested = Signal()

    def __init__(self, icon: QIcon, parent: QObject | None = None) -> None:
        super().__init__(icon, parent)
        self.setToolTip("Sidelight")
        self._menu = QMenu()
        self._toggle = self._add("Show / tuck away", self.toggle_requested)
        self._region = self._add("Take a screenshot…", self.region_requested)
        self.display_menu = self._menu.addMenu("Move to screen")  # filled by the panel right before it opens
        self._add("New chat", self.new_chat_requested)
        self._add("Settings…", self.settings_requested)
        self._menu.addSeparator()
        self._add("Quit Sidelight", self.quit_requested)
        self.setContextMenu(self._menu)
        self.activated.connect(self._on_activated)

    def _add(self, text: str, signal) -> QAction:
        action = self._menu.addAction(text)
        action.triggered.connect(signal)
        return action

    def set_hotkeys(self, hotkeys: dict[str, str]) -> None:
        toggle, region = hotkey_label(hotkeys.get("toggle", "")), hotkey_label(hotkeys.get("region", ""))
        self._toggle.setText("Show / tuck away" + (f"\t{toggle}" if toggle else ""))
        self._region.setText("Take a screenshot…" + (f"\t{region}" if region else ""))

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger and not CLICK_OPENS_MENU:
            self.toggle_requested.emit()
