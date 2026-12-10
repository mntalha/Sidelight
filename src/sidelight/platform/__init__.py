"""Platform integrations: what Sidelight needs from the operating system, on Windows, macOS and Linux.

``BACKEND`` names the operating system Sidelight runs on: "windows", "macos" or "linux".
"""

from __future__ import annotations

import sys

BACKEND = "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"
