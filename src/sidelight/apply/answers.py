"""Answers Sidelight learns: what the user filled in themselves on an application, remembered (with their OK) so
the same question gets the same answer next time.

A question matches a saved one when they read the same once case, punctuation, asterisks and "(optional)" /
"required" are left out; or, conservatively, when nearly all of their words that carry meaning are the same, taken
as their stems and with the words applications use for the same thing counted as one ("open to relocation" is
"willing to relocate"). A question about one company ("Have you worked for Acme?", "… for us?") is answered for that
company only: its answer is kept with the company's name, and reused only for the same company.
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
    "your yours we our me my i this that these those it its please if any ever so what which how when where who "
    "would will can could should may might".split()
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
_TENANT_HOSTS = ("myworkdayjobs", "oraclecloud")  # the employer is the address's first label: acme.wd5.myworkdayjobs.com
_NOT_A_COMPANY = frozenset(
    "www jobs job careers career apply boards board job-boards greenhouse lever ashbyhq workable smartrecruiters "
    "recruitee myworkdayjobs workday oraclecloud oracle fa ocs localhost com org net io co".split()
)
# Words applications use for the same thing, as one (by how they start); "" leaves a word out.
_SAME_WORDS = (
    (("authori", "eligib", "permitted", "legally"), "authorize"),
    (("sponsor", "visa"), "sponsor"),
    (("relocat",), "relocate"),
    (("willing", "open", "comfortabl", "prepared", "happy"), "willing"),
    (("requir", "need"), "need"),
    (("salar", "compensation", "pay", "remunerat"), "pay"),
    (("expect", "desire", "desired"), "expect"),
    (("start", "begin", "commenc"), "start"),
    (("previous", "prior", "former", "ever", "before", "past", "currently", "presently", "now"), ""),
    (("company", "employer", "organi", "firm"), "company"),
    (("employ", "work", "job"), "work"),
    (("hear", "learn", "discover", "source"), "hear"),
    (("year", "yrs"), "year"),
)
_SUFFIXES = ("ations", "ation", "ings", "ing", "ions", "ion", "ies", "ied", "ed", "es", "s", "e")
# "Have you worked for Acme?", "… applied to Acme …", "Do you know anyone at Acme?", "… an employee of Acme …": the
# company named after it (in capitals), or "us"/"here". Not "work in Canada" (a place) or "working with Python" (a
# skill).
_COMPANY_VERBS = (
    r"(?i:(?:work(?:s|ed|ing)?|been employed|employed|interned|intern(?:ing)?|contract(?:ed|ing)?|consult(?:ed|ing)?)"
    r" (?:for|at)"
    r"|(?:been employed|employed) (?:by|with)"
    r"|(?:applied|apply|applying|interviewed|interviewing) (?:to|at|with|for)"
    r"|know (?:anyone|someone|somebody)(?: (?:who )?(?:works?|working))? (?:at|for)"
    r"|(?:relatives?|family members?|friends?) (?:at|who works? (?:at|for)|working (?:at|for)|employed (?:at|by))"
    r"|(?:an? |current |former |previous )?employees? of|subsidiar(?:y|ies) of)"
)
_COMPANY_NAMED = re.compile(_COMPANY_VERBS + r" (?P<company>[A-Z0-9][\w&.'’-]*(?: (?:[A-Z0-9&][\w&.'’-]*|of|and|de))*)")
_COMPANY_US = re.compile(
    r"(?i:\b(?:work(?:s|ed|ing)?|been employed|employed|interned|applied|interviewed|employees?)"
    r"(?: (?:for|at|with|by|to|of))? (?:us|here|(?:the|this|our) (?:company|organi[sz]ation|employer|firm))\b)"
)
_NOT_NAMES = frozenset("a an the any us our this that its their your my i".split())


def normalize_question(text: str) -> str:
    """``text`` lowercased, without punctuation, asterisks, "(optional)" or "required", and extra spaces."""
    lowered = _OPTIONAL.sub(" ", text.casefold().replace("’", "'"))
    return " ".join(re.sub(r"[\W_]+", " ", lowered).split())


def _canonical(word: str) -> str:
    for starts, same in _SAME_WORDS:
        if word.startswith(starts):
            return same
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def content_words(text: str) -> set[str]:
    """The words of a question that carry meaning, as their stems, with the words for the same thing as one."""
    words = (_canonical(word) for word in normalize_question(text).split() if word not in STOPWORDS)
    return {word for word in words if word}


def similarity(a: str, b: str) -> float:
    """How much two questions have in common: the Jaccard index of their meaningful words (0 when either has fewer
    than two, so short labels only ever match exactly)."""
    words_a, words_b = content_words(a), content_words(b)
    if len(words_a) < MIN_FUZZY_WORDS or len(words_b) < MIN_FUZZY_WORDS:
        return 0.0
    return len(words_a & words_b) / len(words_a | words_b)


def find_saved(
    question: str, answers: list[SavedAnswer], *, reference: bool = False, company: str = ""
) -> SavedAnswer | None:
    """The saved answer to ``question``: the one whose question reads the same, else the most similar one at or above
    :data:`FUZZY`. Answers kept for reference only count when ``reference`` is set. ``company``: the company the
    question is about ("" for none): only an answer about that same company counts (and none about a company
    counts for a question about none)."""
    key = normalize_question(question)
    if not key:
        return None
    usable = [
        a for a in answers if a.answer.strip() and (reference or not a.reference_only) and a.company == company
    ]
    exact = next((a for a in usable if normalize_question(a.question) == key), None)
    if exact is not None:
        return exact
    scored = [(similarity(question, a.question), index) for index, a in enumerate(usable)]
    best = max(scored, default=(0.0, -1))
    return usable[best[1]] if best[0] >= FUZZY else None


def _saved_for(answers: list[SavedAnswer], question: str, company: str = "") -> SavedAnswer | None:
    key = normalize_question(question)
    if not key:
        return None
    return next((a for a in answers if normalize_question(a.question) == key and a.company == company), None)


def new_answers(profile: Profile, answers: list[SavedAnswer]) -> list[SavedAnswer]:
    """Those of ``answers`` that would change the profile: a question it has no answer to, or another answer."""
    fresh = []
    for answer in answers:
        existing = _saved_for(profile.saved_answers, answer.question, answer.company)
        if existing is None or existing.answer.strip() != answer.answer.strip() or existing.kind != answer.kind:
            fresh.append(answer)
    return fresh


def merge_saved_answers(
    profile: Profile, answers: list[SavedAnswer], *, into: list[SavedAnswer] | None = None
) -> tuple[int, int]:
    """Add ``answers`` to the profile's saved answers (or to ``into``): one per question (by its normalized form)
    and company, an answer that changed replacing the old one. Returns (added, updated)."""
    saved = profile.saved_answers if into is None else into
    added = updated = 0
    today = date.today().isoformat()
    for answer in answers:
        if not normalize_question(answer.question) or not answer.answer.strip():
            continue
        existing = _saved_for(saved, answer.question, answer.company)
        if existing is None:
            saved.append(SavedAnswer(answer.question.strip(), answer.answer.strip(), answer.kind, answer.updated or today,
                                     answer.company))
            added += 1
        elif existing.answer.strip() != answer.answer.strip() or existing.kind != answer.kind:
            existing.question = answer.question.strip()
            existing.answer, existing.kind, existing.updated = answer.answer.strip(), answer.kind, answer.updated or today
            updated += 1
    return added, updated


def company_in_question(question: str) -> str:
    """The company a question names as the one it's about ("Have you worked for Workday?": "workday"), or ""."""
    for found in _COMPANY_NAMED.finditer(" ".join(question.split())):
        words = found.group("company").rstrip(".'’-").split()
        while words and words[-1].casefold() in ("of", "and", "de"):
            words.pop()
        name = normalize_question(" ".join(words))
        if name and name not in _NOT_NAMES:
            return name
    return ""


def about_a_company(question: str) -> bool:
    """Whether a question asks about the user and one company (worked for it, applied to it, know someone there):
    its answer holds for that company only."""
    text = " ".join(question.split())
    return bool(company_in_question(text) or _COMPANY_US.search(text))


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
        elif any(tenant in labels for tenant in _TENANT_HOSTS):
            names.append(labels[0])
        elif len(labels) >= 2:
            names.append(labels[-3] if len(labels) >= 3 and labels[-2] in ("co", "com", "org", "ac") else labels[-2])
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
