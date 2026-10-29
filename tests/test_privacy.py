"""Privacy: secrets hidden before anything is sent, conversations deleted from disk, crash capture, Settings → Privacy,
--quit for the installer, and names for screen readers."""

import json
import logging
import subprocess
import sys
import threading
import uuid
import zipfile

import pytest
from PySide6.QtCore import QEventLoop, QProcess, QTimer
from PySide6.QtWidgets import QAbstractButton, QMessageBox

from sidelight import crash, privacy
from sidelight.capture.models import WebPage, fence_safe
from sidelight.config import MemorySecretStore, Settings
from sidelight.llm import copilot as cp
from sidelight.llm.copilot import CopilotService, SessionLedger, delete_session_files, stored_sessions
from sidelight.redact import LogFilter, has_hidden, redact, redactor
from sidelight.single_instance import QUIT, SingleInstance
from sidelight.ui.settings_dialog import SettingsDialog

GITHUB_TOKEN = "ghp_" + "a1B2c3D4e5" * 4
JWT = ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0NTY3ODkwIn0", "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"])
# Fake secrets, built at run time so secret scanners have nothing to flag in the repository.
OPENAI_KEY = "sk-" + "proj-" + "abcdefghijklmnopqrstuvwxyz0123"
STORAGE_KEY = "abcdEFGH1234ijklMNOP5678" + "qrstUVWX9012yzAB+/=="
AWS_KEY_ID = "AKIA" + "IOSFODNN7EXAMPLE"
PEM_KEY = "\n".join(
    ["-----BEGIN RSA " + "PRIVATE KEY-----", "MIIEowIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo4lgOEePz", "-----END RSA " + "PRIVATE KEY-----"]
)


@pytest.fixture(autouse=True)
def fresh_redactor():
    redactor.enabled = True
    redactor.set_known({})
    yield
    redactor.enabled = True
    redactor.set_known({})


# ---- hiding secrets ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kept", "label"),
    [
        (f"token: {GITHUB_TOKEN}", "token: ", "GitHub token"),
        (f"export OPENAI_API_KEY={OPENAI_KEY}", "export OPENAI_API_KEY=", "API key"),
        (f'curl -H "Authorization: Bearer {JWT}" https://x', "https://x", "access token"),
        ("Authorization: Basic dXNlcjpwYXNzd29yZDEyMw==", "Authorization: Basic ", "credentials"),
        ("Server=tcp:db;User Id=admin;Password=Summer2026!;Encrypt=True", ";Encrypt=True", "password"),
        (f"AccountName=acct;AccountKey={STORAGE_KEY};Suffix=x", "AccountName=acct", "secret"),
        ("https://acct.blob.core.windows.net/c/f?sv=2022&sig=AbCdEf1234567890%2BgHiJkLmN%3D", "sv=2022", "signature"),
        ("mongodb://admin:S3cretPass@cluster0.example.net/db", "mongodb://admin:", "password"),
        ('{"password": "hunter2!x", "user": "bob"}', '"user": "bob"', "password"),
        ("Card: 4111 1111 1111 1111 exp 12/29", "exp 12/29", "card number"),
        (f"aws_access_key_id = {AWS_KEY_ID}", "aws_access_key_id = ", "AWS access key"),
        ("az login --password Passw0rd! --username me", "--username me", "password"),
        (PEM_KEY + "\nafter", "after", "private key"),
    ],
)
def test_secrets_in_text_from_the_screen_are_hidden(text, kept, label):
    hidden = redact(text)
    assert f"[hidden: {label}]" in hidden and kept in hidden
    assert has_hidden(hidden)


@pytest.mark.parametrize(
    "text",
    [
        "Password: Required",
        "Password: ********",
        "password=$env:DB_PASSWORD",
        "max_tokens: 4096 and tokens: 12",
        "Order 4111111111111112 shipped",  # not a valid card number
        "Build 2026-10-28 took 1234567890123 ms",
        "pip install sk-learn ; task-force-alpha",
        "Secret Santa: Bob",
        "550e8400-e29b-41d4-a716-446655440000",
    ],
)
def test_everyday_text_stays_as_it_is(text):
    assert redact(text) == text


