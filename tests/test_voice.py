"""Voice input: resampling, pause detection, the dictation controller and the composer's mic UI."""

import numpy as np
import pytest
from PySide6.QtGui import QTextCursor

from glanceai.config import VoiceSettings
from glanceai.ui.composer import PLACEHOLDER, Composer
from glanceai.voice import dictation as dictation_module
from glanceai.voice.audio import SAMPLE_RATE, SpeechGate, resample, rms
from glanceai.voice.dictation import IDLE, LISTENING, TRANSCRIBING, Dictation


def test_resample_and_rms():
    t = np.arange(48000) / 48000
    tone = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    out = resample(tone, 48000)
    assert out.dtype == np.float32 and abs(out.size - SAMPLE_RATE) <= 1
    assert abs(rms(out) - rms(tone)) < 0.02  # a 440 Hz tone survives the low-pass filter
    assert resample(tone[:100], SAMPLE_RATE).size == 100 and resample(np.zeros(0), 44100).size == 0
    assert rms(np.zeros(0)) == 0.0 and rms(np.full(10, 0.5)) == pytest.approx(0.5)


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
    def __init__(self, on_level, fail: bool = False) -> None:
        self.on_level = on_level
        self.fail = fail
        self.started = self.stopped = False

    def start(self) -> None:
        if self.fail:
            raise OSError("no microphone")
        self.started = True

    def stop(self) -> np.ndarray:
        self.stopped = True
        return np.full(SAMPLE_RATE, 0.1, dtype=np.float32)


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

    def factory(text="hello from the microphone", fail=False, settings=None, engine=True):
        settings = settings or VoiceSettings(pause_s=0.5)
        recorders = []

        def make_recorder(on_level):
            recorders.append(FakeRecorder(on_level, fail))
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


def test_composer_dictation_states_and_text_insertion(qtbot):
    composer = Composer()
    qtbot.addWidget(composer)
    composer.set_hotkeys({"dictate": "Ctrl+Alt+D", "point": "Ctrl+Alt+P"})
    assert "Ctrl+Alt+D" in composer.mic_button.toolTip() and not composer.level_meter.isVisibleTo(composer)
    composer.set_dictation_state(LISTENING)
    assert composer.input.placeholderText() == "Speak now…" and composer.level_meter.isVisibleTo(composer)
    assert composer.mic_button.property("glanceGlyph").startswith("mic_on|danger")
    composer.set_level(0.8)
    assert composer.level_meter.level == pytest.approx(0.8)
    composer.set_dictation_state(TRANSCRIBING)
    assert not composer.mic_button.isEnabled() and composer.hint.text() == "Transcribing…"
    composer.set_dictation_state(IDLE)
    assert composer.input.placeholderText() == PLACEHOLDER and composer.hint.text().startswith("Ctrl+Alt+P")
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

    from glanceai.voice import whisper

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
