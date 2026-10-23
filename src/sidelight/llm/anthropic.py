"""Anthropic Messages API."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator

from sidelight.llm.base import ChatProvider, error_message, raise_for_response
from sidelight.llm.sse import iter_sse
from sidelight.llm.types import Message, ProviderError

API_VERSION = "2023-06-01"
MAX_TOKENS = 4096


class AnthropicProvider(ChatProvider):
    kind = "anthropic"

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise ProviderError("Anthropic needs an API key. Add it in Settings or set ANTHROPIC_API_KEY.")
        return {"x-api-key": self.api_key, "anthropic-version": API_VERSION, "content-type": "application/json"}

    def _base(self) -> str:
        return (self.settings.base_url or "https://api.anthropic.com").rstrip("/")

    def build_payload(self, messages: list[Message], model: str) -> dict:
        system = "\n\n".join(m.text for m in messages if m.role == "system" and m.text)
        conversation: list[dict] = []
        for message in messages:
            if message.role == "system":
                continue
            content: list[dict] = []
            if message.role == "user":  # Anthropic recommends images before the text that refers to them
                content += [
                    {"type": "image", "source": {"type": "base64", "media_type": img.mime, "data": img.b64()}}
                    for img in message.images
                ]
            content.append({"type": "text", "text": message.text or "(empty)"})
            if conversation and conversation[-1]["role"] == message.role:
                conversation[-1]["content"].extend(content)
            else:
                conversation.append({"role": message.role, "content": content})
        payload: dict = {"model": model, "max_tokens": MAX_TOKENS, "stream": True, "messages": conversation}
        if system:
            payload["system"] = system
        return payload

    def stream_chat(
        self, messages: list[Message], model: str, cancel: threading.Event | None = None
    ) -> Iterator[str]:
        if not model:
            raise ProviderError("No model selected. Pick one in the model menu or add one in Settings.")
        headers = {**self._headers(), "accept": "text/event-stream"}
        payload = self.build_payload(messages, model)
        with self.client.stream("POST", self._base() + "/v1/messages", json=payload, headers=headers) as response:
            raise_for_response(response)
            for event, data in iter_sse(response.iter_lines()):
                if cancel is not None and cancel.is_set():
                    return
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                kind = chunk.get("type") or event
                if kind == "content_block_delta":
                    delta = chunk.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        yield delta["text"]
                elif kind == "error":
                    raise ProviderError(error_message(chunk))
                elif kind == "message_stop":
                    return

    def list_models(self) -> list[str]:
        response = self.client.get(self._base() + "/v1/models", headers=self._headers(), params={"limit": 100})
        raise_for_response(response)
        return [str(item["id"]) for item in response.json().get("data", []) if item.get("id")]
