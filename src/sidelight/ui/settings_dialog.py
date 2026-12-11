"""Settings dialog: model providers, panel behaviour, capture, voice, hotkeys and instructions."""

from __future__ import annotations

import contextlib
import copy
import os
import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from sidelight import privacy
from sidelight.apply.browser import browser_dir
from sidelight.apply.extension import EXTENSION_FOLDER, HOST_FOLDER
from sidelight.apply.profile import Profile, load_profile, profile_path
from sidelight.apply.wire import BRIDGE_FILE
from sidelight.chat.history import history_dir
from sidelight.config import (
    DEFAULT_SYSTEM_PROMPT,
    MAX_KEEP_DAYS,
    MAX_STEP_MS,
    ProviderSettings,
    SecretStore,
    Settings,
    settings_path,
)
from sidelight.llm.registry import KIND_LABELS, PROVIDER_CLASSES, resolve_api_key
from sidelight.llm.types import Message
from sidelight.platform import BACKEND, COMPUTER, DEFAULT_MIC, KEY_STORE
from sidelight.platform.hotkeys import (
    HotkeyError,
    from_key_sequence,
    hotkey_label,
    parse_hotkey,
    shortcut_label,
    to_key_sequence,
)
from sidelight.ui.async_call import run_async
from sidelight.ui.composer import LevelMeter
from sidelight.ui.environments_editor import EnvironmentsEditor
from sidelight.ui.panel import screen_id, screen_label, screens_left_to_right
from sidelight.ui.permissions_page import PermissionsPage
from sidelight.ui.profile_editor import ProfileEditor
from sidelight.ui.theme import THEME_CHOICES
from sidelight.voice.audio import Recorder, default_microphone, meter_level, microphones
from sidelight.voice.whisper import LANGUAGES as WHISPER_LANGUAGES
from sidelight.voice.whisper import MODELS as WHISPER_MODELS

HOTKEY_LABELS = {
    "point": "Capture what's under the mouse",
    "region": "Take a screenshot (screenshot bar)",
    "fill": "Fill the text field under the mouse",
    "agent": "Do a task in the window in front",
    "dictate": "Start / stop dictation",
    "toggle": "Show / tuck away the panel",
}
CONFIRM_CHOICES = {  # AgentSettings.confirm
    "risky": "Before risky steps (sending, buying, deleting, …)",
    "all": "Before every step that changes something",
}
STEP_CHOICES = {  # AgentSettings.step_ms
    500: "0.5 s (quick)",
    1000: "1 s",
    2000: "2 s (easy to follow)",
    3000: "3 s",
    5000: "5 s (slowest)",
}
MIC_TEST_MS = 20000
MAKE_ROOM_CHOICES = {  # CaptureSettings.make_room
    "ask": "Ask before making it smaller",
    "always": "Make it smaller without asking",
    "never": "Leave it as it is",
}


class MicTest(QObject):
    """Listens on a microphone for a little while, only to show its level (nothing is kept)."""

    level = Signal(float)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._recorder: Recorder | None = None

    @property
    def running(self) -> bool:
        return self._recorder is not None

    def start(self, device: str) -> str:
        """Listen on ``device`` ("" = the Windows default); returns an error message, or ""."""
        self.stop()
        recorder = Recorder(lambda value: self.level.emit(meter_level(value)), device, keep=False)
        try:
            recorder.start()
        except Exception as exc:  # noqa: BLE001 - no PortAudio, device busy or unplugged, privacy setting
            return f"Couldn't open the microphone ({exc})."
        self._recorder = recorder
        return ""

    def stop(self) -> None:
        recorder, self._recorder = self._recorder, None
        if recorder is not None:
            with contextlib.suppress(Exception):
                recorder.stop()


def _percent_slider(value: float, minimum: int = 20) -> QSlider:
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(minimum, 100)
    slider.setValue(round(value * 100))
    return slider


def _spin(value: int, lo: int, hi: int, step: int = 1, suffix: str = "") -> QSpinBox:
    spin = QSpinBox()
    spin.setRange(lo, hi)
    spin.setSingleStep(step)
    spin.setValue(value)
    if suffix:
        spin.setSuffix(suffix)
    return spin


