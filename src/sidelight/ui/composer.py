"""Message composer: attachments (screenshots, web pages), the input box, dictation and send/stop."""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QImage, QPainter, QTextCursor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sidelight.capture.models import CommandOutput, ScreenCapture, WebPage
from sidelight.capture.screens import encode_png
from sidelight.platform import DEFAULT_MIC
from sidelight.platform.hotkeys import hotkey_label, shortcut_label
from sidelight.ui.chat_view import CaptureThumb, output_tooltip
from sidelight.ui.icons import set_glyph
from sidelight.ui.mic_picker import MicMonitor, MicPicker, draw_level_bars
from sidelight.ui.text import plain_tooltip
from sidelight.ui.theme import PALETTE

MAX_INPUT_LINES = 8
ENV_LABEL_CHARS = 14  # longer environment names are shortened on the button
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}
PLACEHOLDER = "Ask Sidelight anything…"
Attachment = ScreenCapture | WebPage | CommandOutput


def image_files(mime) -> list[Path]:
    """Local image files carried by a drag-and-drop or paste (e.g. dragged from File Explorer)."""
    if not mime.hasUrls():
        return []
    paths = [Path(url.toLocalFile()) for url in mime.urls() if url.isLocalFile()]
    return [path for path in paths if path.suffix.lower() in IMAGE_SUFFIXES]


def page_tooltip(page: WebPage) -> str:
    size = f"{len(page.text):,} characters of page text" + (" (truncated)" if page.truncated else "")
    return plain_tooltip(f"{page.title}\n{page.url}\n{size}")


class CaptureChip(QFrame):
    removed = Signal(str)

    def __init__(self, capture: Attachment, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.capture = capture
        self.setObjectName("Chip")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 2, 4)
        layout.setSpacing(6)
        if isinstance(capture, (WebPage, CommandOutput)):
            icon = QLabel()
            set_glyph(icon, "globe" if isinstance(capture, WebPage) else "terminal", "accent", 20)
            icon.setFixedSize(QSize(30, 40))
            icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(icon)
            tooltip = page_tooltip(capture) if isinstance(capture, WebPage) else output_tooltip(capture)
        else:
            layout.addWidget(CaptureThumb(capture, QSize(64, 40)))
            tooltip = plain_tooltip(capture.short_label)
        label = QLabel()
        label.setObjectName("Dim")
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setText(label.fontMetrics().elidedText(capture.short_label, Qt.TextElideMode.ElideRight, 140))
        label.setToolTip(tooltip)
        layout.addWidget(label)
        close = QToolButton()
        close.setObjectName("ChipClose")
        set_glyph(close, "close", "text_dim", 10)
        close.setIconSize(QSize(10, 10))
        close.setToolTip("Remove")
        close.setAccessibleName(f"Remove {capture.short_label}")
        close.clicked.connect(lambda: self.removed.emit(capture.id))
        layout.addWidget(close)


class LevelMeter(QWidget):
    """Five little bars that move with the microphone level while dictating."""

    def __init__(self, parent: QWidget | None = None, *, color_role: str = "danger") -> None:
        super().__init__(parent)
        self.setFixedSize(26, 18)
        self.level = 0.0
        self.color_role = color_role

    def set_level(self, level: float) -> None:
        self.level = max(float(level), self.level * 0.7)  # quick attack, gentle decay
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_level_bars(painter, QRectF(self.rect()), self.level, QColor(getattr(PALETTE, self.color_role)))


