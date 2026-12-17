"""Conversation view: message rows rendered from Markdown, plus the empty state."""

from __future__ import annotations

import html
import math

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QCursor, QDesktopServices, QFont, QGuiApplication, QPixmap, QTextOption
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from sidelight.actions.steps import looks_like_instruction
from sidelight.capture.models import CommandOutput, KeptAttachment, ScreenCapture, WebPage
from sidelight.platform.hotkeys import hotkey_label, shortcut_label
from sidelight.ui.dialogs import attach_to
from sidelight.ui.history_view import RecentRow
from sidelight.ui.icons import logo_pixmap, set_glyph
from sidelight.ui.markdown_render import parse_action, render_markdown
from sidelight.ui.text import plain_tooltip
from sidelight.ui.theme import PALETTE, document_css

KEPT_GLYPHS = {"page": "globe", "output": "terminal"}  # anything else a message had attached was a screenshot
RECENT_CHATS = 5  # the conversations an empty chat offers to carry on with
MAX_LINK_TIP = 300


def link_tooltip(url: QUrl) -> str:
    """What a web link in a reply shows while the mouse is on it: the whole address as the browser gets it (a
    look-alike name shows as the xn--… it really is), never as markup. "" for anything else."""
    if url.scheme() not in ("http", "https"):
        return ""
    address = bytes(url.toEncoded().data()).decode("ascii", "replace")
    if len(address) > MAX_LINK_TIP:
        address = address[: MAX_LINK_TIP - 1] + "…"
    return plain_tooltip(f"Opens {address}")


def capture_pixmap(capture: ScreenCapture) -> QPixmap:
    pixmap = QPixmap()
    pixmap.loadFromData(capture.image_png, "PNG")
    return pixmap


