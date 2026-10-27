"""What the chat model may ask to do for the user, only with their OK: look at the window they're working in (a
screenshot), or do a task there (Do it).

The model ends its reply with a marker line. Sidelight takes the marker out of the reply it shows and puts the
question under it, with buttons; the conversation keeps the reply as the model wrote it, so the model knows what it
asked. Nothing happens until the user clicks one. The marker can only come from the model's own reply,
never from a screenshot or a page. A task the model words is shown to the user in full before it starts, and it runs
like any other Do it task (the user's OK for risky steps, Esc to stop).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

LOOK, DO = "look", "do"
MAX_TASK_CHARS = 1000

ASKS_PROMPT = """Sidelight can do two more things for the user, each only after they click to allow it:
- Look at their screen. If you need to see what they're working on to answer (they mention "this", "here", an \
error, a window or something on their screen) and their message came without a screenshot, say so in one short \
sentence and end your reply with this line on its own: [[sidelight:look]]
- Do a task in one app window for them (clicking and typing, e.g. fill in a form, change a setting, write an \
email). When they ask you to do something like that on their computer, say in one sentence what you'll do and end \
your reply with a line like [[sidelight:do: the whole task, with every detail it needs from this chat]]
Use at most one of these per reply, and only when it helps. Never offer to sign in, enter passwords or payment \
details, or change security settings."""

_MARKER = re.compile(r"\[\[\s*sidelight\s*:\s*(look|do)\b\s*(?::((?:(?!\]\]).)*))?\]\]", re.IGNORECASE | re.DOTALL)
_FLAGS = re.IGNORECASE | re.DOTALL | re.MULTILINE
_MARKER_LINE = re.compile(rf"^[ \t]*(?:{_MARKER.pattern})[ \t]*(?:\r?\n|\Z)", _FLAGS)  # a line of its own
_MARKER_START = re.compile(rf"^[ \t]*(?:{_MARKER.pattern})[ \t]*", _FLAGS)  # at the start of a line
_MARKER_INLINE = re.compile(rf"[ \t]*(?:{_MARKER.pattern})", _FLAGS)  # after some text
_PREFIX = "[[sidelight:"
_MENTIONS_CHAT = re.compile(
    r"\b(chat|conversation|discuss(ed|ion)|talked about|we agreed|you (said|suggested|wrote|mentioned)|"
    r"your (answer|reply|suggestion|steps|draft))\b",
    re.IGNORECASE,
)


def mentions_chat(task: str) -> bool:
    """Whether a typed task refers to the chat ("…with the details from our chat"). Only then (or when the task comes
    from the chat) does it get the chat, so a page can't steer a task into copying the conversation somewhere."""
    return bool(_MENTIONS_CHAT.search(task))


@dataclass(frozen=True)
class Ask:
    kind: str  # look | do
    task: str = ""  # do: what to do, as the model worded it


def _without_markers(text: str) -> str:
    """``text`` with its markers taken out: a marker on a line of its own takes the line with it, one at the end of a
    line the spaces before it. Nothing else changes (a reply without a marker comes back exactly as it was)."""
    if not _MARKER.search(text):
        return text
    for marker in (_MARKER_LINE, _MARKER_START, _MARKER_INLINE):
        text = marker.sub("", text)
    return text.rstrip()


def take_ask(reply: str) -> tuple[str, Ask | None]:
    """The reply as the user sees it (without markers), and what its last marker asks for (None: nothing, or a task
    with no words)."""
    asks = [
        Ask(match.group(1).lower(), " ".join((match.group(2) or "").split())[:MAX_TASK_CHARS])
        for match in _MARKER.finditer(reply)
    ]
    ask = asks[-1] if asks else None
    if ask is not None and ask.kind == DO and not ask.task:
        ask = None
    return _without_markers(reply), ask


def visible_part(streaming: str) -> str:
    """A reply as it streams in: without markers, nor the start of one that hasn't finished yet."""
    text = _without_markers(streaming)
    start = text.rfind("[[")
    if start != -1 and "]]" not in text[start:]:
        typed = re.sub(r"\s+", "", text[start:]).lower()
        if _PREFIX.startswith(typed) or typed.startswith(_PREFIX):
            text = text[:start].rstrip()
    return text
