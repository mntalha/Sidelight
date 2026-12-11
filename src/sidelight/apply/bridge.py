"""Sidelight's end of its browser extension: a server on 127.0.0.1 that the extension's native messaging host
(:mod:`.bridge_host`) connects to, one :class:`ExtensionLink` per browser profile with the extension, and
:class:`ExtensionCDP`, which talks to the tab the user is looking at through the extension the way
:class:`~sidelight.apply.cdp.CDP` talks to the application browser (see :mod:`.wire` for how they talk).

The server runs on threads of its own; :class:`ExtensionCDP` is used from one worker thread at a time, never the GUI
thread, like :class:`~sidelight.apply.cdp.CDP`. Nothing of what goes through is logged.
"""

from __future__ import annotations

import contextlib
import itertools
import logging
import queue
import secrets
import socket
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sidelight.apply.cdp import DEFAULT_TIMEOUT_S, MAX_EVENTS, CDPError
from sidelight.apply.wire import (
    HANDSHAKE_TIMEOUT_S,
    TO_BROWSER_MAX,
    TooLarge,
    bridge_file,
    encode,
    recv_frame,
    remove_bridge_file,
    send_frame,
    server_handshake,
    write_bridge_file,
)

log = logging.getLogger(__name__)

CHANGED, AUTOFILL = "changed", "autofill"  # what the server tells its listener
STOPPED = (
    "You stopped Sidelight in your browser (Cancel on the bar at the top of the window), so it let go of the page. "
    "Click Autofill to start again."
)
GONE = "Sidelight's extension went away: is the browser still open?"
_order = itertools.count(1)  # when links connected and came to the front, in order (a Windows clock can tie)


class ExtensionLink:
    """Sidelight's extension in one browser profile, connected through its native messaging host."""

    def __init__(self, sock: socket.socket) -> None:
        self.browser = ""  # "Chrome", "Edge", … (as the extension says)
        self.version = ""  # the extension's
        self.ready = False  # the extension said hello
        self.closed = False
        self.connected = next(_order)
        self.focused = 0  # when one of its windows last came to the front (0: not yet)
        self._sock = sock
        self._send_lock = threading.Lock()
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._clients: set[queue.Queue] = set()
        self._waiting: dict[int, queue.Queue] = {}

    def __repr__(self) -> str:
        return f"<ExtensionLink {self.browser or '?'} {self.version or '?'}{' closed' if self.closed else ''}>"

    def send(self, message: dict[str, Any]) -> None:
        with self._send_lock:
            send_frame(self._sock, message)

    def request(self, inbox: queue.Queue, message: dict[str, Any]) -> int:
        """Send a command for the client reading ``inbox`` (its answer goes there); returns its id."""
        with self._lock:
            if self.closed:
                raise CDPError(GONE)
            message_id = next(self._ids)
            self._waiting[message_id] = inbox
        message = {**message, "id": message_id}
        try:
            if len(encode(message)) > TO_BROWSER_MAX:
                raise TooLarge(f"{message.get('method', 'a command')} is too large for the browser")
            self.send(message)
        except OSError as exc:
            self.forget(message_id)
            if isinstance(exc, TooLarge):
                raise CDPError(str(exc)) from exc
            raise CDPError(f"the connection to the browser broke ({exc})") from exc
        return message_id

    def forget(self, message_id: int) -> None:
        with self._lock:
            self._waiting.pop(message_id, None)

    def deliver(self, message: dict[str, Any]) -> None:
        """A command's answer goes to whoever sent it; events go to every client."""
        with self._lock:
            if message.get("type") == "result":
                inbox = self._waiting.pop(message.get("id"), None) if isinstance(message.get("id"), int) else None
                inboxes = [inbox] if inbox is not None else []
            else:
                inboxes = list(self._clients)
        for inbox in inboxes:
            inbox.put(message)

    def open_client(self) -> queue.Queue:
        inbox: queue.Queue = queue.Queue()
        with self._lock:
            if self.closed:
                raise CDPError(GONE)
            self._clients.add(inbox)
        return inbox

    def close_client(self, inbox: queue.Queue) -> None:
        """A client is done: when it was the last one, the extension lets go of the tabs (the browser's bar goes)."""
        with self._lock:
            self._clients.discard(inbox)
            for message_id in [i for i, box in self._waiting.items() if box is inbox]:
                del self._waiting[message_id]
            last = not self._clients and not self.closed
        if last:
            with contextlib.suppress(OSError):
                self.send({"type": "release"})

    def close(self) -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = True
            clients = list(self._clients)
            self._waiting.clear()
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            self._sock.close()
        for inbox in clients:
            inbox.put({"type": "closed"})


