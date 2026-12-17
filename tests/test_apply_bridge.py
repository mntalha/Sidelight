"""Autofill in the user's own browser: Sidelight's extension, its native messaging host and Sidelight's end of the
connection, without a browser (stand-ins play the browser and the extension; test_apply_chrome.py has the real ones).

- the framing of native messaging (the browser and the host) and of the local connection (the host and Sidelight),
  with their size limits;
- bridge.json (only the user can read it) and the token both sides prove they know;
- the host relaying between a stand-in browser on its standard input and output and Sidelight;
- :class:`ExtensionCDP` answering, timing out and breaking off like the DevTools connection it stands in for;
- setting the host up for each browser (manifests, launchers, the registry on Windows) and the extension's ID.
"""

import io
import json
import os
import shlex
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from sidelight.apply import wire
from sidelight.apply.bridge import AUTOFILL, CHANGED, STOPPED, BridgeServer, ExtensionCDP
from sidelight.apply.bridge_host import Host
from sidelight.apply.cdp import CDPError
from sidelight.apply.extension import BUNDLED, EXTENSION_ID, ORIGIN, HostSetup, bundled_manifest, extension_id


def wait_for(condition, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.02)


# ---- framing ----------------------------------------------------------------------------------------------------------


def test_native_messages_are_json_after_their_length_in_this_computers_byte_order():
    stream = io.BytesIO()
    wire.write_native(stream, {"type": "hello", "browser": "Chrome", "é": "ü"})
    data = stream.getvalue()
    assert struct.unpack("=I", data[:4])[0] == len(data) - 4
    assert json.loads(data[4:].decode("utf-8")) == {"type": "hello", "browser": "Chrome", "é": "ü"}
    stream = io.BytesIO(data + struct.pack("=I", 4) + b"[42]" + data[:6])
    assert wire.read_native(stream) == {"type": "hello", "browser": "Chrome", "é": "ü"}
    assert wire.read_native(stream) == {}  # not an object: skipped, and the next message still reads
    assert wire.read_native(stream) is None  # the browser closed the connection halfway: done


def test_the_browser_takes_at_most_1_mb_from_the_host_and_sends_at_most_64_mib():
    stream = io.BytesIO()
    with pytest.raises(wire.TooLarge):
        wire.write_native(stream, {"data": "x" * wire.TO_BROWSER_MAX})
    assert stream.getvalue() == b""  # nothing half-sent
    wire.write_native(stream, {"data": "x" * (wire.TO_BROWSER_MAX - 20)})
    with pytest.raises(wire.WireError):
        wire.read_native(io.BytesIO(struct.pack("=I", wire.FROM_BROWSER_MAX + 1)))


def test_local_frames_round_trip_and_a_connection_that_hasnt_proved_itself_cant_send_much():
    a, b = socket.socketpair()
    with a, b:
        wire.send_frame(a, {"type": "event", "params": {"n": 1}})
        assert wire.recv_frame(b) == {"type": "event", "params": {"n": 1}}
        a.sendall(b"GET / HTTP/1.1\r\n\r\n")  # a web page trying the port: its "length" is enormous
        with pytest.raises(wire.WireError):
            wire.recv_frame(b, wire.HANDSHAKE_MAX)


# ---- bridge.json and the token ----------------------------------------------------------------------------------------


def handshake(host_token: str, sidelight_token: str) -> tuple[bool | None, bool]:
    """Whether Sidelight let the host in, and whether the host trusted Sidelight."""
    a, b = socket.socketpair()
    verdict: dict = {}
    sidelight = threading.Thread(target=lambda: verdict.setdefault("in", wire.server_handshake(b, sidelight_token)))
    sidelight.start()
    try:
        wire.client_handshake(a, host_token)
        trusted = True
    except wire.AuthError:
        trusted = False
    finally:
        a.close()
    sidelight.join(5)
    b.close()
    return verdict.get("in"), trusted


def test_both_sides_prove_they_know_the_token_without_sending_it():
    token = "a" * 64
    assert handshake(token, token) == (True, True)
    assert handshake("b" * 64, token) == (False, False)  # neither trusts one that doesn't know it
    a, b = socket.socketpair()
    with a, b:
        seen = []

        def impostor():  # a program that took the port of a Sidelight that quit
            seen.append(wire.recv_frame(b))
            wire.send_frame(b, {"type": "hello", "nonce": "0" * 32, "proof": "f" * 64})

        thread = threading.Thread(target=impostor)
        thread.start()
        with pytest.raises(wire.AuthError):
            wire.client_handshake(a, token)  # the host relays nothing for it…
        thread.join(5)
    assert token not in json.dumps(seen)  # …and didn't give the token away


