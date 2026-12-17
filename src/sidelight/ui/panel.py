"""The translucent side panel that tucks itself away at a screen edge.

The window's *visible width* animates between ``peek`` (only the handle strip shows) and the full panel width,
while the content inside stays a fixed size anchored to the window's inner edge. That gives a slide-in effect
without ever spilling onto a neighbouring monitor. The panel docks to the left or right edge of any monitor:
drag it by its header (or its tucked-away handle), or pick a screen from the displays menu.
"""

from __future__ import annotations

import logging
import math
import os

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QActionGroup,
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QScreen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from sidelight.capture.models import ScreenCapture
from sidelight.config import PanelSettings
from sidelight.platform import desktop
from sidelight.platform.hotkeys import hotkey_label, shortcut_label
from sidelight.ui.chat_view import ChatView
from sidelight.ui.composer import Composer
from sidelight.ui.history_view import HistoryView
from sidelight.ui.icons import glyph_icon, logo_pixmap, refresh_glyphs, set_glyph
from sidelight.ui.text import plain_tooltip
from sidelight.ui.theme import PALETTE, QUIT_HOVER_GLYPH, pt

log = logging.getLogger(__name__)

CORNER_RADIUS = 14
MANAGE_MODELS_KEY = "__manage__"
SIDES = ("left", "right")


def _native_windows() -> bool:
    """True when Qt drives real Win32 windows (not the offscreen platform used by tests)."""
    return QGuiApplication.platformName() == "windows"


def _real_desktop() -> bool:
    """True when Qt drives real windows Sidelight can bring forward and back: on Windows or a Mac (not in tests)."""
    return QGuiApplication.platformName() in ("windows", "cocoa")


def screen_near(point: QPoint) -> QScreen:
    """The screen containing ``point`` (logical coordinates), else the nearest one."""
    screen = QGuiApplication.screenAt(point)
    if screen is not None:
        return screen

    def distance(candidate: QScreen) -> int:
        g = candidate.geometry()
        dx = max(g.left() - point.x(), 0, point.x() - g.right())
        dy = max(g.top() - point.y(), 0, point.y() - g.bottom())
        return dx * dx + dy * dy

    return min(QGuiApplication.screens(), key=distance)


def screen_id(screen: QScreen) -> str:
    """Stable identifier for a monitor: its name, or its size and position when it has no name."""
    if screen.name():
        return screen.name()
    g = screen.geometry()
    return f"{g.width()}x{g.height()} at {g.x()},{g.y()}"


def screen_role(screen: QScreen) -> str:
    """Where a monitor sits relative to the primary one: main, left, right, above or below."""
    primary = QGuiApplication.primaryScreen()
    if screen is primary or primary is None:
        return "main"
    g, p = screen.geometry(), primary.geometry()
    if g.right() < p.left():
        return "left"
    if g.left() > p.right():
        return "right"
    return "above" if g.bottom() < p.top() else "below" if g.top() > p.bottom() else "main"


def screen_label(screen: QScreen) -> str:
    """Menu label for a monitor, e.g. "B180QAN · right · 1707×1067"."""
    size = screen.geometry()
    name = screen.name() or "Display"
    return f"{name} · {screen_role(screen)} · {size.width()}×{size.height()}"


def screens_left_to_right() -> list[QScreen]:
    return sorted(QGuiApplication.screens(), key=lambda s: (s.geometry().x(), s.geometry().y()))


def _tool_button(glyph: str, tooltip: str, *, checkable: bool = False, name: str = "") -> QToolButton:
    button = QToolButton()
    set_glyph(button, glyph, "text_dim", 16)
    button.setToolTip(tooltip)
    button.setAccessibleName(name or tooltip.split(" (")[0])  # it has no text: screen readers read this instead
    button.setCheckable(checkable)
    button.setAutoRaise(True)
    return button


