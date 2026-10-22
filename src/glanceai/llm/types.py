"""Provider-neutral chat types."""

from __future__ import annotations

import base64
import struct
from dataclasses import dataclass, field


class ProviderError(RuntimeError):
    """A user-presentable error from a model provider."""


@dataclass
class ImageInput:
    data: bytes
    mime: str = "image/png"

    def b64(self) -> str:
        return base64.b64encode(self.data).decode("ascii")

    def data_url(self) -> str:
        return f"data:{self.mime};base64,{self.b64()}"

    def size(self) -> tuple[int, int] | None:
        """(width, height) read from a PNG header, if this is a PNG."""
        if self.data[:8] == b"\x89PNG\r\n\x1a\n" and len(self.data) >= 24:
            return struct.unpack(">II", self.data[16:24])
        return None


@dataclass
class Message:
    role: str  # system | user | assistant
    text: str
    images: list[ImageInput] = field(default_factory=list)
    key: str = ""  # stable identity of the conversation turn (lets stateful providers reuse a session)
