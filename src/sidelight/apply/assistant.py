"""Apply in the app: reading the application, asking the model about what the profile doesn't settle, filling the
page in (all at once after a review, or live: one field at a time, asking the user as it goes) and learning the
user's own answers. Each step runs on a worker thread; its result comes back on the GUI thread as a signal.

Autofill works in the tab the user is looking at in their own browser when Sidelight's extension is connected
(:class:`~sidelight.apply.browser.ExtensionBrowser`), else in the application browser; it never opens a window by
itself.
"""

from __future__ import annotations

import contextlib
import copy
import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, Qt, Signal

from sidelight.apply.bridge import AUTOFILL, BridgeServer
from sidelight.apply.browser import (
    ApplicationBrowser,
    BrowserError,
    BrowserNotRunning,
    ExtensionBrowser,
    NoApplicationPage,
    PageChanged,
)
from sidelight.apply.cdp import CDPError
from sidelight.apply.documents import document_text
from sidelight.apply.fill_page import FillReport
from sidelight.apply.form import Form, FormField
from sidelight.apply.learning import Learned, remembered
from sidelight.apply.live import Answer
from sidelight.apply.mapping import (
    MAX_LETTER,
    Proposal,
    apply_messages,
    baseline_after,
    baseline_for,
    merge,
    model_fields,
    model_hints,
    parse_answer,
    propose,
    suggest_messages,
)
from sidelight.apply.profile import Profile
from sidelight.chat.streamer import describe_error
from sidelight.llm.base import ChatProvider
from sidelight.ui.async_call import run_async

log = logging.getLogger(__name__)


@dataclass
class Review:
    """What Sidelight would put into each field of an application, for the user to check before it fills it in."""

    form: Form
    proposals: list[Proposal]
    note: str = ""  # e.g. why the model couldn't help
    model_label: str = ""  # who wrote the drafts ("" when no model was asked)
    where: str = ApplicationBrowser.label  # where the application is: "your Chrome tab", "the application browser"
    browser: ApplicationBrowser | None = field(default=None, repr=False, compare=False)  # what read it, and fills it
    resume: str = field(default="", repr=False)  # the text of the user's CV, as the model got it
    # Writes another answer to a question about the job (the field, the earlier answer, a stop): (text, problem).
    writer: Callable[[FormField, str, threading.Event], tuple[str, str]] | None = field(
        default=None, repr=False, compare=False
    )
    # Another value for a field the page says is wrong (the field, its value, what the page said, a stop).
    repairer: Callable[[FormField, str, str, threading.Event], tuple[str, str]] | None = field(
        default=None, repr=False, compare=False
    )


def plain_error(error: BaseException, where: str = ApplicationBrowser.label) -> str:
    if isinstance(error, BrowserError):
        return str(error)
    if isinstance(error, CDPError):
        place = "your browser" if where.startswith("your ") else where
        text = str(error)
        return text if text.startswith("You stopped") else f"Sidelight lost touch with {place} ({text}). Try again."
    return describe_error(error)


