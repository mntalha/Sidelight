"""Windows opened from the always-on-top panel must be owned by it and stay in front of it."""

import os

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from sidelight.config import MemorySecretStore, Settings
from sidelight.ui.chat_view import CaptureThumb, ImagePreview
from sidelight.ui.dialogs import FRAME_ALLOWANCE, GAP, attach_to, place_beside

TOOL_ON_TOP = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint


def test_attach_to_owns_and_raises_dialogs_of_tool_windows(qtbot):
    host = QWidget(None, TOOL_ON_TOP)
    qtbot.addWidget(host)
    host.show()
    dialog = QDialog(host)
    qtbot.addWidget(dialog)
    dialog.winId()
    assert dialog.windowHandle().transientParent() is None  # what Qt does on its own for Tool parents
    attach_to(dialog, host)
    assert dialog.windowHandle().transientParent() is host.windowHandle()
    assert dialog.windowFlags() & Qt.WindowType.WindowStaysOnTopHint


def test_attach_to_keeps_normal_hosts_normal(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    dialog = QDialog(host)
    qtbot.addWidget(dialog)
    attach_to(dialog, host)
    assert dialog.windowHandle().transientParent() is host.windowHandle()
    assert not dialog.windowFlags() & Qt.WindowType.WindowStaysOnTopHint


def _window(qtbot, width: int, height: int) -> QWidget:
    window = QWidget(None, Qt.WindowType.Dialog)
    qtbot.addWidget(window)
    window.setFixedSize(width, height)
    return window


def test_place_beside_a_right_or_left_docked_panel(qtbot):
    screen = QGuiApplication.primaryScreen()
    avail = screen.availableGeometry()
    window = _window(qtbot, 200, 100)
    right_panel = QRect(avail.right() - 300, avail.top() + 10, 290, avail.height() - 20)
    place_beside(window, right_panel, screen, "right")
    assert window.x() + window.width() == right_panel.left() - GAP
    assert window.y() == avail.top() + (avail.height() - 100 - FRAME_ALLOWANCE) // 2
    left_panel = QRect(avail.left() + 10, avail.top() + 10, 290, avail.height() - 20)
    place_beside(window, left_panel, screen, "left")
    assert window.x() == left_panel.right() + 1 + GAP


def test_place_beside_centres_when_there_is_no_room(qtbot):
    screen = QGuiApplication.primaryScreen()
    avail = screen.availableGeometry()
    window = _window(qtbot, avail.width() - 100, 100)
    panel = QRect(avail.right() - 300, avail.top() + 10, 290, avail.height() - 20)
    place_beside(window, panel, screen, "right")
    assert window.x() == avail.left() + 50
    tall = _window(qtbot, 200, avail.height() + 500)
    place_beside(tall, panel, screen, "right")
    assert tall.y() == avail.top()  # never pushed above the top of the screen


def test_settings_and_image_preview_open_in_front_of_the_panel(qtbot, make_capture):
    from sidelight.app import SidelightApp

    settings = Settings()
    settings.panel.auto_hide = False
    app = SidelightApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=False)
    qtbot.addWidget(app.panel)
    app.start()
    try:
        app.open_settings()
        dialog = app._settings_dialog
        assert dialog.windowHandle().transientParent() is app.panel.windowHandle()
        assert dialog.windowFlags() & Qt.WindowType.WindowStaysOnTopHint and dialog.isVisible()
        assert QGuiApplication.primaryScreen().availableGeometry().contains(dialog.pos())
        app.open_settings()  # a second click brings the same window back instead of opening another
        assert app._settings_dialog is dialog
        dialog.reject()

        app.panel.add_capture(make_capture())
        thumb = app.panel.composer.findChildren(CaptureThumb)[0]
        QTest.mouseClick(thumb, Qt.MouseButton.LeftButton)
        previews = [w for w in QApplication.topLevelWidgets() if isinstance(w, ImagePreview) and w.isVisible()]
        assert previews and previews[0].windowHandle().transientParent() is app.panel.windowHandle()
        previews[0].close()
    finally:
        app.pointer.shutdown()


def test_a_mac_opens_settings_at_permissions_once_and_restarts_sidelight_to_apply_them(qtbot, monkeypatch, tmp_path):
    from sidelight import app as app_module
    from sidelight.app import SidelightApp
    from sidelight.platform import capabilities
    from sidelight.platform.macos import permissions
    from sidelight.single_instance import PERMISSIONS
    from sidelight.ui import settings_dialog

    monkeypatch.setenv("SIDELIGHT_HOME", str(tmp_path))  # its own settings file: what it remembers between starts
    for module in (app_module, settings_dialog):
        monkeypatch.setattr(module, "BACKEND", "macos")
    lacking = capabilities.Capabilities(
        "macos", "macOS Accessibility", {"accessibility": False, "screen_recording": True}, "Sidelight"
    )
    monkeypatch.setattr(capabilities, "current", lambda: lacking)
    monkeypatch.setattr(permissions, "granted", lambda permission: False)
    monkeypatch.setattr(permissions, "microphone_state", lambda: "granted")
    monkeypatch.setattr(permissions, "holder", lambda: "Sidelight")
    monkeypatch.setattr(permissions, "relaunch_command", lambda pid: ["restart", str(pid)])
    spawned, quit_calls = [], []
    popen = app_module.subprocess.Popen  # what else runs meanwhile (Linux's ctypes runs ldconfig) still runs

    def spawn(command, **options):
        return spawned.append(command) if command[0] == "restart" else popen(command, **options)

    monkeypatch.setattr(app_module.subprocess, "Popen", spawn)
    monkeypatch.setattr(app_module, "leave_event_loop", lambda: quit_calls.append(True))

    def started() -> SidelightApp:
        settings = Settings.load()
        settings.panel.auto_hide = False
        app = SidelightApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=True)
        qtbot.addWidget(app.panel)
        app.start()
        return app

    app = started()  # the first start without them: Settings opens at Permissions
    dialog = app._settings_dialog
    assert dialog is not None and dialog.tabs.tabText(dialog.tabs.currentIndex()) == "Permissions"
    assert app.settings.permissions_asked
    dialog.reject()
    app.on_instance_message(PERMISSIONS)  # sidelight --permissions while it runs
    dialog = app._settings_dialog
    assert dialog.tabs.tabText(dialog.tabs.currentIndex()) == "Permissions"
    dialog.permissions_page.restart_button.click()  # saves, then starts again once this one has closed
    assert app._settings_dialog is None and spawned == [["restart", str(os.getpid())]] and quit_calls == [True]
    app.pointer.shutdown()

    again = started()  # the next start says what's missing, and nothing opens by itself
    assert again._settings_dialog is None
    again.pointer.shutdown()
