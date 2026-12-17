"""Autofill, live: Sidelight fills in the application one field at a time, in the page's order, in front of the user.
Each field is scrolled into view and outlined in blue while Sidelight works on it, filled in, read back and outlined
in green (purple for a draft the user should read), then a short pause, so the user can follow.

When Sidelight has no value for a field, it stops there and asks the user (a :class:`Question`, answered in the panel
with an :class:`Answer`): it fills their answer in right away and, unless they say not to, keeps it in their profile
for next time (see :mod:`sidelight.apply.learning`: an education answer in that education entry, a question about one
company for that company only, …). What the user types on the page themselves meanwhile is kept the same way at the
end, and so is where their school is, once the model has said and the user left it as it was. A field the page says
something is wrong with gets another try (the model sees what the page said), else the user is asked. A
question about the job itself (why this company or role, a cover letter) gets an answer suggested from the job
posting and the user's CV, for them to edit, rewrite or skip; it's never remembered. When a field doesn't take a
value, the user is asked to set it on the page themselves, and what they set is read back. Fields only the user may
fill in (passwords, identity and bank numbers, dates of birth, payment) are left, outlined in orange; a box that asks
the user to agree is ticked only when they say so, each time, and never remembered. Fields that appear meanwhile (an
address that depends on the country chosen, say) are filled in once the rest is done.

It never submits, never navigates and never clicks Next: the page's guard stays on for the whole run. It all runs on
one connection to the tab, on a worker thread; the user's answers come in on a queue.
"""

from __future__ import annotations

import contextlib
import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from sidelight.apply.answers import company_names, normalize_question
from sidelight.apply.browser import EXTRACT_TIMEOUT_S, Frame, PageSession, same_page
from sidelight.apply.cdp import CDPError
from sidelight.apply.education import entry_slots, location_parts
from sidelight.apply.fill_page import (
    ANSWERED,
    ATTACHED,
    DRAFTED,
    FAILED,
    FILLED,
    GUARD_MS,
    NEEDED,
    SKIPPED,
    FieldResult,
    FillReport,
    _Filler,
    _read,
    _same_value,
)
from sidelight.apply.form import FILE, Form, FormField
from sidelight.apply.learning import Learned, apply_learned, learning
from sidelight.apply.mapping import (
    DRAFT,
    FILE_SOURCE,
    KEEP,
    NEVER,
    PROFILE,
    SAVED,
    Proposal,
    about_the_job,
    asks_consent,
    can_remember,
    choose_option,
    exact_option,
    fits,
    norm,
    propose,
    sensitive,
)
from sidelight.apply.posting import PASTED, clean_posting, keep
from sidelight.apply.profile import YES, Profile

log = logging.getLogger(__name__)

PACE_S = 0.4  # the pause after each field Sidelight fills in, so the user can follow (tests set it to 0)
KEEPALIVE_S = 15.0  # while the user answers: a command this often keeps the extension attached, and the guard on
WAIT_POLL_S = 0.2
MAX_RESCANS = 2  # looks for fields that appeared meanwhile
ASK, FIX, CONSENT, SUGGEST = "ask", "fix", "consent", "suggest"  # Question.mode
FILL, LEAVE, CONTINUE, STOP = "fill", "leave", "continue", "stop"  # Answer.action
ANOTHER, POSTING = "another", "posting"  # Answer.action for a suggestion: rewrite it; the job description, pasted
WORKING, GREEN, PURPLE, ORANGE = "working", "filled", "draft", "needed"  # how a field is outlined on the page
_HINTS = {
    "email": "That isn't an email address.",
    "number": "This box takes a single number.",
    "date": "This box takes a date, written as 2026-12-31.",
}


