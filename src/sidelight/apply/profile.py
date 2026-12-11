"""The applicant profile: what Apply fills into job applications, kept in ``profile.json`` in Sidelight's settings
folder (next to settings.json).

It holds what application forms ask for and nothing more sensitive: there are no fields for passwords, social
security or insurance numbers, dates of birth or bank details, so Sidelight can never fill those in. Loading is
tolerant: unknown keys are ignored, and anything missing or malformed takes its default.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

from sidelight.config import app_home
from sidelight.redact import redact

log = logging.getLogger(__name__)

PROFILE_VERSION = 1
PROFILE_FILE = "profile.json"
DECLINE = "Decline to self-identify"
YES, NO = "Yes", "No"
MAX_TEXT = 20000  # the longest a saved text can be (the summary, an answer)
MAX_FACT_ANSWER = 1500  # what the model gets of one saved answer


def profile_path() -> Path:
    return app_home() / PROFILE_FILE


@dataclass
class Links:
    linkedin: str = ""
    github: str = ""
    website: str = ""
    scholar: str = ""  # Google Scholar


@dataclass
class WorkAuthorization:
    country: str = ""
    authorized: str = ""  # Yes | No ("": not said)
    needs_sponsorship: str = ""  # Yes | No


@dataclass
class Education:
    school: str = ""
    degree: str = ""
    field: str = ""  # of study
    start: str = ""
    end: str = ""
    gpa: str = ""
    location: str = ""  # where the school is: "City, State or province, Country"


@dataclass
class Experience:
    company: str = ""
    title: str = ""
    location: str = ""
    start: str = ""
    end: str = ""


REFERENCE = "reference"  # SavedAnswer.kind of an answer the model may draw on, never filled in as it is


@dataclass
class SavedAnswer:
    """An answer the user gave to an application question, to fill in when the question comes up again. ``kind`` is
    the kind of field it was given in (text, select, combobox, …), or "reference" for free text written for one
    company (why them, a cover letter): the model may draw on it for drafts, Sidelight never fills it in as it is.
    ``company``: a question about one company ("Have you worked for Acme?"), whose answer is for that company only."""

    question: str = ""  # the field's label, as the page showed it
    answer: str = ""  # the text, or the chosen option's text
    kind: str = ""
    updated: str = ""  # ISO date of the last change
    company: str = ""  # the company the question is about (lowercase words), or "" for any

    @property
    def reference_only(self) -> bool:
        return self.kind == REFERENCE


@dataclass
class EEO:
    """Voluntary self-identification questions. Sidelight answers them itself (never the model): with the choice
    that says the user declines, unless they saved an answer. ``other``: the user's answers to other questions about
    themselves (sexual orientation, citizenship, …), given while applying; never sent to the model either."""

    gender: str = DECLINE
    race: str = DECLINE
    hispanic_latino: str = DECLINE
    veteran: str = DECLINE
    disability: str = DECLINE
    pronouns: str = DECLINE
    other: list[SavedAnswer] = field(default_factory=list, metadata={"item": SavedAnswer})


@dataclass
class Documents:
    cv_path: str = ""
    cover_letter_path: str = ""


@dataclass
class Profile:
    version: int = PROFILE_VERSION
    first_name: str = ""
    last_name: str = ""
    preferred_name: str = ""
    email: str = ""
    phone: str = ""
    address_line1: str = ""  # street and number
    address_line2: str = ""  # apartment, suite, unit
    city: str = ""
    region: str = ""  # state or province
    country: str = ""
    postal_code: str = ""
    links: Links = field(default_factory=Links)
    current_title: str = ""
    current_company: str = ""
    years_experience: str = ""
    work_authorization: list[WorkAuthorization] = field(default_factory=list, metadata={"item": WorkAuthorization})
    willing_to_relocate: str = ""  # Yes | No
    earliest_start: str = ""
    salary_expectation: str = ""
    education: list[Education] = field(default_factory=list, metadata={"item": Education})
    experience: list[Experience] = field(default_factory=list, metadata={"item": Experience})
    eeo: EEO = field(default_factory=EEO)
    documents: Documents = field(default_factory=Documents)
    summary: str = ""  # about me, highlights: what drafted answers are built from
    saved_answers: list[SavedAnswer] = field(default_factory=list, metadata={"item": SavedAnswer})

    @property
    def full_name(self) -> str:
        return " ".join(part for part in (self.first_name.strip(), self.last_name.strip()) if part)

    def is_empty(self) -> bool:
        """Nothing to fill a form with yet."""
        return not (self.full_name or self.email.strip() or self.phone.strip())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> Profile:
        profile = _load(cls(), data)
        profile.version = PROFILE_VERSION
        for entry in profile.work_authorization:
            entry.authorized = yes_no(entry.authorized)
            entry.needs_sponsorship = yes_no(entry.needs_sponsorship)
        profile.willing_to_relocate = yes_no(profile.willing_to_relocate)
        profile.saved_answers = [a for a in profile.saved_answers if a.question.strip() and a.answer.strip()]
        profile.eeo.other = [a for a in profile.eeo.other if a.question.strip() and a.answer.strip()]
        from sidelight.apply.answers import company_in_question, normalize_question

        for answer in profile.saved_answers:
            # Saved before answers about one company were kept for that company: "Have you worked for Workday?"
            # mustn't answer "Have you worked for Microsoft?".
            answer.company = normalize_question(answer.company) or company_in_question(answer.question)
        return profile


def yes_no(value: str) -> str:
    """"Yes", "No", or "" for anything else."""
    word = value.strip().casefold()
    return YES if word in ("yes", "y", "true") else NO if word in ("no", "n", "false") else ""


def _text(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        return value.replace("\x00", "")[:MAX_TEXT]
    if isinstance(value, (int, float)):
        return str(value)
    return None


def _load(target: Any, data: Any) -> Any:
    """Copy what fits from ``data`` onto the dataclass ``target``; everything else keeps its default."""
    if not isinstance(data, dict):
        return target
    for f in fields(target):
        if f.name not in data:
            continue
        current, value = getattr(target, f.name), data[f.name]
        if is_dataclass(current):
            _load(current, value)
        elif isinstance(current, list):
            item = f.metadata.get("item")
            if item is not None and isinstance(value, list):
                setattr(target, f.name, [_load(item(), entry) for entry in value if isinstance(entry, dict)])
        elif isinstance(current, str):
            text = _text(value)
            if text is not None:
                setattr(target, f.name, text)
    return target


def load_profile(path: Path | None = None) -> Profile:
    path = path or profile_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Profile()
    except (OSError, ValueError) as exc:
        log.warning("Could not read the applicant profile (%s); starting with an empty one", exc.__class__.__name__)
        return Profile()
    return Profile.from_dict(data)


def save_profile(profile: Profile, path: Path | None = None) -> None:
    """Write the profile in one go (a crash never leaves half a file). It's only readable by the user: the file is
    created like a temporary file, private to them."""
    path = path or profile_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".profile-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(profile.to_dict(), fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def education_line(e: Education) -> str:
    """One education entry as a line: school, degree and field, when, GPA, where."""
    what = ", ".join(part for part in (e.degree.strip(), e.field.strip()) if part)
    when = _span(e.start, e.end)
    text = (e.school.strip() or "(school not given)") + (f" — {what}" if what else "") + (f" ({when})" if when else "")
    text += f", GPA {e.gpa.strip()}" if e.gpa.strip() else ""
    return text + (f"; in {e.location.strip()}" if e.location.strip() else "")


def experience_line(e: Experience) -> str:
    """One experience entry as a line: title at company, where, when."""
    text = " at ".join(part for part in (e.title.strip(), e.company.strip()) if part) or "(not given)"
    when = _span(e.start, e.end)
    return text + (f", {e.location.strip()}" if e.location.strip() else "") + (f" ({when})" if when else "")


def _span(start: str, end: str) -> str:
    start, end = start.strip(), end.strip()
    if start and end:
        return f"{start} – {end}"
    return start or end


def facts(profile: Profile) -> str:
    """What the model is told about the applicant, as facts it may use. Never the voluntary self-identification
    answers (Sidelight picks those itself) and never where files are on this computer."""
    p = profile
    lines: list[str] = []

    def add(label: str, value: str) -> None:
        value = " ".join(value.split())
        if value:
            lines.append(f"{label}: {value}")

    name = p.full_name
    if p.preferred_name.strip() and p.preferred_name.strip() != p.first_name.strip():
        name += f" (goes by {p.preferred_name.strip()})"
    add("Name", name)
    add("Email", p.email)
    add("Phone", p.phone)
    add("Address", ", ".join(part.strip() for part in (p.address_line1, p.address_line2) if part.strip()))
    add("City", p.city)
    add("State / province", p.region)
    add("Country", p.country)
    add("Postal code", p.postal_code)
    add("LinkedIn", p.links.linkedin)
    add("GitHub", p.links.github)
    add("Website", p.links.website)
    add("Google Scholar", p.links.scholar)
    add("Current title", p.current_title)
    add("Current company", p.current_company)
    add("Years of experience", p.years_experience)
    entries = [w for w in p.work_authorization if w.country.strip()]
    if entries:
        lines.append("Work authorization:")
        for w in entries:
            lines.append(
                f"- {w.country.strip()}: authorized to work there: {w.authorized or 'not said'}; "
                f"needs visa sponsorship there: {w.needs_sponsorship or 'not said'}"
            )
    add("Willing to relocate", p.willing_to_relocate)
    add("Earliest start", p.earliest_start)
    add("Salary expectation", p.salary_expectation)
    if any(e.school.strip() or e.degree.strip() for e in p.education):
        lines.append("Education (numbered as the user lists it):")
        for number, e in enumerate(p.education, 1):
            lines.append(f"{number}. {education_line(e)}")
    if any(e.company.strip() or e.title.strip() for e in p.experience):
        lines.append("Experience (numbered as the user lists it):")
        for number, e in enumerate(p.experience, 1):
            lines.append(f"{number}. {experience_line(e)}")
    if p.summary.strip():
        lines.append(f"About them (their own words):\n{p.summary.strip()}")
    from sidelight.apply.answers import about_a_company

    answers = [a for a in p.saved_answers if a.question.strip() and a.answer.strip()]
    # Not an answer about a company that doesn't say which ("Have you worked here before?", saved before Sidelight
    # kept such answers for their company): it could be anyone's.
    usable = [a for a in answers if not a.reference_only and (a.company or not about_a_company(a.question))]
    if usable:
        lines.append(
            "Answers they gave to earlier application questions (use one where a question asks the same thing; one "
            "marked as about a company answers only questions about that company):"
        )
        for a in usable:
            about = f" (about {a.company} only)" if a.company else ""
            lines.append(f"- Q: {' '.join(a.question.split())}{about}\n  A: {a.answer.strip()[:MAX_FACT_ANSWER]}")
    reference = [a for a in answers if a.reference_only]
    if reference:
        lines.append(
            "Answers they wrote for other applications, for reference only (never copy one as it is; you may draw on "
            "them for a draft):"
        )
        for a in reference:
            lines.append(f"- Q: {' '.join(a.question.split())}\n  A: {a.answer.strip()[:MAX_FACT_ANSWER]}")
    return redact("\n".join(lines))