def test_saved_secret_values_are_always_hidden_by_name():
    redactor.set_known({"API_KEY": "s3cr3t-value-123", "PIN": "1234"})
    assert redact("echo s3cr3t-value-123 done") == "echo [hidden: secret API_KEY] done"
    assert redact("PIN is 1234") == "PIN is 1234"  # too short to hide everywhere it shows
    redactor.enabled = False  # the patterns off: saved secrets are still hidden
    assert redact(f"{GITHUB_TOKEN} s3cr3t-value-123") == f"{GITHUB_TOKEN} [hidden: secret API_KEY]"


def test_the_redactor_says_when_what_it_hides_changes():
    version = redactor.version
    redactor.set_known({})
    redactor.enabled = True
    assert redactor.version == version  # the same as before: text hidden earlier is still hidden right
    redactor.set_known({"API_KEY": "s3cr3t-value-123"})
    assert redactor.version == version + 1
    redactor.set_known([("API_KEY", "s3cr3t-value-123")])
    assert redactor.version == version + 1
    redactor.enabled = False
    assert redactor.version == version + 2


def test_text_read_from_screens_pages_and_commands_goes_out_without_secrets(make_capture):
    page = WebPage("Keys", "https://portal.example/keys", f"Your token is {GITHUB_TOKEN}.")
    assert GITHUB_TOKEN not in page.context_text(1) and "[hidden: GitHub token]" in page.context_text(1)
    assert fence_safe(f"key={GITHUB_TOKEN} >>> end") == "key=[hidden: GitHub token] ››› end"


def test_the_log_never_keeps_a_secret():
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "Unusable answer: %r", (f"use {GITHUB_TOKEN}",), None)
    assert LogFilter().filter(record)
    assert GITHUB_TOKEN not in record.getMessage() and "[hidden: GitHub token]" in record.getMessage()


def test_a_secret_in_a_traceback_never_reaches_the_log():
    try:
        raise RuntimeError(f"401 for https://api.example/v1?key={GITHUB_TOKEN}")
    except RuntimeError:
        exc_info = sys.exc_info()
    stack = f"Stack (most recent call last):\n  File \"x.py\", line 1, in f\n    call({GITHUB_TOKEN!r})"
    record = logging.LogRecord("x", logging.ERROR, __file__, 1, "Request failed", None, exc_info, sinfo=stack)
    assert LogFilter().filter(record)
    text = logging.Formatter().format(record)  # as the log file's handler writes it
    assert "Traceback" in text and "RuntimeError: 401 for https://api.example/v1?key=" in text and "Stack" in text
    assert GITHUB_TOKEN not in text and text.count("[hidden: GitHub token]") == 2


# ---- conversations the Copilot runtime keeps on disk -------------------------------------------------------------


@pytest.fixture
def homes(tmp_path, monkeypatch):
    monkeypatch.setenv("SIDELIGHT_HOME", str(tmp_path / "sidelight"))
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-cli"))
    monkeypatch.setattr(cp, "_cleaned_up", False)
    return tmp_path / "sidelight" / "copilot", tmp_path / "copilot-cli"


def _session(home, session_id, size=100):
    folder = home / "session-state" / session_id
    folder.mkdir(parents=True)
    (folder / "events.jsonl").write_bytes(b"x" * size)
    return folder


def test_left_over_conversations_are_deleted_but_never_the_copilot_clis_own(homes):
    isolated, cli = homes
    ours_isolated = _session(isolated, str(uuid.uuid4()), 300)
    ours_in_cli = _session(cli, str(uuid.uuid4()), 200)
    theirs = _session(cli, str(uuid.uuid4()), 50)  # the user's own Copilot CLI session
    ledger = SessionLedger()
    ledger.add(ours_in_cli.name)
    ledger.add("../../escape")  # never a path: refused
    assert ledger.ids() == [ours_in_cli.name]
    assert stored_sessions(ledger) == (2, 500)
    assert delete_session_files(ledger) == (2, 500)
    assert not ours_isolated.exists() and not ours_in_cli.exists() and theirs.exists()
    assert ledger.ids() == [] and not ledger.path.exists()


def test_the_first_start_of_the_runtime_deletes_what_an_earlier_run_left_once(homes):
    isolated, _cli = homes
    first = _session(isolated, str(uuid.uuid4()))
    cp.clean_up_left_over_sessions()
    assert not first.exists()
    second = _session(isolated, str(uuid.uuid4()))  # this run's own conversation
    cp.clean_up_left_over_sessions()
    assert second.exists()


