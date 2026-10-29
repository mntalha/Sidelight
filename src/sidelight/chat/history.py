"""Conversations kept on this PC, to look back at and carry on (the history button in the panel's header).

A conversation is saved as it goes, one file each under ``%APPDATA%\\Sidelight\\history``: the messages and replies
as text, with secrets hidden as they are in the log, and the names of what each message had attached. Screenshots are
kept too only when the user turns that on. Conversations older than the days the user chose are deleted at the next
start; Delete my history deletes them all.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PySide6.QtGui import QImage

from sidelight.capture.models import KeptAttachment, ScreenCapture
from sidelight.chat.session import Turn
from sidelight.config import app_home
from sidelight.redact import redact, redactor

log = logging.getLogger(__name__)

VERSION = 1
MAX_LISTED = 300  # the newest this many show in the list
TITLE_CHARS = 80
SEARCH_CHARS = 20_000  # of each conversation's text, for finding it in the list
REPLACE_TRIES = 10
_ID = re.compile(r"[0-9a-f]{32}")
_IMAGE = re.compile(r"\d{1,5}-\d{1,3}\.png")  # a kept screenshot, in its conversation's folder: <turn>-<index>.png


def new_chat_id() -> str:
    return uuid.uuid4().hex


def history_dir() -> Path:
    return app_home() / "history"


def when_text(stamp: float, now: float | None = None) -> str:
    """When a conversation was last used, as a list of them says it: 14:05, Yesterday, Monday, 3 Mar, 3 Mar 2024
    (in English whatever the Windows language, like the rest of Sidelight)."""
    try:
        then = datetime.fromtimestamp(stamp)
        today = datetime.fromtimestamp(time.time() if now is None else now)
    except (OverflowError, OSError, ValueError):
        return ""
    days = (today.date() - then.date()).days
    if days <= 0:
        return f"{then.hour:02d}:{then.minute:02d}"
    if days == 1:
        return "Yesterday"
    if days < 7:
        return _DAYS[then.weekday()]
    return f"{then.day} {_MONTHS[then.month - 1]}" + (f" {then.year}" if then.year != today.year else "")


_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def group_for(stamp: float, now: float | None = None) -> str:
    """Which part of the list a conversation last used at ``stamp`` goes in: Today, Yesterday, Previous 7 days,
    Previous 30 days or Older."""
    try:
        days = (datetime.fromtimestamp(time.time() if now is None else now).date() - datetime.fromtimestamp(stamp).date()).days
    except (OverflowError, OSError, ValueError):
        return "Older"
    if days <= 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    if days < 7:
        return "Previous 7 days"
    return "Previous 30 days" if days < 30 else "Older"


@dataclass
class SavedAttachment:
    kind: str
    label: str
    image: str = ""  # the screenshot's file in the conversation's folder ("" when it wasn't kept)
    app: str = ""  # a screenshot's app and window title (a file's name), to show it as it was
    title: str = ""


@dataclass
class SavedTurn:
    role: str  # user | assistant
    text: str
    author: str = ""
    model: str = ""
    created: float = 0.0
    attachments: list[SavedAttachment] = field(default_factory=list)


@dataclass
class SavedChat:
    id: str
    title: str
    created: float
    updated: float
    turns: list[SavedTurn] = field(default_factory=list)


@dataclass(frozen=True)
class ChatSummary:
    id: str
    title: str
    updated: float
    messages: int
    author: str  # who answered last
    search: str = ""  # its title and messages, casefolded, for finding it in the list


def _clean(text: str, limit: int) -> str:
    return redact(" ".join(str(text).split()))[:limit]


def _label(attachment) -> str:
    return _clean(getattr(attachment, "short_label", "") or attachment.kind, 160)


def title_for(turns: list[Turn], texts: list[str] | None = None) -> str:
    """The conversation's name in the list: the first thing the user asked, else what they first showed. ``texts``:
    the turns' texts with secrets hidden already."""
    for index, turn in enumerate(turns):
        if turn.role == "user" and turn.text.strip():
            text = " ".join((texts[index] if texts is not None else redact(turn.text)).split())
            return text if len(text) <= TITLE_CHARS else text[: TITLE_CHARS - 1] + "…"
    for turn in turns:
        if turn.captures:
            return _label(turn.captures[0])
    return "Conversation"


def _retry(action):
    """Run ``action``; Windows refuses to replace or delete a file that's open elsewhere for a moment (an antivirus
    scan, the search indexer), so it's tried again a few times."""
    for attempt in range(REPLACE_TRIES):
        try:
            return action()
        except PermissionError:
            if attempt == REPLACE_TRIES - 1:
                raise
            time.sleep(0.02)
    return None


def _atomic_write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".history-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        _retry(lambda: os.replace(tmp, path))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _remove_tree(path: Path) -> None:
    if path.is_dir():
        with contextlib.suppress(OSError):
            _retry(lambda: shutil.rmtree(path))


