"""The translucent side panel that tucks itself away at the screen edge.

The window's *visible width* animates between ``peek`` (only the handle strip shows) and the full panel width,
while the content inside stays a fixed size anchored to the window's left edge. That gives a slide-in effect
without ever spilling onto a neighbouring monitor.
"""

from __future__ import annotations

import logging
import math
import os

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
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
    QColor,
    QCursor,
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
    QComboBox,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from glanceai.capture.models import ScreenCapture
from glanceai.config import PanelSettings
from glanceai.platform import win32
from glanceai.ui.chat_view import ChatView
from glanceai.ui.composer import Composer
from glanceai.ui.icons import glyph_pixmap, logo_pixmap, refresh_glyphs, set_glyph
from glanceai.ui.theme import PALETTE

log = logging.getLogger(__name__)

CORNER_RADIUS = 14
MANAGE_MODELS_KEY = "__manage__"


def _native_windows() -> bool:
    """True when Qt drives real Win32 windows (not the offscreen platform used by tests)."""
    return QGuiApplication.platformName() == "windows"


def _tool_button(glyph: str, tooltip: str, *, checkable: bool = False) -> QToolButton:
    button = QToolButton()
    set_glyph(button, glyph, "text_dim", 16)
    button.setToolTip(tooltip)
    button.setCheckable(checkable)
    button.setAutoRaise(True)
    return button


class HandleStrip(QWidget):
    """The always-visible grip on the panel's left edge: click to slide the panel in or out, or click the
    camera to take a screenshot without opening the panel first."""

    clicked = Signal()
    snip_clicked = Signal()

    SNIP_TOP = 50  # y of the camera glyph
    STATUS_Y = 38  # centre of the streaming/unread dot

    def __init__(self, width: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(width)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self._hover = self._snip_hover = self._busy = self._unread = self._pressed = False
        self._pulse = 0.0
        self._logo = logo_pixmap(16)
        self.toggle_tip = "Open / tuck away Glance"
        self.snip_tip = "Take a screenshot"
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

    def snip_rect(self) -> QRectF:
        return QRectF(2, self.SNIP_TOP - 4, self.width() - 4, 24)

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

    def _on_pulse(self, value: float) -> None:
        self._pulse = float(value)
        self.update()

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = self._snip_hover = False
        self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:
        snip_hover = self.snip_rect().contains(event.position())
        if snip_hover != self._snip_hover:
            self._snip_hover = snip_hover
            self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        position = event.position()
        if event.button() == Qt.MouseButton.LeftButton and self._pressed and self.rect().contains(position.toPoint()):
            if self.snip_rect().contains(position):
                self.snip_clicked.emit()
            else:
                self.clicked.emit()
        self._pressed = False

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            tip = self.snip_tip if self.snip_rect().contains(QPointF(event.pos())) else self.toggle_tip
            QToolTip.showText(event.globalPos(), tip, self)
            return True
        return super().event(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        if self._hover:
            path = QPainterPath()
            path.addRoundedRect(QRectF(0, 0, w + CORNER_RADIUS, h), CORNER_RADIUS, CORNER_RADIUS)
            painter.setClipRect(QRectF(0, 0, w, h))
            painter.fillPath(path, QColor(*PALETTE.handle_hover))
            painter.setClipping(False)
        painter.setPen(QPen(QColor(*PALETTE.handle_line), 1))
        painter.drawLine(QPointF(w - 0.5, 14), QPointF(w - 0.5, h - 14))
        painter.drawPixmap(round((w - 16) / 2), 14, self._logo)
        if self._snip_hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(*PALETTE.handle_hover))
            painter.drawRoundedRect(self.snip_rect(), 5, 5)
        camera = glyph_pixmap("camera", PALETTE.text if self._snip_hover else PALETTE.text_dim, 16)
        painter.drawPixmap(round((w - 16) / 2), self.SNIP_TOP, camera)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(*(PALETTE.grip_hover if self._hover else PALETTE.grip)))
        for dy in (-8, 0, 8):
            painter.drawEllipse(QPointF(w / 2, h / 2 + dy), 1.6, 1.6)
        if self._busy or self._unread:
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
        title = QLabel("Glance")
        title.setObjectName("Title")
        layout.addWidget(title)
        layout.addSpacing(6)
        self.model = QComboBox()
        self.model.setObjectName("ModelCombo")
        self.model.setToolTip("Model")
        self.model.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.model.setMinimumContentsLength(8)
        self.model.setMaxVisibleItems(28)
        self.model.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.model, 1)
        layout.addSpacing(4)
        self.snip = _tool_button("camera", "Take a screenshot")
        self.pin = _tool_button("pin", "Keep open (don't auto-hide)", checkable=True)
        self.new_chat = _tool_button("add", "New chat (Ctrl+L)")
        self.settings = _tool_button("settings", "Settings (Ctrl+,)")
        self.collapse = _tool_button("chevron_right", "Tuck away (Esc)")
        for button in (self.snip, self.pin, self.new_chat, self.settings, self.collapse):
            layout.addWidget(button)


