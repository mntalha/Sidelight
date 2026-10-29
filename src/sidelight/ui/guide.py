"""Point at where something goes: a pulsing highlight around the place, a line to it from Sidelight, and a small bar
to act on it (Put it here / Other place / Copy / close). For a step such as "Click the Create collection button" it
points at that button instead ("Click here"), and stops once the user has clicked it.

The drawing layer is one click-through window per monitor that never takes focus, so the user can keep working (and
click into the highlighted place) while it is shown. The bar doesn't take focus either: clicking "Put it here" leaves
the caret the user placed in the target app where it is. People watching a screen share see both; Sidelight's own
screenshots never do (see :mod:`sidelight.ui.capture_shield`).
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sidelight.capture.screens import ScreenGeom, geom_for_physical_point, screen_geoms
from sidelight.geometry import Rect
from sidelight.platform import win32
from sidelight.ui.capture_shield import shield
from sidelight.ui.icons import set_glyph

LINE_COLOR = QColor("#2f7cf6")
HALO_COLOR = QColor(255, 255, 255, 215)
DRAW_IN_MS = 420
PULSE_S = 1.4
TICK_MS = 40
BAR_WIDTH = 360
NOTE_MAX_WIDTH = 420
REVIEW_PREVIEW = (14, 1200)  # lines, characters of a suggestion shown for the user to check


def edge_point(rect: Rect, toward: tuple[float, float], margin: float = 0.0) -> tuple[float, float]:
    """The point on the border of ``rect`` closest to ``toward``, pushed ``margin`` px outwards."""
    tx, ty = toward
    left, top, right, bottom = rect.x, rect.y, rect.right, rect.bottom
    x, y = min(max(tx, left), right), min(max(ty, top), bottom)
    if left < tx < right and top < ty < bottom:  # inside: the nearest side
        sides = {(left, ty): tx - left, (right, ty): right - tx, (tx, top): ty - top, (tx, bottom): bottom - ty}
        x, y = min(sides, key=sides.get)
    nx = -1 if x <= left else 1 if x >= right else 0
    ny = -1 if y <= top else 1 if y >= bottom else 0
    length = math.hypot(nx, ny) or 1.0
    return x + nx * margin / length, y + ny * margin / length


def curve(start: tuple[float, float], end: tuple[float, float], samples: int = 48) -> list[tuple[float, float]]:
    """A smooth S-curve from ``start`` to ``end`` that leaves and arrives along the main direction of travel."""
    (sx, sy), (ex, ey) = start, end
    dx, dy = ex - sx, ey - sy
    if abs(dx) >= abs(dy):
        c1, c2 = (sx + dx * 0.5, sy), (ex - dx * 0.5, ey)
    else:
        c1, c2 = (sx, sy + dy * 0.5), (ex, ey - dy * 0.5)
    points = []
    for i in range(samples + 1):
        t = i / samples
        u = 1 - t
        a, b, c, d = u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t
        points.append((a * sx + b * c1[0] + c * c2[0] + d * ex, a * sy + b * c1[1] + c * c2[1] + d * ey))
    return points


def bar_origin(target: QRectF, size: QSize, area: QRect, gap: float = 10) -> QPoint:
    """Top-left corner for the action bar: below the place, else above it, else over its top; always inside ``area``."""
    width, height = size.width(), size.height()
    left, top = area.x(), area.y()
    right, bottom = area.x() + area.width(), area.y() + area.height()
    if target.bottom() + gap + height <= bottom:
        y = target.bottom() + gap
    elif target.top() - gap - height >= top:
        y = target.top() - gap - height
    else:
        y = target.top() + gap
    x = min(max(target.left(), left), right - width)
    y = min(max(y, top), bottom - height)
    return QPoint(round(x), round(y))


@dataclass(frozen=True)
class GuideSource:
    """Where the line starts, in physical pixels: the spot the user clicked, and where the line leaves the panel."""

    point: tuple[float, float]
    exit: tuple[float, float] | None = None


def guide_path(source: GuideSource, target: Rect) -> list[tuple[float, float]]:
    """Straight from the click to the panel's edge (so it doesn't cross the chat), then a curve to the place."""
    px, py = source.point
    if target.contains(round(px), round(py)):
        return []
    lead: list[tuple[float, float]] = []
    start = source.point
    if source.exit is not None:
        start = source.exit
        steps = 12
        lead = [(px + (start[0] - px) * i / steps, py + (start[1] - py) * i / steps) for i in range(steps)]
    return lead + curve(start, edge_point(target, start, 9))


@dataclass
class GuideScene:
    """What the canvases draw, in physical pixels."""

    target: Rect | None = None
    points: list[tuple[float, float]] = field(default_factory=list)
    progress: float = 1.0  # how much of the line is drawn (it draws itself in when shown)
    pulse: float = 0.0  # 0..1, the ring around the place

    def bounds(self, pad: int = 40) -> Rect | None:
        xs = [x for x, _ in self.points]
        ys = [y for _, y in self.points]
        if self.target is not None:
            xs += [self.target.x, self.target.right]
            ys += [self.target.y, self.target.bottom]
        if not xs:
            return None
        return Rect.from_ltrb(min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)


class GuideCanvas(QWidget):
    """One monitor's drawing layer."""

    def __init__(self, geom: ScreenGeom, scene: GuideScene) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.geom = geom
        self.scene = scene
        self.winId()
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(geom.screen)
        self.setGeometry(geom.logical)

    def to_local(self, x: float, y: float) -> QPointF:
        return QPointF((x - self.geom.physical.x) / self.geom.dpr, (y - self.geom.physical.y) / self.geom.dpr)

    def target_box(self) -> QRectF | None:
        target = self.scene.target
        if target is None:
            return None
        return QRectF(self.to_local(target.x, target.y), self.to_local(target.right, target.bottom)).adjusted(-5, -5, 5, 5)

    def pulse_region(self) -> QRect | None:
        box = self.target_box()
        return box.adjusted(-24, -24, 24, 24).toAlignedRect() if box is not None else None

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_line(painter)
        self._paint_target(painter)
        painter.end()

    def _paint_line(self, painter: QPainter) -> None:
        points = self.scene.points
        if len(points) < 2:
            return
        count = max(2, math.ceil(len(points) * self.scene.progress))
        local = [self.to_local(x, y) for x, y in points[:count]]
        path = QPainterPath(local[0])
        for point in local[1:]:
            path.lineTo(point)
        cap, join = Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(HALO_COLOR, 7, Qt.PenStyle.SolidLine, cap, join))
        painter.drawPath(path)
        painter.setPen(QPen(LINE_COLOR, 3, Qt.PenStyle.SolidLine, cap, join))
        painter.drawPath(path)
        painter.setPen(QPen(HALO_COLOR, 2))
        painter.setBrush(LINE_COLOR)
        painter.drawEllipse(local[0], 5, 5)
        if count == len(points):  # arrowhead once the line has arrived
            tip, back = local[-1], local[max(0, len(local) - 4)]
            angle = math.atan2(tip.y() - back.y(), tip.x() - back.x())
            size = 13
            head = QPolygonF(
                [
                    tip,
                    QPointF(tip.x() - size * math.cos(angle - 0.45), tip.y() - size * math.sin(angle - 0.45)),
                    QPointF(tip.x() - size * math.cos(angle + 0.45), tip.y() - size * math.sin(angle + 0.45)),
                ]
            )
            painter.setPen(QPen(HALO_COLOR, 2, Qt.PenStyle.SolidLine, cap, join))
            painter.setBrush(LINE_COLOR)
            painter.drawPolygon(head)

    def _paint_target(self, painter: QPainter) -> None:
        box = self.target_box()
        if box is None or not box.intersects(QRectF(self.rect())):
            return
        pulse = self.scene.pulse
        ring = box.adjusted(-4 - 14 * pulse, -4 - 14 * pulse, 4 + 14 * pulse, 4 + 14 * pulse)
        fading = QColor(LINE_COLOR)
        fading.setAlpha(round(170 * (1 - pulse)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(fading, 2))
        painter.drawRoundedRect(ring, 10, 10)
        painter.setPen(QPen(HALO_COLOR, 7))
        painter.drawRoundedRect(box, 8, 8)
        fill = QColor(LINE_COLOR)
        fill.setAlpha(30)
        painter.setBrush(fill)
        painter.setPen(QPen(LINE_COLOR, 3))
        painter.drawRoundedRect(box, 8, 8)


class GuideBar(QWidget):
    """The small bar next to the place."""

    put_clicked = Signal()
    next_clicked = Signal()
    copy_clicked = Signal()
    close_clicked = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 18)  # room for the shadow
        frame = QFrame()
        frame.setObjectName("SnipBar")
        outer.addWidget(frame)
        shadow = QGraphicsDropShadowEffect(frame)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 90))
        frame.setGraphicsEffect(shadow)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 10, 8, 12)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        icon = QLabel()
        set_glyph(icon, "place", "accent", 16)
        top.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        font = self.title.font()
        font.setBold(True)
        self.title.setFont(font)
        top.addWidget(self.title, 1)
        self.close_button = QToolButton()
        set_glyph(self.close_button, "close", "text_dim", 12)
        self.close_button.setToolTip("Stop pointing")
        self.close_button.setAccessibleName("Stop pointing")
        self.close_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_button.clicked.connect(self.close_clicked)
        top.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)
        self.why = QLabel()
        self.why.setObjectName("Dim")
        self.why.setWordWrap(True)
        self.why.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.why)
        self.hint = QLabel()
        self.hint.setObjectName("Faint")
        self.hint.setWordWrap(True)
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.hint)
        self.preview = QLabel()  # exactly what "Put it here" will paste
        self.preview.setObjectName("Chip")
        self.preview.setWordWrap(True)
        self.preview.setTextFormat(Qt.TextFormat.PlainText)
        self.preview.setContentsMargins(8, 5, 8, 5)
        mono = QFont("Cascadia Mono")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSizeF(self.preview.font().pointSizeF() * 0.95)
        self.preview.setFont(mono)
        layout.addWidget(self.preview)
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.put_button = QPushButton("Put it here")
        self.put_button.setDefault(True)  # the accent button
        self.next_button = QPushButton("Other place")
        self.copy_button = QPushButton("Copy")
        for button, signal in (
            (self.put_button, self.put_clicked),
            (self.next_button, self.next_clicked),
            (self.copy_button, self.copy_clicked),
        ):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(signal)
            bold = QFont(button.font())
            bold.setBold(True)  # the accent (default) button is bold; size every button for that
            button.setMinimumWidth(QFontMetrics(bold).horizontalAdvance(button.text()) + 30)
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.setFixedWidth(BAR_WIDTH)

    def set_content(
        self,
        *,
        where: str,
        why: str,
        hint: str,
        can_put: bool,
        has_next: bool,
        preview: str = "",
        click: bool = False,
        full_preview: bool = False,
    ) -> None:
        """``click``: the place is a control to click, so there's nothing to put there or copy. ``full_preview``: show
        (nearly) all of the text, for a suggestion the user has to check before it goes in."""
        self.title.setText(f"{'Click here' if click else 'Goes here'}: {where}")
        self.why.setText(why)
        self.why.setVisible(bool(why))
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))
        self.preview.setText(preview_text(preview, *REVIEW_PREVIEW) if full_preview else preview_text(preview))
        self.preview.setVisible(bool(preview.strip()) and can_put and not click)
        self.put_button.setVisible(can_put and not click)
        self.next_button.setVisible(has_next)
        self.copy_button.setVisible(not click)
        self.copy_button.setDefault(not can_put)
        self.adjustSize()


