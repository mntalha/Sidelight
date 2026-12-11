"""Build the Windows app: dist/exe (ready to run) and dist/Sidelight-<version>-win64.zip (to share).

    uv venv .venv-build --python 3.13 --seed
    .venv-build\\Scripts\\python -m pip install -e ".[build]"
    .venv-build\\Scripts\\python scripts\\build_app.py

dist\\exe is the app itself: Sidelight.exe and the _internal folder it needs next to it (no Python required), with a
README. Run it from there, or copy the whole folder. The zip holds the same app (in app\\), "Install Sidelight" (copies
it to %LOCALAPPDATA%\\Programs\\Sidelight, adds Start menu and desktop shortcuts and an entry in Settings > Apps, then
starts it) and a README for the people you share it with.

The app ships the Python it's built with, so the build refuses a Python whose OpenSSL no longer gets security fixes.
PyInstaller sees only Windows' folders and this Python's on PATH, and the build stops if any file in the app came from
anywhere else (another program's copy of a DLL, say). Before zipping, it runs the built app's self-test
(``Sidelight.exe --self-test``) with only Windows on PATH, as on a fresh PC, and stops if any part doesn't load. Next
to the zip it writes the zip's SHA-256, to share with it.

To sign the app: ``--no-zip`` stops after dist\\exe; sign dist\\exe\\Sidelight.exe; then ``--zip-only`` makes the zip
(and its SHA-256) from dist\\exe as it is, without building again.

On a Mac the same command builds dist/Sidelight.app (ad-hoc signed, with the Info.plist macOS needs: the microphone
and Apple Events usage texts, and LSUIElement, so there's no Dock icon) and dist/Sidelight-<version>-macos-<arch>.zip
with a README, made with ditto so the app's symbolic links survive; the same checks run first (provenance, the app's
self-test).
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import os
import platform
import plistlib
import re
import shutil
import ssl
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
PACKAGING = ROOT / "packaging"
DIST = ROOT / "dist"
EXE_DIR = DIST / "exe"  # the app, ready to run: Sidelight.exe with everything it needs next to it
WORK = ROOT / "build" / "app"
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
NEXT_TO_INSTALLER = ("install.ps1", "Install Sidelight.cmd", "README.txt")
IN_THE_APP = ("uninstall.ps1", "Uninstall Sidelight.cmd")  # installed with the app, so it can remove itself
EXE_README = "README-exe.txt"  # becomes README.txt in dist\exe
MIN_OPENSSL = (3, 5)  # the oldest OpenSSL series that still gets security fixes (3.5 is supported until April 2030)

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
    "--collect-data", "sidelight",  # Sidelight's browser extension (sidelight/apply/chrome_extension)
    "--collect-binaries", "ctranslate2",
    "--copy-metadata", "Markdown",  # Markdown finds its extensions ("tables") through its package metadata
    "--copy-metadata", "keyring",
    "--copy-metadata", "github-copilot-sdk",
    "--exclude-module", "tkinter",
    "--exclude-module", "pytest",
    "--exclude-module", "pytestqt",
    "--exclude-module", "sitecustomize",  # SITECUSTOMIZE is for the build only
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
    if not re.fullmatch(r"\d+(\.\d+){1,3}", match.group(1)):  # it becomes part of folder and file names
        raise SystemExit(f'__version__ = "{match.group(1)}" in src/sidelight/__init__.py should look like "1.2.3"')
    return match.group(1)


def windows_dir() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows"))


def windows_path() -> str:
    """PATH with only Windows' own folders: the DLLs found there are part of every Windows."""
    return os.pathsep.join([str(windows_dir() / "System32"), str(windows_dir())])


def check_build_python() -> None:
    """The app ships the Python it's built with, OpenSSL included: refuse one whose OpenSSL no longer gets fixes."""
    if ssl.OPENSSL_VERSION_INFO[:2] < MIN_OPENSSL:
        raise SystemExit(
            f"This Python ({sys.version.split()[0]}) comes with {ssl.OPENSSL_VERSION}, which no longer gets security "
            f"fixes, and the app would ship it to everyone. Build with a Python that has OpenSSL "
            f"{'.'.join(map(str, MIN_OPENSSL))} or later: see 'Building the one-click Windows app' in README.md."
        )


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

    comtypes.client.GetModule(str(windows_dir() / "System32" / "UIAutomationCore.dll"))