def test_sidelight_says_where_it_listens_in_a_file_only_the_user_can_read(tmp_path):
    path = tmp_path / "bridge.json"
    server = BridgeServer(path)
    server.start()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["port"] == server.port and data["token"] == server.token and len(server.token) == 64
        if sys.platform != "win32":
            assert oct(os.stat(path).st_mode & 0o777) == "0o600"
        with socket.create_connection(("127.0.0.1", server.port), timeout=5) as sock:
            with pytest.raises(wire.AuthError):
                wire.client_handshake(sock, "c" * 64)  # the wrong token: refused
        with socket.create_connection(("127.0.0.1", server.port), timeout=5) as sock:
            sock.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            sock.settimeout(5)
            try:
                answer = sock.recv(100)
            except (ConnectionResetError, ConnectionAbortedError):  # closed with the request unread
                answer = b""
            assert answer == b""  # closed without an answer
        assert server.links() == []
        first = server.token
        server.stop()
        assert not path.exists()  # Sidelight quit: the host finds no port to try
        server.start()  # set up again: a new token
        assert server.token != first and wire.read_bridge_file(path) == (server.port, server.token)
        wire.write_bridge_file(path, 1234, "d" * 64)  # another Sidelight started since
    finally:
        server.stop()
    assert wire.read_bridge_file(path) == (1234, "d" * 64)  # not this one's to remove


# ---- the host -----------------------------------------------------------------------------------------------------------


class Pipe:
    """One direction of the host's standard input or output."""

    def __init__(self) -> None:
        read, write = os.pipe()
        self.reader = os.fdopen(read, "rb")
        self.writer = os.fdopen(write, "wb")

    def close(self) -> None:
        for end in (self.reader, self.writer):
            if not end.closed:
                end.close()


class FakeSidelight:
    """Sidelight's end, by hand: it knows the token, and sees what comes."""

    def __init__(self, path: Path, token: str) -> None:
        self.token = token
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.server.settimeout(10)
        wire.write_bridge_file(path, self.server.getsockname()[1], token)
        self.conn: socket.socket | None = None

    def accept(self) -> socket.socket:
        conn, _address = self.server.accept()
        conn.settimeout(10)
        assert wire.server_handshake(conn, self.token)
        self.conn = conn
        return conn

    def close(self) -> None:
        for sock in (self.conn, self.server):
            if sock is not None:
                sock.close()


@pytest.fixture
def host(tmp_path):
    """The host as the browser starts it, with stand-ins for its standard input (``to_host``) and output."""
    to_host, from_host = Pipe(), Pipe()
    relay = Host(to_host.reader, from_host.writer, tmp_path / "bridge.json")
    thread = threading.Thread(target=relay.run, daemon=True)
    thread.start()
    relay.to_host, relay.from_host, relay.thread = to_host, from_host, thread
    yield relay
    if not to_host.writer.closed:
        to_host.writer.close()  # the browser lets go
    thread.join(10)
    to_host.close()
    from_host.close()


def test_the_host_relays_both_ways_and_waits_for_sidelight_quietly(host, tmp_path):
    read = lambda: wire.read_native(host.from_host.reader)  # noqa: E731 - what the browser gets
    assert read() == {"type": "bridge", "sidelight": False}  # Sidelight isn't running (yet)
    sidelight = FakeSidelight(tmp_path / "bridge.json", "e" * 64)
    try:
        conn = sidelight.accept()  # it found Sidelight by itself
        assert read() == {"type": "bridge", "sidelight": True}
        wire.write_native(host.to_host.writer, {"type": "hello", "browser": "Chrome"})
        assert wire.recv_frame(conn) == {"type": "hello", "browser": "Chrome"}
        command = {"type": "cdp", "id": 1, "method": "Runtime.evaluate", "params": {"expression": "1"}}
        wire.send_frame(conn, command)
        assert read() == command
        wire.send_frame(conn, {"type": "cdp", "id": 2, "method": "Runtime.evaluate", "params": {"expression": "x" * wire.TO_BROWSER_MAX}})
        reply = wire.recv_frame(conn)  # too large for the browser: that command fails, the connection stays
        assert reply["type"] == "result" and reply["id"] == 2 and "too large" in reply["error"]["message"]
        wire.send_frame(conn, {"type": "release"})
        assert read() == {"type": "release"}
    finally:
        sidelight.close()
    assert read() == {"type": "bridge", "sidelight": False}  # Sidelight quit…
    sidelight = FakeSidelight(tmp_path / "bridge.json", "f" * 64)
    try:
        sidelight.accept()  # …and started again, with a new token
        assert read() == {"type": "bridge", "sidelight": True}
    finally:
        sidelight.close()
    host.to_host.writer.close()  # the browser lets go: the host ends
    host.thread.join(10)
    assert not host.thread.is_alive()


