"""Education, understood: what a degree is as a level (an M.S. is a master's degree, a Ph.D. a doctorate), which of a
form's choices stands for a level ("Master's Degree", "Graduate degree – Master's", "MS/MA"), the user's highest
completed degree; and which entry of the profile each field in a form's repeated education or experience groups is
about (the first group is the first entry, the second the second, …).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from sidelight.apply.form import Form, FormField
from sidelight.apply.profile import Education, Profile

HIGH_SCHOOL, SOME_COLLEGE, ASSOCIATE, BACHELOR, MASTER, DOCTORATE = 1, 2, 3, 4, 5, 6
LEVELS = {
    HIGH_SCHOOL: "high school", SOME_COLLEGE: "some college", ASSOCIATE: "an associate degree",
    BACHELOR: "a bachelor's degree", MASTER: "a master's degree", DOCTORATE: "a doctorate",
}
_LEVEL_WORDS = (
    (DOCTORATE, re.compile(r"\b(phd|dphil|edd|dba|dsc|scd|md|jd|dds|dmd|pharmd|dnp|psyd|doctor\w*|post ?doc\w*)\b")),
    (MASTER, re.compile(
        r"\b(ms|msc|ma|mba|meng|mtech|mfa|mph|mpa|mpp|msw|med|mres|mphil|llm|mcs|msee|mscs|mse|mst|mlis|mdes|master\w*"
        r"|post ?graduate|graduate (degree|studies))\b"
    )),
    (BACHELOR, re.compile(
        r"\b(bs|bsc|ba|bba|beng|btech|bfa|bsee|bse|bsn|bcom|llb|bachelor\w*|undergraduate degree|licen[cs]iat\w*)\b"
    )),
    (ASSOCIATE, re.compile(r"\bassociate'?s?\b( (degree|of))?|^(aa|as|aas|aos)$")),
    (SOME_COLLEGE, re.compile(r"\bsome (college|university)\b|\bno degree\b")),
    (HIGH_SCHOOL, re.compile(r"\b(high school|secondary|ged|hse|a levels?|gcse|matura|abitur|lycee)\b")),
)
_UNFINISHED = re.compile(
    r"\b(candidate|abd|all but dissertation|in progress|expected|pursuing|incomplete|unfinished|ongoing|current|student)\b"
)
_PRESENT = re.compile(r"\b(present|current|now|ongoing|expected|today)\b")
_PROFESSIONAL = re.compile(r"\b(md|jd|dds|dmd|pharmd|dnp|psyd)\b")
_KINDS = (  # what a degree is in, by its abbreviation or its words
    ("science", re.compile(r"\b(ms|msc|bs|bsc|mse|bse|mcs|mscs|msee|bsee|bsn|scd|dsc|science)\b")),
    ("arts", re.compile(r"\b(ma|ba|arts?)\b")),
    ("engineering", re.compile(r"\b(meng|beng|engineering)\b")),
    ("business", re.compile(r"\b(mba|bba|dba|business)\b")),
    ("fine arts", re.compile(r"\b(mfa|bfa|fine arts)\b")),
    ("education", re.compile(r"\b(med|edd|education)\b")),
    ("law", re.compile(r"\b(llm|llb|jd|laws?)\b")),
    ("philosophy", re.compile(r"\b(phd|dphil|mphil|philosophy)\b")),
)
_HIGHEST = re.compile(
    r"\b(highest|most advanced|maximum|max|last|latest)\b.*\b(education\w*|degree|qualification|level of study|academic)\b"
    r"|^(your )?(current )?(level of education|education level|educational level|level of study|education|degree level"
    r"|level of degree|academic level|qualification level|highest education)$"
)
_HAVE_DEGREE = re.compile(
    r"\b(do|does|did) you (currently )?(have|hold|possess|own)\b|\bhave you (completed|earned|obtained|received|attained"
    r"|achieved|finished|got|gotten)\b|\bare you a graduate\b|\bdid you (complete|earn|obtain|graduate)\b"
)
_JUDGEMENT = re.compile(  # a degree in a field, or experience in its stead: that takes judgement
    r"\b(in|related|relevant|similar|equivalent field|discipline|field|stem|technical|quantitative|experience)\b"
)
_EDUCATION_AREA = re.compile(r"\b(education|academic|schools?|universit\w*|colleges?|degrees?|qualifications?)\b")
_EXPERIENCE_AREA = re.compile(
    r"\b(experience|employment|work history|job history|career history|previous employ\w*|employers?)\b"
)
_NUMBERED = re.compile(r"\b(education|experience|employment|school|degree|position|job|entry)\s*#?\s*(\d{1,2})\b")
_EDUCATION_ATTRS = (
    ("school", re.compile(r"\b(school|university|college|institution)\b")),
    ("degree", re.compile(r"\bdegree\b")),
    ("field", re.compile(r"\b(field|area|course) of study\b|\b(major|discipline|speciali[sz]ation|concentration)\b")),
    ("gpa", re.compile(r"\b(gpa|cgpa|grade point)\b")),
)
_SECTION_ONLY_ATTRS = (  # words that ask these only in a section about education
    ("school", re.compile(r"\b(institute|academy)\b")),
    ("degree", re.compile(r"\b(qualification|diploma)\b")),
    ("gpa", re.compile(r"\b(overall result|grades?|marks)\b")),
)
_ENTRY_ATTRS = (
    ("company", re.compile(r"\b(company|employer|organi[sz]ation|business name)\b")),
    ("title", re.compile(r"\b(job )?(title|position|role)\b")),
    ("current", re.compile(r"\bcurrently (work|working|employed|study|studying|enrolled|attend\w*)\b|\b(i|still) work here\b")),
    ("description", re.compile(r"\b(description|describe|responsibilit\w*|duties|achievements?|accomplishments?)\b")),
    ("start", re.compile(r"\b(start\w*|begin\w*|began|attended from|enrolled)\b|^(date )?from( date)?$")),
    ("end", re.compile(r"\b(end\w*|until|graduat\w*|completion|completed|finish\w*)\b|^(date )?to( date)?$")),
    ("city", re.compile(r"\b(city|town)\b")),
    ("region", re.compile(r"\b(state|province|region|county)\b")),
    ("country", re.compile(r"\bcountry\b")),
    ("location", re.compile(r"\b(location|where)\b")),
)
_DATE_PART = re.compile(r"^(month|year|day|mm|yyyy|yy|dd)$")
# A question to answer with yes or no ("Do you hold a qualification…?"), or one longer than a field's name: not a
# field of an education or experience group.
_NOT_AN_ENTRY_FIELD = re.compile(r"^(do|does|did|are|is|was|were|have|has|had|will|would|can|could|should|may)\b")
MAX_ENTRY_LABEL_WORDS = 8


def _key(text: str) -> str:
    """``text`` lowercase, the dots of abbreviations dropped ("M.S." → "ms", "Ph. D." → "phd")."""
    text = text.casefold().replace("’", "'").replace(".", "")
    text = " ".join(re.sub(r"[^\w']+", " ", text).split())
    return re.sub(r"\bph d\b", "phd", re.sub(r"\bd phil\b", "dphil", text))


def option_levels(text: str) -> set[int]:
    """Every level a choice's text names ("Graduate degree (Master's or PhD)": master and doctorate)."""
    key = _key(text)
    return {level for level, pattern in _LEVEL_WORDS if pattern.search(key)}


