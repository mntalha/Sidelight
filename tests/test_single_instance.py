"""One Sidelight at a time: starting it again brings the running one forward, unless it's another build (an update, or
another copy): then the running one makes way for it, if nothing is going on in it."""

import sys
import uuid

import pytest
from PySide6.QtCore import QProcess
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QMessageBox

from sidelight.config import MemorySecretStore, Settings
from sidelight.platform import win32
from sidelight.single_instance import HANDOVER, OTHER, PERMISSIONS, SHOW, SingleInstance, build_id, listening

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows named pipes")


def unique() -> str:
    return f"sidelight-test-{uuid.uuid4().hex}"


def start(name: str, build: str, method: str = "acquire", *args: str) -> QProcess:
    """Another Sidelight starting, in a process of its own (it waits on the one running, which needs this one's
    event loop to answer)."""
    code = (
        "import sys, sidelight; from PySide6.QtCore import QCoreApplication; app = QCoreApplication(sys.argv); "
        "from sidelight.single_instance import SingleInstance; "
        f"i = SingleInstance({name!r}, build={build!r}); ok = i.{method}(*{args!r}); print(ok, repr(i.reply), flush=True)"
    )
    process = QProcess()
    process.start(sys.executable, ["-c", code])
    assert process.waitForStarted(10000)
    return process


def outcome(qtbot, process: QProcess) -> str:
    qtbot.waitUntil(lambda: process.state() == QProcess.ProcessState.NotRunning, timeout=40000)
    return bytes(process.readAllStandardOutput().data()).decode().strip()


def test_starting_the_same_build_again_brings_the_running_one_forward(qtbot):
    name = unique()
    running = SingleInstance(name, build="aaaa")
    assert running.acquire()
    with qtbot.waitSignal(running.message_received, timeout=20000) as blocker:
        process = start(name, "aaaa")
    assert blocker.args == [SHOW]
    assert outcome(qtbot, process) == "False 'shown'"
    with qtbot.waitSignal(running.message_received, timeout=20000) as blocker:
        process = start(name, "aaaa", "acquire", PERMISSIONS)  # sidelight --permissions
    assert blocker.args == [PERMISSIONS]
    assert outcome(qtbot, process) == "False 'shown'"


def test_another_build_takes_over_from_one_with_nothing_going_on(qtbot):
    name = unique()
    running = SingleInstance(name, build="aaaa")
    assert running.acquire()
    with qtbot.waitSignal(running.message_received, timeout=20000) as blocker:
        process = start(name, "bbbb")
    assert blocker.args == [HANDOVER]
    running.close()  # what quitting does to it
    assert outcome(qtbot, process) == "True 'handing over'"


def test_a_busy_sidelight_stays_and_tells_the_other_build_so(qtbot):
    name = unique()
    running = SingleInstance(name, build="aaaa")
    running.can_hand_over = lambda: False
    assert running.acquire()
    with qtbot.waitSignal(running.message_received, timeout=20000) as blocker:
        process = start(name, "bbbb")
    assert blocker.args == [OTHER]
    assert outcome(qtbot, process) == "False 'busy'"


def test_a_sidelight_from_before_it_could_hand_over_is_told_apart_and_can_be_closed(qtbot):
    name = unique()
    earlier = QLocalServer()  # how an earlier Sidelight listened: it reads what's said, and never answers
    told: list[bytes] = []

    def on_connection() -> None:
        while earlier.hasPendingConnections():
            connection = earlier.nextPendingConnection()

            def read(connection=connection) -> None:
                said = bytes(connection.readAll().data()).strip()
                told.append(said)
                if said == b"quit":
                    earlier.close()  # it quits
                connection.deleteLater()

            connection.readyRead.connect(read)

    earlier.newConnection.connect(on_connection)
    assert earlier.listen(name)
    assert outcome(qtbot, start(name, "bbbb")) == "False ''"  # no answer: the start asks the user what to do
    assert outcome(qtbot, start(name, "bbbb", method="take_over")).startswith("True")
    assert told == [b"show bbbb", b"quit"]


