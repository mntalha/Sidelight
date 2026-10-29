"""Hiding secrets in text read from the screen before it goes to a model (and before it goes into the log).

Screen text, page text, the text in text boxes and the output of commands can hold things that must never leave the
PC: access tokens and API keys, private keys, passwords in connection strings, card numbers. Every block of such
untrusted text passes through :func:`redact` (by way of :func:`sidelight.capture.models.fence_safe`): whatever looks
like a secret is replaced with a marker that says what it was, e.g. ``[hidden: GitHub token]``. Secret values the
user saved in an environment are hidden wherever they show up, by name (``[hidden: secret API_KEY]``), whether or not
the patterns are turned on.

Screenshots are pictures: what's visible in them goes as it is.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

MIN_KNOWN_SECRET = 6  # saved secret values shorter than this aren't hidden by value: they'd hide everyday words
_HIDDEN = re.compile(r"\[hidden: [^\]\n]{1,80}\]")

HIDDEN_PROMPT = """Sidelight hides secrets (keys, tokens, passwords, card numbers) in the text it reads from the \
screen, web pages and command output: you see [hidden: …] in their place. Never ask the user to paste a secret into \
the chat."""


def marker(label: str) -> str:
    return f"[hidden: {label}]"


def has_hidden(text: str) -> bool:
    """Whether ``text`` holds a marker for something Sidelight hid (a model may copy one into its answer)."""
    return bool(_HIDDEN.search(text))


def _luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        number = ord(char) - 48
        if index % 2:
            number = number * 2 - 9 if number > 4 else number * 2
        total += number
    return total % 10 == 0


_CARD_PREFIX = re.compile(r"4|5[1-5]|2[2-7]|3[47]|3[068]|35|6011|64[4-9]|65|62")


def _card(number: str) -> bool:
    digits = re.sub(r"[ -]", "", number)
    return 13 <= len(digits) <= 19 and bool(_CARD_PREFIX.match(digits)) and len(set(digits)) > 1 and _luhn(digits)


# Values that only stand in for a secret: placeholders, masks and references to one ($env:KEY, ${KEY}, {{KEY}}).
_PLACEHOLDER = re.compile(
    r"(?i)^(?:[x*•.#_-]+|<[^>]*>|\{\{?[^}]*\}?\}|\$\{?[\w:.]+\}?|\$env:\w+|%\w+%|\[hidden: .*\]|null|none|nil|true|"
    r"false|undefined|required|optional|string|password|secret|token|your[\w .-]*|changeme|example\w*"
    r"|placeholder|redacted|hidden|n/?a)$"
)


def _plausible(value: str) -> bool:
    """Whether the value of ``password = …``-style text looks like a real secret rather than a word or a placeholder:
    "Password: Required" stays, "password=hunter2" doesn't."""
    value = value.strip().strip("\"'").strip()
    if len(value) < 6 or _PLACEHOLDER.match(value):
        return False
    alpha = any(c.isalpha() for c in value)
    digit = any(c.isdigit() for c in value)
    symbol = any(not c.isalnum() for c in value)
    return len(value) >= 16 or (alpha and (digit or symbol)) or (digit and symbol)


@dataclass(frozen=True)
class _Rule:
    label: str
    pattern: re.Pattern[str]
    group: int | str = 0  # the part of the match that's secret; the rest ("password=") stays
    check: Callable[[str], bool] | None = None

    def apply(self, text: str) -> str:
        def hide(match: re.Match[str]) -> str:
            secret = match.group(self.group)
            if not secret or secret.startswith("[hidden") or (self.check is not None and not self.check(secret)):
                return match.group(0)
            start, end = match.span(self.group)
            if end - start >= 2 and secret[0] == secret[-1] and secret[0] in "\"'":
                start, end = start + 1, end - 1  # a quoted value keeps its quotes
            whole, offset = match.group(0), match.start()
            label = self.label
            if label == "secret" and re.search(r"(?i)pass|pwd", whole[: start - offset]):
                label = "password"
            return whole[: start - offset] + marker(label) + whole[end - offset :]

        return self.pattern.sub(hide, text)


_SECRET_NAMES = (
    r"password|passwd|pwd|passphrase|secret|client[_-]?secret|secret[_-]?key|api[_-]?key|apikey|access[_-]?key"
    r"|private[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|id[_-]?token|bearer[_-]?token|token"
    r"|accountkey|sharedaccesskey|shared[_-]?access[_-]?signature|primary[_-]?key|secondary[_-]?key|credentials?"
)
_VALUE = r"(?P<value>\"[^\"\r\n]{1,500}\"|'[^'\r\n]{1,500}'|[^\s\"'<>;,&)\]}]{1,500})"