class _Session:
    def __init__(self) -> None:
        self.session_id = str(uuid.uuid4())

    def on(self, _handler):
        return lambda: None


class _Client:
    def __init__(self, fail_delete: bool = False) -> None:
        self.fail_delete, self.deleted, self.stopped = fail_delete, [], False

    async def create_session(self, **_kwargs):
        return _Session()

    async def delete_session(self, session_id):
        if self.fail_delete:
            raise RuntimeError("runtime gone")
        self.deleted.append(session_id)

    async def stop(self):
        self.stopped = True

    async def force_stop(self):
        self.stopped = True


def test_a_conversation_is_listed_until_it_is_deleted(homes):
    client = _Client()

    async def factory(_settings, _token):
        return client

    service = CopilotService(client_factory=factory)
    try:
        conversation = service.run(service._new_conversation(client, "m", "S", "chat"), 5)
        session_id = conversation.session.session_id
        assert service._ledger.ids() == [session_id]
        service.run(service._drop_conversation("chat"), 5)
        assert client.deleted == [session_id] and service._ledger.ids() == []
        client.fail_delete = True  # the runtime couldn't: it stays listed, for the next start
        conversation = service.run(service._new_conversation(client, "m", "S", "fill"), 5)
        service.run(service._drop_conversation("fill"), 5)
        assert service._ledger.ids() == [conversation.session.session_id]
    finally:
        service.shutdown()


def test_erase_stops_the_runtime_and_deletes_every_conversation(homes):
    isolated, _cli = homes
    client = _Client()

    async def factory(_settings, _token):
        return client

    service = CopilotService(client_factory=factory)
    try:
        service.run(service._client_for(cp.ProviderSettings(kind="copilot"), None), 5)
        service.run(service._new_conversation(client, "m", "S", "chat"), 5)
        _session(isolated, str(uuid.uuid4()), 1000)
        count, size = service.run(service.erase(), 10)
        assert client.stopped and len(client.deleted) == 1 and (count, size) == (1, 1000)
        assert service._client is None and not list((isolated / "session-state").iterdir())
    finally:
        service.shutdown()


# ---- crashes ----------------------------------------------------------------------------------------------------------


def test_a_session_that_did_not_end_normally_is_noticed(tmp_path):
    assert crash.begin_session(tmp_path) is False
    assert crash.begin_session(tmp_path) is True  # the marker of the last one was still there
    crash.end_session(tmp_path)
    assert crash.begin_session(tmp_path) is False


