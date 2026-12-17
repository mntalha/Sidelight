"""User settings (JSON under %APPDATA%\\Sidelight, ~/Library/Application Support/Sidelight on a Mac) and secret
storage (Windows Credential Manager, the macOS Keychain)."""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import re
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

APP_DIR_NAME = "Sidelight"
KEYRING_SERVICE = "Sidelight"
HOME_ENV = "SIDELIGHT_HOME"  # another settings folder (tests, trying things out)
# Sidelight was called GlanceAI before: its settings folder and saved keys are carried over on first start.
LEGACY_APP_DIR_NAMES = ("GlanceAI",)
LEGACY_KEYRING_SERVICES = ("GlanceAI",)

DEFAULT_SYSTEM_PROMPT = """You are Sidelight, a helper that sits at the side of the user's screen and works on \
their task with them.
They don't copy and paste things to you: they talk to you, take screenshots, point at things on the screen and \
share web pages, so you see what they see. With a screenshot you also get (when available) the application name, \
the window title and the text read from the screen through accessibility APIs.
- Use the screenshot and the extracted text together; quote exact error messages or values when relevant.
- Be concise and practical: lead with the answer or the fix, then short steps. Use Markdown and fenced code \
blocks with a language tag.
- Name what to click the way it appears on the screen ("Click the blue Create collection button at the top"): \
Sidelight can then point it out to the user.
- If something is cut off, unreadable or ambiguous, say what you can see and ask one focused follow-up question.
- You can't run commands, open files or browse yourself. Give the user the commands or steps: Sidelight can show \
them where each one goes, or do a task in an app for them once they allow it."""

# Earlier default prompts, exactly as they were saved: a saved prompt that is one of these becomes the current
# default (one the user wrote stays as it is).
_REPLACED_DEFAULT_PROMPTS = (
    """You are Glance, an AI assistant that lives in a translucent panel on the user's desktop.
Instead of copy-pasting, the user shows you things on their screen: they select a region or point at a UI \
element, and you receive a screenshot plus (when available) the application name, the window title and the \
text read from the screen through accessibility APIs.
- Use the screenshot and the extracted text together; quote exact error messages or values when relevant.
- Be concise and practical: lead with the answer or the fix, then short steps. Use Markdown and fenced code \
blocks with a language tag.
- If something is cut off, unreadable or ambiguous, say what you can see and ask one focused follow-up question.
- You cannot act on the computer: you can't run commands, open files or browse. You only see what the user \
shares, so give them the commands or steps to run themselves.""",
    """You are Sidelight, a helper that sits at the side of the user's screen and works on \
their task with them.
They don't copy and paste things to you: they talk to you, take screenshots, point at things on the screen and \
share web pages, so you see what they see. With a screenshot you also get (when available) the application name, \
the window title and the text read from the screen through accessibility APIs.
- Use the screenshot and the extracted text together; quote exact error messages or values when relevant.
- Be concise and practical: lead with the answer or the fix, then short steps. Use Markdown and fenced code \
blocks with a language tag.
- Name what to click the way it appears on the screen ("Click the blue Create collection button at the top"): \
Sidelight can then point it out to the user.
- If something is cut off, unreadable or ambiguous, say what you can see and ask one focused follow-up question.
- You can't act on the computer yourself: you can't run commands, open files or browse. Give the user the \
commands or steps; Sidelight can show them where each one goes.""",
)

DEFAULT_QUESTION = "Look at what I'm showing you and help me with it."
_OLD_OLLAMA_GUESSES = ["qwen2.5vl", "llama3.2-vision", "gemma3"]


def app_home() -> Path:
    """Where Sidelight keeps its settings, logs and chat history: %APPDATA%\\Sidelight on Windows,
    ~/Library/Application Support/Sidelight on a Mac, ~/.config/Sidelight on Linux."""
    override = os.environ.get(HOME_ENV)
    if override:
        return Path(override)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_DIR_NAME
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / APP_DIR_NAME


