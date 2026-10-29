"""Crash capture, kept on this PC (nothing is sent anywhere).

- A crash in native code (Qt, UI Automation, a driver) can't be caught: Python's faulthandler writes the stack of every
  thread to ``logs\\crash.log`` as it happens.
- An error nobody caught in a background thread goes to the log, like one on the main thread does.
- A marker file says Sidelight is running: when the next start finds it, the last session ended unexpectedly (a crash,
  Task Manager, the power going off), and Sidelight says so.
"""

from __future__ import annotations

import contextlib
import faulthandler
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import IO

CRASH_LOG = "crash.log"
MAX_CRASH_LOG = 512_000  # bytes; a bigger one is set aside as crash.log.1 at the next start
MARKER = "running"

log = logging.getLogger("sidelight")
_file: IO[str] | None = None


def install(log_dir: Path) -> None:
    global _file
    path = log_dir / CRASH_LOG
    with contextlib.suppress(OSError):
        if path.stat().st_size > MAX_CRASH_LOG:
            os.replace(path, log_dir / f"{CRASH_LOG}.1")
    try:
        _file = open(path, "a", encoding="utf-8")  # noqa: SIM115 - faulthandler writes to it until Sidelight ends
    except OSError as exc:
        log.warning("Crashes can't be recorded (%s)", exc)
    else:
        faulthandler.enable(_file, all_threads=True)
    threading.excepthook = _thread_exception
    sys.unraisablehook = _unraisable


def clear(log_dir: Path) -> None:
    """Empty the crash log (it stays open, for the next crash) and delete the one set aside."""
    if _file is not None and not _file.closed:
        with contextlib.suppress(OSError, ValueError):
            _file.seek(0)
            _file.truncate()
    with contextlib.suppress(OSError):
        (log_dir / f"{CRASH_LOG}.1").unlink(missing_ok=True)


def _thread_exception(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is SystemExit:
        return
    name = args.thread.name if args.thread is not None else "?"
    log.critical("Unhandled exception in thread %s", name, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def _unraisable(unraisable) -> None:
    log.warning(
        "%s: %r",
        unraisable.err_msg or "Exception ignored",
        unraisable.object,
        exc_info=(unraisable.exc_type, unraisable.exc_value, unraisable.exc_traceback),
    )


def begin_session(home: Path) -> bool:
    """Note that Sidelight is running; True when the last session didn't end the way it should have."""
    marker = home / MARKER
    unexpected = marker.exists()
    with contextlib.suppress(OSError):
        home.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"pid {os.getpid()}, started {time.strftime('%Y-%m-%d %H:%M:%S')}\n", encoding="utf-8")
    return unexpected


def end_session(home: Path) -> None:
    """Sidelight is ending normally (it quit, or Windows is signing out). Only its own note goes: another Sidelight
    may have started in the meantime (one this one made way for)."""
    marker = home / MARKER
    with contextlib.suppress(OSError):
        if marker.read_text(encoding="utf-8").startswith(f"pid {os.getpid()},"):
            marker.unlink(missing_ok=True)
