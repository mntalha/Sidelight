Sidelight for macOS 12 or later: drag it to Applications, nothing else to install
================================================================================

A helper at the side of your screen that sees what you see: talk to it, take screenshots, point at things,
and it can show you where things go or do a task for you in an app.

INSTALL
  Drag Sidelight.app to your Applications folder (or ~/Applications), then open it from there.
  The app isn't notarized by Apple, so the first time macOS won't open it with a double-click: right-click it >
  Open > Open (on macOS 15: System Settings > Privacy & Security > "Open Anyway"). After that it opens normally.

  Sidelight has no Dock icon: it lives at the edge of your screen and in the menu bar (its icon there opens its menu).

GIVE IT THE PERMISSIONS IT ASKS FOR
  System Settings > Privacy & Security, turn on Sidelight under:
    Accessibility     to read and use other apps' windows (Do it, Fill, Show where, pointing, reading web pages)
    Screen Recording  to see other apps in screenshots (then quit and open Sidelight again)
    Microphone        for dictation (macOS asks the first time you dictate)
  Sidelight says which one a feature still needs, and opens System Settings there.

SIGN IN FOR GITHUB COPILOT MODELS
  Sign in once with the GitHub CLI (brew install gh, then gh auth login), or paste a fine-grained GitHub token that
  has only the "Copilot Requests" permission in Sidelight's Settings > Model (it's kept in your Keychain). Other
  providers (Azure OpenAI / Foundry, Anthropic, OpenAI, a local Ollama) are in Settings > Model too.

USE
  Ctrl+Option+Space  show / tuck away the panel        Ctrl+Option+R  take a screenshot
  Ctrl+Option+P      capture what's under the mouse    Ctrl+Option+F  fill the text box under the mouse
  Ctrl+Option+A      do a task in the window in front  Ctrl+Option+D  start / stop dictation
  Esc stops a task at once. Your earlier chats: the clock under the Sidelight logo on the panel's edge, or Cmd+H.

REMOVE IT
  Quit Sidelight (the X on its panel, or Quit Sidelight in its menu bar menu) and move Sidelight.app to the Trash.
  Your settings and chat history stay in ~/Library/Application Support/Sidelight, and keys in your Keychain
  (entries named Sidelight); delete them too if you want. To take back its permissions:
  tccutil reset All com.sidelight.desktop
