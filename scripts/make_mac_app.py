"""Make Sidelight.app for this source folder (a Mac), so macOS sees Sidelight and not Terminal or Python.

    .venv/bin/python scripts/make_mac_app.py            # make ~/Applications/Sidelight.app, then open Sidelight
    .venv/bin/python scripts/make_mac_app.py --no-open

The app runs Sidelight from this folder, with the Python that runs this script (the .venv's), inside the app's own
process. So the permissions (Accessibility, Screen Recording, the microphone) are Sidelight's whichever way it's
started, Spotlight and the Finder open it, and System Settings' Quit & Reopen works. Settings → Permissions turns
them on.

The code stays here: after a git pull or an edit, quit Sidelight and open it again; the app doesn't change. It's made
again only when what it's made from changes (this folder or the .venv moved, another Python version). macOS knows an
app signed on this Mac by its exact files, so then it asks for the permissions again.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import plistlib
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

_spec = importlib.util.spec_from_file_location("build_app", Path(__file__).with_name("build_app.py"))
build_app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_app)  # its Info.plist texts and icon, as the built app has them

ROOT = Path(__file__).resolve().parents[1]
FILES_AND_FOLDERS = "x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders"
APP = Path.home() / "Applications" / "Sidelight.app"
APP_ID = "com.sidelight.desktop.source"  # not the built app's: each has its own permissions
MADE_FROM = "made-from.txt"  # in Contents/Resources: what the app was made from, to make it again only on a change
LSREGISTER = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
)
LAUNCHER = r"""/* Sidelight.app for a source folder, made by scripts/make_mac_app.py: Sidelight runs from the folder with this
   Python inside this process, so macOS sees Sidelight (its permissions, its name and icon, Quit & Reopen). */
#include <Python.h>
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static const char PYTHON[] = @PYTHON@;
static const char PACKAGE[] = @PACKAGE@; /* one of Sidelight's files */
static const char MISSING[] = @MISSING@; /* AppleScript: the folder or the Python is gone */
static const char KEPT[] = @KEPT@;       /* AppleScript: macOS keeps the folder from Sidelight */
static const char FILES_AND_FOLDERS[] = @FILES_AND_FOLDERS@;

static int say(const char *alert, const char *then) {
    execl("/usr/bin/osascript", "osascript", "-e", alert, "-e", then, (char *)NULL);
    return 72;
}

