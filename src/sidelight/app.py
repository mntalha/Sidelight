"""Application controller: wires the panel, captures, hotkeys, model providers and the conversation."""

from __future__ import annotations

import argparse
import copy
import getpass
import logging
import os
import re
import subprocess
import sys
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRect, Qt, QThread, QTimer
from PySide6.QtGui import QActionGroup, QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QSystemTrayIcon, QWidget
from shiboken6 import isValid

from sidelight import __version__, crash, privacy
from sidelight.actions.agent import AgentRun, ComputerAgent, grab_area
from sidelight.actions.commands import (
    CommandResult,
    CommandRunner,
    CommandSpec,
    command_problem,
    default_shell,
    risks,
    run_prompt,
    shell_for,
    shell_name,
)
from sidelight.actions.fill import FieldFiller, FillResult, FillReview
from sidelight.actions.locate import LocateResult, Locator
from sidelight.actions.snippets import request_body
from sidelight.apply.assistant import ApplyAssistant, Review
from sidelight.apply.bridge import BridgeServer
from sidelight.apply.browser import NO_PAGE, NOT_OPEN
from sidelight.apply.extension import HostSetup, bundled_manifest
from sidelight.apply.fill_page import (
    ANSWERED,
    ATTACHED,
    DRAFTED,
    FAILED,
    FILLED,
    NEEDED,
    SKIPPED,
    UNCHANGED,
    FieldResult,
    FillReport,
)
from sidelight.apply.learning import Learned, apply_learned, would_change
from sidelight.apply.live import Question
from sidelight.apply.mapping import can_remember
from sidelight.apply.profile import load_profile, save_profile
from sidelight.capture.field_pick import FieldPicker, PickTarget
from sidelight.capture.models import CommandOutput, ScreenCapture, WebPage, is_browser
from sidelight.capture.overlay import RegionSelector
from sidelight.capture.pointer import PointCapturer
from sidelight.capture.screens import ScreenGeom, encode_png, screen_geoms
from sidelight.chat.asks import ASKS_PROMPT, DO, Ask, mentions_chat, take_ask, visible_part
from sidelight.chat.history import ChatHistory, ChatSummary, new_chat_id
from sidelight.chat.session import ChatSession, Turn
from sidelight.chat.streamer import ChatStreamer
from sidelight.config import ProviderSettings, SecretStore, Settings, app_home, migrate_legacy_home
from sidelight.environments import environment_prompt, facts, secret_values, values
from sidelight.geometry import Rect
from sidelight.llm.copilot import (
    CopilotModel,
    CopilotProvider,
    CopilotService,
    default_model,
    delete_session_files,
    sdk_available,
)
from sidelight.llm.registry import create_provider, is_ready
from sidelight.llm.types import ProviderError
from sidelight.platform import BACKEND, DEFAULT_MIC, TASK_MANAGER, TRAY, capabilities, desktop
from sidelight.platform.accessibility import TAB_SWITCH_WAIT_S, BrowserTab, PlaceTarget, create_service
from sidelight.platform.apps import app_label
from sidelight.platform.hotkeys import HotkeyManager, shortcut_label
from sidelight.platform.input import click_at, copy_text
from sidelight.redact import HIDDEN_PROMPT, LogFilter, redact, redactor
from sidelight.single_instance import (
    BUSY,
    HANDING_OVER,
    HANDOVER,
    OTHER,
    PERMISSIONS,
    QUIT,
    SHOW,
    SingleInstance,
    send,
    wait_until_gone,
)
from sidelight.ui.agent_overlay import AgentOverlay, TaskBox
from sidelight.ui.apply_card import BrowserCard, ExtensionCard, LiveCard, RememberCard, ReviewCard
from sidelight.ui.ask_card import AskCard
from sidelight.ui.async_call import run_async
from sidelight.ui.capture_shield import HIDE_DELAY_MS, shield
from sidelight.ui.chat_view import RECENT_CHATS, MessageWidget
from sidelight.ui.dialogs import attach_to, open_beside, place_beside
from sidelight.ui.guide import Guide, GuideSource, ProgressNote
from sidelight.ui.icons import app_icon, tray_icon, write_glyph_file
from sidelight.ui.panel import SidelightPanel
from sidelight.ui.pickers import (
    ALL_WINDOWS,
    ROOM_ALWAYS,
    ROOM_NO,
    LookWindowPicker,
    PagePicker,
    RoomPicker,
    TaskWindowPicker,
    WindowPicker,
)
from sidelight.ui.run_card import RunCard
from sidelight.ui.settings_dialog import SettingsDialog
from sidelight.ui.text import plain_tooltip
from sidelight.ui.theme import PALETTE, resolve_theme, set_theme, stylesheet, ui_font
from sidelight.ui.tray import Tray
from sidelight.voice.dictation import Dictation

log = logging.getLogger(__name__)

CAPTURE_HIDE_DELAY_MS = HIDE_DELAY_MS  # time for DWM to drop Sidelight's windows from captures before grabbing the screen
STREAM_RENDER_INTERVAL_MS = 50
PAGE_READ_TIMEOUT_S = 15
PLACE_TRACK_MS = 600  # how often the guide checks whether the place moved
MAX_WINDOW_CHOICES = 10
PICK_SETTLE_MS = 80  # the pick layers are gone from the screen before Sidelight looks at what was clicked
CARET_SETTLE_MS = 150  # an app needs a moment to move its caret after a click
FRONT_SETTLE_MS = 200  # a window brought to the front is drawn before it's captured (under the 300 ms auto-hide)
ROOM_SETTLE_MS = 700  # a window made smaller beside the panel lays itself out again before it's captured
ROOM_WATCH_MS = 1000  # how often Sidelight checks the user hasn't resized the window it made smaller themselves
NOTE_PROBLEM_MS = 7000  # how long the note on the window shows why Show where didn't find a place
ROOM_GAP = 8  # logical px between a window moved aside and the panel
MIN_ROOM_WIDTH = 480  # physical px: narrower than this isn't worth moving a window for
MIN_COVER_PX = 24  # physical px of panel over a window that count as covering it
FRONT_WATCH_MS = 700  # how often Sidelight notes which app window the user is in (what "your screen" means)
TASK_CONTEXT_CHARS = 3000  # the chat a task gets, for facts it may need
SECRET_CLIPBOARD_MS = 30000  # a secret copied from the environment menu is taken off the clipboard after this long
COPILOT = "copilot"
NEEDS_ACCESSIBILITY = {"do_it", "fill", "put", "show_where", "page_reading"}  # the accessibility service does these
GROUP_TITLES = {"copilot": "GitHub Copilot", "demo": "Offline"}


def code_block(text: str) -> str:
    """A Markdown code block whose fence is longer than any backtick run inside the text."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def room_beside(panel: Rect, window: Rect, work: Rect, side: str, gap: int, min_width: int = MIN_ROOM_WIDTH) -> Rect | None:
    """Where a window the panel covers can go instead (physical px): the rest of the panel's work area, on the far
    side of the panel. None when the panel doesn't cover the window, or the room left is too narrow."""
    covered = window.intersected(panel)
    if covered is None or covered.w < MIN_COVER_PX or covered.h < MIN_COVER_PX:
        return None
    if side == "left":
        area = Rect.from_ltrb(min(panel.right + gap, work.right), work.y, work.right, work.bottom)
    else:
        area = Rect.from_ltrb(work.x, work.y, max(panel.x - gap, work.x), work.bottom)
    return area if area.w >= min_width else None


class EscapeStop:
    """Esc stops a running task: a system-wide hotkey only while one runs, paused while Sidelight presses Esc itself."""

    BINDING = {"stop": "Esc"}

    def __init__(self, hotkeys: HotkeyManager, *, enabled: bool) -> None:
        self.hotkeys = hotkeys
        self.enabled = enabled
        self.active = False

    def start(self) -> bool:
        """Whether Esc now stops the task (another app may have taken it)."""
        self.active = True
        return not self.enabled or not self.hotkeys.start(self.BINDING, allow_bare=True)

    def stop(self) -> None:
        self.active = False
        if self.enabled:
            self.hotkeys.stop()

    def suspend(self) -> None:
        if self.enabled:
            self.hotkeys.stop()

    def resume(self) -> None:
        if self.enabled and self.active:
            self.hotkeys.start(self.BINDING, allow_bare=True)


