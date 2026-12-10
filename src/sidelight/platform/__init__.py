"""Platform integrations: what Sidelight needs from the operating system, on Windows, macOS and Linux.

``BACKEND`` names the operating system Sidelight runs on: "windows", "macos" or "linux".
"""

from __future__ import annotations

import sys

BACKEND = "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"

# How Sidelight names things of this system to the user.
OS_NAME = {"windows": "Windows", "macos": "macOS", "linux": "Linux"}[BACKEND]
COMPUTER = {"windows": "this PC", "macos": "this Mac", "linux": "this computer"}[BACKEND]
KEY_STORE = {"windows": "Windows Credential Manager", "macos": "your macOS Keychain", "linux": "your keyring"}[BACKEND]
DEFAULT_MIC = {"windows": "Windows default", "macos": "System default", "linux": "System default"}[BACKEND]
FILE_MANAGER = {"windows": "File Explorer", "macos": "the Finder", "linux": "your file manager"}[BACKEND]
TASK_MANAGER = {"windows": "Task Manager", "macos": "Activity Monitor", "linux": "your task manager"}[BACKEND]
TRAY = {"windows": "tray icon", "macos": "menu bar icon", "linux": "tray icon"}[BACKEND]
MIC_PRIVACY = {
    "windows": "Windows Settings → Privacy & security → Microphone",
    "macos": "System Settings → Privacy & Security → Microphone",
    "linux": "your system's sound settings",
}[BACKEND]
