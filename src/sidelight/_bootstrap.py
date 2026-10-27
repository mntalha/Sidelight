"""Process-level fixes that must run before PySide6 is imported."""

from __future__ import annotations

import ctypes
import os
import sys

_done = False


def harden_process() -> None:
    """Never run a program from the current folder by accident.

    Windows looks for a program in the current folder before PATH, so ``gh`` or ``copilot`` could resolve to a
    ``gh.bat`` planted in whatever folder Sidelight was started from. This variable makes CreateProcess (and
    ``shutil.which`` from Python 3.12) skip it; Sidelight's own lookups skip it on every Python
    (:func:`sidelight.llm.copilot.find_executable`).
    """
    if sys.platform == "win32":
        os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"


def prepare_qt_runtime() -> None:
    """Make PySide6 importable from conda-based Pythons on Windows.

    Qt 6.10+ links ``Qt6Core.dll`` against the Windows system ICU (``icuuc.dll``). Conda's Python registers
    ``<prefix>\\Library\\bin`` as a DLL directory, which is searched *before* System32 and ships conda's own,
    ABI-incompatible ``icuuc.dll``; importing PySide6 then fails with "The specified procedure could not be
    found". Loading the system copies first makes Qt bind to them.
    """
    global _done
    if _done or sys.platform != "win32":
        return
    _done = True
    system32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    for name in ("icuuc.dll", "icuin.dll"):
        path = os.path.join(system32, name)
        if os.path.exists(path):
            try:
                ctypes.WinDLL(path)
            except OSError:
                pass
