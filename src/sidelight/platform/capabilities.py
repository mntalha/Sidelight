"""What works on this system and in this session, and how to turn on what doesn't.

Windows has everything. A Mac has everything too, once Sidelight (or the Terminal it runs from) has the privacy
permissions macOS asks for: Accessibility (to read and use other apps' windows) and Screen Recording (to see them in
screenshots). Linux is a stub for now: chat, dictation, screenshots and Run.

The app asks :func:`ask_for` before a feature starts: "" means go ahead; otherwise the message says what's missing
and how to turn it on (on a Mac, System Settings opens at the right list the first time).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sidelight.platform import BACKEND

log = logging.getLogger(__name__)

FEATURES = {
    "do_it": "Doing tasks",
    "fill": "Filling fields",
    "put": "Putting text into a box",
    "show_where": "Showing where things go",
    "point": "Capturing what's under the mouse",
    "page_reading": "Reading web pages",
    "screenshots": "Taking screenshots of other apps",
    "make_room": "Making a window smaller beside Sidelight",
    "hotkeys": "Global hotkeys",
    "capture_exclusion": "Hiding Sidelight from screenshots and screen sharing",
    "commands": "Running commands",
    "windows": "Knowing the windows on your screen",
}
# The macOS permissions each feature needs (see sidelight.platform.macos.permissions).
MAC_NEEDS: dict[str, tuple[str, ...]] = {
    "do_it": ("accessibility", "screen_recording"),
    "fill": ("accessibility", "screen_recording"),
    "put": ("accessibility",),
    "show_where": ("accessibility", "screen_recording"),
    "point": ("screen_recording",),  # the element's text needs Accessibility too; without it, the window is captured
    "page_reading": ("accessibility",),
    "screenshots": ("screen_recording",),
    "make_room": ("accessibility",),
}
LINUX_FEATURES = {"screenshots", "point", "commands"}  # what works on Linux for now (point: the area around it)
PERMISSION_NAMES = {"accessibility": "Accessibility", "screen_recording": "Screen Recording"}
SHELLS = {"windows": ("powershell", "cmd"), "macos": ("zsh", "bash", "sh"), "linux": ("bash", "zsh", "sh")}


@dataclass(frozen=True)
class Capabilities:
    os: str  # windows | macos | linux
    accessibility_api: str = ""  # "UI Automation", "macOS Accessibility" or "" (none)
    permissions: dict[str, bool] = field(default_factory=dict)  # on a Mac: accessibility, screen_recording
    holder: str = ""  # who macOS gives the permissions to: Sidelight, or the Terminal it was started from
    problem: str = ""  # why the accessibility backend didn't load (pyobjc missing)

    @property
    def shells(self) -> tuple[str, ...]:
        """The shells Run runs commands in."""
        return SHELLS[self.os]

    def supports(self, feature: str) -> bool:
        """Whether this system can do ``feature`` at all (given the permissions)."""
        if self.os == "windows":
            return True
        if self.os == "linux":
            return feature in LINUX_FEATURES
        if self.problem:  # no pyobjc: only what needs none of it
            return feature in ("hotkeys", "commands", "screenshots", "point")
        return True

    def needed(self, feature: str) -> list[str]:
        """The macOS permissions ``feature`` still needs."""
        if self.os != "macos":
            return []
        return [p for p in MAC_NEEDS.get(feature, ()) if not self.permissions.get(p, False)]

    def available(self, feature: str) -> bool:
        return self.supports(feature) and not self.needed(feature)

    def missing(self, feature: str) -> str:
        """Why ``feature`` doesn't work right now and how to change that; "" when it does."""
        what = FEATURES.get(feature, feature)
        if not self.supports(feature):
            if self.os == "linux":
                return f"{what} isn't available on Linux yet: chat, dictation, screenshots and Run work there."
            return f"{what} needs {self.problem or 'the macOS Accessibility API'}."
        needed = self.needed(feature)
        if not needed:
            return ""
        names = " and ".join(PERMISSION_NAMES[p] for p in needed)
        where = " and ".join(f"Privacy & Security → {PERMISSION_NAMES[p]}" for p in needed)
        restart = " (then quit and start Sidelight again)" if "screen_recording" in needed else ""
        return (
            f"{what} needs macOS's {names} permission for {self.holder or 'Sidelight'}. Turn it on in System "
            f"Settings → {where}{restart}."
        )


def current() -> Capabilities:
    """What works right now (it's quick: the permissions are checked each time, since the user can give them while
    Sidelight runs)."""
    if BACKEND == "windows":
        return Capabilities("windows", "UI Automation")
    if BACKEND == "linux":
        return Capabilities("linux")
    from sidelight.platform.macos import api, permissions

    problem = api.available()
    if problem:
        return Capabilities("macos", "", {}, permissions.holder(), problem)
    return Capabilities(
        "macos",
        "macOS Accessibility",
        {"accessibility": permissions.accessibility(), "screen_recording": permissions.screen_recording()},
        permissions.holder(),
    )


_opened: set[str] = set()  # the permissions whose System Settings list was opened this session


def microphone_problem() -> str:
    """Why dictation can't hear anything ("" when it can, or when that can't be told): a Mac gives apps without its
    Microphone permission silence. The first time, System Settings opens at the Microphone list."""
    if BACKEND != "macos":
        return ""
    from sidelight.platform.macos import permissions

    if permissions.microphone_state() not in ("denied", "restricted"):
        return ""
    message = (
        f"macOS keeps the microphone from {permissions.holder()}. Turn it on in System Settings → Privacy & Security "
        "→ Microphone, then try again (if it still hears nothing, quit and start Sidelight again)."
    )
    if "microphone" not in _opened:
        _opened.add("microphone")
        if permissions.open_settings("microphone"):
            message += " System Settings is open there."
    return message


def ask_for(feature: str) -> str:
    """"" when ``feature`` can start; otherwise what's missing. On a Mac, the first time a permission is missing,
    macOS is asked to list Sidelight under it and System Settings opens there."""
    caps = current()
    message = caps.missing(feature)
    needed = caps.needed(feature) if message else []
    if needed and needed[0] not in _opened:
        from sidelight.platform.macos import permissions

        _opened.add(needed[0])
        permissions.request(needed[0])
        if permissions.open_settings(needed[0]):
            message += " System Settings is open there."
        log.info("%s needs the %s permission", FEATURES.get(feature, feature), needed[0])
    return message