def test_through_the_host_sidelight_reaches_the_extension_the_moment_it_starts(host, tmp_path):
    read = lambda: wire.read_native(host.from_host.reader)  # noqa: E731
    assert read() == {"type": "bridge", "sidelight": False}
    server = BridgeServer(tmp_path / "bridge.json")
    server.start()
    try:
        assert read() == {"type": "bridge", "sidelight": True}
        wire.write_native(host.to_host.writer, {"type": "hello", "version": "1.0.0", "browser": "Brave"})
        wait_for(lambda: server.links())
        seen = []

        def extension():
            command = read()
            seen.append(command)
            wire.write_native(host.to_host.writer, {"type": "result", "id": command["id"], "result": {"frameTree": {}}})
            seen.append(read())

        thread = threading.Thread(target=extension)
        thread.start()
        with ExtensionCDP(server.best()) as cdp:
            assert cdp.send("Page.getFrameTree", session="tab-7") == {"frameTree": {}}
        thread.join(10)
        assert seen[0]["method"] == "Page.getFrameTree" and seen[0]["sessionId"] == "tab-7"
        assert seen[1] == {"type": "release"}  # Sidelight is done: the extension lets go of the tab
    finally:
        server.stop()
    assert read() == {"type": "bridge", "sidelight": False}


def test_started_with_bridge_host_sidelight_is_the_host_and_loads_no_qt(tmp_path):
    code = (
        "import sys; sys.argv = ['Sidelight', '--bridge-host', '--bridge-file', sys.argv[1], 'chrome-extension://x/']\n"
        "from sidelight.__main__ import main\n"
        "status = main()\n"
        "heavy = sorted({m.split('.')[0] for m in sys.modules} & {'PySide6', 'httpx', 'websocket', 'numpy'})\n"
        "sys.stderr.write(repr((status, heavy)))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "bridge.json")],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False,
    )
    assert result.stderr.decode().strip().endswith("(0, [])")  # the browser let go at once (no input): done
    assert wire.read_native(io.BytesIO(result.stdout)) == {"type": "bridge", "sidelight": False}


# ---- Sidelight's end: ExtensionCDP -----------------------------------------------------------------------------------


class FakeExtension:
    """Sidelight's extension in a browser, as Sidelight sees it through the host. ``answer(command)`` returns what
    to send back: {"result": …} or {"error": "…"}, with "events" to send first; None: no answer."""

    def __init__(self, server: BridgeServer, browser: str = "Chrome", answer=None) -> None:
        self.sock = socket.create_connection(("127.0.0.1", server.port), timeout=10)
        wire.client_handshake(self.sock, server.token)
        self.sock.settimeout(None)
        self.answer = answer or (lambda command: {"result": {}})
        self.received: list = []
        self._lock = threading.Lock()
        self.send({"type": "hello", "version": "1.0.0", "browser": browser})
        threading.Thread(target=self._serve, daemon=True).start()

    def send(self, message: dict) -> None:
        with self._lock:
            wire.send_frame(self.sock, message)

    def _serve(self) -> None:
        while True:
            try:
                message = wire.recv_frame(self.sock)
            except OSError:
                return
            if message is None:
                return
            self.received.append(message)
            reply = self.answer(message) if message.get("type") == "cdp" else None
            if reply is None:
                continue
            for event in reply.get("events", []):
                self.send({"type": "event", **event})
            if "error" in reply:
                self.send({"type": "result", "id": message["id"], "error": {"message": reply["error"]}})
            else:
                self.send({"type": "result", "id": message["id"], "result": reply.get("result", {})})

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


@pytest.fixture
def bridge(tmp_path):
    server = BridgeServer(tmp_path / "bridge.json")
    server.notes = []
    server.listener = server.notes.append
    server.start()
    yield server
    server.stop()


