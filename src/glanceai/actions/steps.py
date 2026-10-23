"""Instructions in a reply ("Click the blue Create collection button at the top") and the controls they name.

Show where uses these to point at the button, link or tab a step tells the user to click, as well as at the box a
text goes in; the reply renderer uses them to put a "Show where" link after such steps. Plain text only, no Qt.
"""

from __future__ import annotations

import re

# A step that tells the user to click something starts with one of these (after "1.", "-", "Then", ...).
CLICK_VERBS = (
    "double-click", "double click", "right-click", "right click", "click", "tap", "select", "choose", "open",
    "go to", "navigate to", "switch to", "expand", "toggle", "tick", "uncheck",
)
# ... and one that tells them to put text somewhere, with one of these.
PUT_VERBS = ("paste", "enter", "type", "fill in", "put", "set", "write", "insert", "replace", "change", "add", "use")
MAX_STEP_CHARS = 240
# Words that describe a control, or where it is, rather than name it: they never decide which control is meant.
NOT_NAME_WORDS = {
    "a", "an", "the", "on", "in", "at", "of", "to", "and", "or", "then", "now", "next", "first", "it", "its", "this",
    "that", "your", "you", "for", "from", "with", "by", "into", "onto", "please", "again", "once",
    "button", "buttons", "link", "links", "tab", "tabs", "menu", "item", "icon", "option", "options", "checkbox",
    "box", "field", "dropdown", "list", "page", "window", "screen", "panel", "pane", "toolbar", "bar", "section",
    "dialog", "top", "bottom", "left", "right", "upper", "lower", "corner", "side", "middle", "center", "centre",
    "above", "below", "near", "beside", "blue", "red", "green", "grey", "gray", "white", "black", "yellow",
    "orange", "purple", "primary", "big", "small", "large",
    "click", "double", "tap", "select", "choose", "open", "go", "navigate", "switch", "expand", "toggle", "tick",
    "uncheck",
}
_MARKUP = re.compile(r"[*_`~]+")
_LEAD = re.compile(
    r"^\s*(?:[-*+•>]+|\d+[.)])?\s*(?:step\s*\d+\s*[:.)-]?\s*)?(?:(?:then|now|next|first|finally|also|and|please)\b,?\s+)*",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_WORD = re.compile(r"[a-z0-9]+")
_TARGET = re.compile(r"\b(?:in|into|to|as|for|on|under|at)\b", re.IGNORECASE)  # "... into the editor"
# Code rather than prose: statements, assignments, calls, braces, relative paths. ("Select Public from the list" is
# prose, so SQL is only caught by its punctuation, and an all-caps SELECT by _starts_with_verb.)
_CODE = re.compile(r"[;{}=]|\w\(|\.\.?/")
_FENCED = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,}).*?^[ \t]{0,3}\1[ \t]*$", re.MULTILINE | re.DOTALL)


def sentences(text: str) -> list[str]:
    """The sentences of ``text`` without list markers, emphasis or a leading "Then" / "Next"; code blocks are left
    out."""
    found = []
    for line in _FENCED.sub("", text).splitlines():
        for part in _SENTENCE_END.split(_MARKUP.sub("", line).strip()):
            part = _LEAD.sub("", part).strip().strip("\"'“”‘’").strip()
            if part:
                found.append(part)
    return found


def _starts_with_verb(sentence: str, verbs: tuple[str, ...]) -> bool:
    if _CODE.search(sentence):
        return False  # "select count(*) from users;", "open ./build/index.html", "tick += 1"
    low = sentence.lower()
    for verb in sorted(verbs, key=len, reverse=True):
        # "SELECT id FROM items" is SQL, not an instruction
        if low.startswith(verb + " ") and not sentence[: len(verb)].isupper():
            return True
    return False


def click_steps(text: str) -> list[str]:
    """The sentences of ``text`` that tell the user to click, select or open something."""
    return [s for s in sentences(text) if len(s) <= MAX_STEP_CHARS and _starts_with_verb(s, CLICK_VERBS)]


def looks_like_instruction(text: str) -> bool:
    """Whether ``text`` tells the user what to do ("Click Save", "Set the timeout to 30") rather than being the text
    itself. A put-verb needs a whole instruction with a target: "Use this" or "set -e" are just text."""
    for sentence in sentences(text):
        if len(sentence) > MAX_STEP_CHARS:
            continue
        if _starts_with_verb(sentence, CLICK_VERBS):
            return True
        if _starts_with_verb(sentence, PUT_VERBS) and len(sentence.split()) >= 4 and _TARGET.search(sentence):
            return True
    return False


def name_words(text: str) -> set[str]:
    return {word for word in _WORD.findall(text.lower()) if word not in NOT_NAME_WORDS}


def _without_verb(step: str) -> str:
    """The step after its verb: "Open the Settings page" names the Settings page, not an "Open" button."""
    low = step.lower()
    for verb in sorted(CLICK_VERBS, key=len, reverse=True):
        if low.startswith(verb + " "):
            return step[len(verb) + 1 :]
    return step


def control_score(name: str, steps: list[str]) -> int:
    """How well a control's name matches what ``steps`` say to click; 0 is not at all.

    The whole name in a step ("Create collection" in "Click the blue Create collection button") beats a few shared
    words, and a longer name that fits beats a shorter one ("Create collection" over "Create").
    """
    name = " ".join(_WORD.findall(name.lower()))
    if not name:
        return 0
    best = 0
    for step in steps:
        target = _without_verb(step)
        plain = " ".join(_WORD.findall(target.lower()))
        if re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", plain):
            best = max(best, 100 + len(name))
            continue
        words = name_words(name)
        hits = len(words & name_words(target))
        if hits:
            best = max(best, 10 * hits - (len(words) - hits))
    return best
