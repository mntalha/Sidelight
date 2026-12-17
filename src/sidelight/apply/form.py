"""What Apply reads from an application page: its fields (:class:`FormField`) and the page around them (:class:`Form`).

Everything here comes from the web page, so it's untrusted: it is shown as plain text, goes to the model fenced off
as untrusted, and is capped in size when it's read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

TEXT_KINDS = frozenset({"text", "email", "tel", "url", "number", "date", "textarea"})
CHOICE_KINDS = frozenset({"select", "radio", "checkbox", "checkboxes", "combobox"})
FILE = "file"
MAX_LABEL = 300
MAX_OPTIONS = 300
MAX_VALUE = 20000


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value).split())[:limit] if isinstance(value, (str, int, float)) else ""


@dataclass
class FormField:
    id: str  # data-sidelight-field on the page
    kind: str  # text | email | tel | url | number | date | textarea | select | radio | checkbox | checkboxes | combobox | file
    label: str = ""
    name: str = ""
    element_id: str = ""
    autocomplete: str = ""
    placeholder: str = ""
    group: str = ""  # the label of the group around it (a fieldset's legend, a role=group's label)
    section: str = ""  # the heading it's under ("Education 2", "Work Experience")
    required: bool = False
    value: str | list[str] = ""  # what it said when Sidelight read it
    options: list[str] = field(default_factory=list)
    max_length: int = 0
    accept: str = ""  # file inputs: the file types they take
    typeable: bool = True  # comboboxes: text can be typed into them to find an option

    @classmethod
    def from_page(cls, data: dict[str, Any]) -> FormField | None:
        if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not isinstance(data.get("kind"), str):
            return None
        kind = data["kind"]
        if kind not in TEXT_KINDS | CHOICE_KINDS | {FILE}:
            return None
        raw_value = data.get("value")
        if isinstance(raw_value, list):
            value: str | list[str] = [_text(v, MAX_LABEL) for v in raw_value if _text(v, MAX_LABEL)]
        else:
            value = str(raw_value)[:MAX_VALUE] if isinstance(raw_value, (str, int, float)) else ""
        options = data.get("options") if isinstance(data.get("options"), list) else []
        max_length = data.get("max_length")
        return cls(
            id=data["id"][:20],
            kind=kind,
            label=_text(data.get("label"), MAX_LABEL),
            name=_text(data.get("name"), MAX_LABEL),
            element_id=_text(data.get("element_id"), MAX_LABEL),
            autocomplete=_text(data.get("autocomplete"), 100),
            placeholder=_text(data.get("placeholder"), MAX_LABEL),
            group=_text(data.get("group"), MAX_LABEL),
            section=_text(data.get("section"), 100),
            required=data.get("required") is True,
            value=value,
            options=[text for text in (_text(o, MAX_LABEL) for o in options[:MAX_OPTIONS]) if text],
            max_length=max_length if isinstance(max_length, int) and max_length > 0 else 0,
            accept=_text(data.get("accept"), 200),
            typeable=data.get("typeable") is not False,
        )

    @property
    def choice(self) -> bool:
        return self.kind in CHOICE_KINDS

    @property
    def shown_label(self) -> str:
        """How the field is named to the user (its label as the page shows it)."""
        return self.label or self.placeholder or self.group or self.name or self.element_id or "(a field without a label)"

    @property
    def current(self) -> str:
        """What it said when it was read, as one line."""
        return "; ".join(self.value) if isinstance(self.value, list) else self.value


@dataclass
class Form:
    url: str
    title: str
    text: str  # the page's text (secrets hidden), for drafting answers
    fields: list[FormField] = field(default_factory=list)
    target_id: str = ""  # the browser tab it's in
    paged: bool = False  # it goes on over more pages (it has a Next or Continue button)
    posting: str = ""  # the job posting it's for (secrets hidden), when Sidelight found it
    posting_from: str = ""  # where: "the job page", "the Workday posting", … (see sidelight.apply.posting)

    @property
    def domain(self) -> str:
        host = urlparse(self.url).netloc
        return host[4:] if host.startswith("www.") else host

    def find(self, field_id: str) -> FormField | None:
        return next((f for f in self.fields if f.id == field_id), None)