class ElidedLabel(QLabel):
    """One line that ends in "…" when it doesn't fit, instead of being cut off; ``text()`` stays the full text."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        rect = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, rect.width())
        alignment = int(self.alignment()) | int(Qt.AlignmentFlag.AlignVCenter)
        self.style().drawItemText(painter, rect, alignment, self.palette(), self.isEnabled(), text, self.foregroundRole())


class InputBox(QTextEdit):
    submit = Signal()
    escape = Signal()
    image_pasted = Signal(QImage)
    image_file_dropped = Signal(QImage, str)  # image, file name

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Input")
        self.setAcceptRichText(False)
        self.setTabChangesFocus(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(2)
        self.document().documentLayout().documentSizeChanged.connect(self._fit)
        self._fit()

    def _fit(self, *_args) -> None:
        line = self.fontMetrics().lineSpacing()
        content = math.ceil(self.document().size().height())
        height = max(line + 6, min(content, line * MAX_INPUT_LINES + 6)) + 2
        self.setFixedHeight(height)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
            event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        ):
            self.submit.emit()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.escape.emit()
            return
        super().keyPressEvent(event)

    def canInsertFromMimeData(self, source) -> bool:
        return source.hasImage() or bool(image_files(source)) or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source) -> None:
        if source.hasImage():
            image = QImage(source.imageData())
            if not image.isNull():
                self.image_pasted.emit(image)
                return
        files = image_files(source)
        if files:
            for path in files:
                image = QImage(str(path))
                if not image.isNull():
                    self.image_file_dropped.emit(image, path.name)
            return
        super().insertFromMimeData(source)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self._set_focus_style(True)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self._set_focus_style(False)

    def _set_focus_style(self, focused: bool) -> None:
        frame = self.parentWidget()
        if frame is not None:
            frame.setProperty("focused", focused)
            frame.style().unpolish(frame)
            frame.style().polish(frame)


class Composer(QFrame):
    send_requested = Signal(str, list)  # text, [ScreenCapture | WebPage]
    stop_requested = Signal()
    fill_requested = Signal()  # the Fill button: click a text box, the model fills it
    agent_requested = Signal(str)  # the Do it button: Sidelight does the typed task in a window the user picks
    apply_requested = Signal()  # Autofill: the job application in the user's browser tab, or the application browser
    remember_requested = Signal()  # Autofill's menu: remember the answers the user filled in themselves
    apply_extension_requested = Signal()  # Autofill's menu: set Autofill up in the user's own browser
    apply_browser_requested = Signal()  # Autofill's menu: open the application browser
    apply_profile_requested = Signal()  # Autofill's menu: Settings → Apply
    page_requested = Signal()
    dictate_requested = Signal()
    microphone_chosen = Signal(str)  # a microphone's name ("" = the Windows default)
    voice_settings_requested = Signal()
    escape_pressed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Composer")
        self._captures: list[Attachment] = []
        self._busy = False
        self._hint_text = ""
        self._dictate_key = ""
        self.dictation_state = "idle"
        self.max_image_side = 1600
        self.microphone = ""  # for dictation; "" is the Windows default
        self._mic_monitor: MicMonitor | None = None  # made on first use
        self._mic_picker: MicPicker | None = None  # the open picker

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 6)
        layout.setSpacing(6)

        self._chip_scroll = QScrollArea()
        self._chip_scroll.setWidgetResizable(True)
        self._chip_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._chip_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._chip_scroll.setFixedHeight(58)
        self._chip_scroll.viewport().setAutoFillBackground(False)
        strip = QWidget()
        strip.setObjectName("ChipStrip")
        self._chip_layout = QHBoxLayout(strip)
        self._chip_layout.setContentsMargins(0, 0, 0, 0)
        self._chip_layout.setSpacing(6)
        self._chip_layout.addStretch(1)
        self._chip_scroll.setWidget(strip)
        self._chip_scroll.setVisible(False)
        layout.addWidget(self._chip_scroll)

        self.input = InputBox(self)
        self.input.setPlaceholderText(PLACEHOLDER)
        self.input.setAccessibleName("Message")
        self.input.submit.connect(self.submit)
        self.input.escape.connect(self.escape_pressed)
        self.input.image_pasted.connect(self._add_pasted_image)
        self.input.image_file_dropped.connect(self._add_image_file)
        layout.addWidget(self.input)

        bar = QHBoxLayout()
        bar.setSpacing(2)
        self.fill_button = QToolButton()
        set_glyph(self.fill_button, "fill", "text_dim", 16)
        self.fill_button.setToolTip("Fill a text box: click the box next, and the model writes what belongs there")
        self.fill_button.setAccessibleName("Fill a text box")
        self.fill_button.clicked.connect(self.fill_requested)
        bar.addWidget(self.fill_button)
        self.page_button = QToolButton()
        set_glyph(self.page_button, "globe", "text_dim", 16)
        self.page_button.setToolTip("Read a web page you have open (adds its full text): you pick which one")
        self.page_button.setAccessibleName("Read a web page")
        self.page_button.clicked.connect(self.page_requested)
        bar.addWidget(self.page_button)
        self.mic_button = QToolButton()
        set_glyph(self.mic_button, "mic", "text_dim", 16)
        self.mic_button.clicked.connect(self.dictate_requested)
        self.mic_button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.mic_button.customContextMenuRequested.connect(lambda _pos: self.toggle_mic_picker())
        bar.addWidget(self.mic_button)
        self.mic_menu_button = QToolButton()  # with the mic, a split button: the arrow picks the microphone
        set_glyph(self.mic_menu_button, "chevron_down", "text_dim", 10)
        self.mic_menu_button.setIconSize(QSize(10, 10))
        self.mic_menu_button.setFixedWidth(16)
        self.mic_menu_button.setAccessibleName("Choose the microphone")
        self.mic_menu_button.clicked.connect(self.toggle_mic_picker)
        bar.addWidget(self.mic_menu_button)
        self.env_button = QToolButton()  # the environment in use; its menu is filled in by the app as it opens
        self.env_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.env_button.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        self.env_menu = QMenu(self.env_button)
        self.env_menu.setToolTipsVisible(True)
        self.env_button.setMenu(self.env_menu)
        bar.addWidget(self.env_button)
        self.environment = ""
        self.set_environment("")
        self.level_meter = LevelMeter()
        self.level_meter.setVisible(False)
        bar.addWidget(self.level_meter)
        bar.addSpacing(4)
        self.hint = ElidedLabel()
        self.hint.setObjectName("Faint")
        bar.addWidget(self.hint, 1)  # takes the room up to the send button, shortened with "…" when narrow
        self.apply_button = self._build_apply_button()
        bar.addWidget(self.apply_button)
        self.agent_button = QToolButton()
        self.agent_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.agent_button.clicked.connect(lambda: self.agent_requested.emit(self.input.toPlainText().strip()))
        self._agent_key = ""
        self._task_running = False
        self.set_task_running(False)
        bar.addWidget(self.agent_button)
        self.send_button = QToolButton()
        self.send_button.setObjectName("SendButton")
        self.send_button.setIconSize(QSize(16, 16))
        self.send_button.clicked.connect(self._on_send_clicked)
        bar.addWidget(self.send_button)
        layout.addLayout(bar)
        self.set_busy(False)
        self.set_dictation_state("idle")

    def _build_apply_button(self) -> QToolButton:
        """Autofill, small, next to Do it; its arrow has Remember my answers, setting Autofill up in the browser, the
        application browser and the profile."""
        button = QToolButton()
        set_glyph(button, "apply", "text_dim", 16)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        button.setToolTip(plain_tooltip(
            "Autofill: fill in the job application in the tab you're looking at in your browser (with Sidelight's "
            "extension) or in the application browser, from your profile (Settings → Apply). You check every value "
            "first, and it never submits.\nThe arrow: Remember my answers, setting Autofill up in your browser, the "
            "application browser and your profile."
        ))
        button.setAccessibleName("Autofill a job application")
        button.clicked.connect(self.apply_requested)
        menu = QMenu(button)
        for text, signal in (
            ("Autofill this application", self.apply_requested),
            ("Remember my answers", self.remember_requested),
            (None, None),
            ("Set up Autofill in my browser…", self.apply_extension_requested),
            ("Open the application browser", self.apply_browser_requested),
            ("Applicant profile…", self.apply_profile_requested),
        ):
            if text is None:
                menu.addSeparator()
                continue
            action = QAction(text, menu)
            action.triggered.connect(signal)
            menu.addAction(action)
        button.setMenu(menu)
        self.apply_menu = menu
        return button

    # ---- captures ----------------------------------------------------------------------------------------

    def captures(self) -> list[Attachment]:
        return list(self._captures)

    def add_capture(self, capture: Attachment) -> None:
        self._captures.append(capture)
        chip = CaptureChip(capture)
        chip.removed.connect(self.remove_capture)
        self._chip_layout.insertWidget(self._chip_layout.count() - 1, chip)
        self._chip_scroll.setVisible(True)

    def remove_capture(self, capture_id: str) -> None:
        self._captures = [c for c in self._captures if c.id != capture_id]
        for chip in self._chip_scroll.widget().findChildren(CaptureChip):
            if chip.capture.id == capture_id:
                chip.setParent(None)
                chip.deleteLater()
        self._chip_scroll.setVisible(bool(self._captures))

    def clear_captures(self) -> None:
        for capture in list(self._captures):
            self.remove_capture(capture.id)

    def _add_pasted_image(self, image: QImage) -> None:
        png, width, height = encode_png(image, self.max_image_side)
        self.add_capture(ScreenCapture(png, width, height, "clipboard"))

    def _add_image_file(self, image: QImage, name: str) -> None:
        png, width, height = encode_png(image, self.max_image_side)
        self.add_capture(ScreenCapture(png, width, height, "file", window_title=name))

    # ---- sending -----------------------------------------------------------------------------------------

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.send_button.setProperty("busy", busy)
        self.send_button.style().unpolish(self.send_button)
        self.send_button.style().polish(self.send_button)
        if busy:
            set_glyph(self.send_button, "stop", "text", 16)
            self.send_button.setToolTip("Stop generating")
            self.send_button.setAccessibleName("Stop generating")
        else:
            set_glyph(self.send_button, "send", "on_accent", 16)
            self.send_button.setToolTip(
                f"Send ({shortcut_label('Enter')}) · new line: {shortcut_label('Shift+Enter')}"
            )
            self.send_button.setAccessibleName("Send")

    def set_environment(self, name: str) -> None:
        """The environment in use ("" = none): its name shows on the button."""
        self.environment = name
        set_glyph(self.env_button, "layers", "accent" if name else "text_dim", 16)
        self.env_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon if name else Qt.ToolButtonStyle.ToolButtonIconOnly
        )
        self.env_button.setText(name if len(name) <= ENV_LABEL_CHARS else name[: ENV_LABEL_CHARS - 1] + "…")
        tip = (
            f"Environment in use: {name}. Its values go with your messages, Fill, Do it and the commands Sidelight "
            "runs; secret values never go to the model."
            if name
            else "Environment: none. Use the values you saved for your work (endpoints, IDs, keys) with one."
        )
        self.env_button.setToolTip(plain_tooltip(tip))
        self.env_button.setAccessibleName(f"Environment: {name or 'none'}")

    def set_hotkeys(self, hotkeys: dict[str, str]) -> None:
        hotkeys = {action: hotkey_label(keys) for action, keys in hotkeys.items()}  # "⌃⌥F" on a Mac
        fill = hotkeys.get("fill")
        tip = "Fill a text box: click the box next, and the model writes what belongs there"
        self.fill_button.setToolTip(f"{tip} (or point at it and press {fill})" if fill else tip)
        self._agent_key = hotkeys.get("agent", "")
        self.set_task_running(self._task_running)
        self._dictate_key = hotkeys.get("dictate", "")
        point = hotkeys.get("point")
        self._hint_text = f"{point}: capture what's under the mouse" if point else ""
        self.set_dictation_state(self.dictation_state)

    def set_task_running(self, running: bool) -> None:
        """While Sidelight does a task, Do it becomes Stop task."""
        self._task_running = running
        self.agent_button.setText("Stop task" if running else "Do it")
        set_glyph(self.agent_button, "stop" if running else "agent", "danger" if running else "text_dim", 16)
        if running:
            self.agent_button.setToolTip("Stop the task Sidelight is doing (Esc works too)")
            return
        key = f"\nOr press {self._agent_key} in the app you want it to work in." if self._agent_key else ""
        self.agent_button.setToolTip(
            "Do it: Sidelight does what you typed (nothing typed: your last message), in a window you pick, and shows "
            f"you each step on that window. It asks before risky steps, and Esc stops it.{key}"
        )

    def set_dictation_state(self, state: str) -> None:
        """idle | listening | transcribing: mic button, level meter, hint and placeholder follow the dictation."""
        self.dictation_state = state
        key = f" ({self._dictate_key})" if self._dictate_key else ""
        listening, transcribing = state == "listening", state == "transcribing"
        set_glyph(self.mic_button, "mic_on" if listening else "mic", "danger" if listening else "text_dim", 16)
        self.mic_button.setEnabled(not transcribing)
        self.mic_button.setAccessibleName("Stop dictating" if listening else "Dictate")
        # Microphone names come from the devices: shown as written, never as markup.
        self.mic_button.setToolTip(plain_tooltip(
            (f"Stop and transcribe{key}" if listening else f"Dictate instead of typing{key}")
            + f"\nMicrophone: {self.microphone or DEFAULT_MIC} (right-click or the arrow to change)"
        ))
        self.mic_menu_button.setToolTip(plain_tooltip(f"Choose the microphone · now: {self.microphone or DEFAULT_MIC}"))
        self.level_meter.setVisible(listening)
        if not listening:
            self.level_meter.set_level(0.0)
        if listening:
            self.hint.setText("Listening… pause to finish")
            self.input.setPlaceholderText("Speak now…")
        elif transcribing:
            self.hint.setText("Transcribing…")
            self.input.setPlaceholderText("Transcribing…")
        else:
            self.hint.setText(self._hint_text)
            self.input.setPlaceholderText(PLACEHOLDER)

    def set_level(self, level: float) -> None:
        self.level_meter.set_level(level)

    # ---- microphone ----------------------------------------------------------------------------------------

    def set_microphone(self, name: str) -> None:
        """The microphone dictation uses ("" = the Windows default); shown in the tooltips and the picker."""
        self.microphone = name
        self.set_dictation_state(self.dictation_state)

    def toggle_mic_picker(self) -> None:
        """Open the microphone picker above the mic button, or close it when it's open."""
        if self._mic_picker is not None:
            self._mic_picker.close()
            return
        if self._mic_monitor is None:
            self._mic_monitor = MicMonitor(self)
        picker = MicPicker(self.microphone, self._mic_monitor, self)
        picker.chosen.connect(self._on_microphone_chosen)
        picker.settings_requested.connect(self.voice_settings_requested)
        picker.closed.connect(self._on_mic_picker_closed)
        self._mic_picker = picker
        picker.show_at(self.mic_menu_button)

    def close_mic_picker(self) -> None:
        """Close the picker and stop measuring the microphones (e.g. when Sidelight quits)."""
        if self._mic_picker is not None:
            self._mic_picker.close()
        if self._mic_monitor is not None:
            self._mic_monitor.shutdown()
            self._mic_monitor = None

    def _on_microphone_chosen(self, name: str) -> None:
        self.set_microphone(name)
        self.microphone_chosen.emit(name)

    def _on_mic_picker_closed(self) -> None:
        self._mic_picker = None

    def insert_text(self, text: str) -> None:
        """Insert dictated text at the cursor (replacing any selection), with spaces around it where needed."""
        cursor = self.input.textCursor()
        document = self.input.document()  # its positions count UTF-16 units, like the cursor's
        start, end = cursor.selectionStart(), cursor.selectionEnd()
        if start > 0 and not document.characterAt(start - 1).isspace():
            text = " " + text
        after = document.characterAt(end)  # the end of the text reads as a paragraph separator (a space)
        if after not in ("", "\x00") and not after.isspace():
            text += " "
        cursor.insertText(text)
        self.input.setTextCursor(cursor)
        self.focus_input()

    def focus_input(self) -> None:
        self.input.setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_send_clicked(self) -> None:
        if self._busy:
            self.stop_requested.emit()
        else:
            self.submit()

    def submit(self) -> None:
        if self._busy:
            return
        text = self.input.toPlainText().strip()
        captures = self.captures()
        if not text and not captures:
            return
        self.input.clear()
        self.clear_captures()
        self.send_requested.emit(text, captures)

    def restore(self, text: str, captures: list[Attachment]) -> None:
        """Put back a message that could not be sent."""
        if text and not self.input.toPlainText().strip():
            self.input.setPlainText(text)
            self.input.moveCursor(QTextCursor.MoveOperation.End)  # keep typing/dictating after it
        known = {c.id for c in self._captures}
        for capture in captures:
            if capture.id not in known:
                self.add_capture(capture)
