"""Filling an application page with the proposals the user approved, in the user's tab (through Sidelight's
extension) or the application browser (:func:`fill_form`, all at once; :mod:`sidelight.apply.live` fills one field
at a time with the same :class:`_Filler`).

Text boxes get their value through the native setter with input and change events (what React-style pages
notice), native selects the option, radio buttons and checkboxes a click when their state must change, pickers
(ARIA comboboxes, dropdown buttons, search boxes) the option's text typed in (and Enter, for a search box that looks
choices up only then) and the matching option picked (a long list is scrolled through to it), and file inputs the
CV (``DOM.setFileInputFiles``; when the browser won't hand the page a file from disk, as it may through Sidelight's
extension, its bytes go in through a ``DataTransfer``). Every field is read back to check it took; what Sidelight
filled is outlined on the page, and it scrolls to the first required field left for the user. It never submits,
never clicks a button other than a dropdown's and never navigates: while it fills, a guard on the page cancels
submitting and clicks on submit-like buttons.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import mimetypes
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from sidelight.apply.browser import Frame, PageSession, same_page
from sidelight.apply.cdp import CDPError
from sidelight.apply.form import TEXT_KINDS, Form, FormField
from sidelight.apply.mapping import DRAFT, FILE_SOURCE, KEEP, Proposal, norm

log = logging.getLogger(__name__)

GUARD_MS = 45000  # the guard switches itself off after this long, should Sidelight not get to it
OPTION_WAIT_S = 4.0  # how long a picker may take to show the option typed into it
OPTION_POLL_S = 0.15
SEARCH_AFTER_S = 1.0  # a picker that shows no choices this long after typing gets an Enter (Workday's search)
SCAN_AFTER_S = 0.4  # a long list of choices is scrolled through once they've had this long to come
SCAN_TIMEOUT_S = 40.0
FILE_SETTLE_S = 0.4
FILE_CHUNK = 384 * 1024  # bytes per call when a file goes in as its bytes: well under the 1 MB a browser takes at once
MAX_FILE_BYTES = 20 * 1024 * 1024
FILLED, DRAFTED, ATTACHED, UNCHANGED, FAILED, NEEDED = "filled", "drafted", "attached", "unchanged", "failed", "needed"
ANSWERED, SKIPPED = "answered", "skipped"  # filling in live: the user's own answer went in; the user left it
DONE = frozenset({FILLED, DRAFTED, ATTACHED, UNCHANGED, ANSWERED})


@dataclass
class FieldResult:
    field_id: str
    label: str
    status: str  # filled | drafted | attached | unchanged | answered | failed | skipped | needed (left for the user)
    value: str | list[str] = ""  # what Sidelight put in
    detail: str = ""
    required: bool = False
    private: bool = False  # Sidelight never fills it in (a password, an identity or bank number, …): the user does
    remembered: bool = False  # the user's answer is kept for next time


@dataclass
class FillReport:
    url: str
    title: str
    results: list[FieldResult] = field(default_factory=list)
    navigated: bool = False  # the page went somewhere else meanwhile (Sidelight never navigates)
    live: bool = False  # filled in one field at a time, asking the user as it went
    stopped: bool = False  # the user stopped it
    paged: bool = False  # the form goes on over more pages
    problem: str = ""  # why it ended early (the page was closed, the browser let go of it)
    kept: list[str] = field(default_factory=list)  # fields whose answer, typed on the page, was kept in the profile
    located: list[str] = field(default_factory=list)  # "<school>: <where it is>", as the model said, kept too

    def having(self, *statuses: str) -> list[FieldResult]:
        return [r for r in self.results if r.status in statuses]

    def filled_values(self) -> dict[str, str | list[str]]:
        """What Sidelight put into each field it filled."""
        return {r.field_id: r.value for r in self.results if r.status in DONE}


def _as_set(value: str | list[str]) -> set[str]:
    return {norm(v) for v in (value if isinstance(value, list) else [value]) if norm(v)}


def _same_value(shown: str | list[str], wanted: str | list[str], kind: str) -> bool:
    if isinstance(wanted, list) or isinstance(shown, list):
        return _as_set(shown) == _as_set(wanted)
    if kind in TEXT_KINDS:
        return " ".join(str(shown).split()) == " ".join(str(wanted).split())
    a, b = norm(str(shown)), norm(str(wanted))
    return bool(b) and (a == b or b in a)


class _Filler:
    def __init__(self, page: PageSession, cancel: threading.Event | None) -> None:
        self.page = page
        self.cancel = cancel

    def text(self, frame: Frame, f: FormField, value: str) -> tuple[bool, str]:
        result = self.page.call(frame, "setText", f.id, value) or {}
        return bool(result.get("ok")), result.get("why", "")

    def select(self, frame: Frame, f: FormField, value: str) -> tuple[bool, str]:
        result = self.page.call(frame, "setSelect", f.id, value) or {}
        return bool(result.get("ok")), result.get("why", "")

    def radio(self, frame: Frame, f: FormField, value: str) -> tuple[bool, str]:
        result = self.page.call(frame, "setRadio", f.id, value) or {}
        return bool(result.get("ok")), result.get("why", "")

    def checks(self, frame: Frame, f: FormField, value: str | list[str]) -> tuple[bool, str]:
        result = self.page.call(frame, "setChecks", f.id, value if isinstance(value, list) else [value]) or {}
        return bool(result.get("ok")), result.get("why", "")

    def combobox(self, frame: Frame, f: FormField, value: str) -> tuple[bool, str]:
        start = self.page.call(frame, "comboStart", f.id) or {}
        if not start.get("ok"):
            return False, start.get("why", "it isn't on the page anymore")
        typeable = bool(start.get("typeable"))
        if typeable:
            self.page.insert_text(value)  # as typed: the picker shows the options that match
        begun = time.monotonic()
        deadline = begun + OPTION_WAIT_S
        searched = scanned = False
        found: dict = {}
        while time.monotonic() < deadline and not (self.cancel is not None and self.cancel.is_set()):
            found = self.page.call(frame, "comboFind", f.id, value) or {}
            if found.get("found"):
                break
            waited = time.monotonic() - begun
            if typeable and not searched and not found.get("options") and waited >= SEARCH_AFTER_S:
                searched = True  # a picker that looks choices up only once Enter is pressed
                self.page.call(frame, "comboSearch", f.id)
                deadline = time.monotonic() + OPTION_WAIT_S
            elif found.get("more") and not scanned and waited >= SCAN_AFTER_S:
                scanned = True  # a long list: the choice may be further down it
                found = self.page.call(frame, "comboScan", f.id, value, timeout=SCAN_TIMEOUT_S) or {}
                if found.get("found"):
                    break
            time.sleep(OPTION_POLL_S)
        if not found.get("found"):
            self.page.call(frame, "comboDone", f.id, True)
            seen = ", ".join(f"“{o}”" for o in (found.get("options") or [])[:4])
            return False, f"no choice like “{value}”" + (f" (it offers {seen})" if seen else "")
        picked = self.page.call(frame, "comboPick", f.id, value) or {}
        self.page.call(frame, "comboDone", f.id, not picked.get("ok"))
        return bool(picked.get("ok")), "" if picked.get("ok") else "the picker didn't take the choice"

    def file(self, frame: Frame, f: FormField, value: str) -> tuple[bool, str]:
        path = Path(value)
        if not path.is_file():
            return False, f"{path.name} isn't there anymore"
        object_id = self.page.element(frame, f.id)
        try:
            self.page.cdp.send("DOM.setFileInputFiles", {"files": [str(path)], "objectId": object_id}, session=frame.session)
        except CDPError as exc:
            log.info("The browser didn't take the file from disk (%s): sending its bytes", exc)
            ok, why = self.file_bytes(frame, f, path)
            if not ok:
                return False, why
        time.sleep(FILE_SETTLE_S)
        info = self.page.call(frame, "fileInfo", f.id) or {}
        if path.name in (info.get("names") or []):
            return True, ""
        # Some pages swap the input for a list of attached files: the file's name on the page is as good.
        if not info.get("exists") and self.page.call(frame, "pageShows", path.name):
            return True, ""
        return False, "the page didn't take the file"

    def file_bytes(self, frame: Frame, f: FormField, path: Path) -> tuple[bool, str]:
        """Put the file at ``path`` into the file input of ``f`` as its bytes."""
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            return False, f"{path.name} is too large to attach ({size / 2**20:.0f} MB)"
        data = path.read_bytes()
        for index, start in enumerate(range(0, len(data), FILE_CHUNK)):
            chunk = base64.b64encode(data[start : start + FILE_CHUNK]).decode("ascii")
            self.page.call(frame, "fileChunk", f.id, index, chunk)
        kind = mimetypes.guess_type(path.name)[0] or ""
        result = self.page.call(frame, "fileSet", f.id, path.name, kind) or {}
        return bool(result.get("ok")), "" if result.get("ok") else "the page didn't take the file"

    def one(self, frame: Frame, proposal: Proposal) -> tuple[bool, str]:
        f, value = proposal.field, proposal.value
        if f.kind == "file":
            return self.file(frame, f, str(value))
        if f.kind in TEXT_KINDS:
            return self.text(frame, f, str(value))
        if f.kind == "select":
            return self.select(frame, f, str(value))
        if f.kind == "radio":
            return self.radio(frame, f, str(value))
        if f.kind in ("checkbox", "checkboxes"):
            return self.checks(frame, f, value)
        if f.kind == "combobox":
            return self.combobox(frame, f, str(value))
        return False, "Sidelight can't fill this kind of field"


def _guard(page: PageSession, on: bool) -> None:
    for frame in page.frames:
        with contextlib.suppress(CDPError):
            page.call(frame, "guard", on, GUARD_MS)


def fill_form(
    page: PageSession,
    form: Form,
    proposals: list[Proposal],
    *,
    cancel: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
) -> FillReport:
    """Fill ``proposals`` into ``page`` (the tab ``form`` was read from) and say how it went, field by field."""
    report = FillReport(form.url, form.title)
    where = page.locate([f.id for f in form.fields])
    filler = _Filler(page, cancel)
    todo = [p for p in proposals if p.fillable and p.source != KEEP]
    _guard(page, True)
    with contextlib.suppress(CDPError):
        page.cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True}, session=page.session)
    try:
        for index, proposal in enumerate(todo, 1):
            f = proposal.field
            result = FieldResult(f.id, f.shown_label, FAILED, proposal.value, required=f.required)
            report.results.append(result)
            if cancel is not None and cancel.is_set():
                result.detail = "stopped before it got there"
                continue
            frame = where.get(f.id)
            if frame is None:
                result.detail = "it isn't on the page anymore"
                continue
            if progress is not None:
                progress(f"Filling {index} of {len(todo)}: {f.shown_label[:60]}…")
            if index % 10 == 0:
                _guard(page, True)  # a long form: the guard stays on while it's filled
            try:
                ok, why = filler.one(frame, proposal)
            except CDPError as exc:
                ok, why = False, str(exc)
                log.info("Filling a field failed: %s", exc)
            if ok:
                result.status = ATTACHED if proposal.source == FILE_SOURCE else DRAFTED if proposal.source == DRAFT else FILLED
            else:
                result.detail = why or "the page didn't take it"
    finally:
        _guard(page, False)
        with contextlib.suppress(CDPError):
            page.cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": False}, session=page.session)

    # Read every field back: what took, what the page changed back, and what's left for the user.
    current = _read(page, form, where)
    for result in report.results:
        f = form.find(result.field_id)
        if result.status in (FILLED, DRAFTED) and f is not None and result.field_id in current:
            if not _same_value(current[result.field_id], result.value, f.kind):
                result.status, result.detail = FAILED, "the page changed it back"
    done = {r.field_id for r in report.results}
    reasons = {p.field.id: p.reason for p in proposals}
    for f in form.fields:
        if f.id in done or f.id not in current:
            continue
        value = current[f.id]
        if not (("; ".join(value) if isinstance(value, list) else str(value)).strip()):
            report.results.append(FieldResult(f.id, f.shown_label, NEEDED, detail=reasons.get(f.id, ""), required=f.required))

    filled = [r.field_id for r in report.results if r.status in DONE]
    needed = [r.field_id for r in report.results if r.status in (NEEDED, FAILED) and r.required]
    first = next((r.field_id for r in sorted(report.results, key=lambda r: _order(form, r.field_id)) if r.field_id in needed), "")
    for frame in page.frames:
        mine = [i for i, fr in where.items() if fr is frame]
        with contextlib.suppress(CDPError):
            page.call(frame, "mark", [i for i in filled if i in mine], [i for i in needed if i in mine], first if first in mine else "")
    with contextlib.suppress(CDPError):
        report.navigated = not same_page(page.url(), form.url)
        page.cdp.send("Page.bringToFront", session=page.session)
    log.info(
        "Filled an application: %d filled, %d failed, %d left for the user",
        len(filled), len(report.having(FAILED)), len(report.having(NEEDED)),
    )
    return report


def _order(form: Form, field_id: str) -> int:
    return next((index for index, f in enumerate(form.fields) if f.id == field_id), len(form.fields))


def _read(page: PageSession, form: Form, where: dict[str, Frame]) -> dict[str, str | list[str]]:
    values: dict[str, str | list[str]] = {}
    for frame in page.frames:
        kinds = {f.id: f.kind for f in form.fields if where.get(f.id) is frame}
        if not kinds:
            continue
        try:
            found = page.call(frame, "values", kinds) or {}
        except CDPError:
            continue
        for field_id, value in found.items():
            values[field_id] = [str(v) for v in value] if isinstance(value, list) else str(value)
    return values