def test_a_build_is_told_apart_by_its_files(monkeypatch, tmp_path):
    assert build_id() == build_id() and len(build_id()) == 16
    exe = tmp_path / "Sidelight.exe"
    exe.write_bytes(b"one")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    first = build_id()
    exe.write_bytes(b"two!")  # an update
    assert build_id() != first


def test_closing_for_another_sidelight_leaves_its_running_note_alone(tmp_path):
    from sidelight import crash

    assert not crash.begin_session(tmp_path)
    crash.end_session(tmp_path)  # this one's own note: it ended the way it should
    assert not (tmp_path / crash.MARKER).exists()
    (tmp_path / crash.MARKER).write_text("pid 999999, started 2026-10-28 17:30:00\n", encoding="utf-8")
    crash.end_session(tmp_path)  # the note of the Sidelight that took over from this one
    assert (tmp_path / crash.MARKER).exists()


def test_the_pipe_goes_as_soon_as_the_running_one_lets_go(qtbot):
    name = unique()
    running = SingleInstance(name, build="aaaa")
    assert running.acquire()
    with qtbot.waitSignal(running.message_received, timeout=20000):
        process = start(name, "aaaa")  # a connection it has answered, maybe not yet deleted
    running.close()
    assert outcome(qtbot, process) == "False 'shown'"
    qtbot.waitUntil(lambda: not listening(name), timeout=3000)


@windows
def test_the_running_sidelight_is_looked_for_without_being_talked_to(qtbot):
    name = unique()
    assert not win32.pipe_exists(name) and not listening(name)
    server = QLocalServer()
    connections: list[bool] = []
    server.newConnection.connect(lambda: connections.append(True))
    assert server.listen(name)
    assert win32.pipe_exists(name) and listening(name)
    qtbot.wait(200)
    assert connections == []
    server.close()
    assert not win32.pipe_exists(name)


def test_sidelight_makes_way_only_with_nothing_going_on(qtbot, monkeypatch):
    from sidelight.app import SidelightApp

    settings = Settings()
    settings.panel.auto_hide = False
    app = SidelightApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=False)
    qtbot.addWidget(app.panel)
    app.start()
    assert app.can_hand_over()
    app.panel.composer.input.setPlainText("half a question")  # it would be lost
    assert not app.can_hand_over()
    app.panel.composer.input.clear()
    with monkeypatch.context() as patch:
        patch.setattr(type(app.streamer), "busy", property(lambda _self: True))  # an answer on its way
        assert not app.can_hand_over()
    with monkeypatch.context() as patch:
        patch.setattr(type(app.commands), "busy", property(lambda _self: True))  # a command running
        assert not app.can_hand_over()
    assert app.can_hand_over()

    app.panel.collapse()
    app.on_instance_message(OTHER)
    assert not app.panel.is_collapsed and "Another version of Sidelight was started" in app.panel.content.status.text()
    closed: list[bool] = []
    monkeypatch.setattr(app, "quit", lambda: closed.append(True))
    app.on_instance_message(HANDOVER)
    assert closed == [True]
    app.pointer.shutdown()


def test_a_start_that_finds_an_earlier_sidelight_asks_before_closing_it(monkeypatch):
    from sidelight import app as app_module

    instance = SingleInstance(unique(), build="bbbb")
    taken: list[bool] = []
    monkeypatch.setattr(instance, "take_over", lambda: taken.append(True) or True)
    asked: list[str] = []

    def yes(*args, **_kwargs):
        asked.append(args[2])
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(app_module.QMessageBox, "question", yes)
    informed: list[str] = []
    monkeypatch.setattr(app_module.QMessageBox, "information", lambda *args, **_kwargs: informed.append(args[2]))
    instance.reply = ""  # it didn't answer: from before Sidelight could hand over
    assert app_module._start_anyway(instance) and taken == [True] and "earlier Sidelight" in asked[0]
    for reply in ("shown", "busy", "handing over"):  # it showed itself, or says why not, or is still closing
        instance.reply = reply
        assert not app_module._start_anyway(instance)
    assert taken == [True] and len(asked) == 1 and informed == [
        "The Sidelight that was running is still closing. Start Sidelight again in a moment."
    ]
    monkeypatch.setattr(app_module.QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    instance.reply = ""
    assert not app_module._start_anyway(instance) and taken == [True]
