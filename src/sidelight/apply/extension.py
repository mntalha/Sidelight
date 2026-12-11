"""Sidelight's browser extension: where it's loaded from, its ID, and the native messaging host it reaches Sidelight
through, set up for the user's Chromium browsers (Chrome, Edge, Brave, Chromium, Arc).

**Load unpacked** takes the extension from ``chrome-extension`` in Sidelight's settings folder: a copy of the one inside
Sidelight, made when the user sets Autofill up in their browser and refreshed whenever Sidelight starts, so it stays
where it is when Sidelight moves or updates. The host is a launcher in ``bridge`` there (a shell script, or a .bat on
Windows) that runs the packaged app with ``--bridge-host`` or, from source, a copy of the host's two modules (standard
library only) in ``bridge/host`` with the Python this one was made from (a virtual environment's base). The browser
starts the host as a program of its own, so on a Mac it can't read the folders macOS guards (the Desktop, Documents,
Downloads) without asking the user: the copy needs nothing from where Sidelight's source is. Each browser finds the
host through ``com.sidelight.bridge.json`` in its NativeMessagingHosts folder (macOS, Linux) or through the registry
(Windows); the manifest lets only Sidelight's extension start it.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from sidelight.apply.wire import BRIDGE_FILE, HOST_NAME, replace
from sidelight.config import app_home

log = logging.getLogger(__name__)

EXTENSION_ID = "nnhkandjjlbaadlgmdiefnchljmlboan"  # from the "key" in chrome_extension/manifest.json
ORIGIN = f"chrome-extension://{EXTENSION_ID}/"
BUNDLED = Path(__file__).resolve().parent / "chrome_extension"
EXTENSION_FOLDER = "chrome-extension"
HOST_FOLDER = "bridge"
MANIFEST = f"{HOST_NAME}.json"
LAUNCHER = "sidelight-bridge"
HOST_MODULES = ("wire.py", "bridge_host.py")  # what the host's copy is made of (sidelight/apply/…)
RUNNER = (
    '"""Sidelight\'s native messaging host, as your browser starts it (written by Sidelight: Settings → Apply).\n\n'
    "A copy of the host's modules, run by Python alone: it needs nothing from the folder Sidelight runs from.\n"
    '"""\n\n'
    "import sys\n"
    "from pathlib import Path\n\n"
    "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
    "from sidelight.apply.bridge_host import main  # noqa: E402\n\n"
    "sys.exit(main())\n"
)
PACKAGE_NOTE = '"""A copy of the part of Sidelight its native messaging host needs (see run.py)."""\n'
# Each browser looks for native messaging hosts in NativeMessagingHosts in its own folder: on a Mac under
# ~/Library/Application Support, on Linux under ~/.config; on Windows, in the registry under HKEY_CURRENT_USER.
MAC_BROWSERS = {
    "Chrome": "Google/Chrome",
    "Chrome Beta": "Google/Chrome Beta",
    "Chromium": "Chromium",
    "Edge": "Microsoft Edge",
    "Brave": "BraveSoftware/Brave-Browser",
    "Arc": "Arc/User Data",
}
LINUX_BROWSERS = {
    "Chrome": "google-chrome",
    "Chromium": "chromium",
    "Edge": "microsoft-edge",
    "Brave": "BraveSoftware/Brave-Browser",
}
WINDOWS_BROWSERS = {
    "Chrome": r"Software\Google\Chrome",
    "Edge": r"Software\Microsoft\Edge",
    "Brave": r"Software\BraveSoftware\Brave-Browser",
    "Chromium": r"Software\Chromium",
}


def extension_id(manifest: dict[str, Any]) -> str:
    """The ID a browser gives the extension with ``manifest``: the first 32 hex digits of the SHA-256 of its public
    key, written with the letters a-p."""
    digest = hashlib.sha256(base64.b64decode(manifest["key"])).hexdigest()[:32]
    return "".join(chr(ord("a") + int(digit, 16)) for digit in digest)


def bundled_manifest() -> dict[str, Any]:
    return json.loads((BUNDLED / "manifest.json").read_text(encoding="utf-8"))


def base_python() -> str:
    """The Python a virtual environment was made from (this one, outside one). It runs the host's copy, which needs
    only the standard library. Never pythonw, which has no standard input and output. Where the environment says
    that Python is comes first: Homebrew's path there (opt/python@3.12) stays the same as Homebrew updates it, while
    the file it leads to moves."""
    home = getattr(sys, "_home", None)
    if home and sys.platform != "win32":
        named = Path(home) / f"python{sys.version_info.major}.{sys.version_info.minor}"
        if named.is_file():
            return str(named)
    python = Path(getattr(sys, "_base_executable", "") or sys.executable)
    if python.name.lower() == "pythonw.exe" and python.with_name("python.exe").is_file():
        python = python.with_name("python.exe")
    return str(python)