def earlier_homes(home: Path) -> list[Path]:
    """The folders Sidelight kept its data in before: under its earlier name, and on a Mac in ~/.config (before it
    used the Mac's folder for app data)."""
    folders = [home.parent / name for name in LEGACY_APP_DIR_NAMES]
    if sys.platform == "darwin":
        config = Path.home() / ".config"
        folders = [config / APP_DIR_NAME, *(config / name for name in LEGACY_APP_DIR_NAMES), *folders]
    return folders


def migrate_legacy_home() -> Path | None:
    """The first time Sidelight starts, it takes over the folder it had before, under its earlier name or in another
    place (settings, logs, the Copilot runtime's data), so nothing is lost. Returns the folder it came from, or None."""
    if os.environ.get(HOME_ENV):
        return None
    home = app_home()
    if (home / "settings.json").exists():
        return None  # Sidelight has its own settings already
    for old in earlier_homes(home):
        if not old.is_dir():
            continue
        try:
            if home.exists():  # made before the first start (e.g. an icon cache): bring everything into it
                shutil.copytree(old, home, dirs_exist_ok=True)
                shutil.rmtree(old, ignore_errors=True)
            else:
                old.rename(home)  # the same folder under the new name: instant, and nothing is left behind
        except OSError:
            try:
                shutil.copytree(old, home, dirs_exist_ok=True)  # a file in it is in use: copy instead
            except OSError as exc:
                log.warning("Could not bring the settings over from %s: %s", old, exc)
                return None
        return old
    return None


def settings_path() -> Path:
    return app_home() / "settings.json"


@dataclass
class ProviderSettings:
    kind: str = "openai"  # openai (any OpenAI-compatible endpoint) | azure | anthropic | copilot | demo
    label: str = ""
    base_url: str = ""  # copilot: optional path to the Copilot CLI
    models: list[str] = field(default_factory=list)
    model_names: dict[str, str] = field(default_factory=dict)  # model id -> display name (Copilot)
    api_key_env: str = ""
    requires_key: bool = True
    use_entra_id: bool = False  # Azure: fall back to Microsoft Entra ID (az login, VS Code, ...) without a key
    api_version: str = ""  # Azure "deployments" API only


def default_providers() -> dict[str, ProviderSettings]:
    return {
        "copilot": ProviderSettings(kind="copilot", label="GitHub Copilot", requires_key=False),
        "demo": ProviderSettings(kind="demo", label="Offline demo", models=["demo"], requires_key=False),
        "azure": ProviderSettings(
            kind="azure",
            label="Azure OpenAI / Foundry",
            api_key_env="AZURE_OPENAI_API_KEY",
            use_entra_id=True,
            api_version="2024-10-21",
        ),
        "openai": ProviderSettings(
            kind="openai",
            label="OpenAI",
            base_url="https://api.openai.com/v1",
            models=["gpt-5-mini", "gpt-5", "gpt-4.1", "gpt-4.1-mini", "gpt-4o"],
            api_key_env="OPENAI_API_KEY",
        ),
        "anthropic": ProviderSettings(
            kind="anthropic",
            label="Anthropic",
            base_url="https://api.anthropic.com",
            models=["claude-sonnet-4-5", "claude-haiku-4-5", "claude-opus-4-1"],
            api_key_env="ANTHROPIC_API_KEY",
        ),
        "ollama": ProviderSettings(
            kind="openai",
            label="Ollama (local)",
            base_url="http://localhost:11434/v1",
            requires_key=False,  # models come from "Fetch models" (your installed ones), so the menu only lists real ones
        ),
        "custom": ProviderSettings(
            kind="openai",
            label="OpenAI-compatible",
            base_url="http://localhost:1234/v1",
            requires_key=False,
        ),
    }


