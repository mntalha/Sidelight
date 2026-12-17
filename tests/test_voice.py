"""Voice input: resampling, pause detection, the dictation controller and the composer's mic UI."""

import numpy as np
import pytest
from PySide6.QtGui import QTextCursor

from sidelight.config import VoiceSettings
from sidelight.platform import DEFAULT_MIC
from sidelight.platform.hotkeys import hotkey_label
from sidelight.ui.composer import PLACEHOLDER, Composer
from sidelight.voice import dictation as dictation_module
from sidelight.voice import whisper
from sidelight.voice.audio import (
    SAMPLE_RATE,
    Microphone,
    SpeechGate,
    is_silent,
    list_microphones,
    loudest_block,
    meter_level,
    resample,
    rms,
)
from sidelight.voice.dictation import IDLE, LISTENING, TRANSCRIBING, Dictation


def test_resample_and_rms():
    t = np.arange(48000) / 48000
    tone = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    out = resample(tone, 48000)
    assert out.dtype == np.float32 and abs(out.size - SAMPLE_RATE) <= 1
    assert abs(rms(out) - rms(tone)) < 0.02  # a 440 Hz tone survives the low-pass filter
    assert resample(tone[:100], SAMPLE_RATE).size == 100 and resample(np.zeros(0), 44100).size == 0
    assert rms(np.zeros(0)) == 0.0 and rms(np.full(10, 0.5)) == pytest.approx(0.5)


def test_speech_models_are_downloaded_at_a_pinned_commit(monkeypatch):
    utils = pytest.importorskip("faster_whisper.utils")
    assert set(whisper.REVISIONS) == set(whisper.MODELS)
    assert all(len(sha) == 40 and int(sha, 16) >= 0 for sha in whisper.REVISIONS.values())
    calls = []
    monkeypatch.setattr(utils, "download_model", lambda name, **kwargs: calls.append((name, kwargs)) or "C:/models/x")
    assert whisper.model_files("small") == "C:/models/x"
    assert calls == [("small", {"local_files_only": False, "revision": whisper.REVISIONS["small"]})]
    assert whisper.is_cached("base") and calls[-1][1] == {"local_files_only": True, "revision": whisper.REVISIONS["base"]}
    with pytest.raises(ValueError, match="Unknown speech model"):
        whisper.model_files("large-v2")  # not pinned: never fetched from whatever the repository holds now
    assert not whisper.is_cached("large-v2")


def feed(gate: SpeechGate, level: float, seconds: float):
    decision = None
    for _ in range(round(seconds / gate.block_s)):
        decision = gate.push(level) or decision
        if decision:
            break
    return decision


def test_gate_stops_after_a_pause_that_follows_speech():
    gate = SpeechGate(block_s=0.05, pause_s=1.0)
    assert feed(gate, 0.001, 1.0) is None  # background noise only
    assert feed(gate, 0.08, 1.5) is None and gate.heard_speech
    assert feed(gate, 0.001, 0.9) is None
    assert feed(gate, 0.001, 0.2) == "pause"


def test_gate_gives_up_without_speech_and_has_a_limit():
    assert feed(SpeechGate(block_s=0.05, no_speech_s=2.0), 0.001, 2.5) == "no_speech"
    assert feed(SpeechGate(block_s=0.05), 0.001, 11.0) is None  # people get 12 s to start talking
    limited = SpeechGate(block_s=0.05, max_s=1.0)
    assert feed(limited, 0.2, 2.0) == "limit"


def test_gate_adapts_to_background_noise():
    gate = SpeechGate(block_s=0.05)
    feed(gate, 0.02, 1.0)  # noisy room from the start: 0.02 is the new normal, not speech
    assert gate.threshold > 0.05 and not gate.heard_speech
    assert feed(gate, 0.15, 1.0) is None and gate.heard_speech  # someone talking over the noise
    assert feed(gate, 0.02, 2.0) == "pause"


def test_gate_calibrates_even_when_speech_starts_at_once():
    gate = SpeechGate(block_s=0.05, pause_s=1.0)
    feed(gate, 0.001, 0.1)  # a quiet moment within the first 0.4 s is enough
    assert feed(gate, 0.1, 1.0) is None and gate.heard_speech
    assert feed(gate, 0.001, 1.5) == "pause"