@dataclass
class Question:
    """What Sidelight asks the user about one field."""

    number: int  # the answer names it
    field_id: str
    label: str  # the question, as the page asks it
    kind: str  # the field's kind (text, select, radio, checkbox, …)
    mode: str = ASK  # ask: Sidelight has no value | fix: the field didn't take it | consent: a box to agree to |
    # suggest: a question about the job, with a suggested answer
    options: list[str] = field(default_factory=list)  # the page's own choices
    required: bool = False
    remember: bool = False  # "Remember for next time" is offered
    tried: str = ""  # fix: what Sidelight tried to put in; ask: what's in it, which the page says is wrong
    why: str = ""  # fix: why it didn't take; ask: why the last answer didn't fit; suggest: why there's no suggestion
    place: str = ""  # where it is in the form ("5 of 31")
    suggestion: str = ""  # suggest: the answer Sidelight suggests
    basis: str = ""  # suggest: what it's written from ("From the Workday posting and your CV.")
    can_rewrite: bool = False  # suggest: there's a model to write another version
    wants_posting: bool = False  # suggest: Sidelight didn't find the job description (the user may paste it)


@dataclass
class Answer:
    number: int  # the question's
    action: str  # fill: put ``value`` in | leave: skip it | continue: the user set it on the page | stop |
    # another: write another version of ``value`` | posting: ``value`` is the job's description, write it again
    value: str | list[str] = ""
    remember: bool = False


class _PageLost(Exception):
    """The page is gone: closed, somewhere else, or the user stopped Sidelight in the browser."""


def _flat(value: str | list[str]) -> str:
    return "; ".join(value) if isinstance(value, list) else str(value)


