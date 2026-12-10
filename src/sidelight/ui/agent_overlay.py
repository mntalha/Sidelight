"""What Sidelight shows on the screen while it does a task (computer use), right where the work happens.

A small bar at the top of the window it works in says which step it's on and what it's doing, with a Stop button
(Esc works too). Just before each action a ring highlights the button or box it's about to use, with a line from the
bar to it, for as long as the user chose (Settings → Do it → Show each step for); after the action they stay, still,
until Sidelight looks again. A risky step turns the bar into a card next to that element: Allow, Skip or Stop. None
of these take the keyboard focus from the app. People watching a screen share see them; the screenshots the model gets
never show them (see :mod:`sidelight.ui.capture_shield`). The :class:`TaskBox`, which asks what to do (or brings the
model's question), does take the focus: the user types in it.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from sidelight.capture.screens import ScreenGeom, geom_for_physical_point, screen_geoms
from sidelight.geometry import Rect
from sidelight.platform import desktop
from sidelight.ui.capture_shield import HIDE_DELAY_MS, shield
from sidelight.ui.guide import (
    DRAW_IN_MS,
    PULSE_S,
    TICK_MS,
    GuideCanvas,
    GuideScene,
    bar_origin,
    curve,
    edge_point,
)
from sidelight.ui.icons import set_glyph

BAR_WIDTH = 380
BOX_WIDTH = 440
MARGIN = 8  # logical px between the bar and the edge of the window it sits on
SHADOW = (14, 10, 14, 18)  # left, top, right, bottom: room around the card for its shadow
FINISH_MS = 9000  # how long the result stays on the screen
MAX_DRAW_MS = 1500  # the slowest the line draws, however long a step is shown


def _card(widget: QWidget) -> QVBoxLayout:
    """A floating card (themed like Sidelight's other bars) with a soft shadow; returns its layout."""
    widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    outer = QVBoxLayout(widget)
    outer.setContentsMargins(*SHADOW)
    frame = QFrame()
    frame.setObjectName("SnipBar")
    outer.addWidget(frame)
    shadow = QGraphicsDropShadowEffect(frame)
    shadow.setBlurRadius(28)
    shadow.setOffset(0, 4)
    shadow.setColor(QColor(0, 0, 0, 90))
    frame.setGraphicsEffect(shadow)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(12, 10, 10, 12)
    layout.setSpacing(6)
    return layout


def _label(object_name: str = "", *, bold: bool = False) -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)  # names and text from apps and pages, and the model's words
    label.setWordWrap(True)
    if object_name:
        label.setObjectName(object_name)
    if bold:
        font = QFont(label.font())
        font.setBold(True)
        label.setFont(font)
    return label


def _button(text: str, signal) -> QPushButton:
    button = QPushButton(text)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.setAutoDefault(False)
    button.clicked.connect(signal)
    return button


def _geom_at(point: QPoint, geoms: list[ScreenGeom]) -> ScreenGeom | None:
    return next((geom for geom in geoms if geom.logical.contains(point)), None)