class FakeRecorder:
    def __init__(self, on_level, fail: bool = False, silent: bool = False, missing: str = "") -> None:
        self.on_level = on_level
        self.fail = fail
        self.silent = silent
        self.missing = missing
        self.device_name = "Microphone (2- ME6S)"
        self.started = self.stopped = False

    def start(self) -> None:
        if self.fail:
            raise OSError("no microphone")
        self.started = True

    def stop(self) -> np.ndarray:
        self.stopped = True
        return np.zeros(SAMPLE_RATE, dtype=np.float32) if self.silent else np.full(SAMPLE_RATE, 0.1, dtype=np.float32)


class FakeTranscriber:
    def __init__(self, text: str = "hello from the microphone") -> None:
        self.text = text
        self.loaded: list[str] = []
        self.calls: list[tuple[int, str, str]] = []

    def load(self, model: str) -> None:
        self.loaded.append(model)

    def transcribe(self, audio: np.ndarray, model: str, language: str = "") -> str:
        self.calls.append((audio.size, model, language))
        return self.text


@pytest.fixture
def make_dictation(qtbot, monkeypatch):
    monkeypatch.setattr(dictation_module, "is_cached", lambda model: True)
    created = []

    def factory(text="hello from the microphone", fail=False, settings=None, engine=True, silent=False, missing=""):
        settings = settings or VoiceSettings(pause_s=0.5)
        recorders = []

        def make_recorder(on_level):
            recorders.append(FakeRecorder(on_level, fail, silent, missing))
            return recorders[-1]

        transcriber = FakeTranscriber(text)
        dictation = Dictation(
            lambda: settings,
            recorder_factory=make_recorder,
            transcriber=transcriber,
            engine_available=lambda: engine,
        )
        created.append(dictation)
        return dictation, recorders, transcriber

    yield factory
    for dictation in created:
        dictation.shutdown()


def test_dictation_stops_on_a_pause_and_transcribes(make_dictation, qtbot):
    dictation, recorders, transcriber = make_dictation()
    states = []
    dictation.state_changed.connect(states.append)
    dictation.start()
    assert dictation.state == LISTENING and recorders[0].started
    with qtbot.waitSignal(dictation.text_ready, timeout=5000) as blocker:
        for level in [0.001] * 10 + [0.1] * 10 + [0.001] * 20:
            recorders[0].on_level(level)
    assert blocker.args == ["hello from the microphone"]
    assert states == [LISTENING, TRANSCRIBING, IDLE] and recorders[0].stopped
    assert transcriber.calls == [(SAMPLE_RATE, "small", "")] and "small" in transcriber.loaded


def test_dictation_manual_stop_cancel_and_toggle(make_dictation, qtbot):
    dictation, recorders, _ = make_dictation(settings=VoiceSettings(auto_stop=False, language="tr"))
    dictation.toggle()
    with qtbot.waitSignal(dictation.text_ready, timeout=5000):
        dictation.toggle()  # second press stops listening
    second, recorders2, transcriber = make_dictation()
    second.start()
    second.cancel()
    assert second.state == IDLE and recorders2[0].stopped
    with qtbot.assertNotEmitted(second.text_ready, wait=300):
        pass


def test_dictation_reports_problems(make_dictation, qtbot):
    broken, _, _ = make_dictation(fail=True)
    with qtbot.waitSignal(broken.failed) as blocker:
        broken.start()
    assert "microphone" in blocker.args[0] and broken.state == IDLE
    missing, _, _ = make_dictation(engine=False)
    with qtbot.waitSignal(missing.failed) as blocker:
        missing.start()
    assert "faster-whisper" in blocker.args[0]
    silent, recorders, _ = make_dictation(text="")
    silent.start()
    with qtbot.waitSignal(silent.failed, timeout=5000) as blocker:
        silent.stop()
    assert "Didn't catch that" in blocker.args[0] and silent.state == IDLE


def test_a_silent_microphone_is_reported_by_name(make_dictation, qtbot):
    dictation, _, transcriber = make_dictation(silent=True)
    dictation.start()
    with qtbot.waitSignal(dictation.failed, timeout=3000) as blocker:
        dictation.stop()
    message = blocker.args[0]
    assert "only heard silence from “Microphone (2- ME6S)”" in message and "arrow next to the mic button" in message
    assert transcriber.calls == [] and dictation.state == IDLE  # Whisper never runs on silence


