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
import pytest  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402

from sidelight.capture.models import ScreenCapture  # noqa: E402
from sidelight.capture.screens import encode_png  # noqa: E402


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