def test_extension_cdp_answers_like_a_devtools_connection(bridge):
    def answer(command):
        if command["method"] == "Target.setAutoAttach":
            child = {"method": "Target.attachedToTarget", "params": {"sessionId": "S2"}, "sessionId": "tab-1"}
            return {"events": [child], "result": {}}
        if command["method"] == "Runtime.evaluate":
            return {"result": {"result": {"value": 42}}}
        return {"error": "Cannot access a chrome:// URL"}

    extension = FakeExtension(bridge, answer=answer)
    wait_for(lambda: bridge.links())
    link = bridge.best()
    assert (link.browser, link.version, bridge.notes) == ("Chrome", "1.0.0", [CHANGED])
    with ExtensionCDP(link) as cdp:
        assert cdp.send("Runtime.evaluate", {"expression": "6*7"}, session="tab-1") == {"result": {"value": 42}}
        sent = extension.received[-1]
        assert (sent["method"], sent["params"], sent["sessionId"]) == ("Runtime.evaluate", {"expression": "6*7"}, "tab-1")
        cdp.send("Target.setAutoAttach", {"autoAttach": True, "flatten": True}, session="tab-1")
        assert cdp.events("Target.attachedToTarget") == [
            {"method": "Target.attachedToTarget", "params": {"sessionId": "S2"}, "sessionId": "tab-1"}
        ]
        with pytest.raises(CDPError, match="Target.attachToTarget: Cannot access a chrome:// URL"):
            cdp.send("Target.attachToTarget", {"targetId": "tab-1"})
        with pytest.raises(CDPError, match="too large"):
            cdp.send("Runtime.evaluate", {"expression": "x" * wire.TO_BROWSER_MAX})  # never reaches the browser
    wait_for(lambda: extension.received[-1] == {"type": "release"})  # done: the extension lets go of the tab
    extension.close()


def test_extension_cdp_times_out_and_breaks_off_at_once_when_the_extension_goes(bridge):
    extension = FakeExtension(bridge, answer=lambda command: None)  # never answers
    wait_for(lambda: bridge.links())
    cdp = ExtensionCDP(bridge.best())
    with pytest.raises(CDPError, match="didn't answer Runtime.evaluate in time"):
        cdp.send("Runtime.evaluate", timeout=0.3)
    threading.Timer(0.3, extension.close).start()
    started = time.monotonic()
    with pytest.raises(CDPError, match="went away"):
        cdp.send("Runtime.evaluate", timeout=60)
    assert time.monotonic() - started < 10  # not after the time-out
    with pytest.raises(CDPError, match="went away"):
        cdp.send("Runtime.evaluate")  # and it stays broken
    cdp.close()
    wait_for(lambda: not bridge.links())
    assert bridge.notes == [CHANGED, CHANGED]


def test_cancel_on_the_browsers_bar_says_the_user_stopped_sidelight(bridge):
    detached = {"method": "Inspector.detached", "params": {"reason": "canceled_by_user"}, "sessionId": "tab-1"}
    extension = FakeExtension(bridge, answer=lambda command: {"events": [detached], "error": "Detached while handling command."})
    wait_for(lambda: bridge.links())
    with ExtensionCDP(bridge.best()) as cdp, pytest.raises(CDPError) as raised:
        cdp.send("Runtime.evaluate", session="tab-1")
    assert str(raised.value) == STOPPED
    extension.close()


def test_autofill_works_in_the_browser_used_last_and_the_extensions_button_asks_for_it(bridge):
    chrome = FakeExtension(bridge, "Chrome")
    wait_for(lambda: len(bridge.links()) == 1)
    edge = FakeExtension(bridge, "Edge")
    wait_for(lambda: len(bridge.links()) == 2)
    assert bridge.best().browser == "Edge"  # connected last; neither said it was in front
    chrome.send({"type": "focus"})
    wait_for(lambda: bridge.best().browser == "Chrome")
    edge.send({"type": "autofill"})
    wait_for(lambda: bridge.notes[-1] == AUTOFILL)
    assert bridge.best().browser == "Edge"
    edge.close()
    wait_for(lambda: [link.browser for link in bridge.links()] == ["Chrome"])
    chrome.close()


# ---- setting the host up ---------------------------------------------------------------------------------------------


def setup_for(tmp_path, platform: str, **changes) -> HostSetup:
    options = {
        "home": tmp_path / "home", "user_home": tmp_path / "user", "platform": platform,
        "command": ["/opt/my python/bin/python3", "-I", "/opt/host/run.py"], "environ": {},
    }
    return HostSetup(**{**options, **changes})