def pyinstaller_env() -> dict[str, str]:
    """What PyInstaller runs with: nothing else on the build PC can slip into the app through it."""
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)
    env["PYTHONSAFEPATH"] = "1"  # the current folder doesn't shadow installed modules
    site = WORK / "pyinstaller-site"
    site.mkdir(parents=True, exist_ok=True)
    (site / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
    env["PYTHONPATH"] = str(site)
    # PyInstaller takes a DLL that a module needs from PATH when it isn't next to the module, so PATH holds only
    # Windows (whose own DLLs PyInstaller leaves out) and, for a conda-based Python, conda's DLL folder: that's where
    # ssl, ctypes, pyexpat, lzma... find theirs.
    env["PATH"] = windows_path()
    conda_dlls = Path(sys.base_prefix, "Library", "bin")
    if conda_dlls.is_dir():
        env["PATH"] += os.pathsep + str(conda_dlls)
    return env


def check_provenance(toc: Path) -> None:
    """Stop if any file in the app came from outside this Python, its packages, Windows or the build itself."""
    entries = ast.literal_eval(toc.read_text(encoding="utf-8"))[0]
    trusted = [Path(folder).resolve() for folder in (sys.prefix, sys.base_prefix, windows_dir(), WORK, *mac_dirs())]
    system = "macOS" if sys.platform == "darwin" else "Windows"
    strays = [
        f"{target}  (from {source})"
        for target, source, kind in entries
        if kind != "SYMLINK"  # a link inside the app (a Mac's frameworks), to another of its files
        and not any(Path(source).resolve().is_relative_to(folder) for folder in trusted)
    ]
    if strays:
        raise SystemExit(f"These came from outside this Python and {system}, so the app isn't packaged:\n  "
                         + "\n  ".join(strays))
    print(f"All {len(entries)} files in the app come from this Python, its packages or {system}.", flush=True)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()  # as Get-FileHash shows it


def self_test(exe: Path) -> None:
    report = WORK / "self-test.txt"
    report.unlink(missing_ok=True)
    # Only Windows on PATH, as on a PC without your tools: a DLL the app lacks can't be found elsewhere by chance.
    # Its log goes to its own settings folder, not into yours.
    env = dict(os.environ, SIDELIGHT_HOME=str(WORK / "self-test-home"), PATH=windows_path())
    env.pop("QT_QPA_PLATFORM", None)
    result = subprocess.run([str(exe), "--self-test", str(report)], env=env, timeout=600, check=False)
    print(report.read_text(encoding="utf-8") if report.exists() else "(the app wrote no self-test report)", flush=True)
    if result.returncode != 0:
        raise SystemExit(f"The built app's self-test failed (exit code {result.returncode}): see above.")


def write_exe_folder(built: Path, exe_dir: Path) -> None:
    """``exe_dir``: the built app with a README, ready to run where it is or to copy as a whole."""
    if exe_dir.exists():
        try:
            shutil.rmtree(exe_dir)
        except OSError as exc:
            raise SystemExit(f"Couldn't replace {exe_dir} ({exc.strerror}): close the Sidelight running from it, then "
                             "build again.") from None
    shutil.copytree(built, exe_dir)
    shutil.copy2(PACKAGING / EXE_README, exe_dir / "README.txt")


def zip_entries(exe_dir: Path) -> list[tuple[Path, str]]:
    """What goes in the zip, as (file, its name in the zip): the installer and its README at the top (Extract All makes
    the folder, and shows Install Sidelight right there), the app in app\\ with its uninstaller."""
    entries = [(PACKAGING / name, name) for name in NEXT_TO_INSTALLER]
    readme = exe_dir / "README.txt"  # for running dist\exe as it is; the zip has its own
    for file in sorted(path for path in exe_dir.rglob("*") if path.is_file() and path != readme):
        entries.append((file, f"app/{file.relative_to(exe_dir).as_posix()}"))
    entries += [(PACKAGING / name, f"app/{name}") for name in IN_THE_APP]
    return entries


def write_zip(archive: Path, entries: list[tuple[Path, str]]) -> None:
    archive.unlink(missing_ok=True)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for file, name in entries:
            bundle.write(file, name)


def package(number: str) -> Path:
    """dist\\Sidelight-<number>-win64.zip, made from dist\\exe as it is, and its SHA-256 next to it."""
    archive = DIST / f"Sidelight-{number}-win64.zip"
    write_zip(archive, zip_entries(EXE_DIR))
    digest = sha256(archive)
    (DIST / f"{archive.name}.sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    print(f"Built {archive} ({archive.stat().st_size / 1024 ** 2:.0f} MB): the same app with Install Sidelight, to share")
    print(f"SHA-256 {digest}: share it with the zip (it's also in {archive.name}.sha256)")
    return archive


# ---- macOS: Sidelight.app -------------------------------------------------------------------------------------------

MAC_APP = DIST / "Sidelight.app"
MAC_README = "README-mac.txt"  # becomes README.txt in the zip
MAC_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"  # only macOS's own tools, as on a Mac without yours
MAC_ICON = (("icp4", 16), ("ic11", 32), ("icp5", 32), ("ic12", 64), ("ic07", 128), ("ic13", 256), ("ic08", 256),
            ("ic14", 512), ("ic09", 512), ("ic10", 1024))  # the .icns entries iconutil writes: (type, pixels)
MAC_FRAMEWORKS = ("objc", "Foundation", "AppKit", "Quartz", "ApplicationServices", "HIServices")  # loaded by name
MAC_INFO = {
    "CFBundleIdentifier": "com.sidelight.desktop",
    "CFBundleName": "Sidelight",
    "CFBundleDisplayName": "Sidelight",
    "LSMinimumSystemVersion": "12.0",
    "LSUIElement": True,  # no Dock icon, as there's no taskbar button on Windows: the panel and the menu bar icon
    "NSHighResolutionCapable": True,
    "NSMicrophoneUsageDescription": "Sidelight listens only while you dictate, and turns your speech into text on "
    "this Mac.",
    "NSAppleEventsUsageDescription": "Sidelight asks your browser for its open tabs when you pick a web page to read.",
}


def mac_dirs() -> list[Path]:
    """On a Mac, the system's own folders, and Homebrew's when this Python is Homebrew's (its OpenSSL, xz… are)."""
    if sys.platform != "darwin":
        return []
    folders = [Path("/System"), Path("/usr/lib")]
    base = Path(sys.base_prefix).resolve()
    folders += [brew for brew in (Path("/opt/homebrew"), Path("/usr/local")) if base.is_relative_to(brew)]
    return folders


def icns_bytes(pngs: dict[int, bytes]) -> bytes:
    """A macOS .icns holding one PNG per entry of :data:`MAC_ICON` (how macOS 10.7 and later store icons)."""
    body = b"".join(kind.encode("ascii") + struct.pack(">I", 8 + len(pngs[size])) + pngs[size] for kind, size in MAC_ICON)
    return b"icns" + struct.pack(">I", 8 + len(body)) + body


def mac_icon_pngs() -> dict[int, bytes]:
    """The logo with the margin macOS icons have around their tile (a tenth on each side)."""
    sizes = sorted({size for _kind, size in MAC_ICON})
    tiles = dict(icon_pngs(tuple(round(size * 0.8) for size in sizes)))
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QImage, QPainter

    pngs = {}
    for size in sizes:
        canvas = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.GlobalColor.transparent)
        tile = QImage.fromData(tiles[round(size * 0.8)], "PNG")
        painter = QPainter(canvas)
        painter.drawImage((size - tile.width()) // 2, (size - tile.height()) // 2, tile)
        painter.end()
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        canvas.save(buffer, "PNG")
        buffer.close()
        pngs[size] = bytes(data.data())
    return pngs


def mac_pyinstaller_options() -> list[str]:
    """:data:`PYINSTALLER_OPTIONS` without what's only for Windows, with the pyobjc frameworks Sidelight loads by
    name."""
    options = list(PYINSTALLER_OPTIONS)
    at = options.index("comtypes.gen")
    del options[at - 1 : at + 1]
    for framework in MAC_FRAMEWORKS:
        options += ["--hidden-import", framework]
    return [*options, "--osx-bundle-identifier", MAC_INFO["CFBundleIdentifier"]]


def write_info_plist(app: Path, number: str) -> None:
    """What macOS reads about the app: :data:`MAC_INFO` and the version."""
    path = app / "Contents" / "Info.plist"
    with path.open("rb") as file:
        info = plistlib.load(file)
    info.update(MAC_INFO, CFBundleShortVersionString=number, CFBundleVersion=number)
    with path.open("wb") as file:
        plistlib.dump(info, file)


def sign_mac_app(app: Path) -> None:
    """Ad-hoc signing (an Apple Silicon Mac only runs signed code): no Developer ID, so Gatekeeper asks once."""
    subprocess.run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(app)], check=True)
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True)


