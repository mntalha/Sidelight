"""Placing the panel: left/right docking, dragging it to another edge or screen, the displays menu."""

import json
import os
import subprocess
import sys
import textwrap

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QGuiApplication, QMouseEvent
from PySide6.QtWidgets import QApplication, QMenu

from sidelight.config import MemorySecretStore, PanelSettings, Settings
from sidelight.ui.panel import SidelightPanel, screen_id, screen_label, screen_role
from sidelight.ui.settings_dialog import SettingsDialog


@pytest.fixture
def panel(qtbot):
    widget = SidelightPanel(PanelSettings(width=420, peek=20, margin=10, auto_hide=False))
    qtbot.addWidget(widget)
    widget.place_on_screen(QGuiApplication.primaryScreen())
    widget.show()
    return widget


def send_mouse(widget, kind: QEvent.Type, global_pos: QPoint, buttons=Qt.MouseButton.LeftButton) -> None:
    button = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseMove else Qt.MouseButton.LeftButton
    if kind == QEvent.Type.MouseButtonRelease:
        buttons = Qt.MouseButton.NoButton
    local = QPointF(widget.mapFromGlobal(global_pos))
    event = QMouseEvent(kind, local, QPointF(global_pos), button, buttons, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, event)


def drag(widget, start: QPoint, end: QPoint) -> None:
    send_mouse(widget, QEvent.Type.MouseButtonPress, start)
    middle = QPoint((start.x() + end.x()) // 2, (start.y() + end.y()) // 2)
    send_mouse(widget, QEvent.Type.MouseMove, middle)
    send_mouse(widget, QEvent.Type.MouseMove, end)
    send_mouse(widget, QEvent.Type.MouseButtonRelease, end)


def header_point(panel) -> QPoint:
    return panel.header.mapToGlobal(QPoint(8, panel.header.height() // 2))


def test_left_dock_geometry_and_content(panel, qtbot):
    avail = QGuiApplication.primaryScreen().availableGeometry()
    panel.dock(side="left")
    expanded = panel.geometry_for(1.0)
    assert expanded.left() == avail.left() + 10 and expanded.width() == 420
    assert panel.geometry_for(0.0).left() == avail.left() and panel.geometry_for(0.0).width() == 20
    panel.collapse()
    qtbot.waitUntil(lambda: panel.width() == 20, timeout=3000)
    assert panel.content.x() == 20 - panel.content.width()  # only the handle (now on the right) shows
    assert panel.handle.side == "left" and panel.handle.geometry().right() == panel.content.width() - 1
    panel.dock(side="right")
    panel.expand()
    qtbot.waitUntil(lambda: panel.width() == 420, timeout=3000)
    assert panel.content.x() == 0 and panel.handle.x() == 0
    assert not hasattr(panel.header, "collapse")  # the handle tucks the panel away; the header's ✕ quits


def test_drag_header_to_the_left_half_docks_left(panel, qtbot):
    screen = QGuiApplication.primaryScreen()
    target = QPoint(screen.geometry().left() + 50, screen.geometry().center().y())
    with qtbot.waitSignal(panel.placement_changed):
        drag(panel.header, header_point(panel), target)
    settings = panel.settings
    assert (settings.side, settings.follow_cursor_screen, settings.display) == ("left", False, screen_id(screen))
    assert panel.geometry().left() == screen.availableGeometry().left() + 10
    assert not panel.dragging and QApplication.overrideCursor() is None
    assert panel._preview is not None and not panel._preview.isVisible()


def test_tiny_moves_and_same_place_drops_change_nothing(panel, qtbot):
    start = header_point(panel)
    with qtbot.assertNotEmitted(panel.placement_changed):
        drag(panel.header, start, start + QPoint(2, 1))  # below the drag threshold
        drag(panel.header, start, start + QPoint(0, 60))  # still the right half of the same screen
    assert panel.settings.follow_cursor_screen and panel.side == "right"


def test_handle_click_still_toggles_but_drag_does_not(panel, qtbot):
    qtbot.mouseClick(panel.handle, Qt.MouseButton.LeftButton, pos=QPoint(10, 300))
    assert panel.is_collapsed
    qtbot.mouseClick(panel.handle, Qt.MouseButton.LeftButton, pos=QPoint(10, 300))
    assert not panel.is_collapsed
    screen = QGuiApplication.primaryScreen().geometry()
    start = panel.handle.mapToGlobal(QPoint(10, 300))
    with qtbot.waitSignal(panel.placement_changed):
        drag(panel.handle, start, QPoint(screen.left() + 30, start.y()))
    assert panel.side == "left" and not panel.is_collapsed


def test_escape_cancels_a_drag(panel, qtbot):
    start = header_point(panel)
    send_mouse(panel.header, QEvent.Type.MouseButtonPress, start)
    send_mouse(panel.header, QEvent.Type.MouseMove, start + QPoint(-200, 40))
    assert panel.dragging and panel._preview.isVisible()
    panel.cancel_drag()
    assert not panel.dragging and not panel._preview.isVisible() and QApplication.overrideCursor() is None
    with qtbot.assertNotEmitted(panel.placement_changed):
        send_mouse(panel.header, QEvent.Type.MouseButtonRelease, start + QPoint(-200, 40))


def test_destroying_the_dock_preview_keeps_screens_usable(qtbot):
    import gc

    import shiboken6

    from sidelight.ui.panel import DockPreview

    screen = QGuiApplication.primaryScreen()
    preview = DockPreview()
    preview.show_at(screen.availableGeometry().adjusted(0, 0, -100, -100), screen, "label")
    preview.close()
    del preview
    gc.collect()
    QApplication.processEvents()
    assert shiboken6.isValid(screen)  # QWidget/QWindow.screen() would have tied the wrapper to the preview


def test_display_menu_choices(panel, qtbot):
    menu = QMenu()
    panel.build_display_menu(menu)
    actions = {a.text(): a for a in menu.actions() if a.text()}
    screen = QGuiApplication.primaryScreen()
    assert actions["Follow the mouse"].isChecked() and actions["Right edge"].isChecked()
    assert screen_label(screen) in actions and not actions[screen_label(screen)].isChecked()
    assert not actions["Show Sidelight on"].isEnabled() and not actions["Tip: drag the header to move Sidelight"].isEnabled()
    with qtbot.waitSignal(panel.placement_changed):
        actions[screen_label(screen)].trigger()
    assert not panel.settings.follow_cursor_screen and panel.pinned_screen() is screen
    panel.build_display_menu(menu)
    actions = {a.text(): a for a in menu.actions() if a.text()}
    assert actions[screen_label(screen)].isChecked() and not actions["Follow the mouse"].isChecked()
    with qtbot.waitSignal(panel.placement_changed):
        actions["Left edge"].trigger()
    assert panel.side == "left"
    with qtbot.waitSignal(panel.placement_changed):
        actions["Follow the mouse"].trigger()
    assert panel.settings.follow_cursor_screen and panel.pinned_screen() is None


def test_pinned_screen_by_name(panel):
    panel.settings.follow_cursor_screen, panel.settings.display = False, "Not connected"
    assert panel.pinned_screen() is None
    panel.settings.display = screen_id(QGuiApplication.primaryScreen())
    assert panel.pinned_screen() is QGuiApplication.primaryScreen()
    assert screen_role(QGuiApplication.primaryScreen()) == "main"


def test_settings_dialog_screen_and_edge(qtbot):
    dialog = SettingsDialog(Settings(), MemorySecretStore())
    qtbot.addWidget(dialog)
    assert dialog.display_combo.currentData() == "" and dialog.side_combo.currentData() == "right"
    dialog.display_combo.setCurrentIndex(1)
    dialog.side_combo.setCurrentIndex(dialog.side_combo.findData("left"))
    dialog._on_save()
    panel = dialog.result_settings().panel
    assert not panel.follow_cursor_screen and panel.display == screen_id(QGuiApplication.primaryScreen())
    assert panel.side == "left"
    missing = Settings()
    missing.panel.follow_cursor_screen, missing.panel.display = False, "Old monitor"
    dialog = SettingsDialog(missing, MemorySecretStore())
    qtbot.addWidget(dialog)
    assert dialog.display_combo.currentText() == "Old monitor (not connected)"


@pytest.fixture
def sidelight(qtbot):
    from sidelight.app import SidelightApp

    settings = Settings()
    settings.panel.auto_hide = False
    app = SidelightApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=False)
    qtbot.addWidget(app.panel)
    app.start()
    yield app
    app.pointer.shutdown()


def test_hotkey_brings_the_panel_to_the_target_screen(sidelight, monkeypatch):
    calls = []
    monkeypatch.setattr(sidelight.panel, "expand", lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(sidelight.panel, "current_screen", lambda: None)  # pretend it sits on another monitor
    sidelight.toggle_panel()
    assert calls == [{"screen": QGuiApplication.primaryScreen()}]


def test_placement_change_is_saved_and_announced(sidelight):
    sidelight.panel.move_to_screen(QGuiApplication.primaryScreen(), "left")
    assert sidelight.settings.panel.side == "left" and not sidelight.settings.panel.follow_cursor_screen
    assert "stays on" in sidelight.panel.content.status.text() and "left edge" in sidelight.panel.content.status.text()
    assert sidelight._target_screen() is QGuiApplication.primaryScreen()


# ---- several monitors (offscreen platform with three virtual screens, in a separate process) --------------------

SCREENS = {
    "screens": [
        {"name": "Left", "x": -1280, "y": 0, "width": 1280, "height": 800, "logicalDpi": 96, "dpr": 1.0},
        {"name": "Right", "x": 1600, "y": 0, "width": 1200, "height": 750, "logicalDpi": 96, "dpr": 1.5},
        {"name": "Center", "x": 0, "y": 0, "width": 1600, "height": 900, "logicalDpi": 96, "dpr": 1.0},
    ]
}

MULTISCREEN = textwrap.dedent(
    """
    import json, sys
    import sidelight
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QGuiApplication, QMouseEvent
    from PySide6.QtWidgets import QApplication, QMenu
    from sidelight.config import PanelSettings
    from sidelight.ui.panel import SidelightPanel

    app = QApplication(sys.argv[:1])
    screens = {s.name(): s for s in QGuiApplication.screens()}
    panel = SidelightPanel(PanelSettings(width=420, peek=20, margin=10, auto_hide=False))
    panel.place_on_screen(screens["Center"])
    panel.show()
    out = {"primary": QGuiApplication.primaryScreen().name()}

    def send(kind, point):
        button = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseMove else Qt.MouseButton.LeftButton
        buttons = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else Qt.MouseButton.LeftButton
        local = QPointF(panel.header.mapFromGlobal(point))
        QApplication.sendEvent(panel.header, QMouseEvent(kind, local, QPointF(point), button, buttons,
                                                         Qt.KeyboardModifier.NoModifier))

    def drag_to(point):
        start = panel.header.mapToGlobal(QPoint(8, panel.header.height() // 2))
        send(QEvent.Type.MouseButtonPress, start)
        send(QEvent.Type.MouseMove, start + QPoint(-30, 30))
        send(QEvent.Type.MouseMove, point)
        preview = panel._preview.geometry().getRect()
        send(QEvent.Type.MouseButtonRelease, point)
        for _ in range(5):
            app.processEvents()
        return {"screen": panel.current_screen().name(), "side": panel.side, "preview": preview,
                "geometry": panel.geometry().getRect(), "display": panel.settings.display,
                "follow": panel.settings.follow_cursor_screen}

    out["to_laptop_right"] = drag_to(QPoint(2700, 400))
    out["to_left_left"] = drag_to(QPoint(-1200, 300))
    out["to_main_left"] = drag_to(QPoint(100, 500))
    menu = QMenu()
    panel.build_display_menu(menu)
    out["menu"] = [a.text() for a in menu.actions() if a.text()]
    panel.dock(screens["Right"], "right")
    panel.collapse()
    for _ in range(40):
        app.processEvents()
        if panel.progress == 0.0:
            break
    import time; time.sleep(0.4); app.processEvents()
    out["laptop_collapsed"] = panel.geometry().getRect()
    print(json.dumps(out))
    """
)


def test_drag_and_menu_across_three_monitors(tmp_path):
    (tmp_path / "screens.json").write_text(json.dumps(SCREENS), encoding="utf-8")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen:configfile=screens.json", SIDELIGHT_HOME=str(tmp_path / "home"))
    result = subprocess.run(
        [sys.executable, "-c", MULTISCREEN], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr[-2000:]
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out["primary"] == "Center"
    laptop = out["to_laptop_right"]
    assert (laptop["screen"], laptop["side"], laptop["display"], laptop["follow"]) == ("Right", "right", "Right", False)
    assert laptop["geometry"] == laptop["preview"]
    x, y, w, h = laptop["geometry"]  # the right monitor is 1200x750 logical at x=1600 (scaled 1.5x)
    assert (x + w, y, w, h) == (1600 + 1200 - 10, 10, 420, 750 - 20)
    left = out["to_left_left"]
    assert (left["screen"], left["side"]) == ("Left", "left") and left["geometry"] == [-1280 + 10, 10, 420, 800 - 20]
    main = out["to_main_left"]
    assert (main["screen"], main["side"]) == ("Center", "left") and main["geometry"][0] == 10
    assert out["menu"][:5] == [
        "Show Sidelight on",
        "Follow the mouse",
        "Left · left · 1280×800",
        "Center · main · 1600×900",
        "Right · right · 1200×750",
    ]
    assert out["laptop_collapsed"] == [1600 + 1200 - 20, 10, 20, 750 - 20]
