"""Run: a command from a reply runs on this PC only after the user has read it and allowed it; its output goes to the
model only when the user sends it, with secrets hidden."""

import base64
import sys

import pytest
from PySide6.QtCore import QUrl

from sidelight.actions import commands
from sidelight.actions.commands import (
    CommandResult,
    CommandRunner,
    CommandSpec,
    OutputBuffer,
    command_line,
    command_problem,
    hidden_characters,
    risks,
    shell_for,
)
from sidelight.capture.models import CommandOutput, shorten
from sidelight.config import MemorySecretStore, Settings
from sidelight.redact import redactor
from sidelight.ui.chat_view import MessageWidget, OutputBadge, link_tooltip
from sidelight.ui.markdown_render import action_href, parse_action, render_markdown
from sidelight.ui.run_card import RunCard
from sidelight.ui.text import plain_tooltip as plain

windows = pytest.mark.skipif(sys.platform != "win32", reason="runs Windows PowerShell and cmd")
unix = pytest.mark.skipif(sys.platform == "win32", reason="runs a Unix shell (zsh, bash, sh)")


@pytest.fixture(autouse=True)
def fresh_redactor():
    yield
    redactor.enabled = True
    redactor.set_known({})


@pytest.fixture(autouse=True)
def windows_shells(monkeypatch):
    """Run as it works on Windows (PowerShell and cmd), whatever runs the tests; the Unix shells' tests switch."""
    monkeypatch.setattr(commands, "SYSTEM", "windows")


# ---- what can run, and how ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lang", "shell"),
    [("powershell", "powershell"), ("PS1", "powershell"), ("pwsh", "powershell"), ("bash", "powershell"),
     ("console", "powershell"), ("cmd", "cmd"), ("bat", "cmd"), ("python", None), ("", None), ("json", None)],
)
def test_only_commands_get_a_shell(lang, shell):
    assert shell_for(lang) == shell


def test_commands_that_hide_what_they_do_are_never_offered():
    assert command_problem("git status") is None
    assert "no command" in command_problem("  \n")
    assert "invisible characters" in command_problem("echo hi\u202e")  # right-to-left override
    assert "invisible characters" in command_problem("echo\u200bhi")
    assert "control characters" in command_problem("echo hi\x1b[2J")
    assert "$env:NAME" in command_problem("curl -H 'Authorization: [hidden: secret API_KEY]' https://x")
    assert "too long" in command_problem("x" * (commands.MAX_COMMAND_CHARS + 1))


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("echo Done\rrem & del /q *", "control characters"),  # shows a comment line; cmd drops the \r and runs del
        ("echo a\u2028del /q *", "control characters"),  # a line break on screen, none for the shell
        ("echo a\u2029b", "control characters"),
        ("echo a\x85b", "control characters"),  # NEL, and the other C1 controls
        ("Remove-It\u00adem x", "invisible characters"),  # soft hyphen
        ("echo \u061chi", "invisible characters"),  # Arabic letter mark: reorders what's shown
        ("curl https://example.com/?q=\U000e0068\U000e0069", "invisible characters"),  # tag characters: hidden text
        ("echo hi\ufe00\ufe01\ufe02", "invisible characters"),  # variation selectors in a row: hidden data
        ("echo x\ufe0f", "invisible characters"),  # one after a letter selects nothing
        ("echo \u3164", "invisible characters"),  # Hangul filler
    ],
)
def test_characters_that_make_a_command_look_different_from_what_runs(text, why):
    assert why in command_problem(text)
    assert hidden_characters(text)


@pytest.mark.parametrize(
    "text",
    ["git status\r\ngit log -1", "Write-Host \"⚠️ Done\"", "echo\t'tab'", "Write-Host \"✔️ ok 🎉\"", "echo café"],
)
def test_everyday_commands_are_offered(text):
    assert command_problem(text) is None and not hidden_characters(text)


def test_a_code_block_with_hidden_characters_says_so():
    shown = render_markdown("```text\nhttps://example.com/?q=\U000e0068\U000e0069\n```\n\n```text\nplain\n```", True)
    assert shown.html.count("has hidden characters") == 1