def test_a_missing_microphone_falls_back_with_a_note(make_dictation, qtbot):
    dictation, _, _ = make_dictation(missing="Old USB mic")
    with qtbot.waitSignal(dictation.note, timeout=3000) as blocker:
        dictation.start()
    assert "“Old USB mic” isn't connected" in blocker.args[0] and "“Microphone (2- ME6S)”" in blocker.args[0]
    dictation.cancel()


def test_microphones_come_from_mme_with_their_full_names():
    apis = [{"name": "MME"}, {"name": "Windows WASAPI"}]
    devices = [
        {"name": "Microsoft Ses Eşleyicisi - Giriş", "hostapi": 0, "max_input_channels": 2},  # the mapper, localised
        {"name": "Microphone (2- ME6S)", "hostapi": 0, "max_input_channels": 1},
        {"name": "Microphone (HD Webcam eMeet C96", "hostapi": 0, "max_input_channels": 1},
        {"name": "Microphone (HD Webcam eMeet C96", "hostapi": 0, "max_input_channels": 1},
        {"name": "Speakers (Realtek)", "hostapi": 0, "max_input_channels": 0},
        {"name": "Microphone (HD Webcam eMeet C960)", "hostapi": 1, "max_input_channels": 1},
    ]
    assert [(mic.name, mic.label) for mic in list_microphones(devices, apis)] == [
        ("Microphone (2- ME6S)", "Microphone (2- ME6S)"),
        ("Microphone (HD Webcam eMeet C96", "Microphone (HD Webcam eMeet C960)"),
    ]
    assert list_microphones([], apis) == []


def test_silence_and_meter_levels():
    assert is_silent(np.zeros(SAMPLE_RATE, np.float32)) and is_silent(np.full(SAMPLE_RATE, 0.001, np.float32))
    clicks = np.zeros(SAMPLE_RATE, np.float32)
    clicks[::4000] = 0.05  # a dead microphone's clicks: loud samples, but no loud stretch
    assert is_silent(clicks)
    assert not is_silent(np.full(SAMPLE_RATE, 0.1, np.float32))
    speech = np.zeros(SAMPLE_RATE, np.float32)
    speech[8000:8800] = 0.03 * np.sin(np.arange(800) / 3)  # 50 ms of quiet speech is enough
    assert not is_silent(speech)
    assert not is_silent(np.zeros(100, np.float32))  # too short to judge
    assert loudest_block(np.full(SAMPLE_RATE, 0.2, np.float32)) == pytest.approx(0.2, rel=1e-6)
    assert meter_level(0) == 0 and meter_level(0.12) == 1.0 and meter_level(1.0) == 1.0 and 0 < meter_level(0.01) < 0.5


def test_a_microphone_that_delivers_nothing_is_reported(make_dictation, qtbot, monkeypatch):
    dictation, recorders, transcriber = make_dictation()
    dictation.start()
    recorders[0].silent = None  # no audio at all, e.g. a webcam microphone another app holds
    monkeypatch.setattr(recorders[0], "stop", lambda: np.zeros(0, np.float32))
    dictation._started_at -= 2.0  # listened for a while
    with qtbot.waitSignal(dictation.failed, timeout=3000) as blocker:
        dictation.stop()
    assert "only heard silence" in blocker.args[0] and transcriber.calls == []


def test_settings_pick_and_test_a_microphone(qtbot, monkeypatch):
    from sidelight.config import MemorySecretStore, Settings
    from sidelight.ui import settings_dialog as module

    mics = [Microphone("Mic A", "Mic A (full name)"), Microphone("Mic B", "Mic B")]
    monkeypatch.setattr(module, "microphones", lambda: mics)
    monkeypatch.setattr(module, "default_microphone", lambda: "Mic A")
    events = []

    class FakeTestRecorder:
        def __init__(self, on_level, device, keep=True):
            self.on_level, self.device = on_level, device
            assert keep is False  # the test only measures; no audio is kept

        def start(self):
            events.append(("start", self.device))
            self.on_level(0.12)

        def stop(self):
            events.append(("stop", self.device))

    monkeypatch.setattr(module, "Recorder", FakeTestRecorder)
    settings = Settings()
    settings.voice.device = "Gone mic"
    dialog = module.SettingsDialog(settings, MemorySecretStore())
    qtbot.addWidget(dialog)
    combo = dialog.mic_combo
    assert [combo.itemText(i) for i in range(combo.count())] == [
        f"{DEFAULT_MIC} (Mic A)", "Mic A (full name)", "Mic B", "Gone mic (not connected)"
    ]
    assert combo.currentData() == "Gone mic"
    combo.setCurrentIndex(2)
    dialog.mic_test_button.setChecked(True)
    qtbot.waitUntil(lambda: dialog.mic_meter.level > 0.9, timeout=3000)
    combo.setCurrentIndex(0)  # switching while testing listens on the new one
    assert events == [("start", "Mic B"), ("stop", "Mic B"), ("start", "")]
    dialog._on_save()
    assert ("stop", "") in events and not dialog.mic_test_button.isChecked()  # closing stops the test
    assert dialog.result_settings().voice.device == ""


