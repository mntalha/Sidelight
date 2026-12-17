"""Render a static preview of the Sidelight panel over a mock desktop (used for the README screenshot).

    python scripts/render_preview.py docs/preview.png [--theme light|dark] [--snip | --guide | --displays]

Nothing is shown on screen: widgets are laid out with WA_DontShowOnScreen and painted into an image. Nothing is
written to your settings folder either: the script uses a temporary one.
"""

# ruff: noqa: I001, E402 - order matters here: a temporary settings folder, then sidelight before PySide6

from __future__ import annotations

import argparse
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

_HOME = tempfile.mkdtemp(prefix="sidelight-preview-")
os.environ.setdefault("SIDELIGHT_HOME", _HOME)
atexit.register(shutil.rmtree, _HOME, ignore_errors=True)

import sidelight  # noqa: F401 - Qt runtime fix before PySide6 loads
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from sidelight.app import apply_theme
from sidelight.capture.models import ScreenCapture
from sidelight.capture.overlay import SelectionOverlay, SnipBar
from sidelight.capture.screens import ScreenGeom, encode_png
from sidelight.config import PanelSettings
from sidelight.geometry import Rect
from sidelight.platform.uia import PointedElement, UIElementInfo
from sidelight.ui.chat_view import MessageWidget
from sidelight.ui.guide import GuideBar, GuideCanvas, GuideScene, GuideSource, bar_origin, guide_path
from sidelight.ui.panel import PanelContent, SidelightPanel
from sidelight.ui.theme import mono_font, ui_font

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
MAC_ANSWER = """The script fails because the **`requests`** package isn't installed in the interpreter you're using.

Install it into the same environment, then run again:

```bash
python3 -m pip install requests
python3 app.py
```

If you use a virtual environment, activate it first (`source .venv/bin/activate`) so `python3` and `pip` match."""
if sys.platform != "win32":  # what the same answer looks like on a Mac (and Linux)
    ANSWER = MAC_ANSWER
TERMINAL_APP, TERMINAL_TITLE = ("WindowsTerminal.exe", "Windows Terminal") if sys.platform == "win32" else ("Terminal", "Terminal")


def draw_terminal(painter: QPainter, rect: QRectF, title: str) -> None:
    path = QPainterPath()
    path.addRoundedRect(rect, 10, 10)
    painter.fillPath(path, QColor(18, 18, 22, 245))
    painter.fillRect(QRectF(rect.x(), rect.y(), rect.width(), 34), QColor(40, 40, 48))
    painter.setPen(QColor("#9a9aa5"))
    painter.setFont(ui_font(10))
    painter.drawText(QRectF(rect.x() + 14, rect.y(), rect.width(), 34), Qt.AlignmentFlag.AlignVCenter, title)
    painter.setFont(mono_font(12))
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
    return ScreenCapture(png, width, height, "element", Rect(0, 0, 720, 200), TERMINAL_APP, "Terminal", element)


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


def main(out: Path, theme: str, *, snip: bool = False, guide: bool = False, displays: bool = False) -> None:
    app = QApplication(sys.argv[:1])
    apply_theme(app, theme)
    width, height, panel_w, panel_h = 1280, 820, 440, 780
    if displays:
        image = render_displays_menu()
    elif snip:
        image = render_snip(desktop(width, height, 1.0))
    elif guide:
        image = render_guide(width, height, panel_w, panel_h)
    else:
        image = desktop(width, height, 2.0)
        painter = QPainter(image)
        painter.drawImage(QPoint(width - panel_w - 12, 20), render_panel(panel_w, panel_h))
        painter.end()
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(str(out))
    print(f"wrote {out}")
    app.quit()


def desktop(width: int, height: int, dpr: float, *, terminal: bool = True) -> QImage:
    canvas = QImage(round(width * dpr), round(height * dpr), QImage.Format.Format_ARGB32_Premultiplied)
    canvas.setDevicePixelRatio(dpr)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    gradient = QLinearGradient(0, 0, width, height)
    gradient.setColorAt(0.0, QColor("#1d2b64"))
    gradient.setColorAt(1.0, QColor("#5a3f8c"))
    painter.fillRect(QRectF(0, 0, width, height), gradient)
    if terminal:
        draw_terminal(painter, QRectF(60, 150, 900, 300), TERMINAL_TITLE)
    painter.end()
    return canvas


SETTINGS_FIELDS = [("Server address", "https://sync.contoso.com"), ("Timeout (seconds)", ""), ("Retries", "3")]
GUIDE_QUESTION = "Uploads keep failing on hotel Wi-Fi. What timeout should I use?"
GUIDE_ANSWER = (
    "Slow networks need more time per request. Give each one **30 seconds** before it times out:\n\n"
    "```text\n30\n```\n\nRetries can stay at 3."
)


