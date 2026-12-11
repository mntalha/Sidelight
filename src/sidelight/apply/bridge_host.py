"""Sidelight's native messaging host: the go-between of Sidelight's browser extension and Sidelight.

The browser starts it when the extension connects (through the launcher Sidelight writes: this Python with
``-m sidelight.apply.bridge_host``, or the packaged app with ``--bridge-host``) and ends it when the extension lets
go. It hands the extension's messages to the Sidelight running on this computer and Sidelight's to the extension,
without reading them (see :mod:`.wire`). While Sidelight isn't running it keeps trying, quietly, so Sidelight reaches
the extension the moment it starts; it tells the extension whether Sidelight is there.

It imports nothing but Python's standard library, and logs nothing of what goes through (profile values do).
"""

from __future__ import annotations

import argparse
import contextlib
import os
import socket
import sys
import threading
from pathlib import Path
from typing import Any, BinaryIO

from sidelight.apply.wire import (
    HANDSHAKE_TIMEOUT_S,
    TooLarge,
    bridge_file,
    client_handshake,
    read_bridge_file,
    read_native,
    recv_frame,
    send_frame,
    write_native,
)

FIRST_RETRY_S = 0.5
MAX_RETRY_S = 2.0  # Sidelight finds the extension within this long of starting


class Host:
    """Relays between the browser (``source``/``sink``: the host's standard input and output) and Sidelight."""

    def __init__(self, source: BinaryIO, sink: BinaryIO, path: Path | None = None) -> None:
        self.source, self.sink = source, sink
        self.path = path or bridge_file()
        self._sink_lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._sock_lock = threading.Lock()
        self._send_lock = threading.Lock()  # both directions write to Sidelight's connection: one message at a time
        self.closed = threading.Event()  # the browser let go: the host ends

    def run(self) -> int:
        threading.Thread(target=self._from_browser, name="from-browser", daemon=True).start()
        self.to_browser({"type": "bridge", "sidelight": False})
        delay = FIRST_RETRY_S
        while not self.closed.is_set():
            sock = self._connect()
            if sock is None:
                self.closed.wait(delay)
                delay = min(delay * 2, MAX_RETRY_S)
                continue
            delay = FIRST_RETRY_S
            self._from_sidelight(sock)
        self._drop()
        return 0

    def to_browser(self, message: dict[str, Any]) -> None:
        """Hand ``message`` to the browser (:class:`TooLarge` when it's over what the browser takes)."""
        try:
            with self._sink_lock:
                write_native(self.sink, message)
        except TooLarge:
            raise
        except (OSError, ValueError):  # the browser is gone
            self.closed.set()

    def _connect(self) -> socket.socket | None:
        found = read_bridge_file(self.path)
        if found is None:
            return None
        port, token = found
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=HANDSHAKE_TIMEOUT_S)
        except OSError:
            return None
        try:
            client_handshake(sock, token)
            sock.settimeout(None)
        except (OSError, ValueError):
            with contextlib.suppress(OSError):
                sock.close()
            return None
        with self._sock_lock:
            if self.closed.is_set():
                sock.close()
                return None
            self._sock = sock
        return sock

    def _drop(self) -> None:
        with self._sock_lock:
            sock, self._sock = self._sock, None
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()

    def _from_sidelight(self, sock: socket.socket) -> None:
        """Hand Sidelight's messages to the browser until Sidelight goes (or the browser does)."""
        self.to_browser({"type": "bridge", "sidelight": True})
        try:
            while not self.closed.is_set():
                message = recv_frame(sock)
                if message is None:
                    break
                try:
                    self.to_browser(message)
                except TooLarge as exc:
                    if "id" in message:  # the command fails, the connection stays
                        self._to_sidelight(sock, {"type": "result", "id": message["id"], "error": {"message": str(exc)}})
        except (OSError, ValueError):
            pass
        finally:
            self._drop()
        if not self.closed.is_set():
            with contextlib.suppress(TooLarge):
                self.to_browser({"type": "bridge", "sidelight": False})

    def _from_browser(self) -> None:
        """Hand the browser's messages to Sidelight (when it's not there, the extension knows and sends nothing that
        needs an answer) until the browser lets go."""
        while True:
            try:
                message = read_native(self.source)
            except (OSError, ValueError):
                message = None
            if message is None:
                break
            with self._sock_lock:
                sock = self._sock
            if sock is None or not message:
                continue
            try:
                self._to_sidelight(sock, message)
            except OSError:
                self._drop()
        self.closed.set()
        self._drop()

    def _to_sidelight(self, sock: socket.socket, message: dict[str, Any]) -> None:
        with self._send_lock:
            send_frame(sock, message)


def _streams() -> tuple[BinaryIO, BinaryIO]:
    """The standard input and output, as bytes (no newline translation on Windows)."""
    if sys.platform == "win32":
        import msvcrt

        for fd in (0, 1):
            with contextlib.suppress(OSError):
                msvcrt.setmode(fd, os.O_BINARY)
    source = sys.stdin.buffer if sys.stdin is not None else os.fdopen(0, "rb")
    sink = sys.stdout.buffer if sys.stdout is not None else os.fdopen(1, "wb")
    return source, sink


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sidelight-bridge", add_help=False)
    parser.add_argument("--bridge-file", default="")
    # The browser adds the extension's origin (chrome-extension://…/) and, on Windows, --parent-window=…
    args, _browser_args = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    source, sink = _streams()
    sys.stdout = sys.stderr  # nothing else may write into the browser's channel
    try:
        return Host(source, sink, Path(args.bridge_file) if args.bridge_file else None).run()
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
