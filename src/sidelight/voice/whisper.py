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
# Each model is downloaded at this exact commit of its Hugging Face repository (the one faster-whisper's name maps
# to), so whatever gets pushed to a repository later never reaches Sidelight unreviewed.
REVISIONS = {
    "tiny": "d90ca5fe260221311c53c58e660288d3deb8d356",  # Systran/faster-whisper-tiny
    "base": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",  # Systran/faster-whisper-base
    "small": "536b0662742c02347bc0e980a01041f333bce120",  # Systran/faster-whisper-small
    "medium": "08e178d48790749d25932bbc082711ddcfdfbc4f",  # Systran/faster-whisper-medium
    "large-v3-turbo": "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",  # mobiuslabsgmbh/faster-whisper-large-v3-turbo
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


def model_files(model: str, *, local_files_only: bool = False) -> str:
    """The folder with ``model``'s files at its pinned commit, downloaded the first time it's needed."""
    if model not in REVISIONS:
        raise ValueError(f"Unknown speech model '{model}'. Pick one in Settings → Voice.")
    from faster_whisper.utils import download_model

    return download_model(model, local_files_only=local_files_only, revision=REVISIONS[model])


def is_cached(model: str) -> bool:
    """Whether the model is already on disk (otherwise the first use downloads it)."""
    try:
        model_files(model, local_files_only=True)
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
            self._model = WhisperModel(model_files(model), device="cpu", compute_type="int8")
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
