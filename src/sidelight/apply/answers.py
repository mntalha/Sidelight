"""Answers Sidelight learns: what the user filled in themselves on an application, remembered (with their OK) so
the same question gets the same answer next time.

A question matches a saved one when they read the same once case, punctuation, asterisks and "(optional)" /
"required" are left out; or, conservatively, when nearly all of their words that carry meaning are the same.
Answers to questions about the job itself (why this company or role, a cover letter: :func:`job_specific`) are
never kept: they're written for that application. Other free text written for one company, or anything long, is kept
for reference only: the model may draw on it for a draft, Sidelight never fills it in as it is.
"""

from __future__ import annotations

import re
from datetime import date
from urllib.parse import urlparse

from sidelight.apply.profile import REFERENCE, Profile, SavedAnswer

FUZZY = 0.85  # the share of meaningful words two questions must have in common (Jaccard) to count as the same
MIN_FUZZY_WORDS = 2
LONG_ANSWER = 300  # longer free text is kept for reference only
STOPWORDS = frozenset(  # not "us": it's also the United States
    "a an the to of and or in on at for with by from as is are was were be been being do does did have has had you "
    "your yours we our me my i this that these those it its please if any ever so".split()
)
_OPTIONAL = re.compile(r"\((?:optional|required)\)|\b(?:optional|required)\b")
_JOB_SPECIFIC = re.compile(
    r"^why (us|here|this (company|team|role|position|job|opportunity))$"
    r"|\bwhy (do|would) you (want|like|wish) to (work|join|be|apply)\b"
    r"|\bwhy (are you|you re|you are) (interested|applying|excited|passionate|drawn|a (good|great|strong) fit)\b"
    r"|\bwhat (excites|interests|attracts|draws|motivates|appeals to) you\b"
    r"|\bwhy do you want (this|the|our) (job|role|position)\b"
    r"|\bwhy (this|our) (company|team|role|position|job|opportunity)\b"
    r"|\binterest(ed)? in (this|the|our) (role|position|job|company|team|opportunity)\b"
    r"|\bwhy should we (hire|choose|select)\b|\b(good|great|strong|right) fit (for|with)\b"
    r"|\bcover letter\b|\bmotivation(al)?( letter| statement)?\b"
)
_ATS_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com", "recruitee.com")
_NOT_A_COMPANY = frozenset(
    "www jobs job careers career apply boards board job-boards greenhouse lever ashbyhq workable smartrecruiters "
    "recruitee myworkdayjobs workday localhost com org net io co".split()
)


def normalize_question(text: str) -> str:
    """``text`` lowercased, without punctuation, asterisks, "(optional)" or "required", and extra spaces."""
    lowered = _OPTIONAL.sub(" ", text.casefold().replace("’", "'"))
    return " ".join(re.sub(r"[\W_]+", " ", lowered).split())


def content_words(text: str) -> set[str]:
    return {word for word in normalize_question(text).split() if word not in STOPWORDS}


def similarity(a: str, b: str) -> float:
    """How much two questions have in common: the Jaccard index of their meaningful words (0 when either has fewer
    than two, so short labels only ever match exactly)."""
    words_a, words_b = content_words(a), content_words(b)
    if len(words_a) < MIN_FUZZY_WORDS or len(words_b) < MIN_FUZZY_WORDS:
        return 0.0
    return len(words_a & words_b) / len(words_a | words_b)


def find_saved(question: str, answers: list[SavedAnswer], *, reference: bool = False) -> SavedAnswer | None:
    """The saved answer to ``question``: the one whose question reads the same, else the most similar one at or above
    :data:`FUZZY`. Answers kept for reference only count when ``reference`` is set."""
    key = normalize_question(question)
    if not key:
        return None
    usable = [a for a in answers if a.answer.strip() and (reference or not a.reference_only)]
    exact = next((a for a in usable if normalize_question(a.question) == key), None)
    if exact is not None:
        return exact
    scored = [(similarity(question, a.question), index) for index, a in enumerate(usable)]
    best = max(scored, default=(0.0, -1))
    return usable[best[1]] if best[0] >= FUZZY else None