RULES: tuple[_Rule, ...] = (
    _Rule(
        "private key",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
            r"(?:\s*(?:[A-Za-z-]{2,30}:[^\r\n]*|[A-Za-z0-9+/=]{16,}))+"
            r"(?:\s*-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----)?"
        ),
    ),
    _Rule("access token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    _Rule("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{22,255})\b")),
    _Rule("GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}")),
    _Rule("API key", re.compile(r"\bsk-(?:ant-|proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}")),
    _Rule("Stripe key", re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{16,}")),
    _Rule("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    _Rule("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    _Rule("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    _Rule("npm token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    _Rule("PyPI token", re.compile(r"\bpypi-[A-Za-z0-9_-]{50,}")),
    _Rule("Hugging Face token", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
    _Rule(
        "password",
        re.compile(r"(?i)\b[a-z][a-z0-9+.-]{1,20}://[^/\s:@\"'<>]{1,200}:(?P<value>[^/\s@\"'<>]{1,500})@"),
        "value",
    ),
    _Rule("signature", re.compile(r"(?i)[?&]sig=(?P<value>[A-Za-z0-9%+/=]{16,})"), "value"),
    _Rule(
        "credentials",
        re.compile(
            r"(?i)\b(?:proxy-)?authorization[\"']?\s*[:=]\s*[\"']?"
            r"(?:(?:bearer|basic|token|digest|sharedkey|pat|negotiate|ntlm)\s+)?(?P<value>[A-Za-z0-9._~+/=:-]{8,})"
        ),
        "value",
        _plausible,
    ),
    _Rule("access token", re.compile(r"(?i)\bbearer\s+(?P<value>[A-Za-z0-9._~+/-]{16,}=*)"), "value", _plausible),
    _Rule(
        "secret",
        re.compile(rf"(?i)(?<![\w-])[\w.-]*?(?:{_SECRET_NAMES})[\"']?\s*(?:=>|:=|=|:)\s*{_VALUE}"),
        "value",
        _plausible,
    ),
    _Rule(
        "secret",
        re.compile(rf"(?i)(?<![\w-])--?(?:{_SECRET_NAMES})(?:\s+|=){_VALUE}"),
        "value",
        _plausible,
    ),
    # 13 to 19 digits, run together or in groups as cards print them (4-4-4-4, 4-6-5, …)
    _Rule("card number", re.compile(r"(?<![\w.-])(?:\d{13,19}|\d{4}(?:[ -]\d{3,6}){2,4})(?![\w-]|\.\d)"), check=_card),
)


class Redactor:
    """Hides secrets in text. ``enabled`` turns the patterns on or off; saved secret values are always hidden."""

    def __init__(self) -> None:
        self._enabled = True
        self.version = 0  # goes up whenever what gets hidden changes, so text hidden earlier can be hidden again
        self._lock = threading.Lock()
        self._known: re.Pattern[str] | None = None
        self._names: dict[str, str] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        if value != self._enabled:
            self._enabled = value
            self.version += 1

    def set_known(self, secrets: Mapping[str, str] | Iterable[tuple[str, str]]) -> None:
        """Secret values the user saved, as (name, value) pairs or a name -> value map: hidden wherever they show up,
        by name. Two environments can each have their own value under the same name: every value is hidden."""
        pairs = secrets.items() if isinstance(secrets, Mapping) else secrets
        names: dict[str, str] = {}
        for name, value in pairs:
            if value and len(value) >= MIN_KNOWN_SECRET:
                names.setdefault(value, name)
        pattern = None
        if names:
            pattern = re.compile("|".join(re.escape(value) for value in sorted(names, key=len, reverse=True)))
        with self._lock:
            if names != self._names:
                self.version += 1
            self._known, self._names = pattern, names

    def __call__(self, text: str) -> str:
        if not text:
            return text
        with self._lock:
            known, names = self._known, self._names
        if known is not None:
            text = known.sub(lambda match: marker(f"secret {names[match.group()]}"), text)
        if self._enabled:
            for rule in RULES:
                text = rule.apply(text)
        return text


redactor = Redactor()


def redact(text: str) -> str:
    """``text`` with secrets hidden (see the module's description)."""
    return redactor(text)


class LogFilter(logging.Filter):
    """Keeps secrets out of the log: a record whose message, traceback or stack holds one is logged with it hidden.
    (An exception's text can quote what it failed on: a URL with a key in it, a connection string.)"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a broken record is logging's to report, not ours
            return True
        hidden = redact(message)
        if hidden != message:
            record.msg, record.args = hidden, None
        if record.exc_info and not record.exc_text:
            try:
                # Written out here (formatters use it as it is), so its secrets can be hidden before any handler prints it.
                record.exc_text = _TRACEBACKS.formatException(record.exc_info)
            except Exception:  # noqa: BLE001 - left to the formatter, as without this filter
                pass
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


_TRACEBACKS = logging.Formatter()