def test_errors_in_background_threads_reach_the_log(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(sys, "unraisablehook", sys.unraisablehook)
    monkeypatch.setattr(crash, "_file", None)
    with monkeypatch.context() as patch:
        patch.setattr(crash.faulthandler, "enable", lambda *args, **kwargs: None)
        crash.install(tmp_path)

        def boom():
            raise ValueError("worker broke")

        with caplog.at_level(logging.CRITICAL, logger="sidelight"):
            worker = threading.Thread(target=boom, name="sidelight-test")
            worker.start()
            worker.join()
    assert "Unhandled exception in thread sidelight-test" in caplog.text and "worker broke" in caplog.text
    assert (tmp_path / crash.CRASH_LOG).exists()
    crash._file.close()


# ---- Settings → Privacy ---------------------------------------------------------------------------------------------


def test_delete_logs_empties_the_log_in_use_and_drops_the_rest(tmp_path):
    folder = tmp_path / "logs"
    folder.mkdir()
    handler = logging.FileHandler(folder / "sidelight.log", encoding="utf-8")
    logger = logging.getLogger()
    logger.addHandler(handler)
    try:
        logging.getLogger("sidelight.test").warning("before")
        (folder / "sidelight.log.1").write_text("older", encoding="utf-8")
        (folder / "glanceai.log").write_text("legacy", encoding="utf-8")
        assert privacy.delete_logs(folder) > 0
        assert sorted(p.name for p in folder.iterdir()) == []
        logging.getLogger("sidelight.test").warning("after")
        handler.flush()
        assert (folder / "sidelight.log").read_text(encoding="utf-8").strip() == "after"  # it carries on
    finally:
        logger.removeHandler(handler)
        handler.close()


def test_a_support_report_has_the_self_test_and_logs_but_no_environment_values(tmp_path, monkeypatch):
    monkeypatch.setenv("SIDELIGHT_HOME", str(tmp_path / "home"))
    (tmp_path / "home" / "logs").mkdir(parents=True)
    (tmp_path / "home" / "logs" / "sidelight.log").write_text("log line", encoding="utf-8")
    settings = Settings.from_dict(
        {"environments": [{"name": "Prod", "variables": [{"name": "RG", "value": "rg-prod"}]}], "system_prompt": "Me"}
    )

    def fake_run(command, **_kwargs):
        report = command[command.index("--self-test") + 1]
        open(report, "w", encoding="utf-8").write("All checks passed.")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(privacy.subprocess, "run", fake_run)
    path = tmp_path / "report.zip"
    what = privacy.save_support_report(path, settings)
    assert "1 log file" in what
    with zipfile.ZipFile(path) as archive:
        assert sorted(archive.namelist()) == ["about.txt", "logs/sidelight.log", "self-test.txt", "settings.json"]
        assert archive.read("self-test.txt") == b"All checks passed."
        saved = json.loads(archive.read("settings.json"))
    assert saved["environments"][0]["variables"][0]["value"] == "(left out)" and saved["system_prompt"] == "(left out)"
    assert "rg-prod" not in json.dumps(saved)


def test_the_privacy_tab_says_what_is_kept_and_saves_the_choice(qtbot, monkeypatch):
    monkeypatch.setattr(privacy, "stored", lambda: privacy.Stored(2, 2_500_000, 3, 45_000))
    dialog = SettingsDialog(Settings(), MemorySecretStore())
    qtbot.addWidget(dialog)
    assert "Right now: 2 on disk (2.5 MB)" in dialog.conversations_label.text()
    assert "3 file(s), 45 KB" in dialog.logs_label.text()
    assert dialog.hide_secrets_check.isChecked()
    dialog.hide_secrets_check.setChecked(False)
    monkeypatch.setattr(
        "sidelight.ui.settings_dialog.QMessageBox.question", lambda *a, **k: QMessageBox.StandardButton.Yes
    )
    with qtbot.waitSignal(dialog.history_erase_requested):
        dialog.erase_button.click()
    dialog.history_erased("Done: deleted it all.")
    assert dialog.privacy_note.text() == "Done: deleted it all." and dialog.erase_button.isEnabled()
    dialog._on_save()
    assert dialog.result_settings().capture.hide_secrets is False


def test_delete_my_history_clears_the_chat_conversations_and_logs(qtbot, monkeypatch, tmp_path):
    from sidelight.app import SidelightApp
    from sidelight.chat.history import ChatHistory, new_chat_id
    from sidelight.chat.session import Turn

    monkeypatch.setattr("sidelight.app.CopilotService.current", classmethod(lambda cls: None))
    monkeypatch.setattr("sidelight.app.delete_session_files", lambda: (3, 3_000_000))
    monkeypatch.setattr("sidelight.app.privacy.delete_logs", lambda: 12_000)
    settings = Settings()
    settings.panel.auto_hide = False
    app = SidelightApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=False)
    app.history = ChatHistory(tmp_path / "history")
    app.history.save(new_chat_id(), [Turn("user", "an earlier question")])
    qtbot.addWidget(app.panel)
    app.start()
    app.session.add_user("hello")
    app.delete_history()
    qtbot.waitUntil(lambda: "deleted 1 conversation(s)" in app.panel.content.status.text(), timeout=5000)
    status = app.panel.content.status.text()
    assert "from the chat history and 3 from the Copilot runtime" in status and "emptied the logs (12 KB)" in status
    assert app.session.turns == [] and app.history.summaries() == []
    app.pointer.shutdown()


# ---- --quit, for the installer ------------------------------------------------------------------------------------


def test_another_process_can_ask_the_running_sidelight_to_quit(qtbot):
    name = f"sidelight-test-{uuid.uuid4().hex}"
    first = SingleInstance(name)
    assert first.acquire()
    code = (
        "import sys, sidelight; from PySide6.QtCore import QCoreApplication; app = QCoreApplication(sys.argv); "
        f"from sidelight.single_instance import send; sys.exit(0 if send({name!r}, {QUIT!r}) else 1)"
    )
    process = QProcess()
    with qtbot.waitSignal(first.message_received, timeout=15000) as blocker:
        process.start(sys.executable, ["-c", code])
    assert blocker.args == [QUIT]
    assert process.waitForFinished(10000) and process.exitCode() == 0


