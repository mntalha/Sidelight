"""Monitors in both coordinate systems, on every arrangement: a Retina screen (two pixels per point) next to an
ordinary one, screens above and left of the main one (negative coordinates), points on a Mac and pixels on Windows."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPixmap
from PySide6.QtTest import QTest

from sidelight.actions.agent import Shot, grab_area
from sidelight.capture import screens as screens_module
from sidelight.capture.overlay import SelectionOverlay
from sidelight.capture.screens import (
    ScreenGeom,
    crop_physical,
    geom_for_physical_point,
    grab_screen,
    screen_geoms,
)
from sidelight.geometry import Rect
from sidelight.platform import desktop
from sidelight.platform.macos import desktop as mac


class FakeScreen:
    """A monitor as Qt reports it (logical geometry, scale), and its screenshot (pixels: logical size × scale)."""

    def __init__(self, name: str, x: int, y: int, width: int, height: int, dpr: float, color: str) -> None:
        self._name, self._rect, self._dpr, self.color = name, QRect(x, y, width, height), dpr, color

    def name(self) -> str:
        return self._name

    def geometry(self) -> QRect:
        return QRect(self._rect)

    def devicePixelRatio(self) -> float:
        return self._dpr

    def grabWindow(self, _window: int) -> QPixmap:  # noqa: N802 - Qt's name
        image = QImage(round(self._rect.width() * self._dpr), round(self._rect.height() * self._dpr),
                       QImage.Format.Format_RGB32)
        image.fill(QColor(self.color))
        return QPixmap.fromImage(image)


# A MacBook's Retina display, a TV to its right, a monitor above it and one to the left (lower than the main one).
SETUP = [
    ("Built-in Retina Display", 0, 0, 1470, 956, 2.0, "#ff0000"),
    ("TV", 1470, 0, 1920, 1080, 1.0, "#0000ff"),
    ("Above", 0, -1080, 1920, 1080, 1.0, "#00ff00"),
    ("Left", -2560, -484, 2560, 1440, 1.0, "#ffff00"),
]
# The same screens as AppKit has them: ((x, y), (width, height)) from the main screen's bottom-left, y up.
APPKIT_FRAMES = [
    (((0, 0), (1470, 956)), ((0, 86), (1470, 837)), "Built-in Retina Display"),
    (((1470, -124), (1920, 1080)), ((1470, -124), (1920, 1050)), "TV"),
    (((0, 956), (1920, 1080)), ((0, 956), (1920, 1055)), "Above"),
    (((-2560, 0), (2560, 1440)), ((-2560, 0), (2560, 1440)), "Left"),
]


@pytest.fixture
def fake_screens(qapp, monkeypatch):
    fakes = [FakeScreen(*spec) for spec in SETUP]
    monkeypatch.setattr(screens_module, "QGuiApplication", SimpleNamespace(screens=lambda: fakes))
    return fakes


def test_a_mac_counts_in_points_like_qt_so_its_physical_positions_are_logical(fake_screens, monkeypatch):
    monkeypatch.setattr(desktop, "PHYSICAL_IS_LOGICAL", True)
    monkeypatch.setattr(desktop, "monitors", lambda: mac.screen_rects(APPKIT_FRAMES))
    geoms = screen_geoms()
    assert [(g.physical, g.dpr) for g in geoms] == [
        (Rect(0, 0, 1470, 956), 1.0), (Rect(1470, 0, 1920, 1080), 1.0), (Rect(0, -1080, 1920, 1080), 1.0),
        (Rect(-2560, -484, 2560, 1440), 1.0),
    ]
    assert geom_for_physical_point(100, -100, geoms).screen.name() == "Above"
    assert geom_for_physical_point(-100, 900, geoms).screen.name() == "Left"
    assert geom_for_physical_point(1500, 500, geoms).screen.name() == "TV"
    retina = geoms[0]
    assert retina.to_logical_rect(Rect(100, 100, 200, 50)) == QRectF(100, 100, 200, 50)
    shot = grab_screen(retina)
    assert (shot.width(), shot.height()) == (2940, 1912)  # a Retina screenshot: two pixels per point
    part = crop_physical(shot, retina, Rect(100, 100, 200, 50))
    assert (part.width(), part.height()) == (400, 100)  # Retina detail kept for the model
    above = geoms[2]
    assert above.physical_to_local_logical(Rect(10, -1070, 20, 20)) == QRectF(10, 10, 20, 20)


def test_windows_counts_each_screens_own_pixels(fake_screens, monkeypatch):
    monkeypatch.setattr(desktop, "PHYSICAL_IS_LOGICAL", False)
    monkeypatch.setattr(desktop, "monitors", lambda: [])
    retina, tv, above, left = screen_geoms()
    assert (retina.physical, retina.dpr) == (Rect(0, 0, 2940, 1912), 2.0)
    assert (left.physical, above.physical) == (Rect(-2560, -484, 2560, 1440), Rect(0, -1080, 1920, 1080))
    assert retina.to_logical_rect(Rect(200, 200, 400, 100)) == QRectF(100, 100, 200, 50)
    assert retina.local_logical_to_physical(QRectF(100, 100, 200, 50)) == Rect(200, 200, 400, 100)


def test_a_task_screenshot_across_a_retina_screen_and_another_is_put_together_at_its_size(fake_screens, monkeypatch):
    monkeypatch.setattr(desktop, "PHYSICAL_IS_LOGICAL", True)
    monkeypatch.setattr(desktop, "monitors", lambda: mac.screen_rects(APPKIT_FRAMES))
    area = Rect(1370, 100, 200, 100)  # a window across the Retina display's right edge and the TV
    image = grab_area(area, screen_geoms())
    assert (image.width(), image.height()) == (200, 100)
    assert image.pixelColor(50, 50) == QColor("#ff0000") and image.pixelColor(150, 50) == QColor("#0000ff")
    shot = Shot.of(image, area)
    assert shot.to_screen((150, 50)) == (1520, 150) and shot.box(Rect(1470, 100, 50, 50)) == (100, 0, 50, 50)


def test_a_freeform_snip_on_a_retina_screen_cuts_out_its_retina_pixels(qtbot, monkeypatch):
    monkeypatch.setattr(desktop, "PHYSICAL_IS_LOGICAL", True)
    geom = ScreenGeom(QGuiApplication.primaryScreen(), QRect(0, 0, 400, 300), Rect(0, 0, 400, 300), 1.0)
    snapshot = FakeScreen("Built-in Retina Display", 0, 0, 400, 300, 2.0, "#ffffff").grabWindow(0).toImage()
    assert (snapshot.width(), snapshot.height()) == (800, 600)
    overlay = SelectionOverlay(geom, snapshot, [], "freeform")
    qtbot.addWidget(overlay)
    overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    overlay.show()
    results = []
    overlay.finished.connect(results.append)
    QTest.mousePress(overlay, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(10, 10))
    for point in (QPoint(110, 10), QPoint(110, 60), QPoint(10, 60)):
        overlay.mouseMoveEvent(SimpleNamespace(position=lambda p=point: QPointF(p)))
    QTest.mouseRelease(overlay, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(10, 60))
    (result,) = results
    assert result.kind == "freeform" and result.physical == Rect(10, 10, 100, 50)
    assert result.path.boundingRect() == QRectF(0, 0, 200, 100)  # in the screenshot's pixels: twice the points
    assert overlay._label_text(QRectF(0, 0, 100, 50)) == "200 × 100"
