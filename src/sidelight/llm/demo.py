"""Offline demo provider: shows exactly what Sidelight would send to a real model."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator

from sidelight.llm.base import ChatProvider
from sidelight.llm.types import Message

CHUNK_DELAY_S = 0.012


class DemoProvider(ChatProvider):
    kind = "demo"

    def stream_chat(
        self, messages: list[Message], model: str, cancel: threading.Event | None = None
    ) -> Iterator[str]:
        for chunk in _chunks(self.compose(messages), 24):
            if cancel is not None and cancel.is_set():
                return
            time.sleep(CHUNK_DELAY_S)
            yield chunk

    @staticmethod
    def compose(messages: list[Message]) -> str:
        last = next((m for m in reversed(messages) if m.role == "user"), None)
        if last is None:
            return "Ask me something."
        sizes = [img.size() for img in last.images]
        image_line = ", ".join(f"{w}×{h}" for w, h in (s for s in sizes if s)) or "none"
        context = last.text.strip()
        if len(context) > 1800:
            context = context[:1800] + "\n…"
        return (
            "### Offline demo\n"
            "No model is connected yet, so here is exactly what Sidelight would send for this turn:\n\n"
            f"- **Images:** {len(last.images)} ({image_line})\n"
            f"- **Conversation turns:** {sum(1 for m in messages if m.role != 'system')}\n\n"
            f"```text\n{context}\n```\n\n"
            "Open **Settings → Model** to connect Azure OpenAI, OpenAI, Anthropic or a local Ollama model."
        )


def _chunks(text: str, size: int) -> Iterator[str]:
    for start in range(0, len(text), size):
        yield text[start : start + size]