class LiveFill:
    """One live fill of ``form`` in ``page`` (see the module's description). The user is asked through ``ask``
    (called on this thread; it shows the question) and answers on ``answers``; ``learned`` gets each answer the user
    gave, to keep in their profile (:class:`~sidelight.apply.learning.Learned`), once it's in the page; ``cancel`` stops
    it before the next field (or question). ``write`` writes another answer to a question about the job, ``repair``
    another value for a field the page says is wrong (none: there's no model); ``has_resume``: the model got the text
    of the user's CV."""

    def __init__(
        self,
        page: PageSession,
        form: Form,
        proposals: list[Proposal],
        *,
        profile: Profile,
        answers: queue.Queue,
        ask: Callable[[Question], None],
        learned: Callable[[Learned], None] | None = None,
        progress: Callable[[str], None] | None = None,
        cancel: threading.Event | None = None,
        pace_s: float | None = None,
        write: Callable[[FormField, str, threading.Event], tuple[str, str]] | None = None,
        repair: Callable[[FormField, str, str, threading.Event], tuple[str, str]] | None = None,
        has_resume: bool = False,
    ) -> None:
        self.page = page
        self.form = form
        self.todo = [p for p in proposals if p.source != KEEP]
        self.profile = profile  # this run's own copy: answers learned meanwhile count for fields that show up later
        self.answers = answers
        self.ask = ask
        self.learned = learned or (lambda answer: None)
        self.progress = progress or (lambda text: None)
        self.cancel = cancel or threading.Event()
        self.pace_s = PACE_S if pace_s is None else pace_s
        self.write = write
        self.repair = repair
        self.has_resume = has_resume
        self.slots = entry_slots(form)
        self.taught: set[str] = set()  # the fields whose answer the user gave in the panel
        self.inferred: dict[str, str | list[str]] = {}  # where the user's school is, as the model said
        self.saved: set[str] = set()  # the fields filled with an answer the user saved before
        self.report = FillReport(form.url, form.title, live=True, paged=form.paged)
        self.filler = _Filler(page, self.cancel)
        self.companies = company_names(form.title, form.url)
        self.where: dict[str, Frame] = {}
        self.total = len(self.todo)
        self.count = 0  # fields worked on so far
        self.questions = 0
        self.pinged = 0.0
        self.handled: set[tuple[str, str]] = set()
        self.next_id = 1 + max((int(f.id[1:]) for f in form.fields if f.id[1:].isdigit()), default=0)

    # ---- the run -----------------------------------------------------------------------------------------------

    def run(self) -> FillReport:
        self.where = self.page.locate([f.id for f in self.form.fields])
        self._guard(True)
        with contextlib.suppress(CDPError):
            self.page.cdp.send("Page.bringToFront", session=self.page.session)  # the user watches it fill in
        with contextlib.suppress(CDPError):
            self.page.cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True}, session=self.page.session)
        try:
            self._pass(self.todo)
            for _ in range(MAX_RESCANS):
                if self.cancel.is_set():
                    break
                fresh = self._rescan()
                if not fresh:
                    break
                self._pass(fresh)
            self._fix_errors()
        except _PageLost as exc:
            self.report.problem = str(exc)
        finally:
            self._guard(False)
            with contextlib.suppress(CDPError):
                self.page.cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": False}, session=self.page.session)
        self.report.stopped = self.cancel.is_set() and not self.report.problem
        self._finish()
        log.info(
            "Filled an application live: %d filled, %d answered by the user, %d skipped, %d left",
            len(self.report.having(FILLED, DRAFTED, ATTACHED)), len(self.report.having(ANSWERED)),
            len(self.report.having(SKIPPED)), len(self.report.having(NEEDED, FAILED)),
        )
        return self.report

    def _pass(self, proposals: list[Proposal]) -> None:
        for proposal in proposals:
            f = proposal.field
            if self.cancel.is_set():
                self._result(f, NEEDED, detail="you stopped Sidelight before it got there")
                continue
            frame = self.where.get(f.id)
            if frame is None or not self._there(frame, f):
                log.info("A field went from the page before Sidelight got to it")  # one drawn anew is found again
                self.total -= 1
                continue
            self.count += 1
            self.handled.add(self._key(f))
            self._keep_alive()
            self.progress(f"Filling {self.count} of {self.total}: {f.shown_label[:60]}")
            try:
                self._one(frame, proposal)
            except CDPError as exc:
                self._check_page(exc)
                self._result(f, FAILED, detail=str(exc))
                self._show(frame, f.id, ORANGE)

    def _one(self, frame: Frame, proposal: Proposal) -> None:
        f = proposal.field
        self._show(frame, f.id, WORKING, scroll=True)
        if proposal.source == NEVER:
            if sensitive(f):
                self._result(f, NEEDED, detail=proposal.reason, private=True)
                self._show(frame, f.id, ORANGE)
            elif asks_consent(f):  # a box to agree to: the user's to answer, each time, never remembered
                self._ask(frame, f, mode=CONSENT, remember=False)
            else:  # a question about the user: theirs to answer (kept with their self-identification answers)
                self._ask(frame, f)
        elif about_the_job(f):
            self._suggest(frame, proposal)
        elif proposal.fillable:
            self._fill(frame, proposal)
        elif f.kind == FILE:  # a file Sidelight doesn't have: the user attaches one on the page
            self._fix(frame, f, "", proposal.reason or "Sidelight only attaches your CV and cover letter")
        else:
            self._ask(frame, f)

    def _fill(self, frame: Frame, proposal: Proposal) -> None:
        f = proposal.field
        ok, why = self._put(frame, f, proposal.value)
        if not ok:
            self._fix(frame, f, proposal.shown, why)
            return
        status = ATTACHED if proposal.source == FILE_SOURCE else DRAFTED if proposal.source == DRAFT else FILLED
        self._result(f, status, proposal.value)
        if proposal.source == SAVED:
            self.saved.add(f.id)
        self._show(frame, f.id, PURPLE if status == DRAFTED else GREEN)
        slot = self.slots.get(f.id)
        if slot is not None and slot.area == "education" and slot.attr in ("city", "region", "country", "location"):
            entries = self.profile.education
            if slot.index < len(entries) and not location_parts(entries[slot.index].location).get(slot.attr):
                self.inferred[f.id] = proposal.value  # kept once the user has seen it and left it as it is
        self._pause()

    def _ask(
        self, frame: Frame, f: FormField, *, mode: str = ASK, remember: bool | None = None, why: str = "", tried: str = ""
    ) -> None:
        """Ask the user for ``f``'s value (or, ``mode`` consent, whether they agree), and fill it in. ``why``: what to
        tell them first (what the page said about the value in it, ``tried``)."""
        offer = can_remember(f) if remember is None else remember
        while True:
            answer = self._wait(self._question(f, mode, remember=offer, why=why, tried=tried))
            if answer.action == STOP:
                self._result(f, NEEDED, detail="you stopped Sidelight there")
                self._show(frame, f.id, ORANGE)
                return
            if answer.action != FILL:
                self._result(f, SKIPPED, detail="you left it" if mode == CONSENT else "you skipped it")
                self._show(frame, f.id, ORANGE)
                return
            value = self._fitted(f, answer.value)
            if value is None:
                why = _HINTS.get(f.kind) or (
                    "That isn't one of its choices." if f.choice else "That doesn't fit this box."
                )
                continue
            ok, problem = self._put(frame, f, value)
            if not ok:
                self._fix(frame, f, _flat(value), problem, remember=offer)
                return
            result = self._result(f, ANSWERED, value)
            if answer.remember and offer:
                result.remembered = self._learn(f, value)
            self._show(frame, f.id, GREEN)
            self._pause()
            return

    def _suggest(self, frame: Frame, proposal: Proposal) -> None:
        """A question about the job: the user gets an answer to edit (written from the job posting, their CV and
        profile), can have another version written, or skip it. Never remembered: it's for this job."""
        f = proposal.field
        text = _flat(proposal.value) if proposal.fillable else ""
        why = "" if text else (
            "Sidelight didn't write a suggestion this time: click Another version, or write your own here."
            if self.write is not None else "Without a model, Sidelight can't suggest an answer: write yours here."
        )
        while True:
            answer = self._wait(self._question(f, SUGGEST, why=why, suggestion=text))
            if answer.action == STOP:
                self._result(f, NEEDED, detail="you stopped Sidelight there")
                self._show(frame, f.id, ORANGE)
                return
            if answer.action == LEAVE:
                self._result(f, SKIPPED, detail="you skipped it")
                self._show(frame, f.id, ORANGE)
                return
            if answer.action in (ANOTHER, POSTING):
                if answer.action == POSTING:
                    self._use_posting(_flat(answer.value))
                else:
                    text = _flat(answer.value)  # the answer as the user left it: the next one is different
                new, why = self._rewrite(f, text if answer.action == ANOTHER else "")
                text = new or text
                continue
            value = fits(f, _flat(answer.value))
            if value is None:
                text, why = "", "Write an answer first, or click Skip."
                continue
            ok, problem = self._put(frame, f, value)
            if not ok:
                self._fix(frame, f, value[:80], problem, remember=False)
                return
            self._result(f, ANSWERED, value)
            self._show(frame, f.id, GREEN)
            self._pause()
            return

    def _rewrite(self, f: FormField, previous: str) -> tuple[str, str]:
        """Another answer to a question about the job (or a first one, once the user gave the job's description)."""
        if self.write is None:
            return "", "Without a model, Sidelight can't write another version."
        self._guard(True)  # a model can take a while: the guard (and the extension) stay on meanwhile
        try:
            return self.write(f, previous, self.cancel)
        finally:
            self._guard(True)

    def _use_posting(self, text: str) -> None:
        """The job's description, as the user pasted it: for every question of this application from now on."""
        posting = clean_posting(text)
        if posting:
            self.form.posting, self.form.posting_from = posting, PASTED
            keep(self.form.url, posting, PASTED)

    def _basis(self) -> str:
        """What a suggested answer is written from, as the user reads it."""
        cv = "your CV" if self.has_resume else ""
        if self.form.posting:
            sources = (self.form.posting_from or "the job posting", cv)
            return "From " + " and ".join(part for part in sources if part) + "."
        return "Sidelight didn't find the job description, so this is from your " + (
            "CV and profile." if cv else "profile."
        )

    def _fix(self, frame: Frame, f: FormField, tried: str, why: str, *, remember: bool | None = None) -> None:
        """``f`` didn't take ``tried``: the user sets it on the page themselves, and Sidelight reads it back."""
        offer = can_remember(f) if remember is None else remember
        answer = self._wait(self._question(f, FIX, remember=offer, tried=tried, why=why))
        if answer.action == STOP:
            self._result(f, NEEDED, detail=f"Sidelight couldn't fill it in ({why})")
            self._show(frame, f.id, ORANGE)
            return
        if answer.action != CONTINUE:
            self._result(f, SKIPPED, detail=f"Sidelight couldn't fill it in ({why})")
            self._show(frame, f.id, ORANGE)
            return
        value = self._value(frame, f)
        if not _flat(value).strip():
            self._result(f, NEEDED, detail="it's still empty")
            self._show(frame, f.id, ORANGE)
            return
        result = self._result(f, ANSWERED, value)
        if answer.remember and offer:
            result.remembered = self._learn(f, value)
        self._show(frame, f.id, GREEN)

    # ---- asking ------------------------------------------------------------------------------------------------

    def _question(
        self, f: FormField, mode: str, *, remember: bool = False, tried: str = "", why: str = "", suggestion: str = ""
    ) -> Question:
        self.questions += 1
        question = Question(
            self.questions, f.id, f.shown_label, f.kind, mode, list(f.options), f.required, remember, tried, why,
            f"{self.count} of {self.total}",
        )
        if mode == SUGGEST:
            question.suggestion, question.basis = suggestion, self._basis()
            question.can_rewrite, question.wants_posting = self.write is not None, not self.form.posting
        return question

    def _wait(self, question: Question) -> Answer:
        """Ask ``question`` and wait for the user's answer (or Stop), keeping the page meanwhile."""
        self.ask(question)
        self.progress(f"Waiting for your answer ({question.place}): {question.label[:60]}")
        while True:
            if self.cancel.is_set():
                return Answer(question.number, STOP)
            try:
                answer = self.answers.get(timeout=WAIT_POLL_S)
            except queue.Empty:
                answer = None
            if isinstance(answer, Answer) and answer.number == question.number:
                return answer
            if time.monotonic() - self.pinged >= KEEPALIVE_S:
                self._guard(True)
                self._still_there()

    def _fitted(self, f: FormField, value: str | list[str]) -> str | list[str] | None:
        """The user's answer as ``f`` takes it (one of its choices, a number for a number box, …), or None."""
        if f.kind == FILE:
            return None
        if f.kind == "checkboxes":
            chosen = [exact_option(str(v), f.options) for v in (value if isinstance(value, list) else [value])]
            picked = [option for option in chosen if option]
            return picked if picked and len(picked) == len(chosen) else None
        text = _flat(value).strip()
        if not text:
            return None
        if f.kind == "checkbox":
            return YES if norm(text) in ("yes", "true", "tick it") else None
        if f.choice:
            if not f.options:
                return text
            option = exact_option(text, f.options) or choose_option(text, f.options)
            # A picker may have more choices than Sidelight read (a long list, a search): it's looked for there.
            return option or (text if f.kind == "combobox" else None)
        return fits(f, text)

    def _learn(self, f: FormField, value: str | list[str]) -> bool:
        """Keep the user's answer to ``f`` in their profile, where it belongs (when it may be kept at all)."""
        self.taught.add(f.id)
        learned = learning(f, value, self.form, self.profile, slots=self.slots)
        if learned is None:
            return False
        apply_learned(self.profile, learned)
        self.learned(learned)
        return True

    def _fix_errors(self) -> None:
        """The fields the page says something is wrong with (after Sidelight filled them in) get one more try, the
        model seeing what the page said; else the user is asked, with what the page said."""
        if self.cancel.is_set():
            return
        done = {r.field_id: r for r in self.report.results if r.status in (FILLED, DRAFTED, ANSWERED)}
        flagged: dict[str, str] = {}
        for frame in self.page.frames:
            ids = [field_id for field_id in done if self.where.get(field_id) is frame]
            if ids:
                try:
                    flagged.update(self.page.call(frame, "errors", ids) or {})
                except CDPError as exc:
                    self._check_page(exc)
        for field_id, said in flagged.items():
            f, frame = self.form.find(field_id), self.where[field_id]
            if f is None or self.cancel.is_set():
                continue
            why = f"The page says: {said}" if said else "The page says something is wrong with it."
            self.progress(f"Checking: {f.shown_label[:60]}")
            self._show(frame, field_id, WORKING, scroll=True)
            try:
                if self._repaired(frame, f, done[field_id], said):
                    continue
                if about_the_job(f):
                    self._suggest(frame, Proposal(f, done[field_id].value, DRAFT))
                elif asks_consent(f):
                    self._ask(frame, f, mode=CONSENT, why=why, remember=False)
                else:
                    self._ask(frame, f, why=why, tried=_flat(self._value(frame, f)))
            except CDPError as exc:
                self._check_page(exc)

    def _repaired(self, frame: Frame, f: FormField, result: FieldResult, said: str) -> bool:
        """Another value for a field the page says is wrong, from the model: whether the page takes it."""
        if self.repair is None or about_the_job(f):
            return False
        value, _problem = self.repair(f, _flat(self._value(frame, f)), said or "the page marks it as not valid", self.cancel)
        if not value or self.cancel.is_set():
            return False
        ok, _why = self._put(frame, f, value)
        try:
            still = f.id in (self.page.call(frame, "errors", [f.id]) or {})
        except CDPError as exc:
            self._check_page(exc)
            still = True
        if not ok or still:
            return False
        result.value, result.detail = value, f"another try, as the page asked ({said or 'not valid'})"
        self._show(frame, f.id, GREEN)
        return True

    def _keep_from_page(self, current: dict[str, str | list[str]]) -> set[str]:
        """What the user typed (or picked) on the page themselves meanwhile, in a field Sidelight left for them, or
        instead of a saved answer or the model's draft, and where their school is as the model said and they left
        it: kept in their profile, as an answer in the panel would be. (A value from their profile they change on
        the page is for this application only: their profile stays as it is.)"""
        results = {r.field_id: r for r in self.report.results}
        kept: set[str] = set()  # set by the user
        located: set[int] = set()  # the education entries whose place the model said
        for f in self.form.fields:
            now, result = current.get(f.id), results.get(f.id)
            if now is None or not _flat(now).strip() or f.id in self.taught:
                continue
            confirmed = f.id in self.inferred and _same_value(now, self.inferred[f.id], f.kind)
            if not confirmed:
                put = result is not None and (result.status == DRAFTED or f.id in self.saved or f.id in self.inferred)
                if result is not None and result.status in (FILLED, ATTACHED, ANSWERED) and not put:
                    continue
                if _same_value(now, result.value if put else f.value, f.kind):
                    continue  # as Sidelight put it, or as it was
            learned = learning(f, now, self.form, self.profile, slots=self.slots)
            if learned is None or not apply_learned(self.profile, learned):
                continue
            self.learned(learned)
            if confirmed:
                located.add(self.slots[f.id].index)
            else:
                self.report.kept.append(f.shown_label)
                kept.add(f.id)
        self.report.located = [f"{e.school}: {e.location}" for i, e in enumerate(self.profile.education) if i in located]
        return kept

    # ---- the page ----------------------------------------------------------------------------------------------

    def _put(self, frame: Frame, f: FormField, value: str | list[str]) -> tuple[bool, str]:
        """Fill ``value`` into ``f`` and read it back."""
        try:
            ok, why = self.filler.one(frame, Proposal(f, value, FILE_SOURCE if f.kind == FILE else PROFILE))
            if ok and f.kind != FILE and not _same_value(self._value(frame, f), value, f.kind):
                ok, why = False, "the page changed it back"
        except CDPError as exc:
            self._check_page(exc)
            ok, why = False, str(exc)
        return ok, "" if ok else (why or "the page didn't take it")

    def _value(self, frame: Frame, f: FormField) -> str | list[str]:
        found = (self.page.call(frame, "values", {f.id: f.kind}) or {}).get(f.id, "")
        return [str(v) for v in found] if isinstance(found, list) else str(found)

    def _there(self, frame: Frame, f: FormField) -> bool:
        try:
            return bool(self.page.call(frame, "has", [f.id]))
        except CDPError as exc:
            self._check_page(exc)
            return False

    def _show(self, frame: Frame, field_id: str, state: str, *, scroll: bool = False) -> None:
        with contextlib.suppress(CDPError):
            self.page.call(frame, "show", field_id, state, scroll)

    def _guard(self, on: bool) -> None:
        self.pinged = time.monotonic()
        for frame in self.page.frames:
            with contextlib.suppress(CDPError):
                self.page.call(frame, "guard", on, GUARD_MS)

    def _keep_alive(self) -> None:
        """Every so often: the guard is armed again, which also tells the extension Sidelight is still at work."""
        if time.monotonic() - self.pinged >= KEEPALIVE_S:
            self._guard(True)

    def _pause(self) -> None:
        if self.pace_s > 0:
            self.cancel.wait(self.pace_s)

    def _still_there(self) -> None:
        """The run ends when the page is gone (closed, or somewhere else)."""
        try:
            url = self.page.url()
        except CDPError as lost:
            raise _PageLost(f"Sidelight lost the page ({lost}).") from lost
        if not same_page(url, self.form.url):
            self.report.navigated = True
            raise _PageLost("The page went somewhere else, so Sidelight stopped there.")

    def _check_page(self, error: CDPError) -> None:
        """After a command failed: the run ends when the page is gone (closed, somewhere else, or the user stopped
        Sidelight in the browser); else only that field failed."""
        if str(error).startswith("You stopped"):
            raise _PageLost(str(error)) from error
        self._still_there()

    def _rescan(self) -> list[Proposal]:
        """Fields that appeared on the page meanwhile (and that weren't there to fill in before), with what Sidelight's
        rules and the user's saved answers put into them."""
        fresh: list[FormField] = []
        for frame in self.page.frames:
            try:
                data = self.page.call(frame, "extract", self.next_id, 0, True, True, timeout=EXTRACT_TIMEOUT_S)
            except CDPError as exc:
                self._check_page(exc)
                continue
            if not isinstance(data, dict):
                continue
            if isinstance(data.get("next"), int):
                self.next_id = max(self.next_id, data["next"])
            for item in data.get("fields") or []:
                f = FormField.from_page(item)
                if f is not None and self.form.find(f.id) is None:
                    self.where[f.id] = frame
                    fresh.append(f)
        if not fresh:
            return []
        self.form.fields.extend(fresh)
        proposals = propose(Form(self.form.url, self.form.title, "", fresh), self.profile)
        todo = [p for p in proposals if p.source != KEEP and self._key(p.field) not in self.handled]
        self.total += len(todo)
        return todo

    def _finish(self) -> None:
        """Every field read back once more (one changed back is orange after all, what the user typed there is kept);
        then the first required field left is shown."""
        current = _read(self.page, self.form, self.where) if not self.report.problem else {}
        kept = self._keep_from_page(current)
        for result in self.report.results:
            f = self.form.find(result.field_id)
            if result.field_id in kept:
                result.status, result.value, result.detail = ANSWERED, current[result.field_id], "you set it on the page"
                self._show(self.where[result.field_id], result.field_id, GREEN)
            elif result.status in (FILLED, DRAFTED, ANSWERED) and f is not None and result.field_id in current:
                if not _same_value(current[result.field_id], result.value, f.kind):
                    result.status, result.detail = FAILED, "the page changed it back"
                    self._show(self.where[result.field_id], result.field_id, ORANGE)
        if self.report.problem:
            return
        left = [r for r in self.report.results if r.required and r.status in (NEEDED, SKIPPED, FAILED)]
        if left and left[0].field_id in self.where:
            self._show(self.where[left[0].field_id], left[0].field_id, ORANGE, scroll=True)
        with contextlib.suppress(CDPError):
            self.report.navigated = self.report.navigated or not same_page(self.page.url(), self.form.url)

    # ---- the report --------------------------------------------------------------------------------------------

    def _result(
        self, f: FormField, status: str, value: str | list[str] = "", *, detail: str = "", private: bool = False
    ) -> FieldResult:
        result = FieldResult(f.id, f.shown_label, status, value, detail, f.required, private)
        self.report.results = [r for r in self.report.results if r.field_id != f.id]  # asked again: the last word
        self.report.results.append(result)
        return result

    @staticmethod
    def _key(f: FormField) -> tuple[str, str]:
        return normalize_question(f.shown_label), f.kind