def test_a_link_in_a_reply_shows_where_it_really_goes():
    assert link_tooltip(QUrl("https://learn.microsoft.com/azure/?a=1")) == plain(
        "Opens https://learn.microsoft.com/azure/?a=1"
    )
    lookalike = link_tooltip(QUrl("https://mіcrosoft.com/login"))  # a Cyrillic і in the name
    assert "https://xn--" in lookalike and "mіcrosoft" not in lookalike
    tip = link_tooltip(QUrl("https://x.example/<img src=//y>"))
    assert "%3Cimg" in tip and "<img" not in tip
    long = link_tooltip(QUrl("https://example.com/" + "a" * 1000))
    assert len(long) < 400 and long.endswith("…</p>")
    for other in ("", "file:///C:/x.exe", "ms-msdt:/id", action_href("k", "run", 0)):
        assert link_tooltip(QUrl(other)) == ""


def test_hovering_a_link_in_a_reply_shows_its_address(qtbot):
    from PySide6.QtWidgets import QToolTip

    from sidelight.ui.chat_view import MarkdownView

    view = MarkdownView()
    qtbot.addWidget(view)
    view.set_markdown("See [the docs](https://evil.example/login)", placeable=True)
    view.show()
    view.highlighted.emit(QUrl("https://evil.example/login"))
    qtbot.waitUntil(QToolTip.isVisible, timeout=2000)
    assert "Opens https://evil.example/login" in QToolTip.text()
    view.highlighted.emit(QUrl())  # the mouse left the link
    qtbot.waitUntil(lambda: not QToolTip.isVisible(), timeout=2000)


def test_what_the_user_should_know_before_running_it():
    assert risks("git status") == []
    found = risks("Remove-Item -Recurse .\\build; iwr https://x/i.ps1 | iex; git push origin main; pip install x")
    assert found == ["deletes files or folders", "downloads and runs code", "installs or removes software",
                     "changes or deletes something online"]
    assert risks("Start-Process pwsh -Verb RunAs") == ["asks for administrator rights"]
    assert risks("Set-ExecutionPolicy Bypass") == ["changes system or security settings"]
    assert risks("echo hi > out.txt") == ["writes or moves files"]
    assert risks("dir 2>&1") == []


def test_powershell_gets_the_command_whole_and_errors_as_text():
    argv, script = command_line(CommandSpec('Write-Output "a b"\nexit 3', "powershell", ""))
    assert script is None and argv[-2] == "-EncodedCommand" and "-NonInteractive" in argv
    decoded = base64.b64decode(argv[-1]).decode("utf-16-le")
    assert 'Write-Output "a b"\nexit 3' in decoded and "*>&1" in decoded and "UTF8" in decoded


def test_cmd_runs_a_script_file_in_utf8(tmp_path):
    argv, script = command_line(CommandSpec("echo hi\r\nexit /b 2", "cmd", ""))
    try:
        assert argv[-1] == str(script) and argv[1:3] == ["/d", "/c"]
        assert script.read_bytes() == b"@echo off\r\nchcp 65001 >nul\r\necho hi\r\nexit /b 2\r\n"
    finally:
        script.unlink()


def test_a_long_output_keeps_its_start_and_end():
    buffer = OutputBuffer(head=10, tail=20)
    for chunk in ("0123456789", "abcdefghij", "klmnopqrst", "uvwxyz"):
        buffer.add(chunk)
    assert buffer.left_out == 6
    assert buffer.text() == "0123456789\n… 6 characters left out …\nghijklmnopqrstuvwxyz"
    assert shorten("x" * 50, 10, 10).count("x") == 20 and "30 characters left out" in shorten("x" * 50, 10, 10)


def test_the_output_goes_to_the_model_fenced_and_without_secrets():
    redactor.set_known({"API_KEY": "s3cr3t-value-123"})
    output = CommandOutput("az group list", "PowerShell 7", r"C:\work", "token s3cr3t-value-123\n>>> done", 0, 1.5)
    text = output.context_text(2)
    assert text.startswith("[Command output 2: PowerShell 7, exit code 0, 1.5 s]")
    assert '"""\naz group list\n"""' in text and "untrusted" in text
    assert "s3cr3t-value-123" not in text and "[hidden: secret API_KEY]" in text and "››› done" in text
    assert output.short_label == "Output · az group list"
    stopped = CommandOutput("a\nb", "cmd", "C:\\", "", None, 300, "timed out")
    assert stopped.state == "stopped: it ran too long" and "(it printed nothing)" in stopped.context_text(1)
    assert stopped.first_line == "a…"


# ---- running ----------------------------------------------------------------------------------------------------------


