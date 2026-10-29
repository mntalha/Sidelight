Sidelight for Windows 10 (2004 or later) and Windows 11: ready to run, nothing to install
===========================================================================================

A helper at the side of your screen that sees what you see: talk to it, take screenshots, point at things,
and it can show you where things go or do a task for you in an app.

RUN IT
  Double-click Sidelight.exe in this folder.
  Sidelight.exe needs the _internal folder next to it: it doesn't start on its own. To give Sidelight to someone,
  copy or zip this whole folder (right-click it > Send to > Compressed (zipped) folder), not just Sidelight.exe.
  Keep the folder somewhere of your own (Documents, say) rather than in Downloads.

  Windows may say "Windows protected your PC" (the app isn't signed): click "More info", then "Run anyway".

  To install it instead (Start menu, desktop shortcut, Settings > Apps), use Sidelight-<version>-win64.zip and the
  "Install Sidelight" in it.

SIGN IN FOR GITHUB COPILOT MODELS
  Sign in once with the GitHub CLI (winget install GitHub.cli, then gh auth login), or paste a fine-grained GitHub
  token that has only the "Copilot Requests" permission in Sidelight's Settings > Model. Other providers (Azure
  OpenAI / Foundry, Anthropic, OpenAI, a local Ollama) are in Settings > Model too.

USE
  Ctrl+Alt+Space   show / tuck away the panel        Ctrl+Alt+R   take a screenshot
  Ctrl+Alt+P       capture what's under the mouse    Ctrl+Alt+F   fill the text box under the mouse
  Ctrl+Alt+A       do a task in the window in front  Ctrl+Alt+D   start / stop dictation
  Esc stops a task at once. Your earlier chats: the clock under the Sidelight logo on the panel's edge, or Ctrl+H.

REMOVE IT
  Close Sidelight (the X on its panel) and delete this folder. Your settings and chat history stay in %APPDATA%\Sidelight.

SOMETHING NOT WORKING?
  In Sidelight: Settings > Privacy > "Save a support report..." puts its self-test and logs in one zip to send.
  Or open a terminal in this folder (right-click in it > Open in Terminal), run the line below and send the file it
  writes (sidelight-check.txt, in this folder) with %APPDATA%\Sidelight\logs\sidelight.log:
      Start-Process .\Sidelight.exe "--self-test sidelight-check.txt" -Wait