def preview_text(text: str, lines: int = 3, chars: int = 180) -> str:
    """The start of the text to paste, as shown in the bar."""
    rows = text.strip().splitlines()
    shown = "\n".join(rows[:lines])
    if len(shown) > chars:
        shown = shown[:chars].rstrip() + " …"
    elif len(rows) > lines:
        shown += "\n…"
    if len(shown) < len(text.strip()) and (lines, chars) == REVIEW_PREVIEW:
        shown += f" ({len(text.strip()):,} characters in all)"
    return shown


class ProgressNote(QWidget):
    """A small note at the top of the window Sidelight is looking at: what it's doing, and for how long. It takes no
    focus or clicks, and it's hidden from Sidelight's own screenshots, so it never ends up in what the model sees."""

    def __init__(self, *, geoms: Callable[[], list[ScreenGeom]] = screen_geoms) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._geoms = geoms
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 18)  # room for the shadow
        frame = QFrame()
        frame.setObjectName("SnipBar")
        outer.addWidget(frame)
        shadow = QGraphicsDropShadowEffect(frame)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 3)
        shadow.setColor(QColor(0, 0, 0, 80))
        frame.setGraphicsEffect(shadow)
        row = QHBoxLayout(frame)
        row.setContentsMargins(12, 8, 14, 8)
        row.setSpacing(8)
        icon = QLabel()
        set_glyph(icon, "place", "accent", 16)
        row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        self.label = QLabel()
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        self.label.setMaximumWidth(NOTE_MAX_WIDTH)
        row.addWidget(self.label, 1)
        self._text = ""
        self._area: Rect | None = None
        self._started = 0.0
        self._ticker = QTimer(self)
        self._ticker.setInterval(1000)
        self._ticker.timeout.connect(self._refresh)
        self._hider = QTimer(self)
        self._hider.setSingleShot(True)
        self._hider.timeout.connect(self.hide)

    def show_on(self, area: Rect | None, text: str) -> None:
        """Show ``text`` at the top of ``area`` (a window, physical pixels; None: the screen with the mouse), with the
        seconds since the note first showed."""
        self._hider.stop()
        if not self.isVisible():
            self._started = time.monotonic()
        self._area = area
        self._ticker.start()
        self.set_text(text)
        if not self.isVisible():
            self.show()
            shield.track(self)

    def set_text(self, text: str) -> None:
        self._text = text
        self._refresh()

    def finish(self, text: str = "", ms: int = 0) -> None:
        """Done: hide, or show ``text`` (a problem) for ``ms`` first."""
        self._ticker.stop()
        if not text or not ms:
            self.hide()
            return
        self._text = text
        self.label.setText(text)
        self._fit()
        if not self.isVisible():
            self.show()
            shield.track(self)
        self._hider.start(ms)

    def _refresh(self) -> None:
        seconds = int(time.monotonic() - self._started)
        busy = self._ticker.isActive() and seconds >= 2
        self.label.setText(f"{self._text}  {seconds} s" if busy else self._text)
        self._fit()

    def _fit(self) -> None:
        self.adjustSize()
        area = self._area
        geom = geom_for_physical_point(*area.center, self._geoms()) if area is not None else None
        if geom is not None:
            box = geom.to_logical_rect(area)
            available = geom.screen.availableGeometry()
            x, y = round(box.center().x() - self.width() / 2), round(box.top()) + 4
        else:
            screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            available = screen.availableGeometry()
            x, y = available.center().x() - self.width() // 2, available.top() + 8
        x = min(max(x, available.left()), available.right() - self.width())
        y = min(max(y, available.top()), available.bottom() - self.height())
        self.move(x, y)


