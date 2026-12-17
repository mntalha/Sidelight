"""A minimal, synchronous Chrome DevTools Protocol client over one WebSocket (``websocket-client``).

One connection talks to the whole browser; pages and frames are reached through flattened sessions
(``Target.attachToTarget`` / ``Target.setAutoAttach`` with ``flatten``), whose messages carry a ``sessionId``. Calls
block until their answer arrives; events that arrive meanwhile are kept for :meth:`CDP.events`. Use it from one
worker thread at a time, never on the GUI thread.
"""

from __future__ import annotations

import itertools
import json
import time
from collections import deque
from typing import Any

DEFAULT_TIMEOUT_S = 15.0
MAX_EVENTS = 2000


class CDPError(RuntimeError):
    """The browser refused a command, didn't answer in time, or the connection broke."""


class CDP:
    def __init__(self, url: str, timeout: float = DEFAULT_TIMEOUT_S) -> None:
        try:
            import websocket
        except ImportError as exc:  # a dependency of Sidelight; only missing in a broken install
            raise CDPError("Apply needs the websocket-client package (pip install websocket-client).") from exc
        self._websocket = websocket
        self.timeout = timeout
        self._ids = itertools.count(1)
        self._events: deque[dict[str, Any]] = deque(maxlen=MAX_EVENTS)
        try:
            # No Origin header: Chrome only takes DevTools connections without one (or from origins it was told to
            # allow), which keeps web pages from connecting to it.
            self._ws = websocket.create_connection(url, timeout=timeout, suppress_origin=True)
        except (OSError, websocket.WebSocketException) as exc:
            raise CDPError(f"Couldn't connect to the browser ({exc})") from exc

    def __enter__(self) -> CDP:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        try:
            self._ws.close()
        except Exception:  # noqa: BLE001 - closing a broken connection
            pass

    def _receive(self, timeout: float) -> dict[str, Any] | None:
        """The next message, or None when none came within ``timeout`` seconds."""
        self._ws.settimeout(max(0.01, timeout))
        try:
            raw = self._ws.recv()
        except self._websocket.WebSocketTimeoutException:
            return None
        except (OSError, self._websocket.WebSocketException) as exc:
            raise CDPError(f"The connection to the browser broke ({exc})") from exc
        try:
            message = json.loads(raw)
        except ValueError:
            return {}
        return message if isinstance(message, dict) else {}

    def send(
        self, method: str, params: dict[str, Any] | None = None, *, session: str = "", timeout: float | None = None
    ) -> dict[str, Any]:
        """Run ``method`` (in ``session``, if given) and return its result."""
        message_id = next(self._ids)
        message: dict[str, Any] = {"id": message_id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        try:
            self._ws.send(json.dumps(message))
        except (OSError, self._websocket.WebSocketException) as exc:
            raise CDPError(f"The connection to the browser broke ({exc})") from exc
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise CDPError(f"The browser didn't answer {method} in time")
            reply = self._receive(left)
            if reply is None:
                continue
            if reply.get("id") == message_id:
                error = reply.get("error")
                if error:
                    detail = error.get("message", error) if isinstance(error, dict) else error
                    raise CDPError(f"{method}: {detail}")
                result = reply.get("result")
                return result if isinstance(result, dict) else {}
            if "method" in reply:
                self._events.append(reply)

    def events(self, method: str, *, wait: float = 0.0, quiet: float = 0.25) -> list[dict[str, Any]]:
        """The events called ``method`` that arrived so far (taken out of the queue), after waiting up to ``wait``
        seconds for more, until none came for ``quiet`` seconds."""
        deadline = time.monotonic() + wait
        while wait > 0:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            reply = self._receive(min(quiet, left))
            if reply is None:
                break
            if "method" in reply:
                self._events.append(reply)
        found = [event for event in self._events if event.get("method") == method]
        for event in found:
            self._events.remove(event)
        return found