class ImagePreview(QDialog):
    """Click a capture thumbnail to see what will be (or was) sent."""

    def __init__(self, capture: ScreenCapture, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle(capture.short_label)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        pixmap = capture_pixmap(capture)
        screen = QGuiApplication.primaryScreen().availableGeometry()
        bound = QSize(int(screen.width() * 0.7), int(screen.height() * 0.7))
        if pixmap.width() > bound.width() or pixmap.height() > bound.height():
            pixmap = pixmap.scaled(bound, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        layout = QVBoxLayout(self)
        image = QLabel()
        image.setPixmap(pixmap)
        layout.addWidget(image)
        meta = QLabel(f"{capture.short_label}   ·   {capture.width} × {capture.height} px")
        meta.setTextFormat(Qt.TextFormat.PlainText)
        meta.setObjectName("Dim")
        layout.addWidget(meta)


class CaptureThumb(QLabel):
    """Clickable capture image. ``fit=True`` keeps the whole image (scaled down to fit ``size``);
    otherwise the image is cropped to fill a fixed-size thumbnail."""

    def __init__(
        self, capture: ScreenCapture, size: QSize | None = None, parent: QWidget | None = None, *, fit: bool = False
    ) -> None:
        super().__init__(parent)
        size = size or QSize(72, 44)
        self.capture = capture
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(plain_tooltip(f"{capture.short_label}\n{capture.width} × {capture.height} px — click to preview"))
        pixmap = capture_pixmap(capture)
        dpr = self.devicePixelRatioF() or 1.0
        if fit and not pixmap.isNull():
            scale = min(1.0, size.width() / pixmap.width(), size.height() / pixmap.height())
            size = QSize(max(1, round(pixmap.width() * scale)), max(1, round(pixmap.height() * scale)))
        mode = Qt.AspectRatioMode.IgnoreAspectRatio if fit else Qt.AspectRatioMode.KeepAspectRatioByExpanding
        scaled = pixmap.scaled(
            int(size.width() * dpr), int(size.height() * dpr), mode, Qt.TransformationMode.SmoothTransformation
        )
        scaled.setDevicePixelRatio(dpr)
        self.setFixedSize(size)
        self.setPixmap(scaled)
        self.setScaledContents(False)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setObjectName("Thumb")

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            preview = ImagePreview(self.capture, self.window())
            attach_to(preview, self.window())  # keeps it in front of the always-on-top panel
            preview.show()


class MarkdownView(QTextBrowser):
    """Read-only rich text that grows to fit its content (the surrounding list scrolls, not this)."""

    place_requested = Signal(str)  # "Show where" on a code block: its text
    fill_requested = Signal(str)  # "Fill" on a code block: its text
    run_requested = Signal(str, str)  # "Run" on a command's code block: its text and language tag
    step_requested = Signal(str)  # "Show where" after a step that says to click something: the step
    selection_finished = Signal(str, QPoint)  # text selected with the mouse in a finished reply, where it ended
    selection_cleared = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setOpenLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.viewport().setAutoFillBackground(False)
        self.document().setDocumentMargin(1)
        self.document().documentLayout().documentSizeChanged.connect(self._fit)
        self.anchorClicked.connect(self._on_anchor)
        self.highlighted.connect(self._on_link_hovered)
        self._link_tip = False
        self.selectionChanged.connect(self._on_selection_changed)
        self.code_blocks: list[str] = []
        self.code_langs: list[str] = []
        self.steps: list[str] = []
        self.action_key = ""
        self._source: tuple[str, str] = ("plain", "")
        self._placeable = False
        self._runnable = False
        self._apply_colors()
        self.setFixedHeight(20)

    def selected_text(self) -> str:
        """The selection as plain text (Qt marks line breaks in a selection with U+2029)."""
        return self.textCursor().selectedText().replace("\u2029", "\n").replace("\u2028", "\n").strip()

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if self._placeable and event.button() == Qt.MouseButton.LeftButton and self.selected_text():
            self.selection_finished.emit(self.selected_text(), event.globalPosition().toPoint())

    def _on_selection_changed(self) -> None:
        if not self.textCursor().hasSelection():
            self.selection_cleared.emit()

    def _apply_colors(self) -> None:
        self.setStyleSheet(f"QTextBrowser {{ background: transparent; border: none; color: {PALETTE.text}; }}")
        self.document().setDefaultStyleSheet(document_css())

    def apply_theme(self) -> None:
        """Re-render with the current palette (colours are baked into the generated HTML)."""
        self._apply_colors()
        kind, text = self._source
        if kind == "markdown":
            self.set_markdown(text, placeable=self._placeable, runnable=self._runnable)
        else:
            self.set_plain(text)

    def set_markdown(self, text: str, *, placeable: bool = False, runnable: bool = False) -> None:
        self._source = ("markdown", text)
        self._placeable = placeable
        self._runnable = runnable
        rendered = render_markdown(text, placeable, runnable)
        self.code_blocks = rendered.code_blocks
        self.code_langs = rendered.code_langs
        self.steps = rendered.steps
        self.action_key = rendered.action_key
        self.setHtml(rendered.html)
        self._fit()

    def set_plain(self, text: str) -> None:
        self._source = ("plain", text)
        self.code_blocks = []
        self.code_langs = []
        self.steps = []
        self.action_key = ""
        self.setPlainText(text)
        self._fit()

    def _fit(self, *_args) -> None:
        height = math.ceil(self.document().size().height()) + 2
        if height != self.height():
            self.setFixedHeight(height)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def wheelEvent(self, event) -> None:
        event.ignore()  # let the conversation scroll

    def _on_link_hovered(self, url: QUrl) -> None:
        """Where a link in a reply really goes, while the mouse is on it: its text can say anything."""
        tip = link_tooltip(url)
        if tip:
            QToolTip.showText(QCursor.pos(), tip, self)
            self._link_tip = True
        elif self._link_tip:
            QToolTip.hideText()
            self._link_tip = False

    def _on_anchor(self, url: QUrl) -> None:
        action = parse_action(url.toString(), self.action_key)  # links in the model's own text never match
        if action is not None:
            kind, index = action
            if kind == "step":
                if self._placeable and 0 <= index < len(self.steps):
                    self.step_requested.emit(self.steps[index])
            elif 0 <= index < len(self.code_blocks):
                if kind == "place" and self._placeable:
                    self.place_requested.emit(self.code_blocks[index])
                elif kind == "fill" and self._placeable:
                    self.fill_requested.emit(self.code_blocks[index])
                elif kind == "run" and self._placeable and self._runnable:
                    lang = self.code_langs[index] if index < len(self.code_langs) else ""
                    self.run_requested.emit(self.code_blocks[index], lang)
                elif kind == "copy":
                    QGuiApplication.clipboard().setText(self.code_blocks[index])
                    QToolTip.showText(QCursor.pos(), "Copied", self)
        elif url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)


class SelectionBar(QFrame):
    """Floats over text selected in a reply: Fill a box with it, or show where it goes."""

    fill_clicked = Signal()
    place_clicked = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("SnipBar")
        self.text = ""
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(0)
        for glyph, label, tip, signal in (
            ("fill", "Fill", "Click a text box next: the selected text goes into it", self.fill_clicked),
            ("place", "Show where", "Point at where the selected text goes on your screen", self.place_clicked),
        ):
            button = QToolButton()
            set_glyph(button, glyph, "accent", 14)
            button.setText(label)
            button.setToolTip(tip)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(signal)
            layout.addWidget(button)
        self.hide()


class PageBadge(QFrame):
    """A web page attached to a message: globe, title and address."""

    def __init__(self, page: WebPage, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.page = page
        self.setObjectName("Chip")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 10, 4)
        layout.setSpacing(8)
        icon = QLabel()
        set_glyph(icon, "globe", "accent", 16)
        layout.addWidget(icon)
        label = QLabel()
        label.setObjectName("Dim")
        label.setTextFormat(Qt.TextFormat.PlainText)
        text = f"{page.title or page.domain} · {page.domain}" if page.domain else (page.title or "Web page")
        label.setText(label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 300))
        size = f"{len(page.text):,} characters of page text" + (" (truncated)" if page.truncated else "")
        self.setToolTip(plain_tooltip(f"{page.title}\n{page.url}\n{size}"))
        layout.addWidget(label, 1)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)


