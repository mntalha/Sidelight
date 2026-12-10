"""The privacy permissions macOS asks for, whether Sidelight has them, and where in System Settings to give them.

- Accessibility: to read other apps' windows and fields and to click and type in them (Do it, Fill, Show where,
  pointing, reading pages, making a window smaller).
- Screen Recording: to see other apps' windows in screenshots (and their titles). macOS applies it after a restart.
- Microphone: for dictation; macOS asks the first time Sidelight listens.

Run from source, the permissions belong to the app Sidelight was started from (Terminal, iTerm, VS Code…).
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys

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


def microphone_state() -> str:
    """"granted", "denied", "restricted" (by a profile), "not asked yet" (macOS asks when dictation first listens),
    or "" when it can't be told. Without it, macOS gives Sidelight silence instead of the microphone."""
    try:
        bundle = api.appkit().NSBundle.bundleWithPath_("/System/Library/Frameworks/AVFoundation.framework")
        if bundle is None or not bundle.load():
            return ""
        device = api.objc().lookUpClass("AVCaptureDevice")
        return MIC_STATES.get(int(device.authorizationStatusForMediaType_("soun")), "")  # AVMediaTypeAudio
    except Exception:  # noqa: BLE001
        return ""


def granted(permission: str) -> bool:
    if permission == "microphone":
        return microphone_state() in ("granted", "not asked yet", "")
    return accessibility() if permission == "accessibility" else screen_recording()


def request(permission: str) -> None:
    """Let macOS put Sidelight (or its Terminal) in the list of that permission, asking the user once."""
    try:
        if permission == "accessibility":
            ax.trusted(prompt=True)
        elif permission == "screen_recording":
            api.quartz().CGRequestScreenCaptureAccess()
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
