import importlib.util
import os
import ssl
import sys
import zipfile
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("build_app", Path(__file__).resolve().parents[1] / "scripts" / "build_app.py")
build_app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_app)

WINDOWS = Path(os.environ.get("SystemRoot", r"C:\Windows"))
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="the Windows build: Windows' folders and paths")


def write_toc(path: Path, entries: list[tuple[str, str, str]]) -> Path:
    path.write_text(repr((entries,)), encoding="utf-8")
    return path


@windows_only
def test_pyinstaller_sees_only_windows_and_this_python(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", r"C:\Program Files\Amazon\AWSCLIV2;C:\tools")
    monkeypatch.setenv("PYTHONPATH", r"C:\somewhere\else")
    monkeypatch.setattr(build_app, "WORK", tmp_path)

    env = build_app.pyinstaller_env()

    allowed = {str(WINDOWS / "System32"), str(WINDOWS), str(Path(sys.base_prefix, "Library", "bin"))}
    assert env["PATH"].split(os.pathsep)[:2] == [str(WINDOWS / "System32"), str(WINDOWS)]
    assert set(env["PATH"].split(os.pathsep)) <= allowed
    assert env["PYTHONPATH"] == str(tmp_path / "pyinstaller-site")
    assert env["PYTHONSAFEPATH"] == "1"
    assert (tmp_path / "pyinstaller-site" / "sitecustomize.py").is_file()


def test_files_from_this_python_and_windows_pass(monkeypatch, tmp_path: Path, capsys) -> None:
    monkeypatch.setattr(build_app, "WORK", tmp_path)
    toc = write_toc(tmp_path / "COLLECT-00.toc", [
        ("numpy\\_core.pyd", str(Path(sys.prefix, "Lib", "site-packages", "numpy", "_core.pyd")), "EXTENSION"),
        ("libssl-3-x64.dll", str(Path(sys.base_prefix, "DLLs", "libssl-3-x64.dll")), "BINARY"),
        ("msvcp140.dll", str(WINDOWS / "System32" / "msvcp140.dll"), "BINARY"),
        ("Sidelight.exe", str(tmp_path / "build" / "Sidelight.exe"), "EXECUTABLE"),
    ])

    build_app.check_provenance(toc)

    assert "All 4 files" in capsys.readouterr().out


def test_another_programs_copy_of_a_dll_stops_the_build(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(build_app, "WORK", tmp_path)
    toc = write_toc(tmp_path / "COLLECT-00.toc", [
        ("libssl-3-x64.dll", str(Path(sys.base_prefix, "DLLs", "libssl-3-x64.dll")), "BINARY"),
        ("sqlite3.dll", r"C:\Program Files\Amazon\AWSCLIV2\sqlite3.dll", "BINARY"),
    ])

    with pytest.raises(SystemExit, match=r"sqlite3\.dll  \(from C:\\Program Files\\Amazon\\AWSCLIV2\\sqlite3\.dll\)"):
        build_app.check_provenance(toc)


@pytest.mark.parametrize("number", ["0.1.0", "1.2", "2.0.0.7"])
def test_version_numbers(monkeypatch, tmp_path: Path, number: str) -> None:
    (tmp_path / "sidelight").mkdir()
    (tmp_path / "sidelight" / "__init__.py").write_text(f'__version__ = "{number}"\n', encoding="utf-8")
    monkeypatch.setattr(build_app, "SRC", tmp_path)

    assert build_app.version() == number


@pytest.mark.parametrize("number", ["../../Documents", "1.0 beta", "1"])
def test_a_version_that_isnt_digits_and_dots_is_refused(monkeypatch, tmp_path: Path, number: str) -> None:
    (tmp_path / "sidelight").mkdir()
    (tmp_path / "sidelight" / "__init__.py").write_text(f'__version__ = "{number}"\n', encoding="utf-8")
    monkeypatch.setattr(build_app, "SRC", tmp_path)

    with pytest.raises(SystemExit, match="should look like"):
        build_app.version()


def test_a_python_whose_openssl_gets_no_more_fixes_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(ssl, "OPENSSL_VERSION_INFO", (3, 0, 18, 0, 15))

    with pytest.raises(SystemExit, match="no longer gets security fixes"):
        build_app.check_build_python()


def test_a_python_with_a_supported_openssl_builds(monkeypatch) -> None:
    monkeypatch.setattr(ssl, "OPENSSL_VERSION_INFO", (3, 5, 9, 0, 0))

    build_app.check_build_python()


def test_sha256_as_get_filehash_shows_it(tmp_path: Path) -> None:
    file = tmp_path / "a.zip"
    file.write_bytes(b"abc")

    assert build_app.sha256(file) == "BA7816BF8F01CFEA414140DE5DAE2223B00361A396177A9CB410FF61F20015AD"


def built_app(folder: Path) -> Path:
    (folder / "_internal" / "PySide6").mkdir(parents=True)
    (folder / "Sidelight.exe").write_bytes(b"MZ")
    (folder / "_internal" / "python313.dll").write_bytes(b"MZ")
    (folder / "_internal" / "PySide6" / "Qt6Core.dll").write_bytes(b"MZ")
    return folder


def test_the_exe_folder_has_everything_sidelight_exe_needs_next_to_it(tmp_path: Path) -> None:
    exe_dir = tmp_path / "dist" / "exe"
    exe_dir.mkdir(parents=True)
    (exe_dir / "left-over.txt").write_text("from the last build", encoding="utf-8")

    build_app.write_exe_folder(built_app(tmp_path / "built"), exe_dir)

    files = sorted(path.relative_to(exe_dir).as_posix() for path in exe_dir.rglob("*") if path.is_file())
    assert files == ["README.txt", "Sidelight.exe", "_internal/PySide6/Qt6Core.dll", "_internal/python313.dll"]
    assert "copy or zip this whole folder" in (exe_dir / "README.txt").read_text(encoding="utf-8")


def test_the_zip_has_the_installer_on_top_and_the_app_in_app(tmp_path: Path) -> None:
    exe_dir = tmp_path / "exe"
    build_app.write_exe_folder(built_app(tmp_path / "built"), exe_dir)
    archive = tmp_path / "Sidelight-1.0-win64.zip"

    build_app.write_zip(archive, build_app.zip_entries(exe_dir))

    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()
        assert bundle.read("app/Sidelight.exe") == b"MZ"
    assert names[:3] == ["install.ps1", "Install Sidelight.cmd", "README.txt"]
    assert {"app/_internal/python313.dll", "app/_internal/PySide6/Qt6Core.dll"} <= set(names)
    assert {"app/uninstall.ps1", "app/Uninstall Sidelight.cmd"} <= set(names)
    assert "app/README.txt" not in names  # dist\exe's own read-me; the zip's is at the top
    assert len(names) == len(set(names))


@windows_only
def test_zip_only_packages_dist_exe_as_it_is(monkeypatch, tmp_path: Path, capsys) -> None:
    dist = tmp_path / "dist"
    monkeypatch.setattr(build_app, "DIST", dist)
    monkeypatch.setattr(build_app, "EXE_DIR", dist / "exe")
    monkeypatch.setattr(build_app, "version", lambda: "1.2.3")
    with pytest.raises(SystemExit, match="build it first"):
        build_app.main(["--zip-only"])
    build_app.write_exe_folder(built_app(tmp_path / "built"), dist / "exe")
    (dist / "exe" / "Sidelight.exe").write_bytes(b"MZ signed")  # signed after the build: the zip takes it as it is

    assert build_app.main(["--zip-only"]) == 0

    archive = dist / "Sidelight-1.2.3-win64.zip"
    with zipfile.ZipFile(archive) as bundle:
        assert bundle.read("app/Sidelight.exe") == b"MZ signed" and "Install Sidelight.cmd" in bundle.namelist()
    assert (dist / "Sidelight-1.2.3-win64.zip.sha256").read_text(encoding="ascii") == (
        f"{build_app.sha256(archive)}  Sidelight-1.2.3-win64.zip\n"
    )
    assert "SHA-256" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        build_app.main(["--zip-only", "--no-zip"])


# ---- the Mac app ------------------------------------------------------------------------------------------------------


def test_the_mac_icon_holds_a_png_for_every_size_macos_asks_for() -> None:
    pngs = {size: f"png{size}".encode() for _kind, size in build_app.MAC_ICON}

    data = build_app.icns_bytes(pngs)

    assert data[:4] == b"icns" and int.from_bytes(data[4:8], "big") == len(data)
    at, found = 8, []
    while at < len(data):
        kind, length = data[at:at + 4].decode(), int.from_bytes(data[at + 4:at + 8], "big")
        found.append((kind, data[at + 8:at + length]))
        at += length
    assert found == [(kind, f"png{size}".encode()) for kind, size in build_app.MAC_ICON]
    assert ("ic10", b"png1024") in found and ("icp4", b"png16") in found


def test_the_mac_app_bundles_the_frameworks_sidelight_loads_by_name_and_nothing_for_windows() -> None:
    options = build_app.mac_pyinstaller_options()

    assert "comtypes.gen" not in options and options.count("--collect-submodules") == 3
    pairs = list(zip(options, options[1:], strict=False))
    assert {("--hidden-import", name) for name in ("AppKit", "Quartz", "ApplicationServices", "objc")} <= set(pairs)
    assert ("--osx-bundle-identifier", "com.sidelight.desktop") in pairs and "--windowed" in options
    assert "comtypes.gen" in build_app.PYINSTALLER_OPTIONS  # the Windows build keeps its options


def test_the_info_plist_says_why_it_listens_and_that_there_is_no_dock_icon(tmp_path: Path) -> None:
    plist = tmp_path / "Sidelight.app" / "Contents" / "Info.plist"
    plist.parent.mkdir(parents=True)
    plist.write_bytes(build_app.plistlib.dumps({"CFBundleExecutable": "Sidelight", "CFBundleShortVersionString": "0"}))

    build_app.write_info_plist(tmp_path / "Sidelight.app", "1.2.3")

    info = build_app.plistlib.loads(plist.read_bytes())
    assert info["CFBundleExecutable"] == "Sidelight" and info["CFBundleShortVersionString"] == "1.2.3"
    assert info["LSUIElement"] is True and "dictate" in info["NSMicrophoneUsageDescription"]
    assert info["NSAppleEventsUsageDescription"] and info["CFBundleIdentifier"] == "com.sidelight.desktop"


@pytest.mark.skipif(sys.platform == "win32", reason="the macOS packaging check works with POSIX paths")
def test_a_homebrew_pythons_own_libraries_count_as_its_own_on_a_mac(monkeypatch, tmp_path: Path, capsys) -> None:
    monkeypatch.setattr(build_app, "WORK", tmp_path)
    monkeypatch.setattr(build_app.sys, "platform", "darwin")
    monkeypatch.setattr(build_app.sys, "base_prefix", "/opt/homebrew/opt/python@3.13/Frameworks/Python.framework")
    toc = write_toc(tmp_path / "COLLECT-00.toc", [
        ("libssl.3.dylib", "/opt/homebrew/opt/openssl@3/lib/libssl.3.dylib", "BINARY"),
        ("libz.1.dylib", "/usr/lib/libz.1.dylib", "BINARY"),
        ("PySide6/Qt/lib/QtCore.framework/Versions/Current", "A", "SYMLINK"),  # a link inside the app
    ])

    build_app.check_provenance(toc)

    assert "this Python, its packages or macOS" in capsys.readouterr().out
    monkeypatch.setattr(build_app.sys, "base_prefix", "/Library/Frameworks/Python.framework/Versions/3.13")
    with pytest.raises(SystemExit, match=r"(?s)outside this Python and macOS.*libssl\.3\.dylib"):
        build_app.check_provenance(toc)