def mac_self_test(app: Path) -> None:
    """The built app's self-test, without a window (offscreen Qt) and with only macOS's tools on PATH; the Mac's own
    Qt platform plugin must be in the app too."""
    if not any(app.rglob("libqcocoa.dylib")):
        raise SystemExit("Qt's macOS platform plugin (libqcocoa.dylib) isn't in the app.")
    report = WORK / "self-test.txt"
    report.unlink(missing_ok=True)
    env = dict(os.environ, SIDELIGHT_HOME=str(WORK / "self-test-home"), PATH=MAC_PATH, QT_QPA_PLATFORM="offscreen")
    executable = app / "Contents" / "MacOS" / "Sidelight"
    result = subprocess.run([str(executable), "--self-test", str(report)], env=env, timeout=600, check=False)
    print(report.read_text(encoding="utf-8") if report.exists() else "(the app wrote no self-test report)", flush=True)
    if result.returncode != 0:
        raise SystemExit(f"The built app's self-test failed (exit code {result.returncode}): see above.")


def package_mac(number: str, app: Path) -> Path:
    """dist/Sidelight-<number>-macos-<arch>.zip (the app and a README in a folder), and its SHA-256 next to it."""
    folder = WORK / "zip" / f"Sidelight-{number}"
    shutil.rmtree(folder.parent, ignore_errors=True)
    folder.mkdir(parents=True)
    subprocess.run(["/usr/bin/ditto", str(app), str(folder / "Sidelight.app")], check=True)
    shutil.copy2(PACKAGING / MAC_README, folder / "README.txt")
    archive = DIST / f"Sidelight-{number}-macos-{platform.machine()}.zip"
    archive.unlink(missing_ok=True)
    subprocess.run(["/usr/bin/ditto", "-c", "-k", "--keepParent", str(folder), str(archive)], check=True)
    digest = sha256(archive).lower()  # as shasum -a 256 shows it
    (DIST / f"{archive.name}.sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    print(f"Built {archive} ({archive.stat().st_size / 1024 ** 2:.0f} MB), to share")
    print(f"SHA-256 {digest}: share it with the zip (it's also in {archive.name}.sha256)")
    return archive


def build_mac(args: argparse.Namespace) -> int:
    if args.zip_only:
        if not (MAC_APP / "Contents" / "MacOS" / "Sidelight").is_file():
            raise SystemExit(f"There's no app in {MAC_APP} to zip: build it first (scripts/build_app.py --no-zip).")
        package_mac(version(), MAC_APP)
        return 0
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        raise SystemExit(f'PyInstaller is missing: "{sys.executable}" -m pip install -e ".[build]"') from None
    check_build_python()

    number = version()
    WORK.mkdir(parents=True, exist_ok=True)
    print(f"Building Sidelight {number} with Python {sys.version.split()[0]} and {ssl.OPENSSL_VERSION}...", flush=True)
    icon = WORK / "Sidelight.icns"
    icon.write_bytes(icns_bytes(mac_icon_pngs()))
    command = [
        sys.executable, "-m", "PyInstaller", *mac_pyinstaller_options(),
        "--icon", str(icon),
        "--distpath", str(WORK / "dist"),
        "--workpath", str(WORK / "build"),
        "--specpath", str(WORK),
        str(PACKAGING / "sidelight_main.py"),
    ]
    env = pyinstaller_env()
    env["PATH"] = MAC_PATH
    subprocess.run(command, cwd=ROOT, env=env, check=True)
    check_provenance(WORK / "build" / "Sidelight" / "COLLECT-00.toc")
    built = WORK / "dist" / "Sidelight.app"
    write_info_plist(built, number)
    sign_mac_app(built)
    print("Testing the built app...", flush=True)
    mac_self_test(built)

    shutil.rmtree(MAC_APP, ignore_errors=True)
    subprocess.run(["/usr/bin/ditto", str(built), str(MAC_APP)], check=True)
    print(f"Built {MAC_APP}: open it from there, or drag it to Applications.")
    if not args.no_zip:
        package_mac(number, MAC_APP)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--no-zip", action="store_true", help="stop after building and testing dist/exe")
    parser.add_argument(
        "--zip-only", action="store_true", help="don't build: zip dist/exe as it is (e.g. once Sidelight.exe is signed)"
    )
    args = parser.parse_args(argv)
    if args.no_zip and args.zip_only:
        parser.error("--no-zip and --zip-only don't go together")
    if sys.platform == "darwin":
        return build_mac(args)
    if sys.platform != "win32":
        raise SystemExit("The app is built on Windows or a Mac.")
    if args.zip_only:
        if not (EXE_DIR / "Sidelight.exe").is_file():
            raise SystemExit(f"There's no app in {EXE_DIR} to zip: build it first (scripts\\build_app.py --no-zip).")
        package(version())
        return 0
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        raise SystemExit(f'PyInstaller is missing: "{sys.executable}" -m pip install -e ".[build]"') from None
    check_build_python()

    number = version()
    WORK.mkdir(parents=True, exist_ok=True)
    print(f"Building Sidelight {number} with Python {sys.version.split()[0]} and {ssl.OPENSSL_VERSION}...", flush=True)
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
    check_provenance(WORK / "build" / "Sidelight" / "COLLECT-00.toc")
    built = WORK / "dist" / "Sidelight"
    print("Testing the built app...", flush=True)
    self_test(built / "Sidelight.exe")

    write_exe_folder(built, EXE_DIR)
    shutil.rmtree(DIST / f"Sidelight-{number}", ignore_errors=True)  # the unzipped package earlier builds left here
    print(f"Built {EXE_DIR}: Sidelight.exe and its _internal folder. Run it from there, or copy the whole folder.")
    if not args.no_zip:
        package(number)
    return 0


if __name__ == "__main__":
    sys.exit(main())