# One at a time in this process: the list is read in the background while the chat saves and deletes, and Windows
# refuses to delete or replace a file another thread has open.
_LOCK = threading.RLock()


class ChatHistory:
    def __init__(self, folder: Path | None = None) -> None:
        self._folder = folder
        self._hidden: dict[str, tuple[int, str, str]] = {}  # turn id -> (redactor version, its text, with secrets hidden)

    @property
    def folder(self) -> Path:
        return self._folder or history_dir()

    def _file(self, chat_id: str) -> Path | None:
        return self.folder / f"{chat_id}.json" if _ID.fullmatch(chat_id or "") else None

    def _images(self, chat_id: str) -> Path:
        return self.folder / chat_id

    # ---- saving ------------------------------------------------------------------------------------------------------

    def save(self, chat_id: str, turns: list[Turn], *, screenshots: bool = False) -> None:
        """Save the conversation as it is now (written whole: a conversation is small). Without ``screenshots``,
        none of its screenshots stay on disk."""
        path = self._file(chat_id)
        if path is None or not turns:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        texts = self._hidden_texts(turns)
        saved_turns = []
        for number, (turn, text) in enumerate(zip(turns, texts, strict=True)):
            attachments = []
            for index, attachment in enumerate(turn.captures):
                saved = SavedAttachment(attachment.kind, _label(attachment))
                if isinstance(attachment, ScreenCapture):
                    saved.app = _clean(attachment.app, 120)
                    saved.title = _clean(attachment.window_title, 160)
                    if screenshots and attachment.image_png:
                        saved.image = self._keep_image(chat_id, f"{number}-{index}.png", attachment.image_png)
                attachments.append(saved)
            saved_turns.append(SavedTurn(turn.role, text, turn.author, turn.model, turn.created, attachments))
        chat = SavedChat(chat_id, title_for(turns, texts), turns[0].created, time.time(), saved_turns)
        body = json.dumps({"version": VERSION, **_as_dict(chat)}, ensure_ascii=False, indent=1).encode("utf-8")
        with _LOCK:
            _atomic_write(path, body)
            if not screenshots:
                _remove_tree(self._images(chat_id))

    def _hidden_texts(self, turns: list[Turn]) -> list[str]:
        """Each turn's text with secrets hidden. A turn's text doesn't change once it's in the chat, so the last save's
        work is used again (unless what gets hidden has changed): saving after each reply stays quick however long
        the conversation gets."""
        version = redactor.version
        known: dict[str, tuple[int, str, str]] = {}
        texts = []
        for turn in turns:
            cached = self._hidden.get(turn.id)
            hidden = cached[2] if cached and cached[0] == version and cached[1] == turn.text else redact(turn.text)
            known[turn.id] = (version, turn.text, hidden)
            texts.append(hidden)
        self._hidden = known  # only the conversation being saved
        return texts

    def _keep_image(self, chat_id: str, name: str, png: bytes) -> str:
        folder = self._images(chat_id)
        path = folder / name
        with _LOCK:
            folder.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                _atomic_write(path, png)
        return name

    # ---- reading -----------------------------------------------------------------------------------------------------

    def load(self, chat_id: str) -> SavedChat | None:
        path = self._file(chat_id)
        if path is None:
            return None
        try:
            with _LOCK:
                raw = path.read_bytes()
            return _chat(json.loads(raw.decode("utf-8")), chat_id)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            return None

    def summaries(self, limit: int = MAX_LISTED) -> list[ChatSummary]:
        """The kept conversations, the most recently used first."""
        if not self.folder.is_dir():
            return []
        files = []
        for path in self.folder.glob("*.json"):
            if _ID.fullmatch(path.stem):
                with contextlib.suppress(OSError):
                    files.append((path.stat().st_mtime, path))
        found = []
        for _mtime, path in sorted(files, reverse=True)[:limit]:
            chat = self.load(path.stem)
            if chat is not None:
                author = next((t.author for t in reversed(chat.turns) if t.role == "assistant" and t.author), "")
                text = "\n".join([chat.title, *(turn.text for turn in chat.turns)])[:SEARCH_CHARS].casefold()
                found.append(ChatSummary(chat.id, chat.title, chat.updated, len(chat.turns), author, text))
        return sorted(found, key=lambda summary: summary.updated, reverse=True)

    def turns(self, chat: SavedChat) -> list[Turn]:
        """The conversation as the chat had it, to carry on: screenshots that were kept come back as they were sent;
        anything else it had attached comes back by name."""
        turns = []
        for saved in chat.turns:
            captures: list = []
            for attachment in saved.attachments:
                capture = self._screenshot(chat.id, attachment)
                captures.append(capture or KeptAttachment(attachment.kind, attachment.label))
            turns.append(
                Turn(saved.role, saved.text, captures, saved.model, author=saved.author, created=saved.created)
            )
        return turns

    def _screenshot(self, chat_id: str, attachment: SavedAttachment) -> ScreenCapture | None:
        if not attachment.image or not _IMAGE.fullmatch(attachment.image):
            return None
        path = self._images(chat_id) / attachment.image
        try:
            with _LOCK:
                png = path.read_bytes()
        except OSError:
            return None
        image = QImage.fromData(png, "PNG")
        if image.isNull():
            return None
        return ScreenCapture(png, image.width(), image.height(), attachment.kind, app=attachment.app,
                             window_title=attachment.title)

    # ---- deleting ----------------------------------------------------------------------------------------------------

    def delete(self, chat_id: str) -> bool:
        path = self._file(chat_id)
        if path is None:
            return False
        with _LOCK:
            _remove_tree(self._images(chat_id))
            try:
                _retry(path.unlink)
            except FileNotFoundError:
                return False
        return True

    def delete_all(self) -> tuple[int, int]:
        """Delete every kept conversation; returns how many went and their size in bytes. One that can't be deleted
        (a file another program holds open) is left, and the rest still go."""
        if not self.folder.is_dir():
            return 0, 0
        count = size = 0
        for path in list(self.folder.glob("*.json")):
            if not _ID.fullmatch(path.stem):
                continue
            bytes_used = self._size(path.stem)
            try:
                if self.delete(path.stem):
                    count, size = count + 1, size + bytes_used
            except OSError as exc:
                log.warning("Could not delete %s from the history: %s", path.name, exc)
        self.drop_screenshots()  # any left without their conversation
        return count, size

    def drop_screenshots(self) -> None:
        """Delete the kept screenshots of every conversation (their names stay), e.g. once the user turns that off."""
        if not self.folder.is_dir():
            return
        for path in self.folder.iterdir():
            if path.is_dir() and _ID.fullmatch(path.name):
                with _LOCK:
                    _remove_tree(path)

    def prune(self, keep_days: int) -> int:
        """Delete conversations not used for ``keep_days`` days (0: keep them); returns how many went."""
        if keep_days <= 0 or not self.folder.is_dir():
            return 0
        cutoff = time.time() - keep_days * 86400
        gone = 0
        for path in list(self.folder.glob("*.json")):
            with contextlib.suppress(OSError):
                if _ID.fullmatch(path.stem) and path.stat().st_mtime < cutoff and self.delete(path.stem):
                    gone += 1
        if gone:
            log.info("Deleted %d conversation(s) older than %d days from the history", gone, keep_days)
        return gone

    def _size(self, chat_id: str) -> int:
        """Bytes a conversation takes, its screenshots included."""
        size = 0
        with contextlib.suppress(OSError):
            size += (self.folder / f"{chat_id}.json").stat().st_size
        images = self._images(chat_id)
        with contextlib.suppress(OSError):
            if images.is_dir():
                size += sum(f.stat().st_size for f in images.iterdir() if f.is_file())
        return size

    def stored(self) -> tuple[int, int]:
        """(conversations, bytes) kept now, screenshots included."""
        if not self.folder.is_dir():
            return 0, 0
        chats = [path.stem for path in self.folder.glob("*.json") if _ID.fullmatch(path.stem)]
        return len(chats), sum(self._size(chat_id) for chat_id in chats)