class ApplyAssistant(QObject):
    progress = Signal(str)
    proposed = Signal(object)  # Review
    filled = Signal(object)  # FillReport
    asked = Signal(object)  # filling in live: a Question for the user (answer it with answer())
    learned = Signal(object)  # filling in live: something the user told Sidelight, to keep in their profile (Learned)
    recalled = Signal(object)  # list[Learned]: what the user filled in themselves
    failed = Signal(str, bool)  # what went wrong, and whether there's no browser to work in (or an empty application browser)
    browser_opened = Signal(str)  # "" when it opened (or came forward), else what went wrong
    extension_changed = Signal()  # Sidelight's extension connected, or went away
    autofill_requested = Signal()  # the extension's button in the browser was clicked

    _progress = Signal(int, str)
    _asked = Signal(int, object)
    _learned = Signal(object)
    _bridge_note = Signal(str)

    def __init__(
        self,
        browser: ApplicationBrowser | None = None,
        parent: QObject | None = None,
        *,
        bridge: BridgeServer | None = None,
    ) -> None:
        super().__init__(parent)
        self.browser = browser or ApplicationBrowser()
        self.bridge = bridge  # where Sidelight's extension connects; None: only the application browser
        self.review: Review | None = None  # the last application read
        self.report: FillReport | None = None  # how filling it in went
        self._generation = 0
        self._busy = ""
        self._cancel = threading.Event()
        self._answers: queue.Queue | None = None  # where the user's answers go while filling in live
        self._progress.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)
        self._asked.connect(self._on_asked, Qt.ConnectionType.QueuedConnection)
        self._learned.connect(self.learned, Qt.ConnectionType.QueuedConnection)
        self._bridge_note.connect(self._on_bridge_note, Qt.ConnectionType.QueuedConnection)
        if bridge is not None:
            bridge.listener = self._bridge_note.emit  # called on the bridge's threads

    def _on_bridge_note(self, what: str) -> None:
        if what == AUTOFILL:
            self.autofill_requested.emit()
        else:
            self.extension_changed.emit()

    def source(self) -> ApplicationBrowser:
        """Where Autofill works: the tab the user is looking at in their own browser when Sidelight's extension is
        connected (the browser they were in last, when there are several), else the application browser."""
        link = self.bridge.best() if self.bridge is not None else None
        return ExtensionBrowser(link) if link is not None else self.browser

    @property
    def busy(self) -> bool:
        return bool(self._busy)

    def cancel(self) -> None:
        """Stop what's going on (a fill stops before its next field); its result is dropped."""
        self._cancel.set()
        self._generation += 1
        self._busy = ""
        self._answers = None

    def stop(self) -> None:
        """Stop filling in before the next field (or the question waiting for the user); how far it got still comes
        through :attr:`filled`."""
        self._cancel.set()

    def _begin(self, what: str) -> tuple[int, threading.Event]:
        self._generation += 1
        self._cancel = threading.Event()
        self._busy = what
        return self._generation, self._cancel

    def _reporter(self, generation: int) -> Callable[[str], None]:
        return lambda text: self._progress.emit(generation, text)

    def _on_progress(self, generation: int, text: str) -> None:
        if generation == self._generation and self._busy:
            self.progress.emit(text)

    def _on_asked(self, generation: int, question: object) -> None:
        if generation == self._generation and self._busy:
            self.asked.emit(question)

    def _done(
        self,
        generation: int,
        emit: Callable[[object], None],
        result: object,
        error: BaseException | None,
        where: str = ApplicationBrowser.label,
    ) -> None:
        if generation != self._generation:
            return  # cancelled, or a newer one started
        self._busy = ""
        if error is not None:
            if not isinstance(error, BrowserError):
                log.warning("Apply failed: %s", error.__class__.__name__)
            # An application browser with no page in it (left open, say) is no place to work either: the user may
            # well have the application open in their own browser, so Autofill asks where, as with no browser at all.
            nowhere = isinstance(error, BrowserNotRunning) or (
                isinstance(error, NoApplicationPage) and where == ApplicationBrowser.label
            )
            self.failed.emit(plain_error(error, where), nowhere)
            return
        emit(result)

    # ---- read the application and propose a value for each field -----------------------------------------------

    def start(
        self,
        profile: Profile,
        *,
        provider_factory: Callable[[], ChatProvider] | None = None,
        model: str = "",
        model_label: str = "the model",
        model_problem: str = "",
    ) -> bool:
        if self._busy:
            return False
        generation, cancel = self._begin("reading")
        profile = copy.deepcopy(profile)
        report = self._reporter(generation)
        browser = self.source()

        def work() -> Review:
            form = browser.read_form(cancel=cancel, progress=report)
            proposals = propose(form, profile)
            note, asked = model_problem, ""
            pending, hints = model_fields(proposals), model_hints(proposals)
            resume = document_text(profile.documents.cv_path) if provider_factory is not None else ""
            letter = document_text(profile.documents.cover_letter_path, MAX_LETTER) if provider_factory is not None else ""
            if pending and provider_factory is not None and not cancel.is_set():
                report(f"Asking {model_label} about {len(pending)} question(s)…")
                try:
                    messages = apply_messages(form, pending, profile, resume=resume, letter=letter, hints=hints)
                    reply = self._chat(provider_factory, model, messages, cancel)
                    answers = parse_answer(reply, pending, profile, hints=hints)
                except Exception as exc:  # noqa: BLE001 - the rules' proposals still stand
                    log.info("The model couldn't help with the application: %s", exc.__class__.__name__)
                    note = f"Couldn't ask {model_label} ({describe_error(exc)}), so only what your profile settles is filled in."
                else:
                    asked = model_label
                    if answers is None:
                        note = f"{model_label}'s answer couldn't be read, so only what your profile settles is filled in."
                    else:
                        proposals = merge(proposals, answers)
            writer = repairer = None
            if provider_factory is not None:
                writer = self._writer(provider_factory, model, model_label, form, profile, resume, letter)
                repairer = self._repairer(provider_factory, model, model_label, form, profile, resume, letter, hints)
            return Review(form, proposals, note, asked, browser.label, browser, resume, writer, repairer)

        def done(result: object, error: BaseException | None) -> None:
            if generation == self._generation and isinstance(result, Review):
                self.review, self.report = result, None
            self._done(generation, self.proposed.emit, result, error, browser.label)

        run_async(work, done, self)
        return True

    @staticmethod
    def _chat(provider_factory: Callable[[], ChatProvider], model: str, messages: list, cancel: threading.Event) -> str:
        provider = provider_factory()
        if hasattr(provider, "channel"):
            provider.channel = "apply"  # keep the chat's Copilot session intact
        try:
            return "".join(provider.stream_chat(messages, model, cancel))
        finally:
            with contextlib.suppress(Exception):
                provider.close()

    @classmethod
    def _writer(
        cls,
        provider_factory: Callable[[], ChatProvider],
        model: str,
        model_label: str,
        form: Form,
        profile: Profile,
        resume: str,
        letter: str,
    ) -> Callable[[FormField, str, threading.Event], tuple[str, str]]:
        """Writes one new answer to a question about the job (on the worker that fills the page in), from the job
        posting as ``form`` has it then (the user may have pasted it meanwhile), the CV and the profile."""

        def write(f: FormField, previous: str, cancel: threading.Event) -> tuple[str, str]:
            messages = suggest_messages(form, f, profile, resume=resume, letter=letter, previous=previous)
            try:
                found = parse_answer(cls._chat(provider_factory, model, messages, cancel), [f], profile)
            except Exception as exc:  # noqa: BLE001 - the user still has the earlier answer, or writes their own
                log.info("The model couldn't write another answer: %s", exc.__class__.__name__)
                return "", f"Couldn't ask {model_label} ({describe_error(exc)})."
            proposal = (found or {}).get(f.id)
            if proposal is None or not proposal.fillable:
                return "", f"{model_label} didn't write one this time."
            return str(proposal.value), ""

        return write

    @classmethod
    def _repairer(
        cls,
        provider_factory: Callable[[], ChatProvider],
        model: str,
        model_label: str,
        form: Form,
        profile: Profile,
        resume: str,
        letter: str,
        hints: dict[str, dict[str, str]],
    ) -> Callable[[FormField, str, str, threading.Event], tuple[str, str]]:
        """Asks the model for another value for a field the page says is wrong, showing it what the page said."""

        def repair(f: FormField, value: str, said: str, cancel: threading.Event) -> tuple[str, str]:
            hint = {**hints.get(f.id, {}), "error": said[:300]}
            if value:
                hint["guess"] = value[:300]
            fixing = {f.id: hint}
            messages = apply_messages(form, [f], profile, resume=resume, letter=letter, hints=fixing)
            try:
                found = parse_answer(cls._chat(provider_factory, model, messages, cancel), [f], profile, hints=fixing)
            except Exception as exc:  # noqa: BLE001 - the user is asked instead
                log.info("The model couldn't fix a field: %s", exc.__class__.__name__)
                return "", f"Couldn't ask {model_label} ({describe_error(exc)})."
            proposal = (found or {}).get(f.id)
            if proposal is None or not proposal.fillable or proposal.value == value:
                return "", f"{model_label} didn't find another value."
            return proposal.value if isinstance(proposal.value, str) else "; ".join(proposal.value), ""

        return repair

    # ---- fill it in ----------------------------------------------------------------------------------------------

    def fill(self, review: Review, selected: list[str]) -> bool:
        """Fill in the fields ``selected`` (their ids) of ``review`` that have a value."""
        if self._busy:
            return False
        generation, cancel = self._begin("filling")
        chosen = [p for p in review.proposals if p.field.id in set(selected) and p.fillable]
        report = self._reporter(generation)
        browser = review.browser or self.browser  # the page it was read from, wherever Autofill works now

        def done(result: object, error: BaseException | None) -> None:
            if generation == self._generation and isinstance(result, FillReport):
                self.review, self.report = review, result
            self._done(generation, self.filled.emit, result, error, review.where)

        run_async(lambda: browser.fill(review.form, chosen, cancel=cancel, progress=report), done, self)
        return True

    def fill_live(self, review: Review, profile: Profile) -> bool:
        """Fill in ``review``'s application live: one field at a time, in front of the user (see
        :mod:`sidelight.apply.live`). Its questions come through :attr:`asked` (answer them with :meth:`answer`),
        the answers to remember through :attr:`learned`, and how it went through :attr:`filled`."""
        if self._busy:
            return False
        generation, cancel = self._begin("filling")
        answers: queue.Queue = queue.Queue()
        self._answers = answers
        report = self._reporter(generation)
        browser = review.browser or self.browser  # the page it was read from, wherever Autofill works now
        profile = copy.deepcopy(profile)

        def work() -> FillReport:
            return browser.fill_live(
                review.form, review.proposals, profile=profile, answers=answers, cancel=cancel, progress=report,
                ask=lambda question: self._asked.emit(generation, question), learned=self._learned.emit,
                write=review.writer, repair=review.repairer, has_resume=bool(review.resume),
            )

        def done(result: object, error: BaseException | None) -> None:
            if generation == self._generation:
                self._answers = None
                if isinstance(result, FillReport):
                    self.review, self.report = review, result
            self._done(generation, self.filled.emit, result, error, review.where)

        run_async(work, done, self)
        return True

    def answer(self, answer: Answer) -> None:
        """The user's answer to the question :attr:`asked` last."""
        if self._answers is not None:
            self._answers.put(answer)

    # ---- learn the user's own answers ----------------------------------------------------------------------------

    def recall(self, profile: Profile) -> bool:
        """Read what the user filled in themselves on the application (after the last fill, or on the page they're
        looking at): the answers worth remembering come back through :attr:`recalled`."""
        if self._busy:
            return False
        generation, _cancel = self._begin("recalling")
        review, report = self.review, self.report
        profile = copy.deepcopy(profile)
        browser = self.source()
        where = browser.label

        def work() -> list[Learned]:
            if review is not None:
                try:
                    current = (review.browser or self.browser).read_values(review.form, [f.id for f in review.form.fields])
                except (PageChanged, BrowserNotRunning):
                    current = {}
                if current:
                    filled = report.filled_values() if report is not None else {}
                    return remembered(review.form, current, baseline_after(review.form, filled), profile)
            form = browser.read_form(read_options=False)
            return remembered(form, {f.id: f.value for f in form.fields}, baseline_for(form, profile), profile)

        run_async(work, lambda result, error: self._done(generation, self.recalled.emit, result, error, where), self)
        return True

    # ---- the application browser ---------------------------------------------------------------------------------

    def open_browser(self, url: str = "") -> None:
        def done(_result: object, error: BaseException | None) -> None:
            self.browser_opened.emit("" if error is None else plain_error(error))

        run_async(lambda: self.browser.open(url), done, self)