int main(int argc, char **argv) {
    /* Read before Python does: in Desktop, Documents or Downloads macOS asks the first time (Allow), and a "Don't
       Allow" would leave Python unable to start without a word. */
    int file = open(PACKAGE, O_RDONLY);
    if (file < 0)
        return errno == EPERM || errno == EACCES ? say(KEPT, FILES_AND_FOLDERS) : say(MISSING, "");
    close(file);
    if (access(PYTHON, X_OK) != 0) /* its .venv is gone */
        return say(MISSING, "");
    char **args = calloc((size_t)argc + 1, sizeof(char *));
    if (args == NULL)
        return 71;
    int count = 0;
    for (int i = 0; i < argc; i++)
        if (i == 0 || strncmp(argv[i], "-psn_", 5) != 0) /* what older macOS versions add */
            args[count++] = argv[i];
    unsetenv("__PYVENV_LAUNCHER__");
    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    config.parse_argv = 0; /* the arguments are Sidelight's */
#if PY_VERSION_HEX >= 0x030B0000
    config.safe_path = 1; /* nothing is imported from the folder it's opened in */
#endif
    /* That Python's own path: it finds its environment (pyvenv.cfg) and packages from there. */
    PyStatus status = PyConfig_SetBytesString(&config, &config.executable, PYTHON);
    if (!PyStatus_Exception(status))
        status = PyConfig_SetBytesString(&config, &config.program_name, PYTHON);
    if (!PyStatus_Exception(status))
        status = PyConfig_SetString(&config, &config.run_module, L"sidelight");
    if (!PyStatus_Exception(status))
        status = PyConfig_SetBytesArgv(&config, count, args);
    if (!PyStatus_Exception(status))
        status = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    free(args);
    if (PyStatus_Exception(status)) {
        if (PyStatus_IsExit(status))
            return status.exitcode;
        Py_ExitStatusException(status);
    }
    return Py_RunMain();
}
"""


def c_string(text: str) -> str:
    """``text`` as a C string literal: UTF-8, with anything but printable ASCII as octal escapes."""
    out = []
    for byte in text.encode("utf-8"):
        char = chr(byte)
        out.append("\\" + char if char in '\\"?' else char if 32 <= byte < 127 else f"\\{byte:03o}")
    return '"' + "".join(out) + '"'


def applescript_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def package_file() -> Path:
    return ROOT / "src" / "sidelight" / "__init__.py"


def alert(title: str, message: str) -> str:
    return f"display alert {applescript_string(title)} message {applescript_string(message)} as critical"


def launcher_source(python: Path) -> str:
    missing = alert(
        "Sidelight can't start",
        f"It runs Sidelight from {ROOT} with {python}, and that isn't there any more: the folder moved, or its "
        ".venv is gone. Set it up again, then make the app again: .venv/bin/python scripts/make_mac_app.py",
    )
    kept = alert(
        "Sidelight can't read its folder",
        f"It runs from {ROOT}, and macOS keeps that folder from it. Turn Sidelight on in System Settings → Privacy "
        "& Security → Files & Folders (it opens now), then open Sidelight again.",
    )
    values = {
        "@PYTHON@": str(python),
        "@PACKAGE@": str(package_file()),
        "@MISSING@": missing,
        "@KEPT@": kept,
        "@FILES_AND_FOLDERS@": f"open location {applescript_string(FILES_AND_FOLDERS)}",
    }
    source = LAUNCHER
    for placeholder, value in values.items():
        source = source.replace(placeholder, c_string(value))
    return source


def python_library() -> tuple[Path, list[str]]:
    """This Python's library, to run it inside the app (a framework's, as Homebrew's and python.org's Pythons have,
    or a shared libpython), and the linker options that go with it."""
    get = sysconfig.get_config_var
    if get("PYTHONFRAMEWORK"):
        return Path(get("PYTHONFRAMEWORKPREFIX")) / get("LDLIBRARY"), []
    library = Path(get("LIBDIR") or "") / (get("LDLIBRARY") or "")
    if library.suffix != ".dylib" or not library.is_file():
        raise SystemExit(
            f"This Python ({sys.executable}) has no shared library to run inside an app: use Homebrew's "
            "(brew install python@3.12) or python.org's for the .venv."
        )
    return library, [f"-Wl,-rpath,{library.parent}"]


def build_launcher(output: Path, python: Path) -> None:
    """Compile the app's executable (Xcode's command line tools' compiler)."""
    library, options = python_library()
    with tempfile.TemporaryDirectory() as work:
        source = Path(work) / "launcher.c"
        source.write_text(launcher_source(python), encoding="utf-8")
        command = [
            "/usr/bin/cc", "-std=c11", "-O2", "-Wall", f"-I{sysconfig.get_path('include')}",
            "-o", str(output), str(source), str(library), *options,
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise SystemExit(
            f"The app's launcher didn't compile:\n{result.stderr.strip()}\nNo compiler? Install Xcode's command line "
            "tools (xcode-select --install) and run this again."
        )


def info_plist() -> dict:
    info = dict(build_app.MAC_INFO)
    info.update(
        CFBundleIdentifier=APP_ID,
        CFBundleExecutable="Sidelight",
        CFBundleIconFile="Sidelight.icns",
        CFBundlePackageType="APPL",
        CFBundleInfoDictionaryVersion="6.0",
        # Not Sidelight's version: the app stays the same as the code here changes, so macOS keeps its permissions.
        CFBundleShortVersionString="1.0",
        CFBundleVersion="1",
    )
    return info


def made_from(python: Path, plist: bytes, icon: bytes) -> str:
    """What the app is made from, in a few lines (the last a digest of everything): the same text, the same app."""
    library, options = python_library()
    digest = hashlib.sha256()
    for part in (launcher_source(python), str(library), " ".join(options), sysconfig.get_path("include")):
        digest.update(part.encode("utf-8") + b"\0")
    digest.update(plist + b"\0" + icon)
    return f"Sidelight from {ROOT}\nPython {python}\n{digest.hexdigest()}\n"


def is_made_from(app: Path, text: str) -> bool:
    stamp = app / "Contents" / "Resources" / MADE_FROM
    try:
        if stamp.read_text(encoding="utf-8") != text:
            return False
    except OSError:
        return False
    check = subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(app)], capture_output=True, check=False)
    return check.returncode == 0


