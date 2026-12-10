"""How Sidelight, its native messaging host and its browser extension talk to each other.

- The browser and the host (:mod:`.bridge_host`): Chrome's native messaging, on the host's standard input and output.
  Each message is UTF-8 JSON after its length (4 bytes, in this computer's byte order). Chrome takes at most 1 MB in one
  message from the host, and sends up to 64 MiB.
- The host and Sidelight (:mod:`.bridge`): a TCP connection on 127.0.0.1, each message UTF-8 JSON after its length
  (4 bytes, big-endian). Sidelight listens on a port of its own and writes the port and a random token into
  ``bridge.json`` in its settings folder, which only the user can read. Before anything else goes through, each side
  proves it knows the token (it answers the other's random challenge with an HMAC of it; the token itself never goes
  over the connection): a program that doesn't know it gets nowhere, nor does one that took the port of a Sidelight
  that has quit.

Standard library only, and nothing else of Sidelight's: the host runs a copy of this module and its own (see
:mod:`.extension`).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import struct
import tempfile
import time
from pathlib import Path
from typing import Any, BinaryIO

HOST_NAME = "com.sidelight.bridge"  # the native messaging host's name, as the extension asks for it
BRIDGE_FILE = "bridge.json"
PROTOCOL = 1
TO_BROWSER_MAX = 1024 * 1024  # Chrome's limit for one message from a native messaging host
FROM_BROWSER_MAX = 64 * 1024 * 1024  # and for one message to it
FRAME_MAX = 64 * 1024 * 1024
HANDSHAKE_MAX = 4096  # nothing bigger is read from a connection that hasn't proved it knows the token
HANDSHAKE_TIMEOUT_S = 5.0
NONCE = re.compile(r"[0-9a-f]{32}")


class WireError(OSError):
    """A message that can't be read (the other side broke the framing)."""


class TooLarge(WireError):
    """A message too large to send."""


class AuthError(WireError):
    """The other side doesn't know the token."""


def encode(message: dict[str, Any]) -> bytes:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def decode(data: bytes) -> dict[str, Any]:
    """A message, or {} for one that isn't a JSON object (its frame was read whole, so the next one still can be)."""
    try:
        message = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    return message if isinstance(message, dict) else {}


# ---- native messaging (the browser and the host) -----------------------------------------------------------------


def _read_exactly(stream: BinaryIO, count: int) -> bytes | None:
    data = b""
    while len(data) < count:
        chunk = stream.read(count - len(data))
        if not chunk:
            return None
        data += chunk
    return data


def read_native(stream: BinaryIO) -> dict[str, Any] | None:
    """The next message from the browser, or None when it closed the connection."""
    header = _read_exactly(stream, 4)
    if header is None:
        return None
    (length,) = struct.unpack("=I", header)
    if length > FROM_BROWSER_MAX:
        raise WireError(f"a message from the browser is too large ({length} bytes)")
    body = _read_exactly(stream, length)
    return None if body is None else decode(body)


def write_native(stream: BinaryIO, message: dict[str, Any]) -> None:
    """Send ``message`` to the browser (:class:`TooLarge` when it's over the 1 MB the browser takes)."""
    data = encode(message)
    if len(data) > TO_BROWSER_MAX:
        raise TooLarge(f"a message to the browser is too large ({len(data)} bytes; it takes up to {TO_BROWSER_MAX})")
    stream.write(struct.pack("=I", len(data)) + data)
    stream.flush()


# ---- the local connection (the host and Sidelight) ---------------------------------------------------------------


def send_frame(sock: socket.socket, message: dict[str, Any]) -> None:
    data = encode(message)
    if len(data) > FRAME_MAX:
        raise TooLarge(f"a message is too large ({len(data)} bytes)")
    sock.sendall(struct.pack(">I", len(data)) + data)


def _recv_exactly(sock: socket.socket, count: int) -> bytes | None:
    data = bytearray()
    while len(data) < count:
        chunk = sock.recv(min(count - len(data), 1 << 20))
        if not chunk:
            return None
        data += chunk
    return bytes(data)