def draw_settings_window(painter: QPainter, rect: QRectF) -> dict[str, QRectF]:
    """A mock app settings dialog; returns the text boxes by label."""
    path = QPainterPath()
    path.addRoundedRect(rect, 8, 8)
    painter.fillPath(path.translated(0, 6), QColor(0, 0, 0, 60))
    painter.fillPath(path, QColor("#ffffff"))
    painter.fillRect(QRectF(rect.x(), rect.y() + 8, rect.width(), 34), QColor("#f3f3f3"))
    painter.fillRect(QRectF(rect.x() + 8, rect.y(), rect.width() - 16, 8), QColor("#f3f3f3"))
    painter.setPen(QColor("#333333"))
    painter.setFont(ui_font(10))
    painter.drawText(QRectF(rect.x() + 16, rect.y(), rect.width(), 42), Qt.AlignmentFlag.AlignVCenter, "Contoso Sync · Settings")
    heading = ui_font(14)
    heading.setWeight(QFont.Weight.DemiBold)
    painter.setFont(heading)
    painter.drawText(QPointF(rect.x() + 28, rect.y() + 82), "Connection")
    fields = {}
    for row, (label, value) in enumerate(SETTINGS_FIELDS):
        y = rect.y() + 110 + row * 70
        painter.setPen(QColor("#444444"))
        painter.setFont(ui_font(10))
        painter.drawText(QPointF(rect.x() + 28, y + 18), label)
        box = QRectF(rect.x() + 28, y + 26, rect.width() - 56, 32)
        painter.setPen(QPen(QColor("#8a8a8a"), 1))
        painter.setBrush(QColor("#ffffff"))
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(QColor("#1f1f1f"))
        painter.drawText(box.adjusted(10, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, value)
        fields[label] = box
    for index, (text, primary) in enumerate((("Save", True), ("Cancel", False))):
        button = QRectF(rect.right() - 220 + index * 104, rect.bottom() - 52, 92, 32)
        painter.setPen(QPen(QColor("#0f6cbd" if primary else "#8a8a8a"), 1))
        painter.setBrush(QColor("#0f6cbd" if primary else "#ffffff"))
        painter.drawRoundedRect(button, 4, 4)
        painter.setPen(QColor("#ffffff" if primary else "#1f1f1f"))
        painter.drawText(button, Qt.AlignmentFlag.AlignCenter, text)
    return fields


def render_guide(width: int, height: int, panel_w: int, panel_h: int) -> QImage:
    """"Show where this goes": the line from a reply's code block to the box it belongs in, with the action bar."""
    image = desktop(width, height, 2.0, terminal=False)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    target = draw_settings_window(painter, QRectF(70, 150, 560, 420))["Timeout (seconds)"]

    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    host.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    host.resize(panel_w, panel_h)
    content = PanelContent(PanelSettings(width=panel_w), host)
    content.setFixedSize(panel_w, panel_h)
    content.header.model.addItem("Claude Sonnet 5")
    user = MessageWidget("user", "You")
    user.set_user_text(GUIDE_QUESTION)
    content.chat.add_message(user)
    reply = MessageWidget("assistant", "Claude Sonnet 5", placeable=True)
    reply.set_markdown(GUIDE_ANSWER, done=True)
    content.chat.add_message(reply)
    content.composer.set_hotkeys({"region": "Ctrl+Alt+R", "point": "Ctrl+Alt+P", "dictate": "Ctrl+Alt+D"})
    content.status.setText("Showing where it goes. Use the bar next to the highlight.")
    content.status.setVisible(True)
    host.show()
    for _ in range(10):
        QApplication.processEvents()
    panel_origin = QPoint(width - panel_w - 12, 20)
    content.render(painter, panel_origin, renderFlags=QWidget.RenderFlag.DrawChildren)
    link = reply.body.document().find("Show where")
    link.setPosition(link.selectionStart())
    anchor = reply.body.viewport().mapTo(content, reply.body.cursorRect(link).center()) + panel_origin
    host.hide()

    geom = ScreenGeom(QApplication.primaryScreen(), QRect(0, 0, width, height), Rect(0, 0, width, height), 1.0)
    place = Rect(round(target.x()), round(target.y()), round(target.width()), round(target.height()))
    source = GuideSource((anchor.x() - 6, anchor.y()), (panel_origin.x() - 3, anchor.y()))
    scene = GuideScene(place, guide_path(source, place), progress=1.0, pulse=0.3)
    canvas = GuideCanvas(geom, scene)
    canvas.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    canvas.render(painter, QPoint(0, 0), renderFlags=QWidget.RenderFlag.DrawChildren)
    bar = GuideBar()
    bar.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    bar.set_content(
        where="The Timeout (seconds) box in Contoso Sync",
        why="It sets how long each request may take, in seconds.",
        hint="",
        can_put=True,
        has_next=True,
        preview="30",
    )
    bar.adjustSize()
    bar.render(painter, bar_origin(QRectF(target), bar.size(), QRect(0, 0, width, height), gap=4))
    painter.end()
    canvas.close()
    bar.close()
    return image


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


def render_displays_menu() -> QImage:
    """The header's displays menu (it lists this computer's monitors)."""
    panel = SidelightPanel(PanelSettings())
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    menu = QMenu()
    panel.build_display_menu(menu)
    menu.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    menu.adjustSize()
    menu.show()
    for _ in range(10):
        QApplication.processEvents()
    image = menu.grab().toImage()
    menu.close()
    panel.close()
    return image


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", nargs="?", default="docs/preview.png")
    parser.add_argument("--theme", choices=["light", "dark"], default="light")
    parser.add_argument("--snip", action="store_true", help="render the screenshot bar instead of the panel")
    parser.add_argument("--guide", action="store_true", help='render "Show where this goes" pointing at a text box')
    parser.add_argument("--displays", action="store_true", help="render the displays menu (this computer's monitors)")
    args = parser.parse_args()
    main(Path(args.out), args.theme, snip=args.snip, guide=args.guide, displays=args.displays)
