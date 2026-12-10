"""Choosing the microphone next to the mic button: device bookkeeping, the level monitor, the picker and its wiring."""

import sys
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QToolButton, QWidget

from sidelight.platform import DEFAULT_MIC
from sidelight.ui import composer as composer_module
from sidelight.ui.composer import Composer
from sidelight.ui.mic_picker import MicMonitor, MicPicker
from sidelight.ui.popup_list import GAP, SHADOW
from sidelight.voice import audio
from sidelight.voice.audio import Microphone, Recorder, refresh_devices

MICS = [Microphone("Mic A", "Mic A (USB headset)"), Microphone("Mic B", "Mic B")]


class FakeMic:
    def __init__(self, on_level, name, fail):
        self.on_level, self.name, self.fail = on_level, name, fail
        self.started = self.stopped = False

    def start(self):
        if self.fail:
            raise OSError("device busy")
        self.started = True

    def stop(self):
        self.stopped = True


@pytest.fixture
def make_monitor(qtbot):
    monitors = []

    def factory(mics=MICS, default="Mic A", fail=("Mic B",)):
        made: list[FakeMic] = []

        def recorder(on_level, name):
            made.append(FakeMic(on_level, name, name in fail))
            return made[-1]

        monitor = MicMonitor(lister=lambda: (list(mics), default), recorder_factory=recorder)
        monitors.append(monitor)
        return monitor, made

    yield factory
    for monitor in monitors:
        monitor.shutdown()


def mic(made, name):
    return next(m for m in made if m.name == name)


# ---- devices ------------------------------------------------------------------------------------------------------


class FakeStream:
    def __init__(self, fail=False, **kwargs):
        self.fail, self.kwargs = fail, kwargs
        self.closed = False

    def start(self):
        if self.fail:
            raise OSError("in use")

    def stop(self):
        pass

    def close(self):
        self.closed = True


def fake_sounddevice(calls, fail_start=False):
    devices = [
        {"name": "Mapper", "hostapi": 0, "max_input_channels": 2, "default_samplerate": 44100.0},
        {"name": "Mic A", "hostapi": 0, "max_input_channels": 1, "default_samplerate": 48000.0},
    ]

    def query_devices(index=None, kind=None):
        return devices if index is None else devices[index]

    streams = []

    def input_stream(**kwargs):
        streams.append(FakeStream(fail_start, **kwargs))
        return streams[-1]

    return SimpleNamespace(
        query_devices=query_devices,
        query_hostapis=lambda index=None: [{"name": "MME", "default_input_device": 1}][0 if index is not None else slice(None)],
        check_input_settings=lambda **kwargs: None,
        InputStream=input_stream,
        default=SimpleNamespace(device=[1, 3]),
        _terminate=lambda: calls.append("terminate"),
        _initialize=lambda: calls.append("initialize"),
        streams=streams,
    )


def test_device_list_is_only_reread_while_no_microphone_is_open(monkeypatch):
    calls: list[str] = []
    sd = fake_sounddevice(calls)
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    before = audio._open_streams
    levels: list[float] = []
    recorder = Recorder(levels.append, "Mic A", keep=False)
    recorder.start()
    assert audio._open_streams == before + 1 and recorder.device_name == "Mic A" and not recorder.missing
    assert not refresh_devices() and calls == []  # re-reading now would break the open recording
    recorder._callback(np.full((800, 1), 0.2, np.float32), 800, None, None)
    assert levels == [pytest.approx(0.2)]
    assert recorder.stop().size == 0  # keep=False: measured, never stored
    assert audio._open_streams == before and refresh_devices() and calls == ["terminate", "initialize"]


def test_a_stream_that_fails_to_start_is_closed_and_not_counted(monkeypatch):
    sd = fake_sounddevice([], fail_start=True)
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    before = audio._open_streams
    with pytest.raises(OSError):
        Recorder(lambda _level: None, "Mic A").start()
    assert audio._open_streams == before and sd.streams[-1].closed


# ---- the monitor ------------------------------------------------------------------------------------------------


