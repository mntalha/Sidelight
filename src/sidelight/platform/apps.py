"""Which apps are browsers, and the names people know apps by.

On Windows an app is its executable ("msedge.exe"); on a Mac, its name as the Dock shows it ("Safari",
"Google Chrome"). Both are listed here, in lower case.
"""

from __future__ import annotations

BROWSERS = {
    "msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "arc.exe", "chromium.exe",
}
MAC_BROWSERS = {
    "safari", "safari technology preview", "google chrome", "google chrome beta", "google chrome canary", "chromium",
    "microsoft edge", "microsoft edge beta", "microsoft edge dev", "firefox", "firefox developer edition",
    "firefox nightly", "brave browser", "brave browser beta", "opera", "opera gx", "vivaldi", "arc", "orion",
    "zen", "zen browser", "librewolf", "waterfox", "duckduckgo", "dia",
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
    # macOS
    "code": "VS Code",
    "code - insiders": "VS Code Insiders",
    "google chrome": "Chrome",
    "microsoft edge": "Edge",
    "brave browser": "Brave",
    "microsoft word": "Word",
    "microsoft excel": "Excel",
    "microsoft powerpoint": "PowerPoint",
    "microsoft outlook": "Outlook",
    "microsoft teams": "Teams",
}


def is_browser(app: str) -> bool:
    return app.lower() in BROWSERS or app.lower() in MAC_BROWSERS


def app_label(app: str) -> str:
    """ "msedge.exe" -> "Edge"; unknown apps lose their ".exe"."""
    known = APP_NAMES.get(app.lower())
    if known:
        return known
    return app[:-4] if app.lower().endswith(".exe") else app
