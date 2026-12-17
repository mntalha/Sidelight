"""One Sidelight per user. Starting it again brings the running one forward, unless the one started is another build
(an update, or another copy): then the running one closes for it, when nothing is going on in it. ``--quit`` asks the
running one to close: the installer does that before it replaces the app.

A launch says ``show <build>`` (``permissions <build>`` with --permissions: show, and open Settings → Permissions);
the running Sidelight answers ``shown``, ``handing over`` (it closes, and the launch waits for it to be gone) or
``busy`` (it says why in its panel). One from before it could hand over doesn't answer."""

from __future__ import annotations

import contextlib
import hashlib
import sys
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from shiboken6 import isValid

from sidelight import __version__
from sidelight.platform import win32

SHOW, QUIT, PERMISSIONS = "show", "quit", "permissions"  # what a launch says, --quit says, --permissions says
HANDOVER, OTHER = "handover", "other"  # also from message_received: close for another build / another build waits
SHOWN, HANDING_OVER, BUSY = "shown", "handing over", "busy"  # the running Sidelight's answers to a launch
READ_WAIT_MS = 1000  # how long a connection may take to say what it wants; nothing said by then means "show"
ANSWER_WAIT_MS = 3000  # how long a launch waits for the running Sidelight to answer
HANDOVER_WAIT_S = 20.0  # and then for it to have closed (it tidies up first)


def build_id() -> str:
    """What this Sidelight is, to tell it apart from one that's running: its version and its files (the app's .exe,
    or the source files when it runs from source). An update, or a copy in another folder, is another build."""
    if getattr(sys, "frozen", False):
        files = [Path(sys.executable)]
    else:
        files = sorted(Path(__file__).resolve().parent.rglob("*.py"))
    digest = hashlib.sha256(__version__.encode())
    for path in files:
        with contextlib.suppress(OSError):
            stat = path.stat()
            digest.update(f"{path}:{stat.st_size}:{stat.st_mtime_ns}\n".encode())
    return digest.hexdigest()[:16]


def ask(name: str, message: str, wait_ms: int = ANSWER_WAIT_MS) -> str | None:
    """Say ``message`` to the Sidelight listening as ``name``; its answer. "" from one that doesn't answer (from before
    Sidelight could hand over, or stuck); None when none is running."""
    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(400):
        return None
    socket.write(message.encode("ascii", "replace"))
    socket.flush()
    socket.waitForBytesWritten(400)
    answer = b""
    deadline = time.monotonic() + wait_ms / 1000
    while b"\n" not in answer and time.monotonic() < deadline:
        if socket.state() != QLocalSocket.LocalSocketState.ConnectedState:
            break
        if socket.waitForReadyRead(100):
            answer += bytes(socket.readAll().data())
    answer += bytes(socket.readAll().data())
    socket.disconnectFromServer()
    return answer.decode("ascii", "replace").strip()


def send(name: str, message: str) -> bool:
    """Tell the instance listening as ``name`` to ``message`` (show | quit); False when none is running."""
    return ask(name, message) is not None


def listening(name: str) -> bool:
    """Whether a Sidelight listens as ``name`` (looked for, not talked to, on Windows)."""
    if win32.IS_WINDOWS:
        return win32.pipe_exists(name)
    socket = QLocalSocket()
    socket.connectToServer(name)
    found = socket.waitForConnected(100)
    socket.abort()
    return found


def wait_until_gone(name: str, seconds: float = HANDOVER_WAIT_S) -> bool:
    """Wait for the Sidelight listening as ``name`` to have closed; False if it's still there after ``seconds``."""
    deadline = time.monotonic() + seconds
    while listening(name):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.1)
    return True


class SingleInstance(QObject):
    message_received = Signal(str)  # show | permissions | quit | handover (close: another build started) | other

    def __init__(self, name: str, parent: QObject | None = None, *, build: str | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self.build = build_id() if build is None else build
        self.reply: str | None = None  # what the Sidelight running answered this launch (None: none was running)
        self.can_hand_over: Callable[[], bool] = lambda: True  # whether this one may close for another build now
        self._server: QLocalServer | None = None

    def acquire(self, verb: str = SHOW) -> bool:
        """True if we are the first instance, or the one running was another build and has closed for us. Otherwise
        the running one shows itself (``verb``: show, or permissions), and :attr:`reply` says what it answered."""
        self.reply = ask(self.name, f"{verb} {self.build}")
        if self.reply == HANDING_OVER:
            if not wait_until_gone(self.name):
                return False
        elif self.reply is not None:
            return False
        return self._listen()

    def take_over(self) -> bool:
        """Ask the Sidelight running to close (one that can't hand over by itself), wait for it, and be the instance
        instead; False if it didn't close."""
        if send(self.name, QUIT) and not wait_until_gone(self.name):
            return False
        return self._listen()

    def close(self) -> None:
        """Stop listening and let go of the connections still open: the next start goes ahead on its own."""
        if self._server is not None:
            for connection in self._server.findChildren(QLocalSocket):
                connection.abort()
            self._server.close()

    def _listen(self) -> bool:
        QLocalServer.removeServer(self.name)  # clears a stale endpoint left by a crash
        self._server = QLocalServer(self)
        # Only this Windows account may connect: by default other users' sessions on the PC (a shared or terminal
        # server) could open the pipe, and one that says nothing counts as "show".
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._on_connection)
        return self._server.listen(self.name)

    def _decide(self, said: str) -> tuple[str, str]:
        """(what to tell the app, what to answer) for what a connection said."""
        verb, _, build = said.partition(" ")
        if verb == QUIT:
            return QUIT, ""
        if build and build != self.build:
            return (HANDOVER, HANDING_OVER) if self.can_hand_over() else (OTHER, BUSY)
        return (PERMISSIONS if verb == PERMISSIONS else SHOW), SHOWN

    def _on_connection(self) -> None:
        # The client writes, then waits for the answer (or for Sidelight to close the connection). An older client that
        # disconnects right away (or one that says nothing) means "show": each connection is answered once, whichever
        # comes first.
        while self._server is not None and self._server.hasPendingConnections():
            connection = self._server.nextPendingConnection()
            answered: list[bool] = []

            def answer(connection=connection, answered=answered) -> None:
                if answered or not isValid(connection):  # gone with the server, as Sidelight closes
                    return
                answered.append(True)
                try:
                    said = bytes(connection.readAll().data()).decode("ascii", "replace").strip().lower()
                except RuntimeError:  # deleted meanwhile (Sidelight closing): nothing to answer
                    return
                message, reply = self._decide(said)
                if reply and connection.state() == QLocalSocket.LocalSocketState.ConnectedState:
                    connection.write(f"{reply}\n".encode("ascii"))
                    connection.flush()
                    connection.waitForBytesWritten(200)
                connection.deleteLater()  # not closed right here: this may run inside the socket's own signal
                QTimer.singleShot(0, lambda: self.message_received.emit(message))

            connection.readyRead.connect(answer)
            connection.disconnected.connect(answer)
            timer = QTimer(connection)  # goes with the connection (a pending singleShot would outlive it and crash)
            timer.setSingleShot(True)
            timer.timeout.connect(answer)
            timer.start(READ_WAIT_MS)
            if connection.bytesAvailable() or connection.state() != QLocalSocket.LocalSocketState.ConnectedState:
                answer()
