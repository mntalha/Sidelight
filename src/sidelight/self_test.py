"""``Sidelight --self-test [REPORT]``: check that every part Sidelight needs loads, then exit.

For the packaged app (and for support): one line per part, "ok" or "FAIL" with the reason, written to REPORT (or
printed) and to the log. Exit code 0 when everything loaded, 1 otherwise. On a Mac it also says which privacy
permissions are still to give ("needs", with where to give them): that's not a failure, the parts are all there.
Nothing is sent anywhere and no settings change.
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


class NeedsPermission(Exception):  # noqa: N818 - it's not an error: the part works once the user allows it
    """A part that loaded but can't work until the user gives it a permission (macOS privacy settings)."""


def _mac_accessibility() -> str:
    from sidelight.platform.macos import api

    problem = api.available()
    if problem:
        raise RuntimeError(problem)
    objc = api.objc()
    return f"the macOS Accessibility API through pyobjc {getattr(objc, '__version__', '')}".rstrip()


def _mac_permission(permission: str) -> Callable[[], str]:
    def check() -> str:
        from sidelight.platform.macos import permissions

        name = permissions.NAMES[permission]
        if permission == "microphone" and permissions.microphone_state() in ("not asked yet", ""):
            return f"macOS asks {permissions.holder()} the first time dictation listens"
        if permissions.granted(permission):
            return f"given to {permissions.holder()}"
        restart = " (then quit and start Sidelight again)" if permission == "screen_recording" else ""
        raise NeedsPermission(
            f"not given yet: turn on {permissions.holder()} in System Settings → Privacy & Security → {name}{restart}"
        )

    return check


def _mac_hotkeys() -> str:
    from sidelight.platform.macos.hotkeys import load_carbon

    carbon = load_carbon()
    if not carbon.RegisterEventHotKey:
        raise RuntimeError("Carbon has no RegisterEventHotKey")
    return "Carbon RegisterEventHotKey (needs no permission)"


def _linux_desktop() -> str:
    return "Linux: chat, dictation, screenshots and Run; Do it, Fill, Show where and page reading aren't there yet"


def _desktop_checks() -> list[tuple[str, Callable[[], str]]]:
    """What reads and uses other apps' windows on this system."""
    if sys.platform == "win32":
        return [("UI Automation", _ui_automation)]
    if sys.platform == "darwin":
        return [
            ("Accessibility", _mac_accessibility),
            ("Accessibility permission", _mac_permission("accessibility")),
            ("Screen Recording permission", _mac_permission("screen_recording")),
            ("Microphone permission", _mac_permission("microphone")),
            ("Global hotkeys", _mac_hotkeys),
        ]
    return [("Desktop", _linux_desktop)]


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


def _browser_extension() -> str:
    from sidelight.apply import bridge_host  # noqa: F401 - what the browser starts for the extension
    from sidelight.apply.extension import BUNDLED, EXTENSION_ID, bundled_manifest, extension_id

    manifest = bundled_manifest()
    if extension_id(manifest) != EXTENSION_ID:
        raise RuntimeError(f"its key doesn't give the ID {EXTENSION_ID}")
    files = ["background.js", *manifest["icons"].values()]
    missing = [name for name in files if not (BUNDLED / name).is_file()]
    if missing:
        raise RuntimeError(f"{', '.join(missing)} missing from {BUNDLED}")
    return f"Sidelight's extension {manifest['version']} ({EXTENSION_ID}) and its native messaging host"


CHECKS: list[tuple[str, Callable[[], str]]] = [
    ("Qt", _qt),
    *_desktop_checks(),
    ("Speech (Whisper)", _speech),
    ("Microphones", _microphones),
    ("Key store", _key_store),
    ("GitHub Copilot SDK", _copilot),
    ("Rendering", _rendering),
    ("Network", _network),
    ("Browser extension", _browser_extension),
]


def run_self_test(report: Path | None = None, checks: list[tuple[str, Callable[[], str]]] | None = None) -> int:
    """Run every check; returns the exit code (0: all ok)."""
    from sidelight import __version__

    lines = [f"Sidelight {__version__} self-test ({'packaged app' if getattr(sys, 'frozen', False) else 'Python'})"]
    failed = needed = 0
    for name, check in checks if checks is not None else CHECKS:
        started = time.monotonic()
        try:
            detail = check()
        except NeedsPermission as exc:
            needed += 1
            lines.append(f"needs {name}: {exc}")
            continue
        except Exception as exc:  # noqa: BLE001 - every failure is reported, then the next part is checked
            failed += 1
            lines.append(f"FAIL  {name}: {exc.__class__.__name__}: {exc}")
            lines += [f"      {line}" for line in traceback.format_exc().strip().splitlines()[-4:]]
            continue
        lines.append(f"ok    {name}: {detail} ({time.monotonic() - started:.1f} s)")
    if failed:
        lines.append(f"{failed} check(s) failed.")
    elif needed:
        lines.append(f"All checks passed; {needed} permission(s) still to give (see “needs” above).")
    else:
        lines.append("All checks passed.")
    text = "\n".join(lines)
    log.info("Self-test:\n%s", text)
    if report is not None:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(text + "\n", encoding="utf-8")
    elif sys.stdout is not None:
        print(text)
    return 1 if failed else 0