def _as_dict(chat: SavedChat) -> dict:
    return {
        "id": chat.id,
        "title": chat.title,
        "created": chat.created,
        "updated": chat.updated,
        "turns": [
            {
                "role": turn.role,
                "text": turn.text,
                "author": turn.author,
                "model": turn.model,
                "created": turn.created,
                "attachments": [vars(a) for a in turn.attachments],
            }
            for turn in chat.turns
        ],
    }


def _text(value, limit: int = 1_000_000) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _number(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _chat(data: dict, chat_id: str) -> SavedChat:
    """A saved conversation as read back; anything malformed is left out (a file edited by hand, say)."""
    if not isinstance(data, dict) or data.get("id") != chat_id:
        raise ValueError("not this conversation")
    turns = []
    for raw in data.get("turns") or []:
        if not isinstance(raw, dict) or raw.get("role") not in ("user", "assistant"):
            continue
        attachments = [
            SavedAttachment(
                _text(a.get("kind"), 40) or "region", _text(a.get("label"), 160), _text(a.get("image"), 80),
                _text(a.get("app"), 120), _text(a.get("title"), 160),
            )
            for a in raw.get("attachments") or []
            if isinstance(a, dict)
        ]
        turns.append(
            SavedTurn(
                raw["role"], _text(raw.get("text")), _text(raw.get("author"), 120), _text(raw.get("model"), 120),
                _number(raw.get("created")), attachments,
            )
        )
    return SavedChat(chat_id, _text(data.get("title"), TITLE_CHARS) or "Conversation", _number(data.get("created")),
                     _number(data.get("updated")), turns)