@dataclass
class PanelSettings:
    theme: str = "light"  # light | dark | system
    side: str = "right"  # screen edge the panel docks to: right | left
    display: str = ""  # monitor Sidelight stays on when it doesn't follow the mouse (Qt screen name)
    width: int = 440
    peek: int = 22  # px of the handle that stays visible when the panel is tucked away
    margin: int = 12
    auto_hide: bool = True
    auto_hide_delay_ms: int = 2500
    active_opacity: float = 1.0
    idle_opacity: float = 0.85
    collapsed_opacity: float = 0.7
    background_alpha: int = 240
    follow_cursor_screen: bool = True
    start_collapsed: bool = False


@dataclass
class HotkeySettings:
    toggle: str = "Ctrl+Alt+Space"
    region: str = "Ctrl+Alt+R"
    point: str = "Ctrl+Alt+P"
    fill: str = "Ctrl+Alt+F"
    dictate: str = "Ctrl+Alt+D"
    agent: str = "Ctrl+Alt+A"  # do a task in the window in front (press again to stop it)

    def bindings(self) -> dict[str, str]:
        return {
            "toggle": self.toggle,
            "region": self.region,
            "point": self.point,
            "fill": self.fill,
            "dictate": self.dictate,
            "agent": self.agent,
        }


@dataclass
class AgentSettings:
    """Doing a task in an app window (computer use)."""

    max_steps: int = 30
    # How long each step shows on the screen before Sidelight does it: the line draws to the button or box it's about
    # to use (in half that time), which then pulses. Slower is easier to follow, also for people watching a share.
    step_ms: int = 1000
    confirm: str = "risky"  # risky: ask before risky steps | all: ask before every step that changes something
    model: str = ""  # the model that does tasks ("": the chat's); a faster one makes every step quicker


MAX_STEP_MS = 5000  # the longest a step is shown before it's done, whatever settings.json says

# "Show each step for" was saved as preview_ms before it also paced the drawing. A saved default of the time becomes
# today's; a time the user picked stays.
_FIRST_PREVIEW_DEFAULT_MS = 700  # saved by the versions without AgentSettings.model
_LAST_PREVIEW_DEFAULT_MS = 400


@dataclass
class VoiceSettings:
    model: str = "small"  # faster-whisper model: tiny | base | small | medium | large-v3-turbo
    language: str = ""  # "" detects the language; otherwise an ISO code such as "en" or "tr"
    device: str = ""  # microphone name (see voice.audio.microphones); "" is the Windows default
    auto_stop: bool = True  # stop listening after a pause
    pause_s: float = 1.6
    max_seconds: int = 120
    send_after: bool = False  # send the message as soon as the dictation is transcribed


@dataclass
class CaptureSettings:
    auto_send: bool = False  # "Ask instantly": send screenshots right away instead of attaching them to the message
    snip_mode: str = "rect"  # last screenshot-bar mode: rect | freeform | window
    max_image_side: int = 1600
    include_ui_text: bool = True
    max_ui_text_chars: int = 4000
    # Hides the panel and what Sidelight shows on the screen (lines, notes, the task bar) from screen sharing and
    # recordings too; off, people watching see them (Sidelight's own screenshots never show them either way).
    exclude_panel_from_capture: bool = False
    images_in_history: int = 3
    read_web_pages: bool = True  # a capture of a browser also attaches the page's full text
    max_page_chars: int = 60000
    make_room: str = "ask"  # Show where in a window Sidelight's panel covers: ask | always (move it aside) | never
    hide_secrets: bool = True  # keys, tokens, passwords and card numbers in text read from the screen are hidden


@dataclass
class CommandSettings:
    """Running a command from a reply (Run), after the user has read it and allowed it."""

    enabled: bool = True
    folder: str = ""  # where commands run: the folder picked last ("" = the user's own folder)
    timeout_s: int = 300  # a command still running after this long is stopped


@dataclass
class AutofillSettings:
    """Applying for jobs (Autofill)."""

    # Fill in one field at a time in front of the user, asking them when Sidelight doesn't know an answer; off:
    # show every value first, and fill them all in at once when the user clicks Fill.
    live: bool = True


MAX_KEEP_DAYS = 3650