def _saved_for(profile: Profile, question: str) -> SavedAnswer | None:
    key = normalize_question(question)
    return next((a for a in profile.saved_answers if normalize_question(a.question) == key), None) if key else None


def new_answers(profile: Profile, answers: list[SavedAnswer]) -> list[SavedAnswer]:
    """Those of ``answers`` that would change the profile: a question it has no answer to, or another answer."""
    fresh = []
    for answer in answers:
        existing = _saved_for(profile, answer.question)
        if existing is None or existing.answer.strip() != answer.answer.strip() or existing.kind != answer.kind:
            fresh.append(answer)
    return fresh


def merge_saved_answers(profile: Profile, answers: list[SavedAnswer]) -> tuple[int, int]:
    """Add ``answers`` to the profile's saved answers: one per question (by its normalized form), an answer that
    changed replacing the old one. Returns (added, updated)."""
    added = updated = 0
    today = date.today().isoformat()
    for answer in answers:
        if not normalize_question(answer.question) or not answer.answer.strip():
            continue
        existing = _saved_for(profile, answer.question)
        if existing is None:
            profile.saved_answers.append(SavedAnswer(answer.question.strip(), answer.answer.strip(), answer.kind, answer.updated or today))
            added += 1
        elif existing.answer.strip() != answer.answer.strip() or existing.kind != answer.kind:
            existing.question = answer.question.strip()
            existing.answer, existing.kind, existing.updated = answer.answer.strip(), answer.kind, answer.updated or today
            updated += 1
    return added, updated


def company_names(title: str, url: str) -> list[str]:
    """Who the application is with, as far as the page's title and address tell."""
    names: list[str] = []
    found = re.search(r"\bat\s+([^|–—:]+?)\s*(?:[|–—:-]|$)", title)
    if found:
        names.append(found.group(1))
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if host and not re.fullmatch(r"[\d.]+|\[?[0-9a-f:]+\]?", host):
        labels = host.split(".")
        if any(host.endswith(ats) for ats in _ATS_HOSTS):
            segment = next((s for s in parsed.path.split("/") if s), "")
            if segment:
                names.append(segment)
        elif len(labels) >= 2:
            names.append(labels[-3] if len(labels) >= 3 and labels[-2] in ("co", "com", "org", "ac") else labels[-2])
        if "myworkdayjobs" in host:
            names.append(labels[0])
    cleaned = []
    for name in names:
        name = normalize_question(name.replace("-", " "))
        if len(name) >= 3 and name not in _NOT_A_COMPANY and name not in cleaned:
            cleaned.append(name)
    return cleaned


def job_specific(question: str) -> bool:
    """Whether a question asks about the job itself: why this company or role, what interests the user in it, why
    they're a good fit, a cover letter or motivation. Its answer is written for that one application."""
    q = normalize_question(question)
    return bool(_JOB_SPECIFIC.search(q) or re.fullmatch(r"why \w+( \w+){0,2}", q))


def company_specific(question: str, answer: str, companies: list[str]) -> bool:
    """Whether an answer was written for one company: the question is about the job (:func:`job_specific`), or the
    question or the answer (in its words, not in an email address or link) names the company."""
    if job_specific(question):
        return True
    q = normalize_question(question)
    words = [word for word in answer.split() if "@" not in word and "://" not in word and not word.casefold().startswith("www.")]
    a = normalize_question(" ".join(words)) if len(words) >= 3 else ""
    for name in companies:
        squashed = name.replace(" ", "")
        for text in (q, a):
            if text and (re.search(rf"\b{re.escape(name)}\b", text) or (len(squashed) >= 4 and squashed in text.replace(" ", ""))):
                return True
    return False


def answer_kind(kind: str, question: str, answer: str, companies: list[str], *, free_text: bool) -> str:
    """What an answer is saved as: its field's kind, or "reference" for free text written for one company."""
    if free_text and (len(answer) > LONG_ANSWER or company_specific(question, answer, companies)):
        return REFERENCE
    return kind