def degree_level(text: str) -> int:
    """The level of a degree ("M.S.", "Master of Science", "PhD"…; 0 when it says none)."""
    levels = option_levels(text)
    return max(levels) if levels else 0


def completed(entry: Education, today: date | None = None) -> bool:
    """Whether an education entry is a degree the user has (not one they're still working on)."""
    if _UNFINISHED.search(_key(entry.degree)) or _PRESENT.search(_key(entry.end)):
        return False
    years = [int(y) for y in re.findall(r"\b(19\d{2}|20\d{2})\b", entry.end)]
    return not years or max(years) <= (today or date.today()).year


def ongoing(start: str, end: str) -> bool:
    """Whether an entry from ``start`` to ``end`` goes on: its end says so ("Present", "Expected 2027"), or it has
    a start and no end."""
    return bool(_PRESENT.search(_key(end))) or (not end.strip() and bool(start.strip()))


def highest(profile: Profile) -> tuple[int, Education | None]:
    """The user's highest completed degree: its level, and the entry (0 and None when the profile has none)."""
    best: tuple[int, Education | None] = (0, None)
    for entry in profile.education:
        level = degree_level(entry.degree)
        if level > best[0] and completed(entry):
            best = (level, entry)
    return best


def _kind(text: str) -> str:
    key = _key(text)
    return next((kind for kind, pattern in _KINDS if pattern.search(key)), "")


def level_option(level: int, options: list[str], degree: str = "") -> tuple[str | None, bool]:
    """The choice that stands for ``level`` (and, among several at that level, for the kind of ``degree``: a Master
    of Science over a Master of Arts), and whether that's certain."""
    candidates = [option for option in options if level in option_levels(option)]
    if not candidates:
        return None, False
    if len(candidates) == 1:
        return candidates[0], True
    kind, professional = _kind(degree), bool(_PROFESSIONAL.search(_key(degree)))

    def score(option: str) -> tuple[int, int, int]:
        key = _key(option)
        same_kind = 2 if kind and _kind(option) == kind else 1 if not _kind(option) else 0
        return same_kind, int(bool(_PROFESSIONAL.search(key) or "professional" in key) == professional), -len(option_levels(option))

    ranked = sorted(candidates, key=score, reverse=True)
    return ranked[0], score(ranked[0]) > score(ranked[1])


