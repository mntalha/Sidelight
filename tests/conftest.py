"""Test setup: headless Qt, an isolated settings folder, and the Qt runtime fix before PySide6 loads."""

# ruff: noqa: I001 - import order matters here: sidelight must be imported before PySide6

import atexit
import os
import shutil
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["SIDELIGHT_HOME"] = _home = tempfile.mkdtemp(prefix="sidelight-tests-")
atexit.register(shutil.rmtree, _home, ignore_errors=True)

import sidelight  # noqa: E402,F401 - must run before PySide6 is imported
import importlib  # noqa: E402
import sys  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402

from sidelight.capture.models import ScreenCapture  # noqa: E402
from sidelight.capture.screens import encode_png  # noqa: E402
from sidelight.platform import capabilities  # noqa: E402

# Every feature counts as available, as on Windows: the tests check what Sidelight does with it (what each system
# really offers has tests of its own).
EVERYTHING = capabilities.Capabilities(
    "macos" if sys.platform == "darwin" else "windows", "test", {"accessibility": True, "screen_recording": True}
)


class Inert:
    """Stands in for a pyobjc framework: every attribute is another Inert and calling one gives one, so nothing a
    test does reaches the real Mac (no window is listed, raised or moved, nothing is clicked, typed or pasted)."""

    def __getattr__(self, name: str) -> "Inert":
        return Inert()

    def __call__(self, *args, **kwargs) -> "Inert":
        return Inert()

    def __bool__(self) -> bool:
        return False

    def __iter__(self):
        return iter(())

    def __int__(self) -> int:
        return 0

    def __float__(self) -> float:
        return 0.0

    def __round__(self, digits=None) -> int:
        return 0


def pytest_collection_modifyitems(config, items):
    """Do it, Fill, Show where and page reading need the OS's accessibility backend: Windows and macOS have one,
    Linux not yet (its backend is a stub), so their flows are skipped there rather than failing."""
    from sidelight.platform import BACKEND

    if BACKEND != "linux":
        return
    skip = pytest.mark.skip(reason="no accessibility backend on Linux yet (Do it, Fill, Show where, page reading)")
    for item in items:
        if "accessibility" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _off_the_real_desktop(monkeypatch):
    """On macOS and Linux the tests never touch the real desktop: Sidelight's desktop functions find no windows
    (the Linux stub) and the macOS frameworks are inert (the macOS backend has tests of its own, with fakes)."""
    monkeypatch.setattr(capabilities, "current", lambda: EVERYTHING)
    from sidelight.platform.macos import input as mac_input

    monkeypatch.setattr(mac_input, "_read_layout", lambda command: {})  # US key positions, whatever this Mac has
    if sys.platform == "win32":
        return
    from sidelight.platform import desktop
    from sidelight.platform import input as input_module

    monkeypatch.setattr(desktop, "backend", lambda: importlib.import_module("sidelight.platform.linux.desktop"))
    monkeypatch.setattr(input_module, "BACKEND", "linux")
    if sys.platform == "darwin":
        from sidelight.platform.macos import api

        for framework in ("quartz", "appkit", "services", "objc"):
            monkeypatch.setattr(api, framework, Inert)


@pytest.fixture
def make_png(qapp):
    def factory(width: int = 64, height: int = 40, color: str = "#336699") -> bytes:
        image = QImage(width, height, QImage.Format.Format_RGB32)
        image.fill(QColor(color))
        return encode_png(image, 0)[0]

    return factory


@pytest.fixture
def make_capture(make_png):
    def factory(kind: str = "region", **kwargs) -> ScreenCapture:
        return ScreenCapture(make_png(), 64, 40, kind, **kwargs)

    return factory
