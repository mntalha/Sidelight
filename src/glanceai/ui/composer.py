"""Message composer: attached captures, the input box and send/stop."""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from glanceai.capture.models import ScreenCapture
from glanceai.capture.screens import encode_png
from glanceai.ui.chat_view import CaptureThumb
from glanceai.ui.icons import set_glyph

MAX_INPUT_LINES = 8
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}


def image_files(mime) -> list[Path]:
    """Local image files carried by a drag-and-drop or paste (e.g. dragged from File Explorer)."""
    if not mime.hasUrls():
        return []
    paths = [Path(url.toLocalFile()) for url in mime.urls() if url.isLocalFile()]
    return [path for path in paths if path.suffix.lower() in IMAGE_SUFFIXES]


class CaptureChip(QFrame):
    removed = Signal(str)

    def __init__(self, capture: ScreenCapture, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.capture = capture
        self.setObjectName("Chip")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 2, 4)
        layout.setSpacing(6)
        layout.addWidget(CaptureThumb(capture, QSize(64, 40)))
        label = QLabel()
        label.setObjectName("Dim")
        label.setText(label.fontMetrics().elidedText(capture.short_label, Qt.TextElideMode.ElideRight, 140))
        label.setToolTip(capture.short_label)
        layout.addWidget(label)
        close = QToolButton()
        close.setObjectName("ChipClose")
        set_glyph(close, "close", "text_dim", 10)
        close.setIconSize(QSize(10, 10))
        close.setToolTip("Remove")
        close.clicked.connect(lambda: self.removed.emit(capture.id))
        layout.addWidget(close)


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
    send_requested = Signal(str, list)  # text, [ScreenCapture]
    stop_requested = Signal()
    region_requested = Signal()
    escape_pressed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Composer")
        self._captures: list[ScreenCapture] = []
        self._busy = False
        self.max_image_side = 1600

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
        self.input.setPlaceholderText("Ask about your screen…")
        self.input.submit.connect(self.submit)
        self.input.escape.connect(self.escape_pressed)
        self.input.image_pasted.connect(self._add_pasted_image)
        self.input.image_file_dropped.connect(self._add_image_file)
        layout.addWidget(self.input)

        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.region_button = QToolButton()
        set_glyph(self.region_button, "camera", "text_dim", 16)
        self.region_button.clicked.connect(self.region_requested)
        bar.addWidget(self.region_button)
        self.hint = QLabel()
        self.hint.setObjectName("Faint")
        bar.addWidget(self.hint)
        bar.addStretch(1)
        self.send_button = QToolButton()
        self.send_button.setObjectName("SendButton")
        self.send_button.setIconSize(QSize(16, 16))
        self.send_button.clicked.connect(self._on_send_clicked)
        bar.addWidget(self.send_button)
        layout.addLayout(bar)
        self.set_busy(False)

    # ---- captures ----------------------------------------------------------------------------------------

    def captures(self) -> list[ScreenCapture]:
        return list(self._captures)

    def add_capture(self, capture: ScreenCapture) -> None:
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
        else:
            set_glyph(self.send_button, "send", "on_accent", 16)
            self.send_button.setToolTip("Send (Enter) · new line: Shift+Enter")

    def set_hotkeys(self, hotkeys: dict[str, str]) -> None:
        region = hotkeys.get("region")
        self.region_button.setToolTip(f"Take a screenshot ({region})" if region else "Take a screenshot")
        point = hotkeys.get("point")
        self.hint.setText(f"{point}: capture what's under the mouse" if point else "")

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

    def restore(self, text: str, captures: list[ScreenCapture]) -> None:
        """Put back a message that could not be sent."""
        if text and not self.input.toPlainText().strip():
            self.input.setPlainText(text)
        known = {c.id for c in self._captures}
        for capture in captures:
            if capture.id not in known:
                self.add_capture(capture)