class SidelightApp(QObject):
    def __init__(
        self,
        settings: Settings,
        secrets: SecretStore,
        *,
        enable_hotkeys: bool = True,
        enable_tray: bool = True,
        persist: bool = True,
        discover_copilot: bool = False,
        enable_bridge: bool = False,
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
        self.history = ChatHistory()  # conversations kept on this PC, to open again
        self._chat_id = new_chat_id()  # the conversation's name in the history
        self._history_generation = 0  # the chat history's newest listing (an older one that comes late is dropped)
        self._recent_generation = 0
        self.streamer = ChatStreamer(self)
        self.panel = SidelightPanel(settings.panel)
        # UI Automation on Windows, the Accessibility API on a Mac: shared by pointing, page reading, filling
        self.uia = create_service()
        self.region = RegionSelector(lambda: self.settings.capture, self)
        self.pointer = PointCapturer(lambda: self.settings.capture, self, uia=self.uia)
        self.filler = FieldFiller(self.uia, lambda: self.settings.capture, parent=self)
        self.locator = Locator(self.uia, lambda: self.settings.capture, parent=self)
        self.guide = Guide(self)
        self.review_guide = Guide(self)  # a suggestion for a box on a web page, shown before it goes in
        self._fill_review: FillReview | None = None
        self.field_picker = FieldPicker(self)
        self._pick_text: str | None = None  # what Fill puts into the box being picked; None: the model writes it
        self._picking = False
        self._window_picker: WindowPicker | None = None
        self._room_picker: RoomPicker | None = None
        self._page_picker: PagePicker | None = None
        self._place: LocateResult | None = None
        self._putting: LocateResult | None = None  # the guide whose text is being put in place right now
        self._place_index = 0
        self._place_source: tuple[QWidget, QPoint] | None = None
        self._place_geoms: list[ScreenGeom] = []
        self._place_guard = False
        self._place_tracking = False
        self._place_timer = QTimer(self)
        self._place_timer.setInterval(PLACE_TRACK_MS)
        self._place_timer.timeout.connect(self._track_place)
        self._locate_pending = False  # a Show where waits for a window to come to the front or settle beside Sidelight
        self._room: desktop.SavedWindow | None = None  # the window made smaller beside the panel, until "Done"
        self._room_app = ""
        self._room_watch = QTimer(self)
        self._room_watch.setInterval(ROOM_WATCH_MS)
        self._room_watch.timeout.connect(self._watch_room)
        self.note = ProgressNote()  # what Show where is doing, on the window it looks at
        self.dictation = Dictation(lambda: self.settings.voice, parent=self)
        self.hotkeys = HotkeyManager(self)
        # Doing a task (computer use): its own filler for typing, the bar and highlight on the screen, and Esc to stop.
        self.agent_filler = FieldFiller(self.uia, lambda: self.settings.capture, parent=self)
        self.agent_overlay = AgentOverlay(self)
        self.stop_key = EscapeStop(HotkeyManager(self), enabled=enable_hotkeys)
        self.agent = ComputerAgent(
            self.uia, self.agent_filler, self.agent_overlay, lambda: self.settings, stop_key=self.stop_key, parent=self
        )
        self.task_box = TaskBox()  # the hotkey's "what should Sidelight do here?"
        self._task_window = 0
        self._task_picker: TaskWindowPicker | None = None
        self._ask_card: AskCard | None = None  # what the last reply asks to do for the user, until they answer
        self._look_picker: LookWindowPicker | None = None
        self.commands = CommandRunner(self)  # Run on a command in a reply, once the user allows it
        self._run_card: RunCard | None = None  # the command waiting for the user's Run, or running
        self.profile = load_profile()  # the applicant profile Autofill fills job applications from
        # Where Sidelight's browser extension connects (Autofill in the user's own tab), while it's set up.
        self.bridge = BridgeServer() if enable_bridge else None
        self.apply = ApplyAssistant(parent=self, bridge=self.bridge)
        self._review_card: ReviewCard | None = None  # what Autofill would fill in, until the user answers
        self._live_card: LiveCard | None = None  # Autofill filling in live: what it's on, its questions, Stop
        self._kept_since_settings: list[Learned] = []  # kept while Settings is open: kept in what it saves too
        self._remember_card: RememberCard | None = None  # remember the answers the user filled in themselves?
        self._browser_card: BrowserCard | None = None  # set Autofill up in the browser, or open the application browser?
        self._extension_card: ExtensionCard | None = None  # how to load the extension, until it connects
        self._last_app_window = 0  # the app window the user was in last (not Sidelight's)
        self._tidied = False  # tidy_up() has run
        self._front_watch = QTimer(self)
        self._front_watch.setInterval(FRONT_WATCH_MS)
        self._front_watch.timeout.connect(self._note_front_window)
        self.tray = Tray(tray_icon(), self) if enable_tray and QSystemTrayIcon.isSystemTrayAvailable() else None
        self._settings_dialog: SettingsDialog | None = None
        self._assistant: MessageWidget | None = None
        self._assistant_text = ""
        self._assistant_model = ""
        self._assistant_author = ""
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._render_stream)

        p = self.panel
        p.send_requested.connect(self.send)
        p.stop_requested.connect(self.streamer.cancel)
        p.region_requested.connect(self.capture_region)
        p.new_chat_requested.connect(self.new_chat)
        p.history_requested.connect(self.show_history)
        p.chat_requested.connect(self.open_chat)
        p.chat_delete_requested.connect(self._delete_chat)
        p.history_settings_requested.connect(lambda: self.open_settings(tab="Privacy"))
        p.quit_requested.connect(self.quit)
        p.room_done_requested.connect(self._room_done)
        p.settings_requested.connect(self.open_settings)
        p.model_selected.connect(self._on_model_selected)
        p.placement_changed.connect(self._on_placement_changed)
        p.page_requested.connect(self.choose_page)
        p.fill_requested.connect(self.start_fill_pick)
        p.agent_requested.connect(self.do_it)
        p.apply_requested.connect(self.autofill)
        p.remember_requested.connect(self.remember_answers)
        p.apply_browser_requested.connect(self.open_apply_browser)
        p.apply_extension_requested.connect(self.setup_extension)
        p.apply_profile_requested.connect(lambda: self.open_settings(tab="Apply"))
        self.apply.progress.connect(self._on_apply_progress)
        self.apply.proposed.connect(self._on_apply_proposed)
        self.apply.filled.connect(self._on_apply_filled)
        self.apply.asked.connect(self._on_apply_asked)
        self.apply.learned.connect(self._on_apply_learned)
        self.apply.recalled.connect(self._on_answers_recalled)
        self.apply.failed.connect(self._on_apply_failed)
        self.apply.browser_opened.connect(self._on_apply_browser_opened)
        self.apply.extension_changed.connect(self._on_extension_changed)
        self.apply.autofill_requested.connect(self._autofill_from_browser)
        self.stop_key.hotkeys.activated.connect(
            lambda _action: self.agent.stop("You pressed Esc"), Qt.ConnectionType.QueuedConnection
        )
        self.agent.finished.connect(self._on_agent_finished)
        self.task_box.submitted.connect(self._on_task_typed)
        self.task_box.cancelled.connect(self._on_task_box_cancelled)
        self.field_picker.picked.connect(self._on_field_picked)
        self.field_picker.cancelled.connect(self._on_field_pick_cancelled)
        p.dictate_requested.connect(self.toggle_dictation)
        p.microphone_chosen.connect(self._on_microphone_chosen)
        p.voice_settings_requested.connect(lambda: self.open_settings(tab="Voice"))
        p.composer.env_menu.aboutToShow.connect(self._build_environment_menu)
        self.commands.output.connect(self._on_command_output)
        self.commands.finished.connect(self._on_command_finished)
        self.filler.progress.connect(lambda text: self.panel.show_status(text, timeout_ms=60000))
        self.filler.filled.connect(self._on_filled)
        self.filler.failed.connect(self._on_fill_failed)
        self.filler.review.connect(self._review_fill)
        self.review_guide.put_requested.connect(self._confirm_fill)
        self.review_guide.copy_requested.connect(self._copy_fill_review)
        self.review_guide.closed.connect(self._cancel_fill_review)
        self.locator.progress.connect(self._on_locate_progress)
        self.locator.found.connect(self._on_located)
        self.locator.failed.connect(self._on_locate_failed)
        self.guide.put_requested.connect(self._put_place)
        self.guide.next_requested.connect(self._next_place)
        self.guide.copy_requested.connect(self._copy_place)
        self.guide.closed.connect(self._close_place)
        self.guide.target_clicked.connect(self._close_place)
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
        if capabilities.current().supports("windows"):
            self._front_watch.start()
        self._tell_missing_permissions()
        self._tidy_history()
        if self.bridge is not None:
            run_async(lambda: HostSetup().refresh(), self._on_extension_refreshed, self)
        copilot = self.settings.providers.get(COPILOT)
        if copilot is not None and (self.settings.provider == COPILOT or not copilot.models):
            self.load_copilot_models()  # first run: detect Copilot; otherwise warm up the runtime in the background

    def quit(self) -> None:
        self.tidy_up()
        leave_event_loop()

    def restart(self) -> None:
        """Close and start again the way Sidelight was started (Settings → Permissions: a Mac gives an app Screen
        Recording when it starts)."""
        from sidelight.platform.macos import permissions

        command = permissions.relaunch_command(os.getpid())
        try:
            subprocess.Popen(  # noqa: S603 - our own command: waits for this Sidelight to close, then starts it
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            log.warning("Couldn't start Sidelight again: %s", exc)
            self.panel.show_status(f"Sidelight couldn't restart itself ({exc}): quit it and start it again.", error=True)
            return
        log.info("Restarting Sidelight")
        self.quit()

    def tidy_up(self) -> None:
        """What quitting does first, once: also when a Mac quits Sidelight itself (⌘Q, logging out)."""
        if self._tidied:
            return
        self._tidied = True
        self.agent.stop("Sidelight closed")  # first: nothing more is clicked or typed
        self.commands.stop()  # a command still running ends, with everything it started
        self.apply.cancel()  # a fill stops before its next field
        if self.bridge is not None:
            self.bridge.stop()  # the extension lets go of every tab
        self.stop_key.stop()
        self._front_watch.stop()
        self.agent_overlay.close()
        self.task_box.close()
        self._restore_room()  # never leave a window squeezed beside a panel that's gone
        self.note.close()
        self.hotkeys.stop()
        self.streamer.reset()
        self.dictation.shutdown()
        self.panel.composer.close_mic_picker()
        self.filler.cancel()
        self.locator.cancel()
        self.guide.close()
        self.review_guide.close()
        self.field_picker.cancel()
        self.pointer.shutdown()
        if self.uia is not None:
            self.uia.shutdown()
        if self.tray is not None:
            self.tray.hide()
        CopilotService.shutdown_current()

    def can_hand_over(self) -> bool:
        """Whether this Sidelight may close for another build that was just started (an update, or another copy):
        nothing is going on that closing would cut short (an answer, a task, a command, Settings) or lose (a message
        being written)."""
        composer = self.panel.composer
        return not (
            self.streamer.busy
            or self.agent.busy
            or self.commands.busy
            or self.apply.busy
            or self._settings_dialog is not None
            or composer.input.toPlainText().strip()
            or composer.captures()
        )

    def on_instance_message(self, message: str) -> None:
        """What another start of Sidelight asked for (see :mod:`sidelight.single_instance`)."""
        if message == HANDOVER:
            log.info("Another build of Sidelight was started (an update, or another copy): closing so it can start")
            self.quit()
        elif message == QUIT:
            self.quit()
        else:
            self.panel.expand(screen=self._target_screen())
            if message == PERMISSIONS:
                self.show_permissions()
            if message == OTHER:
                self.panel.show_status(
                    "Another version of Sidelight was started. When you're done here, quit this one (✕) and start "
                    "Sidelight again to use it.",
                    timeout_ms=30000,
                )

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
        self.panel.composer.set_microphone(self.settings.voice.device)
        self.panel.composer.set_environment(self.settings.environment)
        redactor.enabled = self.settings.capture.hide_secrets
        redactor.set_known(secret_values(self.settings.environments, self.secrets))
        desktop.set_capture_excluded(desktop.native_id(self.panel), self.settings.capture.exclude_panel_from_capture)
        shield.set_always_hidden(self.settings.capture.exclude_panel_from_capture)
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

    def _unavailable(self, feature: str) -> bool:
        """Whether ``feature`` can't start here (this system can't do it, or it needs a permission the user hasn't
        given yet): then the panel says why, and how to turn it on."""
        problem = capabilities.ask_for(feature)
        if not problem and feature in NEEDS_ACCESSIBILITY and self.uia is None:
            problem = f"{capabilities.FEATURES[feature]} isn't available on this system."
        if not problem:
            return False
        self.panel.expand(activate=False, screen=self._target_screen())
        self.panel.show_status(problem, error=True, timeout_ms=20000)
        return True

    def _tell_missing_permissions(self) -> None:
        """On a Mac, say at the start which permissions the features still need. The first time, Settings opens at
        Permissions too, where a click turns each one on."""
        caps = capabilities.current()
        if caps.os != "macos" or not caps.accessibility_api:
            return
        needed = [name for key, name in capabilities.PERMISSION_NAMES.items() if not caps.permissions.get(key)]
        if not needed:
            return
        log.info("macOS permissions not given yet: %s", ", ".join(needed))
        self.panel.show_status(
            f"To point, fill, show where things go and do tasks, give {caps.holder} the "
            f"{' and '.join(needed)} permission: Settings → Permissions.",
            timeout_ms=20000,
        )
        if self._persist and not self.settings.permissions_asked:
            self.settings.permissions_asked = True
            self._save()
            self.show_permissions()

    def show_permissions(self) -> None:
        """Settings → Permissions, on a Mac (Windows and Linux ask for none)."""
        if BACKEND == "macos":
            log.info("Opening Settings → Permissions")
            self.open_settings("Permissions")

    # ---- panel ---------------------------------------------------------------------------------------------------

    def _cursor_screen(self):
        return QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()

    def _target_screen(self):
        """Where Sidelight should appear: the mouse's monitor, the monitor it's kept on, or None (stay put)."""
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
            self.panel.show_status(f"Sidelight opens on the monitor your mouse is on ({side} edge).")
        else:
            self.panel.show_status(f"Sidelight stays on {panel.display or 'this monitor'} ({side} edge).")

    def _on_hotkey(self, action: str) -> None:
        log.debug("hotkey %s", action)
        if self.agent.busy and action in ("region", "point", "fill"):
            self.panel.show_status("Sidelight is doing a task. Press Esc to stop it first.", error=True)
            return
        handlers = {
            "toggle": self.toggle_panel,
            "region": self.capture_region,
            "point": self.capture_point,
            "fill": self.fill_at_cursor,
            "dictate": self.toggle_dictation,
            "agent": self.agent_hotkey,
        }
        handlers.get(action, lambda: None)()

    # ---- captures ------------------------------------------------------------------------------------------------

    def capture_region(self) -> None:
        """Open the screenshot bar (pressing the hotkey again while it is open cancels it)."""
        if self.region.active:
            self.region.cancel()
            return
        if self._unavailable("screenshots"):
            return
        self.panel.begin_capture()
        self._without_sidelight_in_capture(self.region.start)

    def capture_point(self, at: tuple[int, int] | None = None) -> None:
        """Capture the UI element under the mouse (or under the physical point ``at``)."""
        if self.pointer.busy or self._unavailable("point"):
            return
        x, y = at if at is not None else desktop.cursor_pos()
        self.panel.begin_capture()
        self._without_sidelight_in_capture(lambda: self.pointer.capture(x, y))

    def _without_sidelight_in_capture(self, grab: Callable[[], None]) -> None:
        """Run ``grab`` while Sidelight's own windows (the panel, and the lines, notes and bars it shows on the screen)
        are invisible to screen capture, so they never end up in its screenshots. People watching a screen share see
        them again right after."""
        panel = self.panel
        restore_drawings, drawings_showing = shield.hide()
        restores = [restore_drawings]
        wait = drawings_showing
        always = self.settings.capture.exclude_panel_from_capture
        if panel.isVisible() and (not always or not desktop.CAPTURE_EXCLUSION_RELIABLE):
            wait = True
            hwnd = desktop.native_id(panel)
            excluded = desktop.set_capture_excluded(hwnd, True)
            if excluded:
                restores.append(lambda: desktop.set_capture_excluded(hwnd, always))
            if not excluded or not desktop.CAPTURE_EXCLUSION_RELIABLE:  # older Windows, and a Mac: fade out too
                opacity = panel.windowOpacity()
                panel.setWindowOpacity(0.0)
                restores.append(lambda: panel.setWindowOpacity(opacity))

        def run() -> None:
            try:
                grab()
            except Exception:  # noqa: BLE001
                log.exception("Screen capture failed")
                panel.end_capture()
                panel.show_status("Screen capture failed. See the log for details.", error=True)
            finally:
                for restore in restores:
                    restore()

        if wait:
            QTimer.singleShot(CAPTURE_HIDE_DELAY_MS, run)
        else:
            run()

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
            and capabilities.current().available("page_reading")  # quietly: the screenshot is there anyway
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
        if self._unavailable("page_reading"):
            return
        if not hwnd:
            window = self._frontmost_browser()
            if window is None:
                self.panel.show_status("No browser window found. Open the page in Edge, Chrome or Firefox first.", error=True)
                return
            hwnd, app = window.hwnd, desktop.process_name(window.pid)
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
    def _frontmost_browser() -> desktop.WindowInfo | None:
        """The browser window in front; when every browser window is minimized, the most recently used one."""
        windows = desktop.top_level_windows(exclude_pid=os.getpid(), include_minimized=True)
        browsers = [w for w in windows if w.title and is_browser(desktop.process_name(w.pid))]
        return next((w for w in browsers if not w.minimized), browsers[0] if browsers else None)

    @staticmethod
    def _browser_windows() -> list[desktop.WindowInfo]:
        """Browser windows, front first; minimized ones last."""
        windows = desktop.top_level_windows(exclude_pid=os.getpid(), include_minimized=True)
        browsers = [w for w in windows if w.title and is_browser(desktop.process_name(w.pid))]
        return [w for w in browsers if not w.minimized] + [w for w in browsers if w.minimized]

    def choose_page(self) -> None:
        """The globe button: ask which open page to read (when there's more than one), then read just that one."""
        if self._unavailable("page_reading"):
            return
        windows = self._browser_windows()
        if not windows:
            self.panel.show_status("No browser window found. Open the page in Edge, Chrome or Firefox first.", error=True)
            return
        picker = PagePicker(self.panel)
        picker.chosen.connect(self._read_chosen_tab)
        self._page_picker = picker
        picker.show_at(self.panel.composer.page_button)
        future = self.uia.list_tabs([(w.hwnd, desktop.process_name(w.pid), w.minimized) for w in windows])

        def done(tabs: list[BrowserTab] | None, error: BaseException | None) -> None:
            if not isValid(picker) or picker.is_closed:
                return
            if error is not None or not tabs:
                log.info("Could not list the open pages: %s", error)
                picker.set_status("Couldn't list the open pages. Try again in a moment.")
                return
            if len(tabs) == 1:  # nothing to choose
                picker.close()
                self._read_chosen_tab(tabs[0])
                return
            picker.set_tabs(tabs)

        run_async(lambda: future.result(timeout=20), done, self)

    def _read_chosen_tab(self, tab: BrowserTab) -> None:
        title = tab.title or "the page"
        if tab.selected:
            self.panel.show_status(f"Reading “{title}”…", timeout_ms=PAGE_READ_TIMEOUT_S * 1000)
        else:
            self.panel.show_status(f"Reading “{title}”: showing that tab for a moment…", timeout_ms=30000)
        future = self.uia.read_tab(tab.token, self.settings.capture.max_page_chars)

        def done(page, error: BaseException | None) -> None:
            if error is not None or page is None or not page.text.strip():
                log.info("Could not read the tab: %s", error)
                self.panel.show_status(
                    f"Couldn't read “{title}” (the browser didn't show its text). Click the globe to try again.",
                    error=True,
                )
                return
            self._attach_page(WebPage(page.title, page.url, page.text, tab.app, page.truncated))

        run_async(lambda: future.result(timeout=PAGE_READ_TIMEOUT_S + TAB_SWITCH_WAIT_S + 5), done, self)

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

    def _on_microphone_chosen(self, name: str) -> None:
        """A microphone picked next to the mic button; while listening, switch to it right away."""
        self.settings.voice.device = name
        self._save()
        mic = f"“{name}”" if name else f"the {DEFAULT_MIC} microphone"
        if self.dictation.state == "listening":
            self.dictation.cancel()  # what was heard so far is dropped: usually silence from the wrong microphone
            self.dictation.start()
            self.panel.show_status(f"Listening on {mic} now.")
        else:
            self.panel.show_status(f"Dictation will use {mic}.")

    # ---- filling fields ------------------------------------------------------------------------------------------

    def fill_at_cursor(self, at: tuple[int, int] | None = None) -> None:
        """Fill the text field under the mouse with the model's suggestion; typed text in the panel guides it."""
        if self.agent.busy:
            self.panel.show_status("Sidelight is doing a task. Press Esc to stop it first.", error=True)
            return
        if self.filler.busy:
            self.panel.show_status("Still filling the previous field…")
            return
        if self._unavailable("fill"):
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
        x, y = at if at is not None else desktop.cursor_pos()
        instructions = self.panel.composer.input.toPlainText().strip()
        history = self.session.history_text()
        known = facts(self.settings.active_environment())
        self.panel.handle.set_busy(True)
        self.panel.begin_capture()
        self._without_sidelight_in_capture(
            lambda: self.filler.start(
                x, y, provider=provider, model=model, instructions=instructions, history=history, facts=known
            )
        )

    def _end_fill(self) -> None:
        self.panel.end_capture()
        self.panel.handle.set_busy(self.streamer.busy)

    # ---- picking a text box with the mouse ----------------------------------------------------------------------

    def start_fill_pick(self) -> None:
        """The Fill button: click a text box next, and the model writes what belongs there."""
        _pid, provider_settings = self.settings.active_provider()
        if provider_settings.kind == "demo":
            self.panel.show_status(
                "Filling fields needs a real model. Pick one in the model menu (e.g. GitHub Copilot).", error=True
            )
            return
        self._begin_field_pick(None, "Click the text box Sidelight should fill   ·   Esc to cancel")

    def fill_with(self, text: str) -> None:
        """Fill on a suggestion: the text goes into the text box the user clicks next (no model involved)."""
        if not text.strip():
            return
        self._begin_field_pick(
            text, "Click where this goes   ·   Shift+click replaces what's in the box   ·   Esc to cancel"
        )

    def _begin_field_pick(self, text: str | None, hint: str) -> None:
        if self._unavailable("put" if text is not None else "fill"):
            return
        if self.agent.busy:
            self.panel.show_status("Sidelight is doing a task. Press Esc to stop it first.", error=True)
            return
        if self.filler.busy:
            self.panel.show_status("Still filling the last field…")
            return
        self._pick_text = text
        if not self._picking:
            self._picking = True
            self.panel.begin_capture()  # the panel stays put while picking
        self.field_picker.start(hint)
        future = self.uia.field_outlines(os.getpid(), self.field_picker.window_ids())

        def outline(places: list[PlaceTarget] | None, _error: BaseException | None) -> None:
            if self.field_picker.active and places:
                self.field_picker.set_targets(
                    [PickTarget(p.rect, p.name or p.control_type) for p in places if p.kind == "field"]
                )

        run_async(lambda: future.result(timeout=10), outline, self)

    def _stop_picking(self) -> None:
        if self._picking:
            self._picking = False
            self.panel.end_capture()

    def _on_field_pick_cancelled(self) -> None:
        self._stop_picking()
        self._pick_text = None

    def _on_field_picked(self, x: int, y: int, shift: bool) -> None:
        self._stop_picking()
        text, self._pick_text = self._pick_text, None
        if text is None:
            QTimer.singleShot(PICK_SETTLE_MS, lambda: self.fill_at_cursor(at=(x, y)))
        else:
            QTimer.singleShot(PICK_SETTLE_MS, lambda: self._put_at(x, y, text, replace=shift))

    def _put_at(self, x: int, y: int, text: str, *, replace: bool) -> None:
        """Put ``text`` into the text box at physical (x, y): into a multi-line box at the click, or in its place."""
        hwnd = desktop.root_window_at(x, y)
        if hwnd and desktop.window_pid(hwnd) == os.getpid():
            self.panel.show_status("Click a text box in another app, not in Sidelight.", error=True)
            return
        app, title = desktop.describe_window(hwnd)
        if is_browser(app):
            text = request_body(text) or text  # a web page's box takes the body, never a request's headers
        future = self.uia.inspect_field(x, y)
        self.panel.handle.set_busy(True)
        self.panel.begin_capture()  # balanced by _end_fill

        def done(info, error: BaseException | None) -> None:
            if info is None:
                self._end_fill()
                log.info("No text box at the click: %s", error)
                self.panel.show_status("No text box there. Click Fill again, then click right on the box.", error=True)
                return
            insert = (info.multiline or info.editor) and not replace

            def put() -> None:
                # A refusal (password or read-only box) comes back through filler.failed, which ends the fill.
                self.filler.put(info, text, hwnd=hwnd, app=app, window_title=title, insert=insert)

            if insert and info.rect is not None and info.rect.contains(x, y) and not info.read_only:
                click_at(x, y)  # the user's click was caught by the pick layer: give it to the box, for the caret
                QTimer.singleShot(CARET_SETTLE_MS, put)
            else:
                put()

        run_async(lambda: future.result(timeout=8), done, self)

    def _on_filled(self, result: FillResult) -> None:
        self._end_fill()
        if result.method == "unchanged":
            self.panel.show_status(f"“{result.target.label()}” already says that, so Sidelight left it as it is.", timeout_ms=8000)
            return
        put = result.kind == "put"
        if put and self._place is not None and self._place is self._putting:
            self._close_place()  # only the guide this text was put from; a newer one stays
        self._putting = None
        composer = self.panel.composer
        if result.instructions and composer.input.toPlainText().strip() == result.instructions:
            composer.input.clear()  # the typed instructions have been used
        app = result.app[:-4] if result.app.lower().endswith(".exe") else result.app
        if result.verified:
            caveat = ""
        elif not result.target.readable:
            caveat = " The editor doesn't show its text to other apps, so I couldn't double-check: please have a look."
        else:
            caveat = " I couldn't confirm it took effect, so please check the field."
        done = "Put the text into" if put else "Filled"
        # The chat shows what went in, but never a secret (one from the environment menu, say): the panel can be on show.
        body = f"{done} **{result.target.label()}** in {app or 'the app'}.{caveat}\n\n{code_block(redact(result.text))}"
        previous = result.target.value.strip()
        if previous and result.method == "value":  # set directly, which most apps can't undo
            body += f"\n\nIt replaced this text:\n\n{code_block(redact(previous))}"
        message = MessageWidget("assistant", "Sidelight · put it there" if put else "Sidelight · filled a field")
        message.set_markdown(body, done=True)
        self.panel.chat.add_message(message)
        undo = f" Press {shortcut_label('Ctrl+Z')} in the field to undo." if result.method == "paste" else ""
        status = "Put it into" if put else "Filled"
        self.panel.show_status(f"{status} “{result.target.label()}”.{undo}", timeout_ms=8000)
        self.panel.notify_reply_ready()

    def _on_fill_failed(self, message: str) -> None:
        self._end_fill()
        self._putting = None  # the guide stays, so the user can still copy the text
        self.panel.expand(activate=False, screen=self._target_screen())
        self.panel.show_status(message, error=True, timeout_ms=10000)

    def _review_fill(self, review: FillReview) -> None:
        """A suggestion for a box on a web page: the page can read whatever goes in, so the user checks it first."""
        self._fill_review = review
        area = review.target.rect or desktop.window_rect(review.hwnd)
        if area is None:  # nowhere to show it: it goes to the chat, for the user to copy
            self._fill_review = None
            self.filler.cancel()
            self._end_fill()
            note = MessageWidget("assistant", "Sidelight · suggestion")
            note.set_markdown(
                f"Here's what I'd put in **{review.target.label()}**. Web pages can read what's typed into them, so "
                f"copy it in yourself if it looks right:\n\n{code_block(review.text)}",
                done=True,
            )
            self.panel.chat.add_message(note)
            return
        self.review_guide.show(
            area,
            source=None,
            where=review.target.label(),
            why="Web pages can read what's typed into them, so check the suggestion first.",
            hint="Put it here types it in. Copy puts it on your clipboard instead; × leaves the box as it is.",
            can_put=True,
            preview=review.text,
            full_preview=True,
        )

    def _confirm_fill(self) -> None:
        self.review_guide.close()
        if self._fill_review is not None:
            self._fill_review = None
            self.filler.confirm()

    def _copy_fill_review(self) -> None:
        review, self._fill_review = self._fill_review, None
        self.review_guide.close()
        if review is None:
            return
        QGuiApplication.clipboard().setText(review.text)
        self.filler.cancel()
        self._end_fill()
        self.panel.show_status("Copied the suggestion: paste it where you like.", timeout_ms=8000)

    def _cancel_fill_review(self) -> None:
        if self._fill_review is None:
            return
        self._fill_review = None
        self.review_guide.close()
        self.filler.cancel()
        self._end_fill()
        self.panel.show_status("Left the box as it was.", timeout_ms=6000)

    # ---- doing a task (computer use) ----------------------------------------------------------------------------

    def _agent_unavailable(self) -> str | None:
        """Why Sidelight can't start a task right now; None when it can."""
        problem = capabilities.ask_for("do_it")
        if problem or self.uia is None:
            return problem or "Doing tasks isn't available on this system."
        _pid, provider_settings = self.settings.active_provider()
        if provider_settings.kind == "demo":
            return "Doing tasks needs a real model. Pick one in the model menu (e.g. GitHub Copilot)."
        if self.locator.busy or self._locate_pending or self.filler.busy or self._picking:
            return "Sidelight is still busy with the last thing you asked. Try again in a moment."
        return None

    def do_it(self, task: str) -> None:
        """The Do it button: Sidelight asks which window, then does the typed task there. During a task: stop it.

        Nothing typed: the task is the user's last message in the chat (the window list shows it, and picking a window
        is the go-ahead). A screenshot in the message: its window comes first in the list."""
        if self.agent.busy:
            self.agent.stop("You stopped it")
            return
        typed = task.strip()
        problem = self._agent_unavailable()
        task = typed or self._last_request()
        if problem is None and not task:
            problem = "Type what Sidelight should do (for example “Fill in this form”), then click Do it."
        if problem:
            self.panel.show_status(problem, error=True)
            return
        _pid, provider_settings = self.settings.active_provider()
        model = self._agent_model(provider_settings)
        candidates = [w for w in desktop.top_level_windows(exclude_pid=os.getpid()) if w.title][:MAX_WINDOW_CHOICES]
        shown = next((c.hwnd for c in reversed(self.panel.composer.captures()) if getattr(c, "hwnd", 0)), 0)
        picker = TaskWindowPicker(
            candidates,
            desktop.process_name,
            self.model_label(provider_settings, model),
            self.panel,
            task="" if typed else task,
            first=shown if any(c.hwnd == shown for c in candidates) else 0,
            environment=self._environment_label(),
        )
        # Picking is the go-ahead.
        picker.chosen.connect(lambda hwnd: self._start_task(task, hwnd, typed_in_panel=bool(typed), from_chat=not typed))
        self._task_picker = picker
        point = QCursor.pos()
        picker.show_near(QRect(point.x() - 6, point.y() - 6, 12, 12))

    def _last_request(self) -> str:
        """What the user asked last in the chat (their own words), or ""."""
        return next((turn.text for turn in reversed(self.session.turns) if turn.role == "user" and turn.text), "")

    def agent_hotkey(self) -> None:
        """The Do it hotkey: right on the window in front, Sidelight asks what to do there. During a task: stop it."""
        if self.agent.busy:
            self.agent.stop("You pressed the hotkey again")
            return
        hwnd = desktop.root_of(desktop.foreground_window())
        problem = self._agent_unavailable()
        if problem is None and (not hwnd or desktop.window_pid(hwnd) == os.getpid()):
            problem = "Click the app Sidelight should work in, then press the hotkey (or type the task here and click Do it)."
        if problem:
            self.panel.expand(activate=False, screen=self._target_screen())
            self.panel.show_status(problem, error=True, timeout_ms=10000)
            return
        self._task_window = hwnd
        names = [environment.name for environment in self.settings.environments]
        self.task_box.open_for_task(desktop.window_rect(hwnd), self._app_name(hwnd), names, self.settings.environment)

    def _on_task_typed(self, task: str) -> None:
        hwnd, self._task_window = self._task_window, 0
        if self.settings.environments:
            self.use_environment(self.task_box.environment(), quiet=True)
        if hwnd:
            self._start_task(task, hwnd)

    def _on_task_box_cancelled(self) -> None:
        hwnd, self._task_window = self._task_window, 0
        if hwnd:
            desktop.bring_to_front(hwnd)  # back to where the user was

    def _agent_model(self, provider_settings: ProviderSettings) -> str:
        """The model that does tasks: the one chosen in Settings → Do it when this provider has it, else the chat's."""
        chosen = self.settings.agent.model.strip()
        if chosen and chosen in provider_settings.models:
            return chosen
        return self.settings.model or (provider_settings.models[0] if provider_settings.models else "")

    def _start_task(
        self, task: str, hwnd: int, *, typed_in_panel: bool = False, from_chat: bool = False
    ) -> str | None:
        """Start ``task`` in window ``hwnd`` (the user picked it or allowed it); returns why it can't (None: it
        started). A task that comes from the chat (``from_chat``) or mentions it gets the last few chat turns, for facts
        it may need."""
        pid, provider_settings = self.settings.active_provider()
        model = self._agent_model(provider_settings)
        context = self.session.history_text(max_chars=TASK_CONTEXT_CHARS) if from_chat or mentions_chat(task) else ""
        problem = self._agent_unavailable()
        if problem is None:
            try:
                create_provider(pid, provider_settings, self.secrets).close()  # e.g. no API key: say so now
            except ProviderError as exc:
                problem = str(exc)
        if problem is None:
            problem = self.agent.start(
                task,
                hwnd,
                provider_factory=lambda: create_provider(pid, provider_settings, self.secrets),
                model=model,
                model_label=self.model_label(provider_settings, model),
                context=context,
                facts=facts(self.settings.active_environment()),
            )
        if problem:
            self.panel.expand(activate=False, screen=self._target_screen())
            self.panel.show_status(problem, error=True, timeout_ms=10000)
            return problem
        if typed_in_panel:
            self.panel.composer.input.clear()
        self.panel.composer.set_task_running(True)
        desktop.set_capture_excluded(desktop.native_id(self.panel), True)  # the panel never shows in the task's screenshots
        self.panel.collapse(restore_focus=False)
        # Off the screen during the task: its handle at the screen's edge would take clicks meant for the app below it
        # (the model can't see it: it's hidden from the task's screenshots). The bar on the app's window shows the task
        # instead.
        self.panel.hide()
        if not self.stop_key.start():
            self.agent_overlay.set_note("Esc is taken by another app: stop the task with the Stop button.")
        return None

    def _on_agent_finished(self, run: AgentRun) -> None:
        self.stop_key.stop()
        self.panel.composer.set_task_running(False)
        desktop.set_capture_excluded(desktop.native_id(self.panel), self.settings.capture.exclude_panel_from_capture)
        if not self.panel.isVisible():
            self.panel.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)  # the app keeps the focus
            self.panel.show()
            self.panel.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        title = "Done" if run.finished else ("Stopped" if run.stopped else "Couldn't finish")
        body = f"**{title}** in {app_label(run.app) or 'the app'}: {run.summary}\n\nTask: {run.task}"
        if run.steps:
            steps = "\n".join(f"{step.number}. {step.what} — {step.outcome}" for step in run.steps)
            body += f"\n\nWhat Sidelight did:\n\n{code_block(steps)}"  # names from the app: shown as plain text
        message = MessageWidget("assistant", "Sidelight · did a task")
        message.set_markdown(body, done=True)
        self.panel.chat.add_message(message)
        self.panel.notify_reply_ready()
        self.panel.show_status(f"{title}: {run.summary}", error=not (run.finished or run.stopped), timeout_ms=10000)

    # ---- the model asks to look at the screen, or to do a task (with the user's OK) -----------------------------------

    def _note_front_window(self) -> None:
        hwnd = desktop.root_of(desktop.foreground_window())
        if hwnd and desktop.window_pid(hwnd) != os.getpid():
            self._last_app_window = hwnd

    def _working_window(self) -> int:
        """The app window the user was working in: the one they used last before Sidelight (else the front-most other
        window); 0 when there's none."""
        self._note_front_window()
        windows = [w for w in desktop.top_level_windows(exclude_pid=os.getpid()) if w.title]
        if any(w.hwnd == self._last_app_window for w in windows):
            return self._last_app_window
        return windows[0].hwnd if windows else 0

    def _window_name(self, hwnd: int) -> str:
        """'Notepad (“Untitled - Notepad”)', as the user knows the window."""
        app = self._app_name(hwnd)
        title = " ".join(desktop.window_title(hwnd).split())
        if not title or title.lower() == app.lower():
            return app
        return f"{app} (“{title[:57] + '…' if len(title) > 58 else title}”)"

    def _offer(self, ask: Ask, reply: MessageWidget) -> None:
        """Show what the model asks for under its reply; it happens only once the user allows it."""
        self._close_ask()
        if not capabilities.current().supports("do_it" if ask.kind == DO else "windows"):
            return  # this system can't look at one window, or do a task in it, for the user
        hwnd = self._working_window()
        _pid, provider_settings = self.settings.active_provider()
        model = self._agent_model(provider_settings) if ask.kind == DO else self._assistant_model
        name = self._window_name(hwnd) if hwnd else ""
        environment = self._environment_label() if ask.kind == DO else ""
        card = AskCard(ask, hwnd, name, self.model_label(provider_settings, model), environment=environment)
        card.allowed.connect(lambda chosen, c=card: self._on_ask_allowed(c, chosen))
        card.pick_requested.connect(lambda c=card: self._pick_for_ask(c))
        card.declined.connect(lambda c=card: self._on_ask_declined(c))
        reply.add_card(card)
        self._ask_card = card
        self.panel.chat.scroll_to_bottom()

    def _close_ask(self) -> None:
        """A newer message or a new chat: the last question can't be answered anymore."""
        card, self._ask_card = self._ask_card, None
        if card is not None and isValid(card) and card.is_open:
            card.resolve("")
        if self._look_picker is not None:
            self._look_picker.close()

    def _on_ask_declined(self, card: AskCard) -> None:
        card.resolve("Not now: nothing was done." if card.ask.kind == DO else "Not now: no screenshot was taken.")
        self._ask_card = None

    def _pick_for_ask(self, card: AskCard) -> None:
        """The user picks the window for the screenshot or the task; picking one is their OK."""
        candidates = [w for w in desktop.top_level_windows(exclude_pid=os.getpid()) if w.title][:MAX_WINDOW_CHOICES]
        _pid, provider_settings = self.settings.active_provider()
        if card.ask.kind == DO:
            model = self._agent_model(provider_settings)
            picker = TaskWindowPicker(candidates, desktop.process_name, self.model_label(provider_settings, model),
                                      self.panel, task=card.ask.task, first=card.window,
                                      environment=self._environment_label())
            self._task_picker = picker
        else:
            label = self.model_label(provider_settings, self._assistant_model or self.settings.model)
            picker = LookWindowPicker(candidates, desktop.process_name, label, self.panel)
            self._look_picker = picker
        picker.chosen.connect(lambda hwnd, c=card: self._on_ask_allowed(c, hwnd))
        # Closed without a pick (it closes before it says what was picked): the card can be answered again.
        picker.closed.connect(lambda c=card: QTimer.singleShot(0, lambda: self._on_ask_picker_closed(c)))
        card.waiting()
        picker.show_at(card.pick_button)

    def _on_ask_picker_closed(self, card: AskCard) -> None:
        if self._look_picker is not None and self._look_picker.is_closed:
            self._look_picker = None
        if isValid(card):
            card.reopen()

    def _on_ask_allowed(self, card: AskCard, hwnd: int) -> None:
        if not card.is_open or not hwnd:
            return
        name = self._window_name(hwnd) if desktop.is_window(hwnd) else "that window"
        self._ask_card = None
        if card.ask.kind == DO:
            problem = self._start_task(card.ask.task, hwnd, from_chat=True)
            card.resolve(f"Couldn't start: {problem}" if problem else f"Working in {name}… (Esc stops it)")
        else:
            problem = self._look_at(hwnd)
            card.resolve(f"Couldn't take it: {problem}" if problem else f"You allowed a screenshot of {name}.")

    def _look_at(self, hwnd: int) -> str | None:
        """Take a screenshot of window ``hwnd`` (the user allowed it) and send it, after the chat so far, to the model.
        Returns why it can't (None: it's on its way)."""
        if self.agent.busy:
            return "Sidelight is doing a task. Press Esc to stop it first."
        if self.region.active or self.pointer.busy or self.locator.busy or self._locate_pending or self.filler.busy:
            return "Sidelight is still busy with the last thing you asked. Try again in a moment."
        if not desktop.is_window(hwnd) or desktop.window_pid(hwnd) == os.getpid():
            return "That window is gone."
        problem = capabilities.ask_for("screenshots")
        if problem:
            return problem
        self.panel.begin_capture()  # stays open while the window comes to the front
        desktop.bring_to_front(hwnd)
        QTimer.singleShot(FRONT_SETTLE_MS, lambda: self._without_sidelight_in_capture(lambda: self._grab_window(hwnd)))
        return None

    def _grab_window(self, hwnd: int) -> None:
        geoms = screen_geoms()
        rect = desktop.window_rect(hwnd) if desktop.is_window(hwnd) else None
        if rect is not None and geoms:  # a maximized window's edges hang off the screen
            screens = [geom.physical for geom in geoms]
            rect = rect.intersected(Rect.from_ltrb(min(s.x for s in screens), min(s.y for s in screens),
                                                   max(s.right for s in screens), max(s.bottom for s in screens)))
        if rect is None:
            self.panel.end_capture()
            self.panel.expand(screen=self._target_screen())
            self.panel.show_status("That window isn't on the screen anymore, so there was nothing to capture.", error=True)
            return
        png, width, height = encode_png(grab_area(rect, geoms), self.settings.capture.max_image_side)
        app, title = desktop.describe_window(hwnd)
        self._deliver_capture(ScreenCapture(png, width, height, "window", rect, app, title, hwnd=hwnd), True)

    # ---- showing where something goes ---------------------------------------------------------------------------

    def show_where(
        self, text: str, *, exact: bool, source: QWidget | None = None, windows: list[int] | None = None
    ) -> None:
        """Point at the place on screen where ``text`` from a reply goes, then offer to put it there.

        Sidelight first asks which window to look at (unless ``windows`` says): only that window is captured.
        ``exact``: ``text`` is what gets pasted (a code block); otherwise it's a whole reply and the model picks the
        part to paste. ``source`` is the widget the user clicked in: the line starts there.
        """
        if self.agent.busy:
            self.panel.show_status("Sidelight is doing a task. Press Esc to stop it first.", error=True)
            return
        if self.locator.busy or self._locate_pending:
            self.panel.show_status("Still looking for where the last one goes…")
            return
        if self.filler.busy:
            self.panel.show_status("Still filling the last field…")
            return
        if self._unavailable("show_where"):
            return
        pid, provider_settings = self.settings.active_provider()
        if provider_settings.kind == "demo":
            self.panel.show_status(
                "Showing where things go needs a real model. Pick one in the model menu (e.g. GitHub Copilot).",
                error=True,
            )
            return
        model = self.settings.model or (provider_settings.models[0] if provider_settings.models else "")
        clicked = source.mapFromGlobal(QCursor.pos()) if source is not None else QPoint()
        if windows is None:
            # Which window? Picking one is the go-ahead, and only that window is captured.
            candidates = [w for w in desktop.top_level_windows(exclude_pid=os.getpid()) if w.title][:MAX_WINDOW_CHOICES]
            picker = WindowPicker(candidates, desktop.process_name, self.model_label(provider_settings, model), self.panel)
            picker.chosen.connect(lambda hwnd: self._locate_in(hwnd, text, exact, source, clicked))
            self._window_picker = picker
            point = QCursor.pos()
            picker.show_near(QRect(point.x() - 6, point.y() - 6, 12, 12))
            return
        self._start_locating(text, exact, source, clicked, windows)

    def _locate_in(self, hwnd: int, text: str, exact: bool, source: QWidget | None, clicked: QPoint) -> None:
        """The window picker's choice. A window that's behind others comes to the front first: only what's on show
        can be pointed at, and the screenshot of its area should show that window."""
        if self._room is not None and self._room.hwnd != hwnd:
            self._close_place()
            self._restore_room()  # the window made smaller for another task goes back first, so it can't cover this one
        if hwnd == ALL_WINDOWS:
            self._start_locating(text, exact, source, clicked, None)
            return
        desktop.bring_to_front(hwnd)
        self._locate_pending = True
        QTimer.singleShot(FRONT_SETTLE_MS, self.panel, lambda: self._ask_room(hwnd, text, exact, source, clicked))

    def _app_name(self, hwnd: int) -> str:
        return app_label(desktop.process_name(desktop.window_pid(hwnd))) or "the window"

    def _ask_room(self, hwnd: int, text: str, exact: bool, source: QWidget | None, clicked: QPoint) -> None:
        """When Sidelight's panel covers part of the window (a maximized browser, say), what's under it can't be
        pointed at: ask whether to make the window smaller beside the panel (until the user clicks Done)."""
        self._locate_pending = False

        def start(room: Rect | None = None) -> None:
            self._start_locating(text, exact, source, clicked, [hwnd], room=room)

        if self._room is not None and self._room.hwnd == hwnd and desktop.still_moved(self._room):
            start()  # already smaller beside Sidelight, from earlier in this task
            return
        area = self._room_for(hwnd)
        choice = self.settings.capture.make_room
        if area is None or choice == "never":
            start()
            return
        if choice == "always":
            start(area)
            return
        picker = RoomPicker(self._app_name(hwnd), self.panel)
        picker.chosen.connect(lambda answer: self._on_room_answer(answer, area, start))
        self._room_picker = picker
        point = QCursor.pos()
        picker.show_near(QRect(point.x() - 6, point.y() - 6, 12, 12))

    def _on_room_answer(self, answer: str, area: Rect, start: Callable[..., None]) -> None:
        if answer == ROOM_ALWAYS:
            self.settings.capture.make_room = "always"
            self._save()
        start(None if answer == ROOM_NO else area)

    def _panel_rect_physical(self) -> tuple[Rect, float] | None:
        """The opened panel's rect in physical pixels, and its screen's scale."""
        frame = self.panel.geometry_for(1.0)
        geom = next((g for g in screen_geoms() if g.logical.contains(frame.center())), None)
        if geom is None:
            return None

        def x(logical: int) -> int:
            return round(geom.physical.x + (logical - geom.logical.x()) * geom.dpr)

        def y(logical: int) -> int:
            return round(geom.physical.y + (logical - geom.logical.y()) * geom.dpr)

        rect = Rect.from_ltrb(x(frame.left()), y(frame.top()), x(frame.right() + 1), y(frame.bottom() + 1))
        return rect, geom.dpr

    def _room_for(self, hwnd: int) -> Rect | None:
        """Where window ``hwnd`` can go so the panel doesn't cover it, or None when it isn't covered."""
        window, panel = desktop.window_rect(hwnd), self._panel_rect_physical()
        if window is None or panel is None:
            return None
        rect, dpr = panel
        monitor = next((m for m in desktop.monitors() if m.rect.contains(*rect.center)), None)
        if monitor is None:
            return None
        return room_beside(rect, window, monitor.work, self.panel.side, round(ROOM_GAP * dpr))

    def _restore_room(self) -> None:
        """Put the window Sidelight made smaller back the way it was (unless the user has resized it since)."""
        self._room_watch.stop()
        self.panel.hide_room_banner()
        room, self._room = self._room, None
        if room is not None and desktop.restore_window(room):
            log.info("Put the window back the way it was")

    def _room_done(self) -> None:
        """"Done" on the banner: the task is finished, so stop pointing and put the window back."""
        app = self._room_app
        self._close_place()
        self._restore_room()
        self.panel.show_status(f"Put {app} back the way it was.", timeout_ms=6000)

    def _watch_room(self) -> None:
        """The user resized, maximized or closed the window Sidelight made smaller: nothing to put back any more."""
        if self._room is not None and not desktop.still_moved(self._room):
            self._room = None
            self._room_watch.stop()
            self.panel.hide_room_banner()

    def _start_locating(
        self,
        text: str,
        exact: bool,
        source: QWidget | None,
        clicked: QPoint,
        windows: list[int] | None,
        *,
        room: Rect | None = None,
    ) -> None:
        """``room``: make the (single) window smaller, there, first."""
        if self.locator.busy or self.filler.busy:
            return
        pid, provider_settings = self.settings.active_provider()
        model = self.settings.model or (provider_settings.models[0] if provider_settings.models else "")
        try:
            provider = create_provider(pid, provider_settings, self.secrets)
        except ProviderError as exc:
            self.panel.show_status(str(exc), error=True)
            return
        self._close_place()
        if self._room is not None and windows and self._room.hwnd not in windows:
            self._restore_room()  # another window's task: it goes back first, and must not cover this one
            if len(windows) == 1:
                desktop.bring_to_front(windows[0])
        source = source if source is not None and isValid(source) else None
        self._place_source = (source, clicked) if source is not None else None
        context = source.text if isinstance(source, MessageWidget) else ""
        self._hold_panel(True)
        self.panel.handle.set_busy(True)
        single = windows[0] if windows and len(windows) == 1 else 0
        app = self._app_name(single) if single else "your screens"
        moved = False
        if room is not None and single:
            self.note.show_on(desktop.window_rect(single), f"Making {app} smaller…")
            saved = desktop.make_room(single, room)
            if saved is None:
                self.panel.show_status(f"{app} keeps its own size, so Sidelight looks at it as it is.", timeout_ms=8000)
            else:
                self._room, self._room_app, moved = saved, app, True
                self.panel.show_room_banner(app)
                self._room_watch.start()
        model_label = self.model_label(provider_settings, model)

        def begin() -> None:
            self._locate_pending = False
            started = self.locator.start(
                text,
                provider=provider,
                model=model,
                exact=exact,
                context=context,
                windows=windows,
                model_label=model_label,
            )
            if not started:
                self._hold_panel(False)
                self.panel.handle.set_busy(self.streamer.busy)
                self.note.finish()

        def look() -> None:
            # The note shows before the screenshot is taken: it's hidden from capture while it's taken.
            self.note.show_on(desktop.window_rect(single) if single else None, f"Looking at {app}…")
            self._without_sidelight_in_capture(begin)

        if moved:  # let the window lay itself out at its new size before it's captured
            self._locate_pending = True
            QTimer.singleShot(ROOM_SETTLE_MS, self.panel, look)
        else:
            look()

    def _on_locate_progress(self, text: str) -> None:
        self.panel.show_status(text, timeout_ms=60000)
        if self.note.isVisible():
            self.note.set_text(text)

    def _hold_panel(self, hold: bool) -> None:
        """Keep the panel open (no auto-hide) while looking and pointing: the line starts in it."""
        if hold != self._place_guard:
            self._place_guard = hold
            (self.panel.begin_capture if hold else self.panel.end_capture)()

    def _on_located(self, result: LocateResult) -> None:
        self.panel.handle.set_busy(self.streamer.busy)
        if not result.ranked():
            self._hold_panel(False)
            why = result.placement.why or "Nothing on your screens looks like the right place."
            self.note.finish(f"Couldn't find where this goes. {why}", NOTE_PROBLEM_MS)
            note = MessageWidget("assistant", "Sidelight · where it goes")
            note.set_markdown(f"I couldn't find the place for this on your screens. {why}", done=True)
            self.panel.chat.add_message(note)
            self.panel.show_status("No matching place on your screens.", timeout_ms=8000)
            return
        self.note.finish()
        self._place, self._place_index = result, 0
        self._place_geoms = screen_geoms()
        self._show_place()

    def _on_locate_failed(self, message: str) -> None:
        self.panel.handle.set_busy(self.streamer.busy)
        self._hold_panel(False)
        self.note.finish(message, NOTE_PROBLEM_MS)
        self.panel.show_status(message, error=True, timeout_ms=10000)

    def _current_place(self) -> PlaceTarget | None:
        if self._place is None:
            return None
        places = self._place.ranked()
        return places[self._place_index % len(places)] if places else None

    def _place_inserts(self, place: PlaceTarget) -> bool:
        """Whether "Put it here" adds the text at the cursor rather than replacing the place's content."""
        if place.control_type == "Document":
            return True  # editors: never replace the whole document
        if place.editor and not place.value:
            return True  # a code editor Sidelight can't read (VS Code's): never replace what it can't see
        action = self._place.placement.action if self._place is not None else ""
        return action == "insert" if action else place.multiline

    def _show_place(self) -> None:
        place = self._current_place()
        if place is None:
            return
        placement = self._place.placement
        first = self._place_index % len(self._place.ranked()) == 0
        where = placement.where if first and placement.where else place.label()
        click = placement.action == "click"
        if click:
            hint = "Click it yourself; Sidelight stops pointing once you have."
        elif place.kind == "window":
            hint = f"Click where the text should go in this window and press {shortcut_label('Ctrl+V')}, or use Copy."
        elif not self._place.text:
            hint = "Copy the reply, then paste the part you need here."
        elif self._place_inserts(place):
            hint = "It's added at the end. To put it elsewhere, click there first." if place.value else ""
        else:
            hint = "It replaces what's in the box now." if place.value else ""
        if self._place.trimmed and not click and place.kind == "field":
            hint = " ".join(filter(None, ["Only this part of the block goes in.", hint]))
        self.guide.show(
            place.rect,
            source=self._place_origin,
            where=where[:1].upper() + where[1:],
            why=placement.why if first else "",
            hint=hint,
            can_put=not click and place.kind == "field" and bool(self._place.text),
            has_next=len(self._place.ranked()) > 1,
            preview="" if click else self._place.text,
            click=click,
        )
        self._place_timer.start()
        if click:
            self.panel.show_status("Showing what to click.", timeout_ms=10000)
        else:
            self.panel.show_status("Showing where it goes. Use the bar next to the highlight.", timeout_ms=10000)

    def _place_origin(self) -> GuideSource | None:
        """Where the line starts (physical pixels): the spot the user clicked, leaving the panel on the place's side."""
        if self._place_source is None or self.panel.is_collapsed or not self.panel.isVisible():
            return None
        widget, clicked = self._place_source
        if not isValid(widget) or not widget.isVisible():
            return None
        point = widget.mapToGlobal(clicked)
        viewport = self.panel.chat.viewport()
        view = QRect(viewport.mapToGlobal(QPoint(0, 0)), viewport.size())  # scrolled out of view: its edge
        x = min(max(point.x(), view.left()), view.right())
        y = min(max(point.y(), view.top()), view.bottom())
        geom = next((g for g in self._place_geoms if g.logical.contains(x, y)), None)
        if geom is None:
            return None

        def physical_x(logical_x: float) -> float:
            return geom.physical.x + (logical_x - geom.logical.x()) * geom.dpr

        py = geom.physical.y + (y - geom.logical.y()) * geom.dpr
        frame, place = self.panel.frameGeometry(), self._current_place()
        leftwards = place is None or place.rect.center[0] < physical_x(x)
        exit_x = physical_x(frame.left() - 3 if leftwards else frame.right() + 3)
        return GuideSource((physical_x(x), py), (exit_x, py))

    def _track_place(self) -> None:
        place = self._current_place()
        if place is None or not self.guide.active:
            self._place_timer.stop()
            return
        if place.kind == "window" or self._place_tracking or self.uia is None:
            return
        self._place_tracking = True
        future = self.uia.place_rect(place.token)

        def done(rect: Rect | None, _error: BaseException | None) -> None:
            self._place_tracking = False
            if rect is not None and self._current_place() is place:
                place.rect = rect
                self.guide.set_target(rect)

        run_async(lambda: future.result(timeout=3), done, self)

    def _next_place(self) -> None:
        if self._place is not None:
            self._place_index += 1
            self._show_place()

    def _copy_place(self) -> None:
        if self._place is not None:
            QGuiApplication.clipboard().setText(self._place.text or self._place.original)
            self.panel.show_status(
                f"Copied. Click into the highlighted place and press {shortcut_label('Ctrl+V')}.", timeout_ms=10000
            )

    def _put_place(self) -> None:
        place = self._current_place()
        if place is None or place.kind != "field" or self.uia is None or not self._place.text:
            return
        if self.filler.busy:
            self.panel.show_status("Still filling the previous field…")
            return
        text, insert = self._place.text, self._place_inserts(place)
        future = self.uia.adopt_place(place.token)
        self._putting = self._place
        self.panel.handle.set_busy(True)
        self.panel.begin_capture()  # balanced by _end_fill

        def done(info, error: BaseException | None) -> None:
            if info is None:
                self._end_fill()
                self._putting = None
                log.info("Could not reach the place: %s", error)
                self.panel.show_status("That place is gone. Click Show where again.", error=True)
                return
            # A refusal (password or read-only field) is reported through filler.failed, which ends the fill.
            self.filler.put(info, text, hwnd=place.hwnd, app=place.app, window_title=place.window_title, insert=insert)

        run_async(lambda: future.result(timeout=5), done, self)

    def _close_place(self) -> None:
        """Stop pointing. A window made smaller for the task stays that way until the user clicks Done."""
        self._place_timer.stop()
        self.guide.close()
        self._place = None
        self._place_source = None
        self._hold_panel(False)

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

        self.panel.show_chat_view()  # sent from the chat history: the message goes on in the chat
        self.session.add_user(text, captures)
        self._save_chat()
        self._close_ask()
        user = MessageWidget("user", "You", captures)
        user.set_user_text(text)
        self.panel.chat.add_message(user)
        author = self.model_label(provider_settings, model)
        reply = MessageWidget("assistant", author, placeable=True, runnable=self.settings.commands.enabled)
        self._connect_reply(reply)
        self._assistant = reply
        self._assistant.set_markdown("")
        self.panel.chat.add_message(self._assistant)
        self._assistant_text, self._assistant_model, self._assistant_author = "", model, author

        capture_cfg = self.settings.capture
        messages = self.session.build_messages(
            self._chat_prompt(),
            images_in_history=capture_cfg.images_in_history,
            include_ui_text=capture_cfg.include_ui_text,
            max_ui_text_chars=capture_cfg.max_ui_text_chars,
        )
        self.panel.set_busy(True)
        self.streamer.start(provider, messages, model)

    def _connect_reply(self, reply: MessageWidget) -> None:
        """A model's reply offers Show where, Fill and Run on what it says."""
        reply.place_requested.connect(lambda text, exact, w=reply: self.show_where(text, exact=exact, source=w))
        reply.fill_requested.connect(self.fill_with)
        reply.run_requested.connect(lambda code, lang, w=reply: self.run_command(w, code, lang))

    def _chat_prompt(self) -> str:
        """The user's instructions, and what Sidelight adds: what it can do once the user allows it (look, do a task,
        run a command), that it hides secrets, and the values of the environment in use."""
        parts = [self.settings.system_prompt.strip()]
        if capabilities.current().supports("do_it"):  # it can offer to look or do a task (the user still says yes)
            parts.append(ASKS_PROMPT)
        if self.settings.commands.enabled:
            parts.append(run_prompt())
        parts.append(HIDDEN_PROMPT)
        known = facts(self.settings.active_environment())
        if known:
            parts.append(f"{environment_prompt()}\n{known}")
        return "\n\n".join(part for part in parts if part)

    def _on_delta(self, chunk: str) -> None:
        self._assistant_text += chunk
        if not self._render_timer.isActive():
            self._render_timer.start(STREAM_RENDER_INTERVAL_MS)

    def _render_stream(self) -> None:
        if self._assistant is not None:
            self._assistant.set_markdown(visible_part(self._assistant_text))

    def _end_stream(self, text: str, note: str = "", *, error: bool = False, complete: bool = False) -> None:
        """The reply is over. ``complete``: it ended normally, so what it asks for (look, do) is offered."""
        self._render_timer.stop()
        self.panel.set_busy(False)
        widget, self._assistant = self._assistant, None
        shown, ask = take_ask(text)
        if widget is not None:
            widget.set_markdown(shown, done=True)
            widget.body.setVisible(bool(shown) or (not note and ask is None))
            widget.set_note(note, error=error)
            if complete and ask is not None:
                self._offer(ask, widget)
        if text.strip():
            # As the model wrote it, marker and all: it knows what it asked, and Copilot keeps the same session.
            self.session.add_assistant(text, self._assistant_model, self._assistant_author)
            self._save_chat()
        self.panel.notify_reply_ready()

    def _on_finished(self, text: str, cancelled: bool) -> None:
        clean, ask = take_ask(text)
        empty = not clean.strip() and ask is None
        self._end_stream(
            text, "Stopped." if cancelled else ("The model returned an empty reply." if empty else ""), complete=not cancelled
        )

    def _on_failed(self, message: str, partial: str) -> None:
        self._end_stream(partial, message, error=True)

    def new_chat(self) -> None:
        self.streamer.reset()
        self._render_timer.stop()
        self._assistant = None
        self._close_ask()
        self._close_run_card()
        self._close_apply_cards()
        self.locator.cancel()
        self._close_place()
        self.panel.set_busy(False)
        self.session.clear()
        self.panel.chat.clear()
        self.panel.show_chat_view()
        self._chat_id = new_chat_id()
        self._refresh_recent()
        service = CopilotService.current()
        if service is not None:
            service.submit(service.reset())  # free the Copilot session now rather than on the next message
        if not self.panel.is_collapsed:
            self.panel.composer.focus_input()

    # ---- chat history: conversations kept on this PC, to open again --------------------------------------------------

    def _keeps_history(self) -> bool:
        return self._persist and self.settings.history.enabled

    def _save_chat(self) -> None:
        """Save the conversation as it is now (each message and each reply, as it comes)."""
        if not self._keeps_history() or not self.session.turns:
            return
        try:
            self.history.save(self._chat_id, self.session.turns, screenshots=self.settings.history.screenshots)
        except OSError as exc:
            log.warning("Could not save the conversation to the history: %s", exc)

    def _tidy_history(self) -> None:
        """Delete the conversations not used for the days the user chose (in the background), then list the recent."""
        if not self._persist:
            self._refresh_recent()
            return
        keep_days = self.settings.history.keep_days
        run_async(lambda: self.history.prune(keep_days), lambda _gone, _error: self._refresh_recent(), self)

    def _refresh_recent(self) -> None:
        """The empty chat lists the last few conversations, to open again with a click."""
        self._recent_generation += 1
        generation = self._recent_generation

        def done(chats: list[ChatSummary] | None, error: BaseException | None) -> None:
            if generation != self._recent_generation or not isValid(self.panel):
                return  # a later look at the history is on its way, or the panel is gone (Sidelight is closing)
            if error is not None:
                log.info("Could not list the recent conversations: %s", error)
            self.panel.chat.empty.set_recent(chats or [])

        run_async(lambda: self.history.summaries(limit=RECENT_CHATS), done, self)

    def show_history(self) -> None:
        """The clock under the Sidelight logo or in the header, Ctrl+H, Show all chats: the chat history in the panel,
        in place of the chat, to carry on with a conversation or delete it. Again: back to the chat."""
        panel = self.panel
        if panel.history_open and not panel.is_collapsed:
            panel.back_to_chat()
            return
        if panel.is_collapsed:
            panel.expand(focus_input=False)
        panel.show_history_view()
        self._load_history()

    def _load_history(self) -> None:
        """Fill the chat history with the conversations kept (read in the background)."""
        view = self.panel.history_view
        view.begin(self.settings.history, current=self._chat_id if self.session.turns else "", keeping=self._persist)
        self._history_generation += 1
        generation = self._history_generation

        def done(chats: list[ChatSummary] | None, error: BaseException | None) -> None:
            if generation != self._history_generation or not isValid(view):
                return  # a later listing is on its way, or the panel is gone (Sidelight is closing)
            if error is not None:
                log.warning("Could not list the conversations: %s", error)
                view.set_error(f"Couldn't read the chat history: {error}")
                return
            view.set_chats(chats or [])

        run_async(self.history.summaries, done, self)

    def open_chat(self, chat_id: str) -> None:
        """Show a conversation from the history again, to read or carry on (the model gets it all with the next
        message; screenshots that weren't kept go by name)."""
        if chat_id == self._chat_id and self.session.turns:
            self.panel.back_to_chat()  # it's the one open
            return
        if self.streamer.busy:
            self.panel.show_status("Sidelight is still answering: wait for it, or stop it, then open the other chat.",
                                   error=True)
            return
        chat = self.history.load(chat_id)
        if chat is None:
            self.panel.show_status("Couldn't open that conversation: its file is gone or damaged.", error=True)
            self._refresh_recent()
            if self.panel.history_open:
                self._load_history()
            return
        self.new_chat()
        self._chat_id = chat.id
        self.session.turns = self.history.turns(chat)
        for turn in self.session.turns:
            self.panel.chat.add_message(self._message_for(turn))
        if self.panel.is_collapsed:
            self.panel.expand()
        else:
            self.panel.composer.focus_input()  # to carry on: type the next message

    def _message_for(self, turn: Turn) -> MessageWidget:
        """A message of a conversation opened from the history, as the chat showed it."""
        if turn.role == "user":
            widget = MessageWidget("user", "You", turn.captures)
            widget.set_user_text(turn.text)
            return widget
        widget = MessageWidget(
            "assistant", turn.author or "Assistant", placeable=True, runnable=self.settings.commands.enabled
        )
        self._connect_reply(widget)
        widget.set_markdown(take_ask(turn.text)[0], done=True)  # what it asked to do then isn't offered again
        return widget

    def _delete_chat(self, chat_id: str) -> None:
        try:
            self.history.delete(chat_id)
        except OSError as exc:  # another program has the file open
            log.warning("Could not delete a conversation from the history: %s", exc)
            self.panel.show_status(f"Couldn't delete that conversation: {exc}. Try again in a moment.", error=True)
            return
        if chat_id == self._chat_id and self.session.turns:
            history_open = self.panel.history_open
            self.new_chat()  # it was the one open
            if history_open:
                self.panel.show_history_view()  # still choosing
        else:
            self._refresh_recent()
        if self.panel.history_open:
            self.panel.history_view.remove(chat_id)

    # ---- environments: values the user keeps for their work -------------------------------------------------------

    def _environment_label(self) -> str:
        environment = self.settings.active_environment()
        return environment.name if environment is not None and environment.variables else ""

    def use_environment(self, name: str, *, quiet: bool = False) -> None:
        """Make ``name`` the environment in use ("" = none)."""
        if name and not any(environment.name == name for environment in self.settings.environments):
            return
        changed = name != self.settings.environment
        self.settings.environment = name
        self.panel.composer.set_environment(name)
        if changed:
            self._save()
        if quiet:
            return
        if name:
            self.panel.show_status(
                f"Environment: {name}. Its values go with your messages, Fill, Do it and the commands Sidelight runs; "
                "secret values never go to the model.",
                timeout_ms=8000,
            )
        else:
            self.panel.show_status("No environment: your saved values stay out of it.", timeout_ms=6000)

    def _build_environment_menu(self) -> None:
        """The environment button's menu, as it opens: which one is in use, and its values to copy or put in a box."""
        menu = self.panel.composer.env_menu
        menu.clear()
        if not self.settings.environments:
            empty = menu.addAction("No environments yet")
            empty.setEnabled(False)
            menu.addAction("Add one…", lambda: self.open_settings(tab="Environments"))
            return
        header = menu.addAction("Environment in use")
        header.setEnabled(False)
        group = QActionGroup(menu)
        for name in ["", *(environment.name for environment in self.settings.environments)]:
            action = menu.addAction(name or "None", lambda n=name: self.use_environment(n))
            action.setCheckable(True)
            action.setChecked(name == self.settings.environment)
            group.addAction(action)
        environment = self.settings.active_environment()
        if environment is not None and environment.variables:
            menu.addSeparator()
            title = menu.addAction(f"Values of {environment.name}")
            title.setEnabled(False)
            for variable in environment.variables:
                sub = menu.addMenu(f"{variable.name}  (secret)" if variable.secret else variable.name)
                if not variable.secret:
                    shown = " ".join(variable.value.split())
                    sub.menuAction().setToolTip(plain_tooltip(shown[:200] + ("…" if len(shown) > 200 else "")))
                sub.addAction("Copy", lambda e=environment.name, v=variable.name: self._copy_value(e, v))
                sub.addAction("Put it into a box…", lambda e=environment.name, v=variable.name: self._put_value(e, v))
        menu.addSeparator()
        menu.addAction("Manage environments…", lambda: self.open_settings(tab="Environments"))

    def _value(self, environment: str, variable: str) -> tuple[str, bool]:
        """(value, secret) of a variable of an environment; ("", False) when there's none."""
        found = next((e for e in self.settings.environments if e.name == environment), None)
        if found is None:
            return "", False
        var = next((v for v in found.variables if v.name == variable), None)
        if var is None:
            return "", False
        return values(found, self.secrets).get(variable, ""), var.secret

    def _copy_value(self, environment: str, variable: str) -> None:
        value, secret = self._value(environment, variable)
        if not value:
            self.panel.show_status(f"{variable} has no value. Give it one in Settings → Environments.", error=True)
            return
        clipboard = QGuiApplication.clipboard()
        copy_text(value, secret=secret)  # a secret stays out of clipboard history and sync
        if not secret:
            self.panel.show_status(f"Copied {variable}.", timeout_ms=5000)
            return

        def forget() -> None:
            if clipboard.text() == value:
                clipboard.clear()

        QTimer.singleShot(SECRET_CLIPBOARD_MS, self, forget)
        self.panel.show_status(
            f"Copied {variable}. It stays out of clipboard history, and off the clipboard after 30 seconds.",
            timeout_ms=8000,
        )

    def _put_value(self, environment: str, variable: str) -> None:
        value, _secret = self._value(environment, variable)
        if not value:
            self.panel.show_status(f"{variable} has no value. Give it one in Settings → Environments.", error=True)
            return
        self.fill_with(value)  # no model involved: it goes into the box the user clicks next

    # ---- running a command from a reply (Run), once the user allows it ---------------------------------------------

    def run_command(self, reply: MessageWidget, code: str, lang: str) -> None:
        """Run on a command in a reply: show it under the reply, in full, with where and how it would run. Nothing
        runs until the user clicks Run there."""
        if not self.settings.commands.enabled:
            return
        if self.commands.busy:
            self.panel.show_status("A command is still running. Stop it first (under its reply).", error=True)
            return
        problem = command_problem(code)
        if problem:
            self.panel.show_status(f"Sidelight won't run that: {problem}", error=True, timeout_ms=10000)
            return
        self._close_run_card()
        shell = shell_for(lang) or default_shell()
        folder = self.settings.commands.folder
        if not folder or not Path(folder).is_dir():
            folder = str(Path.home())
        _pid, provider_settings = self.settings.active_provider()
        card = RunCard(
            code,
            shell_name(shell),
            folder,
            environment=self._environment_label(),
            risks=risks(code),
            model_label=self.model_label(provider_settings, self.settings.model),
        )
        card.run_clicked.connect(lambda chosen, c=card: self._start_command(c, shell, chosen))
        card.cancelled.connect(lambda c=card: self._close_run_card(c, "Not run."))
        card.stop_clicked.connect(self.commands.stop)
        card.send_clicked.connect(lambda c=card: self._send_command_output(c))
        card.attach_clicked.connect(lambda c=card: self._attach_command_output(c))
        reply.add_card(card)
        self._run_card = card
        QTimer.singleShot(0, self.panel.chat.scroll_to_bottom)

    def _close_run_card(self, card: RunCard | None = None, text: str = "") -> None:
        """A command that's waiting for Run (not one that's running) can't be run anymore."""
        card = card or self._run_card
        if card is not None and isValid(card) and card.state == "asking":
            card.resolve(text)
        if card is self._run_card and (card is None or card.state != "running"):
            self._run_card = None

    def _start_command(self, card: RunCard, shell: str, folder: str) -> None:
        if not isValid(card) or card.state != "asking":
            return
        spec = CommandSpec(
            card.command,
            shell,
            folder,
            env=values(self.settings.active_environment(), self.secrets),
            timeout_s=self.settings.commands.timeout_s,
        )
        problem = self.commands.start(spec)
        if problem:
            card.resolve(f"Couldn't run it: {problem}")
            self._run_card = None
            return
        if folder != self.settings.commands.folder:
            self.settings.commands.folder = folder
            self._save()
        self._run_card = card
        card.running()
        self.panel.handle.set_busy(True)

    def _on_command_output(self, text: str) -> None:
        card = self._run_card
        if card is not None and isValid(card) and card.state == "running":
            card.add_output(text)

    def _on_command_finished(self, result: CommandResult) -> None:
        self.panel.handle.set_busy(self.streamer.busy)
        card = self._run_card
        if card is not None and isValid(card) and card.state == "running":
            card.done(result)
            self.panel.chat.scroll_to_bottom()
        else:
            self._run_card = None  # its chat was cleared: just say how it went
        self.panel.show_status(f"The command: {result.summary()}", error=not result.ok, timeout_ms=10000)
        self.panel.notify_reply_ready()

    def _command_output(self, card: RunCard) -> CommandOutput | None:
        if not isValid(card) or card.result is None:
            return None
        return card.result.attachment()

    def _send_command_output(self, card: RunCard) -> None:
        output = self._command_output(card)
        if output is None:
            return
        if self.streamer.busy:
            self.panel.show_status("Still answering: send the output when the answer is done.", error=True)
            return
        card.resolve(f"Sent the output to the model ({output.state}).")
        if card is self._run_card:  # another command may be running under its own card by now
            self._run_card = None
        composer = self.panel.composer
        typed = composer.input.toPlainText().strip()
        question = typed or (
            "I ran it. What does the output say, and what's next?"
            if card.result is not None and card.result.ok
            else "I ran it and it didn't work. How do I fix it?"
        )
        captures = [*composer.captures(), output]
        composer.input.clear()
        composer.clear_captures()
        self.send(question, captures)  # if it can't be sent, the message goes back into the input

    def _attach_command_output(self, card: RunCard) -> None:
        output = self._command_output(card)
        if output is None:
            return
        card.resolve("Added the output to your message.")
        if card is self._run_card:
            self._run_card = None
        self.panel.composer.add_capture(output)
        self.panel.composer.focus_input()
        self.panel.show_status("Added the output to your message. Type your question, then press Enter.")

    # ---- privacy -----------------------------------------------------------------------------------------------------

    def delete_history(self) -> None:
        """Settings → Privacy → Delete my history: the chat, the chat history, the conversations the Copilot runtime
        keeps on disk, and the logs. Settings, keys and environments stay."""
        self.new_chat()
        service = CopilotService.current()

        def erase() -> tuple[int, int, int, int]:
            chats, chat_bytes = self.history.delete_all()
            count, size = service.run(service.erase(), 60) if service is not None else delete_session_files()
            return chats, count, size + chat_bytes, privacy.delete_logs()

        def done(result: tuple[int, int, int, int] | None, error: BaseException | None) -> None:
            if error is not None or result is None:
                log.warning("Deleting the history failed: %s", error)
                message = f"Couldn't delete everything: {error}"
            else:
                chats, count, size, freed = result
                message = (
                    f"Done: cleared the chat, deleted {chats} conversation(s) from the chat history and "
                    f"{count} from the Copilot runtime ({privacy.size_text(size)} in all), and emptied the logs "
                    f"({privacy.size_text(freed)})."
                )
                log.info("Deleted the history (%d kept conversations, %d runtime sessions)", chats, count)
            if not isValid(self.panel):
                return  # Sidelight is closing
            self._refresh_recent()
            if self.panel.history_open:
                self._load_history()
            self.panel.show_status(message, error=error is not None, timeout_ms=10000)
            if self._settings_dialog is not None and isValid(self._settings_dialog):
                self._settings_dialog.history_erased(message)

        run_async(erase, done, self)

    # ---- applying for jobs (Autofill) ----------------------------------------------------------------------------

    def autofill(self) -> None:
        """Autofill: read the job application in the tab the user is looking at (through Sidelight's extension) or in
        the application browser and propose a value for each field; then fill it in live, one field at a time, asking
        the user in the chat as it goes (or, with live filling off in Settings → Apply, show every value in the chat
        first: nothing is filled in until the user clicks Fill there)."""
        if self.apply.busy:
            live = self._live_card is not None and isValid(self._live_card) and self._live_card.state != "closed"
            self.panel.show_status(
                "Sidelight is filling in the application: answer its question in the chat, or click Stop."
                if live else "Sidelight is still busy with the application. One moment…"
            )
            return
        if self.profile.is_empty():
            self.panel.show_status("Set up your applicant profile first: Settings → Apply.", error=True, timeout_ms=10000)
            self.open_settings(tab="Apply")
            return
        pid, provider_settings = self.settings.active_provider()
        factory: Callable | None = None
        model = label = problem = ""
        if provider_settings.kind != "demo":  # the offline demo: only what the profile settles
            model = self.settings.model or (provider_settings.models[0] if provider_settings.models else "")
            label = self.model_label(provider_settings, model)
            try:
                create_provider(pid, provider_settings, self.secrets).close()  # e.g. no API key: the review says so
            except ProviderError as exc:
                problem = f"Couldn't ask a model ({exc}), so only what your profile settles is filled in."
            else:
                factory = lambda: create_provider(pid, provider_settings, self.secrets)  # noqa: E731
        self._close_apply_cards()
        where = self.apply.source().label
        self.apply.start(self.profile, provider_factory=factory, model=model, model_label=label or "the model",
                         model_problem=problem)
        self.panel.handle.set_busy(True)
        self.panel.show_status(f"Reading the application in {where}…", timeout_ms=60000)

    def _apply_message(self, author: str, text: str, card: QWidget | None = None) -> MessageWidget:
        message = MessageWidget("assistant", author)
        message.set_markdown(text, done=True)  # Sidelight's own words: what's from the page is in the card, as plain text
        if card is not None:
            message.add_card(card)
        self.panel.chat.add_message(message)
        self.panel.notify_reply_ready()
        return message

    def _close_apply_cards(self) -> None:
        """A new chat, or a new Autofill: the questions still open can't be answered anymore."""
        for card in (self._review_card, self._remember_card, self._browser_card):
            if card is not None and isValid(card) and card.state != "closed":
                card.resolve("")
        live = self._live_card
        if live is not None and isValid(live) and live.state != "closed":
            live.finish("Stopped filling in the application", "")
        self._review_card = self._remember_card = self._browser_card = self._live_card = None
        if self.apply.busy:
            self.apply.cancel()
            self.panel.handle.set_busy(self.streamer.busy)

    def _on_apply_proposed(self, review: Review) -> None:
        self.panel.handle.set_busy(self.streamer.busy)
        if not review.form.fields:
            self.panel.show_status(
                "There's no form on that page. Open the application form itself (it may be behind an Apply button), "
                "then click Autofill.",
                error=True,
                timeout_ms=12000,
            )
            return
        if self.settings.autofill.live:
            self._fill_live(review)
            return
        count = sum(1 for p in review.proposals if p.fillable)
        card = ReviewCard(review)
        card.fill_clicked.connect(lambda ids, c=card: self._fill_application(c, ids))
        card.cancelled.connect(lambda c=card: self._cancel_review(c))
        self._apply_message(
            "Sidelight · autofill",
            f"Here's what I'd fill in on this application: **{count}** of its {len(review.form.fields)} fields. Check "
            "them, untick any you'd rather fill in yourself, then click **Fill**.",
            card,
        )
        self._review_card = card
        self.panel.show_status("Check what Sidelight would fill in, then click Fill.", timeout_ms=10000)

    def _fill_application(self, card: ReviewCard, ids: list[str]) -> None:
        if not isValid(card) or not card.is_open:
            return
        if not self.apply.fill(card.review, ids):
            self.panel.show_status("Sidelight is still busy with the application. One moment…", error=True)
            return
        card.busy("Filling in the application…")
        self.panel.handle.set_busy(True)

    def _cancel_review(self, card: ReviewCard) -> None:
        card.resolve("Not filled in: the page is as it was.")
        if card is self._review_card:
            self._review_card = None

    # ---- filling in live, one field at a time ------------------------------------------------------------------

    def _fill_live(self, review: Review) -> None:
        if not self.apply.fill_live(review, self.profile):
            self.panel.show_status("Sidelight is still busy with the application. One moment…", error=True)
            return
        form = review.form
        page = " · ".join(part for part in (form.title.strip(), form.domain) if part) or form.url
        card = LiveCard(review.where, page, review.note)
        card.stop_clicked.connect(lambda c=card: self._stop_live(c))
        self._live_card = card
        self._apply_message(
            "Sidelight · autofill",
            f"Filling in this application in {review.where}, one field at a time: watch the page. When I don't know "
            "an answer, I'll ask you here.",
            card,
        )
        self.panel.handle.set_busy(True)

    def _stop_live(self, card: LiveCard) -> None:
        if card is self._live_card and self.apply.busy:
            self.apply.stop()
            card.busy("Stopping…")

    def _on_apply_progress(self, text: str) -> None:
        self.panel.show_status(text, timeout_ms=60000)
        card = self._live_card
        if card is not None and isValid(card) and card.state == "open":
            card.set_progress(text)

    def _on_apply_asked(self, question: Question) -> None:
        """Sidelight stopped at a field while filling in live: the question goes under the live card, and the panel
        comes out for it (leaving the browser in front)."""
        card = self._live_card
        if card is None or not isValid(card) or card.state == "closed":
            return
        asking = card.ask(question)
        asking.answered.connect(self.apply.answer)
        if self.panel.is_collapsed:
            self.panel.expand(activate=False, focus_input=False)
        self.panel.notify_reply_ready()
        QTimer.singleShot(0, self.panel.chat.scroll_to_bottom)

    def _on_apply_learned(self, learned: Learned) -> None:
        """Something the user told Sidelight while it filled in live: kept in the profile right away."""
        self._keep([learned])

    def _keep(self, learned: list[Learned]) -> int:
        """Keep what the user told Sidelight in their profile (and in Settings, when it's open); how much of it changed
        the profile."""
        changed = [item for item in learned if apply_learned(self.profile, item)]
        if changed:
            self._save_profile()
            if self._settings_dialog is not None and isValid(self._settings_dialog):
                self._kept_since_settings += changed
                self._settings_dialog.apply_editor.add_saved_answers([item.saved() for item in changed if not item.where])
        return len(changed)

    def _on_live_filled(self, report: FillReport) -> None:
        card, self._live_card = self._live_card, None
        review = self.apply.review
        where = review.where if review is not None else "the application browser"
        filled, drafts, attached = report.having(FILLED), report.having(DRAFTED), report.having(ATTACHED)
        answered, skipped = report.having(ANSWERED), report.having(SKIPPED)
        remembered = [r for r in answered if r.remembered]
        private = [r for r in report.results if r.private]
        left = [r for r in report.having(NEEDED, FAILED, SKIPPED) if not r.private]
        done = len(filled) + len(drafts) + len(attached) + len(answered)
        if report.problem:
            head = f"**Sidelight stopped:** {report.problem}"
        elif report.stopped:
            head = f"**You stopped Sidelight** in {where}. Until then:"
        else:
            head = f"**Filled in the application** in {where}:"
        lines = []
        writer = review.model_label if review is not None and review.model_label else "the model"
        if filled:
            lines.append(f"- {_count(filled, 'field')} from your profile and saved answers")
        if drafts:
            them = "them" if len(drafts) > 1 else "it"
            lines.append(f"- {_count(drafts, 'draft')} written by {writer}: read {them} before you submit")
        if attached:
            lines.append(f"- your CV{' and cover letter' if len(attached) > 1 else ''}, attached")
        if answered:
            kept = f" ({len(remembered)} remembered for next time)" if remembered else ""
            lines.append(f"- {_count(answered, 'field')} with your answers{kept}")
        if skipped:
            lines.append(f"- {_count(skipped, 'field')} skipped")
        if report.kept:
            lines.append(f"- {len(report.kept)} more kept for next time, as you set them on the page")
        body = head + ("\n\n" + "\n".join(lines) if lines else "\n\nNothing was filled in.")
        if private:  # labels from the page: shown as plain text
            body += "\n\nFill these in yourself (Sidelight never fills them in):\n\n" + code_block(
                "\n".join(f"- {r.label}" for r in private)
            )
        if left:
            ordered = sorted(left, key=lambda r: not r.required)
            body += "\n\nLeft for you:\n\n" + code_block("\n".join(_left_line(r) for r in ordered))
        if report.located:  # where the model said the user's schools are: kept, and theirs to correct
            body += "\n\nWhere you studied, now kept in your education (Settings → Apply, if it's wrong):\n\n" + code_block(
                "\n".join(f"- {line}" for line in report.located)
            )
        body += "\n\nSidelight didn't submit anything: check the page, then submit it yourself."
        if report.paged:
            body += " When this page is done, go to the next page yourself and click **Autofill** again."
        if report.navigated and not report.problem:
            body += "\n\nThe page went somewhere else meanwhile: check that everything is still there."
        filled_in = f"{done} field{'s' if done != 1 else ''} filled in"
        if card is not None and isValid(card):
            if report.stopped or report.problem:
                card.finish("Stopped filling in the application", f"Stopped: {filled_in}.")
            else:
                card.finish("Filled in the application", f"Done: {filled_in}. Check the page, then submit it yourself.")
        form = review.form if review is not None else None
        learnable = form is not None and any((f := form.find(r.field_id)) is not None and can_remember(f) for r in left)
        self._apply_message("Sidelight · filled in the application", body, self._remember_card_for() if learnable else None)
        self.panel.show_status(f"{filled_in[:1].upper()}{filled_in[1:]}. Check the page, then submit it yourself.",
                               timeout_ms=10000)

    def _on_apply_filled(self, report: FillReport) -> None:
        self.panel.handle.set_busy(self.streamer.busy)
        if report.live:
            self._on_live_filled(report)
            return
        done = report.having(FILLED, DRAFTED, ATTACHED, UNCHANGED)
        drafts, failed, needed = report.having(DRAFTED), report.having(FAILED), report.having(NEEDED)
        count = f"{len(done)} field{'s' if len(done) != 1 else ''}"
        card = self._review_card
        where = self.apply.review.where if self.apply.review is not None else "the application browser"
        if card is not None and isValid(card):
            card.resolve(f"Filled in {count}. Check the page in {where}, then submit it yourself.")
        self._review_card = None
        body = (
            f"**Filled in {count}** in {where}"
            + (f", {len(drafts)} of them with drafts: read them before you submit" if drafts else "")
            + ". Sidelight didn't submit anything: check the page, then submit it yourself."
        )
        if report.navigated:
            body += "\n\nThe page went somewhere else meanwhile: check that everything is still there."
        if needed:  # labels from the page: shown as plain text
            lines = [f"- {r.label}" + (" (required)" if r.required else "") for r in sorted(needed, key=lambda r: not r.required)]
            body += "\n\nLeft for you:\n\n" + code_block("\n".join(lines))
        if failed:
            body += "\n\nCouldn't fill in:\n\n" + code_block("\n".join(f"- {r.label}: {r.detail}" for r in failed))
        remember = self._remember_card_for()
        self._apply_message("Sidelight · filled in the application", body, remember)
        self.panel.show_status(f"Filled in {count}. Check the page, then submit it yourself.", timeout_ms=10000)

    def _remember_card_for(self) -> RememberCard:
        card = RememberCard()
        card.check_clicked.connect(lambda c=card: self.remember_answers(c))
        card.remember_clicked.connect(lambda answers, c=card: self._remember(c, answers))
        card.declined.connect(lambda c=card: self._decline_remember(c))
        if self._remember_card is not None and isValid(self._remember_card) and self._remember_card.state != "closed":
            self._remember_card.resolve("")
        self._remember_card = card
        return card

    def remember_answers(self, card: RememberCard | None = None) -> None:
        """Remember my answers: read what the user filled in on the application themselves, then ask before keeping
        it, so the same questions are filled in for them next time."""
        if self.apply.busy:
            self.panel.show_status("Sidelight is still busy with the application. One moment…")
            return
        if card is None or not isValid(card) or card.state == "closed":
            current = self._remember_card
            card = current if current is not None and isValid(current) and current.state != "closed" else None
        if card is None:
            card = self._remember_card_for()
            self._apply_message(
                "Sidelight · remember answers",
                "Sidelight reads what you filled in on the application yourself, and asks you before it keeps anything.",
                card,
            )
        self.apply.recall(self.profile)
        card.busy("Reading your answers on the page…")
        self.panel.handle.set_busy(True)
        self.panel.chat.scroll_to_bottom()

    def _on_answers_recalled(self, answers: list[Learned]) -> None:
        self.panel.handle.set_busy(self.streamer.busy)
        card = self._remember_card
        if card is None or not isValid(card):
            return
        fresh = [answer for answer in answers if would_change(self.profile, answer)]
        if not fresh:
            card.nothing(
                "Nothing new to remember yet. Fill in a field on the page yourself, then click Remember my answers "
                "again (it's in Autofill's menu too)."
            )
            return
        card.show_answers(fresh)
        self.panel.chat.scroll_to_bottom()

    def _remember(self, card: RememberCard, answers: list[Learned]) -> None:
        if card is self._remember_card:
            self._remember_card = None
        if not answers:
            card.resolve("Nothing was remembered.")
            return
        count = self._keep(answers)
        card.resolve(
            f"Remembered {count} answer{'s' if count != 1 else ''}. Sidelight fills them in when a form asks the "
            "same; see or change them in Settings → Apply."
        )

    def _decline_remember(self, card: RememberCard) -> None:
        card.resolve("Not now: nothing was remembered.")
        if card is self._remember_card:
            self._remember_card = None

    def _save_profile(self) -> None:
        if not self._persist:
            return
        try:
            save_profile(self.profile)
        except OSError as exc:
            log.warning("Could not save the applicant profile: %s", exc)
            self.panel.show_status(f"Couldn't save your applicant profile: {exc}", error=True, timeout_ms=10000)

    def _on_apply_failed(self, message: str, browser_closed: bool) -> None:
        self.panel.handle.set_busy(self.streamer.busy)
        review, remember, live = self._review_card, self._remember_card, self._live_card
        if review is not None and isValid(review) and review.state == "busy":
            review.resolve(f"Couldn't fill it in: {message}")
            self._review_card = None
        if live is not None and isValid(live) and live.state != "closed":
            live.finish("Couldn't fill in the application", message)
            self._live_card = None
        if remember is not None and isValid(remember) and remember.state == "busy":
            remember.nothing(message)
        if browser_closed:
            self._offer_browser(message)
            return
        self.panel.show_status(message, error=True, timeout_ms=12000)

    def _offer_browser(self, reason: str) -> None:
        """Autofill has no browser to work in: offer to set it up in the user's own browser, or to open the application
        browser. Never a window the user didn't ask for."""
        if self._browser_card is not None and isValid(self._browser_card) and self._browser_card.state != "closed":
            self._browser_card.resolve("")
        set_up = self.bridge is not None and self.bridge.running
        reason = {NOT_OPEN: "", NO_PAGE: "Sidelight's own Chrome window is open, but no web page is open in it."}.get(
            reason, reason
        )
        card = BrowserCard(reason, set_up=set_up)
        card.setup_clicked.connect(lambda c=card: self._setup_from(c))
        card.open_clicked.connect(lambda c=card: self._open_browser_from(c))
        card.cancelled.connect(lambda c=card: c.resolve("Not now."))
        self._browser_card = card
        self._apply_message("Sidelight · autofill", "First, choose where Autofill works:", card)
        self.panel.show_status("Choose where Autofill works first.", timeout_ms=10000)

    def _open_browser_from(self, card: BrowserCard) -> None:
        card.busy("Opening the application browser…")
        self.open_apply_browser()

    def _setup_from(self, card: BrowserCard) -> None:
        card.resolve("Setting Autofill up in your browser: see below.")
        if card is self._browser_card:
            self._browser_card = None
        self.setup_extension()

    # ---- Autofill in the user's own browser (Sidelight's extension) ----------------------------------------------

    def setup_extension(self, *, in_chat: bool = True) -> None:
        """Set Autofill up in the user's own browser: Sidelight's extension into the settings folder, and the native
        messaging host it reaches Sidelight through for each Chromium browser; then say how to load the extension
        (Sidelight can't open chrome://extensions itself)."""
        setup = HostSetup()
        try:
            browsers = setup.install()
        except OSError as exc:
            log.warning("Couldn't set Autofill up in the browser: %s", exc)
            self.panel.show_status(f"Couldn't set Autofill up in your browser: {exc}", error=True, timeout_ms=12000)
            return
        self._start_bridge()
        missing = "" if browsers else (
            "Sidelight didn't find Chrome, Edge, Brave, Chromium or Arc on this computer. Install one and open it once, "
            "then set Autofill up again."
        )
        self._update_extension_status(missing)
        link = self.bridge.best() if self.bridge is not None else None
        if not in_chat:
            if missing:
                self.panel.show_status(missing, error=True, timeout_ms=12000)
            return
        if link is not None:
            self.panel.show_status(
                f"Autofill works in {link.browser or 'your browser'} already: Sidelight's extension is connected.",
                timeout_ms=10000,
            )
            return
        old = self._extension_card
        if old is not None and isValid(old) and old.state != "closed":
            old.resolve("")
        card = ExtensionCard(str(setup.extension_dir), browsers)
        card.show_clicked.connect(lambda: privacy.reveal(setup.extension_dir))
        card.closed_clicked.connect(lambda c=card: c.resolve("The steps are in Settings → Apply too."))
        self._extension_card = card
        self._apply_message(
            "Sidelight · autofill",
            "Sidelight has set up its side. Now load Sidelight's extension in your browser, once: it lets Autofill read "
            "and fill in the tab you're looking at, and talks only to Sidelight on this computer.",
            card,
        )
        self.panel.chat.scroll_to_bottom()

    def remove_extension(self) -> None:
        """Take Autofill in the user's browser away: the host from every browser, the extension's folder; Sidelight
        stops waiting for the extension."""
        try:
            HostSetup().uninstall()
        except OSError as exc:
            log.warning("Couldn't remove Autofill in the browser: %s", exc)
            self.panel.show_status(f"Couldn't remove Autofill in your browser: {exc}", error=True, timeout_ms=12000)
            self._update_extension_status()
            return
        if self.bridge is not None:
            self.bridge.stop()
        self._update_extension_status()
        self.panel.show_status(
            "Removed Autofill in your browser. Remove Sidelight's extension in chrome://extensions too.", timeout_ms=12000
        )

    def _start_bridge(self) -> None:
        if self.bridge is None or self.bridge.running:
            return
        try:
            self.bridge.start()
        except OSError as exc:
            log.warning("Couldn't wait for Sidelight's browser extension: %s", exc)

    def _on_extension_refreshed(self, installed: object, error: BaseException | None) -> None:
        """At start: Sidelight's side of Autofill in the browser was set up again, when it's set up."""
        if error is not None:
            log.warning("Couldn't refresh Autofill in the browser: %s", error)
        if installed and not self._tidied:
            self._start_bridge()

    def _extension_state(self) -> tuple[str, str]:
        link = self.bridge.best() if self.bridge is not None else None
        if link is not None:
            text = f"Connected: Sidelight's extension in {link.browser or 'your browser'}."
            if link.version and link.version != bundled_manifest().get("version"):
                text += " Reload it in chrome://extensions to update it."
            return "connected", text
        if HostSetup().installed():
            return "waiting", (
                "Set up on this computer, waiting for the extension: load it in your browser once (below), and keep "
                "the browser open."
            )
        return "off", "Not set up."

    def _update_extension_status(self, problem: str = "") -> None:
        """Settings → Apply says whether Autofill works in the user's browser (or, when it's not set up, ``problem``)."""
        dialog = self._settings_dialog
        if dialog is not None and isValid(dialog):
            state, text = self._extension_state()
            if problem and state == "off":
                text = problem
            dialog.apply_editor.set_extension_state(state, text, str(HostSetup().extension_dir))

    def _on_extension_changed(self) -> None:
        self._update_extension_status()
        link = self.bridge.best() if self.bridge is not None else None
        card = self._extension_card
        if link is not None and card is not None and isValid(card) and card.state != "closed":
            card.connected(link.browser)
            self._extension_card = None
            self.panel.show_status(f"Sidelight's extension is connected in {link.browser or 'your browser'}.")

    def _autofill_from_browser(self) -> None:
        """Sidelight's button in the browser's toolbar: Autofill that tab (the panel comes out for the review, leaving
        the browser in front)."""
        if self.panel.is_collapsed:
            self.panel.expand(activate=False, focus_input=False)
        self.autofill()

    def open_apply_browser(self) -> None:
        """Start the application browser (Autofill works in it), or bring it forward when it's open."""
        self.panel.show_status("Opening the application browser…", timeout_ms=30000)
        self.apply.open_browser()

    def _on_apply_browser_opened(self, error: str) -> None:
        text = error or (
            "The application browser is open. Sign in to the job site there, open the application, then click Autofill."
        )
        card = self._browser_card
        if card is not None and isValid(card) and card.state == "busy":
            if error:
                card.reopen(error)
            else:
                card.resolve(text)
                self._browser_card = None
        if self._settings_dialog is not None and isValid(self._settings_dialog):
            self._settings_dialog.apply_editor.set_browser_status(text)
        self.panel.show_status(text, error=bool(error), timeout_ms=12000)

    # ---- settings ------------------------------------------------------------------------------------------------

    def open_settings(self, tab: str = "") -> None:
        """Open Settings (in front, beside the panel), on ``tab`` when given (e.g. "Voice")."""
        if self._settings_dialog is not None:
            if tab:
                self._settings_dialog.show_tab(tab)
            self._bring_to_front(self._settings_dialog)
            return
        self.hotkeys.stop()  # let the shortcut editors receive key combinations
        if self.panel.is_collapsed:
            self.panel.expand(focus_input=False)
        dialog = SettingsDialog(self.settings, self.secrets, self.panel, profile=self.profile)
        self._kept_since_settings = []
        if tab:
            dialog.show_tab(tab)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(lambda code: self._on_settings_closed(dialog, code))
        dialog.history_erase_requested.connect(self.delete_history)
        dialog.apply_browser_requested.connect(self.open_apply_browser)
        dialog.restart_requested.connect(self.restart)
        dialog.extension_setup_requested.connect(lambda: self.setup_extension(in_chat=False))
        dialog.extension_remove_requested.connect(self.remove_extension)
        self._settings_dialog = dialog
        self._update_extension_status()
        attach_to(dialog, self.panel)  # owned by the panel, so it opens (and stays) in front of it
        screen = self.panel.current_screen() or QGuiApplication.primaryScreen()
        place_beside(dialog, self.panel.geometry_for(1.0), screen, self.panel.side)
        open_beside(dialog, self.panel)
        self._bring_to_front(dialog)

    @staticmethod
    def _bring_to_front(window) -> None:
        window.raise_()
        window.activateWindow()
        if QGuiApplication.platformName() in ("windows", "cocoa"):
            desktop.force_foreground(desktop.native_id(window))

    def _on_settings_closed(self, dialog: SettingsDialog, code: int) -> None:
        self._settings_dialog = None
        kept, self._kept_since_settings = self._kept_since_settings, []
        if code == QDialog.DialogCode.Accepted:
            before = self.settings.history
            self.settings = dialog.result_settings()
            self._save()
            profile = dialog.result_profile()
            for learned in kept:  # learned while it was open: not lost to what it had
                apply_learned(profile, learned)
            if profile.to_dict() != self.profile.to_dict():
                self.profile = profile
                self._save_profile()
            self._apply_settings()
            if self._persist and before.screenshots and not self.settings.history.screenshots:
                run_async(self.history.drop_screenshots, lambda _result, _error: None, self)
            if self._persist and self.settings.history.keep_days != before.keep_days:
                self._tidy_history()
            if self.panel.history_open:
                self._load_history()  # what it says under the list may have changed
            if self.settings.provider == COPILOT:
                self.load_copilot_models()
        self._start_hotkeys()