def test_on_a_mac_the_host_is_set_up_for_each_browser_there_and_removed_again(tmp_path):
    support = tmp_path / "user" / "Library" / "Application Support"
    for folder in ("Google/Chrome", "Microsoft Edge"):
        (support / folder).mkdir(parents=True)
    setup = setup_for(tmp_path, "darwin")
    assert not setup.installed()
    assert setup.install() == ["Chrome", "Edge"]
    assert not (support / "BraveSoftware").exists()  # a browser that isn't here gets nothing
    for folder in ("Google/Chrome", "Microsoft Edge"):
        manifest = json.loads((support / folder / "NativeMessagingHosts" / "com.sidelight.bridge.json").read_text())
        assert manifest["name"] == "com.sidelight.bridge" and manifest["type"] == "stdio"
        assert manifest["path"] == str(setup.launcher) and manifest["allowed_origins"] == [ORIGIN]  # only Sidelight's
    lines = setup.launcher.read_text(encoding="utf-8").splitlines()
    bridge = shlex.quote(str(tmp_path / "home" / "bridge.json"))
    assert lines[0] == "#!/bin/sh"
    assert lines[-1] == f"exec '/opt/my python/bin/python3' -I /opt/host/run.py --bridge-file {bridge} \"$@\""
    if sys.platform != "win32":
        assert os.access(setup.launcher, os.X_OK)
    assert (setup.extension_dir / "manifest.json").read_bytes() == (BUNDLED / "manifest.json").read_bytes()
    assert setup.installed()
    edge = support / "Microsoft Edge" / "NativeMessagingHosts" / "com.sidelight.bridge.json"
    edge.write_text(json.dumps({"name": "com.sidelight.bridge", "path": "/another/sidelight-bridge"}))
    setup.uninstall()
    assert not (support / "Google" / "Chrome" / "NativeMessagingHosts" / "com.sidelight.bridge.json").exists()
    assert edge.exists()  # another Sidelight's: not this one's to remove
    assert not setup.launcher.exists() and not setup.extension_dir.exists() and not setup.installed()


def test_on_linux_the_host_goes_into_the_browsers_config_folder_and_the_extension_folder_keeps_up(tmp_path):
    config = tmp_path / "xdg"
    (config / "chromium").mkdir(parents=True)
    setup = setup_for(tmp_path, "linux", environ={"XDG_CONFIG_HOME": str(config)})
    stale = setup.extension_dir / "old.js"
    stale.parent.mkdir(parents=True)
    stale.write_text("an earlier version's")
    assert setup.install() == ["Chromium"]
    manifest = json.loads((config / "chromium" / "NativeMessagingHosts" / "com.sidelight.bridge.json").read_text())
    assert manifest["path"] == str(setup.launcher)
    copied = sorted(p.relative_to(setup.extension_dir).as_posix() for p in setup.extension_dir.rglob("*") if p.is_file())
    assert copied == sorted(p.relative_to(BUNDLED).as_posix() for p in BUNDLED.rglob("*") if p.is_file())
    assert setup.refresh() and not setup_for(tmp_path / "elsewhere", "linux").refresh()  # only where it's set up


class FakeRegistry:
    """winreg, for HKEY_CURRENT_USER's default values."""

    HKEY_CURRENT_USER, KEY_WRITE, REG_SZ = "HKCU", 0x20006, 1

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    class Key:
        def __init__(self, path: str) -> None:
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *_exc) -> None:
            pass

    def CreateKeyEx(self, root, subkey, reserved=0, access=0):  # noqa: N802 - winreg's names
        return self.Key(f"{root}\\{subkey}")

    def SetValueEx(self, key, name, reserved, kind, value):  # noqa: N802
        assert name == "" and kind == self.REG_SZ
        self.values[key.path] = value

    def OpenKey(self, root, subkey):  # noqa: N802
        if f"{root}\\{subkey}" not in self.values:
            raise FileNotFoundError(subkey)
        return self.Key(f"{root}\\{subkey}")

    def QueryValueEx(self, key, name):  # noqa: N802
        return self.values[key.path], self.REG_SZ

    def DeleteKey(self, root, subkey):  # noqa: N802
        del self.values[f"{root}\\{subkey}"]