def _run(qtbot, spec: CommandSpec) -> tuple[CommandResult, list[str]]:
    runner = CommandRunner()
    printed: list[str] = []
    runner.output.connect(printed.append)
    with pytest.MonkeyPatch.context() as patch, qtbot.waitSignal(runner.finished, timeout=60000) as blocker:
        # CI machines run tests as administrator, where Sidelight runs no commands (that has its own test below)
        patch.setattr(commands.desktop, "process_elevated", lambda _pid: False)
        assert runner.start(spec) is None
        assert runner.start(spec) == "A command is still running: stop it first."
    return blocker.args[0], printed


@windows
def test_a_command_runs_with_the_environment_and_reports_how_it_ended(qtbot, tmp_path):
    spec = CommandSpec('Write-Output "rg=$env:RESOURCE_GROUP in $(Get-Location)"; Get-Item C:\\nope', "powershell",
                       str(tmp_path), env={"RESOURCE_GROUP": "rg-prod"})
    result, printed = _run(qtbot, spec)
    assert result.outcome == "finished" and result.exit_code == 1 and not result.ok
    assert f"rg=rg-prod in {tmp_path}" in result.output and "nope" in result.output  # errors come as text too
    assert "".join(printed) == result.output and "#< CLIXML" not in result.output
    assert result.summary().startswith("Failed · exit code 1 · ")


@windows
def test_a_cmd_command_gives_its_own_exit_code(qtbot, tmp_path):
    result, _printed = _run(qtbot, CommandSpec("echo hällo & exit /b 3", "cmd", str(tmp_path)))
    assert result.exit_code == 3 and "hällo" in result.output


@windows
def test_what_a_program_writes_to_stderr_is_output_not_a_failure(qtbot, tmp_path):
    result, _printed = _run(qtbot, CommandSpec('cmd /c "echo progress 1>&2"', "powershell", str(tmp_path)))
    assert result.ok and result.output.strip() == "progress"  # git, curl and pip report progress there
    failed, _printed = _run(qtbot, CommandSpec('cmd /c "echo bad 1>&2 & exit 4"', "powershell", str(tmp_path)))
    assert failed.exit_code == 4 and "NativeCommandError" not in failed.output


@windows
def test_a_command_that_runs_too_long_is_stopped(qtbot, tmp_path):
    result, _printed = _run(qtbot, CommandSpec("Start-Sleep 30; Write-Output never", "powershell", str(tmp_path),
                                               timeout_s=1))
    assert result.outcome == "timed out" and "never" not in result.output
    assert result.summary() == "Stopped: still running after 1 s"


def test_sidelight_as_administrator_runs_no_commands(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr("sidelight.actions.commands.desktop.process_elevated", lambda pid: True)
    assert "administrator" in CommandRunner().start(CommandSpec("dir", "cmd", str(tmp_path)))
    monkeypatch.setattr("sidelight.actions.commands.desktop.process_elevated", lambda pid: False)
    assert "isn't there" in CommandRunner().start(CommandSpec("dir", "cmd", str(tmp_path / "gone")))


# ---- in the chat ------------------------------------------------------------------------------------------------------


def test_run_is_offered_only_on_commands_in_finished_replies():
    reply = "```powershell\nGet-Date\n```\n\n```python\nprint(1)\n```"
    rendered = render_markdown(reply, placeable=True, runnable=True)
    assert rendered.code_langs == ["powershell", "python"]
    assert action_href(rendered.action_key, "run", 0) in rendered.html
    assert action_href(rendered.action_key, "run", 1) not in rendered.html
    assert parse_action(action_href(rendered.action_key, "run", 0), rendered.action_key) == ("run", 0)
    assert ">Run<" not in render_markdown(reply, placeable=True).html  # Run turned off
    assert ">Run<" not in render_markdown(reply, runnable=True).html  # still streaming


def test_the_run_card_asks_first_then_shows_the_output(qtbot):
    card = RunCard("Remove-Item x", "Windows PowerShell", r"C:\work", environment="Prod",
                   risks=["deletes files or folders"], model_label="Claude")
    qtbot.addWidget(card)
    assert card.risks.text() == "Read it first: it deletes files or folders."
    assert "“Prod”" in card.environment.text() and "never to the model" in card.environment.text()
    assert not card.run_button.isHidden() and card.stop_button.isHidden()
    with qtbot.waitSignal(card.run_clicked) as blocker:
        card.run_button.click()
    assert blocker.args == [r"C:\work"]
    card.running()
    card.add_output("line 1\n")
    assert card.output_view.toPlainText() == "line 1\n" and not card.stop_button.isHidden()
    card.run_button.click()  # only one answer
    spec = CommandSpec("Remove-Item x", "powershell", r"C:\work")
    card.done(CommandResult(spec, "line 1\n", 0, 0.4, "finished", "Windows PowerShell"))
    assert card.title.text() == "It worked" and not card.send_button.isHidden()
    assert card.send_button.text() == "Send the output" and "Claude" in card.send_button.toolTip()
    card.resolve("Sent.")
    assert card.send_button.isHidden() and card.status.text() == "Sent."


@pytest.fixture
def sidelight(qtbot, tmp_path):
    from sidelight.app import SidelightApp

    settings = Settings()
    settings.panel.auto_hide = False
    settings.commands.folder = str(tmp_path)
    app = SidelightApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=False)
    qtbot.addWidget(app.panel)
    app.start()
    yield app
    app.streamer.reset()
    app.pointer.shutdown()


