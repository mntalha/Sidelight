"""Application controller: wires the panel, captures, hotkeys, model providers and the conversation."""

from __future__ import annotations

import argparse
import copy
import getpass
import logging
import os
import re
import sys
from collections.abc import Callable
from logging.handlers import RotatingFileHandler

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication, QDialog, QSystemTrayIcon

from glanceai import __version__
from glanceai.actions.fill import FieldFiller, FillResult
from glanceai.capture.models import ScreenCapture, WebPage, is_browser
from glanceai.capture.overlay import RegionSelector
from glanceai.capture.pointer import PointCapturer
from glanceai.chat.session import ChatSession
from glanceai.chat.streamer import ChatStreamer
from glanceai.config import ProviderSettings, SecretStore, Settings, app_home
from glanceai.llm.copilot import CopilotModel, CopilotProvider, CopilotService, default_model, sdk_available
from glanceai.llm.registry import create_provider, is_ready
from glanceai.llm.types import ProviderError
from glanceai.platform import win32
from glanceai.platform.hotkeys import HotkeyManager
from glanceai.platform.uia import UIAutomationService
from glanceai.single_instance import SingleInstance
from glanceai.ui.async_call import run_async
from glanceai.ui.chat_view import MessageWidget
from glanceai.ui.dialogs import attach_to, place_beside
from glanceai.ui.icons import app_icon, write_glyph_file
from glanceai.ui.panel import GlancePanel
from glanceai.ui.settings_dialog import SettingsDialog
from glanceai.ui.theme import PALETTE, resolve_theme, set_theme, stylesheet, ui_font
from glanceai.ui.tray import Tray
from glanceai.voice.dictation import Dictation

log = logging.getLogger(__name__)

CAPTURE_HIDE_DELAY_MS = 90  # time for DWM to drop the panel from captures before grabbing the screen
STREAM_RENDER_INTERVAL_MS = 50
PAGE_READ_TIMEOUT_S = 15
COPILOT = "copilot"
GROUP_TITLES = {"copilot": "GitHub Copilot", "demo": "Offline"}


