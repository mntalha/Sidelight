"""``Sidelight --self-test [REPORT]``: check that every part Sidelight needs loads, then exit.

For the packaged app (and for support): one line per part, "ok" or "FAIL" with the reason, written to REPORT (or
printed) and to the log. Exit code 0 when everything loaded, 1 otherwise. Nothing is sent anywhere and no settings
change.
"""

from __future__ import annotations

import logging
import sys
import time
import traceback
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)


def _qt() -> str:
    from PySide6 import __version__ as pyside_version
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        raise RuntimeError("no QApplication")
    return f"PySide6 {pyside_version}, platform plugin '{app.platformName()}'"


def _ui_automation() -> str:
    from sidelight.platform.uia import UIAutomationService

    service = UIAutomationService()
    try:
        focus = service.focused_element().result(timeout=60)
    finally:
        service.shutdown()
    return f"working (focus: {focus.control_type if focus is not None else 'nothing'})"


def _speech() -> str:
    import ctranslate2
    import faster_whisper
    from faster_whisper.vad import get_vad_model

    get_vad_model()  # the voice-activity model ships inside faster-whisper and runs on onnxruntime
    return f"faster-whisper {faster_whisper.__version__}, ctranslate2 {ctranslate2.__version__}, VAD model loaded"


def _microphones() -> str:
    import sounddevice

    devices = sounddevice.query_devices()
    inputs = [device for device in devices if device.get("max_input_channels", 0) > 0]
    return f"PortAudio {sounddevice.get_portaudio_version()[1]}, {len(inputs)} microphone(s)"


def _key_store() -> str:
    import keyring

    backend = keyring.get_keyring()
    name = f"{type(backend).__module__}.{type(backend).__name__}"
    if "fail" in name.lower() or "null" in name.lower():
        raise RuntimeError(f"no usable key store ({name})")
    return name


def _copilot() -> str:
    from sidelight.llm.copilot import sdk_available

    if not sdk_available():
        raise RuntimeError("the GitHub Copilot SDK isn't available (it needs Python 3.11+)")
    import copilot
    from copilot import CopilotClient  # noqa: F401 - what Sidelight starts the runtime with

    return f"github-copilot-sdk {getattr(copilot, '__version__', 'loaded')}"


def _rendering() -> str:
    from sidelight.ui.markdown_render import render_markdown

    rendered = render_markdown("| a | b |\n|---|---|\n| 1 | 2 |\n\n```python\nprint('hi')\n```")
    if "<table" not in rendered.html or rendered.code_blocks != ["print('hi')"]:
        raise RuntimeError("Markdown tables or code blocks didn't render")
    return "Markdown tables and highlighted code"


def _network() -> str:
    import httpx

    httpx.create_ssl_context()
    return f"httpx {httpx.__version__}, TLS certificates found"


CHECKS: list[tuple[str, Callable[[], str]]] = [
    ("Qt", _qt),
    ("UI Automation", _ui_automation),
    ("Speech (Whisper)", _speech),
    ("Microphones", _microphones),
    ("Key store", _key_store),
    ("GitHub Copilot SDK", _copilot),
    ("Rendering", _rendering),
    ("Network", _network),
]


def run_self_test(report: Path | None = None, checks: list[tuple[str, Callable[[], str]]] | None = None) -> int:
    """Run every check; returns the exit code (0: all ok)."""
    from sidelight import __version__

    lines = [f"Sidelight {__version__} self-test ({'packaged app' if getattr(sys, 'frozen', False) else 'Python'})"]
    failed = 0
    for name, check in checks if checks is not None else CHECKS:
        started = time.monotonic()
        try:
            detail = check()
        except Exception as exc:  # noqa: BLE001 - every failure is reported, then the next part is checked
            failed += 1
            lines.append(f"FAIL  {name}: {exc.__class__.__name__}: {exc}")
            lines += [f"      {line}" for line in traceback.format_exc().strip().splitlines()[-4:]]
            continue
        lines.append(f"ok    {name}: {detail} ({time.monotonic() - started:.1f} s)")
    lines.append("All checks passed." if not failed else f"{failed} check(s) failed.")
    text = "\n".join(lines)
    log.info("Self-test:\n%s", text)
    if report is not None:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(text + "\n", encoding="utf-8")
    elif sys.stdout is not None:
        print(text)
    return 1 if failed else 0