def output_tooltip(output: CommandOutput) -> str:
    return plain_tooltip(f"{output.command.strip()[:600]}\n\n{output.shell} · {output.state} · {output.folder}")


class OutputBadge(QFrame):
    """A command's output attached to a message: the command and how it ended."""

    def __init__(self, output: CommandOutput, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.output = output
        self.setObjectName("Chip")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 10, 4)
        layout.setSpacing(8)
        icon = QLabel()
        set_glyph(icon, "terminal", "accent", 16)
        layout.addWidget(icon)
        label = QLabel()
        label.setObjectName("Dim")
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setText(label.fontMetrics().elidedText(f"{output.first_line} · {output.state}", Qt.TextElideMode.ElideRight, 300))
        self.setToolTip(output_tooltip(output))
        layout.addWidget(label, 1)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)


class KeptBadge(QFrame):
    """What a message reopened from the history had attached, of which only the name was kept."""

    def __init__(self, kept: KeptAttachment, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.kept = kept
        self.setObjectName("Chip")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 10, 4)
        layout.setSpacing(8)
        icon = QLabel()
        set_glyph(icon, KEPT_GLYPHS.get(kept.kind, "camera"), "text_faint", 16)
        layout.addWidget(icon)
        label = QLabel()
        label.setObjectName("Faint")
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setText(label.fontMetrics().elidedText(kept.label or "Attachment", Qt.TextElideMode.ElideRight, 300))
        what = {"page": "The page's text", "output": "The command's output"}.get(kept.kind, "The screenshot")
        self.setToolTip(plain_tooltip(f"{kept.label}\n\n{what} wasn't kept in the history, only its name."))
        self.setAccessibleName(f"{kept.label} (not kept)")
        layout.addWidget(label, 1)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)


