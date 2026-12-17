"""What macOS and Linux share: commands run in a process group, which Stop ends with everything it started; the
PATH of the user's login shell for an app that wasn't started from a terminal."""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import subprocess
from typing import Any

log = logging.getLogger(__name__)

PATH_MARK = "__SIDELIGHT_PATH__"
COMMON_BIN = ("/opt/homebrew/bin", "/usr/local/bin")  # Homebrew's, on Apple Silicon and Intel Macs


def adopt_login_path(timeout: float = 4.0) -> list[str]:
    """An app started from the Finder (or the Dock, or at login) gets a short PATH (/usr/bin:/bin:/usr/sbin:/sbin):
    no gh or copilot for the Copilot sign-in, none of the tools Run's commands use. Take the PATH a Terminal has, from
    the user's login shell, with the folders that were there kept at the end; returns the folders added."""
    shell = os.environ.get("SHELL") or "/bin/zsh"
    script = f'printf "{PATH_MARK}%s{PATH_MARK}" "$PATH"'
    try:
        result = subprocess.run(  # noqa: S603 - the user's own shell, as a Terminal starts it
            [shell, "-i", "-l", "-c", script], capture_output=True, text=True, timeout=timeout,
            stdin=subprocess.DEVNULL, check=False,
        )
        parts = result.stdout.split(PATH_MARK)
        found = parts[1] if len(parts) >= 3 else ""
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        log.info("Couldn't read the login shell's PATH: %s", exc)
        found = ""
    current = [folder for folder in os.environ.get("PATH", "").split(os.pathsep) if folder]
    login = [folder for folder in found.split(os.pathsep) if folder] or [d for d in COMMON_BIN if os.path.isdir(d)]
    merged = list(dict.fromkeys(login + current))
    added = [folder for folder in merged if folder not in current]
    if added:
        os.environ["PATH"] = os.pathsep.join(merged)
    return added


class Job:
    """A command Sidelight runs (started with ``start_new_session=True``, so it leads a process group of its own):
    ``terminate()`` ends it and every process it started; ``close()`` leaves running processes alone, as a Windows job
    object does when it's closed."""

    def __init__(self) -> None:
        self.group = 0

    def add(self, pid: int) -> bool:
        """The command's process (see :func:`process_handle`)."""
        if pid <= 0:
            return False
        try:
            group = os.getpgid(pid)
        except OSError:
            return False
        if group == os.getpgid(0):
            return False  # not a group of its own: ending it would end Sidelight too
        self.group = group
        return True

    def terminate(self, exit_code: int = 1) -> bool:
        group, self.group = self.group, 0
        if not group:
            return False
        try:
            os.killpg(group, signal.SIGKILL)
        except OSError:
            return False
        return True

    def close(self) -> None:
        self.group = 0


def process_handle(process: Any) -> int:
    """What :meth:`Job.add` takes for a started ``subprocess.Popen``: its process id."""
    return int(getattr(process, "pid", 0) or 0)


def process_elevated(pid: int) -> bool | None:
    """Whether Sidelight itself runs as root (then it won't run commands); "elevated" means nothing for other apps
    here, so they're never refused for it."""
    if pid == os.getpid():
        with contextlib.suppress(AttributeError):
            return os.geteuid() == 0
    return False