def _count(results: list[FieldResult], noun: str) -> str:
    return f"{len(results)} {noun}{'s' if len(results) != 1 else ''}"


def _left_line(result: FieldResult) -> str:
    line = f"- {result.label}" + (" (required)" if result.required else "")
    return line + (f": {result.detail}" if result.status == FAILED and result.detail else "")


def leave_event_loop() -> None:
    """End the event loop, and with it Sidelight. On a Mac not through AppKit's terminate:, which an open sheet
    (Settings, on the panel) refuses; and, as QApplication.quit() does, only from inside the loop."""
    if BACKEND != "macos":
        QApplication.quit()
    elif QThread.currentThread().loopLevel():
        QApplication.exit(0)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="sidelight", description="A helper at the side of your screen: talk to it and show it things."
    )
    parser.add_argument("--demo", action="store_true", help="use the offline demo model (nothing is saved)")
    parser.add_argument("--collapsed", action="store_true", help="start tucked away at the screen edge")
    parser.add_argument("--no-hotkeys", action="store_true", help="do not register global hotkeys")
    parser.add_argument(
        "--quit",
        action="store_true",
        help="ask the Sidelight that's running to close (it tidies up first), and exit once it has",
    )
    parser.add_argument(
        "--permissions",
        action="store_true",
        help="a Mac: open Settings → Permissions, to give Sidelight what macOS asks for (in the Sidelight that's "
        "running, or as it starts)",
    )
    parser.add_argument(
        "--self-test",
        nargs="?",
        const="",
        default=None,
        metavar="REPORT",
        help="check that everything Sidelight needs loads, write the result to REPORT (or print it), then exit",
    )
    parser.add_argument("--version", action="version", version=f"Sidelight {__version__}")
    return parser.parse_args(argv)


