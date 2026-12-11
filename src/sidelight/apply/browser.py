"""Where Autofill reads job applications and fills them in, through the Chrome DevTools Protocol: the tab the user is
looking at in their own browser, through Sidelight's extension (:class:`ExtensionBrowser`), or the application
browser, a Chrome (or, on Windows without Chrome, Microsoft Edge) of Sidelight's own (:class:`ApplicationBrowser`).

The application browser runs with its own profile folder (``apply-browser`` in Sidelight's settings folder), so the
user's everyday browser is never touched (Chrome 136 and later refuse remote debugging of the default profile
anyway). The user signs in to job sites there once. Its DevTools port is picked by Chrome
(``--remote-debugging-port=0``), listens on this computer only, and is found again from the ``DevToolsActivePort``
file Chrome writes into the profile folder, so a browser that's already running is used again rather than started
twice.

Both are read and filled by the same code; the extension stands in for the browser-wide calls it makes. Every call
here blocks: run them on a worker thread.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from sidelight.apply.bridge import ExtensionCDP, ExtensionLink
from sidelight.apply.cdp import CDP, CDPError
from sidelight.apply.form import Form, FormField
from sidelight.apply.page_js import LIBRARY
from sidelight.apply.posting import FETCH_TIMEOUT_S, find_posting
from sidelight.config import app_home
from sidelight.redact import redact

log = logging.getLogger(__name__)

BROWSER_DIR = "apply-browser"
PORT_FILE = "DevToolsActivePort"
START_TIMEOUT_S = 30
PROBE_TIMEOUT_S = 2.0
EXTRACT_TIMEOUT_S = 120  # opening every picker to read its choices takes a moment on long forms
PAGE_TEXT_CHARS = 20000
FRAME_TEXT_CHARS = 20000
WORLD = "sidelight-apply"
NO_PAGE = (
    "There's no web page open in Sidelight's own Chrome window (the application browser). Open the job application in "
    "that window, then click Autofill."
)
CLOSED = "The tab with the application was closed. Open it again, then click Autofill."
NOT_OPEN = "The application browser isn't open."
OFF_LIMITS = (
    "Sidelight can't read that tab: the browser keeps extensions out of it (its own pages, the Chrome Web Store, other "
    "extensions, and sites your organization blocks)."
)
Progress = Callable[[str], None]


class BrowserError(RuntimeError):
    """A problem with the application browser, worded for the user."""


class BrowserNotRunning(BrowserError):
    pass


class NoApplicationPage(BrowserError):
    pass


class PageChanged(BrowserError):
    pass


class Cancelled(BrowserError):
    pass


def browser_dir() -> Path:
    return app_home() / BROWSER_DIR


def find_browser() -> Path | None:
    """Google Chrome where it's installed (Chromium, or Microsoft Edge, when there's no Chrome)."""
    candidates: list[Path] = []
    if sys.platform == "win32":
        bases = [os.environ.get(name, "") for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        bases = [Path(base) for base in bases if base]
        candidates += [base / "Google" / "Chrome" / "Application" / "chrome.exe" for base in bases]
        candidates += _registered("chrome.exe")
        candidates += [base / "Microsoft" / "Edge" / "Application" / "msedge.exe" for base in bases]
        candidates += _registered("msedge.exe")
    elif sys.platform == "darwin":
        for root in (Path("/Applications"), Path.home() / "Applications"):
            candidates += [
                root / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome",
                root / "Chromium.app" / "Contents" / "MacOS" / "Chromium",
                root / "Microsoft Edge.app" / "Contents" / "MacOS" / "Microsoft Edge",
            ]
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                candidates.append(Path(found))
    return next((path for path in candidates if path.is_file()), None)


def _registered(exe: str) -> list[Path]:
    """Where Windows says ``exe`` is installed (its App Paths entry)."""
    try:
        import winreg
    except ImportError:
        return []
    found = []
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as key:
                value, _kind = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        if isinstance(value, str) and value.strip():
            found.append(Path(value.strip().strip('"')))
    return found


def launch_command(executable: Path, profile_dir: Path, *, headless: bool = False, url: str = "") -> list[str]:
    args = [
        str(executable),
        "--remote-debugging-port=0",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if headless:
        args.append("--headless=new")
    if url:
        args.append(url)
    return args


def devtools_endpoint(profile_dir: Path) -> str | None:
    """The DevTools WebSocket address of the browser running with ``profile_dir``, or None when none answers."""
    try:
        first = (profile_dir / PORT_FILE).read_text(encoding="utf-8").splitlines()[0].strip()
        port = int(first)
    except (OSError, ValueError, IndexError):
        return None
    if not 0 < port < 65536:
        return None
    try:
        response = httpx.get(f"http://127.0.0.1:{port}/json/version", timeout=PROBE_TIMEOUT_S, trust_env=False)
        url = response.json().get("webSocketDebuggerUrl", "") if response.status_code == 200 else ""
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    # Only ever a browser on this computer, on the port it said.
    if not isinstance(url, str) or not url.startswith(f"ws://127.0.0.1:{port}/devtools/browser/"):
        return None
    return url


def same_page(a: str, b: str) -> bool:
    """Whether two addresses are the same page (a different #fragment doesn't count)."""
    pa, pb = urlparse(a), urlparse(b)
    return (pa.scheme, pa.netloc, pa.path, pa.query) == (pb.scheme, pb.netloc, pb.path, pb.query)


@dataclass
class Frame:
    session: str
    frame_id: str
    context: int
    url: str


def _frames_of(tree: dict[str, Any]) -> list[dict[str, Any]]:
    frames = [tree.get("frame", {})]
    for child in tree.get("childFrames") or []:
        frames += _frames_of(child)
    return frames


class PageSession:
    """A browser tab, attached over a DevTools connection (or the extension's), with Sidelight's script in an isolated
    world of each of its frames, cross-origin ones (a Greenhouse form on a company's career site) too."""

    def __init__(self, cdp: CDP, target_id: str) -> None:
        self.cdp = cdp
        self.target_id = target_id
        try:
            self.session = cdp.send("Target.attachToTarget", {"targetId": target_id, "flatten": True})["sessionId"]
        except (CDPError, KeyError) as exc:
            off_limits = any(word in str(exc).lower() for word in ("cannot access", "cannot attach", "cannot be scripted"))
            raise PageChanged(OFF_LIMITS if off_limits else CLOSED) from exc
        self.frames = self._frames()

    def _frames(self) -> list[Frame]:
        frames: list[Frame] = []
        seen: set[str] = set()
        queue = [self.session]
        while queue:
            session = queue.pop(0)
            with contextlib.suppress(CDPError):
                self.cdp.send(
                    "Target.setAutoAttach",
                    {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True},
                    session=session,
                )
            for event in self.cdp.events("Target.attachedToTarget", wait=0.5):
                params = event.get("params") or {}
                child = params.get("sessionId")
                if not child or event.get("sessionId") != session:
                    continue  # not a frame of this session's (the tab's own attach, say)
                if (params.get("targetInfo") or {}).get("type") == "iframe":
                    queue.append(child)
                else:  # a worker: nothing to fill there
                    with contextlib.suppress(CDPError):
                        self.cdp.send("Target.detachFromTarget", {"sessionId": child})
            try:
                tree = self.cdp.send("Page.getFrameTree", session=session).get("frameTree") or {}
            except CDPError:
                continue
            for frame in _frames_of(tree):
                frame_id = frame.get("id")
                if not frame_id or frame_id in seen:
                    continue
                try:
                    world = self.cdp.send(
                        "Page.createIsolatedWorld", {"frameId": frame_id, "worldName": WORLD}, session=session
                    )
                    context = int(world["executionContextId"])
                    self._evaluate(session, context, LIBRARY, timeout=10)
                except (CDPError, KeyError, ValueError, TypeError):
                    continue  # a frame of another process (its own session has it), or one that's gone
                seen.add(frame_id)
                frames.append(Frame(session, frame_id, context, str(frame.get("url", ""))))
        if not frames:
            raise PageChanged("Sidelight couldn't read that tab. Reload the page, then click Autofill again.")
        return frames

    def _evaluate(self, session: str, context: int, expression: str, *, timeout: float = 15.0) -> Any:
        result = self.cdp.send(
            "Runtime.evaluate",
            {"expression": expression, "contextId": context, "returnByValue": True, "awaitPromise": True},
            session=session,
            timeout=timeout,
        )
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            text = (details.get("exception") or {}).get("description") or details.get("text") or "an error"
            raise CDPError(f"the page's script failed: {str(text)[:300]}")
        return (result.get("result") or {}).get("value")

    def call(self, frame: Frame, function: str, *args: Any, timeout: float = 15.0) -> Any:
        """Run ``__sidelightApply.<function>(*args)`` in ``frame`` (arguments go as JSON) and return its result."""
        arguments = ", ".join(json.dumps(arg) for arg in args)
        return self._evaluate(frame.session, frame.context, f"globalThis.__sidelightApply.{function}({arguments})", timeout=timeout)

    def element(self, frame: Frame, field_id: str) -> str:
        """A handle (remote object id) on the element of ``field_id`` in ``frame``."""
        result = self.cdp.send(
            "Runtime.evaluate",
            {"expression": f"globalThis.__sidelightApply.element({json.dumps(field_id)})", "contextId": frame.context},
            session=frame.session,
        )
        object_id = (result.get("result") or {}).get("objectId")
        if not object_id:
            raise CDPError("the field isn't on the page anymore")
        return object_id

    def locate(self, ids: list[str]) -> dict[str, Frame]:
        """Which frame each of the fields ``ids`` is in (fields no frame has anymore are left out)."""
        where: dict[str, Frame] = {}
        for frame in self.frames:
            try:
                found = self.call(frame, "has", ids)
            except CDPError:
                continue
            for field_id in found or []:
                where.setdefault(field_id, frame)
        return where

    def url(self) -> str:
        info = self.cdp.send("Target.getTargetInfo", {"targetId": self.target_id}).get("targetInfo") or {}
        return str(info.get("url", ""))

    def insert_text(self, text: str) -> None:
        """Type ``text`` into the focused element, as an input method would (trusted input events)."""
        self.cdp.send("Input.insertText", {"text": text}, session=self.session)


def recent_targets(endpoint: str) -> list[str]:
    """The ids of the browser's tabs, the one used most recently first (the order DevTools' /json/list keeps)."""
    try:
        port = urlparse(endpoint).port
        response = httpx.get(f"http://127.0.0.1:{port}/json/list", timeout=PROBE_TIMEOUT_S, trust_env=False)
        return [str(item.get("id", "")) for item in response.json() if isinstance(item, dict)]
    except (httpx.HTTPError, ValueError, AttributeError, TypeError):
        return []


def choose_tab(cdp: CDP, recent: list[str] | None = None, empty: str = NO_PAGE) -> dict[str, Any]:
    """The tab the user is looking at: the focused one, else a visible one, else the web page used most recently
    (``recent``: tab ids, the latest first). ``empty`` says why there's none."""
    infos = cdp.send("Target.getTargets").get("targetInfos") or []
    pages = [t for t in infos if t.get("type") == "page" and urlparse(str(t.get("url", ""))).scheme in ("http", "https", "file")]
    rank = {target: index for index, target in enumerate(recent or [])}
    pages.sort(key=lambda t: rank.get(str(t.get("targetId")), len(rank)))
    if not pages:
        raise NoApplicationPage(empty)
    if len(pages) == 1:
        return pages[0]
    best, best_score = pages[0], -1
    for page in pages:
        try:
            session = cdp.send("Target.attachToTarget", {"targetId": page["targetId"], "flatten": True})["sessionId"]
        except (CDPError, KeyError):
            continue
        try:
            state = cdp.send(
                "Runtime.evaluate",
                {"expression": "[document.visibilityState === 'visible', document.hasFocus()]", "returnByValue": True},
                session=session,
                timeout=5,
            )
            visible, focused = (state.get("result") or {}).get("value") or [False, False]
        except (CDPError, ValueError, TypeError):
            visible = focused = False
        finally:
            with contextlib.suppress(CDPError):
                cdp.send("Target.detachFromTarget", {"sessionId": session})
        score = 2 * bool(focused) + bool(visible)
        if score > best_score:
            best, best_score = page, score
    return best


class ApplicationBrowser:
    """The dedicated browser Apply works in (see the module's description)."""

    label = "the application browser"  # where the application is, as the chat says it
    no_page = NO_PAGE

    def __init__(self, profile_dir: Path | None = None, executable: Path | str | None = None, *, headless: bool = False) -> None:
        self._profile_dir = Path(profile_dir) if profile_dir is not None else None
        self.executable = Path(executable) if executable else None
        self.headless = headless
        self.process: subprocess.Popen | None = None
        self._lock = threading.Lock()  # one start at a time

    @property
    def profile_dir(self) -> Path:
        return self._profile_dir or browser_dir()

    def endpoint(self) -> str | None:
        return devtools_endpoint(self.profile_dir)

    def connect(self) -> CDP:
        return self._connect(self._running())

    def _running(self) -> str:
        endpoint = self.endpoint()
        if not endpoint:
            raise BrowserNotRunning(NOT_OPEN)
        return endpoint

    @staticmethod
    def _connect(endpoint: str) -> CDP:
        try:
            return CDP(endpoint)
        except CDPError as exc:
            raise BrowserError(f"Couldn't reach the application browser: {exc}") from exc

    def _session(self) -> tuple[CDP, list[str]]:
        """A DevTools connection, and the ids of the browser's tabs, the one used most recently first."""
        endpoint = self._running()
        return self._connect(endpoint), recent_targets(endpoint)

    def open(self, url: str = "") -> str:
        """Start the application browser (or bring the one running forward, with ``url`` in a new tab if given);
        returns its DevTools address."""
        with self._lock:
            endpoint = self.endpoint()
            if endpoint:
                self._bring_forward(endpoint, url)
                return endpoint
            executable = self.executable or find_browser()
            if executable is None or not executable.is_file():
                raise BrowserError(
                    "Sidelight couldn't find Google Chrome on this computer (or Microsoft Edge on Windows). Install "
                    "Chrome, then try again."
                )
            folder = self.profile_dir
            folder.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                (folder / PORT_FILE).unlink()  # left by a browser that's gone: wait for the new one's
            options: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            if sys.platform == "win32":
                options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                options["start_new_session"] = True  # it stays open when Sidelight quits
            try:
                self.process = subprocess.Popen(launch_command(executable, folder, headless=self.headless, url=url), **options)
            except OSError as exc:
                raise BrowserError(f"Couldn't start {executable.name}: {exc}") from exc
            log.info("Started the application browser (%s)", executable.name)
            deadline = time.monotonic() + START_TIMEOUT_S
            exited_at = 0.0
            while time.monotonic() < deadline:
                endpoint = self.endpoint()
                if endpoint:
                    return endpoint
                if self.process.poll() is not None:
                    exited_at = exited_at or time.monotonic()
                    if time.monotonic() - exited_at > 3:
                        break
                time.sleep(0.2)
            raise BrowserError(
                "The application browser didn't start properly. Close any window it opened, then try again."
            )

    def _bring_forward(self, endpoint: str, url: str) -> None:
        try:
            with CDP(endpoint, timeout=5) as cdp:
                if url:
                    cdp.send("Target.createTarget", {"url": url})
                    return
                infos = cdp.send("Target.getTargets").get("targetInfos") or []
                page = next((t for t in infos if t.get("type") == "page"), None)
                if page is not None:
                    cdp.send("Target.activateTarget", {"targetId": page["targetId"]})
                else:
                    cdp.send("Target.createTarget", {"url": "about:blank"})
        except CDPError as exc:
            log.info("Couldn't bring the application browser forward: %s", exc)

    def close(self) -> None:
        """End a browser this object started (tests; the user closes theirs)."""
        process, self.process = self.process, None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(5)

    # ---- the application page ------------------------------------------------------------------------------

    def read_form(
        self, *, read_options: bool = True, cancel: threading.Event | None = None, progress: Progress | None = None
    ) -> Form:
        """The fields of the application in the tab the user is looking at, with the page's text (secrets hidden);
        ``read_options``: the choices of every picker too, and the job posting the application is for."""
        cdp, recent = self._session()
        with cdp:
            tab = choose_tab(cdp, recent, self.no_page)
            if progress is not None:
                progress("Reading the application form…")
            page = PageSession(cdp, tab["targetId"])
            fields: list[FormField] = []
            texts: list[str] = []
            url, title = str(tab.get("url", "")), str(tab.get("title", ""))
            next_id = 1
            paged = False
            for index, frame in enumerate(page.frames):
                if cancel is not None and cancel.is_set():
                    raise Cancelled("Stopped.")
                try:
                    data = page.call(frame, "extract", next_id, FRAME_TEXT_CHARS, read_options, timeout=EXTRACT_TIMEOUT_S)
                except CDPError as exc:
                    log.info("Couldn't read a frame of the application page: %s", exc)
                    continue
                if not isinstance(data, dict):
                    continue
                next_id = data.get("next", next_id) if isinstance(data.get("next"), int) else next_id
                found = [f for f in (FormField.from_page(item) for item in data.get("fields") or []) if f is not None]
                fields += found
                paged = paged or (data.get("paged") is True and (index == 0 or bool(found)))
                if index == 0:
                    url, title = str(data.get("url") or url), str(data.get("title") or title)
                text = str(data.get("text") or "")
                if text and (index == 0 or found):
                    texts.append(text)
            page_text = redact("\n\n".join(texts))[:PAGE_TEXT_CHARS]
            posting = source = ""
            if read_options and fields and not (cancel is not None and cancel.is_set()):
                if progress is not None:
                    progress("Looking for the job description…")
                posting, source = self._posting(page, url, page_text)
        log.info("Read an application form: %d field(s) on %s", len(fields), urlparse(url).netloc or "a page")
        return Form(url, title[:300], page_text, fields, tab["targetId"], paged, posting, source)

    @staticmethod
    def _posting(page: PageSession, url: str, page_text: str) -> tuple[str, str]:
        """The job posting the application is for, fetched by the page itself (see :mod:`sidelight.apply.posting`)."""
        top = page.frames[0]

        def fetch(address: str, as_json: bool) -> str:
            try:
                result = page.call(top, "fetchText", address, as_json, timeout=FETCH_TIMEOUT_S) or {}
            except CDPError:
                return ""
            return str(result.get("body") or "") if result.get("ok") else ""

        try:
            links = [str(link) for link in page.call(top, "postingLinks") or []]
        except CDPError:
            links = []
        return find_posting(fetch, url, page_text, links)

    def open_page(self, form: Form, cdp: CDP) -> PageSession:
        """The tab ``form`` was read from, as long as it still shows that page."""
        page = PageSession(cdp, form.target_id)
        if not same_page(page.url(), form.url):
            raise PageChanged("The application page changed since Sidelight read it. Click Autofill again.")
        return page

    def read_values(self, form: Form, ids: list[str]) -> dict[str, str | list[str]]:
        """What the fields ``ids`` of ``form`` say now (the ones still on the page)."""
        kinds = {f.id: f.kind for f in form.fields if f.id in ids}
        values: dict[str, str | list[str]] = {}
        with self.connect() as cdp:
            page = self.open_page(form, cdp)
            for frame in page.frames:
                try:
                    found = page.call(frame, "values", kinds)
                except CDPError:
                    continue
                for field_id, value in (found or {}).items():
                    if isinstance(value, list):
                        values.setdefault(field_id, [str(v) for v in value])
                    elif isinstance(value, (str, int, float)):
                        values.setdefault(field_id, str(value))
        return values

    def fill(self, form: Form, proposals: list, *, cancel: threading.Event | None = None, progress: Progress | None = None):
        """Fill ``proposals`` (:class:`sidelight.apply.mapping.Proposal`) into the page ``form`` was read from."""
        from sidelight.apply.fill_page import fill_form

        with self.connect() as cdp:
            page = self.open_page(form, cdp)
            return fill_form(page, form, proposals, cancel=cancel, progress=progress)

    def fill_live(self, form: Form, proposals: list, **options: Any):
        """Fill ``proposals`` into the page ``form`` was read from one field at a time, in front of the user, asking
        them as it goes (``options``: see :class:`sidelight.apply.live.LiveFill`), all through one connection."""
        from sidelight.apply.live import LiveFill

        with self.connect() as cdp:
            page = self.open_page(form, cdp)
            return LiveFill(page, form, proposals, **options).run()


class ExtensionBrowser(ApplicationBrowser):
    """The tab the user is looking at in their own browser (Chrome, Edge, Brave…), reached through Sidelight's
    extension (:mod:`sidelight.apply.bridge`). It's read and filled like a tab of the application browser; it never
    opens a window."""

    def __init__(self, link: ExtensionLink) -> None:
        super().__init__()
        self.link = link
        self.label = f"your {link.browser or 'browser'} tab"
        self.no_page = (
            f"The tab in front in {link.browser or 'your browser'} isn't a web page. Open the job application there, "
            "then click Autofill."
        )

    def endpoint(self) -> str | None:
        return None

    def connect(self) -> ExtensionCDP:
        if self.link.closed:
            raise BrowserNotRunning(
                f"Sidelight lost touch with its extension in {self.link.browser or 'your browser'}. Is the browser "
                "still open? Click Autofill again."
            )
        try:
            return ExtensionCDP(self.link)
        except CDPError as exc:
            raise BrowserNotRunning(str(exc)) from exc

    def _session(self) -> tuple[ExtensionCDP, list[str]]:
        return self.connect(), []

    def open(self, url: str = "") -> str:
        raise BrowserError("Sidelight doesn't open windows in your browser.")
