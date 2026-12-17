from pathlib import Path

from sidelight.app import _parse_args
from sidelight.self_test import _browser_extension, _network, _qt, _rendering, run_self_test


def test_the_report_has_a_line_per_part(tmp_path: Path) -> None:
    report = tmp_path / "check.txt"

    code = run_self_test(report, [("Alpha", lambda: "fine"), ("Beta", lambda: "also fine")])

    text = report.read_text(encoding="utf-8")
    assert code == 0
    assert "ok    Alpha: fine" in text
    assert "ok    Beta: also fine" in text
    assert text.rstrip().endswith("All checks passed.")


def test_a_part_that_fails_is_reported_and_the_rest_still_run(tmp_path: Path) -> None:
    def broken() -> str:
        raise ImportError("DLL load failed while importing _ssl")

    report = tmp_path / "new folder" / "check.txt"

    code = run_self_test(report, [("Network", broken), ("Rendering", lambda: "tables")])

    text = report.read_text(encoding="utf-8")
    assert code == 1
    assert "FAIL  Network: ImportError: DLL load failed while importing _ssl" in text
    assert "ok    Rendering: tables" in text
    assert text.rstrip().endswith("1 check(s) failed.")


def test_without_a_report_file_it_prints_the_result(capsys) -> None:
    assert run_self_test(None, [("Alpha", lambda: "fine")]) == 0
    assert "ok    Alpha: fine" in capsys.readouterr().out


def test_self_test_option() -> None:
    assert _parse_args([]).self_test is None
    assert _parse_args(["--self-test"]).self_test == ""
    assert _parse_args(["--self-test", r"C:\Temp\check.txt"]).self_test == r"C:\Temp\check.txt"


def test_checks_that_need_no_hardware_pass_here(qapp) -> None:
    checks = [("Qt", _qt), ("Rendering", _rendering), ("Network", _network), ("Browser extension", _browser_extension)]
    assert run_self_test(None, checks) == 0


def test_a_permission_still_to_give_is_said_with_where_and_isnt_a_failure(tmp_path: Path) -> None:
    from sidelight.self_test import NeedsPermission

    def needs() -> str:
        raise NeedsPermission("not given yet: turn on Terminal in System Settings → Privacy & Security → Accessibility")

    report = tmp_path / "check.txt"
    code = run_self_test(report, [("Alpha", lambda: "fine"), ("Accessibility permission", needs)])
    text = report.read_text(encoding="utf-8")
    assert code == 0
    assert "needs Accessibility permission: not given yet: turn on Terminal in System Settings" in text
    assert text.rstrip().endswith("1 permission(s) still to give (see “needs” above).")