def test_monitor_lists_measures_and_drops_stale_levels(make_monitor, qtbot):
    monitor, made = make_monitor()
    with qtbot.waitSignal(monitor.found, timeout=3000) as found:
        monitor.lookup()
    assert found.args == [MICS, "Mic A"]
    with qtbot.waitSignal(monitor.failed, timeout=3000) as failed:
        monitor.start(["Mic A", "Mic B"])
    assert failed.args == ["Mic B"]
    a = mic(made, "Mic A")
    with qtbot.waitSignal(monitor.level, timeout=3000) as level:
        a.on_level(0.12)
    assert level.args == ["Mic A", pytest.approx(1.0)]
    monitor.stop()
    qtbot.waitUntil(lambda: a.stopped, timeout=3000)
    with qtbot.assertNotEmitted(monitor.level, wait=200):
        a.on_level(0.12)  # a late level from a closed picker


# ---- the picker -------------------------------------------------------------------------------------------------


@pytest.fixture
def anchor(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    host.setGeometry(100, 480, 300, 40)
    button = QToolButton(host)
    button.setGeometry(40, 8, 16, 24)
    host.show()
    yield button  # (a generator keeps ``host`` alive: pytest-qt only holds a weak reference)


def open_picker(qtbot, monitor, anchor, current="Mic B") -> MicPicker:
    picker = MicPicker(current, monitor, anchor.window())
    picker.show_at(anchor)
    qtbot.waitUntil(lambda: bool(picker.rows), timeout=3000)
    return picker


def test_picker_shows_each_microphone_with_its_level(make_monitor, qtbot, anchor):
    monitor, made = make_monitor()
    picker = open_picker(qtbot, monitor, anchor)
    rows = picker.rows
    assert [(row.name, row.title, row.detail, row.listen) for row in rows] == [
        ("", DEFAULT_MIC, "Mic A (USB headset)", "Mic A"),
        ("Mic A", "Mic A (USB headset)", "", "Mic A"),
        ("Mic B", "Mic B", "", "Mic B"),
    ]
    assert [row.isChecked() for row in rows] == [False, False, True] and not picker.status.isVisible()
    qtbot.waitUntil(lambda: len(made) == 2 and rows[2].unavailable, timeout=3000)  # Mic B is busy
    mic(made, "Mic A").on_level(0.12)
    qtbot.waitUntil(lambda: rows[1].level > 0.9, timeout=3000)
    assert rows[0].level > 0.9 and rows[2].level == 0  # the default row follows the default microphone
    with qtbot.waitSignal(picker.chosen) as chosen:
        rows[1].click()
    assert chosen.args == ["Mic A"] and not picker.isVisible()
    qtbot.waitUntil(lambda: mic(made, "Mic A").stopped, timeout=3000)  # closing stops the measuring


def test_picker_keeps_a_missing_choice_and_handles_no_microphones(make_monitor, qtbot, anchor):
    monitor, _ = make_monitor()
    picker = open_picker(qtbot, monitor, anchor, current="Old mic")
    assert (picker.rows[-1].name, picker.rows[-1].listen) == ("Old mic", None)
    assert picker.rows[-1].isChecked() and "Not connected" in picker.rows[-1].detail
    picker.close()
    empty, made = make_monitor(mics=[], default="")
    picker = open_picker(qtbot, empty, anchor, current="")
    assert [row.name for row in picker.rows] == [""] and picker.rows[0].isChecked()
    assert picker.status.isVisibleTo(picker) and "No microphones found" in picker.status.text()
    qtbot.wait(100)
    assert made == []  # nothing to measure
    picker.close()


def test_picker_keyboard_and_settings_link(make_monitor, qtbot, anchor):
    monitor, _ = make_monitor()
    picker = open_picker(qtbot, monitor, anchor, current="")
    qtbot.keyClick(picker, composer_module.Qt.Key.Key_Down)
    assert picker.rows[1].hasFocus() or picker.focusWidget() is picker.rows[1]
    with qtbot.waitSignal(picker.chosen) as chosen:
        qtbot.keyClick(picker.rows[1], composer_module.Qt.Key.Key_Return)
    assert chosen.args == ["Mic A"]
    picker = open_picker(qtbot, monitor, anchor)
    with qtbot.waitSignal(picker.settings_requested):
        picker.footer.linkActivated.emit("settings")
    assert not picker.isVisible()
    picker = open_picker(qtbot, monitor, anchor)
    with qtbot.waitSignal(picker.closed):
        qtbot.keyClick(picker, composer_module.Qt.Key.Key_Escape)


def test_picker_opens_above_the_arrow_or_below_it_near_the_top(make_monitor, qtbot, anchor):
    monitor, _ = make_monitor()
    picker = open_picker(qtbot, monitor, anchor)
    top = anchor.mapToGlobal(QPoint(0, 0)).y()
    qtbot.wait(50)  # the list has settled
    assert picker.y() + picker.height() - SHADOW[3] == top - GAP  # the card's bottom, just above the arrow
    picker.close()
    anchor.window().move(100, 0)
    picker = open_picker(qtbot, monitor, anchor)
    bottom = anchor.mapToGlobal(QPoint(0, anchor.height())).y()
    qtbot.wait(50)
    assert picker.y() + SHADOW[1] == bottom + GAP  # no room above: just below it
    picker.close()


# ---- the composer and the app ------------------------------------------------------------------------------------


def test_composer_arrow_opens_the_picker_and_reports_the_choice(qtbot, monkeypatch, make_monitor):
    monitor, _ = make_monitor()
    monkeypatch.setattr(composer_module, "MicMonitor", lambda parent: monitor)
    composer = Composer()
    qtbot.addWidget(composer)
    composer.show()
    composer.set_microphone("Mic B")
    assert "Mic B" in composer.mic_button.toolTip() and "Mic B" in composer.mic_menu_button.toolTip()
    composer.mic_menu_button.click()
    picker = composer._mic_picker
    assert picker is not None and picker.isVisible() and picker.current == "Mic B"
    qtbot.wait(30)  # real clicks are never closer than one event loop pass
    composer.mic_menu_button.click()  # the arrow toggles it
    assert composer._mic_picker is None and not picker.isVisible()
    qtbot.wait(30)
    composer.mic_button.customContextMenuRequested.emit(QPoint(2, 2))  # right-click on the mic
    qtbot.waitUntil(lambda: composer._mic_picker is not None and bool(composer._mic_picker.rows), timeout=3000)
    with qtbot.waitSignal(composer.microphone_chosen) as chosen:
        composer._mic_picker.rows[0].click()
    assert chosen.args == [""] and composer.microphone == "" and DEFAULT_MIC in composer.mic_button.toolTip()
    composer.close_mic_picker()
    assert composer._mic_monitor is None


@pytest.fixture
def sidelight(qtbot):
    from sidelight.app import SidelightApp
    from sidelight.config import MemorySecretStore, Settings

    settings = Settings()
    settings.panel.auto_hide = False
    app = SidelightApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=False)
    qtbot.addWidget(app.panel)
    app.start()
    yield app
    if app._settings_dialog is not None:
        app._settings_dialog.reject()
    app.pointer.shutdown()