def _write(path: Path, text: str, mode: int, newline: str = "\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class HostSetup:
    """Sets up (and removes) the extension's folder and its native messaging host for this user. Everything it
    touches can be pointed elsewhere (tests)."""

    def __init__(
        self,
        *,
        home: Path | None = None,
        user_home: Path | None = None,
        platform: str | None = None,
        command: list[str] | None = None,
        frozen: bool | None = None,
        registry: Any = None,
        source: Path | None = None,
        environ: dict[str, str] | None = None,
    ) -> None:
        self.home = Path(home) if home is not None else app_home()
        self.user_home = Path(user_home) if user_home is not None else Path.home()
        self.platform = platform or sys.platform
        self.frozen = getattr(sys, "frozen", False) if frozen is None else frozen  # the packaged app
        if command is None:
            command = [sys.executable, "--bridge-host"] if self.frozen else [base_python(), "-I", str(self.runner)]
        self.command = list(command)  # what the launcher runs
        self._registry = registry
        self.source = Path(source) if source is not None else BUNDLED
        self.environ = os.environ if environ is None else environ

    @property
    def windows(self) -> bool:
        return self.platform == "win32"

    @property
    def extension_dir(self) -> Path:
        """The folder the user loads in their browser (Load unpacked)."""
        return self.home / EXTENSION_FOLDER

    @property
    def folder(self) -> Path:
        return self.home / HOST_FOLDER

    @property
    def launcher(self) -> Path:
        return self.folder / (f"{LAUNCHER}.bat" if self.windows else LAUNCHER)

    @property
    def runner(self) -> Path:
        """The script that runs the host's copy (from source: the packaged app is a host itself)."""
        return self.folder / "host" / "run.py"

    @property
    def registry(self) -> Any:
        if self._registry is None:
            import winreg

            self._registry = winreg
        return self._registry

    # ---- where the browsers look ------------------------------------------------------------------------------

    def _browser_bases(self) -> dict[str, Path]:
        if self.platform == "darwin":
            root = self.user_home / "Library" / "Application Support"
            return {name: root / folder for name, folder in MAC_BROWSERS.items()}
        config = self.environ.get("XDG_CONFIG_HOME") or str(self.user_home / ".config")
        return {name: Path(config) / folder for name, folder in LINUX_BROWSERS.items()}

    def browser_folders(self) -> dict[str, Path]:
        """The NativeMessagingHosts folder of each browser that's here (its own folder is), by the browser's name."""
        if self.windows:
            return {}
        return {name: base / "NativeMessagingHosts" for name, base in self._browser_bases().items() if base.is_dir()}

    def host_manifest(self) -> dict[str, Any]:
        return {
            "name": HOST_NAME,
            "description": "Sidelight: lets Sidelight's browser extension reach the Sidelight running on this computer",
            "path": str(self.launcher),
            "type": "stdio",
            "allowed_origins": [ORIGIN],
        }

    def launcher_text(self) -> str:
        bridge = str(self.home / BRIDGE_FILE)
        if self.windows:
            def quote(text: str) -> str:
                return '"' + text.replace("%", "%%") + '"'

            lines = ["@echo off", "rem Sidelight's native messaging host: your browser runs this when Sidelight's "
                     "extension connects (Settings - Apply in Sidelight)."]
            lines.append(" ".join(quote(part) for part in [*self.command, "--bridge-file", bridge]) + " %*")
            return "\n".join(lines) + "\n"  # written with Windows' line endings
        lines = ["#!/bin/sh", "# Sidelight's native messaging host: your browser runs this when Sidelight's extension "
                 "connects (Settings → Apply in Sidelight)."]
        lines.append("exec " + " ".join(shlex.quote(part) for part in [*self.command, "--bridge-file", bridge]) + ' "$@"')
        return "\n".join(lines) + "\n"

    def copy_host(self) -> None:
        """The host's own copy of its modules, and the script that runs it (from source)."""
        package = self.runner.parent / "sidelight"
        _write(package / "__init__.py", PACKAGE_NOTE, 0o644)
        _write(package / "apply" / "__init__.py", PACKAGE_NOTE, 0o644)
        here = Path(__file__).resolve().parent
        for name in HOST_MODULES:
            _write(package / "apply" / name, (here / name).read_text(encoding="utf-8"), 0o644)
        _write(self.runner, RUNNER, 0o644)

    # ---- setting up -------------------------------------------------------------------------------------------

    def copy_extension(self) -> Path:
        """Put Sidelight's extension, as this Sidelight has it, into the folder the browser loads it from (only the
        files that changed are written; ones an earlier version had are removed)."""
        target = self.extension_dir
        wanted = {
            path.relative_to(self.source): path
            for path in self.source.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        }
        if Path("manifest.json") not in wanted:
            raise OSError(f"Sidelight's extension isn't in {self.source}")
        for relative, path in wanted.items():
            data = path.read_bytes()
            copy = target / relative
            if copy.is_file() and copy.read_bytes() == data:
                continue
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(data)
        for path in sorted(target.rglob("*"), reverse=True):
            if path.is_file() and path.relative_to(target) not in wanted:
                path.unlink()
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()
        return target

    def install(self) -> list[str]:
        """Set the extension's folder and the host up for every Chromium browser here; returns their names."""
        self.copy_extension()
        if not self.frozen:
            self.copy_host()
        _write(self.launcher, self.launcher_text(), 0o755, "\r\n" if self.windows else "\n")
        text = json.dumps(self.host_manifest(), indent=2) + "\n"
        done: list[str] = []
        if self.windows:
            manifest = self.folder / MANIFEST
            _write(manifest, text, 0o644)
            for name, key in WINDOWS_BROWSERS.items():
                try:
                    with self.registry.CreateKeyEx(
                        self.registry.HKEY_CURRENT_USER, rf"{key}\NativeMessagingHosts\{HOST_NAME}", 0, self.registry.KEY_WRITE
                    ) as handle:
                        self.registry.SetValueEx(handle, "", 0, self.registry.REG_SZ, str(manifest))
                except OSError as exc:
                    log.info("Couldn't register the extension's host for %s: %s", name, exc)
                    continue
                done.append(name)
        else:
            for name, folder in self.browser_folders().items():
                try:
                    _write(folder / MANIFEST, text, 0o644)
                except OSError as exc:
                    log.info("Couldn't set the extension's host up for %s: %s", name, exc)
                    continue
                done.append(name)
        log.info("Set Autofill in the browser up for %s", ", ".join(done) or "no browser")
        return done

    def _registered(self) -> list[str]:
        """The registry keys (Windows) that point at this Sidelight's host."""
        found = []
        manifest = str(self.folder / MANIFEST)
        for key in WINDOWS_BROWSERS.values():
            subkey = rf"{key}\NativeMessagingHosts\{HOST_NAME}"
            try:
                with self.registry.OpenKey(self.registry.HKEY_CURRENT_USER, subkey) as handle:
                    value, _kind = self.registry.QueryValueEx(handle, "")
            except OSError:
                continue
            if isinstance(value, str) and os.path.normcase(value) == os.path.normcase(manifest):
                found.append(subkey)
        return found

    def _ours(self, path: Path) -> bool:
        data = _read_json(path)
        return data.get("name") == HOST_NAME and data.get("path") == str(self.launcher)

    def installed(self) -> bool:
        """Whether the host is set up for at least one browser."""
        if not self.launcher.is_file():
            return False
        if self.windows:
            return (self.folder / MANIFEST).is_file() and bool(self._registered())
        return any(self._ours(folder / MANIFEST) for folder in self.browser_folders().values())

    def refresh(self) -> bool:
        """When the host is set up, set it up again (Sidelight may have moved, updated or got a new browser): the
        extension's folder too. Whether it was set up."""
        if not self.installed():
            return False
        self.install()
        return True

    def uninstall(self) -> None:
        """Remove the host from every browser, the launcher and the extension's folder."""
        if self.windows:
            for subkey in self._registered():
                try:
                    self.registry.DeleteKey(self.registry.HKEY_CURRENT_USER, subkey)
                except OSError as exc:
                    log.info("Couldn't remove a registry entry of the extension's host: %s", exc)
        else:
            for base in self._browser_bases().values():
                manifest = base / "NativeMessagingHosts" / MANIFEST
                if self._ours(manifest):
                    with contextlib.suppress(OSError):
                        manifest.unlink()
        for folder in (self.folder, self.extension_dir):
            shutil.rmtree(folder, ignore_errors=True)
        log.info("Removed Autofill in the browser")