def setup_logging() -> None:
    for name in ("stdout", "stderr"):  # pythonw / the gui launcher have no console; give libraries a sink
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
    log_dir = app_home() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        RotatingFileHandler(log_dir / "sidelight.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    ]
    if sys.stderr is not None and not getattr(sys.stderr, "name", "") == os.devnull:
        handlers.append(logging.StreamHandler())
    for handler in handlers:
        handler.addFilter(LogFilter())  # secrets never reach the log
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers)

    def excepthook(exc_type, exc, tb) -> None:
        logging.getLogger("sidelight").critical("Unhandled exception", exc_info=(exc_type, exc, tb))

    sys.excepthook = excepthook
    crash.install(log_dir)


def apply_theme(app: QApplication, theme: str = "light") -> None:
    """Activate a theme (light | dark | system) for the whole application."""
    hints = app.styleHints()
    if theme == "system" and hasattr(hints, "unsetColorScheme"):
        hints.unsetColorScheme()  # first: on a Mac the system's appearance is read from Qt
    palette = set_theme(theme)
    if theme != "system" and hasattr(hints, "setColorScheme"):  # native bits (spin arrows…) in step with our palette
        hints.setColorScheme(Qt.ColorScheme.Light if palette.name == "light" else Qt.ColorScheme.Dark)
    app.setFont(ui_font(10))
    arrow = write_glyph_file("chevron_down", palette.text_dim, 10, app_home() / "cache")
    app.setStyleSheet(stylesheet(combo_arrow=arrow))


