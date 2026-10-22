"""What a screen capture carries into the chat: pixels plus context."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

from glanceai.geometry import Rect
from glanceai.platform.uia import PointedElement

KIND_LABELS = {
    "region": "Selected region",
    "freeform": "Freeform selection",
    "file": "Image file",
    "window": "Window",
    "screen": "Full screen",
    "element": "Pointed element",
    "clipboard": "Pasted image",
}


@dataclass
class ScreenCapture:
    image_png: bytes
    width: int
    height: int
    kind: str  # region | freeform | window | screen | element | clipboard | file
    rect: Rect | None = None  # physical pixels on the virtual desktop
    app: str = ""
    window_title: str = ""  # for kind == "file": the file name
    element: PointedElement | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    created: float = field(default_factory=time.time)

    @property
    def app_label(self) -> str:
        return self.app[:-4] if self.app.lower().endswith(".exe") else self.app

    @property
    def short_label(self) -> str:
        if self.kind == "file" and self.window_title:
            return self.window_title
        if self.element is not None:
            what = (self.element.leaf if self.element.leaf.name else self.element.target).label()
        else:
            what = KIND_LABELS.get(self.kind, self.kind.title())
        return f"{self.app_label} · {what}" if self.app_label else what

    def context_text(
        self, index: int, *, include_ui_text: bool = True, max_chars: int = 4000, image_attached: bool = True
    ) -> str:
        """Plain-text description sent to the model alongside the image."""
        kind = KIND_LABELS.get(self.kind, self.kind)
        if image_attached:
            lines = [f"[Screen capture {index}: {kind}, {self.width}x{self.height} px image attached]"]
        else:
            lines = [f"[Screen capture {index}: {kind}; image shown earlier in the conversation]"]
        if self.kind == "file":
            if self.window_title:
                lines.append(f'File name: "{self.window_title}"')
        elif self.app or self.window_title:
            lines.append(f'Application: {self.app or "unknown"}; window title: "{self.window_title}"')
        element = self.element
        if element is not None and include_ui_text:
            lines.append(f"The user pointed at: {element.leaf.label()}")
            if element.path:
                lines.append("UI path: " + " > ".join(element.path))
            if element.text_at_point:
                lines.append(f'Text under the pointer: "{element.text_at_point}"')
            if element.visible_text:
                lines.append(
                    "Visible text of the captured element (read via accessibility APIs, may be partial):\n<<<\n"
                    + element.visible_text[:max_chars]
                    + "\n>>>"
                )
        return "\n".join(lines)