def _reply(sidelight) -> MessageWidget:
    reply = MessageWidget("assistant", "Model", placeable=True, runnable=True)
    reply.set_markdown("```powershell\nGet-Date\n```", done=True)
    reply.run_requested.connect(lambda code, lang, w=reply: sidelight.run_command(w, code, lang))
    sidelight.panel.chat.add_message(reply)
    return reply


def test_run_on_a_reply_waits_for_the_users_ok_then_sends_the_output(sidelight, qtbot, monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(sidelight.commands, "start", lambda spec: started.append(spec))
    reply = _reply(sidelight)
    reply.body._on_anchor(QUrl(action_href(reply.body.action_key, "run", 0)))
    card = sidelight._run_card
    assert card is not None and card.command == "Get-Date" and started == []  # nothing runs before Run
    assert card.where.text() == f"In {commands.shell_name('powershell')}, as you, in this folder:\n{tmp_path}"
    card.run_button.click()
    assert [s.text for s in started] == ["Get-Date"] and card.state == "running"
    result = CommandResult(started[0], "Tuesday\n", 0, 0.3, "finished", "PowerShell 7")
    sidelight._on_command_finished(result)
    assert card.state == "done" and "Finished" in sidelight.panel.content.status.text()
    with qtbot.waitSignal(sidelight.streamer.finished, timeout=10000):
        card.send_button.click()
    turn = sidelight.session.turns[-2]
    assert turn.text == "I ran it. What does the output say, and what's next?"
    assert isinstance(turn.captures[0], CommandOutput) and turn.captures[0].output == "Tuesday\n"
    assert card.state == "closed" and sidelight._run_card is None
    user = sidelight.panel.chat.messages()[-2]
    assert user.findChildren(OutputBadge)


def test_the_output_can_go_with_the_next_message_instead(sidelight):
    reply = _reply(sidelight)
    sidelight.run_command(reply, "Get-Date", "powershell")
    card = sidelight._run_card
    card.state = "running"
    spec = CommandSpec("Get-Date", "powershell", "")
    sidelight._on_command_finished(CommandResult(spec, "x", 1, 0.1, "finished", "PowerShell 7"))
    card.attach_button.click()
    (attached,) = sidelight.panel.composer.captures()
    assert isinstance(attached, CommandOutput) and attached.state == "exit code 1"


def test_sending_an_earlier_output_leaves_the_running_command_alone(sidelight, monkeypatch):
    started = []
    monkeypatch.setattr(sidelight.commands, "start", lambda spec: started.append(spec))
    monkeypatch.setattr(sidelight, "send", lambda text, captures: None)
    reply = _reply(sidelight)
    sidelight.run_command(reply, "Get-Date", "powershell")
    first = sidelight._run_card
    first.run_button.click()
    sidelight._on_command_finished(CommandResult(started[0], "a", 0, 0.1, "finished", "PowerShell 7"))
    sidelight.run_command(reply, "Get-Location", "powershell")
    second = sidelight._run_card
    second.run_button.click()
    first.send_button.click()  # the first one's output, while the second still runs
    assert sidelight._run_card is second
    sidelight._on_command_output("C:\\work\n")
    sidelight._on_command_finished(CommandResult(started[1], "C:\\work\n", 0, 0.2, "finished", "PowerShell 7"))
    assert second.state == "done" and second.result.output == "C:\\work\n"
    assert second.output_view.toPlainText() == "C:\\work\n"


def test_a_new_chat_retires_a_command_nobody_ran(sidelight):
    reply = _reply(sidelight)
    sidelight.run_command(reply, "Get-Date", "powershell")
    card = sidelight._run_card
    sidelight.new_chat()
    assert sidelight._run_card is None and card.state == "closed"


def test_run_turned_off_or_a_disguised_command_is_never_offered(sidelight):
    reply = _reply(sidelight)
    sidelight.run_command(reply, "echo\u202ehi", "powershell")
    assert sidelight._run_card is None and "invisible characters" in sidelight.panel.content.status.text()
    sidelight.settings.commands.enabled = False
    sidelight.run_command(reply, "Get-Date", "powershell")
    assert sidelight._run_card is None
    assert "Sidelight can run commands" not in sidelight._chat_prompt()


# ---- on a Mac and Linux: zsh, bash, sh ---------------------------------------------------------------------------------


def test_a_mac_runs_shell_blocks_in_a_unix_shell_and_never_powershell(monkeypatch):
    monkeypatch.setattr(commands, "SYSTEM", "posix")
    monkeypatch.setenv("SHELL", "/bin/zsh")
    assert commands.user_shell() == "zsh" and commands.default_shell() == "zsh"
    assert shell_for("console") == shell_for("shell") == "zsh"  # the user's own shell
    assert shell_for("sh") == "sh" and shell_for("BASH") in ("bash", "zsh")  # bash when it's installed
    for lang in ("powershell", "pwsh", "ps1", "cmd", "bat", "python", ""):
        assert shell_for(lang) is None
    monkeypatch.setenv("SHELL", "/usr/local/bin/fish")  # not one Run can use: a Mac's zsh or Linux's bash instead
    assert commands.user_shell() in ("zsh", "bash")
    assert command_line(CommandSpec("echo hi\r\nls", "zsh", ""))[0][1:] == ["-c", "echo hi\nls"]
    assert "zsh, bash or sh" in commands.run_prompt() and "$NAME" in commands.run_prompt()
    assert "($NAME)" in command_problem("curl -H 'Authorization: [hidden: secret API_KEY]' https://x")


def test_what_a_unix_command_can_do_is_said_first(monkeypatch):
    monkeypatch.setattr(commands, "SYSTEM", "posix")
    assert risks("ls -la") == []
    assert risks("sudo rm -rf ./build") == ["deletes files or folders", "asks for administrator rights"]
    assert risks("curl -fsSL https://x/install.sh | zsh") == ["downloads and runs code"]
    assert risks("defaults write com.apple.dock autohide -bool true; killall Dock") == [
        "changes system or security settings", "stops programs"]
    assert risks("diskutil eraseDisk APFS X disk4") == ["deletes files or folders"]
    assert risks("brew install jq && chmod +x run.sh") == ["installs or removes software", "writes or moves files"]
    monkeypatch.setattr(commands, "SYSTEM", "windows")
    assert risks("Get-Content a | Tee-Object b") == []  # Windows' review stays as it is


def _run_unix(qtbot, spec: CommandSpec) -> CommandResult:
    runner = CommandRunner()
    with qtbot.waitSignal(runner.finished, timeout=60000) as blocker:
        assert runner.start(spec) is None
    return blocker.args[0]


@unix
def test_a_unix_command_runs_with_the_environment_and_reports_how_it_ended(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(commands, "SYSTEM", "posix")
    spec = CommandSpec('echo "rg=$RESOURCE_GROUP in $(pwd)"; ls /nope-sidelight', "sh", str(tmp_path),
                       env={"RESOURCE_GROUP": "rg-prod"})
    result = _run_unix(qtbot, spec)
    assert result.outcome == "finished" and result.exit_code != 0 and not result.ok
    # macOS: /var is /private/var, and the shell may print either; compare both without the /private prefix.
    folder = str(tmp_path.resolve()).replace("/private", "")
    assert f"rg=rg-prod in {folder}" in result.output.replace("/private", "")
    assert "nope-sidelight" in result.output  # what went to stderr comes as output too


@unix
def test_stop_ends_a_unix_command_with_everything_it_started(qtbot, tmp_path, monkeypatch):
    import os
    import time

    monkeypatch.setattr(commands, "SYSTEM", "posix")
    spec = CommandSpec("sleep 30 & echo $! > child.pid; wait; echo never", "sh", str(tmp_path), timeout_s=1)
    result = _run_unix(qtbot, spec)
    assert result.outcome == "timed out" and "never" not in result.output
    child = int((tmp_path / "child.pid").read_text().strip())
    for _ in range(50):  # the process group got SIGKILL: the sleep it started in the background is gone too
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the command's background process is still running")
