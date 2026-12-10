"""Dictation: listen on the microphone, stop after a pause, transcribe, hand the text to the composer."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PySide6.QtCore import QObject, Qt, QTimer, Signal

from sidelight.platform import DEFAULT_MIC, MIC_PRIVACY, capabilities
from sidelight.voice.audio import BLOCK_SECONDS, Recorder, SpeechGate, is_silent, meter_level
from sidelight.voice.whisper import WhisperTranscriber, available, is_cached

log = logging.getLogger(__name__)

IDLE, LISTENING, TRANSCRIBING = "idle", "listening", "transcribing"
DEAD_MIC_S = 1.0  # listening this long without a single block of audio: the microphone isn't delivering any


class Dictation(QObject):
    state_changed = Signal(str)  # idle | listening | transcribing
    level = Signal(float)  # 0..1, for the level meter
    text_ready = Signal(str)
    failed = Signal(str)
    note = Signal(str)  # progress information ("Loading the speech model…")

    _block = Signal(float)
    _done = Signal(int, str, str)  # generation, text, error

    def __init__(
        self,
        settings: Callable,
        *,
        recorder_factory: Callable[[Callable[[float], None]], object] | None = None,
        transcriber: WhisperTranscriber | None = None,
        engine_available: Callable[[], bool] = available,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings  # callable -> VoiceSettings
        self._recorder_factory = recorder_factory or (lambda on_level: Recorder(on_level, self._settings().device))
        self._transcriber = transcriber or WhisperTranscriber()
        self._engine_available = engine_available
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sidelight-whisper")
        self._recorder = None
        self._gate: SpeechGate | None = None
        self._generation = 0
        self.state = IDLE
        self.elapsed = 0.0
        self._started_at = 0.0
        self.microphone = ""  # the microphone in use (for messages)
        queued = Qt.ConnectionType.QueuedConnection
        self._block.connect(self._on_block, queued)
        self._done.connect(self._on_done, queued)

    def toggle(self) -> None:
        if self.state == IDLE:
            self.start()
        elif self.state == LISTENING:
            self.stop()

    def start(self) -> None:
        if self.state != IDLE:
            return
        if not self._engine_available():
            self.failed.emit("Voice input needs the faster-whisper and sounddevice packages (pip install -e .).")
            return
        problem = capabilities.microphone_problem()
        if problem:
            self.failed.emit(problem)
            return
        settings = self._settings()
        recorder = self._recorder_factory(self._block.emit)
        try:
            recorder.start()
        except Exception as exc:  # noqa: BLE001 - no microphone, device busy, privacy setting...
            log.warning("Could not open the microphone: %s", exc)
            self.failed.emit(
                f"Couldn't open the microphone ({exc}). Check {MIC_PRIVACY}."
            )
            return
        self._recorder = recorder
        self._gate = SpeechGate(pause_s=settings.pause_s, max_s=float(settings.max_seconds))
        self.elapsed = 0.0
        self._started_at = time.monotonic()
        self.microphone = getattr(recorder, "device_name", "") or ""
        self._set_state(LISTENING)
        missing = getattr(recorder, "missing", "")
        if missing:
            using = f"“{self.microphone}”" if self.microphone else f"the {DEFAULT_MIC} microphone"
            self.note.emit(f"“{missing}” isn't connected, so Sidelight is listening on {using}.")
        self._worker.submit(self._preload, settings.model)

    def stop(self) -> None:
        """Stop listening and transcribe what was said."""
        if self.state != LISTENING:
            return
        audio = self._stop_recorder()
        listened = time.monotonic() - self._started_at
        # Nothing came in at all, or nothing louder than a dead microphone's hiss: say so instead of running
        # Whisper on silence.
        if is_silent(audio) or (audio.size == 0 and listened >= DEAD_MIC_S):
            self._set_state(IDLE)
            mic = f"“{self.microphone}”" if self.microphone else "the microphone"
            self.failed.emit(
                f"Sidelight only heard silence from {mic}. Check that it's switched on and not muted, "
                "or pick another microphone with the arrow next to the mic button."
            )
            return
        self._set_state(TRANSCRIBING)
        settings = self._settings()
        generation = self._generation
        self._worker.submit(self._transcribe, generation, audio, settings.model, settings.language)

    def cancel(self) -> None:
        self._generation += 1
        if self.state == LISTENING:
            self._stop_recorder()
        if self.state != IDLE:
            self._set_state(IDLE)

    def shutdown(self) -> None:
        self.cancel()
        self._worker.shutdown(wait=False, cancel_futures=True)

    # ---- internals --------------------------------------------------------------------------------------------

    def _set_state(self, state: str) -> None:
        self.state = state
        self.state_changed.emit(state)

    def _stop_recorder(self) -> np.ndarray:
        recorder, self._recorder = self._recorder, None
        if recorder is None:
            return np.zeros(0, dtype=np.float32)
        try:
            return recorder.stop()
        except Exception as exc:  # noqa: BLE001
            log.warning("Stopping the microphone failed: %s", exc)
            return np.zeros(0, dtype=np.float32)

    def _on_block(self, level: float) -> None:
        if self.state != LISTENING or self._gate is None:
            return
        self.elapsed += BLOCK_SECONDS
        self.level.emit(meter_level(level))
        decision = self._gate.push(level)
        if decision == "limit" or (decision and self._settings().auto_stop):
            QTimer.singleShot(0, self.stop)

    def _preload(self, model: str) -> None:
        """Runs on the worker thread: importing faster-whisper and loading the model take seconds."""
        try:
            if not is_cached(model):
                self.note.emit(f"Downloading the {model} speech model (first use only)…")
            self._transcriber.load(model)
        except Exception as exc:  # noqa: BLE001 - reported when transcribing
            log.warning("Could not load the speech model: %s", exc)

    def _transcribe(self, generation: int, audio: np.ndarray, model: str, language: str) -> None:
        try:
            text = self._transcriber.transcribe(audio, model, language)
        except Exception as exc:  # noqa: BLE001
            log.exception("Transcription failed")
            self._done.emit(generation, "", str(exc) or exc.__class__.__name__)
            return
        self._done.emit(generation, text, "")

    def _on_done(self, generation: int, text: str, error: str) -> None:
        if generation != self._generation:
            return
        self._set_state(IDLE)
        if error:
            self.failed.emit(f"Couldn't transcribe: {error}")
        elif not text.strip():
            self.failed.emit("Didn't catch that. Click the mic and try again, a little closer to the microphone.")
        else:
            self.text_ready.emit(text.strip())
