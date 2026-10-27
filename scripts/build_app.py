"""Build the one-click Windows app: dist/Sidelight-<version>-win64.zip.

    .venv\\Scripts\\python -m pip install -e ".[build]"
    .venv\\Scripts\\python scripts\\build_app.py

The zip holds the app (app\\Sidelight.exe and everything it needs: no Python required), "Install Sidelight" (copies
it to %LOCALAPPDATA%\\Programs\\Sidelight, adds Start menu and desktop shortcuts and an entry in Settings > Apps, then
starts it) and a README for the people you share it with. Before zipping, the build runs the app's self-test
(``Sidelight.exe --self-test``) and stops if any part of it doesn't load.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
PACKAGING = ROOT / "packaging"
DIST = ROOT / "dist"
WORK = ROOT / "build" / "app"
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
NEXT_TO_INSTALLER = ("install.ps1", "Install Sidelight.cmd", "README.txt")
IN_THE_APP = ("uninstall.ps1", "Uninstall Sidelight.cmd")  # installed with the app, so it can remove itself

PYINSTALLER_OPTIONS = [
    "--noconfirm",
    "--clean",
    "--windowed",  # no console window
    "--noupx",
    "--name", "Sidelight",
    "--paths", str(SRC),
    "--collect-submodules", "sidelight",
    "--collect-submodules", "comtypes.gen",  # the UI Automation wrappers, generated before the build
    "--collect-submodules", "markdown.extensions",
    "--collect-submodules", "keyring.backends",
    "--collect-data", "faster_whisper",  # the voice-activity model
    "--collect-binaries", "ctranslate2",
    "--copy-metadata", "Markdown",  # Markdown finds its extensions ("tables") through its package metadata
    "--copy-metadata", "keyring",
    "--copy-metadata", "github-copilot-sdk",
    "--exclude-module", "tkinter",
    "--exclude-module", "pytest",
    "--exclude-module", "pytestqt",
]

# PyInstaller and its helper processes import PySide6 to work out what to collect, so they need the app's own fix for
# conda-based Pythons (sidelight._bootstrap.prepare_qt_runtime); a sitecustomize runs it in every one of them.
SITECUSTOMIZE = (
    "# Written by scripts/build_app.py for PyInstaller: see SITECUSTOMIZE there.\n"
    "import sidelight  # noqa: F401\n"
)


def version() -> str:
    text = (SRC / "sidelight" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"', text, re.MULTILINE)
    if match is None:
        raise SystemExit("No __version__ in src/sidelight/__init__.py")
    return match.group(1)


def ico_bytes(pngs: list[tuple[int, bytes]]) -> bytes:
    """A Windows .ico holding one PNG per size (how Windows Vista and later store icons)."""
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries, images = b"", b""
    for size, png in pngs:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset + len(images))
        images += png
    return header + entries + images


def icon_pngs(sizes: tuple[int, ...] = ICON_SIZES) -> list[tuple[int, bytes]]:
    """Sidelight's logo as PNGs, drawn by the app's own code."""
    sys.path.insert(0, str(SRC))
    previous = os.environ.get("QT_QPA_PLATFORM")
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    try:
        import sidelight  # noqa: F401, I001 - order matters: the Qt runtime fix runs before PySide6 loads
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QGuiApplication

        from sidelight.ui.icons import logo_pixmap

        _app = QGuiApplication.instance() or QGuiApplication([])
        pngs = []
        for size in sizes:
            data = QByteArray()
            buffer = QBuffer(data)
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            logo_pixmap(size, 1.0).save(buffer, "PNG")
            buffer.close()
            pngs.append((size, bytes(data.data())))
        return pngs
    finally:
        if previous is None:
            os.environ.pop("QT_QPA_PLATFORM", None)  # the built app must not inherit it
        else:
            os.environ["QT_QPA_PLATFORM"] = previous


def version_file(number: str) -> str:
    """The version details Windows shows in the exe's Properties and in Settings > Apps."""
    parts = tuple(int(part) for part in re.findall(r"\d+", number)[:4])
    parts += (0,) * (4 - len(parts))
    strings = {
        "CompanyName": "Talha Kilic",
        "FileDescription": "Sidelight",
        "FileVersion": number,
        "InternalName": "Sidelight",
        "OriginalFilename": "Sidelight.exe",
        "ProductName": "Sidelight",
        "ProductVersion": number,
    }
    table = ", ".join(f"StringStruct({key!r}, {value!r})" for key, value in strings.items())
    return (
        f"VSVersionInfo(ffi=FixedFileInfo(filevers={parts}, prodvers={parts}, mask=0x3f, flags=0x0, OS=0x40004, "
        f"fileType=0x1, subtype=0x0, date=(0, 0)), kids=[StringFileInfo([StringTable('040904B0', [{table}])]), "
        f"VarFileInfo([VarStruct('Translation', [1033, 1200])])])\n"
    )


