"""Allow one running instance per user; a second launch just brings the panel forward."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket


class SingleInstance(QObject):
    message_received = Signal(str)

    def __init__(self, name: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self._server: QLocalServer | None = None

    def acquire(self) -> bool:
        """True if we are the first instance. Otherwise the running instance is asked to show itself."""
        socket = QLocalSocket()
        socket.connectToServer(self.name)
        if socket.waitForConnected(400):
            socket.write(b"show")
            socket.flush()
            socket.waitForBytesWritten(400)
            socket.disconnectFromServer()
            return False
        QLocalServer.removeServer(self.name)  # clears a stale endpoint left by a crash
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_connection)
        return self._server.listen(self.name)

    def _on_connection(self) -> None:
        # The only request a second instance makes is "show"; treating the connection itself as the request
        # avoids racing the client, which writes and exits immediately.
        while self._server is not None and self._server.hasPendingConnections():
            connection = self._server.nextPendingConnection()
            connection.disconnected.connect(connection.deleteLater)
            self.message_received.emit("show")
