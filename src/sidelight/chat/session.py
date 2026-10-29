"""Conversation history and how screen captures become model input."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

from sidelight.capture.models import ScreenCapture
from sidelight.config import DEFAULT_QUESTION
from sidelight.llm.types import ImageInput, Message


@dataclass
class Turn:
    role: str  # user | assistant
    text: str
    captures: list[ScreenCapture] = field(default_factory=list)
    model: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    author: str = ""  # who wrote it, as the chat shows it (e.g. "Claude Sonnet 5")
    created: float = field(default_factory=time.time)


class ChatSession:
    def __init__(self) -> None:
        self.turns: list[Turn] = []

    def clear(self) -> None:
        self.turns.clear()

    def add_user(self, text: str, captures: list[ScreenCapture] | None = None) -> Turn:
        turn = Turn("user", text.strip(), list(captures or []))
        self.turns.append(turn)
        return turn

    def add_assistant(self, text: str, model: str = "", author: str = "") -> Turn:
        turn = Turn("assistant", text, model=model, author=author)
        self.turns.append(turn)
        return turn

    def build_messages(
        self,
        system_prompt: str,
        *,
        images_in_history: int = 3,
        include_ui_text: bool = True,
        max_ui_text_chars: int = 4000,
    ) -> list[Message]:
        """Provider-neutral messages. Only the last ``images_in_history`` user turns keep their images.

        Attachments are screenshots (:class:`ScreenCapture`, sent as images plus a description) or web pages
        (:class:`WebPage`, sent as text).
        """
        messages = [Message("system", system_prompt.strip())] if system_prompt.strip() else []
        image_turns = [
            i for i, turn in enumerate(self.turns) if turn.role == "user" and any(_has_image(c) for c in turn.captures)
        ]
        keep = set(image_turns[-images_in_history:]) if images_in_history > 0 else set()
        capture_number = 0
        for index, turn in enumerate(self.turns):
            if turn.role == "assistant":
                if turn.text.strip():
                    messages.append(Message("assistant", turn.text))
                continue
            attach = index in keep
            contexts = []
            for capture in turn.captures:
                capture_number += 1
                contexts.append(
                    capture.context_text(
                        capture_number,
                        include_ui_text=include_ui_text,
                        max_chars=max_ui_text_chars,
                        image_attached=attach,
                    )
                )
            question = turn.text or (DEFAULT_QUESTION if turn.captures else "")
            text = "\n\n".join(contexts) + "\n\n---\n" + question if contexts else question
            images = [ImageInput(c.image_png) for c in turn.captures if _has_image(c)] if attach else []
            messages.append(Message("user", text, images, key=turn.id))
        return messages

    def history_text(self, max_turns: int = 6, max_chars: int = 4000) -> str:
        """The last few turns as plain text (no screenshots or page text), e.g. as facts for filling a field."""
        lines = []
        for turn in self.turns[-max_turns:]:
            text = " ".join(turn.text.split())
            if text:
                lines.append(f"{'User' if turn.role == 'user' else 'Assistant'}: {text}")
        return "\n".join(lines)[-max_chars:]


def _has_image(attachment) -> bool:
    return bool(getattr(attachment, "image_png", b""))
