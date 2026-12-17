"""Sidelight's windows and screen capture: people watching a screen share see what it shows on the screen, its own
screenshots never do."""

import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget

from sidelight.capture.screens import ScreenGeom
from sidelight.config import MemorySecretStore, Settings
from sidelight.geometry import Rect
from sidelight.platform import desktop
from sidelight.ui.capture_shield import _FADED, HIDE_DELAY_MS, CaptureShield, shield


@pytest.fixture
def excluded(monkeypatch):
    """What Windows was last told for each window: hidden from capture (True) or not."""
    state: dict[int, bool] = {}
    monkeypatch.setattr(desktop, "set_capture_excluded", lambda hwnd, on: state.__setitem__(hwnd, on) or True)
    monkeypatch.setattr(desktop, "CAPTURE_EXCLUSION_RELIABLE", True)  # as on Windows (a Mac has its own test)
    yield state
    shield.set_always_hidden(False)


def test_shown_windows_stay_in_captures_until_sidelight_takes_a_screenshot(qtbot, excluded):
    guard = CaptureShield()
    widget = QWidget()
    qtbot.addWidget(widget)
    widget.show()
    guard.track(widget)
    hwnd = int(widget.winId())
    assert excluded[hwnd] is False  # people watching a screen share see it
    restore, showing = guard.hide()
    assert showing and excluded[hwnd] is True
    inner, again = guard.hide()  # nested: already hidden, no second wait
    assert not again
    inner()
    assert excluded[hwnd] is True
    restore()
    restore()  # once only
    assert excluded[hwnd] is False
    guard.set_always_hidden(True)
    assert excluded[hwnd] is True
    restore, showing = guard.hide()
    assert not showing  # already out of every capture
    restore()
    assert excluded[hwnd] is True
    widget.hide()
    assert guard.hide()[1] is False  # nothing on the screen: nothing to wait for


def test_the_guide_and_the_note_show_in_screen_sharing(qtbot, excluded):
    from sidelight.ui.guide import Guide, ProgressNote

    screen = ScreenGeom(QGuiApplication.primaryScreen(), QRect(0, 0, 800, 600), Rect(0, 0, 800, 600), 1.0)
    guide = Guide(geoms=lambda: [screen])
    guide.show(Rect(300, 200, 120, 30), source=lambda: None, where="the Subject box")
    windows = [guide.bar, *guide.canvases.values()]
    assert guide.canvases and all(excluded[int(w.winId())] is False for w in windows)
    restore, showing = shield.hide()
    assert showing and all(excluded[int(w.winId())] is True for w in windows)
    restore()
    assert all(excluded[int(w.winId())] is False for w in windows)
    guide.close()
    note = ProgressNote(geoms=lambda: [screen])
    note.show_on(Rect(0, 0, 800, 600), "Looking at Notepad…")
    assert excluded[int(note.winId())] is False
    note.finish()


@pytest.fixture
def sidelight(qtbot):
    from sidelight.app import SidelightApp

    settings = Settings()
    settings.panel.auto_hide = False
    app = SidelightApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=False)
    qtbot.addWidget(app.panel)
    app.start()
    yield app
    app.note.finish()
    app.pointer.shutdown()


def test_sidelight_hides_itself_only_while_it_takes_a_screenshot(excluded, sidelight, qtbot):
    sidelight.note.show_on(None, "Looking at Notepad…")
    note, panel = int(sidelight.note.winId()), int(sidelight.panel.winId())
    assert excluded[note] is False and excluded[panel] is False
    grabs = []
    sidelight._without_sidelight_in_capture(lambda: grabs.append((excluded[note], excluded[panel])))
    assert grabs == []  # first Windows drops them from captures
    qtbot.waitUntil(lambda: bool(grabs), timeout=HIDE_DELAY_MS * 20)
    assert grabs == [(True, True)]
    assert excluded[note] is False and excluded[panel] is False  # in the screen share again

    sidelight.settings.capture.exclude_panel_from_capture = True  # "Hide Sidelight from ... screen sharing"
    sidelight._apply_settings()
    assert excluded[note] is True and excluded[panel] is True
    sidelight._without_sidelight_in_capture(lambda: grabs.append((excluded[note], excluded[panel])))
    assert grabs[-1] == (True, True) and len(grabs) == 2  # already hidden: no wait
    assert excluded[note] is True


def test_on_a_mac_sidelight_also_fades_out_while_it_takes_its_own_screenshot(excluded, sidelight, qtbot, monkeypatch):
    monkeypatch.setattr(desktop, "CAPTURE_EXCLUSION_RELIABLE", False)  # macOS 15: ScreenCaptureKit sees through it
    faded = []
    monkeypatch.setattr(type(sidelight.panel), "setWindowOpacity", lambda self, value: faded.append(value))
    sidelight.settings.capture.exclude_panel_from_capture = True  # hidden from screen sharing all the time
    sidelight._apply_settings()
    sidelight.note.show_on(None, "Looking at Notepad…")
    note, panel = int(sidelight.note.winId()), int(sidelight.panel.winId())
    grabs = []
    faded.clear()
    sidelight._without_sidelight_in_capture(lambda: grabs.append((sidelight.note.property(_FADED), list(faded))))
    qtbot.waitUntil(lambda: bool(grabs), timeout=HIDE_DELAY_MS * 20)
    (note_faded, panel_faded), = grabs
    assert note_faded is not None and sidelight.note.property(_FADED) is None  # invisible just for the screenshot
    assert panel_faded == [0.0] and len(faded) == 2  # the panel too, and back
    assert excluded[panel] is True and excluded[note] is True  # still out of screen sharing, as the setting says
