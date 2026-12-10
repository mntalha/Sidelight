"""Icons drawn at runtime: Segoe Fluent/MDL2 glyphs and the Sidelight logo (no binary assets needed).

On Windows the icons are glyphs of the Segoe Fluent Icons (Windows 11) or Segoe MDL2 Assets (Windows 10) font.
Elsewhere (macOS, Linux), or without those fonts, they are the matching Fluent UI System Icons, drawn from the
paths in :mod:`sidelight.ui.fluent_icons`, in the same colours and sizes.

To add an icon: add its glyph to :data:`GLYPHS` (the character from the Segoe font), and the path of the closest
Fluent UI System Icon (20 px, regular) to ``FLUENT_ICONS`` in :mod:`sidelight.ui.fluent_icons` under the same name.
"""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QAbstractButton, QLabel, QWidget

from sidelight.ui.fluent_icons import FLUENT_ICONS
from sidelight.ui.theme import PALETTE

_GLYPH_PROPERTY = "sidelightGlyph"

GLYPHS = {
    "add": "\ue710",
    "close": "\ue711",
    "more": "\ue712",
    "settings": "\ue713",
    "pin": "\ue718",
    "unpin": "\ue77a",
    "chevron_left": "\ue76b",
    "chevron_right": "\ue76c",
    "chevron_down": "\ue70d",
    "send": "\ue724",
    "stop": "\ue71a",
    "copy": "\ue8c8",
    "region": "\ue8b3",
    "point": "\ue7c9",
    "camera": "\ue722",
    "mic": "\ue720",
    "mic_on": "\uec71",
    "globe": "\ue774",
    "fill": "\ue8ac",  # a text box with a cursor
    "place": "\ue707",  # see FLUENT_ONLY
    "displays": "\uebc6",
    "move": "\ue7c2",
    "snip_rect": "\uf407",
    "snip_free": "\uf408",
    "snip_window": "\ue737",
    "snip_screen": "\ue7f4",
    "bolt": "\ue945",
    "warning": "\ue7ba",
    "check": "\ue73e",
    "person": "\ue77b",
    "refresh": "\ue72c",
    "agent": "\ue99a",  # a robot: Sidelight doing a task itself
    "terminal": "\ue756",  # a command prompt: Run, and a command's output
    "layers": "\ue81e",  # stacked sheets: environments (sets of values)
    "shield": "\uea18",
    "key": "\ue8d7",
    "history": "\ue81c",  # a clock with a back arrow: earlier conversations
    "chat": "\ue8f2",  # speech bubbles: a conversation
    "delete": "\ue74d",  # a bin
    "apply": "\ue821",  # a briefcase: Autofill a job application
}
# Glyphs that only Segoe Fluent Icons (Windows 11) has, with a Segoe MDL2 Assets (Windows 10) stand-in.
FLUENT_ONLY = {"place": ("\uf272", "\ue707")}  # target with an arrow / map pin
# The part of a Fluent icon's 20 x 20 grid that matches a Segoe glyph's square: the icons then look as large.
FLUENT_VIEW = QRectF(1, 1, 18, 18)


def glyph_char(name: str) -> str:
    if name in FLUENT_ONLY:
        fluent, mdl2 = FLUENT_ONLY[name]
        return fluent if icon_family() == "Segoe Fluent Icons" else mdl2
    return GLYPHS[name]


