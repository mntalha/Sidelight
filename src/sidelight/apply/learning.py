"""What Sidelight keeps of the answers the user gives while applying, and where in their profile (a
:class:`Learned` each): an answer about an education or experience group into that entry (where the school is, too),
a self-identification answer into their self-identification answers, work authorization for a country the question
names into that country's entry, what "About you" has a place for but leaves empty (their postal code, say) there, a
question about one company ("Have you worked for Acme?") as a saved answer for that company only, and anything else
as a saved answer. Never a file, a password, an identity or bank number, a date
of birth, payment, a box to agree to, an answer about the job itself (why this company), or anything that looks like
a secret.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import date

from sidelight.apply.answers import answer_kind, company_names, merge_saved_answers, normalize_question
from sidelight.apply.education import Slot, entry_slots, with_part
from sidelight.apply.form import Form, FormField
from sidelight.apply.mapping import (
    FREE_TEXT,
    _mentions_country,
    _profile_value,
    _rule_key,
    can_remember,
    company_of,
    demographic,
    eeo_key,
    learnable,
    norm,
)
from sidelight.apply.profile import (
    REFERENCE,
    YES,
    Education,
    Experience,
    Profile,
    SavedAnswer,
    WorkAuthorization,
    yes_no,
)
from sidelight.redact import has_hidden, redact

_ENTRY_ATTRS = {
    "education": frozenset({"school", "degree", "field", "gpa", "start", "end", "city", "region", "country", "location"}),
    "experience": frozenset({"company", "title", "start", "end", "city", "region", "country", "location"}),
}
_PLACES = ("city", "region", "country", "location")
# Where "About you" keeps what a rule fills in: the profile's attribute (a link's: of its links).
_ABOUT_YOU = {
    "first_name": "first_name", "last_name": "last_name", "email": "email", "phone": "phone",
    "address_line1": "address_line1", "address_line2": "address_line2", "city": "city", "region": "region",
    "postal_code": "postal_code", "country": "country", "current_company": "current_company",
    "current_title": "current_title", "years_experience": "years_experience", "salary": "salary_expectation",
    "start_date": "earliest_start", "relocate": "willing_to_relocate", "linkedin": "links.linkedin",
    "github": "links.github", "scholar": "links.scholar", "website": "links.website",
}


@dataclass
class Learned:
    """Something the user told Sidelight, to keep in their profile. ``where`` says where: "" for a saved answer (for
    ``company`` only, when it's about one), "eeo.<key>" for a self-identification answer, "eeo.other" for another
    question about the user, "education.<n>.<what>" or "experience.<n>.<what>" for entry n (from 0),
    "authorization.<what>.<country>" for the work authorization for a country, and "profile.<rule>" for what
    "About you" leaves empty."""

    question: str
    answer: str
    kind: str = ""  # the field's kind, or "reference" for free text kept for reference only
    company: str = ""
    where: str = ""
    updated: str = ""

    @property
    def reference_only(self) -> bool:
        return self.kind == REFERENCE

    def saved(self) -> SavedAnswer:
        """As a saved answer (what Settings → Apply lists)."""
        return SavedAnswer(self.question.strip(), self.answer.strip(), self.kind, self.updated, self.company)

    @property
    def place(self) -> str:
        """Where it's kept, as the user reads it ("" for the saved answers)."""
        area, _, rest = self.where.partition(".")
        if area == "eeo":
            return "with your self-identification answers"
        if area in ("education", "experience"):
            return f"in your {area} {int(rest.split('.')[0]) + 1}"
        if area == "authorization":
            return f"in your work authorization for {rest.partition('.')[2]}"
        if area == "profile":
            return "in About you"
        return f"for {self.company.title()} only" if self.company else ""


def _flat(value: str | list[str]) -> str:
    return ("; ".join(value) if isinstance(value, list) else str(value)).strip()


def learning(
    f: FormField, value: str | list[str], form: Form, profile: Profile, *, slots: dict[str, Slot] | None = None
) -> Learned | None:
    """What to keep of the user's answer ``value`` to ``f`` (a field of ``form``), or None when it must never be
    kept (see the module's description)."""
    text = _flat(value)
    if not text or not can_remember(f) or redact(text) != text or has_hidden(text):
        return None
    if f.kind == "checkbox" and text != YES:
        return None
    label, today = f.label.strip(), date.today().isoformat()
    slot = (slots if slots is not None else entry_slots(form)).get(f.id)
    if slot is not None:
        if slot.attr not in _ENTRY_ATTRS[slot.area]:
            return None  # an entry's description, say: it's that entry's alone
        return Learned(label, text, f.kind, where=f"{slot.area}.{slot.index}.{slot.attr}", updated=today)
    key = eeo_key(f)
    if key:
        return Learned(label, text, f.kind, where=f"eeo.{key}", updated=today)
    if demographic(f):
        return Learned(label, text, f.kind, where="eeo.other", updated=today)
    companies = company_names(form.title, form.url)
    rule = _rule_key(f)
    if rule in ("sponsorship", "authorization"):
        named = [w.country for w in profile.work_authorization if w.country.strip() and _mentions_country(f.label, w.country)]
        answer = yes_no(text.split()[0]) if text.split() else ""
        if len(named) == 1 and answer and "without" not in norm(f.label):
            what = "needs_sponsorship" if rule == "sponsorship" else "authorized"
            return Learned(label, answer, f.kind, where=f"authorization.{what}.{named[0].strip()}", updated=today)
        # Which country it's about isn't said: the answer holds for this company's jobs.
        return Learned(label, text, f.kind, company=companies[0] if companies else "", updated=today)
    company = company_of(f, form)
    if company:
        return Learned(label, text, f.kind, company=company, updated=today)
    if not learnable(f):
        return None
    if rule in _ABOUT_YOU and not _profile_value(rule, profile) and f.kind not in ("checkbox", "checkboxes"):
        if rule != "relocate" or yes_no(text):
            return Learned(label, text, f.kind, where=f"profile.{rule}", updated=today)
    return Learned(label, text, answer_kind(f.kind, label, text, companies, free_text=f.kind in FREE_TEXT), updated=today)


def apply_learned(profile: Profile, learned: Learned) -> bool:
    """Keep ``learned`` in ``profile``; whether that changed it."""
    area, _, rest = learned.where.partition(".")
    answer = learned.answer.strip()
    if not answer:
        return False
    saved = learned.saved()
    if not learned.where:
        return any(merge_saved_answers(profile, [saved]))
    if area == "eeo":
        if rest == "other":
            return any(merge_saved_answers(profile, [saved], into=profile.eeo.other))
        if getattr(profile.eeo, rest, None) is None or getattr(profile.eeo, rest) == answer:
            return False
        setattr(profile.eeo, rest, answer)
        return True
    if area in ("education", "experience"):
        index_text, _, attr = rest.partition(".")
        entries, entry_type = (profile.education, Education) if area == "education" else (profile.experience, Experience)
        index = int(index_text) if index_text.isdigit() else -1
        if not 0 <= index <= len(entries) or attr not in _ENTRY_ATTRS[area]:
            return False  # an entry after one that's missing: nowhere sensible to keep it
        if index == len(entries):
            entries.append(entry_type())
        entry = entries[index]
        name, new = ("location", with_part(entry.location, attr, answer)) if attr in _PLACES else (attr, answer)
        if getattr(entry, name) == new:
            return False
        setattr(entry, name, new)
        return True
    if area == "profile":
        name = _ABOUT_YOU.get(rest, "")
        value = yes_no(answer) if rest == "relocate" else answer
        holder = profile.links if name.startswith("links.") else profile
        name = name.removeprefix("links.")
        if not name or not value or getattr(holder, name) == value:
            return False
        setattr(holder, name, value)
        return True
    if area == "authorization":
        what, _, country = rest.partition(".")
        value = yes_no(answer)
        if what not in ("authorized", "needs_sponsorship") or not value or not country.strip():
            return False
        entry = next((w for w in profile.work_authorization if normalize_question(w.country) == normalize_question(country)),
                     None)
        if entry is None:
            entry = WorkAuthorization(country.strip())
            profile.work_authorization.append(entry)
        if getattr(entry, what) == value:
            return False
        setattr(entry, what, value)
        return True
    return False


def would_change(profile: Profile, learned: Learned) -> bool:
    """Whether keeping ``learned`` would change ``profile``."""
    return apply_learned(copy.deepcopy(profile), learned)


def _same(a: str | list[str], b: str | list[str]) -> bool:
    return norm(_flat(a)) == norm(_flat(b))


def remembered(
    form: Form, current: dict[str, str | list[str]], baseline: dict[str, str | list[str]], profile: Profile
) -> list[Learned]:
    """The answers the user gave themselves: fields of ``form`` that say something now (``current``) other than
    what Sidelight put there or found there (``baseline``), and that may be kept."""
    slots = entry_slots(form)
    found = []
    for f in form.fields:
        if f.id not in current:
            continue
        value = current[f.id]
        if not _flat(value) or _same(value, baseline.get(f.id, "")):
            continue
        learned = learning(f, value, form, profile, slots=slots)
        if learned is not None:
            found.append(learned)
    return found