def test_quit_with_nothing_running_says_so():
    from sidelight.single_instance import send

    assert send(f"sidelight-none-{uuid.uuid4().hex}", QUIT) is False


def _pipe_security(name: str) -> tuple[str, list[str]]:
    """The owner and the access entries of the named pipe ``name``, in SDDL."""
    import ctypes
    import re
    from ctypes import wintypes

    advapi, kernel = ctypes.WinDLL("advapi32"), ctypes.WinDLL("kernel32")
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                   wintypes.DWORD, wintypes.HANDLE]
    advapi.GetSecurityInfo.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    read_control, open_existing, kernel_object, owner_and_dacl = 0x20000, 3, 6, 1 | 4
    handle = kernel.CreateFileW(rf"\\.\pipe\{name}", read_control, 0, None, open_existing, 0, None)
    assert handle not in (None, wintypes.HANDLE(-1).value)
    descriptor, text = ctypes.c_void_p(), wintypes.LPWSTR()
    try:
        assert advapi.GetSecurityInfo(handle, kernel_object, owner_and_dacl, None, None, None, None, ctypes.byref(descriptor)) == 0
        assert advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, owner_and_dacl, ctypes.byref(text), None)
        sddl = text.value
    finally:
        kernel.LocalFree(text)
        kernel.LocalFree(descriptor)
        kernel.CloseHandle(handle)
    owner = re.match(r"O:(.+?)D:", sddl).group(1)
    return owner, re.findall(r"\([^)]*\)", sddl.split("D:", 1)[1])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows named pipes")
def test_only_this_windows_account_can_reach_the_running_sidelight(qtbot):
    instance = SingleInstance(f"sidelight-test-{uuid.uuid4().hex}")
    assert instance.acquire()
    owner, entries = _pipe_security(instance.name)
    # Qt's default also lets Everyone (WD) and Anonymous (AN) open it: other users' sessions on a shared PC
    assert entries == [f"(A;;FA;;;{owner})"]


# ---- screen readers ---------------------------------------------------------------------------------------------------


def _nameless(root) -> list[str]:
    return [
        f"{type(button).__name__} {button.toolTip()[:40]!r}"
        for button in root.findChildren(QAbstractButton)
        if not button.text().strip() and not button.accessibleName().strip()
    ]


def test_every_button_has_a_name_a_screen_reader_can_read(qtbot, make_capture):
    from sidelight.app import SidelightApp
    from sidelight.ui.chat_view import MessageWidget

    settings = Settings()
    settings.panel.auto_hide = False
    app = SidelightApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=False)
    qtbot.addWidget(app.panel)
    app.start()
    app.panel.composer.add_capture(make_capture("region"))
    reply = MessageWidget("assistant", "Model", placeable=True)
    reply.set_markdown("Done.", done=True)
    app.panel.chat.add_message(reply)
    dialog = SettingsDialog(settings, MemorySecretStore())
    qtbot.addWidget(dialog)
    for root in (app.panel, dialog, app.guide.bar, app.agent_overlay.bar, app.task_box):
        assert _nameless(root) == [], root
    app.pointer.shutdown()


def test_the_fill_and_task_models_are_told_about_hidden_secrets():
    from sidelight.actions.agent import AGENT_SYSTEM_PROMPT
    from sidelight.actions.fill import FILL_SYSTEM_PROMPT

    assert "[hidden: …]" in FILL_SYSTEM_PROMPT and "[hidden: …]" in AGENT_SYSTEM_PROMPT


def test_a_connection_gone_before_it_was_read_crashes_nothing_later(qtbot):
    name = f"sidelight-test-{uuid.uuid4().hex}"
    first = SingleInstance(name)
    assert first.acquire()
    with qtbot.waitSignal(first.message_received, timeout=5000):
        assert not SingleInstance(name).acquire()
    del first  # its server and connections go while a connection still waits to be read
    loop = QEventLoop()
    QTimer.singleShot(1500, loop.quit)  # past the read timeout
    loop.exec()
