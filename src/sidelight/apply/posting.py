"""The job posting an application is for, so drafted answers can be specific to the job: the application page's own
text when it holds the posting, else the posting fetched by the page itself, from its own site only: Workday's or
Oracle Cloud Recruiting's public posting data for their application pages, or the posting's own page (the
application's address without its /apply part, or the page's canonical address). It's found once per posting and
kept for the session, so every question and every page of the application share it. Everything here comes from the
web: it goes to the model fenced off as untrusted, with secrets hidden.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse, urlunparse

from sidelight.redact import redact

log = logging.getLogger(__name__)

POSTING_CHARS = 12000  # what the model gets of a posting
FETCH_TIMEOUT_S = 20.0
WORKDAY, ORACLE, JOB_PAGE, POSTING, PASTED = (
    "the Workday posting", "the Oracle posting", "the job page", "the job posting", "the job description you pasted"
)
_ORACLE_FIELDS = (  # what Oracle Cloud Recruiting's posting data says, in the order it's read
    "Title", "PrimaryLocation", "ShortDescriptionStr", "ExternalDescriptionStr", "ExternalResponsibilitiesStr",
    "ExternalQualificationsStr",
)
_WORKDAY_HOST = re.compile(r"^([\w-]+)\.wd\d+\.myworkdayjobs\.", re.I)
_WORKDAY_SITE_HOST = re.compile(r"^wd\d+\.myworkdaysite\.", re.I)
_LOCALE = re.compile(r"^[a-z]{2}(-[A-Za-z]{2,4})?$")
_APPLY_PART = re.compile(r"^(apply|application|applymanually|applynow|apply-now|autofillwithresume)$", re.I)
_POSTING_WORDS = re.compile(
    r"\b(responsibilities|responsibility|qualifications|requirements|what you('ll| will) (do|bring|work on)|you will"
    r"|you'll|about (the|this) (role|job|position|team)|the role|who you are|nice to have|bonus points|benefits"
    r"|we('re| are) looking for|job description|preferred|minimum|experience (with|in)|years of experience"
    r"|about (us|the company)|what we offer|salary|compensation)\b",
    re.I,
)
_cache: dict[str, tuple[str, str]] = {}
_lock = threading.Lock()


def looks_like_posting(text: str) -> bool:
    """Whether ``text`` holds a job posting (not just an application form's labels)."""
    if len(text) < 400:
        return False
    return len({match.group(0).casefold() for match in _POSTING_WORDS.finditer(text)}) >= 3


def workday_api(url: str) -> str | None:
    """Where Workday serves the public data of the posting an application page (``…/job/<where>/<title>/apply/…``)
    is for: ``/wday/cxs/<tenant>/<site>/job/<where>/<title>`` on the same site. None for other pages."""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    parts = [part for part in parsed.path.split("/") if part]
    if parts and _LOCALE.fullmatch(parts[0]):
        parts = parts[1:]
    tenant = ""
    found = _WORKDAY_HOST.match(host)
    if found:
        tenant = found.group(1)
    elif _WORKDAY_SITE_HOST.match(host) and len(parts) >= 2 and parts[0] == "recruiting":
        tenant, parts = parts[1], parts[2:]
    if not tenant or "job" not in parts:
        return None
    index = parts.index("job")
    if index < 1 or len(parts) < index + 3:
        return None
    site, where, title = parts[index - 1], parts[index + 1], parts[index + 2]
    return urlunparse((parsed.scheme, parsed.netloc, f"/wday/cxs/{tenant}/{site}/job/{where}/{title}", "", "", ""))


def oracle_api(url: str) -> str | None:
    """Where Oracle Cloud Recruiting (its Candidate Experience: ``…/hcmUI/CandidateExperience/<language>/sites/<site>/
    job/<id>/apply/…``) serves the public data of the posting an application page is for, on the same site. None for
    other pages."""
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    lowered = [part.casefold() for part in parts]
    if "candidateexperience" not in lowered or "sites" not in lowered:
        return None
    site_at = lowered.index("sites") + 1
    job_at = next((i + 1 for i, part in enumerate(lowered) if part in ("job", "preview") and i + 1 < len(parts)), 0)
    if site_at >= len(parts) or not job_at:
        return None
    if not re.fullmatch(r"[\w-]+", parts[job_at]) or not re.fullmatch(r"[\w-]+", parts[site_at]):
        return None
    finder = f'ById;Id=%22{parts[job_at]}%22,siteNumber={parts[site_at]}'
    path = f"/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all&onlyData=true&finder={finder}"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def posting_url(url: str) -> str | None:
    """The posting's own page for an application page whose address ends in /apply (or /application, …): the same
    address without that part. None when there's no such part."""
    parsed = urlparse(url)
    parts = parsed.path.split("/")
    for index, part in enumerate(parts):
        if index > 1 and _APPLY_PART.fullmatch(part):
            return urlunparse((parsed.scheme, parsed.netloc, "/".join(parts[:index]) or "/", "", parsed.query, ""))
    return None


def posting_key(url: str) -> str:
    """What a posting is kept under: the same for every page of its application."""
    api = workday_api(url) or oracle_api(url)
    if api:
        return api
    parsed = urlparse(posting_url(url) or url)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", parsed.query, ""))


def cached(url: str) -> tuple[str, str] | None:
    with _lock:
        return _cache.get(posting_key(url))


def keep(url: str, text: str, source: str) -> None:
    """Keep ``text`` as the posting of the application at ``url`` for the session (``source``: where it's from)."""
    if text.strip():
        with _lock:
            _cache[posting_key(url)] = (text, source)


def clean_posting(text: str) -> str:
    return redact(text.replace("\x00", "")).strip()[:POSTING_CHARS]


class _Text(HTMLParser):
    BLOCKS = frozenset(
        "p div li br tr td th h1 h2 h3 h4 h5 h6 section article ul ol dd dt header table blockquote pre main".split()
    )
    SKIPPED = frozenset("script style noscript template svg head nav footer button select option".split())

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIPPED:
            self.skipping += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIPPED:
            self.skipping = max(0, self.skipping - 1)
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.parts.append(data)


def html_text(html: str) -> str:
    """The text of an HTML page or fragment: a line per paragraph or list item, without scripts, styles, menus."""
    parser = _Text()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 - whatever could be read
        pass
    lines = (" ".join(line.split()) for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def workday_text(body: str) -> str:
    """A posting's text from Workday's posting data (its title, location and description)."""
    try:
        data = json.loads(body)
    except ValueError:
        return ""
    info = data.get("jobPostingInfo") if isinstance(data, dict) else None
    if not isinstance(info, dict):
        return ""
    organization = data.get("hiringOrganization") if isinstance(data.get("hiringOrganization"), dict) else {}
    head = [str(item).strip() for item in (info.get("title"), info.get("location"), organization.get("name")) if item]
    description = html_text(str(info.get("jobDescription") or ""))
    return "\n".join([*head, "", description]).strip() if description else ""


def oracle_text(body: str) -> str:
    """A posting's text from Oracle Cloud Recruiting's posting data (its title, where, and descriptions)."""
    try:
        data = json.loads(body)
    except ValueError:
        return ""
    items = data.get("items") if isinstance(data, dict) else None
    item = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else None
    if item is None:
        return ""
    parts = [html_text(str(item.get(key) or "")) for key in _ORACLE_FIELDS]
    return "\n\n".join(part for part in parts if part) if any(parts[2:]) else ""


def find_posting(fetch: Any, url: str, page_text: str, links: list[str] | None = None) -> tuple[str, str]:
    """The text of the job posting the application at ``url`` is for, and where it's from (see the module's
    description): ``page_text`` when it holds the posting, else what ``fetch(address, json)`` (the page fetching
    from its own site; "" when it can't) gets from Workday's data or the posting's page (the address without
    /apply, then ``links``, the page's canonical addresses). ("", "") when there's none."""
    found = cached(url)
    if found is not None:
        return found
    if looks_like_posting(page_text):
        result = (clean_posting(page_text), JOB_PAGE)
        keep(url, *result)
        return result
    for api, read, source in ((workday_api(url), workday_text, WORKDAY), (oracle_api(url), oracle_text, ORACLE)):
        text = read(fetch(api, True) or "") if api else ""
        if text:
            result = (clean_posting(text), source)
            keep(url, *result)
            return result
    tried = {url}
    for address in [posting_url(url), *(links or [])]:
        if not address or address in tried:
            continue
        tried.add(address)
        text = html_text(fetch(address, False) or "")
        if looks_like_posting(text):
            result = (clean_posting(text), POSTING)
            keep(url, *result)
            return result
    log.info("Didn't find the job posting for the application")
    return "", ""