class BridgeServer:
    """Where the extension's native messaging host finds Sidelight: a port on 127.0.0.1, written with a fresh token to
    bridge.json in the settings folder while it runs (from :meth:`start` to :meth:`stop`; it can start again).

    ``listener`` is called on the server's threads with :data:`CHANGED` (an extension connected or went away) or
    :data:`AUTOFILL` (the extension's button was clicked)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or bridge_file()
        self.token = secrets.token_hex(32)
        self.port = 0
        self.listener: Callable[[str], None] | None = None
        self._sock: socket.socket | None = None
        self._links: list[ExtensionLink] = []
        self._lock = threading.Lock()
        self._stopped = threading.Event()

    @property
    def running(self) -> bool:
        return self._sock is not None and not self._stopped.is_set()

    def start(self) -> None:
        if self.running:
            return
        self._stopped = threading.Event()
        self.token = secrets.token_hex(32)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform == "win32":  # no other program can bind the same port and take the connections
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", 0))
            sock.listen(8)
            self.port = sock.getsockname()[1]
            write_bridge_file(self.path, self.port, self.token)
        except OSError:
            sock.close()
            raise
        self._sock = sock
        threading.Thread(target=self._accept, args=(sock, self._stopped), name="sidelight-bridge", daemon=True).start()
        log.info("Waiting for Sidelight's browser extension on 127.0.0.1:%d", self.port)

    def stop(self) -> None:
        self._stopped.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.close()
        with self._lock:
            links, self._links = self._links, []
        for link in links:
            link.close()
        remove_bridge_file(self.path, self.token)

    def links(self) -> list[ExtensionLink]:
        """The extensions connected now."""
        with self._lock:
            return [link for link in self._links if link.ready and not link.closed]

    def best(self) -> ExtensionLink | None:
        """The extension of the browser the user was in last (the one connected last, when none said)."""
        links = self.links()
        return max(links, key=lambda link: (link.focused, link.connected)) if links else None

    def _notify(self, what: str) -> None:
        listener = self.listener
        if listener is not None:
            try:
                listener(what)
            except Exception:  # noqa: BLE001 - the server goes on
                log.exception("The bridge's listener failed")

    def _accept(self, sock: socket.socket, stopped: threading.Event) -> None:
        while not stopped.is_set():
            try:
                conn, _address = sock.accept()
            except OSError:
                break
            args = (conn, stopped)
            threading.Thread(target=self._serve, args=args, name="sidelight-bridge-link", daemon=True).start()

    def _serve(self, conn: socket.socket, stopped: threading.Event) -> None:
        conn.settimeout(HANDSHAKE_TIMEOUT_S)
        if stopped.is_set() or not server_handshake(conn, self.token):
            log.info("Refused a connection to the extension bridge: it didn't know the token")
            with contextlib.suppress(OSError):
                conn.close()
            return
        conn.settimeout(None)
        link = ExtensionLink(conn)
        with self._lock:
            if stopped.is_set():
                link.close()
                return
            self._links.append(link)
        try:
            while True:
                message = recv_frame(conn)
                if message is None:
                    break
                self._dispatch(link, message)
        except (OSError, ValueError):
            pass
        finally:
            was_ready = link.ready
            link.close()
            with self._lock:
                if link in self._links:
                    self._links.remove(link)
            if was_ready:
                log.info("Sidelight's extension in %s disconnected", link.browser or "a browser")
                if not stopped.is_set():  # stopping says so itself
                    self._notify(CHANGED)

    def _dispatch(self, link: ExtensionLink, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind in ("result", "event"):
            link.deliver(message)
        elif kind == "hello":
            link.browser = str(message.get("browser") or "")[:40]
            link.version = str(message.get("version") or "")[:20]
            if message.get("focused"):
                link.focused = next(_order)
            link.ready = True
            log.info("Sidelight's extension %s connected from %s", link.version or "?", link.browser or "a browser")
            self._notify(CHANGED)
        elif kind == "focus":
            link.focused = next(_order)
        elif kind == "autofill" and link.ready:
            link.focused = next(_order)
            self._notify(AUTOFILL)


class ExtensionCDP:
    """The DevTools Protocol of the tab the user is looking at in their own browser, through Sidelight's extension:
    the same calls as :class:`~sidelight.apply.cdp.CDP` (``send``, ``events``, ``close``), so the application is read
    and filled in the same way. The extension stands in for the browser-wide calls (``Target.getTargets`` lists only
    the tab in front)."""

    def __init__(self, link: ExtensionLink, timeout: float = DEFAULT_TIMEOUT_S) -> None:
        self.link = link
        self.timeout = timeout
        self._inbox = link.open_client()
        self._events: deque[dict[str, Any]] = deque(maxlen=MAX_EVENTS)
        self._broken = ""
        self.stopped_by_user = False  # Cancel on the browser's bar

    def __enter__(self) -> ExtensionCDP:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        self.link.close_client(self._inbox)

    def _take(self, timeout: float) -> dict[str, Any] | None:
        """The next message for this client (events are kept for :meth:`events`), or None after ``timeout`` s."""
        if self._broken:
            raise CDPError(self._broken)
        try:
            message = self._inbox.get(timeout=max(0.01, timeout))
        except queue.Empty:
            return None
        kind = message.get("type")
        if kind == "closed":
            self._broken = GONE
            raise CDPError(self._broken)
        if kind == "event":
            event: dict[str, Any] = {"method": message.get("method"), "params": message.get("params") or {}}
            if message.get("sessionId"):
                event["sessionId"] = message["sessionId"]
            if event["method"] == "Inspector.detached" and event["params"].get("reason") == "canceled_by_user":
                self.stopped_by_user = True
            self._events.append(event)
            return {}
        return message

    def send(
        self, method: str, params: dict[str, Any] | None = None, *, session: str = "", timeout: float | None = None
    ) -> dict[str, Any]:
        """Run ``method`` (in ``session``, if given) in the tab and return its result."""
        message: dict[str, Any] = {"type": "cdp", "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        message_id = self.link.request(self._inbox, message)
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise CDPError(f"The browser didn't answer {method} in time")
                reply = self._take(left)
                if not reply or reply.get("type") != "result" or reply.get("id") != message_id:
                    continue
                error = reply.get("error")
                if error:
                    if self.stopped_by_user:
                        raise CDPError(STOPPED)
                    detail = error.get("message", error) if isinstance(error, dict) else error
                    raise CDPError(f"{method}: {detail}")
                result = reply.get("result")
                return result if isinstance(result, dict) else {}
        finally:
            self.link.forget(message_id)

    def events(self, method: str, *, wait: float = 0.0, quiet: float = 0.25) -> list[dict[str, Any]]:
        """The events called ``method`` that arrived so far (taken out of the queue), after waiting up to ``wait``
        seconds for more, until none came for ``quiet`` seconds."""
        deadline = time.monotonic() + wait
        while wait > 0:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            if self._take(min(quiet, left)) is None:
                break
        found = [event for event in self._events if event.get("method") == method]
        for event in found:
            self._events.remove(event)
        return found