class PanelContent(QWidget):
    def __init__(self, settings: PanelSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._alpha = settings.background_alpha
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.handle = HandleStrip(settings.peek)
        outer.addWidget(self.handle)
        body = QWidget()
        column = QVBoxLayout(body)
        column.setContentsMargins(10, 10, 12, 12)
        column.setSpacing(8)
        self.header = Header()
        self.chat = ChatView()
        self.status = QLabel()
        self.status.setObjectName("Status")
        self.status.setWordWrap(True)
        self.status.setVisible(False)
        self.composer = Composer()
        column.addWidget(self.header)
        column.addWidget(self.chat, 1)
        column.addWidget(self.status)
        column.addWidget(self.composer)
        outer.addWidget(body, 1)

    def set_background_alpha(self, alpha: int) -> None:
        self._alpha = max(60, min(255, alpha))
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), CORNER_RADIUS, CORNER_RADIUS)
        painter.fillPath(path, QColor(*PALETTE.panel_rgb, self._alpha))
        painter.setPen(QPen(QColor(*PALETTE.panel_border), 1))
        painter.drawPath(path)


class GlancePanel(QWidget):
    send_requested = Signal(str, list)
    stop_requested = Signal()
    region_requested = Signal()
    new_chat_requested = Signal()
    settings_requested = Signal()
    model_selected = Signal(str, str)

    def __init__(self, settings: PanelSettings) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("Glance")
        self.settings = settings
        self.content = PanelContent(settings, self)
        self.header, self.chat = self.content.header, self.content.chat
        self.composer, self.handle = self.content.composer, self.content.handle
        self._screen: QScreen | None = None
        self._progress = 0.0 if settings.start_collapsed else 1.0
        self._collapsed = settings.start_collapsed
        self._previous_foreground = 0
        self._capture_guard = 0
        self._model_index = 0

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
        self.handle.snip_clicked.connect(self.region_requested)
        self.header.snip.clicked.connect(self.region_requested)
        self.header.collapse.clicked.connect(lambda: self.collapse())
        self.header.pin.toggled.connect(self._on_pin_toggled)
        self.header.new_chat.clicked.connect(self.new_chat_requested)
        self.header.settings.clicked.connect(self.settings_requested)
        self.header.model.activated.connect(self._on_model_activated)
        self.composer.send_requested.connect(self.send_requested)
        self.composer.stop_requested.connect(self.stop_requested)
        self.composer.region_requested.connect(self.region_requested)
        self.composer.escape_pressed.connect(lambda: self.collapse())
        self.chat.empty.settings_requested.connect(self.settings_requested)
        for keys, slot in (
            ("Ctrl+L", self.new_chat_requested.emit),
            ("Ctrl+,", self.settings_requested.emit),
            ("Esc", lambda: self.collapse()),
        ):
            QShortcut(QKeySequence(keys), self).activated.connect(slot)
        QGuiApplication.instance().screenRemoved.connect(self._on_screen_removed)
        self.setWindowOpacity(settings.collapsed_opacity if self._collapsed else settings.active_opacity)

    # ---- placement -------------------------------------------------------------------------------------------

    @property
    def is_collapsed(self) -> bool:
        return self._collapsed

    @property
    def progress(self) -> float:
        return self._progress

    def current_screen(self) -> QScreen | None:
        return self._screen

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

    def geometry_for(self, progress: float) -> QRect:
        avail = (self._screen or QGuiApplication.primaryScreen()).availableGeometry()
        s = self.settings
        width = self._full_width(avail)
        visible = round(s.peek + progress * (width - s.peek))
        gap = round(progress * s.margin)
        x = avail.x() + avail.width() - gap - visible
        return QRect(x, avail.y() + s.margin, visible, self._height(avail))

    def _full_width(self, avail: QRect) -> int:
        return max(320, min(self.settings.width, avail.width() - 2 * self.settings.margin))

    def _height(self, avail: QRect) -> int:
        return max(240, avail.height() - 2 * self.settings.margin)

    def _apply_progress(self, value: float) -> None:
        self._progress = float(value)
        if self._screen is not None:
            self.setGeometry(self.geometry_for(self._progress))

    def _on_screen_geometry(self, _rect) -> None:
        self.place_on_screen(self._screen)

    def _on_screen_removed(self, screen: QScreen) -> None:
        if screen is self._screen:
            self._screen = None
            self.place_on_screen(QGuiApplication.primaryScreen())

    def apply_settings(self, settings: PanelSettings) -> None:
        self.settings = settings
        self.handle.setFixedWidth(settings.peek)
        self.content.set_background_alpha(settings.background_alpha)
        self.place_on_screen(self._screen)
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

    # ---- expand / collapse -------------------------------------------------------------------------------------

    def expand(self, *, activate: bool = True, focus_input: bool = True, screen: QScreen | None = None) -> None:
        if screen is not None and screen is not self._screen:
            self.place_on_screen(screen)
        elif self._screen is None:
            self.place_on_screen()
        if activate and _native_windows():
            foreground = win32.foreground_window()
            if foreground and win32.window_pid(foreground) != os.getpid():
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
            if _native_windows():
                win32.force_foreground(int(self.winId()))
            if focus_input:
                self.composer.focus_input()

    def collapse(self, *, restore_focus: bool = True) -> None:
        was_active = self.isActiveWindow()
        self._collapsed = True
        self._hide_timer.stop()
        self._animate_to(0.0)
        self._fade_to(self.settings.collapsed_opacity)
        if was_active and restore_focus and self._previous_foreground and _native_windows():
            win32.force_foreground(self._previous_foreground)

    def toggle(self) -> None:
        if self._collapsed:
            self.expand()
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
            return  # the user is interacting with Glance (panel, dialog or menu)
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
        if pinned:
            self._hide_timer.stop()
        elif not self.isActiveWindow():
            self._schedule_auto_hide()

    # ---- content helpers -------------------------------------------------------------------------------------

    def add_capture(self, capture: ScreenCapture) -> None:
        self.composer.add_capture(capture)

    def set_hotkeys(self, hotkeys: dict[str, str]) -> None:
        self.composer.set_hotkeys(hotkeys)
        region, toggle = hotkeys.get("region"), hotkeys.get("toggle")
        snip_tip = f"Take a screenshot ({region})" if region else "Take a screenshot"
        self.header.snip.setToolTip(snip_tip)
        self.handle.snip_tip = snip_tip
        self.handle.toggle_tip = f"Open / tuck away Glance ({toggle})" if toggle else "Open / tuck away Glance"

    def set_busy(self, busy: bool) -> None:
        self.composer.set_busy(busy)
        self.handle.set_busy(busy)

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
            combo.setItemData(combo.count() - 1, f"{model} · {group_title}", Qt.ItemDataRole.ToolTipRole)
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