@dataclass
class HistorySettings:
    """Conversations kept on this PC, to look back at and carry on (the History button in the panel)."""

    enabled: bool = True
    keep_days: int = 30  # a conversation not used for this long is deleted at the next start (0 = keep them all)
    screenshots: bool = False  # keep the screenshots too; otherwise only their names are kept


@dataclass
class EnvVariable:
    name: str = ""
    value: str = ""  # a secret's value is in Windows Credential Manager, never here
    secret: bool = False


@dataclass
class Environment:
    """A named set of values the user keeps for their work (endpoints, IDs, names, keys), like a .env file."""

    name: str = ""
    variables: list[EnvVariable] = field(default_factory=list)


ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")  # a variable's name, as an environment variable's
MAX_ENVIRONMENT_NAME = 40


def environment_name(name: Any) -> str:
    """``name`` as an environment's name: one line, without control characters, at most 40 characters; "" if none."""
    if not isinstance(name, str):
        return ""
    return "".join(c for c in " ".join(name.split()) if c.isprintable())[:MAX_ENVIRONMENT_NAME].strip()


def _environments(raw: Any) -> list[Environment]:
    """Environments from settings.json; anything malformed (a bad name, a repeated one) is left out."""
    environments: list[Environment] = []
    if not isinstance(raw, list):
        return environments
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = environment_name(item.get("name"))
        if not name or any(e.name.casefold() == name.casefold() for e in environments):
            continue
        variables: list[EnvVariable] = []
        for var in item.get("variables") or []:
            if not isinstance(var, dict) or not isinstance(var.get("name"), str):
                continue
            var_name = var["name"].strip()
            if not ENV_NAME.fullmatch(var_name) or any(v.name == var_name for v in variables):
                continue
            secret = var.get("secret") is True
            value = var.get("value") if isinstance(var.get("value"), str) and not secret else ""
            variables.append(EnvVariable(var_name, value.replace("\x00", ""), secret))
        environments.append(Environment(name, variables))
    return environments


@dataclass
class Settings:
    provider: str = "demo"
    model: str = "demo"
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    providers: dict[str, ProviderSettings] = field(default_factory=default_providers)
    panel: PanelSettings = field(default_factory=PanelSettings)
    hotkeys: HotkeySettings = field(default_factory=HotkeySettings)
    capture: CaptureSettings = field(default_factory=CaptureSettings)
    voice: VoiceSettings = field(default_factory=VoiceSettings)
    agent: AgentSettings = field(default_factory=AgentSettings)
    commands: CommandSettings = field(default_factory=CommandSettings)
    history: HistorySettings = field(default_factory=HistorySettings)
    autofill: AutofillSettings = field(default_factory=AutofillSettings)
    environments: list[Environment] = field(default_factory=list)
    environment: str = ""  # the environment in use for the chat, Fill, Do it and commands ("" = none)
    permissions_asked: bool = False  # a Mac: Settings opened at Permissions by itself once (a start that lacked some)

    def active_provider(self) -> tuple[str, ProviderSettings]:
        if self.provider in self.providers:
            return self.provider, self.providers[self.provider]
        return "demo", self.providers.get("demo") or default_providers()["demo"]

    def active_environment(self) -> Environment | None:
        return next((e for e in self.environments if e.name == self.environment), None) if self.environment else None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> Settings:
        settings = cls()
        if not isinstance(data, dict):
            return settings
        _merge(settings, {k: v for k, v in data.items() if k not in ("providers", "environments")})
        settings.environments = _environments(data.get("environments"))
        if settings.active_environment() is None:
            settings.environment = ""
        settings.history.keep_days = max(0, min(int(settings.history.keep_days), MAX_KEEP_DAYS))
        raw_providers = data.get("providers")
        if isinstance(raw_providers, dict):
            for pid, raw in raw_providers.items():
                if isinstance(raw, dict):
                    base = settings.providers.get(str(pid)) or ProviderSettings(label=str(pid))
                    settings.providers[str(pid)] = _merge(base, raw)
        ollama = settings.providers.get("ollama")
        if ollama is not None and ollama.models == _OLD_OLLAMA_GUESSES:
            ollama.models = []  # placeholder list saved by early versions; it made the menu offer models that weren't installed
        if settings.system_prompt in _REPLACED_DEFAULT_PROMPTS:
            settings.system_prompt = DEFAULT_SYSTEM_PROMPT  # an earlier default, never edited: today's default
        saved_agent = data.get("agent")
        if isinstance(saved_agent, dict) and "step_ms" not in saved_agent:
            old = saved_agent.get("preview_ms")
            default_then = _LAST_PREVIEW_DEFAULT_MS if "model" in saved_agent else _FIRST_PREVIEW_DEFAULT_MS
            if isinstance(old, (int, float)) and not isinstance(old, bool) and math.isfinite(old) and old != default_then:
                settings.agent.step_ms = int(old)
        return settings

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        path = path or settings_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError) as exc:
            log.warning("Could not read settings %s (%s); using defaults", path, exc)
            return cls()
        return cls.from_dict(data)

    def save(self, path: Path | None = None) -> None:
        path = path or settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".settings-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.to_dict(), fh, indent=2)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise


def _merge(target: Any, data: Any) -> Any:
    """Copy type-compatible values from ``data`` onto the dataclass ``target``; ignore everything else."""
    if not isinstance(data, dict):
        return target
    for f in fields(target):
        if f.name not in data:
            continue
        current, value = getattr(target, f.name), data[f.name]
        # NaN and Infinity are valid to Python's json, and would crash int(); they are left out like any bad value
        is_number = not isinstance(value, bool) and (
            isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))
        )
        if is_dataclass(current):
            _merge(current, value)
        elif isinstance(current, bool):
            if isinstance(value, bool):
                setattr(target, f.name, value)
        elif isinstance(current, int):
            if is_number:
                setattr(target, f.name, int(value))
        elif isinstance(current, float):
            if is_number:
                setattr(target, f.name, float(value))
        elif isinstance(current, str):
            if isinstance(value, str):
                setattr(target, f.name, value)
        elif isinstance(current, list) and isinstance(value, list):
            setattr(target, f.name, [str(v) for v in value if isinstance(v, (str, int, float))])
        elif isinstance(current, dict) and isinstance(value, dict):
            setattr(target, f.name, {str(k): str(v) for k, v in value.items() if isinstance(v, (str, int, float))})
    return target


class SecretStore:
    """API keys live in the OS credential store (Windows Credential Manager, the macOS Keychain, the Secret Service
    on Linux), never in settings.json."""

    def __init__(self, service: str = KEYRING_SERVICE) -> None:
        self.service = service

    def get(self, key: str) -> str | None:
        try:
            import keyring

            value = keyring.get_password(self.service, key)
            if not value and self.service == KEYRING_SERVICE:
                value = self._carry_over(keyring, key)
            return value or None
        except Exception as exc:  # noqa: BLE001 - a broken keyring backend must not break the app
            log.debug("keyring lookup failed: %s", exc)
            return None

    def _carry_over(self, keyring: Any, key: str) -> str | None:
        """A key saved under Sidelight's earlier name moves to the current one."""
        for service in LEGACY_KEYRING_SERVICES:
            value = keyring.get_password(service, key)
            if value:
                keyring.set_password(self.service, key, value)
                with contextlib.suppress(Exception):
                    keyring.delete_password(service, key)
                return value
        return None

    def set(self, key: str, value: str | None) -> None:
        import keyring

        if value:
            keyring.set_password(self.service, key, value)
        else:
            with contextlib.suppress(Exception):
                keyring.delete_password(self.service, key)


class MemorySecretStore(SecretStore):
    """In-memory secrets (tests, --demo runs)."""

    def __init__(self, values: dict[str, str] | None = None) -> None:
        super().__init__("memory")
        self.values = dict(values or {})

    def get(self, key: str) -> str | None:
        return self.values.get(key) or None

    def set(self, key: str, value: str | None) -> None:
        if value:
            self.values[key] = value
        else:
            self.values.pop(key, None)