def make_app(app: Path, python: Path) -> bool:
    """Make ``app`` (Sidelight.app) for this folder; False when it's already made from the same things."""
    plist = plistlib.dumps(info_plist())
    icon = build_app.icns_bytes(build_app.mac_icon_pngs())
    text = made_from(python, plist, icon)
    if is_made_from(app, text):
        return False
    app.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=app.parent, prefix=".sidelight-") as work:
        new = Path(work) / app.name
        contents = new / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "Resources").mkdir()
        build_launcher(contents / "MacOS" / "Sidelight", python)
        (contents / "Info.plist").write_bytes(plist)
        (contents / "PkgInfo").write_text("APPL????", encoding="ascii")
        (contents / "Resources" / "Sidelight.icns").write_bytes(icon)
        (contents / "Resources" / MADE_FROM).write_text(text, encoding="utf-8")
        # Signed on this Mac (an Apple Silicon Mac only runs signed code); macOS keeps the permissions by it.
        for command in (["--force", "--sign", "-", "--identifier", APP_ID], ["--verify", "--strict"]):
            signed = subprocess.run(["/usr/bin/codesign", *command, str(new)], capture_output=True, text=True, check=False)
            if signed.returncode != 0:
                raise SystemExit(f"codesign {command[0]} failed: {signed.stderr.strip()}")
        if app.exists():
            shutil.rmtree(app)
        new.rename(app)
    return True


def install(app: Path) -> None:
    """Spotlight, the Finder and ``open`` know the app made right away, and macOS forgets what an earlier one was
    allowed: those switches in System Settings would look on and do nothing for this one."""
    subprocess.run([LSREGISTER, "-f", str(app)], check=False)
    subprocess.run(["/usr/bin/tccutil", "reset", "All", APP_ID], capture_output=True, check=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--app", type=Path, default=APP, help=f"where to put it (default: {APP})")
    parser.add_argument("--no-open", action="store_true", help="don't open Sidelight afterwards")
    args = parser.parse_args(argv)
    if sys.platform != "darwin":
        raise SystemExit("Sidelight.app is made on a Mac.")
    spec = importlib.util.find_spec("sidelight")
    if spec is None or spec.origin is None:
        raise SystemExit(f'Sidelight isn\'t installed for this Python: "{sys.executable}" -m pip install -e .')
    if not Path(spec.origin).resolve().is_relative_to(ROOT):
        raise SystemExit(
            f"This Python runs the Sidelight in {Path(spec.origin).parent}, not this folder's: run that folder's "
            f'script, or install this one: "{sys.executable}" -m pip install -e .'
        )
    python = Path(os.path.abspath(sys.executable))  # not resolved: a .venv's python is a link to the Python it's of
    app = args.app.expanduser().absolute()
    if not make_app(app, python):
        print(f"{app} is up to date: it runs Sidelight from {ROOT}.")
    else:
        install(app)
        print(f"Made {app}: it runs Sidelight from {ROOT} with {python}.")
        print("Give it its permissions in Sidelight: Settings → Permissions, Turn on for each (it opens there by "
              "itself while some are missing, the first time).")
        if not args.no_open:  # a Sidelight still running from elsewhere closes, for the app
            subprocess.run([str(python), "-m", "sidelight", "--quit"], capture_output=True, check=False)
    if not args.no_open:
        subprocess.run(["/usr/bin/open", str(app)], check=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