def code_block(text: str) -> str:
    """A Markdown code block whose fence is longer than any backtick run inside the text."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


class GlanceApp(QObject):
    def __init__(
        self,
        settings: Settings,
        secrets: SecretStore,
        *,
        enable_hotkeys: bool = True,
        enable_tray: bool = True,
        persist: bool = True,
        discover_copilot: bool = False,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.secrets = secrets
        self._persist = persist
        self._enable_hotkeys = enable_hotkeys
        self._discover_copilot = discover_copilot
        self._copilot_loading = False
        self._dictation_guard = False
        self.session = ChatSession()
        self.streamer = ChatStreamer(self)
        self.panel = GlancePanel(settings.panel)
        self.uia = UIAutomationService() if win32.IS_WINDOWS else None  # shared by pointing, page reading, filling
        self.region = RegionSelector(lambda: self.settings.capture, self)
        self.pointer = PointCapturer(lambda: self.settings.capture, self, uia=self.uia)
        self.filler = FieldFiller(self.uia, lambda: self.settings.capture, parent=self)
        self.dictation = Dictation(lambda: self.settings.voice, parent=self)
        self.hotkeys = HotkeyManager(self)
        self.tray = Tray(app_icon(), self) if enable_tray and QSystemTrayIcon.isSystemTrayAvailable() else None
        self._settings_dialog: SettingsDialog | None = None
        self._assistant: MessageWidget | None = None
        self._assistant_text = ""
        self._assistant_model = ""
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._render_stream)

        p = self.panel
        p.send_requested.connect(self.send)
        p.stop_requested.connect(self.streamer.cancel)
        p.region_requested.connect(self.capture_region)
        p.new_chat_requested.connect(self.new_chat)
        p.settings_requested.connect(self.open_settings)
        p.model_selected.connect(self._on_model_selected)
        p.placement_changed.connect(self._on_placement_changed)
        p.page_requested.connect(lambda: self.read_page())
        p.dictate_requested.connect(self.toggle_dictation)
        self.filler.progress.connect(lambda text: self.panel.show_status(text, timeout_ms=60000))
        self.filler.filled.connect(self._on_filled)
        self.filler.failed.connect(self._on_fill_failed)
        self.dictation.state_changed.connect(self._on_dictation_state)
        self.dictation.level.connect(self.panel.composer.set_level)
        self.dictation.text_ready.connect(self._on_dictated)
        self.dictation.failed.connect(lambda text: self.panel.show_status(text, error=True, timeout_ms=8000))
        self.dictation.note.connect(lambda text: self.panel.show_status(text, timeout_ms=30000))
        self.streamer.delta.connect(self._on_delta)
        self.streamer.finished.connect(self._on_finished)
        self.streamer.failed.connect(self._on_failed)
        self.region.captured.connect(self._on_region_captured)
        self.region.cancelled.connect(p.end_capture)
        self.region.preferences_changed.connect(self._on_snip_preferences)
        self.pointer.captured.connect(self._on_point_captured)
        self.pointer.failed.connect(self._on_point_failed)
        self.hotkeys.activated.connect(self._on_hotkey, Qt.ConnectionType.QueuedConnection)
        hints = QGuiApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(self._on_color_scheme_changed)
        if self.tray is not None:
            self.tray.toggle_requested.connect(self.toggle_panel)
            self.tray.region_requested.connect(self.capture_region)
            self.tray.new_chat_requested.connect(self.new_chat)
            self.tray.settings_requested.connect(self.open_settings)
            self.tray.quit_requested.connect(self.quit)
            self.tray.display_menu.aboutToShow.connect(lambda: self.panel.build_display_menu(self.tray.display_menu))

    # ---- lifecycle -------------------------------------------------------------------------------------------

    def start(self) -> None:
        self.panel.place_on_screen(self._target_screen() or QGuiApplication.primaryScreen())
        self.panel.show()
        self._apply_settings()
        if not self.settings.panel.start_collapsed:
            self.panel.expand()
        self._start_hotkeys()
        if self.tray is not None:
            self.tray.show()
        copilot = self.settings.providers.get(COPILOT)
        if copilot is not None and (self.settings.provider == COPILOT or not copilot.models):
            self.load_copilot_models()  # first run: detect Copilot; otherwise warm up the runtime in the background

    def quit(self) -> None:
        self.hotkeys.stop()
        self.streamer.reset()
        self.dictation.shutdown()
        self.filler.cancel()
        self.pointer.shutdown()
        if self.uia is not None:
            self.uia.shutdown()
        if self.tray is not None:
            self.tray.hide()
        CopilotService.shutdown_current()
        QApplication.quit()

    def _start_hotkeys(self) -> None:
        if not self._enable_hotkeys:
            return
        errors = self.hotkeys.start(self.settings.hotkeys.bindings())
        if errors:
            details = "; ".join(f"{action}: {error}" for action, error in errors.items())
            self.panel.show_status(f"Some hotkeys are unavailable ({details}). Change them in Settings.", error=True)

    def _save(self) -> None:
        if self._persist:
            try:
                self.settings.save()
            except OSError as exc:
                log.warning("Could not save settings: %s", exc)

    def _apply_settings(self) -> None:
        if resolve_theme(self.settings.panel.theme) != PALETTE.name:
            self._apply_theme()
        self.panel.apply_settings(self.settings.panel)
        self.panel.composer.max_image_side = self.settings.capture.max_image_side
        win32.set_capture_excluded(int(self.panel.winId()), self.settings.capture.exclude_panel_from_capture)
        self.refresh_models()
        hotkeys = self.settings.hotkeys.bindings()
        self.panel.set_hotkeys(hotkeys)
        if self.tray is not None:
            self.tray.set_hotkeys(hotkeys)

    def _apply_theme(self) -> None:
        app = QApplication.instance()
        if app is not None:
            apply_theme(app, self.settings.panel.theme)
        self.panel.apply_theme()

    def _on_color_scheme_changed(self, _scheme) -> None:
        if self.settings.panel.theme == "system" and resolve_theme("system") != PALETTE.name:
            self._apply_theme()
            self.refresh_models()

    # ---- panel ---------------------------------------------------------------------------------------------------

    def _cursor_screen(self):
        return QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()

    def _target_screen(self):
        """Where Glance should appear: the mouse's monitor, the monitor it's kept on, or None (stay put)."""
        if self.settings.panel.follow_cursor_screen:
            return self._cursor_screen()
        return self.panel.pinned_screen()

    def toggle_panel(self) -> None:
        target = self._target_screen()
        moving = target is not None and target is not self.panel.current_screen()
        if self.panel.is_collapsed or moving:
            self.panel.expand(screen=target)  # also brings it over from another monitor
        elif not self.panel.isActiveWindow():
            self.panel.expand()
        else:
            self.panel.collapse()

    def _on_placement_changed(self) -> None:
        self._save()
        panel, side = self.settings.panel, self.panel.side
        if panel.follow_cursor_screen:
            self.panel.show_status(f"Glance opens on the monitor your mouse is on ({side} edge).")
        else:
            self.panel.show_status(f"Glance stays on {panel.display or 'this monitor'} ({side} edge).")

    def _on_hotkey(self, action: str) -> None:
        log.debug("hotkey %s", action)
        handlers = {
            "toggle": self.toggle_panel,
            "region": self.capture_region,
            "point": self.capture_point,
            "fill": self.fill_at_cursor,
            "dictate": self.toggle_dictation,
        }
        handlers.get(action, lambda: None)()

    # ---- captures ------------------------------------------------------------------------------------------------

    def capture_region(self) -> None:
        """Open the screenshot bar (pressing the hotkey again while it is open cancels it)."""
        if self.region.active:
            self.region.cancel()
            return
        self.panel.begin_capture()
        self._without_panel_in_capture(self.region.start)

    def capture_point(self, at: tuple[int, int] | None = None) -> None:
        """Capture the UI element under the mouse (or under the physical point ``at``)."""
        if self.pointer.busy:
            return
        x, y = at if at is not None else win32.cursor_pos()
        self.panel.begin_capture()
        self._without_panel_in_capture(lambda: self.pointer.capture(x, y))

    def _without_panel_in_capture(self, grab: Callable[[], None]) -> None:
        """Run ``grab`` while the panel is invisible to screen capture, so it never ends up in screenshots."""
        panel = self.panel
        if not panel.isVisible() or self.settings.capture.exclude_panel_from_capture:
            grab()
            return
        hwnd = int(panel.winId())
        if win32.set_capture_excluded(hwnd, True):
            restore = lambda: win32.set_capture_excluded(hwnd, False)  # noqa: E731
        else:  # older Windows: fade out instead
            opacity = panel.windowOpacity()
            panel.setWindowOpacity(0.0)
            restore = lambda: panel.setWindowOpacity(opacity)  # noqa: E731

        def run() -> None:
            try:
                grab()
            except Exception:  # noqa: BLE001
                log.exception("Screen capture failed")
                panel.end_capture()
                panel.show_status("Screen capture failed. See the log for details.", error=True)
            finally:
                restore()

        QTimer.singleShot(CAPTURE_HIDE_DELAY_MS, run)

    def _on_region_captured(self, capture: ScreenCapture, send_now: bool) -> None:
        self._deliver_capture(capture, send_now)

    def _on_point_captured(self, capture: ScreenCapture) -> None:
        self._deliver_capture(capture, self.settings.capture.auto_send)

    def _deliver_capture(self, capture: ScreenCapture, send_now: bool) -> None:
        """Add the capture to the message; with "Ask instantly" on it is sent to the agent right away.

        A capture of a browser window also brings along the full text of the page, read in the background.
        """
        first = not self.panel.composer.captures()
        self.panel.end_capture()
        self.panel.add_capture(capture)
        self.panel.expand(screen=self._target_screen())
        if self._should_read_page(capture):
            then = None
            if send_now:
                draft = self.panel.composer.input.toPlainText()
                then = lambda attached: self._send_after_page(capture, draft, attached)  # noqa: E731
            self.read_page(capture.hwnd, capture.app, then=then, quiet=not send_now)
            return
        if send_now:
            self._submit_captures()
        elif first:
            self.panel.show_status("Screenshot added. Add more or type your question, then press Enter.")

    def _submit_captures(self) -> None:
        if self.streamer.busy:
            self.panel.show_status("Screenshot attached. It will go with your next message (still answering).")
        else:
            self.panel.composer.submit()  # sends whatever is typed plus every attachment

    def _send_after_page(self, capture: ScreenCapture, draft: str, attached: bool) -> None:
        """Ask instantly, once the page is read; not if the user edited or sent the message in the meantime."""
        composer = self.panel.composer
        if any(c.id == capture.id for c in composer.captures()) and composer.input.toPlainText() == draft:
            self._submit_captures()
        elif attached:
            self.panel.show_status("Added the page text to your message. Press Enter when you're ready to send it.")

    def _should_read_page(self, capture: ScreenCapture) -> bool:
        return bool(
            self.uia is not None
            and self.settings.capture.read_web_pages
            and capture.hwnd
            and capture.kind != "screen"
            and is_browser(capture.app)
        )

    def _on_snip_preferences(self, mode: str, send_now: bool) -> None:
        self.settings.capture.snip_mode, self.settings.capture.auto_send = mode, send_now
        self._save()

    def _on_point_failed(self, message: str) -> None:
        self.panel.end_capture()
        self.panel.expand(screen=self._target_screen())
        self.panel.show_status(message, error=True)

    # ---- web pages -----------------------------------------------------------------------------------------------

    def read_page(
        self, hwnd: int = 0, app: str = "", *, then: Callable[[bool], None] | None = None, quiet: bool = False
    ) -> None:
        """Attach the full text of the page in browser window ``hwnd`` (default: the frontmost browser window).

        ``then(attached)`` runs afterwards, whether or not the page could be read.
        """
        if self.uia is None:
            self.panel.show_status("Reading web pages needs Windows UI Automation.", error=True)
            return
        if not hwnd:
            window = self._frontmost_browser()
            if window is None:
                self.panel.show_status("No browser window found. Open the page in Edge, Chrome or Firefox first.", error=True)
                return
            hwnd, app = window.hwnd, win32.process_name(window.pid)
        if not quiet:
            self.panel.show_status("Reading the web page…", timeout_ms=PAGE_READ_TIMEOUT_S * 1000)
        uia, limit = self.uia, self.settings.capture.max_page_chars

        def done(page, error: BaseException | None) -> None:
            attached = error is None and page is not None and bool(page.text.strip())
            if not attached:
                log.info("Could not read the page: %s", error)
                self.panel.show_status(
                    "Couldn't read the page's text (the browser didn't expose it). Try the globe button again.",
                    error=True,
                )
            else:
                self._attach_page(WebPage(page.title, page.url, page.text, app, page.truncated))
            if then is not None:
                then(attached)

        run_async(lambda: uia.read_page(hwnd, limit).result(timeout=PAGE_READ_TIMEOUT_S), done, self)

    def _attach_page(self, page: WebPage) -> None:
        composer = self.panel.composer
        for existing in composer.captures():
            if isinstance(existing, WebPage) and existing.url == page.url:
                composer.remove_capture(existing.id)  # a newer read of the same page replaces the old one
        composer.add_capture(page)
        size = f"{len(page.text):,} characters" + (", truncated" if page.truncated else "")
        self.panel.show_status(f"Added the full text of “{page.title or page.domain}” ({size}).")

    @staticmethod
    def _frontmost_browser() -> win32.WindowInfo | None:
        """The browser window in front; when every browser window is minimized, the most recently used one."""
        windows = win32.top_level_windows(exclude_pid=os.getpid(), include_minimized=True)
        browsers = [w for w in windows if w.title and is_browser(win32.process_name(w.pid))]
        return next((w for w in browsers if not w.minimized), browsers[0] if browsers else None)

    # ---- dictation ---------------------------------------------------------------------------------------------

    def toggle_dictation(self) -> None:
        if self.dictation.state == "idle" and (self.panel.is_collapsed or not self.panel.isVisible()):
            self.panel.expand(activate=False, screen=self._target_screen())
        self.dictation.toggle()

    def _on_dictation_state(self, state: str) -> None:
        self.panel.set_dictation_state(state)
        listening = state == "listening"
        if listening != self._dictation_guard:  # keep the panel open while listening
            self._dictation_guard = listening
            (self.panel.begin_capture if listening else self.panel.end_capture)()

    def _on_dictated(self, text: str) -> None:
        self.panel.expand(screen=self._target_screen())
        self.panel.composer.insert_text(text)
        if self.settings.voice.send_after:
            self.panel.composer.submit()

    # ---- filling fields ------------------------------------------------------------------------------------------

    def fill_at_cursor(self, at: tuple[int, int] | None = None) -> None:
        """Fill the text field under the mouse with the model's suggestion; typed text in the panel guides it."""
        if self.filler.busy:
            self.panel.show_status("Still filling the previous field…")
            return
        if self.uia is None:
            self.panel.show_status("Filling fields needs Windows UI Automation.", error=True)
            return
        pid, provider_settings = self.settings.active_provider()
        if provider_settings.kind == "demo":
            self.panel.expand(activate=False, screen=self._target_screen())
            self.panel.show_status(
                "Filling fields needs a real model. Pick one in the model menu (e.g. GitHub Copilot).", error=True
            )
            return
        model = self.settings.model or (provider_settings.models[0] if provider_settings.models else "")
        try:
            provider = create_provider(pid, provider_settings, self.secrets)
        except ProviderError as exc:
            self.panel.show_status(str(exc), error=True)
            return
        x, y = at if at is not None else win32.cursor_pos()
        instructions = self.panel.composer.input.toPlainText().strip()
        history = self.session.history_text()
        self.panel.handle.set_busy(True)
        self.panel.begin_capture()
        self._without_panel_in_capture(
            lambda: self.filler.start(x, y, provider=provider, model=model, instructions=instructions, history=history)
        )

    def _end_fill(self) -> None:
        self.panel.end_capture()
        self.panel.handle.set_busy(self.streamer.busy)

    def _on_filled(self, result: FillResult) -> None:
        self._end_fill()
        if result.method == "unchanged":
            self.panel.show_status(f"“{result.target.label()}” already says that, so Glance left it as it is.", timeout_ms=8000)
            return
        composer = self.panel.composer
        if result.instructions and composer.input.toPlainText().strip() == result.instructions:
            composer.input.clear()  # the typed instructions have been used
        app = result.app[:-4] if result.app.lower().endswith(".exe") else result.app
        caveat = "" if result.verified else " I couldn't confirm it took effect, so please check the field."
        body = f"Filled **{result.target.label()}** in {app or 'the app'}.{caveat}\n\n{code_block(result.text)}"
        previous = result.target.value.strip()
        if previous and result.method == "value":  # set directly, which most apps can't undo
            body += f"\n\nIt replaced this text:\n\n{code_block(previous)}"
        message = MessageWidget("assistant", "Glance · filled a field")
        message.set_markdown(body, done=True)
        self.panel.chat.add_message(message)
        undo = " Press Ctrl+Z in the field to undo." if result.method == "paste" else ""
        self.panel.show_status(f"Filled “{result.target.label()}”.{undo}", timeout_ms=8000)
        self.panel.notify_reply_ready()

    def _on_fill_failed(self, message: str) -> None:
        self._end_fill()
        self.panel.expand(activate=False, screen=self._target_screen())
        self.panel.show_status(message, error=True, timeout_ms=10000)

    # ---- models --------------------------------------------------------------------------------------------------

    @staticmethod
    def model_label(provider: ProviderSettings, model: str) -> str:
        if provider.kind == "demo":
            return "Offline demo"
        if provider.kind == "copilot":
            return provider.model_names.get(model) or model or "GitHub Copilot"
        return f"{model} · {provider.label}"

    def refresh_models(self) -> None:
        entries = []
        groups = dict(GROUP_TITLES)
        for pid, provider in self.settings.providers.items():
            groups.setdefault(pid, provider.label or pid)
            active = pid == self.settings.provider
            if not (active or is_ready(pid, provider, self.secrets)):
                continue
            models = list(provider.models)
            if active and self.settings.model and self.settings.model not in models:
                models.insert(0, self.settings.model)
            entries += [(pid, model, self.model_label(provider, model)) for model in models]
        self.panel.set_models(entries, (self.settings.provider, self.settings.model), groups)
        pid, provider = self.settings.active_provider()
        self.panel.chat.empty.set_info(
            self.settings.hotkeys.bindings(), self.model_label(provider, self.settings.model), provider.kind == "demo"
        )

    def _on_model_selected(self, provider_id: str, model: str) -> None:
        self.settings.provider, self.settings.model = provider_id, model
        self._save()
        self.refresh_models()
        if provider_id == COPILOT:
            self.load_copilot_models()  # starts the runtime now so the first answer is quick

    def load_copilot_models(self) -> None:
        """Fetch the Copilot model list in the background (also starts the shared Copilot runtime)."""
        provider = self.settings.providers.get(COPILOT)
        if not self._discover_copilot or provider is None or self._copilot_loading or not sdk_available():
            return
        self._copilot_loading = True
        instance = CopilotProvider(COPILOT, copy.deepcopy(provider), self.secrets.get(COPILOT))

        def fetch() -> list[CopilotModel]:
            instance.list_models()
            return instance.models_info

        run_async(fetch, self._on_copilot_models, self)

    def _on_copilot_models(self, models: list[CopilotModel] | None, error: BaseException | None) -> None:
        self._copilot_loading = False
        provider = self.settings.providers.get(COPILOT)
        if provider is None:
            return
        if error is not None or not models:
            log.info("GitHub Copilot unavailable: %s", error)
            if self.settings.provider == COPILOT:
                self.panel.show_status(str(error or "GitHub Copilot returned no models."), error=True, timeout_ms=15000)
            return
        first_time = not provider.models
        provider.models = [m.id for m in models]
        provider.model_names = {m.id: m.name for m in models}
        if self.settings.provider == "demo" and first_time:
            self.settings.provider, self.settings.model = COPILOT, default_model(models)
            self.panel.show_status(f"Connected to GitHub Copilot · {len(models)} models. Pick one in the model menu.")
        elif self.settings.provider == COPILOT and self.settings.model not in provider.models:
            self.settings.model = default_model(models)
        self._save()
        self.refresh_models()

    # ---- conversation --------------------------------------------------------------------------------------------

    def send(self, text: str, captures: list[ScreenCapture]) -> None:
        if self.streamer.busy:
            self.panel.composer.restore(text, captures)
            return
        pid, provider_settings = self.settings.active_provider()
        model = self.settings.model or (provider_settings.models[0] if provider_settings.models else "")
        try:
            provider = create_provider(pid, provider_settings, self.secrets)
        except ProviderError as exc:
            self.panel.composer.restore(text, captures)
            self.panel.show_status(str(exc), error=True)
            return

        self.session.add_user(text, captures)
        user = MessageWidget("user", "You", captures)
        user.set_user_text(text)
        self.panel.chat.add_message(user)
        self._assistant = MessageWidget("assistant", self.model_label(provider_settings, model))
        self._assistant.set_markdown("")
        self.panel.chat.add_message(self._assistant)
        self._assistant_text, self._assistant_model = "", model

        capture_cfg = self.settings.capture
        messages = self.session.build_messages(
            self.settings.system_prompt,
            images_in_history=capture_cfg.images_in_history,
            include_ui_text=capture_cfg.include_ui_text,
            max_ui_text_chars=capture_cfg.max_ui_text_chars,
        )
        self.panel.set_busy(True)
        self.streamer.start(provider, messages, model)

    def _on_delta(self, chunk: str) -> None:
        self._assistant_text += chunk
        if not self._render_timer.isActive():
            self._render_timer.start(STREAM_RENDER_INTERVAL_MS)

    def _render_stream(self) -> None:
        if self._assistant is not None:
            self._assistant.set_markdown(self._assistant_text)

    def _end_stream(self, text: str, note: str = "", *, error: bool = False) -> None:
        self._render_timer.stop()
        self.panel.set_busy(False)
        widget, self._assistant = self._assistant, None
        if widget is not None:
            widget.set_markdown(text, done=True)
            widget.body.setVisible(bool(text) or not note)
            widget.set_note(note, error=error)
        if text.strip():
            self.session.add_assistant(text, self._assistant_model)
        self.panel.notify_reply_ready()

    def _on_finished(self, text: str, cancelled: bool) -> None:
        self._end_stream(text, "Stopped." if cancelled else ("" if text.strip() else "The model returned an empty reply."))

    def _on_failed(self, message: str, partial: str) -> None:
        self._end_stream(partial, message, error=True)

    def new_chat(self) -> None:
        self.streamer.reset()
        self._render_timer.stop()
        self._assistant = None
        self.panel.set_busy(False)
        self.session.clear()
        self.panel.chat.clear()
        service = CopilotService.current()
        if service is not None:
            service.submit(service.reset())  # free the Copilot session now rather than on the next message
        if not self.panel.is_collapsed:
            self.panel.composer.focus_input()

    # ---- settings ------------------------------------------------------------------------------------------------

    def open_settings(self) -> None:
        if self._settings_dialog is not None:
            self._bring_to_front(self._settings_dialog)
            return
        self.hotkeys.stop()  # let the shortcut editors receive key combinations
        if self.panel.is_collapsed:
            self.panel.expand(focus_input=False)
        dialog = SettingsDialog(self.settings, self.secrets, self.panel)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(lambda code: self._on_settings_closed(dialog, code))
        self._settings_dialog = dialog
        attach_to(dialog, self.panel)  # owned by the panel, so it opens (and stays) in front of it
        screen = self.panel.current_screen() or QGuiApplication.primaryScreen()
        place_beside(dialog, self.panel.geometry_for(1.0), screen, self.panel.side)
        dialog.open()
        self._bring_to_front(dialog)

    @staticmethod
    def _bring_to_front(window) -> None:
        window.raise_()
        window.activateWindow()
        if QGuiApplication.platformName() == "windows":
            win32.force_foreground(int(window.winId()))

    def _on_settings_closed(self, dialog: SettingsDialog, code: int) -> None:
        self._settings_dialog = None
        if code == QDialog.DialogCode.Accepted:
            self.settings = dialog.result_settings()
            self._save()
            self._apply_settings()
            if self.settings.provider == COPILOT:
                self.load_copilot_models()
        self._start_hotkeys()


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="glanceai", description="Point at anything on your screen and ask an LLM.")
    parser.add_argument("--demo", action="store_true", help="use the offline demo model (nothing is saved)")
    parser.add_argument("--collapsed", action="store_true", help="start tucked away at the screen edge")
    parser.add_argument("--no-hotkeys", action="store_true", help="do not register global hotkeys")
    parser.add_argument("--version", action="version", version=f"GlanceAI {__version__}")
    return parser.parse_args(argv)


