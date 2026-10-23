"""Microphone capture, the list of microphones, and pause detection."""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000  # what Whisper expects
BLOCK_SECONDS = 0.05
SILENT_LEVEL = 0.005  # a recording whose loudest 50 ms never gets above this (about -46 dBFS) heard nobody


def rms(block: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(block, dtype=np.float64)))) if block.size else 0.0


def meter_level(level: float) -> float:
    """A block's RMS as 0..1 for a level meter: speech fills it, room noise barely moves it."""
    return min(1.0, (max(float(level), 0.0) / 0.12) ** 0.6)


def loudest_block(audio: np.ndarray, rate: int = SAMPLE_RATE, block_s: float = BLOCK_SECONDS) -> float:
    """The RMS of the loudest 50 ms of ``audio`` (a single click doesn't count as sound, speech does)."""
    size = max(1, int(rate * block_s))
    usable = audio[: audio.size // size * size]
    if usable.size == 0:
        return rms(audio)
    blocks = usable.reshape(-1, size).astype(np.float64)
    return float(np.sqrt(np.mean(np.square(blocks), axis=1)).max())


def is_silent(audio: np.ndarray, rate: int = SAMPLE_RATE) -> bool:
    """Whether a recording of at least half a second never got louder than :data:`SILENT_LEVEL`."""
    return audio.size >= rate // 2 and loudest_block(audio, rate) < SILENT_LEVEL


@dataclass(frozen=True)
class Microphone:
    name: str  # the device's name in PortAudio's default (MME) host API: what the settings store
    label: str  # the full name for menus (MME cuts names at 31 characters)


def list_microphones(devices: list[dict], hostapis: list[dict]) -> list[Microphone]:
    """The input devices of the MME host API, the one recordings use, without the "sound mapper" PortAudio lists
    first (its name is localised; it is the Windows default device). Full names come from the other host APIs."""
    api_names = [api.get("name", "") for api in hostapis]
    inputs = [d for d in devices if d.get("max_input_channels", 0) > 0]
    mme = [d for d in inputs if api_names[d["hostapi"]] == "MME"]
    full_names = [d["name"] for d in inputs if api_names[d["hostapi"]] != "MME"]
    mics: list[Microphone] = []
    for device in mme[1:] if len(mme) > 1 else mme:
        name = device["name"]
        if any(mic.name == name for mic in mics):
            continue
        label = next((full for full in full_names if full.startswith(name) and len(full) > len(name)), name)
        mics.append(Microphone(name, label))
    return mics


def microphones() -> list[Microphone]:
    try:
        import sounddevice as sd

        with _portaudio:
            return list_microphones(list(sd.query_devices()), list(sd.query_hostapis()))
    except Exception:  # noqa: BLE001 - no PortAudio, no devices
        return []


def default_microphone() -> str:
    """The name of the Windows default microphone, or ""."""
    try:
        import sounddevice as sd

        with _portaudio:
            index = sd.default.device[0]
            if index is None or index < 0:
                index = sd.query_hostapis(0)["default_input_device"]
            return str(sd.query_devices(index)["name"]) if index is not None and index >= 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def device_index(name: str) -> int | None:
    """PortAudio's index of the MME microphone called ``name``; None when it isn't connected."""
    try:
        import sounddevice as sd

        with _portaudio:
            apis = sd.query_hostapis()
            for index, device in enumerate(sd.query_devices()):
                if (
                    device["name"] == name
                    and device["max_input_channels"] > 0
                    and apis[device["hostapi"]]["name"] == "MME"
                ):
                    return index
    except Exception:  # noqa: BLE001
        pass
    return None


# PortAudio reads the list of devices once. Re-reading it (so a microphone plugged in later shows up) restarts
# PortAudio, which would break open recordings: the lock and the count of open streams keep the two apart.
_portaudio = threading.RLock()
_open_streams = 0


def refresh_devices() -> bool:
    """Re-read the audio devices; skipped (False) while any microphone is being recorded or measured."""
    try:
        import sounddevice as sd
    except Exception:  # noqa: BLE001 - no PortAudio
        return False
    with _portaudio:
        if _open_streams:
            return False
        try:
            sd._terminate()
            sd._initialize()
        except Exception:  # noqa: BLE001
            log.warning("Could not re-read the audio devices", exc_info=True)
            return False
    return True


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
    """Records mono audio from a microphone on PortAudio's callback thread.

    ``device`` is a microphone's name from :func:`microphones` ("" for the Windows default). When that microphone
    isn't connected the default one is used and ``missing`` names the one that was asked for. With ``keep=False``
    the audio is only measured (levels), never stored.
    """

    def __init__(self, on_level: Callable[[float], None], device: str = "", *, keep: bool = True) -> None:
        self._on_level = on_level
        self._wanted = device
        self._keep = keep
        self._stream = None
        self._chunks: list[np.ndarray] = []
        self._lock = threading.Lock()
        self.rate = SAMPLE_RATE
        self.device_name = ""  # the microphone actually used
        self.missing = ""

    def start(self) -> None:
        import sounddevice as sd

        global _open_streams
        with _portaudio:
            index = device_index(self._wanted) if self._wanted else None
            self.missing = self._wanted if self._wanted and index is None else ""
            self.device_name = (
                str(sd.query_devices(index, "input")["name"]) if index is not None else default_microphone()
            )
            rate = SAMPLE_RATE
            try:
                sd.check_input_settings(device=index, samplerate=rate, channels=1, dtype="float32")
            except Exception:  # noqa: BLE001 - fall back to the device's own rate and resample afterwards
                rate = int(sd.query_devices(index, "input")["default_samplerate"])
            self.rate = rate
            self._chunks = []
            stream = sd.InputStream(
                device=index,
                samplerate=rate,
                channels=1,
                dtype="float32",
                blocksize=int(rate * BLOCK_SECONDS),
                callback=self._callback,
            )
            try:
                stream.start()
            except BaseException:
                with contextlib.suppress(Exception):
                    stream.close()
                raise
            self._stream = stream
            _open_streams += 1

    def _callback(self, data, _frames, _time, status) -> None:
        if status:
            log.debug("audio input status: %s", status)
        block = data[:, 0].copy()
        if self._keep:
            with self._lock:
                self._chunks.append(block)
        self._on_level(rms(block))

    def stop(self) -> np.ndarray:
        """Stop recording; returns 16 kHz mono float32 audio (nothing with ``keep=False``)."""
        global _open_streams
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                with contextlib.suppress(Exception):
                    stream.close()
                with _portaudio:
                    _open_streams -= 1
        with self._lock:
            chunks, self._chunks = self._chunks, []
        audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        return resample(audio, self.rate, SAMPLE_RATE)
