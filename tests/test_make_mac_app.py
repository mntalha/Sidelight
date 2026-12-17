"""scripts/make_mac_app.py: Sidelight.app for a source folder, with this Python inside the app's own process."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from sidelight import __version__

SPEC = importlib.util.spec_from_file_location(
    "make_mac_app", Path(__file__).resolve().parents[1] / "scripts" / "make_mac_app.py"
)
make_mac_app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(make_mac_app)


def cannot_make() -> str:
    """Why the app can't be made here ("" when it can)."""
    if sys.platform != "darwin":
        return "the app is made on a Mac"
    try:
        make_mac_app.python_library()
    except SystemExit as exc:
        return str(exc)
    return ""


def version_of(app: Path) -> str:
    result = subprocess.run(
        [str(app / "Contents" / "MacOS" / "Sidelight"), "--version"], capture_output=True, text=True, timeout=120
    )
    return result.stdout.strip() or result.stderr


@pytest.mark.skipif(bool(cannot_make()), reason=cannot_make() or "-")
def test_the_app_runs_sidelight_and_is_made_again_only_when_what_its_made_from_changes(qapp, tmp_path, monkeypatch):
    app = tmp_path / "Applications" / "Sidelight.app"
    python = Path(sys.executable)
    assert make_mac_app.make_app(app, python)
    assert version_of(app) == f"Sidelight {__version__}"  # Sidelight's own arguments reach it
    assert not make_mac_app.make_app(app, python)  # the same app, so macOS keeps its permissions
    moved = tmp_path / 'Talha\'s "Sidelight" \\ çalışma'  # the folder moved (a name C and AppleScript must escape)
    (moved / "src" / "sidelight").mkdir(parents=True)
    (moved / "src" / "sidelight" / "__init__.py").touch()  # read first, to ask macOS for the folder if it must
    monkeypatch.setattr(make_mac_app, "ROOT", moved)
    assert make_mac_app.make_app(app, python)
    assert version_of(app) == f"Sidelight {__version__}"
