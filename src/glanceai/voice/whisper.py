"""Local speech-to-text with faster-whisper (Whisper on CTranslate2): offline, nothing is uploaded."""

from __future__ import annotations

import importlib.util
import logging
import threading

import numpy as np

log = logging.getLogger(__name__)

MODELS = {
    "tiny": "Tiny · fastest, ~75 MB",
    "base": "Base · fast, ~145 MB",
    "small": "Small · balanced, ~460 MB",
    "medium": "Medium · accurate, ~1.5 GB",
    "large-v3-turbo": "Large v3 Turbo · most accurate, ~1.6 GB",
}
LANGUAGES = {
    "": "Detect automatically",
    "en": "English",
    "tr": "Türkçe",
    "de": "Deutsch",
    "fr": "Français",
    "es": "Español",
    "it": "Italiano",
    "pt": "Português",
    "nl": "Nederlands",
    "pl": "Polski",
    "ru": "Русский",
    "ar": "العربية",
    "hi": "हिन्दी",
    "zh": "中文",
    "ja": "日本語",
    "ko": "한국어",
}


def available() -> bool:
    """Whether the speech packages are installed. Checked without importing them: importing takes seconds."""
    return all(importlib.util.find_spec(name) is not None for name in ("faster_whisper", "sounddevice"))


def is_cached(model: str) -> bool:
    """Whether the model is already on disk (otherwise the first use downloads it)."""
    try:
        from faster_whisper.utils import download_model

        download_model(model, local_files_only=True)
        return True
    except Exception:  # noqa: BLE001
        return False


class WhisperTranscriber:
    """Loads the model lazily (CPU, int8) and keeps it for the next dictation."""

    def __init__(self) -> None:
        self._model = None
        self._name = ""
        self._lock = threading.Lock()

    def load(self, model: str) -> None:
        with self._lock:
            if self._model is not None and self._name == model:
                return
            from faster_whisper import WhisperModel

            log.info("Loading Whisper model %s", model)
            self._model = WhisperModel(model, device="cpu", compute_type="int8")
            self._name = model

    def transcribe(self, audio: np.ndarray, model: str, language: str = "") -> str:
        if audio.size < 1600:  # under 0.1 s
            return ""
        self.load(model)
        with self._lock:
            segments, _info = self._model.transcribe(
                audio,
                language=language or None,
                beam_size=5,
                vad_filter=True,
                condition_on_previous_text=False,
            )
            return " ".join(segment.text.strip() for segment in segments).strip()
