Sidelight for Windows 10 (2004 or later) and Windows 11
=======================================================

A helper at the side of your screen that sees what you see: talk to it, take screenshots, point at things,
and it can show you where things go or do a task for you in an app.

INSTALL
  1. Check that the zip is the one that was shared: in PowerShell, run
         Get-FileHash "$HOME\Downloads\Sidelight-<version>-win64.zip"
     (with your zip's name and folder). The hash should match the SHA-256 posted with the zip; if it doesn't, don't
     install it.
  2. Extract the whole zip (right-click > Extract All...).
  3. Double-click "Install Sidelight".
     It installs for you only (no administrator rights), adds Sidelight to the Start menu and the desktop,
     and starts it. Running it again updates Sidelight; your settings are kept.
  Or run app\Sidelight.exe straight from the extracted folder, without installing.

  Windows may say "Windows protected your PC" (the app isn't signed): click "More info", then "Run anyway".

SIGN IN FOR GITHUB COPILOT MODELS
  Sidelight uses your GitHub Copilot models. Sign in once with the GitHub CLI, using the GitHub account that has
  your Copilot license:
      winget install GitHub.cli
      gh auth login
  The safest way is a GitHub token that can only use Copilot: on github.com, Settings > Developer settings >
  Fine-grained tokens, give it just the "Copilot Requests" permission, and paste it in Sidelight's Settings > Model
  (it's kept in Windows Credential Manager). Your GitHub CLI sign-in works too, but its token can also reach your
  repositories. If the GitHub Copilot CLI isn't installed, the first start downloads the Copilot runtime (about
  140 MB, once), so Copilot can take a minute to be ready the first time.
  Other providers (Azure OpenAI / Foundry, Anthropic, or anything OpenAI-compatible such as OpenAI or a local Ollama)
  are in Settings > Model.

USE
  Ctrl+Alt+Space   show / tuck away the panel        Ctrl+Alt+R   take a screenshot
  Ctrl+Alt+P       capture what's under the mouse    Ctrl+Alt+F   fill the text box under the mouse
  Ctrl+Alt+A       do a task in the window in front  Ctrl+Alt+D   start / stop dictation
  Esc stops a task at once. Your earlier chats: the clock under the Sidelight logo on the panel's edge, or Ctrl+H.

UNINSTALL
  Settings > Apps > Sidelight > Uninstall (or "Uninstall Sidelight" in %LOCALAPPDATA%\Programs\Sidelight).
  It deletes any conversations Sidelight's Copilot runtime still kept on disk; your settings and chat history stay in
  %APPDATA%\Sidelight (Settings > Privacy > "Delete my history..." first, to delete the history too). A copy you ran
  from the extracted folder isn't installed: to remove it, close it and delete that folder.

SOMETHING NOT WORKING?
  In Sidelight: Settings > Privacy > "Save a support report..." puts its self-test and logs in one zip to send.
  Or open PowerShell (Start > type PowerShell) and run these three lines. They check every part of Sidelight and open
  the result in Notepad: send that file (sidelight-check.txt) with %APPDATA%\Sidelight\logs\sidelight.log.
      cd $env:TEMP
      Start-Process "$env:LOCALAPPDATA\Programs\Sidelight\Sidelight.exe" "--self-test sidelight-check.txt" -Wait
      notepad sidelight-check.txt