class SettingsDialog(QDialog):
    history_erase_requested = Signal()  # Privacy → Delete my history (the app clears the chat, conversations and logs)
    apply_browser_requested = Signal()  # Apply → Open application browser
    restart_requested = Signal()  # Permissions → Restart Sidelight (a Mac), once the settings are saved
    extension_setup_requested = Signal()  # Apply → Use Autofill in my own browser
    extension_remove_requested = Signal()  # Apply → Remove (Autofill in my own browser)

    def __init__(
        self, settings: Settings, secrets: SecretStore, parent: QWidget | None = None, *, profile: Profile | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Sidelight settings")
        self.setMinimumWidth(720)
        self._settings = copy.deepcopy(settings)
        self._profile = copy.deepcopy(profile) if profile is not None else load_profile()
        self._secrets = secrets
        self._pending_keys: dict[str, str | None] = {}
        self._current_pid: str | None = None

        tabs = QTabWidget()
        self.tabs = tabs
        tabs.addTab(self._build_model_tab(), "Model")
        tabs.addTab(self._build_panel_tab(), "Panel")
        tabs.addTab(self._build_capture_tab(), "Capture")
        tabs.addTab(self._build_voice_tab(), "Voice")
        tabs.addTab(self._build_agent_tab(), "Do it")
        self.environments = EnvironmentsEditor(self._settings.environments, self._settings.environment, secrets)
        tabs.addTab(self.environments, "Environments")
        self.apply_editor = ProfileEditor(self._profile, live=self._settings.autofill.live)
        self.apply_editor.browser_requested.connect(self.apply_browser_requested)
        self.apply_editor.extension_setup_requested.connect(self.extension_setup_requested)
        self.apply_editor.extension_remove_requested.connect(self.extension_remove_requested)
        tabs.addTab(self.apply_editor, "Apply")
        tabs.addTab(self._build_hotkey_tab(), "Hotkeys")
        tabs.addTab(self._build_prompt_tab(), "Instructions")
        tabs.addTab(self._build_privacy_tab(), "Privacy")
        self.permissions_page: PermissionsPage | None = None
        if BACKEND == "macos":
            self.permissions_page = PermissionsPage()
            self.permissions_page.restart_requested.connect(self._save_and_restart)
            tabs.addTab(self.permissions_page, "Permissions")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addWidget(buttons)

    def result_settings(self) -> Settings:
        return self._settings

    def result_profile(self) -> Profile:
        """The applicant profile as edited in Apply (as it was, unless the dialog was saved)."""
        return self._profile

    def _save_and_restart(self) -> None:
        """Permissions → Restart Sidelight: what changed here is saved first, as with Save (unless something can't
        be, which it says as Save does)."""
        self._on_save()
        if self.result() == QDialog.DialogCode.Accepted:
            self.restart_requested.emit()

    def show_tab(self, name: str) -> None:
        """Switch to the tab called ``name`` (e.g. "Voice")."""
        for index in range(self.tabs.count()):
            if self.tabs.tabText(index) == name:
                self.tabs.setCurrentIndex(index)
                return

    # ---- model tab -------------------------------------------------------------------------------------------

    def _build_model_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.provider_combo = QComboBox()
        for pid, provider in self._settings.providers.items():
            self.provider_combo.addItem(provider.label or pid, pid)
        form.addRow("Provider", self.provider_combo)
        self.kind_label = QLabel()
        self.kind_label.setObjectName("Dim")
        form.addRow("Type", self.kind_label)
        self.url_edit = QLineEdit()
        self.url_label = QLabel("Endpoint URL")
        form.addRow(self.url_label, self.url_edit)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.clear_key = QPushButton("Forget saved key")
        self.clear_key.clicked.connect(self._forget_key)
        key_row = QHBoxLayout()
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.clear_key)
        self.key_label = QLabel("API key")
        form.addRow(self.key_label, key_row)
        self.entra_check = QCheckBox("Sign in with Microsoft Entra ID when there is no key (az login, VS Code, …)")
        form.addRow("", self.entra_check)
        self.version_edit = QLineEdit()
        form.addRow("API version", self.version_edit)
        self.models_edit = QPlainTextEdit()
        self.models_edit.setPlaceholderText("One model (Azure: deployment name) per line; the first is the default")
        self.models_edit.setFixedHeight(110)
        form.addRow("Models", self.models_edit)
        actions = QHBoxLayout()
        self.fetch_button = QPushButton("Fetch models")
        self.fetch_button.clicked.connect(self._fetch_models)
        self.test_button = QPushButton("Test connection")
        self.test_button.clicked.connect(self._test_connection)
        actions.addWidget(self.fetch_button)
        actions.addWidget(self.test_button)
        actions.addStretch(1)
        form.addRow("", actions)
        self.model_status = QLabel()
        self.model_status.setTextFormat(Qt.TextFormat.PlainText)  # quotes what the endpoint said
        self.model_status.setWordWrap(True)
        self.model_status.setObjectName("Dim")
        self.model_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("", self.model_status)
        note = QLabel(f"API keys and tokens are stored in {KEY_STORE}, never in the settings file.")
        note.setObjectName("Faint")
        note.setWordWrap(True)
        form.addRow("", note)

        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        index = max(0, self.provider_combo.findData(self._settings.provider))
        self.provider_combo.setCurrentIndex(index)
        self._on_provider_changed(index)
        return page

    def _on_provider_changed(self, _index: int) -> None:
        if self._current_pid is not None:
            self._store_provider_form(self._current_pid)
        pid = self.provider_combo.currentData()
        self._current_pid = pid
        provider = self._settings.providers[pid]
        self.kind_label.setText(KIND_LABELS.get(provider.kind, provider.kind))
        is_demo, is_azure, is_copilot = provider.kind == "demo", provider.kind == "azure", provider.kind == "copilot"
        self.url_label.setText("Copilot CLI path" if is_copilot else "Endpoint URL")
        self.key_label.setText("GitHub token" if is_copilot else "API key")
        self.url_edit.setText(provider.base_url)
        if is_copilot:
            self.url_edit.setPlaceholderText("Optional. Empty: use the installed `copilot`, or download it automatically")
        else:
            self.url_edit.setPlaceholderText(
                "https://<resource>.openai.azure.com  or  …/openai/v1" if is_azure else "https://…/v1"
            )
        self.key_edit.clear()
        _key, source = resolve_api_key(pid, provider, self._secrets)
        if self._pending_keys.get(pid) is None and pid in self._pending_keys:
            source = ""
        if is_copilot:
            hint = f"Using token {source}" if source else "Optional. Empty: use your GitHub CLI sign-in (gh auth login)"
        elif source:
            hint = f"Using key {source}"
        else:
            hint = f"Paste a key, or set ${provider.api_key_env}" if provider.api_key_env else "Optional"
        self.key_edit.setPlaceholderText(hint)
        self.key_edit.setToolTip(
            "Safest: a fine-grained token with only the Copilot Requests permission (GitHub → Settings → Developer "
            "settings → Fine-grained tokens). Your GitHub CLI sign-in works too, but its token can also reach your "
            "repositories."
            if is_copilot
            else ""
        )
        self.entra_check.setChecked(provider.use_entra_id)
        self.version_edit.setText(provider.api_version)
        self.models_edit.setPlainText("\n".join(provider.models))
        for widget in (self.url_edit, self.key_edit, self.clear_key, self.models_edit, self.fetch_button, self.test_button):
            widget.setEnabled(not is_demo)
        self.entra_check.setVisible(is_azure)
        self.version_edit.setEnabled(is_azure)
        self.model_status.clear()

    def _store_provider_form(self, pid: str) -> None:
        provider = self._settings.providers[pid]
        if provider.kind == "demo":
            return
        provider.base_url = self.url_edit.text().strip()
        provider.use_entra_id = self.entra_check.isChecked()
        provider.api_version = self.version_edit.text().strip()
        provider.models = [line.strip() for line in self.models_edit.toPlainText().splitlines() if line.strip()]
        typed = self.key_edit.text().strip()
        if typed:
            self._pending_keys[pid] = typed

    def _forget_key(self) -> None:
        if self._current_pid:
            self._pending_keys[self._current_pid] = None
            self.key_edit.clear()
            self.key_edit.setPlaceholderText("Saved key will be removed when you click Save")

    def _form_provider(self):
        pid = self._current_pid
        self._store_provider_form(pid)
        provider = copy.deepcopy(self._settings.providers[pid])
        if self._pending_keys.get(pid):
            key = self._pending_keys[pid]
        elif pid in self._pending_keys:  # saved key is being forgotten; the environment variable still applies
            key = os.environ.get(provider.api_key_env) if provider.api_key_env else None
        else:
            key = resolve_api_key(pid, provider, self._secrets)[0]
        return PROVIDER_CLASSES[provider.kind](pid, provider, key), provider

    def _fetch_models(self) -> None:
        provider, _settings = self._form_provider()
        self.model_status.setText("Fetching models…")
        self.fetch_button.setEnabled(False)

        def done(models, error) -> None:
            self.fetch_button.setEnabled(True)
            if error is not None:
                self.model_status.setText(f"Could not list models: {error}")
            elif not models:
                self.model_status.setText("The endpoint returned no models.")
            else:
                self._settings.providers[self._current_pid].model_names.update(provider.settings.model_names)
                current = [m for m in self.models_edit.toPlainText().splitlines() if m.strip()]
                merged = current + [m for m in models if m not in current]
                self.models_edit.setPlainText("\n".join(merged))
                self.model_status.setText(f"Found {len(models)} models. Reorder so your favourite is first.")

        run_async(provider.list_models, done, self)

    def _test_connection(self) -> None:
        provider, settings = self._form_provider()
        model = settings.models[0] if settings.models else ""
        self.model_status.setText(f"Sending a test message to {model or '(no model)'}…")
        self.test_button.setEnabled(False)

        def call() -> str:
            messages = [Message("user", "Reply with exactly: OK")]
            return "".join(provider.stream_chat(messages, model)).strip()

        def done(reply, error) -> None:
            self.test_button.setEnabled(True)
            if error is not None:
                self.model_status.setText(f"✗ {error}")
            else:
                self.model_status.setText(f"✓ Connected. {model} replied: {reply[:120]!r}")

        run_async(call, done, self)

    # ---- other tabs ------------------------------------------------------------------------------------------

    def _build_panel_tab(self) -> QWidget:
        p = self._settings.panel
        page = QWidget()
        form = QFormLayout(page)
        self.theme_combo = QComboBox()
        for key, label in THEME_CHOICES.items():
            self.theme_combo.addItem(label, key)
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(p.theme)))
        form.addRow("Theme", self.theme_combo)
        self.display_combo = QComboBox()
        self.display_combo.addItem("Follow the mouse", "")
        for screen in screens_left_to_right():
            self.display_combo.addItem(screen_label(screen), screen_id(screen))
        if p.display and self.display_combo.findData(p.display) < 0:
            self.display_combo.addItem(f"{p.display} (not connected)", p.display)
        self.display_combo.setCurrentIndex(
            0 if p.follow_cursor_screen else max(0, self.display_combo.findData(p.display))
        )
        self.display_combo.setToolTip("Tip: you can also drag the panel's header to another screen or edge")
        form.addRow("Show Sidelight on", self.display_combo)
        self.side_combo = QComboBox()
        self.side_combo.addItem("Right edge", "right")
        self.side_combo.addItem("Left edge", "left")
        self.side_combo.setCurrentIndex(1 if p.side == "left" else 0)
        form.addRow("Dock to", self.side_combo)
        self.width_spin = _spin(p.width, 320, 1200, 10, " px")
        self.peek_spin = _spin(p.peek, 8, 80, 1, " px")
        self.auto_hide_check = QCheckBox("Slide away when I'm working elsewhere")
        self.auto_hide_check.setChecked(p.auto_hide)
        self.delay_spin = _spin(p.auto_hide_delay_ms, 300, 30000, 250, " ms")
        self.idle_slider = _percent_slider(p.idle_opacity)
        self.collapsed_slider = _percent_slider(p.collapsed_opacity)
        self.alpha_slider = _percent_slider(p.background_alpha / 255, 40)
        self.start_collapsed_check = QCheckBox("Start tucked away")
        self.start_collapsed_check.setChecked(p.start_collapsed)
        form.addRow("Panel width", self.width_spin)
        form.addRow("Visible edge when tucked away", self.peek_spin)
        form.addRow("", self.auto_hide_check)
        form.addRow("Auto-hide after", self.delay_spin)
        form.addRow("Opacity when idle", self.idle_slider)
        form.addRow("Opacity when tucked away", self.collapsed_slider)
        form.addRow("Background opacity", self.alpha_slider)
        form.addRow("", self.start_collapsed_check)
        return page

    def _build_capture_tab(self) -> QWidget:
        c = self._settings.capture
        page = QWidget()
        form = QFormLayout(page)
        self.auto_send_check = QCheckBox("Ask instantly: send screenshots to the agent right away")
        self.auto_send_check.setToolTip(
            "Off (default): screenshots are added to your message so you can add more before sending. "
            "Hold Shift while finishing a capture to do the opposite for that capture."
        )
        self.auto_send_check.setChecked(c.auto_send)
        form.addRow("", self.auto_send_check)
        self.max_side_spin = _spin(c.max_image_side, 512, 4096, 64, " px")
        self.ui_text_check = QCheckBox("Send the text of pointed elements (read via accessibility APIs)")
        self.ui_text_check.setChecked(c.include_ui_text)
        self.ui_chars_spin = _spin(c.max_ui_text_chars, 500, 50000, 500, " chars")
        self.history_spin = _spin(c.images_in_history, 0, 20)
        self.exclude_check = QCheckBox("Hide Sidelight from all screenshots and screen sharing")
        self.exclude_check.setToolTip(
            "The panel, and the lines, notes and task bar Sidelight shows on the screen. Off: people watching your "
            "screen share (Teams, Zoom) or a recording see them. Sidelight's own screenshots never show them either way."
        )
        self.exclude_check.setChecked(c.exclude_panel_from_capture)
        form.addRow("Longest image side", self.max_side_spin)
        form.addRow("", self.ui_text_check)
        form.addRow("Max text per capture", self.ui_chars_spin)
        form.addRow("Keep images for the last", self.history_spin)
        form.addRow("", QLabel("user turns (older images are dropped to save tokens)"))
        form.addRow("", self.exclude_check)
        self.pages_check = QCheckBox("Read the whole web page when I capture a browser (adds its full text)")
        self.pages_check.setChecked(c.read_web_pages)
        self.page_chars_spin = _spin(c.max_page_chars, 5000, 400000, 5000, " chars")
        form.addRow("", self.pages_check)
        form.addRow("Max page text", self.page_chars_spin)
        self.room_combo = QComboBox()
        for value, label in MAKE_ROOM_CHOICES.items():
            self.room_combo.addItem(label, value)
        self.room_combo.setCurrentIndex(max(0, self.room_combo.findData(c.make_room)))
        self.room_combo.setToolTip(
            "Show where can only point at what's on show. When Sidelight's panel covers part of the window you pick "
            "(a full-screen browser, say), Sidelight can make that window smaller beside the panel; Done in the panel "
            "puts it back."
        )
        form.addRow("When Sidelight covers the window", self.room_combo)
        return page

    def _build_voice_tab(self) -> QWidget:
        v = self._settings.voice
        page = QWidget()
        form = QFormLayout(page)
        self.voice_model_combo = QComboBox()
        for key, label in WHISPER_MODELS.items():
            self.voice_model_combo.addItem(label, key)
        self.voice_model_combo.setCurrentIndex(max(0, self.voice_model_combo.findData(v.model)))
        self.voice_language_combo = QComboBox()
        for key, label in WHISPER_LANGUAGES.items():
            self.voice_language_combo.addItem(label, key)
        self.voice_language_combo.setCurrentIndex(max(0, self.voice_language_combo.findData(v.language)))
        self.auto_stop_check = QCheckBox("Stop listening when I pause")
        self.auto_stop_check.setChecked(v.auto_stop)
        self.pause_spin = QDoubleSpinBox()
        self.pause_spin.setRange(0.6, 6.0)
        self.pause_spin.setSingleStep(0.2)
        self.pause_spin.setDecimals(1)
        self.pause_spin.setSuffix(" s")
        self.pause_spin.setValue(v.pause_s)
        self.send_after_check = QCheckBox("Send the message right after dictating")
        self.send_after_check.setChecked(v.send_after)
        form.addRow("Speech model", self.voice_model_combo)
        form.addRow("Language", self.voice_language_combo)
        form.addRow("Microphone", self._build_mic_row(v.device))
        self.mic_note = QLabel("Click Test and speak: the bars move when Sidelight hears you.")
        self.mic_note.setTextFormat(Qt.TextFormat.PlainText)  # errors name the device
        self.mic_note.setObjectName("Faint")
        self.mic_note.setWordWrap(True)
        form.addRow("", self.mic_note)
        form.addRow("", self.auto_stop_check)
        form.addRow("Pause length", self.pause_spin)
        form.addRow("", self.send_after_check)
        note = QLabel(
            f"Speech is transcribed on {COMPUTER} with Whisper; audio never leaves your computer. "
            "A model is downloaded once on first use."
        )
        note.setObjectName("Faint")
        note.setWordWrap(True)
        form.addRow("", note)
        return page

    def _build_mic_row(self, device: str) -> QWidget:
        self.mic_combo = QComboBox()
        default = default_microphone()
        self.mic_combo.addItem(f"{DEFAULT_MIC} ({default})" if default else DEFAULT_MIC, "")
        for mic in microphones():
            self.mic_combo.addItem(mic.label, mic.name)
        if device and self.mic_combo.findData(device) < 0:
            self.mic_combo.addItem(f"{device} (not connected)", device)
        self.mic_combo.setCurrentIndex(max(0, self.mic_combo.findData(device)))
        self.mic_meter = LevelMeter()
        self.mic_test_button = QPushButton("Test")
        self.mic_test_button.setCheckable(True)
        self.mic_test_button.setToolTip("Listen on this microphone for a few seconds and show its level")
        self._mic_test = MicTest(self)
        self._mic_test.level.connect(self.mic_meter.set_level)
        self._mic_timer = QTimer(self)
        self._mic_timer.setSingleShot(True)
        self._mic_timer.timeout.connect(lambda: self.mic_test_button.setChecked(False))
        self.mic_test_button.toggled.connect(self._on_mic_test)
        self.mic_combo.currentIndexChanged.connect(
            lambda _index: self._on_mic_test(True) if self.mic_test_button.isChecked() else None
        )
        self.finished.connect(lambda _result: self._stop_mic_test())
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.mic_combo, 1)
        layout.addWidget(self.mic_meter)
        layout.addWidget(self.mic_test_button)
        return row

    def _on_mic_test(self, on: bool) -> None:
        if not on:
            self._stop_mic_test()
            return
        error = self._mic_test.start(self.mic_combo.currentData() or "")
        if error:
            self.mic_note.setText(error)
            self.mic_test_button.blockSignals(True)
            self.mic_test_button.setChecked(False)
            self.mic_test_button.blockSignals(False)
            return
        self.mic_note.setText("Listening… speak now. Pick the microphone whose bars move.")
        self._mic_timer.start(MIC_TEST_MS)

    def _stop_mic_test(self) -> None:
        self._mic_timer.stop()
        self._mic_test.stop()
        self.mic_meter.level = 0.0
        self.mic_meter.update()
        if self.mic_test_button.isChecked():
            self.mic_test_button.blockSignals(True)
            self.mic_test_button.setChecked(False)
            self.mic_test_button.blockSignals(False)
        self.mic_note.setText("Click Test and speak: the bars move when Sidelight hears you.")

    def _build_agent_tab(self) -> QWidget:
        a = self._settings.agent
        page = QWidget()
        form = QFormLayout(page)
        intro = QLabel(
            "Do it: Sidelight does a task for you in one app window, step by step, and shows each step on that window. "
            "Start it with the Do it button next to Send, or with its hotkey in the app you want it to work in."
        )
        intro.setWordWrap(True)
        form.addRow(intro)
        self.confirm_combo = QComboBox()
        for value, label in CONFIRM_CHOICES.items():
            self.confirm_combo.addItem(label, value)
        self.confirm_combo.setCurrentIndex(max(0, self.confirm_combo.findData(a.confirm)))
        form.addRow("Ask me first", self.confirm_combo)
        self.agent_model_combo = QComboBox()
        _pid, provider = self._settings.active_provider()
        chat_model = self._settings.model or (provider.models[0] if provider.models else "")
        chat_name = provider.model_names.get(chat_model, chat_model)
        self.agent_model_combo.addItem(f"Same as the chat ({chat_name})" if chat_name else "Same as the chat", "")
        for model in provider.models:
            self.agent_model_combo.addItem(provider.model_names.get(model, model), model)
        if a.model and self.agent_model_combo.findData(a.model) < 0:
            self.agent_model_combo.addItem(a.model, a.model)  # chosen for another provider: kept as it is
        self.agent_model_combo.setCurrentIndex(max(0, self.agent_model_combo.findData(a.model)))
        self.agent_model_combo.setToolTip(
            "Every step waits for this model's answer: a faster one (e.g. a Sonnet, Haiku or Flash model) makes tasks "
            "much quicker; the largest models see small details best"
        )
        form.addRow("Model", self.agent_model_combo)
        self.step_combo = QComboBox()
        for ms, label in STEP_CHOICES.items():
            self.step_combo.addItem(label, ms)
        step = max(0, min(MAX_STEP_MS, a.step_ms))
        if self.step_combo.findData(step) < 0:  # another time (from an earlier version, or settings.json): kept
            self.step_combo.addItem(f"{step / 1000:g} s", step)
        self.step_combo.setCurrentIndex(self.step_combo.findData(step))
        self.step_combo.setToolTip(
            "How long each step stays on the screen before Sidelight does it: a line draws to the button or box it's "
            "about to use, which then pulses. Slower is easier to follow, and to show in a screen share; quicker "
            "finishes tasks sooner."
        )
        form.addRow("Show each step for", self.step_combo)
        self.steps_spin = _spin(a.max_steps, 1, 200, 5, " steps")
        form.addRow("Stop after", self.steps_spin)
        note = QLabel(
            "Esc or Stop ends a task at once. Sidelight never types into password fields, never works in other apps' "
            "windows or apps running as administrator, and never presses Windows-key shortcuts."
            if BACKEND != "macos"
            else "Esc or Stop ends a task at once. Sidelight never types into password fields, never works in other "
            "apps' windows, System Settings, Keychain Access or password managers, and never presses ⌘Space or "
            "⌘-shortcuts of its own."
        )
        note.setObjectName("Faint")
        note.setWordWrap(True)
        form.addRow("", note)
        c = self._settings.commands
        commands = QLabel("Commands")
        commands.setObjectName("Title")
        form.addRow(commands)
        self.run_check = QCheckBox("Offer Run on commands in replies (they run only after you've read and allowed them)")
        self.run_check.setChecked(c.enabled)
        form.addRow("", self.run_check)
        self.run_timeout_spin = _spin(c.timeout_s, 10, 3600, 30, " s")
        self.run_timeout_spin.setToolTip("A command still running after this long is stopped, with everything it started")
        form.addRow("Stop a command after", self.run_timeout_spin)
        run_note = QLabel(
            f"A command runs on {COMPUTER} as you (never as administrator), in the folder you pick, with the values "
            "of the environment in use. Its output goes to the model only when you send it."
            + (" On a Mac or Linux: zsh, bash or sh blocks, in your own shell; PowerShell and cmd run on Windows."
               if BACKEND != "windows" else "")
        )
        run_note.setObjectName("Faint")
        run_note.setWordWrap(True)
        form.addRow("", run_note)
        return page

    def _build_hotkey_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.hotkey_edits: dict[str, QKeySequenceEdit] = {}
        for action, label in HOTKEY_LABELS.items():
            # On a Mac, Qt names the Control key "Meta": the editor shows and records the keys the hotkey uses.
            edit = QKeySequenceEdit(QKeySequence(to_key_sequence(getattr(self._settings.hotkeys, action))))
            edit.setMaximumSequenceLength(1)
            edit.setAccessibleName(label)
            if hasattr(edit, "setClearButtonEnabled"):
                edit.setClearButtonEnabled(True)
                for clear in edit.findChildren(QAbstractButton):  # Qt's own ✕ in the box: give it a name to read
                    clear.setAccessibleName(f"Clear the hotkey: {label}")
            self.hotkey_edits[action] = edit
            form.addRow(label, edit)
        if BACKEND == "macos":
            text = (
                f"Hotkeys work system-wide, in every app. {hotkey_label('Ctrl+Alt')} (Control-Option) shortcuts "
                "rarely clash with Mac apps; one that another app (or macOS, like ⌃Space for input sources) uses "
                "can't be registered, and Sidelight says so when it starts."
            )
        else:
            text = (
                "Hotkeys work system-wide. Avoid Ctrl+Alt+letter combinations your keyboard layout uses for "
                "characters (AltGr), e.g. Ctrl+Alt+Q for @ on Turkish/German layouts."
            )
        note = QLabel(text)
        note.setObjectName("Faint")
        note.setWordWrap(True)
        form.addRow("", note)
        return page

    def _build_prompt_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Instructions sent to the model with every conversation:"))
        self.prompt_edit = QPlainTextEdit(self._settings.system_prompt)
        self.prompt_edit.setAccessibleName("Instructions")
        layout.addWidget(self.prompt_edit, 1)
        reset = QPushButton("Reset to default")
        reset.clicked.connect(lambda: self.prompt_edit.setPlainText(DEFAULT_SYSTEM_PROMPT))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(reset)
        layout.addLayout(row)
        return page

    def _build_privacy_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        heading = QLabel(f"What Sidelight keeps on {COMPUTER}")
        heading.setObjectName("Title")
        form.addRow(heading)

        def row(label: str, text: str = "") -> QLabel:
            value = QLabel(text)
            value.setTextFormat(Qt.TextFormat.PlainText)  # file paths and sizes, shown as written
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(label, value)
            return value

        self.chats_label = row("Chat history")
        self.conversations_label = row("Copilot runtime")
        row("Settings", f"{settings_path()}, with the values of your environments that aren't secret.")
        row("Applicant profile", f"{profile_path()}: what Autofill fills applications in from, and the answers it learned.")
        row("Application browser", f"{browser_dir()}: the browser profile Autofill works in (your sign-ins to job sites).")
        home = settings_path().parent
        row(
            "Browser extension",
            f"{home / EXTENSION_FOLDER} and {home / HOST_FOLDER}: Sidelight's extension and the helper your browser "
            f"starts for it, once you set Autofill up in your browser; {home / BRIDGE_FILE} while Sidelight runs.",
        )
        row("Keys and secrets", f"{KEY_STORE[0].upper()}{KEY_STORE[1:]}, never in a file.")
        self.logs_label = row("Logs")
        row("Speech models", "Downloaded once from Hugging Face to its cache in your user folder; nothing of yours is in them.")
        buttons = QHBoxLayout()
        open_folder = QPushButton("Open the folder")
        open_folder.clicked.connect(lambda: privacy.open_folder(settings_path().parent))
        self.erase_button = QPushButton("Delete my history…")
        self.erase_button.clicked.connect(self._ask_erase)
        buttons.addWidget(open_folder)
        buttons.addWidget(self.erase_button)
        buttons.addStretch(1)
        form.addRow("", buttons)
        self.privacy_note = QLabel()
        self.privacy_note.setObjectName("Dim")
        self.privacy_note.setTextFormat(Qt.TextFormat.PlainText)
        self.privacy_note.setWordWrap(True)
        form.addRow("", self.privacy_note)

        kept = QLabel("Chat history")
        kept.setObjectName("Title")
        form.addRow(kept)
        history = self._settings.history
        self.keep_history_check = QCheckBox(
            f"Keep my conversations on this computer, to open them again ({shortcut_label('Ctrl+H')})"
            if BACKEND == "macos"
            else "Keep my conversations on this PC, to open them again (Ctrl+H)"
        )
        self.keep_history_check.setChecked(history.enabled)
        form.addRow("", self.keep_history_check)
        self.keep_days_spin = _spin(history.keep_days, 0, MAX_KEEP_DAYS, suffix=" days")
        self.keep_days_spin.setSpecialValueText("Never: keep them until I delete them")
        self.keep_days_spin.setAccessibleName("Delete a conversation not used for")
        form.addRow("Delete one not used for", self.keep_days_spin)
        self.keep_shots_check = QCheckBox("Keep their screenshots too")
        self.keep_shots_check.setChecked(history.screenshots)
        form.addRow("", self.keep_shots_check)
        shots_note = QLabel(
            "Messages and replies are kept as text, with secrets hidden. Of what you attached, only the name is kept "
            "(“Notepad · Window”), unless you keep screenshots: they can show anything that was on your screen."
        )
        shots_note.setObjectName("Faint")
        shots_note.setWordWrap(True)
        form.addRow("", shots_note)
        for control in (self.keep_days_spin, self.keep_shots_check):
            control.setEnabled(history.enabled)
            self.keep_history_check.toggled.connect(control.setEnabled)

        sent = QLabel("Before anything is sent")
        sent.setObjectName("Title")
        form.addRow(sent)
        self.hide_secrets_check = QCheckBox("Hide passwords, keys, tokens and card numbers in text read from the screen")
        self.hide_secrets_check.setChecked(self._settings.capture.hide_secrets)
        form.addRow("", self.hide_secrets_check)
        note = QLabel(
            "Text from apps, web pages and commands is checked before it goes to the model, and to the log: what looks "
            "like a secret is replaced with [hidden: …]. Your environments' secret values are always hidden. "
            "Screenshots go as they are, so close what you don't want seen first."
        )
        note.setObjectName("Faint")
        note.setWordWrap(True)
        form.addRow("", note)

        support = QLabel("Support")
        support.setObjectName("Title")
        form.addRow(support)
        self.report_button = QPushButton("Save a support report…")
        self.report_button.clicked.connect(self._save_report)
        report_row = QHBoxLayout()
        report_row.addWidget(self.report_button)
        report_row.addStretch(1)
        form.addRow("", report_row)
        self.report_note = QLabel(
            "A zip with Sidelight's self-test, its logs and your settings (without environment values), for you to "
            "send to whoever helps you. Sidelight sends nothing itself."
        )
        self.report_note.setObjectName("Faint")
        self.report_note.setTextFormat(Qt.TextFormat.PlainText)
        self.report_note.setWordWrap(True)
        form.addRow("", self.report_note)
        self.refresh_privacy()
        return page

    def refresh_privacy(self) -> None:
        stored = privacy.stored()
        now = (
            f"Right now: {stored.conversations} on disk ({privacy.size_text(stored.conversation_bytes)})."
            if stored.conversations
            else "Right now: none on disk."
        )
        kept = (
            f"Right now: {stored.chats} conversation(s), {privacy.size_text(stored.chat_bytes)}."
            if stored.chats
            else "Right now: none."
        )
        self.chats_label.setText(f"Your conversations, to open again from the clock button: in {history_dir()}. {kept}")
        self.conversations_label.setText(
            "The GitHub Copilot runtime also writes the current conversation to disk, screenshots included: Sidelight "
            f"deletes it when you start a new chat or quit, and at the next start if it couldn't. {now}"
        )
        self.logs_label.setText(
            "What Sidelight did and any problems, for troubleshooting: the names of apps and windows, commands you "
            "ran, and now and then part of a model's answer. Never screenshots or page text; secrets are hidden. "
            f"Right now: {stored.log_files} file(s), {privacy.size_text(stored.log_bytes)}."
        )

    def _ask_erase(self) -> None:
        answer = QMessageBox.question(
            self,
            "Delete my history",
            "This clears the chat, deletes your chat history and the conversations the GitHub Copilot runtime keeps on "
            "disk, and empties the logs. Your settings, keys and environments stay.\n\nDelete your history now?",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.erase_button.setEnabled(False)
            self.privacy_note.setText("Deleting…")
            self.history_erase_requested.emit()

    def history_erased(self, message: str) -> None:
        """The app has deleted the history: ``message`` says what went."""
        self.erase_button.setEnabled(True)
        self.privacy_note.setText(message)
        self.refresh_privacy()

    def _save_report(self) -> None:
        name = time.strftime("Sidelight-support-%Y%m%d-%H%M.zip")
        folder = Path.home() / "Downloads"
        path, _ = QFileDialog.getSaveFileName(
            self, "Save a support report", str((folder if folder.is_dir() else Path.home()) / name), "Zip files (*.zip)"
        )
        if not path:
            return
        settings = copy.deepcopy(self._settings)
        self.report_button.setEnabled(False)
        self.report_note.setText("Running the self-test (up to a minute)…")

        def done(what: str | None, error: BaseException | None) -> None:
            self.report_button.setEnabled(True)
            if error is not None:
                self.report_note.setText(f"Couldn't save the report: {error}")
            else:
                self.report_note.setText(f"Saved {path}: {what}. Look inside before you send it.")

        run_async(lambda: privacy.save_support_report(Path(path), settings), done, self)

    # ---- save ------------------------------------------------------------------------------------------------

    def _on_save(self) -> None:
        if self._current_pid is not None:
            self._store_provider_form(self._current_pid)
        hotkeys = {}
        for action, edit in self.hotkey_edits.items():
            text = from_key_sequence(edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText))
            if text:
                try:
                    parse_hotkey(text)
                except HotkeyError as exc:
                    QMessageBox.warning(self, "Invalid hotkey", f"{HOTKEY_LABELS[action]}: {exc}")
                    return
            hotkeys[action] = text
        if len({v for v in hotkeys.values() if v}) < len([v for v in hotkeys.values() if v]):
            QMessageBox.warning(self, "Invalid hotkey", "Each action needs a different hotkey.")
            return
        problem = self.environments.problem()
        if problem:
            self.show_tab("Environments")
            QMessageBox.warning(self, "Environments", problem)
            return
        problem = self.apply_editor.problem()
        if problem:
            self.show_tab("Apply")
            QMessageBox.warning(self, "Apply", problem)
            return
        for pid, key in self._pending_keys.items():
            try:
                self._secrets.set(pid, key)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "Could not save API key", f"{pid}: {exc}")
                return
        environments, active, secrets, removed = self.environments.result()
        try:
            for key, value in secrets.items():
                self._secrets.set(key, value)
            for key in removed:
                self._secrets.set(key, None)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Could not save a secret", f"{KEY_STORE[0].upper()}{KEY_STORE[1:]} said: {exc}")
            return

        self._profile = self.apply_editor.result()
        s = self._settings
        s.environments, s.environment = environments, active
        for action, text in hotkeys.items():
            setattr(s.hotkeys, action, text)
        s.panel.theme = self.theme_combo.currentData() or "light"
        s.panel.width = self.width_spin.value()
        s.panel.peek = self.peek_spin.value()
        s.panel.auto_hide = self.auto_hide_check.isChecked()
        s.panel.auto_hide_delay_ms = self.delay_spin.value()
        s.panel.idle_opacity = self.idle_slider.value() / 100
        s.panel.collapsed_opacity = self.collapsed_slider.value() / 100
        s.panel.background_alpha = round(self.alpha_slider.value() / 100 * 255)
        display = self.display_combo.currentData() or ""
        s.panel.follow_cursor_screen = not display
        if display:
            s.panel.display = display
        s.panel.side = self.side_combo.currentData() or "right"
        s.panel.start_collapsed = self.start_collapsed_check.isChecked()
        s.capture.auto_send = self.auto_send_check.isChecked()
        s.capture.max_image_side = self.max_side_spin.value()
        s.capture.include_ui_text = self.ui_text_check.isChecked()
        s.capture.max_ui_text_chars = self.ui_chars_spin.value()
        s.capture.images_in_history = self.history_spin.value()
        s.capture.exclude_panel_from_capture = self.exclude_check.isChecked()
        s.capture.read_web_pages = self.pages_check.isChecked()
        s.capture.max_page_chars = self.page_chars_spin.value()
        s.capture.make_room = self.room_combo.currentData() or "ask"
        s.capture.hide_secrets = self.hide_secrets_check.isChecked()
        s.history.enabled = self.keep_history_check.isChecked()
        s.history.keep_days = self.keep_days_spin.value()
        s.history.screenshots = self.keep_shots_check.isChecked()
        s.agent.confirm = self.confirm_combo.currentData() or "risky"
        s.agent.step_ms = int(self.step_combo.currentData())
        s.agent.max_steps = self.steps_spin.value()
        s.agent.model = self.agent_model_combo.currentData() or ""
        s.autofill.live = self.apply_editor.live_check.isChecked()
        s.commands.enabled = self.run_check.isChecked()
        s.commands.timeout_s = self.run_timeout_spin.value()
        s.voice.model = self.voice_model_combo.currentData() or "small"
        s.voice.language = self.voice_language_combo.currentData() or ""
        s.voice.device = self.mic_combo.currentData() or ""
        s.voice.auto_stop = self.auto_stop_check.isChecked()
        s.voice.pause_s = round(self.pause_spin.value(), 1)
        s.voice.send_after = self.send_after_check.isChecked()
        s.system_prompt = self.prompt_edit.toPlainText().strip() or DEFAULT_SYSTEM_PROMPT

        pid = self.provider_combo.currentData()
        provider: ProviderSettings = s.providers[pid]
        s.provider = pid
        if provider.models and s.model not in provider.models:
            s.model = provider.models[0]
        elif not provider.models and provider.kind != "demo":
            s.model = ""
        self.accept()