def degree_option(degree: str, options: list[str]) -> tuple[str | None, bool]:
    """The choice that stands for the degree ``degree`` ("M.S." → "Master's Degree"), and whether that's certain."""
    level = degree_level(degree)
    return level_option(level, options, degree) if level else (None, False)


def asks_highest(label: str) -> bool:
    """Whether a question asks for the user's highest level of education."""
    return bool(_HIGHEST.search(_key(label)))


def asks_degree(label: str) -> tuple[int, bool] | None:
    """For a yes/no question whether the user has a degree ("Do you have a Master's degree or higher?"): its level,
    and whether answering it takes judgement too (a degree in some field, or experience in its stead)."""
    key = _key(label)
    if not _HAVE_DEGREE.search(key):
        return None
    levels = [level for level in option_levels(key) if level >= ASSOCIATE]
    if not levels:
        return None
    rest = re.sub(r"\bor (higher|above|equivalent|more)\b|\bat least\b", " ", key)
    return min(levels), bool(_JUDGEMENT.search(rest.split("degree", 1)[-1] if "degree" in rest else rest))


# ---- repeated groups: which entry each field is about ---------------------------------------------------------------


@dataclass(frozen=True)
class Slot:
    """A field in a group of fields about one education or experience entry: ``area`` "education" or "experience",
    ``index`` the entry (0 for the first), ``attr`` what it asks (school, degree, field, gpa, company, title, current
    (whether it goes on), description, start, end, city, region, country, location)."""

    area: str
    index: int
    attr: str


def _classify(f: FormField, last: str) -> tuple[str, str]:
    """Which kind of entry a field is about, and what it asks; ("", "") for neither. ``last``: the area of the field
    before it, for a section about both."""
    where = _key(" ".join((f.section, f.group)))
    label = _key(f.label or f.placeholder)
    if not label or len(label.split()) > MAX_ENTRY_LABEL_WORDS or _NOT_AN_ENTRY_FIELD.match(label):
        return "", ""
    in_education, in_experience = bool(_EDUCATION_AREA.search(where)), bool(_EXPERIENCE_AREA.search(where))
    if asks_highest(label) or asks_degree(label):
        return "", ""
    patterns = _EDUCATION_ATTRS + (_SECTION_ONLY_ATTRS if in_education else ())
    asked = next((attr for attr, pattern in patterns if pattern.search(label)), "")
    if asked and (in_education or not in_experience):
        return "education", asked
    asked = next((attr for attr, pattern in _ENTRY_ATTRS if pattern.search(label)), "")
    if not asked:
        return "", ""
    if asked in ("company", "title"):
        return ("experience", asked) if in_experience else ("", "")
    if in_education and in_experience:
        return (last, asked) if last else ("", "")
    if in_education:
        return "education", asked
    return ("experience", asked) if in_experience else ("", "")


def entry_slots(form: Form) -> dict[str, Slot]:
    """Which profile entry each field of the form's education and experience groups is about. A group's number in its
    heading ("Education 2") says which; else a field that asks what the group already asked starts the next group."""
    slots: dict[str, Slot] = {}
    current = {"education": -1, "experience": -1}
    asked: dict[str, set[str]] = {"education": set(), "experience": set()}
    last = ""
    for f in form.fields:
        area, attr = _classify(f, last)
        if not area:
            continue
        last = area
        number = _NUMBERED.search(_key(" ".join((f.section, f.group))))
        part = bool(_DATE_PART.match(_key(f.label)))
        if number is not None and 0 < int(number.group(2)) <= 20:
            index = int(number.group(2)) - 1
            if index != current[area]:
                current[area], asked[area] = index, set()
        elif current[area] < 0 or (attr in asked[area] and not part):
            current[area] += 1
            asked[area] = set()
        asked[area].add(attr)
        slots[f.id] = Slot(area, current[area], attr)
    return slots


def location_parts(location: str) -> dict[str, str]:
    """A location "City, State, Country" (or "City, Country", or "Country") as its parts."""
    parts = [part.strip() for part in location.split(",") if part.strip()]
    if not parts:
        return {}
    if len(parts) == 1:
        return {"country": parts[0], "location": parts[0]}
    found = {"city": parts[0], "country": parts[-1], "location": ", ".join(parts)}
    if len(parts) >= 3:
        found["region"] = parts[-2]
    return found


def with_part(location: str, part: str, value: str) -> str:
    """``location`` with its ``part`` (city, region or country) set to ``value``."""
    parts = location_parts(location)
    if part == "location":
        return value.strip()
    parts[part] = value.strip()
    return ", ".join(parts[name] for name in ("city", "region", "country") if parts.get(name))