class Guide(QObject):
    put_requested = Signal()
    next_requested = Signal()
    copy_requested = Signal()
    closed = Signal()  # the user dismissed it
    target_clicked = Signal()  # the user clicked the control a "click here" guide points at

    def __init__(self, parent: QObject | None = None, *, geoms: Callable[[], list[ScreenGeom]] = screen_geoms) -> None:
        super().__init__(parent)
        self._geoms = geoms
        self.scene = GuideScene()
        self.canvases: dict[str, GuideCanvas] = {}
        self.bar = GuideBar()
        self.bar.put_clicked.connect(self.put_requested)
        self.bar.next_clicked.connect(self.next_requested)
        self.bar.copy_clicked.connect(self.copy_requested)
        self.bar.close_clicked.connect(self.dismiss)
        self._source: Callable[[], GuideSource | None] | None = None
        self._source_value: GuideSource | None = None
        self._started = 0.0
        self._click = False  # pointing at a control: watch for the user's click on it
        self._button_down = False
        self._pressed_on_target = False
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)

    @property
    def active(self) -> bool:
        return self.scene.target is not None

    def show(
        self,
        target: Rect,
        *,
        source: Callable[[], GuideSource | None] | None,
        where: str,
        why: str = "",
        hint: str = "",
        can_put: bool = True,
        has_next: bool = False,
        preview: str = "",
        click: bool = False,
        full_preview: bool = False,
    ) -> None:
        """Point from ``source()`` (what the user clicked, or None: no line) to ``target`` (physical pixels).

        ``preview`` is the text "Put it here" pastes; the bar shows its start (nearly all of it with
        ``full_preview``). With ``click`` the target is a control to click: the bar says so, and
        :attr:`target_clicked` fires once the user has clicked it.
        """
        self.scene.target = target
        self._source = source
        self._source_value = source() if source is not None else None
        self._started = time.monotonic()
        self.scene.progress = 0.0 if self._source_value is not None else 1.0
        self._click = click
        self._button_down = win32.mouse_button_state()[0]  # also forgets clicks from before, e.g. on "Show where"
        self._pressed_on_target = False
        self.bar.set_content(
            where=where,
            why=why,
            hint=hint,
            can_put=can_put,
            has_next=has_next,
            preview=preview,
            click=click,
            full_preview=full_preview,
        )
        self._layout()
        self._timer.start()

    def set_target(self, rect: Rect | None) -> None:
        """The place moved (scrolled, window dragged)."""
        if rect is not None and rect != self.scene.target and self.active:
            self.scene.target = rect
            self._layout()

    def dismiss(self) -> None:
        self.close()
        self.closed.emit()

    def close(self) -> None:
        self._timer.stop()
        self.scene.target = None
        self.scene.points = []
        for canvas in self.canvases.values():
            canvas.close()
            canvas.deleteLater()
        self.canvases.clear()
        self.bar.hide()

    def _layout(self) -> None:
        target = self.scene.target
        if target is None:
            return
        source = self._source_value
        self.scene.points = guide_path(source, target) if source is not None else []
        self._update_canvases()
        self._place_bar()

    def _update_canvases(self) -> None:
        bounds = self.scene.bounds()
        needed = {}
        for geom in self._geoms():
            if bounds is not None and bounds.intersected(geom.physical) is not None:
                needed[geom.screen.name()] = geom
        for name in list(self.canvases):
            if name not in needed or self.canvases[name].geom.physical != needed[name].physical:
                stale = self.canvases.pop(name)
                stale.close()
                stale.deleteLater()
        for name, geom in needed.items():
            canvas = self.canvases.get(name)
            if canvas is None:
                canvas = self.canvases[name] = GuideCanvas(geom, self.scene)
                canvas.show()
                shield.track(canvas)
            canvas.update()

    def _place_bar(self) -> None:
        target = self.scene.target
        geom = geom_for_physical_point(*target.center, self._geoms())
        if geom is None:
            return
        bar = self.bar
        bar.winId()
        if bar.windowHandle() is not None:
            bar.windowHandle().setScreen(geom.screen)
        bar.adjustSize()
        bar.move(bar_origin(geom.to_logical_rect(target), bar.size(), geom.screen.availableGeometry()))
        if not bar.isVisible():
            bar.show()
            shield.track(bar)

    def _tick(self) -> None:
        if not self.active:
            return
        if self._click and self._watch_click():
            return
        elapsed = time.monotonic() - self._started
        drawing = self.scene.progress < 1.0
        self.scene.progress = min(1.0, elapsed * 1000 / DRAW_IN_MS)
        self.scene.pulse = (elapsed % PULSE_S) / PULSE_S
        source = self._source() if self._source is not None else None
        if source != self._source_value:  # e.g. the chat scrolled
            self._source_value = source
            self._layout()
            return
        for canvas in self.canvases.values():
            region = None if drawing else canvas.pulse_region()
            canvas.update() if region is None else canvas.update(region)

    def _watch_click(self) -> bool:
        """The user pressed and released the mouse on the control: done pointing. True when the guide closed."""
        down, pressed = win32.mouse_button_state()
        if (down or pressed) and not self._button_down:  # a new press, maybe already released (a quick tap)
            self._pressed_on_target = self.scene.target.contains(*win32.cursor_pos())
        released = (self._button_down or pressed) and not down
        self._button_down = down
        if released and self._pressed_on_target:
            self._pressed_on_target = False
            self.close()
            self.target_clicked.emit()
            return True
        if released:
            self._pressed_on_target = False
        return False
