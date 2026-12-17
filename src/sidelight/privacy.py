"""What Sidelight keeps on this PC, deleting it, and a support report (Settings → Privacy)."""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import platform
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path

from sidelight import __version__, crash
from sidelight.chat.history import ChatHistory
from sidelight.config import Settings, app_home
from sidelight.llm.copilot import stored_sessions

log = logging.getLogger(__name__)

SELF_TEST_TIMEOUT_S = 180


@dataclass
class Stored:
    """What Sidelight has on this PC right now."""

    conversations: int  # the GitHub Copilot runtime's
    conversation_bytes: int
    log_files: int
    log_bytes: int
    chats: int = 0  # the chat history's
    chat_bytes: int = 0


def log_dir() -> Path:
    return app_home() / "logs"


def size_text(size: int) -> str:
    if size < 1000:
        return f"{size} bytes"
    if size < 1_000_000:
        return f"{size / 1000:.0f} KB"
    return f"{size / 1_000_000:.1f} MB"


def _log_files(folder: Path) -> list[Path]:
    return [path for path in folder.glob("*.log*") if path.is_file()] if folder.is_dir() else []


def stored() -> Stored:
    count, size = stored_sessions()
    files = _log_files(log_dir())
    sizes = 0
    for path in files:
        with contextlib.suppress(OSError):
            sizes += path.stat().st_size
    chats, chat_bytes = ChatHistory().stored()
    return Stored(count, size, len(files), sizes, chats, chat_bytes)


def delete_logs(folder: Path | None = None) -> int:
    """Empty the logs: earlier runs' files go, and the ones in use start over. Returns how many bytes went."""
    folder = folder or log_dir()
    freed = 0
    for handler in logging.getLogger().handlers:
        if not isinstance(handler, logging.FileHandler) or Path(handler.baseFilename).parent != folder:
            continue
        handler.acquire()
        try:
            if handler.stream is not None:
                handler.stream.close()
                handler.stream = None  # the next message opens a new file
            for path in Path(handler.baseFilename).parent.glob(Path(handler.baseFilename).name + "*"):
                with contextlib.suppress(OSError):
                    freed += path.stat().st_size
                    path.unlink()
        finally:
            handler.release()
    crash_log = folder / crash.CRASH_LOG
    with contextlib.suppress(OSError):
        freed += crash_log.stat().st_size
    crash.clear(folder)
    for path in _log_files(folder):
        if path.name == crash.CRASH_LOG:
            continue
        with contextlib.suppress(OSError):
            size = path.stat().st_size
            path.unlink()
            freed += size
    return freed


def self_test_command(report: Path) -> list[str]:
    """How to run the self-test of this Sidelight (the app, or from source) into ``report``."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--self-test", str(report)]
    return [sys.executable, "-m", "sidelight", "--self-test", str(report)]


def system_text() -> str:
    """The operating system and its version, for a support report."""
    if sys.platform == "win32":
        return f"Windows: {platform.platform()}"
    if sys.platform == "darwin":
        return f"macOS: {platform.mac_ver()[0] or 'unknown'} ({platform.machine()})"
    return f"Linux: {platform.release()} ({platform.machine()})"


def about_text(settings: Settings) -> str:
    pid, provider = settings.active_provider()
    return "\n".join(
        [
            f"Sidelight {__version__} ({'app' if getattr(sys, 'frozen', False) else 'from source'})",
            system_text(),
            f"Python: {sys.version.split()[0]}",
            f"Model: {settings.model or '(none)'} · {provider.label or pid}",
            f"Report made: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        ]
    )


def settings_summary(settings: Settings) -> str:
    """settings.json for a support report: no environment values, no instructions (they may hold the user's details)."""
    data = asdict(copy.deepcopy(settings))
    data["system_prompt"] = "(left out)"
    for environment in data.get("environments", []):
        for variable in environment.get("variables", []):
            variable["value"] = "(left out)" if variable.get("value") else ""
    return json.dumps(data, indent=2)


def save_support_report(path: Path, settings: Settings) -> str:
    """A zip for whoever helps the user: the self-test, the logs (secrets in them are hidden) and the settings without
    environment values. Nothing is sent anywhere. Returns what went in, in a few words."""
    with tempfile.TemporaryDirectory(prefix="sidelight-report-") as work:
        report = Path(work) / "self-test.txt"
        try:
            subprocess.run(
                self_test_command(report),
                timeout=SELF_TEST_TIMEOUT_S,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            report.write_text(f"The self-test didn't run: {exc}\n", encoding="utf-8")
        if not report.exists():
            report.write_text("The self-test wrote no report.\n", encoding="utf-8")
        logs = _log_files(log_dir())
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("about.txt", about_text(settings) + "\n")
            archive.write(report, "self-test.txt")
            archive.writestr("settings.json", settings_summary(settings))
            for file in logs:
                with contextlib.suppress(OSError):
                    archive.write(file, f"logs/{file.name}")
    return f"the self-test, {len(logs)} log file(s) and your settings (without environment values)"


def reveal(path: Path) -> None:
    """Show ``path`` selected in its folder, in File Explorer (Windows) or the Finder (a Mac); on Linux, open the folder
    it's in."""
    if sys.platform == "win32":
        command = [str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "explorer.exe"), f"/select,{path}"]
    elif sys.platform == "darwin":
        command = ["/usr/bin/open", "-R", str(path)]
    else:
        command = ["xdg-open", str(path.parent)]
    try:
        subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
    except OSError as exc:
        log.warning("Couldn't show %s: %s", path, exc)


def open_folder(folder: Path) -> None:
    """Show Sidelight's folder in File Explorer (Windows), the Finder (a Mac) or the file manager (Linux)."""
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(folder)  # noqa: S606 - Sidelight's own folder, in File Explorer
        return
    opener = "/usr/bin/open" if sys.platform == "darwin" else "xdg-open"
    try:
        subprocess.Popen([opener, str(folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
    except OSError as exc:
        log.warning("Couldn't open %s: %s", folder, exc)
