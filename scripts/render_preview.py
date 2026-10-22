"""Render a static preview of the Glance panel over a mock desktop (used for the README screenshot).

    python scripts/render_preview.py docs/preview.png [--theme light|dark]

Nothing is shown on screen: widgets are laid out with WA_DontShowOnScreen and painted into an image.
"""

# ruff: noqa: I001 - import order matters here: glanceai must be imported before PySide6

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import glanceai  # noqa: F401 - Qt runtime fix before PySide6 loads
from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import QApplication, QWidget

from glanceai.app import apply_theme
from glanceai.capture.models import ScreenCapture
from glanceai.capture.overlay import SelectionOverlay, SnipBar
from glanceai.capture.screens import ScreenGeom, encode_png
from glanceai.config import PanelSettings
from glanceai.geometry import Rect
from glanceai.platform.uia import PointedElement, UIElementInfo
from glanceai.ui.chat_view import MessageWidget
from glanceai.ui.panel import PanelContent

TERMINAL_LINES = [
    ("$ python app.py", "#c8c8c8"),
    ("Traceback (most recent call last):", "#c8c8c8"),
    ('  File "app.py", line 3, in <module>', "#c8c8c8"),
    ("    import requests", "#c8c8c8"),
    ("ModuleNotFoundError: No module named 'requests'", "#ff6b6b"),
]
ANSWER = """The script fails because the **`requests`** package isn't installed in the interpreter you're using.

Install it into the same environment, then run again:

```powershell
python -m pip install requests
python app.py
```

If you use a virtual environment, activate it first (`.venv\\Scripts\\activate`) so `python` and `pip` match."""


def draw_terminal(painter: QPainter, rect: QRectF, title: str) -> None:
    path = QPainterPath()
    path.addRoundedRect(rect, 10, 10)
    painter.fillPath(path, QColor(18, 18, 22, 245))
    painter.fillRect(QRectF(rect.x(), rect.y(), rect.width(), 34), QColor(40, 40, 48))
    painter.setPen(QColor("#9a9aa5"))
    painter.setFont(QFont("Segoe UI", 10))
    painter.drawText(QRectF(rect.x() + 14, rect.y(), rect.width(), 34), Qt.AlignmentFlag.AlignVCenter, title)
    painter.setFont(QFont("Cascadia Mono", 12))
    for i, (line, color) in enumerate(TERMINAL_LINES):
        painter.setPen(QColor(color))
        painter.drawText(QPoint(int(rect.x() + 18), int(rect.y() + 70 + i * 26)), line)


def terminal_capture() -> ScreenCapture:
    image = QImage(720, 200, QImage.Format.Format_ARGB32)
    image.fill(QColor(0, 0, 0, 0))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    draw_terminal(painter, QRectF(0, -34, 720, 234), "")
    painter.end()
    png, width, height = encode_png(image, 1600)
    element = PointedElement(
        point=(0, 0),
        leaf=UIElementInfo(name="ModuleNotFoundError: No module named 'requests'", control_type="Text"),
        target=UIElementInfo(name="Terminal", control_type="Pane", rect=Rect(0, 0, 720, 200)),
        text_at_point="ModuleNotFoundError: No module named 'requests'",
    )
    return ScreenCapture(png, width, height, "element", Rect(0, 0, 720, 200), "WindowsTerminal.exe", "Terminal", element)


def render_panel(width: int, height: int) -> QImage:
    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    host.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    host.resize(width, height)
    content = PanelContent(PanelSettings(width=width), host)
    content.setFixedSize(width, height)
    content.header.model.addItem("Claude Sonnet 5")
    user = MessageWidget("user", "You", [terminal_capture()])
    user.set_user_text("Why does this fail?")
    content.chat.add_message(user)
    reply = MessageWidget("assistant", "Claude Sonnet 5")
    reply.set_markdown(ANSWER, done=True)
    content.chat.add_message(reply)
    content.composer.add_capture(terminal_capture())
    content.composer.set_hotkeys({"region": "Ctrl+Alt+R", "point": "Ctrl+Alt+P", "dictate": "Ctrl+Alt+D"})
    host.show()
    for _ in range(10):
        QApplication.processEvents()
    image = QImage(width * 2, height * 2, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(2.0)
    image.fill(Qt.GlobalColor.transparent)
    content.render(image, QPoint(0, 0), renderFlags=QWidget.RenderFlag.DrawChildren)
    host.hide()
    return image


def main(out: Path, theme: str, *, snip: bool = False) -> None:
    app = QApplication(sys.argv[:1])
    apply_theme(app, theme)
    width, height, panel_w, panel_h = 1280, 820, 440, 780
    if snip:
        image = render_snip(desktop(width, height, 1.0))
    else:
        image = desktop(width, height, 2.0)
        painter = QPainter(image)
        painter.drawImage(QPoint(width - panel_w - 12, 20), render_panel(panel_w, panel_h))
        painter.end()
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(str(out))
    print(f"wrote {out}")
    app.quit()


def desktop(width: int, height: int, dpr: float) -> QImage:
    canvas = QImage(round(width * dpr), round(height * dpr), QImage.Format.Format_ARGB32_Premultiplied)
    canvas.setDevicePixelRatio(dpr)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    gradient = QLinearGradient(0, 0, width, height)
    gradient.setColorAt(0.0, QColor("#1d2b64"))
    gradient.setColorAt(1.0, QColor("#5a3f8c"))
    painter.fillRect(QRectF(0, 0, width, height), gradient)
    draw_terminal(painter, QRectF(60, 150, 900, 300), "Windows Terminal")
    painter.end()
    return canvas


def render_snip(snapshot: QImage) -> QImage:
    """The screenshot bar over a frozen desktop, mid-way through a rectangle selection."""
    snapshot.setDevicePixelRatio(1.0)
    width, height = snapshot.width(), snapshot.height()
    geom = ScreenGeom(QApplication.primaryScreen(), QRect(0, 0, width, height), Rect(0, 0, width, height), 1.0)
    overlay = SelectionOverlay(geom, snapshot, [], "rect")
    overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    overlay.attach_bar(SnipBar("rect", False))
    overlay._drag = QRect(72, 205, 760, 140)  # pretend the user is dragging around the traceback
    overlay.show()
    for _ in range(10):
        QApplication.processEvents()
    image = overlay.grab().toImage()
    overlay.close()
    return image


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", nargs="?", default="docs/preview.png")
    parser.add_argument("--theme", choices=["light", "dark"], default="light")
    parser.add_argument("--snip", action="store_true", help="render the screenshot bar instead of the panel")
    args = parser.parse_args()
    main(Path(args.out), args.theme, snip=args.snip)