class QuitButton(QToolButton):
    """The ✕ that quits Sidelight: red with a white ✕ under the mouse, like a window's close button."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("QuitButton")
        self.setToolTip("Quit Sidelight")
        self.setAccessibleName("Quit Sidelight")
        self.setAutoRaise(True)
        set_glyph(self, "close", "text_dim", 16)

    def enterEvent(self, event) -> None:
        self.setIcon(glyph_icon("close", QUIT_HOVER_GLYPH, 16))
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        set_glyph(self, "close", "text_dim", 16)
        super().leaveEvent(event)


class DockPreview(QWidget):
    """Click-through outline showing where the panel will dock while it is being dragged."""

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.label = ""
        self.winId()

    def show_at(self, rect: QRect, screen: QScreen, label: str) -> None:
        # Don't read windowHandle().screen(): PySide ties the returned QScreen wrapper to this window, so it
        # would be invalidated everywhere once the preview is destroyed. setScreen() is a no-op when unchanged.
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(screen)
        self.label = label
        self.setGeometry(rect)
        self.show()
        desktop.prepare_overlay(self)
        self.raise_()
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = QColor(PALETTE.accent)
        fill = QColor(accent)
        fill.setAlpha(46)
        painter.setPen(QPen(accent, 2))
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), CORNER_RADIUS, CORNER_RADIUS)
        if self.label:
            font = QFont(QApplication.font())
            font.setPointSizeF(pt(10.5))
            painter.setFont(font)
            metrics = QFontMetricsF(font)
            width = min(self.width() - 24.0, metrics.horizontalAdvance(self.label) + 28)
            box = QRectF((self.width() - width) / 2, (self.height() - 34) / 2, width, 34)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawRoundedRect(box, 17, 17)
            painter.setPen(QColor("white"))
            text = metrics.elidedText(self.label, Qt.TextElideMode.ElideMiddle, box.width() - 20)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)


class HandleStrip(QWidget):
    """The always-visible grip on the panel's edge: click it to slide the panel in or out. Under the Sidelight logo at
    its top, the clock opens the chat history (it's there even when the panel is tucked away)."""

    clicked = Signal()
    history_clicked = Signal()

    HISTORY_Y = 36  # top of the history button, under the logo
    STATUS_Y = 68  # centre of the streaming/unread dot, under the history button
    MIN_BUTTON_WIDTH = 18  # a narrower strip has no room for the history button

    def __init__(self, width: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(width)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hover = self._busy = self._unread = self._pressed = False
        self._listening = False
        self._pulse = 0.0
        self.side = "right"
        self._logo = logo_pixmap(16)
        self.toggle_tip = "Open / tuck away Sidelight"
        self.setAccessibleName("Open or tuck away Sidelight")
        self.history = QToolButton(self)
        set_glyph(self.history, "history", "text_dim", 16)
        self.history.setAutoRaise(True)
        self.history.setFixedSize(20, 20)
        self.history.setToolTip(f"Chat history ({shortcut_label('Ctrl+H')})")
        self.history.setAccessibleName("Chat history")
        self.history.clicked.connect(self.history_clicked)
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setDuration(1100)
        self._anim.setLoopCount(-1)
        self._anim.valueChanged.connect(self._on_pulse)

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def unread(self) -> bool:
        return self._unread

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        if busy:
            self._anim.start()
        else:
            self._anim.stop()
            self._pulse = 0.0
        self.update()

    def set_unread(self, unread: bool) -> None:
        self._unread = unread
        self.update()

    def set_listening(self, listening: bool) -> None:
        self._listening = listening
        self.update()

    def set_side(self, side: str) -> None:
        self.side = side
        self.update()

    def reset_press(self) -> None:
        """Forget a pending click (the press turned into a drag)."""
        self._pressed = False

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.history.move((self.width() - self.history.width()) // 2, self.HISTORY_Y)
        self.history.setVisible(self.width() >= self.MIN_BUTTON_WIDTH)

    def _on_pulse(self, value: float) -> None:
        self._pulse = float(value)
        self.update()

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        position = event.position()
        if event.button() == Qt.MouseButton.LeftButton and self._pressed and self.rect().contains(position.toPoint()):
            self.clicked.emit()
        self._pressed = False

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            QToolTip.showText(event.globalPos(), self.toggle_tip, self)
            return True
        return super().event(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        if self._hover:
            path = QPainterPath()
            left_dock = self.side == "left"  # the handle is then the panel's right edge, so round that side
            path.addRoundedRect(
                QRectF(-CORNER_RADIUS if left_dock else 0, 0, w + CORNER_RADIUS, h), CORNER_RADIUS, CORNER_RADIUS
            )
            painter.setClipRect(QRectF(0, 0, w, h))
            painter.fillPath(path, QColor(*PALETTE.handle_hover))
            painter.setClipping(False)
        line_x = 0.5 if self.side == "left" else w - 0.5
        painter.setPen(QPen(QColor(*PALETTE.handle_line), 1))
        painter.drawLine(QPointF(line_x, 14), QPointF(line_x, h - 14))
        painter.drawPixmap(round((w - 16) / 2), 14, self._logo)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(*(PALETTE.grip_hover if self._hover else PALETTE.grip)))
        for dy in (-8, 0, 8):
            painter.drawEllipse(QPointF(w / 2, h / 2 + dy), 1.6, 1.6)
        if self._listening:
            painter.setBrush(QColor(PALETTE.danger))
            painter.drawEllipse(QPointF(w / 2, self.STATUS_Y), 4.0, 4.0)
        elif self._busy or self._unread:
            dot = QColor(PALETTE.accent)
            if self._busy:
                dot.setAlphaF(0.3 + 0.7 * (0.5 - 0.5 * math.cos(self._pulse * 2 * math.pi)))
            painter.setBrush(dot)
            painter.drawEllipse(QPointF(w / 2, self.STATUS_Y), 3.5, 3.5)


class Header(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 0, 0, 0)
        layout.setSpacing(2)
        title = QLabel("Sidelight")
        title.setObjectName("Title")
        title.setToolTip("Drag to move Sidelight to another screen or edge")
        title.setCursor(Qt.CursorShape.OpenHandCursor)
        self.title = title
        layout.addWidget(title)
        layout.addSpacing(6)
        self.model = QComboBox()
        self.model.setObjectName("ModelCombo")
        self.model.setToolTip("Model")
        self.model.setAccessibleName("Model")
        self.model.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.model.setMinimumContentsLength(8)
        self.model.setMaxVisibleItems(28)
        self.model.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.model, 1)
        layout.addSpacing(4)
        self.snip = _tool_button("camera", "Take a screenshot")
        self.displays = _tool_button("displays", "Move Sidelight to another screen or edge", name="Move Sidelight")
        self.displays.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.displays.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        self.pin = _tool_button("pin", "Keep open (don't auto-hide)", checkable=True, name="Keep open")
        self.history = _tool_button("history", f"Chat history ({shortcut_label('Ctrl+H')})", checkable=True)
        self.new_chat = _tool_button("add", f"New chat ({shortcut_label('Ctrl+L')})")
        self.settings = _tool_button("settings", f"Settings ({shortcut_label('Ctrl+,')})")
        for button in (self.snip, self.displays, self.pin, self.history, self.new_chat, self.settings):
            layout.addWidget(button)
        self.quit = QuitButton()  # tucking away is the handle's job (or Esc)
        layout.addSpacing(2)
        layout.addWidget(self.quit)


class RoomBanner(QFrame):
    """Shown while Sidelight has made a window smaller beside the panel: Done puts it back the way it was."""

    done_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Chip")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 6, 6)
        layout.setSpacing(8)
        icon = QLabel()
        set_glyph(icon, "snip_window", "accent", 16)
        layout.addWidget(icon)
        self.label = QLabel()
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        layout.addWidget(self.label, 1)
        self.done = QPushButton("Done, put it back")
        self.done.setDefault(True)  # the accent button
        self.done.setAutoDefault(False)
        self.done.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.done.clicked.connect(self.done_clicked)
        layout.addWidget(self.done)
        self.hide()

    def show_for(self, app: str) -> None:
        self.label.setText(f"{app} is smaller while Sidelight shows you where things go.")
        self.done.setToolTip(plain_tooltip(f"Finished: put {app} back the way it was"))
        self.show()


class PanelContent(QWidget):
    def __init__(self, settings: PanelSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._alpha = settings.background_alpha
        self._outer = outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.handle = HandleStrip(settings.peek)
        outer.addWidget(self.handle)
        body = QWidget()
        self._column = column = QVBoxLayout(body)
        column.setContentsMargins(10, 10, 12, 12)
        column.setSpacing(8)
        self.header = Header()
        self.chat = ChatView()
        self.history_view = HistoryView()  # shown in place of the chat
        self.pages = QStackedWidget()
        self.pages.addWidget(self.chat)
        self.pages.addWidget(self.history_view)
        self.status = QLabel()
        self.status.setObjectName("Status")
        self.status.setTextFormat(Qt.TextFormat.PlainText)  # quotes page titles and what endpoints said
        self.status.setWordWrap(True)
        self.status.setVisible(False)
        self.room_banner = RoomBanner()
        self.composer = Composer()
        column.addWidget(self.header)
        column.addWidget(self.pages, 1)
        column.addWidget(self.status)
        column.addWidget(self.room_banner)
        column.addWidget(self.composer)
        outer.addWidget(body, 1)

    def set_background_alpha(self, alpha: int) -> None:
        self._alpha = max(60, min(255, alpha))
        self.update()

    def set_side(self, side: str) -> None:
        """Put the handle on the panel's inner edge: left of the content when docked right, and vice versa."""
        left = side == "left"
        self._outer.setDirection(QBoxLayout.Direction.RightToLeft if left else QBoxLayout.Direction.LeftToRight)
        self._column.setContentsMargins(12 if left else 10, 10, 10 if left else 12, 12)
        self.handle.set_side(side)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), CORNER_RADIUS, CORNER_RADIUS)
        painter.fillPath(path, QColor(*PALETTE.panel_rgb, self._alpha))
        painter.setPen(QPen(QColor(*PALETTE.panel_border), 1))
        painter.drawPath(path)


class SidelightPanel(QWidget):
    send_requested = Signal(str, list)
    stop_requested = Signal()
    region_requested = Signal()
    new_chat_requested = Signal()
    history_requested = Signal()  # the clock under the logo or in the header, Ctrl+H: the chat history
    chat_requested = Signal(str)  # a conversation picked in the chat history or an empty chat: its id
    chat_delete_requested = Signal(str)  # its bin in the chat history: its id
    history_settings_requested = Signal()  # Privacy settings… under the chat history
    quit_requested = Signal()
    room_done_requested = Signal()  # "Done" on the banner shown while a window is smaller beside Sidelight
    settings_requested = Signal()
    model_selected = Signal(str, str)
    placement_changed = Signal()  # screen, edge or follow-the-mouse choice changed (the app saves it)
    page_requested = Signal()
    fill_requested = Signal()
    agent_requested = Signal(str)  # Do it, with the typed task
    apply_requested = Signal()  # Autofill the job application in the user's browser tab (or the application browser)
    remember_requested = Signal()  # remember the answers the user filled in on it themselves
    apply_extension_requested = Signal()  # set Autofill up in the user's own browser
    apply_browser_requested = Signal()
    apply_profile_requested = Signal()
    dictate_requested = Signal()
    microphone_chosen = Signal(str)
    voice_settings_requested = Signal()

    def __init__(self, settings: PanelSettings) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("Sidelight")
        self.settings = settings
        self.content = PanelContent(settings, self)
        self.header, self.chat = self.content.header, self.content.chat
        self.composer, self.handle = self.content.composer, self.content.handle
        self.history_view = self.content.history_view
        self._screen: QScreen | None = None
        self._progress = 0.0 if settings.start_collapsed else 1.0
        self._collapsed = settings.start_collapsed
        self._previous_foreground = 0
        self._capture_guard = 0
        self._model_index = 0
        self._drag_origin: QPointF | None = None
        self._dragging = False
        self._preview: DockPreview | None = None
        self._drag_watch = QTimer(self)
        self._drag_watch.setInterval(120)
        self._drag_watch.timeout.connect(self._check_drag_buttons)

        self._slide = QVariantAnimation(self)
        self._slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide.valueChanged.connect(self._apply_progress)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(180)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._maybe_auto_hide)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(lambda: self.content.status.setVisible(False))

        self.handle.clicked.connect(self.toggle)
        self.handle.history_clicked.connect(self.history_requested)
        self.header.snip.clicked.connect(self.region_requested)
        self.header.pin.toggled.connect(self._on_pin_toggled)
        self.header.new_chat.clicked.connect(self.new_chat_requested)
        self.header.history.clicked.connect(self.history_requested)
        self.header.settings.clicked.connect(self.settings_requested)
        self.header.quit.clicked.connect(self.quit_requested)
        self.content.room_banner.done_clicked.connect(self.room_done_requested)
        self.header.model.activated.connect(self._on_model_activated)
        self.display_menu = QMenu(self)
        self.display_menu.aboutToShow.connect(lambda: self.build_display_menu(self.display_menu))
        self.header.displays.setMenu(self.display_menu)
        self.composer.send_requested.connect(self.send_requested)
        self.composer.stop_requested.connect(self.stop_requested)
        self.composer.page_requested.connect(self.page_requested)
        self.composer.fill_requested.connect(self.fill_requested)
        self.composer.agent_requested.connect(self.agent_requested)
        self.composer.apply_requested.connect(self.apply_requested)
        self.composer.remember_requested.connect(self.remember_requested)
        self.composer.apply_extension_requested.connect(self.apply_extension_requested)
        self.composer.apply_browser_requested.connect(self.apply_browser_requested)
        self.composer.apply_profile_requested.connect(self.apply_profile_requested)
        self.composer.dictate_requested.connect(self.dictate_requested)
        self.composer.microphone_chosen.connect(self.microphone_chosen)
        self.composer.voice_settings_requested.connect(self.voice_settings_requested)
        self.composer.escape_pressed.connect(self._on_escape)
        self.chat.empty.settings_requested.connect(self.settings_requested)
        self.chat.empty.history_requested.connect(self.history_requested)
        self.chat.empty.chat_requested.connect(self.chat_requested)
        self.history_view.chosen.connect(self.chat_requested)
        self.history_view.delete_requested.connect(self.chat_delete_requested)
        self.history_view.settings_requested.connect(self.history_settings_requested)
        self.history_view.back_requested.connect(self.back_to_chat)
        for keys, slot in (
            ("Ctrl+L", self.new_chat_requested.emit),
            ("Ctrl+H", self.history_requested.emit),
            ("Ctrl+,", self.settings_requested.emit),
            ("Esc", lambda: self.cancel_drag() if self._dragging else self._on_escape()),
        ):
            QShortcut(QKeySequence(keys), self).activated.connect(slot)
        for widget in (self.header, self.handle):
            widget.installEventFilter(self)  # drag either one to move the panel to another screen or edge
        app = QGuiApplication.instance()
        app.screenRemoved.connect(self._on_screen_removed)
        app.screenAdded.connect(self._on_screen_added)
        self._apply_side()
        self.setWindowOpacity(settings.collapsed_opacity if self._collapsed else settings.active_opacity)

    # ---- placement -------------------------------------------------------------------------------------------

    @property
    def is_collapsed(self) -> bool:
        return self._collapsed

    @property
    def progress(self) -> float:
        return self._progress

    @property
    def side(self) -> str:
        return "left" if self.settings.side == "left" else "right"

    def current_screen(self) -> QScreen | None:
        return self._screen

    def pinned_screen(self) -> QScreen | None:
        """The monitor Sidelight stays on (None while it follows the mouse, or if that monitor isn't connected)."""
        if self.settings.follow_cursor_screen or not self.settings.display:
            return None
        return next((s for s in QGuiApplication.screens() if screen_id(s) == self.settings.display), None)

    def place_on_screen(self, screen: QScreen | None = None) -> None:
        screen = screen or self._screen or QGuiApplication.primaryScreen()
        if screen is not self._screen:
            if self._screen is not None:
                try:
                    self._screen.availableGeometryChanged.disconnect(self._on_screen_geometry)
                except (RuntimeError, TypeError):
                    pass
            self._screen = screen
            screen.availableGeometryChanged.connect(self._on_screen_geometry)
        avail = screen.availableGeometry()
        self.content.setFixedSize(self._full_width(avail), self._height(avail))
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(screen)
        self._apply_progress(self._progress)
        if _native_windows():
            # Windows may rescale a window that just crossed onto a monitor with different scaling; settle it.
            QTimer.singleShot(0, self._settle_geometry)

    def geometry_for(self, progress: float, screen: QScreen | None = None, side: str | None = None) -> QRect:
        avail = (screen or self._screen or QGuiApplication.primaryScreen()).availableGeometry()
        s = self.settings
        width = self._full_width(avail)
        visible = round(s.peek + progress * (width - s.peek))
        gap = round(progress * s.margin)
        if (side or self.side) == "left":
            x = avail.x() + gap
        else:
            x = avail.x() + avail.width() - gap - visible
        return QRect(x, avail.y() + s.margin, visible, self._height(avail))

    def _full_width(self, avail: QRect) -> int:
        return max(320, min(self.settings.width, avail.width() - 2 * self.settings.margin))

    def _height(self, avail: QRect) -> int:
        return max(240, avail.height() - 2 * self.settings.margin)

    def _apply_progress(self, value: float) -> None:
        self._progress = float(value)
        if self._screen is not None:
            geometry = self.geometry_for(self._progress)
            self.setGeometry(geometry)
            # The content stays put while the window grows from the docking edge, so the handle stays inside.
            self.content.move(geometry.width() - self.content.width() if self.side == "left" else 0, 0)

    def _settle_geometry(self) -> None:
        if not self._dragging and self._slide.state() != QAbstractAnimation.State.Running:
            self._apply_progress(self._progress)

    def _apply_side(self) -> None:
        self.content.set_side(self.side)

    def dock(self, screen: QScreen | None = None, side: str | None = None) -> None:
        """Place the panel on ``screen`` (default: where it is) at the ``side`` edge (default: unchanged)."""
        if side in SIDES:
            self.settings.side = side
        self._apply_side()
        self.place_on_screen(screen)

    def _on_screen_geometry(self, _rect) -> None:
        self.place_on_screen(self._screen)

    def _on_screen_removed(self, screen: QScreen) -> None:
        if screen is self._screen:
            self._screen = None
            self.place_on_screen(QGuiApplication.primaryScreen())

    def _on_screen_added(self, _screen: QScreen) -> None:
        QTimer.singleShot(400, self._return_to_pinned)  # e.g. the laptop was docked again; geometry settles first

    def _return_to_pinned(self) -> None:
        screen = self.pinned_screen()
        if screen is not None and screen is not self._screen:
            self.dock(screen)

    # ---- choosing a screen -------------------------------------------------------------------------------------

    def move_to_screen(self, screen: QScreen, side: str | None = None) -> None:
        """Dock on ``screen`` and keep Sidelight there (it stops following the mouse)."""
        self.settings.follow_cursor_screen = False
        self.settings.display = screen_id(screen)
        self.dock(screen, side)
        self.expand(focus_input=False)
        self.placement_changed.emit()

    def set_side(self, side: str) -> None:
        if side in SIDES:
            self.dock(self._screen, side)
            self.placement_changed.emit()

    def set_follow_mouse(self, follow: bool) -> None:
        self.settings.follow_cursor_screen = follow
        if not follow and self._screen is not None:
            self.settings.display = screen_id(self._screen)
        self.placement_changed.emit()

    def build_display_menu(self, menu: QMenu) -> None:
        """Fill ``menu`` with the screen and edge choices (used by the header button and the tray)."""
        menu.clear()
        menu.setToolTipsVisible(True)

        def heading(text: str) -> None:
            action = menu.addAction(text)
            action.setEnabled(False)

        heading("Show Sidelight on")
        screens = QActionGroup(menu)
        follow = menu.addAction("Follow the mouse")
        follow.setCheckable(True)
        follow.setChecked(self.settings.follow_cursor_screen)
        follow.setToolTip("Open on the monitor your mouse is on when you press the hotkey or take a screenshot")
        follow.triggered.connect(lambda _checked=False: self.set_follow_mouse(True))
        screens.addAction(follow)
        pinned = None if self.settings.follow_cursor_screen else (self.pinned_screen() or self._screen)
        for screen in screens_left_to_right():
            action = menu.addAction(screen_label(screen))
            action.setCheckable(True)
            action.setChecked(screen is pinned)
            action.setToolTip("Keep Sidelight on this monitor")
            action.triggered.connect(lambda _checked=False, s=screen: self.move_to_screen(s))
            screens.addAction(action)
        menu.addSeparator()
        heading("Dock to")
        edges = QActionGroup(menu)
        for side, text in (("left", "Left edge"), ("right", "Right edge")):
            action = menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(self.side == side)
            action.triggered.connect(lambda _checked=False, s=side: self.set_side(s))
            edges.addAction(action)
        menu.addSeparator()
        heading("Tip: drag the header to move Sidelight")

    # ---- drag to another screen or edge ------------------------------------------------------------------------

    @property
    def dragging(self) -> bool:
        return self._dragging

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.globalPosition()
            # The header has no click action of its own; claiming the press makes it receive the drag.
            return watched is self.header
        if kind == QEvent.Type.MouseMove and self._drag_origin is not None:
            if not event.buttons() & Qt.MouseButton.LeftButton:
                return False
            position = event.globalPosition()
            if not self._dragging:
                if (position - self._drag_origin).manhattanLength() < QApplication.startDragDistance():
                    return False
                self._begin_drag()
            self._update_drag(position.toPoint())
            return True
        if kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = None
            if self._dragging:
                self._finish_drag(event.globalPosition().toPoint())
                self.handle.reset_press()
                return True
        return super().eventFilter(watched, event)

    def drop_target(self, point: QPoint) -> tuple[QScreen, str]:
        """Screen and edge the panel docks to when dropped at ``point``: the nearer edge of that screen."""
        screen = screen_near(point)
        return screen, ("left" if point.x() < screen.geometry().center().x() else "right")

    def _begin_drag(self) -> None:
        self._dragging = True
        self._slide.stop()
        self.begin_capture()  # no auto-hide while dragging
        self._fade_to(0.55)
        QApplication.setOverrideCursor(Qt.CursorShape.ClosedHandCursor)
        if self._preview is None:
            self._preview = DockPreview()
        if _native_windows():
            self._drag_watch.start()

    def _update_drag(self, point: QPoint) -> None:
        screen, side = self.drop_target(point)
        label = f"{screen.name() or 'Display'} · {side} edge"
        self._preview.show_at(self.geometry_for(1.0, screen, side), screen, label)

    def _end_drag(self) -> None:
        self._dragging = False
        self._drag_origin = None
        self._drag_watch.stop()
        if self._preview is not None:
            self._preview.hide()
        QApplication.restoreOverrideCursor()
        self.end_capture()

    def _finish_drag(self, point: QPoint) -> None:
        screen, side = self.drop_target(point)
        self._end_drag()
        if screen is self._screen and side == self.side:
            self.expand(focus_input=False)  # dropped where it already was: nothing changes
            return
        self.move_to_screen(screen, side)

    def cancel_drag(self) -> None:
        if self._dragging:
            self._end_drag()
            self._fade_to(self.settings.collapsed_opacity if self._collapsed else self.settings.active_opacity)

    def _check_drag_buttons(self) -> None:
        if self._dragging and not QGuiApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            self.cancel_drag()  # the release went somewhere else (e.g. another app grabbed the mouse)

    def apply_settings(self, settings: PanelSettings) -> None:
        self.settings = settings
        self.handle.setFixedWidth(settings.peek)
        self.content.set_background_alpha(settings.background_alpha)
        self._apply_side()
        self.place_on_screen(self.pinned_screen() or self._screen)
        if self._collapsed:
            self._fade_to(settings.collapsed_opacity)
        else:
            self._fade_to(settings.active_opacity if self.isActiveWindow() else settings.idle_opacity)
        if not settings.auto_hide:
            self._hide_timer.stop()

    def apply_theme(self) -> None:
        """Re-tint icons and re-render messages after the palette changed (the stylesheet is app-wide)."""
        refresh_glyphs(self.content)
        self.chat.apply_theme()
        self.content.update()
        self.handle.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        desktop.prepare_overlay(self)  # a Mac: on every Space, over full-screen apps, still there when another app is

    # ---- expand / collapse -------------------------------------------------------------------------------------

    def expand(self, *, activate: bool = True, focus_input: bool = True, screen: QScreen | None = None) -> None:
        if screen is not None and screen is not self._screen:
            self.place_on_screen(screen)
        elif self._screen is None:
            self.place_on_screen()
        if activate and _real_desktop():
            foreground = desktop.foreground_window()
            if foreground and desktop.window_pid(foreground) != os.getpid():
                self._previous_foreground = foreground
        self._collapsed = False
        self._hide_timer.stop()
        self.handle.set_unread(False)
        if not self.isVisible():
            self.show()
        self._animate_to(1.0)
        self._fade_to(self.settings.active_opacity if activate else self.settings.idle_opacity)
        if activate:
            self.raise_()
            self.activateWindow()
            if _real_desktop():
                desktop.force_foreground(desktop.native_id(self))
            if focus_input:
                self.composer.focus_input()

    def collapse(self, *, restore_focus: bool = True) -> None:
        was_active = self.isActiveWindow()
        self._collapsed = True
        self._hide_timer.stop()
        self._animate_to(0.0)
        self._fade_to(self.settings.collapsed_opacity)
        if was_active and restore_focus and self._previous_foreground and _real_desktop():
            desktop.force_foreground(self._previous_foreground)

    def toggle(self) -> None:
        if self._collapsed:
            self.expand()
        else:
            self.collapse()

    # ---- the chat history, in place of the chat ------------------------------------------------------------------

    @property
    def history_open(self) -> bool:
        return self.content.pages.currentWidget() is self.history_view

    def show_history_view(self) -> None:
        self.content.pages.setCurrentWidget(self.history_view)
        self.header.history.setChecked(True)
        self.history_view.focus_search()

    def show_chat_view(self) -> None:
        self.content.pages.setCurrentWidget(self.chat)
        self.header.history.setChecked(False)

    def back_to_chat(self) -> None:
        self.show_chat_view()
        self.composer.focus_input()

    def _on_escape(self) -> None:
        """Esc: out of the search, then out of the chat history, then the panel tucks itself away."""
        if self.history_open:
            if not self.history_view.clear_search():
                self.back_to_chat()
        else:
            self.collapse()

    def _animate_to(self, target: float) -> None:
        self._slide.stop()
        if abs(self._progress - target) < 1e-3:
            self._apply_progress(target)
            return
        self._slide.setDuration(int(60 + 220 * abs(target - self._progress)))
        self._slide.setStartValue(self._progress)
        self._slide.setEndValue(float(target))
        self._slide.start()

    def _fade_to(self, opacity: float) -> None:
        opacity = max(0.15, min(1.0, float(opacity)))
        self._fade.stop()
        if abs(self.windowOpacity() - opacity) < 0.01:
            self.setWindowOpacity(opacity)
            return
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(opacity)
        self._fade.start()

    # ---- auto-hide --------------------------------------------------------------------------------------------

    def begin_capture(self) -> None:
        self._capture_guard += 1
        self._hide_timer.stop()

    def end_capture(self) -> None:
        self._capture_guard = max(0, self._capture_guard - 1)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.ActivationChange:
            if self.isActiveWindow():
                self._hide_timer.stop()
                if not self._collapsed:
                    self._fade_to(self.settings.active_opacity)
            elif not self._collapsed:
                if not self.underMouse():
                    self._fade_to(self.settings.idle_opacity)
                self._schedule_auto_hide()
        super().changeEvent(event)

    def enterEvent(self, event) -> None:
        self._hide_timer.stop()
        if self._collapsed:
            self._fade_to(min(1.0, self.settings.collapsed_opacity + 0.25))
        else:
            self._fade_to(self.settings.active_opacity)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._collapsed:
            self._fade_to(self.settings.collapsed_opacity)
        elif not self.isActiveWindow():
            self._fade_to(self.settings.idle_opacity)
            self._schedule_auto_hide()
        super().leaveEvent(event)

    def _schedule_auto_hide(self) -> None:
        if self.settings.auto_hide and not self.header.pin.isChecked() and not self._collapsed:
            self._hide_timer.start(max(300, self.settings.auto_hide_delay_ms))

    def _maybe_auto_hide(self) -> None:
        if self._collapsed or self.header.pin.isChecked() or self._capture_guard > 0:
            return
        if self._app_has_focus():
            return  # the user is interacting with Sidelight (panel, dialog or menu)
        if self._cursor_over_panel():
            self._schedule_auto_hide()
            return
        self.collapse(restore_focus=False)

    def _app_has_focus(self) -> bool:
        return QApplication.activeWindow() is not None or QApplication.activePopupWidget() is not None

    def _cursor_over_panel(self) -> bool:
        return self.frameGeometry().contains(QCursor.pos())

    def _on_pin_toggled(self, pinned: bool) -> None:
        set_glyph(self.header.pin, "unpin" if pinned else "pin", "text" if pinned else "text_dim", 16)
        self.header.pin.setToolTip("Unpin (allow auto-hide)" if pinned else "Keep open (don't auto-hide)")
        self.header.pin.setAccessibleName("Unpin" if pinned else "Keep open")
        if pinned:
            self._hide_timer.stop()
        elif not self.isActiveWindow():
            self._schedule_auto_hide()

    # ---- content helpers -------------------------------------------------------------------------------------

    def add_capture(self, capture: ScreenCapture) -> None:
        self.composer.add_capture(capture)

    def set_hotkeys(self, hotkeys: dict[str, str]) -> None:
        self.composer.set_hotkeys(hotkeys)
        region, toggle = hotkey_label(hotkeys.get("region", "")), hotkey_label(hotkeys.get("toggle", ""))
        snip_tip = f"Take a screenshot ({region})" if region else "Take a screenshot"
        self.header.snip.setToolTip(snip_tip)
        self.handle.toggle_tip = f"Open / tuck away Sidelight ({toggle})" if toggle else "Open / tuck away Sidelight"

    def set_busy(self, busy: bool) -> None:
        self.composer.set_busy(busy)
        self.handle.set_busy(busy)

    def set_dictation_state(self, state: str) -> None:
        self.composer.set_dictation_state(state)
        self.handle.set_listening(state == "listening")

    def notify_reply_ready(self) -> None:
        if self._collapsed:
            self.handle.set_unread(True)

    def show_status(self, text: str, *, error: bool = False, timeout_ms: int = 6000) -> None:
        label = self.content.status
        label.setObjectName("ErrorText" if error else "Status")
        label.style().unpolish(label)
        label.style().polish(label)
        label.setText(text)
        label.setVisible(True)
        self._status_timer.start(timeout_ms)

    def show_room_banner(self, app: str) -> None:
        """``app``'s window is smaller beside Sidelight until the user clicks Done."""
        self.content.room_banner.show_for(app)

    def hide_room_banner(self) -> None:
        self.content.room_banner.hide()

    def set_models(
        self,
        entries: list[tuple[str, str, str]],
        current: tuple[str, str],
        groups: dict[str, str] | None = None,
    ) -> None:
        """``entries`` are ``(provider id, model id, label)``; ``groups`` maps provider ids to section titles,
        shown as headers when the list spans more than one provider."""
        combo = self.header.model
        combo.blockSignals(True)
        combo.clear()
        show_headers = bool(groups) and len({provider_id for provider_id, _m, _l in entries}) > 1
        selected, last_group = -1, None
        for provider_id, model, label in entries:
            group_title = groups.get(provider_id, provider_id) if groups else provider_id
            if show_headers and provider_id != last_group:
                last_group = provider_id
                self._add_model_header(group_title)
            combo.addItem(label, f"{provider_id}::{model}")
            # Model ids come from the endpoint: shown as written, never as markup.
            combo.setItemData(combo.count() - 1, plain_tooltip(f"{model} · {group_title}"), Qt.ItemDataRole.ToolTipRole)
            if (provider_id, model) == current:
                selected = combo.count() - 1
        if selected < 0:
            selected = next((i for i in range(combo.count()) if combo.itemData(i)), 0)
        combo.insertSeparator(combo.count())
        combo.addItem("Manage models…", MANAGE_MODELS_KEY)
        combo.setCurrentIndex(selected)
        self._model_index = selected
        combo.blockSignals(False)

    def _add_model_header(self, title: str) -> None:
        combo = self.header.model
        combo.addItem(title.upper())
        item = combo.model().item(combo.count() - 1)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        font = item.font()
        font.setPointSizeF(max(7.0, font.pointSizeF() - 1.5))
        font.setBold(True)
        item.setFont(font)
        item.setForeground(QColor(PALETTE.text_faint))

    def _on_model_activated(self, index: int) -> None:
        key = self.header.model.itemData(index)
        if key == MANAGE_MODELS_KEY:
            self.header.model.setCurrentIndex(self._model_index)
            self.settings_requested.emit()
            return
        if isinstance(key, str) and "::" in key:
            self._model_index = index
            provider_id, model = key.split("::", 1)
            self.model_selected.emit(provider_id, model)