class MessageWidget(QFrame):
    place_requested = Signal(str, bool)  # text, exact (a code block or selection) or not (the whole reply: the model picks)
    fill_requested = Signal(str)  # a code block or selection to put into the text box the user clicks next
    run_requested = Signal(str, str)  # a command's code block to run once the user allows it: its text, language

    def __init__(
        self,
        role: str,
        author: str,
        captures: list | None = None,
        parent: QWidget | None = None,
        *,
        placeable: bool = False,
        runnable: bool = False,
    ) -> None:
        super().__init__(parent)
        self.role = role
        self.text = ""
        self.placeable = placeable  # a model's reply: offer "Show where this goes" once it's complete
        self.runnable = runnable  # and Run on its commands
        self.setObjectName("UserMessage" if role == "user" else "AssistantMessage")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*((10, 8, 10, 8) if role == "user" else (2, 2, 2, 2)))
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(6)
        avatar = QLabel()
        if role == "user":
            set_glyph(avatar, "person", "text_dim", 16)
        else:
            avatar.setPixmap(logo_pixmap(18))
        header.addWidget(avatar)
        name = QLabel(author)
        name.setTextFormat(Qt.TextFormat.PlainText)  # model names come from the endpoint
        name.setObjectName("Author")
        header.addWidget(name)
        header.addStretch(1)
        self.place_button = QToolButton()
        set_glyph(self.place_button, "place", "text_faint", 14)
        self.place_button.setToolTip("Show where this goes on your screen")
        self.place_button.setAccessibleName("Show where this goes")
        self.place_button.clicked.connect(lambda: self.place_requested.emit(self.text, False))
        self.place_button.setVisible(False)
        header.addWidget(self.place_button)
        self.copy_button = QToolButton()
        set_glyph(self.copy_button, "copy", "text_faint", 14)
        self.copy_button.setToolTip("Copy response")
        self.copy_button.setAccessibleName("Copy response")
        self.copy_button.clicked.connect(self._copy_all)
        self.copy_button.setVisible(False)
        header.addWidget(self.copy_button)
        layout.addLayout(header)

        outputs = [c for c in captures or [] if isinstance(c, CommandOutput)]
        pages = [c for c in captures or [] if isinstance(c, WebPage)]
        shots = [c for c in captures or [] if isinstance(c, ScreenCapture)]
        kept = [c for c in captures or [] if isinstance(c, KeptAttachment)]
        if shots:
            thumbs = QHBoxLayout()
            thumbs.setSpacing(6)
            if len(shots) == 1:  # a single screenshot is shown large: it's what the agent is looking at
                thumbs.addWidget(CaptureThumb(shots[0], QSize(340, 200), fit=True))
            else:
                for capture in shots[:6]:
                    thumbs.addWidget(CaptureThumb(capture, QSize(96, 60)))
            thumbs.addStretch(1)
            layout.addLayout(thumbs)
        for page in pages:
            layout.addWidget(PageBadge(page))
        for output in outputs:
            layout.addWidget(OutputBadge(output))
        for item in kept:
            layout.addWidget(KeptBadge(item))

        self.body = MarkdownView()
        self.body.place_requested.connect(lambda text: self.place_requested.emit(text, True))
        self.body.step_requested.connect(lambda text: self.place_requested.emit(text, False))  # the model reads the step
        self.body.fill_requested.connect(self.fill_requested)
        self.body.run_requested.connect(self.run_requested)
        self.body.selection_finished.connect(self._show_selection_bar)
        self.body.selection_cleared.connect(self._hide_selection_bar)
        layout.addWidget(self.body)
        self.note = QLabel()
        self.note.setTextFormat(Qt.TextFormat.PlainText)  # errors quote what the endpoint said
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.note.setVisible(False)
        layout.addWidget(self.note)
        self.selection_bar = SelectionBar(self)
        self.selection_bar.fill_clicked.connect(lambda: self._use_selection(self.fill_requested.emit))
        # Selected text that says what to do ("Click …", "Set the timeout to 30") isn't what gets pasted: the model
        # picks that out of it (or the control to click). Anything else is pasted as selected.
        self.selection_bar.place_clicked.connect(
            lambda: self._use_selection(lambda text: self.place_requested.emit(text, not looks_like_instruction(text)))
        )

    def _show_selection_bar(self, text: str, global_pos: QPoint) -> None:
        bar = self.selection_bar
        bar.text = text
        bar.adjustSize()
        point = self.mapFromGlobal(global_pos)
        x = min(max(4, point.x() - bar.width() // 2), max(4, self.width() - bar.width() - 4))
        y = point.y() - bar.height() - 10
        if y < 0:
            y = point.y() + 14
        bar.move(x, y)
        bar.show()
        bar.raise_()

    def _hide_selection_bar(self) -> None:
        self.selection_bar.hide()

    def _use_selection(self, emit) -> None:
        text = self.selection_bar.text
        self.selection_bar.hide()
        if text:
            emit(text)

    def set_user_text(self, text: str) -> None:
        self.text = text
        self.body.set_plain(text)
        self.body.setVisible(bool(text))

    def set_markdown(self, text: str, *, done: bool = False) -> None:
        self.text = text
        placeable = self.placeable and done and bool(text.strip())
        self.body.set_markdown(text if text else "…", placeable=placeable, runnable=placeable and self.runnable)
        self.copy_button.setVisible(done and bool(text))
        self.place_button.setVisible(placeable)

    def set_note(self, text: str, *, error: bool = False) -> None:
        self.note.setObjectName("ErrorText" if error else "Faint")
        self.note.setText(text)
        self.note.style().unpolish(self.note)
        self.note.style().polish(self.note)
        self.note.setVisible(bool(text))

    def add_card(self, card: QWidget) -> None:
        """Something to answer under the reply (e.g. :class:`sidelight.ui.ask_card.AskCard`)."""
        self.layout().addWidget(card)

    def _copy_all(self) -> None:
        QGuiApplication.clipboard().setText(self.text)
        QToolTip.showText(self.copy_button.mapToGlobal(self.copy_button.rect().bottomLeft()), "Copied", self)

    def apply_theme(self) -> None:
        self.body.apply_theme()


class EmptyState(QWidget):
    settings_requested = Signal()
    history_requested = Signal()  # "Show all chats"
    chat_requested = Signal(str)  # a recent conversation clicked: its id

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 40, 12, 12)
        layout.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(logo_pixmap(48))
        logo.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(logo)
        title = QLabel("Show me what you're working on.")
        title.setObjectName("EmptyTitle")
        title.setWordWrap(True)
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(title)
        self.tips = QLabel()
        self.tips.setWordWrap(True)
        self.tips.setTextFormat(Qt.TextFormat.RichText)
        self.tips.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.tips.setObjectName("Dim")
        layout.addWidget(self.tips)
        self.model_hint = QLabel()
        self.model_hint.setWordWrap(True)
        self.model_hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.model_hint.setObjectName("Faint")
        self.model_hint.linkActivated.connect(lambda _link: self.settings_requested.emit())
        layout.addWidget(self.model_hint)
        self.recent_chats: list = []
        self.recent_rows: list[RecentRow] = []
        self.recent = QWidget()  # the last few conversations, to carry on with a click, and Show all chats
        self.recent.setAccessibleName("Recent conversations")
        recent = QVBoxLayout(self.recent)
        recent.setContentsMargins(0, 14, 0, 0)
        recent.setSpacing(2)
        heading = QLabel("Recent conversations")
        heading.setObjectName("Dim")
        heading.setContentsMargins(6, 0, 0, 4)
        bold = QFont(heading.font())
        bold.setBold(True)
        heading.setFont(bold)
        recent.addWidget(heading)
        self._recent_list = QVBoxLayout()
        self._recent_list.setSpacing(2)
        recent.addLayout(self._recent_list)
        self.show_all = QLabel()  # rich text: only Sidelight's own words and link
        self.show_all.setObjectName("Faint")
        self.show_all.setContentsMargins(6, 4, 0, 0)
        self.show_all.linkActivated.connect(lambda _href: self.history_requested.emit())
        recent.addWidget(self.show_all)
        self.recent.setVisible(False)
        layout.addWidget(self.recent)

    def set_recent(self, chats: list) -> None:
        """The last few conversations kept (:class:`sidelight.chat.history.ChatSummary`), to open again with a click."""
        self.recent_chats = list(chats[:RECENT_CHATS])
        for row in self.recent_rows:
            row.setParent(None)
            row.deleteLater()
        self.recent_rows = [RecentRow(chat) for chat in self.recent_chats]
        for row in self.recent_rows:
            row.clicked.connect(lambda _checked=False, value=row.value: self.chat_requested.emit(value))
            self._recent_list.addWidget(row)
            row.show()
        self.show_all.setText(
            f'<a href="history" style="color: {PALETTE.accent}; text-decoration: none;">Show all chats</a> '
            f"({shortcut_label('Ctrl+H')})"
        )
        self.recent.setVisible(bool(self.recent_rows))

    def set_info(self, hotkeys: dict[str, str], model_label: str, is_demo: bool) -> None:
        key = f'<span style="color: {PALETTE.text};"><b>{{}}</b></span>'
        rows = [
            (hotkeys.get("dictate"), "talk instead of typing"),
            (hotkeys.get("region"), "take a screenshot and add it to your message"),
            (hotkeys.get("point"), "show it whatever is under your mouse"),
            (hotkeys.get("toggle"), "show / tuck away this panel"),
        ]
        lines = [f"{key.format(html.escape(hotkey_label(k)))} &nbsp;{what}" for k, what in rows if k]
        lines.append(f"{key.format(shortcut_label('Ctrl+V'))} &nbsp;paste an image")
        self.tips.setText("<br>".join(lines))
        if is_demo:
            self.model_hint.setTextFormat(Qt.TextFormat.RichText)
            self.model_hint.setText(
                f'Offline demo mode. <a href="settings" style="color: {PALETTE.accent};">Connect a model</a>'
            )
        else:
            self.model_hint.setTextFormat(Qt.TextFormat.PlainText)  # model names come from the endpoint
            self.model_hint.setText(f"Model: {model_label}")


class ChatView(QScrollArea):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        container = QWidget()
        container.setObjectName("ChatContainer")
        self._layout = QVBoxLayout(container)
        self._layout.setContentsMargins(0, 4, 8, 4)
        self._layout.setSpacing(14)
        self.empty = EmptyState()
        self._layout.addWidget(self.empty)
        self._layout.addStretch(1)
        self.setWidget(container)
        self.viewport().setAutoFillBackground(False)
        self._stick = True
        bar = self.verticalScrollBar()
        bar.valueChanged.connect(lambda value: setattr(self, "_stick", value >= bar.maximum() - 24))
        bar.rangeChanged.connect(lambda _lo, hi: bar.setValue(hi) if self._stick else None)

    def messages(self) -> list[MessageWidget]:
        return [w for w in self.widget().findChildren(MessageWidget) if w.parent() is self.widget()]

    def add_message(self, widget: MessageWidget) -> MessageWidget:
        self.empty.hide()
        self._layout.insertWidget(self._layout.count() - 1, widget)
        self._stick = True
        QTimer.singleShot(0, self.scroll_to_bottom)
        return widget

    def clear(self) -> None:
        for widget in self.messages():
            widget.setParent(None)
            widget.deleteLater()
        self.empty.show()

    def apply_theme(self) -> None:
        for message in self.messages():
            message.apply_theme()
        self.empty.set_recent(self.empty.recent_chats)  # its link has the theme's colour

    def scroll_to_bottom(self) -> None:
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())
