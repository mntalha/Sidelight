"""Map Qt screens to physical pixels, and grab / crop / encode screen images."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QScreen

from sidelight.geometry import Rect
from sidelight.platform import desktop

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScreenGeom:
    """One monitor in both coordinate systems: Qt logical (device-independent) and physical pixels (on a Mac:
    points, the same as Qt's, so ``dpr`` is 1 there)."""

    screen: QScreen
    logical: QRect
    physical: Rect
    dpr: float

    def to_logical_point(self, px: float, py: float) -> QPointF:
        return QPointF(
            self.logical.x() + (px - self.physical.x) / self.dpr,
            self.logical.y() + (py - self.physical.y) / self.dpr,
        )

    def to_logical_rect(self, rect: Rect) -> QRectF:
        """Absolute physical rect -> absolute Qt logical rect (for placing top-level windows)."""
        top_left = self.to_logical_point(rect.x, rect.y)
        return QRectF(top_left.x(), top_left.y(), rect.w / self.dpr, rect.h / self.dpr)

    def physical_to_local_logical(self, rect: Rect) -> QRectF:
        """Absolute physical rect -> logical rect relative to this screen's top-left (overlay coordinates)."""
        return QRectF(
            (rect.x - self.physical.x) / self.dpr,
            (rect.y - self.physical.y) / self.dpr,
            rect.w / self.dpr,
            rect.h / self.dpr,
        )

    def local_logical_to_physical(self, rect: QRect | QRectF) -> Rect:
        """Overlay-local logical rect -> absolute physical rect, clipped to this screen."""
        r = QRectF(rect)
        physical = Rect.from_ltrb(
            round(self.physical.x + r.left() * self.dpr),
            round(self.physical.y + r.top() * self.dpr),
            round(self.physical.x + r.right() * self.dpr),
            round(self.physical.y + r.bottom() * self.dpr),
        )
        return physical.intersected(self.physical) or self.physical


def screen_geoms() -> list[ScreenGeom]:
    monitors = desktop.monitors()
    result = []
    for screen in QGuiApplication.screens():
        g = screen.geometry()
        # On a Mac the desktop counts in points, as Qt does: "physical" is logical there (a Retina screenshot still
        # has two pixels per point, which crop_physical scales for).
        dpr = 1.0 if desktop.PHYSICAL_IS_LOGICAL else (screen.devicePixelRatio() or 1.0)
        # Qt keeps each screen's native top-left as its logical top-left, so match monitors on that corner.
        physical = next((m.rect for m in monitors if (m.rect.x, m.rect.y) == (g.x(), g.y())), None)
        if physical is None:
            physical = Rect(g.x(), g.y(), round(g.width() * dpr), round(g.height() * dpr))
        result.append(ScreenGeom(screen, QRect(g), physical, dpr))
    return result


def _distance(rect: Rect, x: int, y: int) -> int:
    dx = max(rect.x - x, 0, x - rect.right + 1)
    dy = max(rect.y - y, 0, y - rect.bottom + 1)
    return dx * dx + dy * dy


def geom_for_physical_point(x: int, y: int, geoms: list[ScreenGeom] | None = None) -> ScreenGeom | None:
    geoms = screen_geoms() if geoms is None else geoms
    for geom in geoms:
        if geom.physical.contains(x, y):
            return geom
    return min(geoms, key=lambda g: _distance(g.physical, x, y)) if geoms else None


def grab_screen(geom: ScreenGeom) -> QImage:
    """Screenshot of a whole monitor in physical pixels."""
    image = geom.screen.grabWindow(0).toImage()
    image.setDevicePixelRatio(1.0)
    return image


def crop_physical(image: QImage, geom: ScreenGeom, rect: Rect) -> QImage:
    """Crop the absolute physical ``rect`` out of a :func:`grab_screen` image of ``geom``."""
    sx = image.width() / max(1, geom.physical.w)  # 1.0 unless the grab came back at another scale
    sy = image.height() / max(1, geom.physical.h)
    local = Rect.from_ltrb(
        round((rect.x - geom.physical.x) * sx),
        round((rect.y - geom.physical.y) * sy),
        round((rect.right - geom.physical.x) * sx),
        round((rect.bottom - geom.physical.y) * sy),
    )
    bounds = Rect(0, 0, image.width(), image.height())
    clipped = local.intersected(bounds) or bounds
    return image.copy(QRect(clipped.x, clipped.y, clipped.w, clipped.h))


def encode_png(image: QImage, max_side: int) -> tuple[bytes, int, int]:
    """PNG-encode, downscaling so the longest side is at most ``max_side`` (keeps token usage sane)."""
    if max_side > 0 and max(image.width(), image.height()) > max_side:
        image = image.scaled(
            max_side,
            max_side,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    buffer.close()
    return bytes(data.data()), image.width(), image.height()