def run(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    args = _parse_args(argv[1:])
    moved_from = migrate_legacy_home()  # before the log goes into the settings folder
    setup_logging()
    if moved_from is not None:
        log.info("Brought the settings over from %s", moved_from)
    desktop.set_app_user_model_id("Sidelight.Desktop")
    app = QApplication(argv[:1])
    desktop.prepare_app(app)
    app.setApplicationName("Sidelight")
    app.setApplicationDisplayName("Sidelight")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(app_icon())
    instance_name = f"Sidelight-{getpass.getuser()}"
    if args.quit:  # returns once it has closed (or 20 s later)
        return 0 if send(instance_name, QUIT) and wait_until_gone(instance_name) else 1
    if args.self_test is not None:
        from sidelight.self_test import run_self_test

        return run_self_test(Path(args.self_test) if args.self_test else None)

    if BACKEND == "macos" and not os.environ.get("TERM_PROGRAM"):  # started from the Finder, not a Terminal
        from sidelight.platform.posix import adopt_login_path

        added = adopt_login_path()
        log.info("PATH: %d folder(s) of the login shell's added", len(added))
    instance = SingleInstance(instance_name)
    if not instance.acquire(PERMISSIONS if args.permissions else SHOW) and not _start_anyway(instance):
        return 0
    unexpected = crash.begin_session(app_home())
    if unexpected:
        log.warning("The last session ended unexpectedly (a crash, Task Manager or the PC going off)")
    app.aboutToQuit.connect(lambda: crash.end_session(app_home()))
    app.commitDataRequest.connect(lambda _manager: crash.end_session(app_home()))  # Windows is signing out

    settings = Settings.load()
    apply_theme(app, settings.panel.theme)
    if args.demo:
        settings.provider, settings.model = "demo", "demo"
    if args.collapsed:
        settings.panel.start_collapsed = True
    controller = SidelightApp(
        settings,
        SecretStore(),
        enable_hotkeys=not args.no_hotkeys,
        persist=not args.demo,
        discover_copilot=not args.demo,
        enable_bridge=True,
    )
    instance.can_hand_over = controller.can_hand_over
    if BACKEND == "macos":
        app.aboutToQuit.connect(controller.tidy_up)
    desktop.on_reopen(lambda: controller.on_instance_message(SHOW))  # a Mac: Sidelight.app opened again
    desktop.on_quit(controller.quit)  # a Mac: Quit & Reopen, logging out

    def on_message(message: str) -> None:
        controller.on_instance_message(message)
        if message == HANDOVER:  # quit has let go of the hotkeys and the Copilot runtime: the one waiting can start
            crash.end_session(app_home())
            instance.close()

    instance.message_received.connect(on_message)
    controller.start()
    if args.permissions:
        controller.show_permissions()
    if unexpected:
        controller.panel.show_status(
            "Sidelight closed unexpectedly last time. If it keeps happening, save a support report in Settings → "
            "Privacy and send it along.",
            timeout_ms=20000,
        )
    origin = sys.executable if getattr(sys, "frozen", False) else f"source in {Path(__file__).resolve().parent}"
    log.info(
        "Sidelight %s started from %s, build %s (provider=%s, model=%s)",
        __version__, origin, instance.build, settings.provider, settings.model,
    )
    return app.exec()


def _start_anyway(instance: SingleInstance) -> bool:
    """A start found a Sidelight running that didn't make way for it. True when this one starts after all: the one
    running is from before Sidelight could hand over (it didn't answer), and the user chose to close it."""
    if instance.reply == BUSY:
        log.info("Another build of Sidelight is running and busy: it says so in its panel")
        return False
    if instance.reply == HANDING_OVER:
        log.warning("The Sidelight running said it would close for this one, and hasn't yet")
        QMessageBox.information(
            None, "Sidelight", "The Sidelight that was running is still closing. Start Sidelight again in a moment."
        )
        return False
    if instance.reply:
        log.info("Sidelight is already running; asked it to show itself")
        return False
    log.info("An earlier Sidelight is running (it didn't answer); asking whether to close it")
    answer = QMessageBox.question(
        None,
        "Sidelight is already running",
        "An earlier Sidelight is still running, so this one didn't start.\n\nClose that one and start this one? It "
        "closes the way it does when you quit it.",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.Yes,
    )
    if answer != QMessageBox.StandardButton.Yes:
        return False
    if instance.take_over():
        log.info("Closed the earlier Sidelight to start this one")
        return True
    QMessageBox.warning(
        None,
        "Sidelight",
        f"The Sidelight that's running didn't close. Quit it from its {TRAY} (or end it in {TASK_MANAGER}), then "
        "start Sidelight again.",
    )
    return False