def test_on_windows_each_browser_finds_the_host_through_the_registry(tmp_path):
    registry = FakeRegistry()
    app = r"C:\Program Files\Sidelight\Sidelight.exe"
    setup = setup_for(tmp_path, "win32", command=[app, "--bridge-host"], frozen=True, registry=registry)
    assert setup.install() == ["Chrome", "Edge", "Brave", "Chromium"]
    manifest = setup.folder / "com.sidelight.bridge.json"
    keys = [r"Google\Chrome", r"Microsoft\Edge", r"BraveSoftware\Brave-Browser", "Chromium"]
    assert registry.values == {rf"HKCU\Software\{key}\NativeMessagingHosts\com.sidelight.bridge": str(manifest) for key in keys}
    assert json.loads(manifest.read_text())["path"] == str(setup.launcher) and setup.launcher.name == "sidelight-bridge.bat"
    raw = setup.launcher.read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n") == 3  # Windows line endings
    bridge = tmp_path / "home" / "bridge.json"
    assert raw.decode().splitlines()[-1] == f'"{app}" "--bridge-host" "--bridge-file" "{bridge}" %*'
    assert setup.installed()
    brave = r"HKCU\Software\BraveSoftware\Brave-Browser\NativeMessagingHosts\com.sidelight.bridge"
    registry.values[brave] = r"C:\Users\other\AppData\Roaming\Sidelight\bridge\com.sidelight.bridge.json"
    setup.uninstall()
    assert list(registry.values) == [brave]  # another Sidelight's: not this one's to remove
    assert not setup.folder.exists() and not setup.installed()


def test_from_source_the_host_runs_from_a_copy_of_its_own_with_python_alone(tmp_path):
    import sidelight

    setup = HostSetup(home=tmp_path / "home", user_home=tmp_path / "user", environ={})
    setup.install()
    python, isolated, runner = setup.command  # the base Python, isolated from the environment and user site
    assert isolated == "-I" and Path(runner) == setup.runner and runner.startswith(str(tmp_path / "home"))
    source = str(Path(sidelight.__file__).resolve().parents[1])
    assert source not in setup.launcher.read_text(encoding="utf-8")  # it needs nothing from where Sidelight is
    started = [[*setup.command, "--bridge-file", str(tmp_path / "home" / "bridge.json"), "chrome-extension://x/"]]
    if sys.platform != "win32":
        started.append([str(setup.launcher), "chrome-extension://x/"])  # as the browser starts it
    for command in started:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
        assert result.returncode == 0, result.stderr.decode()
        assert wire.read_native(io.BytesIO(result.stdout)) == {"type": "bridge", "sidelight": False}


def test_the_extensions_id_comes_from_its_key_and_it_asks_for_no_more_than_it_needs():
    assert extension_id({"key": "YWJj"}) == "lkhibglpipabmpokebebeanofnkocccd"  # sha256(b"abc"), written a-p
    manifest = bundled_manifest()
    assert extension_id(manifest) == EXTENSION_ID and ORIGIN == f"chrome-extension://{EXTENSION_ID}/"
    assert manifest["manifest_version"] == 3 and sorted(manifest["permissions"]) == ["debugger", "nativeMessaging", "tabs"]
    assert not {"host_permissions", "optional_permissions", "content_scripts", "externally_connectable"} & set(manifest)
    for name in [manifest["background"]["service_worker"], *manifest["icons"].values()]:
        assert (BUNDLED / name).is_file()
    assert f'const HOST = "{wire.HOST_NAME}";' in (BUNDLED / "background.js").read_text(encoding="utf-8")


def test_the_host_runs_the_python_the_environment_names_so_it_survives_homebrew_updates(monkeypatch, tmp_path):
    from sidelight.apply import extension

    if sys.platform == "win32":
        pytest.skip("a Windows environment names a folder with python.exe in it, which is what it runs already")
    named = tmp_path / "opt" / "python@3.12" / "bin" / f"python{sys.version_info.major}.{sys.version_info.minor}"
    named.parent.mkdir(parents=True)
    named.touch()
    monkeypatch.setattr(sys, "_home", str(named.parent), raising=False)
    monkeypatch.setattr(sys, "_base_executable", "/opt/homebrew/Cellar/python@3.12/3.12.16/bin/python3.12")
    assert extension.base_python() == str(named)
    named.unlink()  # not there: the file the environment was made from
    assert extension.base_python() == "/opt/homebrew/Cellar/python@3.12/3.12.16/bin/python3.12"
