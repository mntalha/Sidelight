"""Which apps are browsers, and the names people know apps by."""

from __future__ import annotations

BROWSERS = {
    "msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "arc.exe", "chromium.exe",
}
APP_NAMES = {
    "msedge.exe": "Edge",
    "chrome.exe": "Chrome",
    "firefox.exe": "Firefox",
    "brave.exe": "Brave",
    "opera.exe": "Opera",
    "vivaldi.exe": "Vivaldi",
    "arc.exe": "Arc",
    "code.exe": "VS Code",
    "code - insiders.exe": "VS Code Insiders",
    "devenv.exe": "Visual Studio",
    "winword.exe": "Word",
    "excel.exe": "Excel",
    "powerpnt.exe": "PowerPoint",
    "outlook.exe": "Outlook",
    "olk.exe": "Outlook",
    "ms-teams.exe": "Teams",
    "explorer.exe": "File Explorer",
    "windowsterminal.exe": "Terminal",
    "notepad.exe": "Notepad",
}


def is_browser(app: str) -> bool:
    return app.lower() in BROWSERS


def app_label(app: str) -> str:
    """ "msedge.exe" -> "Edge"; unknown apps lose their ".exe"."""
    known = APP_NAMES.get(app.lower())
    if known:
        return known
    return app[:-4] if app.lower().endswith(".exe") else app