class AgentBar(QWidget):
    """The bar on the window: what Sidelight is doing, and Stop. For a risky step, Allow / Skip / Stop."""

    stop_clicked = Signal()
    allow_clicked = Signal()
    skip_clicked = Signal()
    close_clicked = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        layout = _card(self)
        top = QHBoxLayout()
        top.setSpacing(8)
        icon = QLabel()
        set_glyph(icon, "agent", "accent", 16)
        top.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        self.title = _label(bold=True)
        top.addWidget(self.title, 1)
        self.stop_button = _button("Stop", self.stop_clicked)
        self.stop_button.setToolTip("Stop the task now (Esc)")
        top.addWidget(self.stop_button, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)
        self.detail = _label("Dim")
        layout.addWidget(self.detail)
        self.risk = QWidget()
        risk_row = QHBoxLayout(self.risk)
        risk_row.setContentsMargins(0, 2, 0, 2)
        risk_row.setSpacing(6)
        warning = QLabel()
        set_glyph(warning, "warning", "danger", 14)
        risk_row.addWidget(warning, 0, Qt.AlignmentFlag.AlignTop)
        self.risk_label = _label()
        risk_row.addWidget(self.risk_label, 1)
        layout.addWidget(self.risk)
        self.note = _label("Faint")  # stays for the whole task, e.g. that Esc can't stop it
        self.note.hide()
        layout.addWidget(self.note)
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.allow_button = _button("Allow", self.allow_clicked)
        self.allow_button.setDefault(True)  # the accent button
        self.skip_button = _button("Skip", self.skip_clicked)
        self.close_button = _button("Close", self.close_clicked)
        for button in (self.allow_button, self.skip_button, self.close_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.setFixedWidth(BAR_WIDTH)
        self.mode = "working"

    def _show(self, mode: str, title: str, detail: str, *, reason: str = "", allow: str = "", skip: str | None = None) -> None:
        self.mode = mode
        self.title.setText(title)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        self.risk_label.setText(f"Sidelight asks first: {reason}." if reason else "")
        self.risk.setVisible(mode == "confirm" and bool(reason))
        self.allow_button.setText(allow or "Allow")
        self.allow_button.setVisible(mode == "confirm")
        self.skip_button.setText(skip or "Skip")
        self.skip_button.setVisible(mode == "confirm" and skip is not None)
        self.stop_button.setVisible(mode != "done")
        self.close_button.setVisible(mode == "done")
        self.adjustSize()

    def show_working(self, title: str, detail: str = "") -> None:
        self._show("working", title, detail)

    def show_confirm(self, title: str, detail: str, reason: str, *, allow: str = "Allow", skip: str | None = "Skip") -> None:
        self._show("confirm", title, detail, reason=reason, allow=allow, skip=skip)

    def show_done(self, text: str, ok: bool) -> None:
        self._show("done", "Sidelight finished" if ok else "Sidelight stopped", text)

    def set_note(self, text: str) -> None:
        self.note.setText(text)
        self.note.setVisible(bool(text))
        self.adjustSize()


class TaskBox(QWidget):
    """Asks what Sidelight should do in a window (or brings the model's question); ``submitted(text)`` or
    ``cancelled()``. Unlike the bar it takes the focus: the user types into it."""

    submitted = Signal(str)
    cancelled = Signal()

    def __init__(self, *, geoms: Callable[[], list[ScreenGeom]] = screen_geoms) -> None:
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self._geoms = geoms
        layout = _card(self)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)  # the user types here
        top = QHBoxLayout()
        top.setSpacing(8)
        icon = QLabel()
        set_glyph(icon, "agent", "accent", 16)
        top.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        self.title = _label(bold=True)
        top.addWidget(self.title, 1)
        layout.addLayout(top)
        self.question = _label()
        layout.addWidget(self.question)
        self.edit = QLineEdit()
        self.edit.setAccessibleName("What Sidelight should do")
        self.edit.returnPressed.connect(self._submit)
        layout.addWidget(self.edit)
        self.env_row = QWidget()
        env_layout = QHBoxLayout(self.env_row)
        env_layout.setContentsMargins(0, 0, 0, 0)
        env_layout.setSpacing(6)
        env_label = _label("Dim")
        env_label.setText("Environment")
        env_layout.addWidget(env_label)
        self.env_combo = QComboBox()
        self.env_combo.setAccessibleName("Environment")
        self.env_combo.setToolTip("Its values go with the task; secret values never go to the model")
        env_layout.addWidget(self.env_combo, 1)
        self.env_row.hide()
        layout.addWidget(self.env_row)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.hint = _label("Faint")
        row.addWidget(self.hint, 1)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self._cancel)
        row.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignBottom)
        self.go_button = QPushButton("Do it")
        self.go_button.setDefault(True)
        self.go_button.clicked.connect(self._submit)
        row.addWidget(self.go_button, 0, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(row)
        self.setFixedWidth(BOX_WIDTH)

    def open_for_task(self, area: Rect | None, app: str, environments: list[str] | None = None, active: str = "") -> None:
        """Ask what to do in ``app``'s window; with ``environments``, which one the task uses (``active`` first)."""
        self.env_combo.clear()
        self.env_combo.addItem("None", "")
        for name in environments or []:
            self.env_combo.addItem(name, name)
        self.env_combo.setCurrentIndex(max(0, self.env_combo.findData(active)))
        self.env_row.setVisible(bool(environments))
        self._open(
            area,
            title=f"What should Sidelight do in {app}?",
            question="",
            placeholder="e.g. Fill in this form with the details from our chat",
            go="Do it",
            hint="It works in this window only and asks before risky steps. Esc stops it.",
        )

    def open_for_question(self, area: Rect | None, question: str) -> None:
        self.env_row.hide()
        self._open(area, title="Sidelight asks", question=question, placeholder="Your answer", go="Reply",
                   hint="Esc stops the task.")

    def environment(self) -> str:
        """The environment picked for the task ("" = none)."""
        return (self.env_combo.currentData() or "") if not self.env_row.isHidden() else ""

    def _open(self, area: Rect | None, *, title: str, question: str, placeholder: str, go: str, hint: str) -> None:
        self.title.setText(title)
        self.question.setText(question)
        self.question.setVisible(bool(question))
        self.edit.clear()
        self.edit.setPlaceholderText(placeholder)
        self.go_button.setText(go)
        self.hint.setText(hint)
        self.adjustSize()
        geom = geom_for_physical_point(*area.center, self._geoms()) if area is not None else None
        if geom is not None:
            box = geom.to_logical_rect(area)
            available = geom.screen.availableGeometry()
            x, y = round(box.center().x() - self.width() / 2), round(box.top()) + 40
        else:
            screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            available = screen.availableGeometry()
            x, y = available.center().x() - self.width() // 2, available.top() + 80
        self.move(min(max(x, available.left()), available.right() - self.width()),
                  min(max(y, available.top()), available.bottom() - self.height()))
        self.show()
        shield.track(self)
        self.raise_()
        self.activateWindow()
        desktop.force_foreground(desktop.native_id(self))
        self.edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
            return
        super().keyPressEvent(event)

    def _submit(self) -> None:
        text = self.edit.text().strip()
        if not text:
            return
        self.hide()
        self.submitted.emit(text)

    def _cancel(self) -> None:
        if self.isVisible():
            self.hide()
            self.cancelled.emit()


class AgentOverlay(QObject):
    """Everything on the screen during a task; the agent drives it (see :class:`sidelight.actions.agent.ComputerAgent`)."""

    stop_requested = Signal()

    def __init__(self, parent: QObject | None = None, *, geoms: Callable[[], list[ScreenGeom]] = screen_geoms) -> None:
        super().__init__(parent)
        self._geoms = geoms
        self.bar = AgentBar()
        self.bar.stop_clicked.connect(self.stop_requested)
        self.bar.allow_clicked.connect(lambda: self._decide("allow"))
        self.bar.skip_clicked.connect(lambda: self._decide("skip"))
        self.bar.close_clicked.connect(self.close)
        self.question_box = TaskBox(geoms=geoms)
        self.question_box.submitted.connect(self._on_answer)
        self.question_box.cancelled.connect(self._on_answer_cancelled)
        self.scene = GuideScene()
        self.canvases: dict[str, GuideCanvas] = {}
        self._area: Rect | None = None
        self._at_bottom = False  # the bar moved to the bottom of the window, off what Sidelight acts on
        self._near_target = False  # a question about a step: the card sits next to the element
        self._decided: Callable[[str], None] | None = None
        self._answered: Callable[[str], None] | None = None
        self._cancelled: Callable[[], None] | None = None
        self._started = 0.0
        self._draw_ms = DRAW_IN_MS  # how long the line takes to draw to what's highlighted now
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)
        self._hider = QTimer(self)
        self._hider.setSingleShot(True)
        self._hider.timeout.connect(self.close)

    # ---- what the agent calls ------------------------------------------------------------------------------------

    def begin(self, area: Rect | None, title: str, task: str) -> None:
        self._hider.stop()
        self._area, self._at_bottom, self._near_target, self._decided = area, False, False, None
        self.bar.set_note("")
        self.bar.show_working(title, task)
        self._layout()

    def set_note(self, text: str) -> None:
        """A line that stays on the bar for the rest of the task."""
        self.bar.set_note(text)
        self._layout()

    def set_area(self, area: Rect | None) -> None:
        if area is not None and area != self._area:
            self._area = area
            self._layout()

    def status(self, title: str, detail: str = "") -> None:
        self._decided, self._near_target = None, False
        self.bar.show_working(title, detail)
        self._layout()

    def point(self, target: Rect | None, *, step_ms: int = 0) -> None:
        """Highlight what Sidelight is about to act on (None: nothing). ``step_ms``: how long until it acts; the line
        takes half of that to draw (never quicker than :data:`DRAW_IN_MS`), then the highlight pulses."""
        if target != self.scene.target:
            self._started = time.monotonic()
            self._draw_ms = max(DRAW_IN_MS, min(MAX_DRAW_MS, step_ms // 2))
            self.scene.progress = 0.0 if target is not None else 1.0  # the same target again: no new draw-in
        self.scene.target = target
        self._layout()
        if target is None:
            self._timer.stop()
        elif not self._timer.isActive():
            self._timer.start()

    def hold(self) -> None:
        """The step is done: its line and highlight stay where they are, still, until the next :meth:`point` (a pulse
        would read as the window still changing while Sidelight waits for it to settle)."""
        self._timer.stop()
        self.scene.progress, self.scene.pulse = 1.0, 0.0
        for canvas in self.canvases.values():
            canvas.update()

    def confirm(
        self,
        target: Rect | None,
        title: str,
        detail: str,
        reason: str,
        decided: Callable[[str], None],
        *,
        allow: str = "Allow",
        skip: str | None = "Skip",
    ) -> None:
        """Ask before a step: ``decided("allow" | "skip" | "stop")``. The card goes next to ``target``."""
        self._decided = decided
        self._near_target = target is not None
        self.bar.show_confirm(title, detail, reason, allow=allow, skip=skip)
        self.point(target)

    def ask(self, question: str, answered: Callable[[str], None], cancelled: Callable[[], None]) -> None:
        self._answered, self._cancelled = answered, cancelled
        self.status("Sidelight has a question", question)
        self.question_box.open_for_question(self._area, question)

    def finish(self, text: str, ok: bool) -> None:
        self._decided = self._answered = self._cancelled = None
        self.question_box.hide()
        self._near_target = False
        self.point(None)
        self.bar.set_note("")
        self.bar.show_done(text, ok)
        self._layout()
        self._hider.start(FINISH_MS)

    def keep_clear(self, target: Rect) -> None:
        """Move the bar off ``target`` before Sidelight clicks or types there."""
        if not self.bar.isVisible():
            return
        box = self._logical(target)
        if box is None or not QRectF(self.bar.frameGeometry()).intersects(box.adjusted(-6, -6, 6, 6)):
            return
        if self._near_target:
            self._near_target = False
        else:
            self._at_bottom = not self._at_bottom
        self._layout()

    def window_ids(self) -> list[int]:
        """Sidelight's windows on the screen during the task: what's under them still counts as on show."""
        widgets = [self.bar, self.question_box, *self.canvases.values()]
        return [desktop.native_id(widget) for widget in widgets if widget.isVisible()]

    def click_through_ids(self) -> list[int]:
        """The highlight layers, which clicks go through (unlike the bar)."""
        return [desktop.native_id(canvas) for canvas in self.canvases.values()]

    def out_of_capture(self) -> tuple[Callable[[], None], int]:
        """Hide what's on the screen from capture for a screenshot of the task's window (people watching a screen share
        see it otherwise): returns ``restore()`` and how long to wait (ms) before taking the screenshot."""
        restore, showing = shield.hide()
        return restore, HIDE_DELAY_MS if showing else 0

    def close(self) -> None:
        self._timer.stop()
        self._hider.stop()
        self._decided = self._answered = self._cancelled = None
        self.scene.target = None
        self.scene.points = []
        for canvas in self.canvases.values():
            canvas.close()
            canvas.deleteLater()
        self.canvases.clear()
        self.bar.hide()
        self.question_box.hide()

    # ---- answers -------------------------------------------------------------------------------------------------

    def _decide(self, choice: str) -> None:
        decided, self._decided = self._decided, None
        if decided is not None:
            decided(choice)

    def _on_answer(self, text: str) -> None:
        answered, self._answered, self._cancelled = self._answered, None, None
        if answered is not None:
            answered(text)

    def _on_answer_cancelled(self) -> None:
        cancelled, self._answered, self._cancelled = self._cancelled, None, None
        if cancelled is not None:
            cancelled()

    # ---- layout ----------------------------------------------------------------------------------------------------

    def _logical(self, rect: Rect) -> QRectF | None:
        geom = geom_for_physical_point(*rect.center, self._geoms())
        return geom.to_logical_rect(rect) if geom is not None else None

    def _layout(self) -> None:
        self._place_bar()
        self._place_line()

    def _place_bar(self) -> None:
        bar = self.bar
        bar.adjustSize()
        target = self.scene.target
        anchor = target if self._near_target and target is not None else self._area
        geom = geom_for_physical_point(*anchor.center, self._geoms()) if anchor is not None else None
        if geom is None:
            screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            available = screen.availableGeometry()
            position = QPoint(available.center().x() - bar.width() // 2, available.top() + MARGIN)
        else:
            available = geom.screen.availableGeometry()
            box = geom.to_logical_rect(anchor)
            if self._near_target:
                position = bar_origin(box, bar.size(), available)
            else:
                x = round(box.center().x() - bar.width() / 2)
                y = round(box.bottom() - bar.height() - MARGIN) if self._at_bottom else round(box.top()) + MARGIN
                position = QPoint(x, y)
            bar.winId()
            if bar.windowHandle() is not None:
                bar.windowHandle().setScreen(geom.screen)
        x = min(max(position.x(), available.left()), available.right() - bar.width())
        y = min(max(position.y(), available.top()), available.bottom() - bar.height())
        bar.move(x, y)
        if not bar.isVisible():
            bar.show()
            shield.track(bar)

    def _bar_anchor(self) -> tuple[float, float] | None:
        """Where the line leaves the bar, in physical pixels: the middle of the card's edge facing the window."""
        bar = self.bar
        if not bar.isVisible():
            return None
        frame = bar.frameGeometry()
        y = frame.top() + SHADOW[1] if self._at_bottom else frame.bottom() - SHADOW[3]
        point = QPoint(frame.center().x(), round(y))
        geom = _geom_at(point, self._geoms())
        if geom is None:
            return None
        return (geom.physical.x + (point.x() - geom.logical.x()) * geom.dpr,
                geom.physical.y + (point.y() - geom.logical.y()) * geom.dpr)

    def _place_line(self) -> None:
        target = self.scene.target
        start = None if target is None or self._near_target else self._bar_anchor()
        if start is None or target.contains(round(start[0]), round(start[1])):
            self.scene.points = []
        else:
            self.scene.points = curve(start, edge_point(target, start, 9))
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

    def _tick(self) -> None:
        if self.scene.target is None:
            self._timer.stop()
            return
        elapsed = time.monotonic() - self._started
        self.scene.progress = min(1.0, elapsed * 1000 / self._draw_ms)
        self.scene.pulse = (elapsed % PULSE_S) / PULSE_S
        for canvas in self.canvases.values():
            canvas.update()
