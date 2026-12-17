"""The privacy permissions macOS asks for, whether Sidelight has them, and where in System Settings to give them.

- Accessibility: to read other apps' windows and fields and to click and type in them (Do it, Fill, Show where,
  pointing, reading pages, making a window smaller).
- Screen Recording: to see other apps' windows in screenshots (and their titles). macOS applies it after a restart.
- Microphone: for dictation; macOS asks the first time Sidelight listens.

Run from source, the permissions belong to the app Sidelight was started from (Terminal, iTerm, VS Code…), unless a
Sidelight.app made for the source folder starts it (scripts/make_mac_app.py).
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from typing import Any

from sidelight.platform.macos import api, ax

log = logging.getLogger(__name__)

PANES = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "screen_recording": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
}
NAMES = {"accessibility": "Accessibility", "screen_recording": "Screen Recording", "microphone": "Microphone"}
TERMINALS = {  # $TERM_PROGRAM -> the app that holds the permissions of what it runs
    "Apple_Terminal": "Terminal", "iTerm.app": "iTerm", "vscode": "Visual Studio Code", "WarpTerminal": "Warp",
    "ghostty": "Ghostty", "WezTerm": "WezTerm", "Hyper": "Hyper", "Tabby": "Tabby", "alacritty": "Alacritty",
    "kitty": "kitty",
}


def accessibility() -> bool:
    return ax.trusted()


def screen_recording() -> bool:
    try:
        return bool(api.quartz().CGPreflightScreenCaptureAccess())
    except Exception:  # noqa: BLE001 - before macOS 10.15 there's no such permission
        return True


MIC_STATES = {0: "not asked yet", 1: "restricted", 2: "denied", 3: "granted"}  # AVAuthorizationStatus
AUDIO = "soun"  # AVMediaTypeAudio


def _capture_device() -> Any | None:
    """AVFoundation's AVCaptureDevice class (loaded by path: pyobjc has no wrapper for it here), or None."""
    bundle = api.appkit().NSBundle.bundleWithPath_("/System/Library/Frameworks/AVFoundation.framework")
    if bundle is None or not bundle.load():
        return None
    return api.objc().lookUpClass("AVCaptureDevice")


def microphone_state() -> str:
    """"granted", "denied", "restricted" (by a profile), "not asked yet" (macOS asks when dictation first listens),
    or "" when it can't be told. Without it, macOS gives Sidelight silence instead of the microphone."""
    try:
        device = _capture_device()
        return "" if device is None else MIC_STATES.get(int(device.authorizationStatusForMediaType_(AUDIO)), "")
    except Exception:  # noqa: BLE001
        return ""


def _ask_for_microphone() -> None:
    """macOS asks the user whether Sidelight may use the microphone (only while it's "not asked yet"); the answer
    comes later, and :func:`microphone_state` tells it."""
    device = _capture_device()
    if device is None:
        return
    api.objc().registerMetaDataForSelector(  # the completion handler is a block taking a BOOL
        b"AVCaptureDevice",
        b"requestAccessForMediaType:completionHandler:",
        {"arguments": {3: {"callable": {"retval": {"type": b"v"}, "arguments": {0: {"type": b"^v"}, 1: {"type": b"Z"}}}}}},
    )
    device.requestAccessForMediaType_completionHandler_(AUDIO, _answered)


def _answered(granted: bool) -> None:
    log.info("Microphone permission %s", "given" if granted else "not given")


def granted(permission: str) -> bool:
    if permission == "microphone":
        return microphone_state() in ("granted", "not asked yet", "")
    return accessibility() if permission == "accessibility" else screen_recording()


def request(permission: str) -> None:
    """Let macOS put Sidelight (or its Terminal) in the list of that permission, asking the user once (for the
    microphone: macOS's own question, Allow or Don't Allow)."""
    try:
        if permission == "accessibility":
            ax.trusted(prompt=True)
        elif permission == "screen_recording":
            api.quartz().CGRequestScreenCaptureAccess()
        elif permission == "microphone":
            _ask_for_microphone()
    except Exception:  # noqa: BLE001
        log.debug("permission request failed", exc_info=True)


def open_settings(permission: str) -> bool:
    """Open System Settings at that permission's list."""
    url = PANES.get(permission)
    if not url:
        return False
    try:
        subprocess.Popen(["/usr/bin/open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
    except OSError:
        return False
    return True


def holder() -> str:
    """Who the permissions are for: Sidelight as an app (the frozen app, or a Sidelight.app that starts this copy:
    macOS sets __CFBundleIdentifier for an app it opens, and what that app starts inherits it), or the app it was
    started from."""
    if getattr(sys, "frozen", False) or os.environ.get("__CFBundleIdentifier", "").startswith("com.sidelight."):
        return "Sidelight"
    return TERMINALS.get(os.environ.get("TERM_PROGRAM", ""), "the app you started Sidelight from (Terminal)")


def app_bundle() -> str:
    """The Sidelight.app this runs as (the app, or one made for the source folder by scripts/make_mac_app.py), or
    "" (Python started from a Terminal)."""
    try:
        bundle = api.appkit().NSBundle.mainBundle()
        identifier, path = str(bundle.bundleIdentifier() or ""), str(bundle.bundlePath() or "")
    except Exception:  # noqa: BLE001
        return ""
    return path if identifier.startswith("com.sidelight.") and path.endswith(".app") else ""


def relaunch_command(pid: int) -> list[str]:
    """What starts Sidelight again once this one (``pid``) has closed (macOS gives an app Screen Recording when it
    starts): the app again, so the permissions stay the app's, or this Python. It waits at most 30 s."""
    bundle = app_bundle()
    start = ["/usr/bin/open", bundle] if bundle else [sys.executable, "-m", "sidelight"]
    wait = 'n=0; while kill -0 "$0" 2>/dev/null && [ "$n" -lt 300 ]; do sleep 0.1; n=$((n + 1)); done; exec "$@"'
    return ["/bin/sh", "-c", wait, str(pid), *start]