def setup_logging() -> None:
    for name in ("stdout", "stderr"):  # pythonw / the gui launcher have no console; give libraries a sink
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
    log_dir = app_home() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        RotatingFileHandler(log_dir / "glanceai.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    ]
    if sys.stderr is not None and not getattr(sys.stderr, "name", "") == os.devnull:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers)

    def excepthook(exc_type, exc, tb) -> None:
        logging.getLogger("glanceai").critical("Unhandled exception", exc_info=(exc_type, exc, tb))

    sys.excepthook = excepthook


def apply_theme(app: QApplication, theme: str = "light") -> None:
    """Activate a theme (light | dark | system) for the whole application."""
    palette = set_theme(theme)
    hints = app.styleHints()
    if theme == "system":
        if hasattr(hints, "unsetColorScheme"):
            hints.unsetColorScheme()
    elif hasattr(hints, "setColorScheme"):  # keeps native bits (spin arrows, check boxes) in step with our palette
        hints.setColorScheme(Qt.ColorScheme.Light if palette.name == "light" else Qt.ColorScheme.Dark)
    app.setFont(ui_font(10))
    arrow = write_glyph_file("chevron_down", palette.text_dim, 10, app_home() / "cache")
    app.setStyleSheet(stylesheet(combo_arrow=arrow))


def run(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    args = _parse_args(argv[1:])
    setup_logging()
    win32.set_app_user_model_id("GlanceAI.Desktop")
    app = QApplication(argv[:1])
    app.setApplicationName("GlanceAI")
    app.setApplicationDisplayName("Glance")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(app_icon())

    instance = SingleInstance(f"GlanceAI-{getpass.getuser()}")
    if not instance.acquire():
        log.info("GlanceAI is already running; asked it to show itself")
        return 0

    settings = Settings.load()
    apply_theme(app, settings.panel.theme)
    if args.demo:
        settings.provider, settings.model = "demo", "demo"
    if args.collapsed:
        settings.panel.start_collapsed = True
    controller = GlanceApp(
        settings,
        SecretStore(),
        enable_hotkeys=not args.no_hotkeys,
        persist=not args.demo,
        discover_copilot=not args.demo,
    )
    instance.message_received.connect(lambda _message: controller.panel.expand(screen=controller._target_screen()))
    controller.start()
    log.info("GlanceAI %s started (provider=%s, model=%s)", __version__, settings.provider, settings.model)
    return app.exec()