@lru_cache(maxsize=1)
def icon_family() -> str:
    families = set(QFontDatabase.families())
    return next((f for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets") if f in families), "")


def glyph_pixmap(name: str, color: str | None = None, size: int = 16, dpr: float = 2.0) -> QPixmap:
    color = color or PALETTE.text_dim
    pixmap = QPixmap(round(size * dpr), round(size * dpr))
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    family = icon_family()
    if family:
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        font = QFont(family)
        font.setPixelSize(size)
        painter.setFont(font)
        painter.setPen(QColor(color))
        painter.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, glyph_char(name))
        painter.end()
    else:
        draw_fluent(pixmap, name, color, size)
    return pixmap


def fluent_svg(name: str, color: str) -> str:
    """The Fluent UI System Icon for glyph ``name`` as an SVG document in ``color``; "" when there's none."""
    icon = FLUENT_ICONS.get(name)
    if icon is None:
        return ""
    tint = QColor(color)
    return (
        '<svg width="20" height="20" viewBox="0 0 20 20" xmlns="http://www.w3.org/2000/svg">'
        f'<path d="{icon[1]}" fill="{tint.name()}" fill-opacity="{tint.alphaF():.3f}"/></svg>'
    )


@lru_cache(maxsize=512)
def _fluent_renderer(name: str, color: str) -> QSvgRenderer | None:
    svg = fluent_svg(name, color)
    if not svg:
        return None
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    renderer.setViewBox(FLUENT_VIEW)
    return renderer if renderer.isValid() else None


def draw_fluent(pixmap: QPixmap, name: str, color: str, size: int) -> bool:
    """Draw glyph ``name`` as its Fluent UI System Icon, ``size`` logical px square, into ``pixmap``."""
    renderer = _fluent_renderer(name, color)
    if renderer is None:
        return False
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return True


def glyph_icon(name: str, color: str | None = None, size: int = 16) -> QIcon:
    return QIcon(glyph_pixmap(name, color, size))


def set_glyph(widget: QWidget, name: str, role: str = "text_dim", size: int = 16) -> None:
    """Give a button (icon) or label (pixmap) a glyph tinted with a palette role; re-tinted on theme change."""
    widget.setProperty(_GLYPH_PROPERTY, f"{name}|{role}|{size}")
    color = getattr(PALETTE, role)
    if isinstance(widget, QLabel):
        widget.setPixmap(glyph_pixmap(name, color, size))
    elif isinstance(widget, QAbstractButton):
        widget.setIcon(glyph_icon(name, color, size))


def refresh_glyphs(root: QWidget) -> None:
    """Re-render every glyph set with :func:`set_glyph` under ``root`` using the current palette."""
    for widget in [root, *root.findChildren(QWidget)]:
        spec = widget.property(_GLYPH_PROPERTY)
        if isinstance(spec, str) and spec.count("|") == 2:
            name, role, size = spec.split("|")
            set_glyph(widget, name, role, int(size))


def logo_pixmap(size: int = 64, dpr: float = 2.0) -> QPixmap:
    """Sidelight's logo: a rounded gradient tile with a screen whose side panel is lit, light falling across it
    from the side (the helper at the side of your screen)."""
    pixmap = QPixmap(round(size * dpr), round(size * dpr))
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    s = float(size)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    gradient = QLinearGradient(0, 0, s, s)
    gradient.setColorAt(0.0, QColor("#4f8dff"))
    gradient.setColorAt(1.0, QColor("#9a6bff"))
    tile = QPainterPath()
    tile.addRoundedRect(QRectF(0, 0, s, s), s * 0.28, s * 0.28)
    painter.fillPath(tile, gradient)
    screen = QRectF(s * 0.17, s * 0.25, s * 0.66, s * 0.50)
    light = QLinearGradient(screen.left(), 0, screen.right(), 0)
    light.setColorAt(0.0, QColor(255, 255, 255, 0))
    light.setColorAt(1.0, QColor(255, 255, 255, 110))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(light)
    painter.drawRoundedRect(screen, s * 0.07, s * 0.07)
    painter.setPen(QPen(QColor("white"), max(1.2, s * 0.065)))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(screen, s * 0.07, s * 0.07)
    panel = QRectF(screen.right() - s * 0.20, screen.top() + s * 0.08, s * 0.12, screen.height() - s * 0.16)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("white"))
    painter.drawRoundedRect(panel, s * 0.035, s * 0.035)
    painter.end()
    return pixmap


def app_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        icon.addPixmap(logo_pixmap(size, 1.0))
    return icon


def menu_bar_icon() -> QIcon:
    """The logo as a Mac's menu bar wants it: a black shape that macOS tints for a light or dark menu bar (a
    "template" image): the screen with its lit side panel."""
    icon = QIcon()
    for dpr in (1.0, 2.0):
        s = 18.0
        pixmap = QPixmap(round(s * dpr), round(s * dpr))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        screen = QRectF(1.5, 3.5, 15.0, 11.0)
        painter.setPen(QPen(QColor("black"), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(screen, 2.0, 2.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("black"))
        painter.drawRoundedRect(QRectF(screen.right() - 5.0, screen.top() + 2.25, 2.75, screen.height() - 4.5), 1, 1)
        painter.end()
        icon.addPixmap(pixmap)
    icon.setIsMask(True)
    return icon


def tray_icon() -> QIcon:
    """The icon in the notification area (Windows, Linux) or in the menu bar (a Mac)."""
    return menu_bar_icon() if sys.platform == "darwin" else app_icon()


def write_glyph_file(name: str, color: str, size: int, folder: Path) -> str:
    """Save a glyph as PNG (for stylesheet ``image: url(...)``); returns a QSS-friendly path."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{color.lstrip('#')}-{size}.png"
    if not path.exists():
        glyph_pixmap(name, color, size, 2.0).save(str(path))
    return path.as_posix()