def ensure_uia_wrappers() -> None:
    """comtypes writes its UI Automation wrappers on first use; the app gets them ready-made."""
    import comtypes.client

    comtypes.client.GetModule("UIAutomationCore.dll")


def pyinstaller_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)
    site = WORK / "pyinstaller-site"
    site.mkdir(parents=True, exist_ok=True)
    (site / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(site), env.get("PYTHONPATH")]))
    conda_dlls = Path(sys.base_prefix, "Library", "bin")
    if conda_dlls.is_dir():
        # A conda-based Python keeps the DLLs of ssl, ctypes, pyexpat, lzma... there, where PyInstaller doesn't look.
        # Last on PATH, so it only supplies DLLs found nowhere else (Windows' own ICU still wins over conda's).
        env["PATH"] = os.pathsep.join(filter(None, [env.get("PATH"), str(conda_dlls)]))
    return env


def self_test(exe: Path) -> None:
    report = WORK / "self-test.txt"
    report.unlink(missing_ok=True)
    env = dict(os.environ, SIDELIGHT_HOME=str(WORK / "self-test-home"))  # its log goes there, not into yours
    env.pop("QT_QPA_PLATFORM", None)
    result = subprocess.run([str(exe), "--self-test", str(report)], env=env, timeout=600, check=False)
    print(report.read_text(encoding="utf-8") if report.exists() else "(the app wrote no self-test report)", flush=True)
    if result.returncode != 0:
        raise SystemExit(f"The built app's self-test failed (exit code {result.returncode}): see above.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--no-zip", action="store_true", help="stop after building and testing dist/Sidelight-<version>")
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        raise SystemExit("The app is built on Windows.")
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        raise SystemExit('PyInstaller is missing: .venv\\Scripts\\python -m pip install -e ".[build]"') from None

    number = version()
    WORK.mkdir(parents=True, exist_ok=True)
    print(f"Building Sidelight {number}...", flush=True)
    ensure_uia_wrappers()
    icon = WORK / "sidelight.ico"
    icon.write_bytes(ico_bytes(icon_pngs()))
    details = WORK / "version.txt"
    details.write_text(version_file(number), encoding="utf-8")
    command = [
        sys.executable, "-m", "PyInstaller", *PYINSTALLER_OPTIONS,
        "--icon", str(icon),
        "--version-file", str(details),
        "--distpath", str(WORK / "dist"),
        "--workpath", str(WORK / "build"),
        "--specpath", str(WORK),
        str(PACKAGING / "sidelight_main.py"),
    ]
    subprocess.run(command, cwd=ROOT, env=pyinstaller_env(), check=True)
    built = WORK / "dist" / "Sidelight"
    print("Testing the built app...", flush=True)
    self_test(built / "Sidelight.exe")

    package = DIST / f"Sidelight-{number}"
    shutil.rmtree(package, ignore_errors=True)
    shutil.copytree(built, package / "app")
    for name in NEXT_TO_INSTALLER:
        shutil.copy2(PACKAGING / name, package / name)
    for name in IN_THE_APP:
        shutil.copy2(PACKAGING / name, package / "app" / name)
    if args.no_zip:
        print(f"Built {package}")
        return 0
    # No folder inside the zip: Extract All makes one, and shows Install Sidelight right at the top of it.
    archive = Path(shutil.make_archive(str(DIST / f"Sidelight-{number}-win64"), "zip", package))
    print(f"Built {archive} ({archive.stat().st_size / 1024 ** 2:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