def test_composer_dictation_states_and_text_insertion(qtbot):
    composer = Composer()
    qtbot.addWidget(composer)
    composer.set_hotkeys({"dictate": "Ctrl+Alt+D", "point": "Ctrl+Alt+P"})
    assert hotkey_label("Ctrl+Alt+D") in composer.mic_button.toolTip() and not composer.level_meter.isVisibleTo(composer)
    composer.set_dictation_state(LISTENING)
    assert composer.input.placeholderText() == "Speak now…" and composer.level_meter.isVisibleTo(composer)
    assert composer.mic_button.property("sidelightGlyph").startswith("mic_on|danger")
    composer.set_level(0.8)
    assert composer.level_meter.level == pytest.approx(0.8)
    composer.set_dictation_state(TRANSCRIBING)
    assert not composer.mic_button.isEnabled() and composer.hint.text() == "Transcribing…"
    composer.set_dictation_state(IDLE)
    assert composer.input.placeholderText() == PLACEHOLDER and composer.hint.text().startswith(hotkey_label("Ctrl+Alt+P"))
    composer.input.setPlainText("Explain")
    composer.input.moveCursor(composer.input.textCursor().MoveOperation.End)
    composer.insert_text("this error please")
    assert composer.input.toPlainText() == "Explain this error please"
    composer.input.moveCursor(composer.input.textCursor().MoveOperation.Start)
    composer.insert_text("Please")
    assert composer.input.toPlainText() == "Please Explain this error please"  # spaced on both sides
    composer.input.clear()
    composer.insert_text("Hello")
    assert composer.input.toPlainText() == "Hello"
    composer.input.clear()
    composer.restore("Restored draft", [])
    composer.insert_text("and more")
    assert composer.input.toPlainText() == "Restored draft and more"  # restored text leaves the cursor at the end


def test_insert_text_next_to_emoji_and_over_a_selection(qtbot):
    composer = Composer()
    qtbot.addWidget(composer)
    composer.input.setPlainText("ok \U0001F600")
    composer.input.moveCursor(QTextCursor.MoveOperation.End)
    composer.insert_text("dictated words")  # Qt counts the emoji as two positions
    assert composer.input.toPlainText() == "ok \U0001F600 dictated words"
    composer.input.setPlainText("\U0001F600end")
    cursor = composer.input.textCursor()
    cursor.setPosition(2)  # right after the emoji
    composer.input.setTextCursor(cursor)
    composer.insert_text("middle")
    assert composer.input.toPlainText() == "\U0001F600 middle end"
    composer.input.setPlainText("replace THIS please")
    cursor = composer.input.textCursor()
    cursor.setPosition(8)
    cursor.setPosition(12, QTextCursor.MoveMode.KeepAnchor)
    composer.input.setTextCursor(cursor)
    composer.insert_text("that")
    assert composer.input.toPlainText() == "replace that please"


def test_engine_check_does_not_import_the_engine(monkeypatch):
    import builtins
    import sys

    from sidelight.voice import whisper

    imported = []
    real_import = builtins.__import__

    def tracking_import(name, *args, **kwargs):
        imported.append(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "faster_whisper", raising=False)
    monkeypatch.setattr(builtins, "__import__", tracking_import)
    whisper.available()
    assert not any(name.startswith(("faster_whisper", "ctranslate2")) for name in imported)


def test_model_download_note_comes_from_the_worker(make_dictation, qtbot, monkeypatch):
    monkeypatch.setattr(dictation_module, "is_cached", lambda model: False)
    dictation, _, transcriber = make_dictation()
    with qtbot.waitSignal(dictation.note, timeout=3000) as blocker:
        dictation.start()
    assert "Downloading the small speech model" in blocker.args[0] and dictation.state == LISTENING
    qtbot.waitUntil(lambda: transcriber.loaded == ["small"], timeout=3000)
    dictation.cancel()
