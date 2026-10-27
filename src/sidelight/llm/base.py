"""Base class shared by all providers."""

from __future__ import annotations

import json
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterator

import httpx

from sidelight.config import ProviderSettings
from sidelight.llm.types import Message, ProviderError

DEFAULT_TIMEOUT = httpx.Timeout(connect=15.0, read=180.0, write=60.0, pool=15.0)

_STATUS_HINTS = {
    401: "check the API key or sign-in",
    403: "access denied; check permissions for this model",
    404: "endpoint, model or deployment not found",
    429: "rate limited; try again shortly",
}


class ChatProvider(ABC):
    kind = ""

    def __init__(
        self,
        provider_id: str,
        settings: ProviderSettings,
        api_key: str | None = None,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self.provider_id = provider_id
        self.settings = settings
        self.api_key = api_key
        self._client = client

    @property
    def client(self) -> httpx.Client:
        if self._client is None:
            # No redirects: they would carry the API key (x-api-key / api-key) and the screenshots to another host.
            self._client = httpx.Client(timeout=DEFAULT_TIMEOUT, follow_redirects=False)
        return self._client

    @abstractmethod
    def stream_chat(
        self, messages: list[Message], model: str, cancel: threading.Event | None = None
    ) -> Iterator[str]:
        """Yield response text chunks as they arrive."""

    def list_models(self) -> list[str]:
        return list(self.settings.models)

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None


def raise_for_response(response: httpx.Response) -> None:
    """Turn an HTTP error (including from a streaming response) into a readable :class:`ProviderError`."""
    if response.is_redirect:
        target = response.headers.get("location", "")[:200] or "another address"
        raise ProviderError(
            f"HTTP {response.status_code}: the endpoint redirects to {target}. Sidelight doesn't follow redirects "
            "(your key would go along): put the final address in Settings."
        )
    if response.status_code < 400:
        return
    try:
        body = response.read().decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        body = ""
    message = error_message(body) or response.reason_phrase or "request failed"
    hint = _STATUS_HINTS.get(response.status_code)
    raise ProviderError(f"HTTP {response.status_code}: {message}" + (f" ({hint})" if hint else ""))


def error_message(body: str | dict) -> str:
    try:
        obj = json.loads(body) if isinstance(body, str) else body
    except ValueError:
        return body.strip()[:400]
    if isinstance(obj, dict):
        error = obj.get("error", obj)
        if isinstance(error, dict):
            return str(error.get("message") or error.get("code") or error)[:400]
        if isinstance(error, str):
            return error[:400]
    return str(obj)[:400]