def test_choosing_a_microphone_is_saved_and_switches_a_running_dictation(sidelight, monkeypatch):
    sidelight._on_microphone_chosen("Mic B")
    assert sidelight.settings.voice.device == "Mic B" and "Dictation will use “Mic B”" in sidelight.panel.content.status.text()
    calls = []
    monkeypatch.setattr(sidelight.dictation, "state", "listening")
    monkeypatch.setattr(sidelight.dictation, "cancel", lambda: calls.append("cancel"))
    monkeypatch.setattr(sidelight.dictation, "start", lambda: calls.append("start"))
    sidelight._on_microphone_chosen("")
    assert calls == ["cancel", "start"] and sidelight.settings.voice.device == ""
    assert f"Listening on the {DEFAULT_MIC} microphone now" in sidelight.panel.content.status.text()
    sidelight.settings.voice.device = "Mic A"
    sidelight._apply_settings()
    assert sidelight.panel.composer.microphone == "Mic A"


def test_voice_settings_link_opens_the_voice_tab(sidelight, monkeypatch):
    monkeypatch.setattr("sidelight.ui.settings_dialog.microphones", lambda: MICS)
    monkeypatch.setattr("sidelight.ui.settings_dialog.default_microphone", lambda: "Mic A")
    sidelight.panel.composer.voice_settings_requested.emit()
    dialog = sidelight._settings_dialog
    assert dialog is not None and dialog.tabs.tabText(dialog.tabs.currentIndex()) == "Voice"
    dialog.show_tab("Model")
    sidelight.open_settings(tab="Voice")  # already open: just switches the tab
    assert sidelight._settings_dialog is dialog and dialog.tabs.tabText(dialog.tabs.currentIndex()) == "Voice"