def recv_frame(sock: socket.socket, limit: int = FRAME_MAX) -> dict[str, Any] | None:
    """The next message, or None when the other side closed the connection."""
    header = _recv_exactly(sock, 4)
    if header is None:
        return None
    (length,) = struct.unpack(">I", header)
    if length > limit:
        raise WireError(f"a message is too large ({length} bytes)")
    body = _recv_exactly(sock, length)
    return None if body is None else decode(body)


def _proof(token: str, *parts: str) -> str:
    return hmac.new(token.encode("utf-8"), "|".join(parts).encode("utf-8"), hashlib.sha256).hexdigest()


def _nonce_of(message: dict[str, Any] | None) -> str:
    nonce = (message or {}).get("nonce")
    return nonce if isinstance(nonce, str) and NONCE.fullmatch(nonce) else ""


def _same(proof: Any, expected: str) -> bool:
    return isinstance(proof, str) and hmac.compare_digest(proof.encode("utf-8"), expected.encode("utf-8"))


def client_handshake(sock: socket.socket, token: str) -> None:
    """The host's side: prove it knows ``token``, and that the other side does (:class:`AuthError` if it doesn't)."""
    mine = secrets.token_hex(16)
    send_frame(sock, {"type": "hello", "role": "host", "nonce": mine, "protocol": PROTOCOL})
    reply = recv_frame(sock, HANDSHAKE_MAX)
    theirs = _nonce_of(reply)
    if not reply or reply.get("type") != "hello" or not theirs:
        raise AuthError("the other side isn't Sidelight")
    if not _same(reply.get("proof"), _proof(token, "sidelight", mine, theirs)):
        raise AuthError("the other side doesn't know the token")
    send_frame(sock, {"type": "auth", "proof": _proof(token, "host", theirs, mine)})
    welcome = recv_frame(sock, HANDSHAKE_MAX)
    if not welcome or welcome.get("type") != "welcome":
        raise AuthError("Sidelight didn't take the token")


def server_handshake(sock: socket.socket, token: str) -> bool:
    """Sidelight's side: whether the host knows ``token`` (it proves Sidelight does too)."""
    try:
        hello = recv_frame(sock, HANDSHAKE_MAX)
        theirs = _nonce_of(hello)
        if not hello or hello.get("type") != "hello" or not theirs:
            return False
        mine = secrets.token_hex(16)
        send_frame(sock, {"type": "hello", "role": "sidelight", "nonce": mine, "proof": _proof(token, "sidelight", theirs, mine)})
        auth = recv_frame(sock, HANDSHAKE_MAX)
        if not auth or auth.get("type") != "auth" or not _same(auth.get("proof"), _proof(token, "host", mine, theirs)):
            return False
        send_frame(sock, {"type": "welcome", "protocol": PROTOCOL})
        return True
    except (OSError, ValueError):
        return False


# ---- bridge.json: where Sidelight listens ----------------------------------------------------------------------------


def replace(source: str | Path, target: Path, attempts: int = 20) -> None:
    """``os.replace``, again for a moment when Windows refuses it because another program has the file open (a host
    reading bridge.json, a browser reading its manifest)."""
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05)


def bridge_file() -> Path:
    from sidelight.config import app_home  # not in the host's copy, which is always told where the file is

    return app_home() / BRIDGE_FILE


def write_bridge_file(path: Path, port: int, token: str) -> None:
    """Say where Sidelight listens, in one go, in a file only the user can read (it's created like a temporary file)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".bridge-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"port": port, "token": token, "pid": os.getpid(), "protocol": PROTOCOL}, fh)
        replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def read_bridge_file(path: Path) -> tuple[int, str] | None:
    """The port and token in ``path``, or None when there's no usable one (Sidelight isn't running)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        port, token = int(data["port"]), str(data["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (port, token) if 0 < port < 65536 and len(token) >= 32 else None


def remove_bridge_file(path: Path, token: str) -> None:
    """Remove ``path`` when it's still this Sidelight's (another one may have started since)."""
    found = read_bridge_file(path)
    if found is not None and hmac.compare_digest(found[1].encode("utf-8"), token.encode("utf-8")):
        with contextlib.suppress(OSError):
            path.unlink()
