"""Microphone capture and pause detection."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000  # what Whisper expects
BLOCK_SECONDS = 0.05


def rms(block: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(block, dtype=np.float64)))) if block.size else 0.0


def resample(audio: np.ndarray, source_rate: int, target_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Resample mono float audio (low-pass filtered when downsampling)."""
    audio = np.asarray(audio, dtype=np.float32)
    if source_rate == target_rate or audio.size == 0:
        return audio
    if source_rate > target_rate:
        cutoff = 0.5 * target_rate / source_rate * 0.9  # in cycles/sample of the source rate
        taps = np.arange(63) - 31
        kernel = 2 * cutoff * np.sinc(2 * cutoff * taps) * np.hamming(taps.size)
        audio = np.convolve(audio, kernel / kernel.sum(), mode="same").astype(np.float32)
    duration = audio.size / source_rate
    new_times = np.arange(int(duration * target_rate)) / target_rate
    old_times = np.arange(audio.size) / source_rate
    return np.interp(new_times, old_times, audio).astype(np.float32)


class SpeechGate:
    """Decides when to stop listening: after a pause that follows speech, after a long silence, or at a time limit.

    Levels are per-block RMS values. The first ``calibration_s`` measure the room's background level, and the
    speech threshold follows that noise floor, so a noisy room isn't mistaken for someone talking.
    """

    def __init__(
        self,
        *,
        block_s: float = BLOCK_SECONDS,
        pause_s: float = 1.6,
        no_speech_s: float = 12.0,
        max_s: float = 120.0,
        min_threshold: float = 0.006,
        noise_ratio: float = 3.5,
        calibration_s: float = 0.4,
    ) -> None:
        self.block_s = block_s
        self.pause_s = pause_s
        self.no_speech_s = no_speech_s
        self.max_s = max_s
        self.min_threshold = min_threshold
        self.noise_ratio = noise_ratio
        self.calibration_s = calibration_s
        self.elapsed = 0.0
        self.heard_speech = False
        self.noise: float | None = None
        self._calibration: list[float] = []
        self._loud_s = 0.0
        self._quiet_s = 0.0

    @property
    def threshold(self) -> float:
        return max(self.min_threshold, (self.noise or 0.0) * self.noise_ratio)

    def push(self, level: float) -> str | None:
        """Feed one block's level; returns "pause", "no_speech" or "limit" when listening should stop."""
        self.elapsed += self.block_s
        if self.elapsed <= self.calibration_s + 1e-9:
            self._calibration.append(level)
            self.noise = min(self._calibration)  # the quietest moment: robust if speech starts right away
            return None
        threshold = self.threshold
        if level >= threshold:
            self._loud_s += self.block_s
            self._quiet_s = 0.0
            if self._loud_s >= 0.15:
                self.heard_speech = True
        else:
            self._loud_s = 0.0
            self.noise = level if self.noise is None else 0.9 * self.noise + 0.1 * level
            if self.heard_speech and level < threshold * 0.7:
                self._quiet_s += self.block_s
        if self.elapsed >= self.max_s:
            return "limit"
        if self.heard_speech and self._quiet_s >= self.pause_s:
            return "pause"
        if not self.heard_speech and self.elapsed >= self.no_speech_s:
            return "no_speech"
        return None


class Recorder:
    """Records mono audio from the default microphone on PortAudio's callback thread."""

    def __init__(self, on_level: Callable[[float], None], device: int | str | None = None) -> None:
        self._on_level = on_level
        self._device = device
        self._stream = None
        self._chunks: list[np.ndarray] = []
        self._lock = threading.Lock()
        self.rate = SAMPLE_RATE

    def start(self) -> None:
        import sounddevice as sd

        rate = SAMPLE_RATE
        try:
            sd.check_input_settings(device=self._device, samplerate=rate, channels=1, dtype="float32")
        except Exception:  # noqa: BLE001 - fall back to the device's own rate and resample afterwards
            rate = int(sd.query_devices(self._device, "input")["default_samplerate"])
        self.rate = rate
        self._chunks = []
        self._stream = sd.InputStream(
            device=self._device,
            samplerate=rate,
            channels=1,
            dtype="float32",
            blocksize=int(rate * BLOCK_SECONDS),
            callback=self._callback,
        )
        self._stream.start()

    def _callback(self, data, _frames, _time, status) -> None:
        if status:
            log.debug("audio input status: %s", status)
        block = data[:, 0].copy()
        with self._lock:
            self._chunks.append(block)
        self._on_level(rms(block))

    def stop(self) -> np.ndarray:
        """Stop recording; returns 16 kHz mono float32 audio."""
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
        with self._lock:
            chunks, self._chunks = self._chunks, []
        audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        return resample(audio, self.rate, SAMPLE_RATE)
