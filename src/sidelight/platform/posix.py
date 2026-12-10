"""What macOS and Linux share: commands run in a process group, which Stop ends with everything it started."""

from __future__ import annotations

import contextlib
import os
import signal
from typing import Any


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
