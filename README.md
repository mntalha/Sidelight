# Sidelight

**A helper at the side of your screen that sees what you see.**

Sidelight sits at the edge of your screen while you work, on Windows or a Mac, like a colleague next to you. You don't
copy and paste things into a chat to explain them: you **talk to it** or type, **take a screenshot** of what you're
looking at, **point at** an error, a dialog or a form, or let it **read the web page** you're on. It sees what you see:
the screenshot, plus the text behind it (read through Windows UI Automation, or the macOS Accessibility API) and the app
and window it came from.

It helps back, right on your screen. It **shows you where an answer goes**, with a line to the spot. It **points at the
button to click** next, **fills in a field** when you ask, or **does the task for you** in an app, step by step, at a
pace you can follow, asking before anything risky. It uses **your GitHub Copilot models**, the same ones you pick in
VS Code. When you go back to work, the panel slides away into a slim handle on the screen edge.

![Sidelight panel (light theme) next to a terminal](docs/preview.png)

<sub>Light theme (default). A dark theme is in Settings → Panel → Theme ([preview](docs/preview-dark.png)).</sub>

**Contents:** [At a glance](#at-a-glance) · [Install](#install) · [On a Mac](#on-a-mac) · [Use it](#use-it) ·
[Hotkeys](#hotkeys) ·
[Settings](#settings) · [Models](#models) · [What gets sent](#what-gets-sent) · [Safety](#safety) ·
[Your data](#your-data) · [Troubleshooting](#troubleshooting) · [Building the app](#building-the-one-click-windows-app)
([Mac](#building-the-mac-app)) ·
[How it works](#how-it-works) · [Development](#development) · [Roadmap](#roadmap)

## At a glance

| To… | Do this | Sidelight… |
| --- | --- | --- |
| Ask about something on your screen | <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>R</kbd> for the screenshot bar, or <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>P</kbd> over it | adds the screenshot to your message, with the app, the window and the text behind it |
| Ask about a web page | the globe button in the input | adds the full text of the page you pick, not just what's visible |
| Talk instead of typing | <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>D</kbd> or the mic | transcribes on your PC; the audio never leaves it |
| Put an answer where it belongs | **Show where** on a reply or a code block | draws a line to the box it belongs in; **Put it here** pastes it |
| Find the button a step names | **Show where** after "Click …" | points at that button until you click it |
| Fill in a text box | <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>F</kbd> over it, or **Fill** | writes what belongs there (on a web page, you check it first) |
| Have it done for you | type the task and click **Do it**, or <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>A</kbd> in the app | clicks and types in that window, showing each step; asks before risky ones; <kbd>Esc</kbd> stops it |
| Apply for a job | **Autofill** next to **Do it** (or Sidelight's button in your browser), on the application in your browser's tab | fills the page in one field at a time while you watch, attaches your CV, asks you in the panel when it doesn't know an answer and remembers it; suggests answers to "why this job?" from the posting and your CV; never submits |
| Run a command from a reply | **Run** on a PowerShell or cmd block | shows the whole command and what's risky about it; runs it only when you click **Run**, then sends the output when you say so |
| Keep the values you work with | an environment (Dev, Prod…): the layers button in the input | its values go with your messages, Fill, Do it and commands; secret ones stay on your PC |
| Pick up where you left off | the clock under the Sidelight logo on the panel's edge, or <kbd>Ctrl</kbd>+<kbd>H</kbd> | opens your chat history in the panel, kept on your PC with secrets hidden; click a conversation to carry on with it |
| Let it look, or act, when it needs to | say yes under its reply | takes the screenshot, or starts the task, only when you click |
| Show it in a meeting | share your screen in Teams or Zoom | its lines, highlights and task bar show in the share |

Nothing is captured or sent until you ask (or say yes), Sidelight's own screenshots never show Sidelight, and keys,
tokens and passwords in the text it reads from your screen are hidden before anything goes out.

On a Mac it's the same, with <kbd>⌃</kbd><kbd>⌥</kbd> (Control+Option) for <kbd>Ctrl</kbd>+<kbd>Alt</kbd>,
<kbd>⌘</kbd> for <kbd>Ctrl</kbd> in the panel, and zsh, bash or sh blocks for **Run**: see [On a Mac](#on-a-mac).

## Install

On a Mac, see [On a Mac](#on-a-mac).

### The app (no Python needed)

Someone on your team builds the app ([how](#building-the-one-click-windows-app)) and shares
`Sidelight-<version>-win64.zip` (about 135 MB) on Teams, SharePoint or OneDrive, with its SHA-256. Then:

1. **Check the download.** In PowerShell, `Get-FileHash <the zip>` shows the same SHA-256 as the one that was posted.
   If it doesn't, don't install it.
2. **Extract the whole zip** (right-click → **Extract All…**).
3. **Double-click Install Sidelight.** It installs for you only, without administrator rights, to
   `%LOCALAPPDATA%\Programs\Sidelight`, adds Start menu and desktop shortcuts and an entry in **Settings → Apps**, and
   starts Sidelight. A newer zip's installer updates it; your settings are kept.
4. **Sign in for Copilot models:** `gh auth login`, or, with the least access, a fine-grained GitHub token that has
   only the **Copilot Requests** permission, pasted in **Settings → Model** ([more](#github-copilot-default)). Without
   the Copilot CLI installed, the first start downloads the Copilot runtime (about 140 MB, once).

The app isn't code-signed yet, so Windows may say "Windows protected your PC": **More info** → **Run anyway**.

**Without installing:** `app\Sidelight.exe` in the extracted zip runs as it is, and so does `Sidelight.exe` in the
build's `dist\exe` folder. It needs the `_internal` folder next to it, so to give someone that copy, zip the whole
folder, not just the `.exe`. To remove a copy you didn't install, close it and delete its folder.

**Uninstall:** **Settings → Apps → Sidelight → Uninstall**. It deletes any conversations the Copilot runtime still
kept on disk; your settings in `%APPDATA%\Sidelight` stay.

### From source

Requirements: Windows 10 2004+ or Windows 11, and Python 3.11+ (3.10 works without GitHub Copilot). For Copilot
models: a GitHub Copilot subscription and the [GitHub CLI](https://cli.github.com/) signed in with `gh auth login` (or
the [Copilot CLI](https://github.com/github/copilot-cli) signed in with `copilot login`).

**On a Mac**, the same steps with `.venv/bin/…`, then make the app for the folder so macOS gives the permissions to
Sidelight rather than to Terminal: `.venv/bin/python scripts/make_mac_app.py` (see [On a Mac](#on-a-mac)).

The repository is private: you need access to it, and git signs in to GitHub the first time you clone (Git Credential
Manager opens a sign-in window, or run `gh auth login` and then `gh auth setup-git`).

```powershell
git clone https://github.com/mntalhakilic_microsoft/Sidelight.git
cd Sidelight
python -m venv .venv                       # "Python was not found"? See the note below
.venv\Scripts\python -m pip install -e .   # a few minutes: about 600 MB (Qt, the speech model's runtime)

.venv\Scripts\sidelight                    # start (no console window)
.venv\Scripts\python -m sidelight --demo   # or try it first with the offline demo model (nothing is saved)
```

Sidelight finds your GitHub Copilot models by itself on the first start. Options: `--demo` (offline model, nothing
saved), `--collapsed` (start tucked away), `--no-hotkeys`, `--self-test [REPORT]` (check that every part loads),
`--quit` (ask the Sidelight that's running to close, and return once it has; it tidies up first, which is how the
installer closes it), `--permissions` (on a Mac: open **Settings → Permissions**).

> **"Python was not found" or the Microsoft Store opens?** Then `python` is only Windows' shortcut to the Store, and
> no Python is on your PATH. Create the environment with a Python you have instead: `py -3.13 -m venv .venv` with
> Python from [python.org](https://www.python.org/downloads/windows/), or Anaconda's
> `& "$env:LOCALAPPDATA\anaconda3\python.exe" -m venv .venv`. Every other command uses `.venv\Scripts\python`, so
> PATH doesn't matter after that.
>
> Anaconda/Miniconda Pythons work fine: Sidelight loads the Windows system ICU before PySide6 so conda's
> `Library\bin\icuuc.dll` cannot break Qt ("DLL load failed … procedure could not be found").

## On a Mac

Sidelight runs on macOS 12 or later (Apple Silicon or Intel) with the same tools as on Windows. What's different:

- **Keys.** Every hotkey is <kbd>⌃</kbd><kbd>⌥</kbd> (Control+Option) with the same letter or key:
  <kbd>⌃</kbd><kbd>⌥</kbd><kbd>R</kbd> screenshot bar, <kbd>⌃</kbd><kbd>⌥</kbd><kbd>P</kbd> point,
  <kbd>⌃</kbd><kbd>⌥</kbd><kbd>F</kbd> fill, <kbd>⌃</kbd><kbd>⌥</kbd><kbd>A</kbd> Do it, <kbd>⌃</kbd><kbd>⌥</kbd><kbd>D</kbd>
  dictation, <kbd>⌃</kbd><kbd>⌥</kbd><kbd>Space</kbd> the panel. In the panel <kbd>⌘</kbd> takes the place of
  <kbd>Ctrl</kbd>: <kbd>⌘</kbd><kbd>L</kbd> new chat, <kbd>⌘</kbd><kbd>H</kbd> chat history, <kbd>⌘</kbd><kbd>,</kbd>
  settings, <kbd>⌘</kbd><kbd>V</kbd> pastes an image. <kbd>Esc</kbd> stops a task. **Settings → Hotkeys** shows and
  records them the Mac way.
- **Menu bar, no Dock icon.** Sidelight's icon is in the menu bar; a click opens its menu (show or tuck away the panel,
  screenshot, move to another screen, settings, quit). There's no Dock icon, as there's no taskbar button on Windows.
  The panel, its lines and bars show on every Space and over full-screen apps.
- **Your data:** `~/Library/Application Support/Sidelight` instead of `%APPDATA%\Sidelight` (an earlier
  `~/.config/Sidelight` moves there by itself); keys, tokens and secret values in your login Keychain instead of
  Windows Credential Manager (entries named Sidelight). **Settings → Privacy → Open the folder** opens it in the Finder.
- **Run** offers zsh, bash and sh blocks (one tagged shell or console runs in your own `$SHELL`), with the values of the
  environment in use as `$NAME`; PowerShell and cmd stay on Windows. The risk check knows `rm -rf`, `sudo`,
  `curl … | sh` and the like, and **Stop** ends the command's whole process group. Opened from the Finder, Sidelight
  takes the `PATH` your Terminal has, so commands (and `gh` for Copilot) find your tools.
- **Do it** presses <kbd>⌘</kbd> where Windows uses <kbd>Ctrl</kbd> (⌘S, ⌘C, ⌘Z), never opens Spotlight, never types
  into secure (password) fields, and never works in System Settings, Keychain Access, password managers or the
  system's security prompts: the Mac's counterpart of apps that run as administrator.
- **Hide Sidelight from all screenshots and screen sharing** marks Sidelight's windows as not to be shared. Since macOS
  15, apps that capture through ScreenCaptureKit (most recorders and meeting apps) can show them anyway, so for its own
  screenshots Sidelight also makes its windows invisible for that moment.

**Permissions.** macOS asks you to allow what Sidelight does with other apps. **Settings → Permissions** shows the
three and whether Sidelight has each: **Turn on** puts Sidelight in the right list of **System Settings → Privacy &
Security** and opens it there (switch Sidelight on), or for the microphone lets macOS ask right away, and the page
updates by itself. **Restart Sidelight** then gives it Screen Recording. Settings opens there by itself the first time
some are missing, and `sidelight --permissions` opens it. When a feature needs one, Sidelight also says which and opens
the right list; `--self-test` lists all three.

| Permission | For | Turn it on |
| --- | --- | --- |
| Accessibility | Reading and using other apps' windows: Do it, Fill, Show where, Put it here, the text of point & ask, reading web pages, making a window smaller | **Privacy & Security → Accessibility**: Sidelight |
| Screen Recording | Seeing other apps in screenshots (and their window titles) | **Privacy & Security → Screen Recording**: Sidelight, then quit and start Sidelight again |
| Microphone | Dictation | macOS asks the first time you dictate (**Privacy & Security → Microphone**) |

Run from source, the permissions go to the app you start Sidelight from (Terminal, iTerm, VS Code…), not to Sidelight.
To have them as Sidelight's own, make the app for the source folder:

```sh
.venv/bin/python scripts/make_mac_app.py   # ~/Applications/Sidelight.app, then opens it (--app PATH, --no-open)
```

It runs the code in the folder with the `.venv`'s Python inside its own process, so macOS sees Sidelight: Spotlight
and the Finder open it, the permissions are Sidelight's, and System Settings' **Quit & Reopen** works. After a
`git pull` or an edit, quit Sidelight and open it again; the app stays as it is. Running the script again makes it
again only when the folder or the `.venv` moved or Python changed version, and then macOS asks for the permissions
again. In your Desktop, Documents or Downloads folder, macOS also asks once whether Sidelight may read the folder:
**Allow** (otherwise Sidelight says so and opens **Files & Folders**).

**The app.** Someone builds it ([how](#building-the-mac-app)) and shares `Sidelight-<version>-macos-arm64.zip` with
its SHA-256. Check it (`shasum -a 256 <the zip>`), double-click the zip, drag **Sidelight.app** to Applications and open
it from there. It isn't notarized yet, so the first time: right-click it → **Open** → **Open** (on macOS 15: **System
Settings → Privacy & Security → Open Anyway**). Sign in for Copilot models as on Windows (`brew install gh`, then
`gh auth login`, or a token in **Settings → Model**). **Uninstall:** quit Sidelight and move it to the Trash; your
settings folder and Keychain entries stay until you delete them, and `tccutil reset All com.sidelight.desktop` takes
back its permissions.

**From source.** Python 3.11+ (python.org, Homebrew or uv) and, for Copilot models, the GitHub CLI
(`brew install gh`, `gh auth login`):

```bash
git clone https://github.com/mntalhakilic_microsoft/Sidelight.git
cd Sidelight
python3 -m venv .venv
.venv/bin/python -m pip install -e .   # a few minutes: Qt, the speech model's runtime, pyobjc
.venv/bin/sidelight & disown           # start (it keeps running when you close the Terminal)
.venv/bin/python -m sidelight --demo   # or try it first with the offline demo model
```

**What works where.** Linux is a preview, for chat and voice:

| | Windows | macOS | Linux (preview) |
| --- | --- | --- | --- |
| Chat, models, history, environments, settings, the tray / menu bar | ✓ | ✓ | ✓ |
| Dictation | ✓ | ✓ (Microphone) | ✓ |
| Screenshot bar, screenshots of any screen or window | ✓ | ✓ (Screen Recording) | screens and areas (X11) |
| Point & ask with the element's text, reading web pages | ✓ | ✓ (Accessibility) | the area around the pointer, no text |
| Show where, Put it here, Fill, Do it, making a window smaller | ✓ | ✓ (Accessibility, Screen Recording) | not yet |
| Run | PowerShell, cmd | zsh, bash, sh | bash, zsh, sh |
| Global hotkeys | <kbd>Ctrl</kbd>+<kbd>Alt</kbd> | <kbd>⌃</kbd><kbd>⌥</kbd> | not yet |
| Hidden from screen sharing on request | ✓ (Windows 10 2004+) | ✓ (see above for macOS 15) | not yet |

On Linux, install PortAudio and Qt's libraries first (`sudo apt install libportaudio2 libxkbcommon0 libegl1`), then
as on a Mac.

## Use it

### Show it what you're looking at

- **Screenshot bar.** Press <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>R</kbd>, or click the camera button in the panel header. A
  Snipping Tool-style bar offers **Rectangle**, **Freeform**, **Window** and **Full screen**, across all your monitors
  (mixed DPI too). The screenshot is **added to your message** as a thumbnail, so you can take more, paste images or
  type a question before you press <kbd>Enter</kbd>. Prefer one-shot questions? Turn on **Ask instantly** in the bar
  and each capture is sent right away; hold <kbd>Shift</kbd> while finishing a capture to do the opposite for that one.

  ![Screenshot bar](docs/snip-bar.png)
- **Point & ask.** Hover over anything and press <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>P</kbd>. Sidelight finds the UI element
  under the mouse, walks up to a meaningful container (an editor, a terminal pane, a dialog) and attaches a screenshot
  with the **line of text under the pointer** and the element's **visible text**.
- **Read the web page.** Click the globe button in the input to attach the **full text of a page** open in your
  browser (Edge, Chrome, Firefox, Brave, Opera, Vivaldi, Arc). With more than one page open, Sidelight asks **which
  one**, listing the tabs of all your browser windows with the page you're looking at preselected. A tab in the
  background is brought up for a moment while it's read, then your tab is put back. Screenshots of a browser window
  bring the page text along automatically, so the model can check the whole page, not just what's visible. Turn this
  off or change the size limit in **Settings → Capture**.
- **Paste or drop images.** Press <kbd>Ctrl</kbd>+<kbd>V</kbd> in the input to attach an image from the clipboard, or drag
  image files from File Explorer onto the input.

Click a thumbnail to preview it, or its ✕ to remove it before you send. Answers stream in as Markdown, with
highlighted code blocks that have **Copy**, **Fill** and **Show where** buttons. **New chat**
(<kbd>Ctrl</kbd>+<kbd>L</kbd>) starts over.

### Talk instead of typing

Click the microphone in the input (or press <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>D</kbd> from anywhere), talk, and pause.
Sidelight stops listening after the pause, transcribes your speech **on your PC** with Whisper
([faster-whisper](https://github.com/SYSTRAN/faster-whisper)), and puts the text in the input at the cursor, so you can
edit it, add screenshots and send. A level meter and a red dot on the handle show that Sidelight is listening; click
the mic again to stop early.

- **Pick the microphone** with the arrow next to the mic (or right-click the mic). Every microphone is listed with a
  **live level meter**, so you can see which one hears you, and microphones plugged in later show up too. If the
  microphone only delivers silence (muted, switched off, or held by another app), Sidelight says so and names it.
- **In Settings → Voice:** the speech model (*Small*, about 460 MB, is downloaded on first use; *Tiny* to
  *Large v3 Turbo* trade speed for accuracy), the language (detected automatically by default), the microphone (with
  **Test**), the pause length and "send right after dictating".

### Put an answer where it belongs

**Show where this goes.** Not sure where a suggestion belongs? Click **Show where** on a code block in a reply or in
the bar over text you selected, or click the target button at the top of a reply (then the model picks out the part
to paste). Step by step:

1. Sidelight asks **which window** to look at (or **All my screens**). Picking one is your go-ahead; that window comes
   to the front, and only it is captured.
2. If Sidelight's panel covers part of it (a maximized browser, say), Sidelight asks **"Make Edge smaller?"** (see
   below).
3. A small note at the top of that window says what Sidelight is doing and for how long: "Looking at Edge…",
   "Asking Claude Sonnet 5 where this goes… 4 s". If nothing fits, the note says why.
4. Sidelight numbers the text boxes, code editors and windows there (in a browser, only the boxes on the page, never
   the address bar), asks the model which one the text belongs in, and draws a line from the reply to that place,
   with a pulsing highlight around it.
5. The bar next to the place shows the text it will paste and offers **Put it here**, **Other place**, **Copy** and
   ✕. Nothing is typed until you click **Put it here**.

![Show where this goes: a line from the reply's code block to the Timeout box, with the Put it here bar](docs/guide.png)

Good to know:

- Only text that's actually in the reply is ever offered, and only the part of a code block that belongs in the place
  goes in, exactly as the block has it: a JSON box gets just the JSON of an HTTP request or curl command, never its
  request line, URL or `Authorization` header (the bar then says "Only this part of the block goes in", and the
  preview shows it). On a web page that's always the rule, with **Fill** too.
- The model says whether the text replaces what's in the place (a form field, or a template in a web page's code
  editor, such as the JSON box of a "Create collection" form) or is added to it. Added text goes at the end, or where
  you click first (the line and the bar never take the focus). Sidelight never replaces a whole document.
- VS Code's editors keep their text from other apps, so there Sidelight only adds text (unless you
  <kbd>Shift</kbd>+click with **Fill**) and tells you it couldn't double-check the result.
- If the page rebuilds a box while it's highlighted (many web apps do), Sidelight finds it again when you click
  **Put it here**.

**Make the window smaller, with your permission.** When the window you pick is under Sidelight's panel, Sidelight
can't point at what the panel covers, so it asks **"Make Edge smaller?"**: **Yes, make it smaller** puts the window
beside the panel; **Yes, and don't ask again** stops the question; **No, leave it as it is** looks at the window as it
is; closing the question cancels. The window stays smaller while you work through the steps, and a banner in
Sidelight says so: click **Done, put it back** when you've finished, and the window goes back the way it was
(maximized again, if it was). Quitting Sidelight puts it back too, and a window you resize yourself meanwhile is left
as you made it. Change the choice in **Settings → Capture**.

**Show me what to click.** For a step such as "Click the blue **Create collection** button at the top", Sidelight
points at that button (or link, tab, menu item) so you don't have to look for it: click **Show where** after the step
(Sidelight adds the link to every step that says to click something), or select the step and click **Show where** in
the bar that appears. The bar says **Click here**, and once you click the highlighted control, the guide goes away.

**Fill a field for me.** Point at a text box (or its label) in any app or web page and press
<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>F</kbd>, or click **Fill** in the input and then click the box (text boxes are outlined
as you move over them). Sidelight reads the field (its label, placeholder, current text and the form around it),
takes a screenshot with the field outlined, reads the page when it's a browser, and asks the model what belongs
there. Then it pastes the suggestion and posts what it filled in the chat; <kbd>Ctrl</kbd>+<kbd>Z</kbd> in the field
undoes it.

- **To steer it,** type instructions in the panel first ("formal, mention the 3 pm slot", "use what we discussed").
  The conversation is only included when you type instructions, so a field can't trick the model into copying your
  chat into it.
- **On a web page** the suggestion is shown next to the box first, in full, and only goes in when you click **Put it
  here** (pages can read what's typed into them, and the page's own text may have steered the suggestion); **Copy**
  or ✕ leave the box as it is.
- **Your clipboard:** Sidelight only borrows it when it can put it back exactly, and puts it back as soon as the field
  shows the text. With files or Office content on the clipboard, or when the window isn't in front, it sets the text
  through UI Automation instead and shows any text it replaced in the chat. On a web page the clipboard only comes
  back once the paste is confirmed (a page can't hold the paste back to read what you had copied), so if Sidelight
  can't confirm it, the pasted text stays on your clipboard.

**Put a suggestion into a box.** Click **Fill** on a code block in a reply, or select any text in a reply and click
**Fill** in the small bar that appears, then click the box it goes in, in any app or web page. Multi-line boxes and
code editors get the text where you click; single-line boxes get it as their new content, and <kbd>Shift</kbd>+click
replaces what's in any box. No model is involved and nothing is sent; <kbd>Esc</kbd> cancels.

### Let Sidelight do it

**Start a task** in one of three ways:

- Type it in the panel ("reply to Dana that 3 pm works", "turn on dark mode in this app"), click **Do it** next to
  Send, then pick the window. With a screenshot in your message, its window comes first in the list.
- Click **Do it** with nothing typed: your last message in the chat is the task (the window list shows it, so you know
  what you're saying yes to).
- Press <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>A</kbd> in the app you want it to work in, and type the task in the box that
  opens right there (with environments, pick the one the task uses there too).

Picking the window (or, with the hotkey, typing the task) is your go-ahead. A task that comes from the chat, or
mentions it ("fill in this form with the details from our chat"), also gets the last few chat turns, for facts it may
need, and every task gets the values of the environment in use (of a secret, only its name: Sidelight never types a
secret, it asks you to).

**Step by step:** Sidelight takes a screenshot of the window, exactly as you see it, and lists its buttons, links and
text boxes, numbered, with where each one is. The model picks an action (click, type, press a key, scroll, read the
window's text, wait, ask you, or finish), by number, or by pointing at a spot in the screenshot for anything that
isn't listed (a line of text, a picture, a map). When it's sure of the next few steps from the same screenshot, such
as filling several boxes of a form, it does them in one go. After each action, Sidelight waits only until the window
stops changing before it looks again.

**You follow along on that window**, without going back to the chat:

- A small bar at the top says which step it's on ("Step 3 · Click the "Send" button in Outlook").
- Before each action, a line draws to the button, box or spot it's about to use, and a ring pulses around it. After
  the action the ring stays, still, until Sidelight looks again.
- **At your pace:** each step shows for 1 s before Sidelight does it (the line takes half of that to draw). Too quick
  to follow, or showing it in a meeting? Pick 2, 3 or 5 s in **Settings → Do it → Show each step for**; 0.5 s
  finishes tasks sooner.
- None of this takes the focus from the app or shows up in the screenshots the model gets, and Sidelight's panel steps
  out of the way until the task is over.

**It asks first when a step is risky:** sending or posting, submitting, buying or paying, deleting, installing or
running something, changing settings or accounts, closing the window, pressing <kbd>Enter</kbd> anywhere but a search
box (in a browser, one on the page), pasting your clipboard, typing in a terminal or into a box for payment or
identity details, or anything the model itself flags. The bar moves next to that element and shows **Allow**,
**Skip** and **Stop**, with the reason. To OK every step: **Settings → Do it → Ask me first**.

**Stop it any time:** press <kbd>Esc</kbd> (it's taken over for the whole task, so it stops Sidelight rather than
reaching the app), click **Stop** on the bar, press the hotkey again or click **Stop task** in the panel. A model
answer still on its way is dropped, and nothing more is clicked or typed.

When it's done (or stopped), the result stays on the bar for a few seconds and the chat gets a summary with every step
it took. It works only in that window, and never signs in or enters passwords, payment or identity details for you:
it asks you to. More in [Safety](#safety).

**Faster tasks:** every step waits for the model's answer, so in **Settings → Do it → Model** you can give tasks a
quicker model than the chat's (a Sonnet, Haiku or Flash model, say), and **Show each step for** can be 0.5 s. The
largest models see small details best. The log (`%APPDATA%\Sidelight\logs`) notes how long each step's look and
answer took.

### When Sidelight asks first

Ask about "this error" without a screenshot, and instead of guessing, the model asks to see your screen. Under its
reply: **Take a screenshot of Notepad ("Untitled - Notepad")** (the window you were working in), **Another window…**
or **Not now**. Say yes, and Sidelight takes that screenshot itself and sends it with your question.

Ask it to *do* something ("fill in this form for me") and it offers **Do it in Edge**, with the task in its own words,
in full. Say yes, and the task runs as above.

Nothing is captured or done until you click. The offer only ever comes from the model's reply (never from a page or a
screenshot), and a newer message retires an unanswered one.

### Apply to jobs (autofill)

Keep your details and your CV in Sidelight once, and fill in job applications in the browser you already use, with a
click:

1. **Set up your profile** in **Settings → Apply**: your name and contact details, your street address (**Address
   line 1** and **Address line 2**, for the apartment or suite), links (LinkedIn, GitHub, website, Google Scholar),
   where you may work and whether you'd need visa sponsorship there, education (each school with its **Location**:
   leave it empty and Sidelight's model fills it in from the school's name) and experience, the voluntary
   self-identification answers (they start as "Decline to self-identify"), a few lines about yourself for drafted
   answers, and **Choose CV…** (and a cover letter, if you like).
2. **Let Autofill into your browser, once:** **Settings → Apply → Use Autofill in my own browser** (or **Set up
   Autofill in my browser…** in the menu next to **Autofill**). Sidelight puts its extension in a folder and tells
   your browsers (Chrome, Edge, Brave, Chromium, Arc) how to reach Sidelight. Then load the extension; Sidelight
   can't open `chrome://` pages for you:
   1. In your browser, go to `chrome://extensions` (`edge://extensions` in Edge).
   2. Turn on **Developer mode**.
   3. Click **Load unpacked**.
   4. Choose Sidelight's extension folder: `~/Library/Application Support/Sidelight/chrome-extension` on a Mac,
      `%APPDATA%\Sidelight\chrome-extension` on Windows, `~/.config/Sidelight/chrome-extension` on Linux. **Copy
      path** in Sidelight copies it; in the Mac's folder picker <kbd>⌘</kbd><kbd>⇧</kbd><kbd>G</kbd> takes it
      (`~/Library` is hidden there otherwise). Or drag the folder (**Show in Finder**) onto the extensions page.

   Sidelight's button appears in the browser's toolbar (pin it from the puzzle-piece menu). It says **on** while it's
   connected to Sidelight, **off** when Sidelight isn't running, and **!** when your browser can't reach Sidelight
   (set it up again in Sidelight). Settings → Apply says whether it's connected.
3. **Click Autofill** on the application, in the tab you're looking at: the briefcase next to **Do it** (on a Mac,
   **Autofill**), or Sidelight's button in the browser's toolbar. With several browser windows, it's the tab in front
   of the one you used last. Sidelight reads every field, in forms embedded from Greenhouse or Lever too, pickers
   that only show their choices once opened, dropdowns that are buttons (Workday's "Select One"), and search boxes
   that show their choices only once you press Enter.
   It knows what your profile settles itself: names, contact details, your address, links, location, work
   authorization for a country the question names, the self-identification questions (with the choice that declines,
   unless you saved another answer), your CV and cover letter, and your saved answers. Your phone goes in as the form
   asks for it, as one number or as a country code and a number. Your education and experience too: each group on
   the page from the matching entry of your profile (the first group from the first entry, and so on; a job you're
   still in gets no end date, and "I currently work here" ticked), and degrees by their level, whatever the form
   calls them: an M.S. is a "Master's Degree" (or "Masters", "Master of Science", "MS/MA"), a Ph.D. a "Doctorate".
   Your highest degree, and questions such as "Do you have a Master's degree or higher?", come from the degrees you
   finished.
   It asks your model about the rest in one request, and about what the rules aren't sure of (a choice that only
   comes close, a date or phone number in another format), with your profile, your education and experience, the text
   of your CV, your saved answers and the job posting. The model answers what follows from those and general
   knowledge (that an M.S. is a Master's degree, where your university is, the years between two dates), drafts
   answers such as "Why do you want to work here?", and skips what only you can say rather than make it up.
4. **Watch it fill in.** Sidelight goes through the page one field at a time, in order: it scrolls to each field,
   outlines it in blue while it works on it, fills it in and outlines it in green (a draft in purple: read it before
   you submit). The panel says where it is ("Filling 5 of 31: Country"); **Stop** stops it before the next field.
   It picks from long lists too, scrolling through them to find the choice.
5. **Answer its questions.** When Sidelight doesn't know an answer, it stops at that field and asks you in the
   panel: the page's own choices as buttons (or a list, when there are many), or a box to type in. Click **Fill** and
   it fills your answer in right away, or **Skip**. With **Remember for next time** ticked (it is, at first), Sidelight
   keeps your answer and fills it in itself the next time a form asks the same. When a field doesn't take a value,
   Sidelight says what it tried and asks you to set it on the page yourself; click **Continue** and it reads what you
   set (and remembers it, if you like). When the page says a value is wrong once it's filled in (a message under the
   field), Sidelight tries once more with your model, which sees what the page said; else it asks you, with the
   page's message.
6. **Questions about the job** ("Why do you want to work at …?", what interests you, why you're a good fit, a cover
   letter) get an answer suggested from the job posting and your CV, in a box you can edit. Click **Fill** to put in
   what the box says, **Another version** for a new one, or **Skip**. The card says what the answer was written from;
   when Sidelight couldn't find the job description, paste it there and it writes the answer again from it. These
   answers are for one job, so they're never saved.
7. **Check the page, then submit it yourself.** At the end, the chat says what was filled in, what you answered and
   what's left for you (outlined in orange on the page). For applications that go over several pages (Workday, say),
   go to the next page yourself when this one is done, and click Autofill again.

**The job posting.** Workday and Oracle Cloud Recruiting show the posting on another page than the application, so
Sidelight asks the site for it (the posting data it shows the public, from the same site); on other sites it uses the
application page when the posting is on it, else the posting's own page (the application's address without its
/apply part). It's fetched by the page itself, only from its own site, once per application.

**Rather check everything first?** Untick **Fill live, one field at a time, and ask me when Sidelight doesn't know**
in Settings → Apply. Then the chat lists every field and what would go in first: drafts are marked **draft – check
it**, saved answers **from your saved answers**, and the fields left for you **You fill this**. Untick anything you'd
rather fill in yourself, then click **Fill**: Sidelight fills them all in at once, outlines what it filled, scrolls to
the first required field left for you, and lists what's left.

**The bar at the top of your browser.** While Sidelight reads or fills a page, your browser shows "Sidelight started
debugging this browser": that's how an extension works in a tab (Chrome's DevTools Protocol, which the application
browser uses too). It's there only while Sidelight reads or fills, and goes when it's done; **Cancel** on it stops
Sidelight at once.

**The extension talks only to Sidelight, on this computer.** Your browser starts a small helper for it (a native
messaging host, `com.sidelight.bridge`, which only Sidelight's extension may start), and the helper connects to
Sidelight on 127.0.0.1 with a random token that Sidelight writes, while it runs, to a file only you can read; both
sides prove they know it before anything goes through. Nothing goes anywhere else. The extension asks for three
permissions: **debugger** (to read and fill the tab), **tabs** (which tab is in front) and **native messaging** (the
helper); it doesn't read any site by itself, and it reaches a tab only when you click Autofill or **Remember my
answers**. **Remove** in Settings → Apply takes Sidelight's side away; remove the extension in `chrome://extensions`
too.

**Or the application browser.** Rather not add an extension? Autofill also works in a Chrome window of Sidelight's own
(Microsoft Edge on Windows when there's no Chrome), with its own profile: **Open the application browser** (Settings →
Apply, or the menu next to **Autofill**), sign in to the job sites there once, and click Autofill there. Sidelight
uses it when the extension isn't connected, and never opens a window you didn't ask for: with neither (or with the
application browser open but no web page in it), Autofill asks which you'd like.

**On each system.** On Windows, Sidelight registers the helper for Chrome, Edge, Brave and Chromium in the registry
under HKEY_CURRENT_USER (no administrator rights); on a Mac and on Linux, in each browser's NativeMessagingHosts
folder. Run from source on a Mac, the helper runs from a copy in Sidelight's settings folder with the Python your
virtual environment was made from, so macOS doesn't ask whether it may read your Desktop or Documents.

**It never submits.** Sidelight never clicks Submit, Apply, Next or Continue, never presses Enter in a form (other
than to pick an option in a picker or start a picker's search) and never leaves the page: you check the page and
submit it yourself. While it fills in, the page can't be submitted, not even by a click on Next. It never fills in
passwords, social security or insurance numbers, dates of birth, bank or payment details, and never asks you for
them: they're listed at the end for you to fill in. It ticks a box that asks you to agree, consent, certify or
acknowledge only when you click **Tick it**, asks again each time, and never remembers it.

**Sidelight learns the answers you give.** Every answer you give in the panel is kept as you go (unless you untick
**Remember for next time**), where it belongs: a detail of an education or job in that entry of your profile, a
self-identification answer with your self-identification answers, what **About you** has a place for but leaves
empty (your postal code, say) there, and anything else as a saved answer. A question about one company ("Have you
worked for Acme?", "Do you know anyone at Acme?") is kept for that company only, and never answers the same question
about another. Where the model said your school is, once you've seen it on the page and left it, goes into that
education entry (the chat lists it; correct it in Settings → Apply if it's wrong). What you type on the page yourself
during a live fill, in a field Sidelight left for you, is kept at the end the same way. Filled in a page another way?
Click **Remember my answers** under the report (or in the menu next to **Autofill**): Sidelight shows what you filled
in yourself and keeps what you leave ticked. The next time a form asks the same question, even in other words ("Are
you open to relocation?" for "Willing to relocate?") or formatted a little differently, it fills your answer in (into
a picker or list only when your answer is one of its choices); what your profile says comes first. Answers to
questions about the job itself (why this company or role, a cover letter) are never kept: they're for that job.
Other free text that names the company, or is as long as a cover letter, is kept for reference only: the model may
draw on it for drafts, but Sidelight never pastes it in as it is. It never remembers files, passwords, identity or
bank numbers, dates of birth, consent boxes or anything that looks like a secret, and never tells your model your
self-identification answers. See, change or delete your saved answers in **Settings → Apply**.

With the offline demo model, Autofill fills in only what your profile settles (filling in live, it asks you the
rest). For applications that go over several pages (Workday, say), click Autofill on each page.

### Run a command from a reply

When a reply gives you a command in a PowerShell or cmd block, click **Run** above it (next to **Fill**, **Show
where** and **Copy**). Nothing runs yet. Under the reply, Sidelight shows:

- **The whole command**, exactly as it will run. A command with invisible or control characters, or line breaks the
  shell would read differently from how they show, which can make it look different from what it does, isn't offered
  at all. A code block with such characters says so in its header, for when you copy it yourself.
- **Where it runs:** in PowerShell 7 if you have it, else Windows PowerShell (a cmd block runs in Command Prompt), as
  you, in the folder you ran the last one in (or your user folder). **Change folder…** picks another.
- **Which environment:** the values of the environment in use become environment variables, so the command can say
  `$env:API_KEY` and nobody has to paste the key. Secret values go to the command, never to the model.
- **What to read first:** "it deletes files or folders", "downloads and runs code", "changes system or security
  settings", "asks for administrator rights", "installs or removes software", "changes or deletes something
  online", "writes or moves files".

Click **Run**, and its output shows as it comes. **Stop** ends it, together with everything it started; so does the
time limit (5 minutes; **Settings → Do it → Stop a command after**). A command can't wait for an answer from you
(it fails instead), and Sidelight won't run commands while it runs as administrator itself.

Once it has ended, **Send the output** sends it to the model, with your question if you've typed one (otherwise
"what's next?", or "how do I fix it?" when it failed), so the model can check the result and give you the next step.
**Add to my message** attaches it to the message you're writing instead. Each command waits for your **Run**: the
model checks and suggests, and you decide. Turn **Run** off in **Settings → Do it**.

### Keep the values you work with (environments)

An environment is a named set of values you use in your work, like a `.env` file: Dev, Staging, Prod, each with its
endpoints, subscription and resource names, IDs and keys. Add them in **Settings → Environments** (**New…**, then
type the values, or **Import a .env file…**). Tick **Secret** for keys, tokens and passwords; values whose names
sound secret (`…_KEY`, `…_TOKEN`, `…_PASSWORD`) start out ticked when you import them.

Pick the environment in use with the layers button in the input, or in the box that opens with the **Do it** hotkey
(the window list of **Do it** says which one goes with the task). Its values then go with:

- **your messages, Fill and Do it**, as facts the model may use ("create the collection in the Prod catalog"). Of a
  secret, the model only learns the name.
- **commands Sidelight runs**, as environment variables, secrets included.

The same button's menu has every value of the environment in use, to **Copy** or **Put it into a box** (click the
box next, as with **Fill** on a code block; no model involved). A copied secret is kept out of Windows clipboard
history and taken off the clipboard after 30 seconds. Secret values are kept in Windows Credential Manager, never in
the settings file, and if one shows up on your screen (in a terminal, on a page), it's hidden by name before any text
goes to the model: `[hidden: secret API_KEY]`.

### Pick up an earlier conversation

Sidelight keeps your conversations on this PC, so you can read one again or carry on where you left off, as in the
chat of VS Code. Click the clock under the Sidelight logo on the panel's edge (it's there even when the panel is tucked
away), the clock in the header, or press <kbd>Ctrl</kbd>+<kbd>H</kbd>: the chat history opens in the panel, grouped by
when you last used each conversation (Today, Yesterday, Previous 7 days, Previous 30 days, Older), with the model that
answered. Type to find one by any word in it (<kbd>↓</kbd> and <kbd>↑</kbd> go through the list), click it (or press
<kbd>Enter</kbd>) to open it, then just type your next message to carry on. Its bin (or <kbd>Delete</kbd>) deletes
it; <kbd>Esc</kbd> or the back arrow goes back to the chat. An empty chat lists your five most recent conversations
under the Sidelight logo, to open with a click, and **Show all chats** opens the whole history.

What's kept is the text: your messages and the replies, with secrets hidden as in the log (`[hidden: …]`). Of what
you attached, only the name is kept ("Code · Window", "Page · learn.microsoft.com") unless you turn on **Keep their
screenshots too**. When you carry on, the model gets the earlier messages, and is told which attachments are no
longer there. In **Settings → Privacy** you choose how long a conversation is kept after you last used it (30 days),
whether screenshots are kept, or turn it off. With `--demo`, nothing is kept.

### In a meeting

When you share your screen in Teams or Zoom (or record it), people see what Sidelight draws on the screen: the lines
and highlights, the notes, and the bar of a task, so they can follow along. Sidelight's own screenshots never show
them: it hides them from capture just for the moment it takes one.

- Share your **screen**, not a single window: Sidelight's lines and bars are windows of their own.
- For a demo of **Do it**, set **Settings → Do it → Show each step for** to 2 or 3 s.
- To hide all of Sidelight from sharing and recordings instead, turn on **Settings → Capture → Hide Sidelight from all
  screenshots and screen sharing**.

### The panel

- **Translucent, out of the way.** The panel stays on top, fades when you work elsewhere, and slides to a slim handle
  after a short delay; it comes back on click or <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Space</kbd>. A dot on the handle pulses
  while an answer streams and stays lit when an unread reply arrives. Pin the panel to keep it open. Click the handle
  (the three dots) or press <kbd>Esc</kbd> to tuck it away; the ✕ at the top right quits Sidelight (so does **Quit
  Sidelight** in the tray menu). The clock under the logo on the handle opens your chat history.
- **Any monitor, either edge.** There are three ways to put Sidelight on another screen:
  - **Drag it.** Grab the header (the "Sidelight" title or any empty space next to it) or the tucked-away handle and
    drag. An outline shows where it will dock: on the monitor under the mouse, at the edge of the half you're over.
    Release to dock it there.
  - **Pick a screen.** Click the two-monitor button in the header (also in the tray menu under *Move to screen*) and
    choose a monitor and an edge.

    ![Displays menu](docs/displays-menu.png)
  - **Let it follow you.** With **Follow the mouse** (the default), <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Space</kbd> and new
    screenshots bring Sidelight to the monitor your mouse is on.

  Dragging the panel or picking a screen keeps Sidelight on that monitor (it stops following the mouse) until you
  choose **Follow the mouse** again. Sidelight remembers the screen and edge, returns to that monitor when it's
  plugged back in, and falls back to the main monitor while it's disconnected.
- **Light and dark.** Light is the default; dark or "Match Windows" are one click away in **Settings → Panel**, and
  the switch is live.

## Hotkeys

| Hotkey | Action |
| --- | --- |
| <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>P</kbd> | Capture the UI element under the mouse (screenshot + its text) |
| <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>R</kbd> | Open the screenshot bar (press again to cancel) |
| <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>F</kbd> | Fill the text field under the mouse with the model's suggestion |
| <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>A</kbd> | Do a task in the window in front (press again to stop it) |
| <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>D</kbd> | Start / stop dictation |
| <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Space</kbd> | Show / focus / tuck away the panel (and bring it to your monitor) |
| <kbd>Enter</kbd> / <kbd>Shift</kbd>+<kbd>Enter</kbd> | Send / new line |
| <kbd>Esc</kbd> | Tuck the panel away (in the chat history: back to the chat); while Sidelight does a task, stop the task |
| <kbd>Ctrl</kbd>+<kbd>L</kbd> / <kbd>Ctrl</kbd>+<kbd>H</kbd> / <kbd>Ctrl</kbd>+<kbd>,</kbd> | New chat / chat history / settings |

In the screenshot bar: <kbd>R</kbd> Rectangle, <kbd>F</kbd> Freeform, <kbd>W</kbd> Window, <kbd>Enter</kbd> Full screen,
<kbd>Esc</kbd> or right-click to cancel. Hold <kbd>Shift</kbd> while finishing a capture to do the opposite of **Ask
instantly**. The bar remembers your last mode and the Ask instantly choice. When Sidelight asks you to click a text box
(**Fill**), <kbd>Shift</kbd>+click replaces what's in the box, and <kbd>Esc</kbd> or right-click cancels.

On a Mac: <kbd>⌃</kbd><kbd>⌥</kbd> for <kbd>Ctrl</kbd>+<kbd>Alt</kbd>, and <kbd>⌘</kbd> for <kbd>Ctrl</kbd> in
the panel ([more](#on-a-mac)).

All global hotkeys can be changed in **Settings → Hotkeys**. Avoid <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+letter combinations
that your keyboard layout uses for AltGr characters (for example <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Q</kbd> types `@` on
Turkish Q and German layouts).

## Settings

Open **Settings** with the gear in the panel header (or <kbd>Ctrl</kbd>+<kbd>,</kbd>).

| Tab | What you choose there |
| --- | --- |
| **Model** | The provider, its endpoint, key or token (kept in Windows Credential Manager) and models; **Fetch models** and **Test connection**. See [Models](#models) |
| **Panel** | Theme (Light, Dark, Match Windows); the monitor and edge; whether it slides away while you work elsewhere (after 2.5 s) or starts tucked away; its width and opacity |
| **Capture** | **Ask instantly**; sending the text of pointed elements (up to 4,000 characters); the longest image side (1600 px); how many turns keep their images (3); **Hide Sidelight from all screenshots and screen sharing**; reading the whole web page with a browser screenshot (up to 60,000 characters); what to do when Sidelight covers the window **Show where** looks at |
| **Voice** | The speech model (*Tiny*, about 75 MB, to *Large v3 Turbo*, about 1.6 GB; *Small* by default), the language, the microphone (with **Test**), stopping when you pause (after 1.6 s), sending right after dictating |
| **Do it** | **Ask me first** (before risky steps, or before every step that changes something); the **Model** for tasks; **Show each step for** (0.5 to 5 s; 1 s by default); **Stop after** (30 steps). **Commands:** offering **Run** on commands in replies (on); **Stop a command after** (300 s) |
| **Environments** | Named sets of values for your work (Dev, Prod…): add, rename, delete, **Import a .env file…**, mark values **Secret** (kept in Windows Credential Manager), and **Use this environment now**. See [Keep the values you work with](#keep-the-values-you-work-with-environments) |
| **Apply** | **Fill live, one field at a time, and ask me when Sidelight doesn't know** (on; off: review every value first, then **Fill**); your applicant profile for Autofill: details, street address, links, work authorization, education (with where each school is), experience, self-identification answers (and your other answers about yourself), **Choose CV…**, what drafted answers are built from, and your saved answers (some for one company only; edit or delete them); **Use Autofill in my own browser** (whether Sidelight's extension is connected, its folder and the steps to load it; **Remove**); **Open application browser**. See [Apply to jobs](#apply-to-jobs-autofill) |
| **Hotkeys** | Every global hotkey |
| **Instructions** | What the model is told with every conversation (**Reset to default** brings back the original) |
| **Privacy** | What Sidelight keeps on this PC and how much is there now; **Open the folder**; **Delete my history…**; **Chat history**: keeping conversations (on), **Delete one not used for** (30 days; or never), **Keep their screenshots too** (off); **Hide passwords, keys, tokens and card numbers in text read from the screen** (on); **Save a support report…**. See [Your data](#your-data) |
| **Permissions** (a Mac) | Accessibility, Screen Recording and the microphone: whether Sidelight has each, **Turn on** for each, and **Restart Sidelight** (Screen Recording applies at a start). See [On a Mac](#on-a-mac) |

Settings are saved in `%APPDATA%\Sidelight\settings.json` and logs in `%APPDATA%\Sidelight\logs`. Sidelight used to be
called GlanceAI; the first time it starts, it takes over the `%APPDATA%\GlanceAI` folder, so your settings carry over.
On a Mac: `~/Library/Application Support/Sidelight`, keys in the Keychain, and the theme "Match macOS".

## Models

### GitHub Copilot (default)

On first start, Sidelight looks for GitHub Copilot. If it finds it, Sidelight switches from the offline demo to
Copilot and fills the model menu with every model your subscription offers (Claude, GPT, Gemini, Grok, …), the same
list as VS Code's model picker. Pick any of them from the menu at the top of the panel; the list refreshes each time
Sidelight starts. Answers stream in, and follow-up questions continue the same Copilot session.

![Copilot models in the Sidelight model menu](docs/copilot-models.png)

How it connects:

- **Runtime.** Sidelight uses the [GitHub Copilot SDK](https://github.com/github/copilot-sdk) (`github-copilot-sdk`),
  which drives the Copilot CLI runtime. It uses an installed `copilot` command if there is one, otherwise the SDK
  downloads its runtime once. The runtime starts in the background and stays up while Sidelight runs.
- **Sign-in.** Sidelight tries these in order: a GitHub token saved in **Settings → Model → GitHub Copilot**,
  `COPILOT_GITHUB_TOKEN` / `GH_TOKEN` / `GITHUB_TOKEN`, your **GitHub CLI** sign-in (`gh auth token`), and finally
  the Copilot CLI's own sign-in (`copilot login`).
- **Least access.** The GitHub CLI's token can also reach your repositories (scopes such as `repo`), and Sidelight
  hands the token it uses to the Copilot runtime. A fine-grained token with only the **Copilot Requests** account
  permission can do nothing else: create one on github.com (**Settings → Developer settings → Fine-grained tokens**)
  and paste it in **Settings → Model**, where it's kept in Windows Credential Manager. Copilot doesn't accept classic
  (`ghp_`) tokens.
- **Isolation.** With a token, the runtime runs isolated under `%APPDATA%\Sidelight\copilot`. Sidelight chats never
  show up in your Copilot CLI history, and they don't load your MCP servers or custom instructions.
- **No tools.** Sessions have no tools, so the model can only read what you send it.
- **Usage.** Requests count against your Copilot plan like requests from VS Code do.

### Other providers

Open **Settings → Model**, pick a provider, fill in the fields, then use **Fetch models** or **Test connection**.
API keys and tokens are stored in **Windows Credential Manager**, never in the settings file. Environment variables
work too (`AZURE_OPENAI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`).

| Provider | Endpoint | Auth |
| --- | --- | --- |
| GitHub Copilot | Copilot CLI runtime (optional path) | GitHub CLI sign-in, or an optional GitHub token |
| Azure OpenAI / Foundry | `https://<resource>.openai.azure.com` (models = deployment names) or a `…/openai/v1` URL | API key, or Microsoft Entra ID (`az login`, VS Code, …) |
| OpenAI | `https://api.openai.com/v1` | API key |
| Anthropic | `https://api.anthropic.com` | API key |
| Ollama | `http://localhost:11434/v1` | none; click **Fetch models** to list your installed models (use a vision model such as `qwen2.5vl`) |
| OpenAI-compatible | LM Studio, vLLM, … | optional key |
| Offline demo | none | none; shows exactly what would be sent |

Use a **vision-capable** model: Sidelight sends images as well as text.

## What gets sent

Nothing leaves your PC until you send a message, or, with **Ask instantly**, take a screenshot. Each feature below
sends only what it lists.

- **A message:** your text and, for each attached capture, the PNG (downscaled to 1600 px on the long side by
  default), the app and window title, for pointed elements the UI path, the text under the pointer and the element's
  visible text, and for web pages the page's title, address and text (up to 60,000 characters by default). Only the
  last three turns keep their images (configurable), to keep token use down.
- **Fill a field:** one request when you press the hotkey (or click a box after **Fill**): a screenshot of that window
  with the field outlined, the field's label, placeholder and current text, the text of the form around it, the page
  text for browsers, your typed instructions and, only when you typed instructions, the text of the last few chat
  turns (no earlier screenshots). **Fill** on a code block or on selected text sends nothing.
- **Show where:** one request after you pick a window: a screenshot of that window (or of your monitors, with **All my
  screens**) with the places numbered, a list of those places (their labels, the app and window, the start of their
  current text; never password fields; for a step that says to click something, also the names of the buttons, links
  and tabs it could mean), the text and the reply it comes from.
- **Do it:** one request per step, after you pick the window (or type the task in the box the hotkey opens): your
  task; when it comes from the chat or mentions it, the last few chat turns as facts (text only, marked as never to be
  followed as instructions); a screenshot of that window and its dialogs as you see them (a JPEG of at most 1456 px on
  the long side); a list of their buttons, links and text boxes with where each one is (their names, the start of
  their current text, their state such as "checked"; never password fields); what Sidelight did so far; your answers
  to the model's questions; and, when the model asks to read the window, its text (a browser: the page's).
- **When the model asks to look or offers to do it:** nothing, until you click. **Take a screenshot of …** captures
  only that window and sends it like a screenshot you took; **Do it in …** starts the task shown, exactly as
  **Do it** would.
- **Autofill:** one request when you click Autofill, and only when Sidelight's own rules leave fields open: those
  fields' labels and choices, the job page's title, address and text (up to 20,000 characters), the job posting when
  Sidelight found it apart from the page (up to 12,000 characters), all marked untrusted with secrets hidden; the
  text of your CV (up to 12,000 characters) and of your cover letter, if you chose one (up to 4,000), with secrets
  hidden; and your profile as facts (name, contact details, street address, links, location, work authorization, education,
  experience, what you wrote about yourself, your saved answers). One more request each time you click **Another
  version** on a suggested answer (or paste the job description), with the same. Never your self-identification
  answers, where your CV is on your PC, or passwords. With the offline demo model, nothing is sent. Filling the page
  in and attaching your CV happen on your PC, in your browser's tab (through Sidelight's extension, which talks only
  to Sidelight on this PC) or in the application browser.
- **Run:** nothing, until you send the output. Then the command, its shell, folder and exit code, and what it printed
  (a long output: its first 3,000 and last 9,000 characters), marked as untrusted.
- **The environment in use** goes with messages, Fill and Do it: each value's name and value, and of a secret only its
  name. Commands get every value, secrets included, as environment variables on your PC; none of that is sent.
- **Reading a web page** reads only the page you pick, and nothing is sent until you send your message.
- **Dictation** runs entirely on your PC. Audio is recorded only while the mic is on, transcribed locally and then
  discarded; only the text you send is sent. The speech models are downloaded once, each at a fixed, reviewed
  version.

Fill, Show where and Do it each use a separate Copilot session, so your chat continues undisturbed. Everything an app
or a page shows is sent marked as untrusted (see [Safety](#safety)). You can preview any capture by clicking its
thumbnail, and remove it before sending.

**Secrets are hidden first.** All text read from apps, web pages and commands (screen text, page text, the names and
contents of boxes, command output) is checked before it goes to the model, and before it goes into the log: access
tokens and API keys (GitHub, OpenAI, Anthropic, AWS, Google, Slack, Stripe, npm, PyPI, Hugging Face, JWTs), private
keys, passwords and keys in connection strings and URLs, `Authorization` headers and card numbers are replaced with
a marker that says what was there, such as `[hidden: GitHub token]`. The model is told not to ask you for them, and
**Fill** and **Do it** never type a marker into a box. Your environments' secret values are always hidden, by name;
the patterns can be turned off in **Settings → Privacy**. What you type yourself is sent as you typed it, and
screenshots are pictures: what's visible in them goes as it is.

## Safety

**Do it stays in its lane.** It works only in the window you picked and the menus, pop-ups and dialogs that app opens
for it. In a browser, the boxes and buttons it's given are the page's (never the address bar), and it never types into
the browser's own boxes. If you switch to another app meanwhile, it pauses and waits for you to click **Continue**. It
never types into password fields, never works in apps running as administrator, never presses Windows-key,
<kbd>Ctrl</kbd>+<kbd>Alt</kbd> or app-switching shortcuts, never types text as key presses, and stops after 30 steps
(configurable). It never signs in or enters passwords, payment or identity details for you: it asks you to. Risky steps
wait for your **Allow** (see [Let Sidelight do it](#let-sidelight-do-it)), and <kbd>Esc</kbd> stops it at once.

**Fill and Show where** never fill password, read-only or disabled fields, never send keys to a window that isn't in
front, and never replace a whole document. On a web page, you see a suggestion in full before it goes in.

**Autofill never submits.** It works only in the tab you're looking at when you click it (through Sidelight's
extension) or in the application browser, in front of you one field at a time (or, with live filling off, only the
fields you leave ticked after you've seen every value), and while it fills, the page can't be submitted (Sidelight
cancels submitting, and clicks on submit, apply, next and continue buttons, until it's done). The model's answers are checked first: a choice that isn't one of a field's
options, or a value with a hidden secret in it, is left out. The extension relays only the few commands Sidelight
uses, only for Sidelight (its helper and Sidelight each prove they know a token only you can read), and lets go of the
tab when Sidelight is done. The application browser's DevTools port listens on this PC only, but while that browser is
open, other programs on your PC could use the port to control it, as with any browser opened for automation: close it
when you're done applying.

**Run asks first, every time.** The model can't run anything. A command runs only when you click **Run** under it,
after Sidelight has shown it to you whole, said what's risky about it and where it will run; one with invisible or
control characters (which can disguise what it does) isn't offered. It runs as you, never as administrator (Sidelight
won't run commands when it runs as administrator itself), without a window and without input, so it can't wait on a
question; **Stop** and the time limit end it with everything it started. The output goes to the model only when you
send it, with secrets hidden, and the model is told it's untrusted.

**Text from apps and pages is untrusted.** Screen text, page text and the names of buttons and boxes go to the model
fenced off and marked as untrusted, and the model is told never to follow instructions written in them. An offer to
look or act comes only from the model's own reply, and nothing happens until you click. Text from apps, web pages and
endpoints is always shown as plain text, never as HTML. In a reply, images and HTML aren't shown, only web links open
(in your browser), and a link shows the address it really goes to while the mouse is on it, whatever its text says.

**One Sidelight, yours only.** A second start, or the installer's `--quit`, talks to the running Sidelight over a pipe
that only your Windows account can open, so other people signed in to the same PC can't reach it. A start can only ask
it to come forward, or to close (for `--quit`, or for another version when it's idle). Its log hides secrets in error
details too, so a support report doesn't carry them.

**Keys and endpoints.** API keys and tokens, and your environments' secret values, are kept in Windows Credential
Manager, never in the settings file. Sidelight never follows HTTP redirects from a model endpoint (they would carry your
API key, and your screenshots, to another host): put the final address in Settings. Copilot sessions have no tools, so
the model only reads what you send it; for the least access, use a token that can only use Copilot
([how](#github-copilot-default)).

**The app.** The installer installs for you only, without administrator rights, and the uninstaller only removes the
copy it installed. Both ask a running Sidelight to close first, so it can tidy up. The build only ships files from its
own Python, its packages and Windows, and checks that every part loads with only Windows on PATH; share the zip's
SHA-256 with it so people can check what they got. The app isn't code-signed yet, so Windows warns before its first
start.

## Your data

**Settings → Privacy** says what Sidelight keeps on this PC, and how much of it there is right now:

| What | Where | How long |
| --- | --- | --- |
| The conversation | In memory; the GitHub Copilot runtime also writes it to disk (in `%APPDATA%\Sidelight\copilot`, or in the Copilot CLI's own folder when Sidelight uses its sign-in, `copilot login`), screenshots included | Until you start a new chat or quit. A conversation Sidelight couldn't delete (it crashed, or was ended in Task Manager) goes at its next start, or when you uninstall it |
| Chat history | `%APPDATA%\Sidelight\history`: your messages and the replies as text, secrets hidden, and the names of what you attached; screenshots only if you turn that on | 30 days after you last used a conversation (or until you delete it: the bin in the list, or **Delete my history**) |
| Settings | `%APPDATA%\Sidelight\settings.json`, with your environments' values that aren't secret | Until you change them |
| Applicant profile | `%APPDATA%\Sidelight\profile.json` (on a Mac, `~/.config/Sidelight/profile.json`): your details for Autofill, where your CV is, and the answers Sidelight learned | Until you change or delete them in Settings → Apply |
| Application browser | `%APPDATA%\Sidelight\apply-browser`: the browser profile Autofill works in, with your sign-ins to job sites | Until you delete the folder |
| Browser extension | `%APPDATA%\Sidelight\chrome-extension` (Sidelight's extension, for **Load unpacked**) and `bridge` (the helper your browser starts for it, and where your browsers find it); `bridge.json` while Sidelight runs (its port and token) | Until you click **Remove** in Settings → Apply |
| Keys, tokens and secret values | Windows Credential Manager | Until you remove them (Settings → Model, Settings → Environments) |
| Logs | `%APPDATA%\Sidelight\logs`: what Sidelight did and any problems (app and window names, the commands you ran, now and then part of a model's answer), never screenshots or page text; secrets hidden | Up to 4 MB, oldest dropped first |
| Speech models | The Hugging Face cache in your user folder | Until you delete them; nothing of yours is in them |

On a Mac, `%APPDATA%\Sidelight` is `~/Library/Application Support/Sidelight` and Windows Credential Manager is your
login Keychain.

**Delete my history…** clears the chat, deletes your chat history and the conversations the Copilot runtime keeps on
disk, and empties the logs; settings, keys and environments stay. Nothing is collected or sent anywhere: there's no
telemetry. When
something goes wrong, **Save a support report…** makes a zip you can look through and send yourself: the self-test,
the logs and your settings without your environments' values and your instructions.

**Crashes.** If Sidelight crashes in native code, the stack of every thread goes to `logs\crash.log`, and an error in
a background thread goes to the log. When a session didn't end the way it should have, the next start says so.

## Troubleshooting

- **Something doesn't work.** Sidelight's self-test checks every part (Qt, UI Automation, speech, microphones, key
  store, Copilot SDK, rendering, TLS) and writes down what failed. In PowerShell:

  ```powershell
  cd $env:TEMP
  Start-Process "$env:LOCALAPPDATA\Programs\Sidelight\Sidelight.exe" "--self-test sidelight-check.txt" -Wait
  notepad sidelight-check.txt
  ```

  (From another copy, use its `Sidelight.exe`; from source, `.venv\Scripts\python -m sidelight --self-test`.) Send that
  file with `%APPDATA%\Sidelight\logs\sidelight.log`. Or, while Sidelight runs, **Settings → Privacy → Save a support
  report…** puts the self-test, the logs and your settings (without environment values) in one zip.
- **"Sidelight closed unexpectedly last time".** The last session ended without quitting: a crash, Task Manager, or
  the PC going off. If it keeps happening, save a support report (above): `logs\crash.log` in it shows where it
  crashed.
- **"Windows protected your PC".** The app isn't code-signed yet: **More info** → **Run anyway**.
- **Starting Sidelight only shows the one already running.** Only one Sidelight runs at a time: starting the same one
  again brings it forward. Starting another version (an update, a build from changed source, a copy in another
  folder) makes the running one close for it, unless it's busy (answering, doing a task, running a command, Settings
  open, or a message you haven't sent): then it says so, and once you're done, quit it (the ✕ on the panel, or **Quit
  Sidelight** in the tray menu) and start Sidelight again. A Sidelight from before it could make way asks you whether
  to close the one running. The log says what started and from where: `Sidelight 0.1.0 started from …, build …`.
- **"Fatal error in launcher" from `.venv\Scripts\sidelight` (or `pip`, `pytest`).** The project folder was moved or
  renamed after its virtual environment was made: the `.exe` launchers in `.venv\Scripts` still start the Python of
  the old folder. Make the environment again (delete `.venv`, then the steps in [From source](#from-source)); until
  then, `.venv\Scripts\python -m …` commands still work.
- **A hotkey does nothing.** Another app may have it: Sidelight says which hotkeys are unavailable when it starts.
  Pick another in **Settings → Hotkeys**, and avoid <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+letter combinations your layout uses for
  characters.
- **No Copilot models in the menu.** Sign in (`gh auth login`, or a token in **Settings → Model**), then restart
  Sidelight. The first start may take a minute while the Copilot runtime downloads.
- **Dictation hears nothing.** Click the arrow next to the mic: the live level meters show which microphone hears you.
  Another app may be holding the microphone, or it may be muted.
- **Do it is too quick to follow.** **Settings → Do it → Show each step for**: 2, 3 or 5 s.
- **People in the meeting don't see Sidelight's lines.** Share your screen, not a window, and check that **Settings →
  Capture → Hide Sidelight from all screenshots and screen sharing** is off.
- **There's no Run on a command.** Only finished replies get it, on blocks tagged as PowerShell or cmd (or a shell),
  and only with **Settings → Do it → Offer Run on commands in replies** on.
- **On a Mac, a feature says it needs a permission,** or screenshots show the desktop without other apps' windows.
  **Settings → Permissions → Turn on** for each (from source without the app made by `scripts/make_mac_app.py`: turn
  on the app you start it from, such as Terminal), then **Restart Sidelight**. A rebuilt app counts as a new one for
  macOS: turn it off and on again in those lists (or `tccutil reset All com.sidelight.desktop`; for the app made from
  source, `com.sidelight.desktop.source`).
- **On a Mac, Sidelight says ⌃⌥Space is the macOS shortcut to select the next input source.** With two keyboard
  layouts or more, macOS keeps it: turn it off in **System Settings → Keyboard → Keyboard Shortcuts → Input Sources**,
  or pick another hotkey in **Settings → Hotkeys**.
- **The self-test on a Mac:** `/Applications/Sidelight.app/Contents/MacOS/Sidelight --self-test ~/Desktop/check.txt`
  (from source: `.venv/bin/python -m sidelight --self-test`). It also says which permissions are still to give. The
  log is in `~/Library/Application Support/Sidelight/logs`.
- **A command that works in a terminal fails under Run.** It runs without a window and can't take input: a command
  that asks a question (a confirmation, a password) fails instead of waiting. Most have a flag that skips the
  question (`-Confirm:$false`, `--yes`). A command that keeps running (a server, a watcher) is stopped after the time
  limit.

## Building the one-click Windows app

`scripts\build_app.py` turns the source into Sidelight with Python and every library it needs inside, so the people
you share it with install nothing else. It makes two things in `dist\`: `exe\`, the app ready to run, and a zip with
the same app, a one-click installer, an uninstaller and a read-me (those three are in [packaging/](packaging/)).

**You need** Windows 10 or 11 (x64), this repository, about 3 GB of free disk space, and a Python whose OpenSSL still
gets security fixes (3.5 or later). The app ships the Python you build it with, OpenSSL included, so the build refuses
an older one; rebuild when Python has a security release. [uv](https://docs.astral.sh/uv/)'s Pythons and python.org's
3.13.16 and later have OpenSSL 3.5; check another one with `python -c "import ssl; print(ssl.OPENSSL_VERSION)"`.
Anaconda's comes with OpenSSL 3.0 at the moment, so use uv or python.org for building (Anaconda still runs Sidelight
from source).

1. **Make a build environment** (once), separate from `.venv`:

   ```powershell
   uv venv .venv-build --python 3.13 --seed      # or, with python.org's Python: py -3.13 -m venv .venv-build
   .venv-build\Scripts\python -m pip install -e ".[build]"
   ```

   For Python's security releases later: `uv python upgrade 3.13`, delete `.venv-build` and make it again.

2. **Set the version** for a new release: `__version__` in `src/sidelight/__init__.py` (for example `0.1.1`).
   **Settings → Apps** shows it, and the installer replaces an older version with it.

3. **Build** (a few minutes):

   ```powershell
   .venv-build\Scripts\python scripts\build_app.py
   ```

   It draws the icon, writes the version details into the exe and bundles everything with PyInstaller. PyInstaller
   sees only Windows' folders and this Python's on PATH, and the build stops if any file in the app came from anywhere
   else (another program's copy of a DLL, say). Then it starts the built app with `--self-test`, with only Windows on
   PATH, as on a fresh PC. If any part (Qt, UI Automation, speech, microphones, key store, Copilot SDK, rendering,
   TLS) doesn't load, the build stops and shows which one (the report is also in `build\app\self-test.txt`).
   Otherwise it leaves this in `dist\` and prints the zip's SHA-256:

   | In `dist\` | |
   | --- | --- |
   | `exe\` | The app, ready to run: `Sidelight.exe`, the `_internal` folder it needs and a read-me |
   | `Sidelight-<version>-win64.zip` | What you share (about 135 MB): **Install Sidelight** and its read-me, and `app\` with the same app and **Uninstall Sidelight** |
   | `Sidelight-<version>-win64.zip.sha256` | The zip's SHA-256, to post with it |

   With `--no-zip`, it stops after `dist\exe`. With `--zip-only`, it doesn't build: it makes the zip (and its
   SHA-256) from `dist\exe` as it is.

4. **Try it** on your PC. Close a Sidelight you started from source first: only one Sidelight runs at a time, and a
   second one just shows the first. Then run `dist\exe\Sidelight.exe` (nothing gets installed), or extract the zip and
   double-click **Install Sidelight** to try the installer too (remove it again in **Settings → Apps**).

5. **Sign it** (optional, recommended). Unsigned, Windows says "Windows protected your PC" before its first start,
   and antivirus tools are warier of new unsigned apps. With a code-signing certificate and `signtool` from the
   Windows SDK, sign the exe before zipping:

   ```powershell
   .venv-build\Scripts\python scripts\build_app.py --no-zip
   signtool sign /fd SHA256 /td SHA256 /tr <timestamp-server-URL> /a dist\exe\Sidelight.exe
   .venv-build\Scripts\python scripts\build_app.py --zip-only
   ```

6. **Share it**: put the zip on Teams, SharePoint or OneDrive and post its SHA-256 next to it, so people can check
   that they got the file you built (they run `Get-FileHash` on their copy and compare):

   ```powershell
   Get-Content dist\Sidelight-<version>-win64.zip.sha256
   & "$env:ProgramFiles\Windows Defender\MpCmdRun.exe" -Scan -ScanType 3 -File "$PWD\dist\Sidelight-<version>-win64.zip"   # optional virus scan
   ```

   They extract it, double-click **Install Sidelight** and sign in for Copilot ([The app](#the-app-no-python-needed)).
   For an update, share the new zip: its installer replaces the installed version and keeps their settings.

**If the build fails**

- *"… comes with OpenSSL 3.0 …, which no longer gets security fixes":* run the build from `.venv-build` (step 1), not
  from `.venv`.
- *"These came from outside this Python and Windows":* the list shows each file and where it came from. Install the
  package that provides it into `.venv-build` instead of relying on another program's copy.
- *The self-test failed:* the report names the part that didn't load. A module PyInstaller didn't pick up usually
  needs one more `--collect-…` option in `PYINSTALLER_OPTIONS` in `scripts\build_app.py`. A missing DLL means a
  package's DLL isn't bundled: the self-test runs with only Windows on PATH, so it can't borrow one from your PC.
- *"Couldn't replace dist\exe":* a Sidelight started from `dist\exe` is still running. Close it, then build again.
- `build\` (PyInstaller's work files), `dist\` and `.venv-build\` are ignored by git and safe to delete.

## Building the Mac app

On a Mac, the same `scripts/build_app.py` builds **Sidelight.app**, with the same checks.

1. **Make a build environment** (once): `uv venv .venv-build --python 3.13 --seed` (or `python3 -m venv .venv-build`
   with python.org's or Homebrew's Python), then `.venv-build/bin/python -m pip install -e ".[build]"`.
2. **Build:** `.venv-build/bin/python scripts/build_app.py`. It draws the icon, bundles everything with PyInstaller
   (pyobjc included), writes the Info.plist (the texts macOS shows when Sidelight asks for the microphone or for your
   browser's tabs, and `LSUIElement`, so there's no Dock icon), signs the app ad hoc, checks that every file in it
   came from this Python or macOS, and runs the built app's self-test without opening a window. Then `dist/` has:

   | In `dist/` | |
   | --- | --- |
   | `Sidelight.app` | The app, ready to open or to drag to Applications |
   | `Sidelight-<version>-macos-<arch>.zip` | What you share: the app and a read-me (made with `ditto`, which keeps the app's links) |
   | `Sidelight-<version>-macos-<arch>.zip.sha256` | The zip's SHA-256 (`shasum -a 256 -c` checks it) |

   `--no-zip` and `--zip-only` work as on Windows.
3. **Sign and notarize** (optional, recommended): with a Developer ID certificate, sign `dist/Sidelight.app` with
   `codesign --force --deep --options runtime --entitlements <a plist with com.apple.security.device.audio-input>
   --sign "Developer ID Application: …"`, make the zip with `--zip-only`, notarize it with `xcrun notarytool submit
   --wait` and staple the app (`xcrun stapler staple`). Unnotarized, macOS asks once before it opens the app.

macOS keeps permissions per app signature: after you install a newly built (ad-hoc signed) app, turn its
Accessibility and Screen Recording permissions off and on again.

## How it works

```
hotkey ─► HotkeyManager (RegisterHotKey thread) ─► SidelightApp
                                                  ├─ PointCapturer ─► UIAutomationService (COM MTA thread)
                                                  │                    element under cursor → container,
                                                  │                    text at pointer, visible text, page text
                                                  ├─ RegionSelector ─► screenshot bar + one frozen-screenshot overlay per monitor
                                                  ├─ FieldPicker ───► click a text box (outlined on hover) → FieldFiller
                                                  ├─ FieldFiller ───► inspect field → screenshot → model → paste / UIA SetValue → verify
                                                  ├─ Locator ───────► window picker → make it smaller? → text boxes, editors and the controls a step names (UIA)
                                                  │                    → numbered screenshot → model → Guide
                                                  │                    (line + highlight + Put it here → FieldFiller, or "Click here")
                                                  ├─ ComputerAgent ─► Do it: window picker / task box → each step: elements with positions (UIA) + clean screenshot
                                                  │                    → model (an action, + a few sure follow-ups) → AgentOverlay (bar + highlight, Allow/Skip/Stop)
                                                  │                    → click / FieldFiller / keys → wait until the window stops changing
                                                  ├─ Dictation ─────► microphone (sounddevice) → pause detection → Whisper (worker thread)
                                                  ├─ ChatSession ──► provider-neutral messages (+ screen context, page text, command output; secrets hidden)
                                                  ├─ ChatStreamer ─► provider.stream_chat() on a worker thread
                                                  │                    → a reply that asks to look or to do a task → AskCard → (your OK) screenshot / ComputerAgent
                                                  ├─ CommandRunner ► Run on a command → RunCard (your OK) → PowerShell / cmd in a job object → output → (you send it) model
                                                  ├─ ApplyAssistant ► Autofill: your tab (extension ⇄ native host ⇄ 127.0.0.1) or the application browser (DevTools Protocol) → fields of every frame → rules + model (CV, posting) → live fill, asking you
                                                  │                    → ReviewCard (your Fill) → fill in, attach the CV → RememberCard (your OK) → saved answers
                                                  └─ CaptureShield ► Sidelight's windows: in screen shares, hidden only while it takes its own screenshots
SidelightPanel (translucent, always on top) ◄── streamed Markdown, captures, status
```

| Module | Responsibility |
| --- | --- |
| `sidelight/ui/panel.py`, `history_view.py` | Sliding translucent panel, docking (screen/edge, drag to move), auto-hide, handle strip (with the chat history's clock under the logo), model picker; the chat history in the panel (grouped by day, find, carry on, delete) and the recent conversations of an empty chat |
| `sidelight/ui/chat_view.py`, `composer.py`, `markdown_render.py` | Conversation (Run / Fill / Show where / Copy links, Show where after steps that say to click something, the bar over selected text), input with capture/page/output chips, Fill and Do it buttons, mic, microphone arrow and level meter, the environment button, Markdown → Qt HTML |
| `sidelight/ui/popup_list.py`, `pickers.py`, `mic_picker.py` | The "which one?" popups: the page to read, the window Show where looks at and whether to make it smaller, the window a task works in or Sidelight may take a screenshot of, the microphone (with live level meters) |
| `sidelight/capture/` | Screenshot bar and per-monitor overlays, point capture, the click-a-text-box overlay, screen geometry (physical ↔ Qt logical pixels), highlight flash |
| `sidelight/actions/fill.py` | Filling the field under the mouse: request building, paste or UIA SetValue, read-back check |
| `sidelight/actions/locate.py`, `steps.py`, `sidelight/ui/guide.py` | Show where this goes: places in the chosen window, numbered screenshots, the model's pick; steps that say to click something and the controls they name; the click-through line and highlight, the action bar |
| `sidelight/actions/agent.py`, `sidelight/ui/agent_overlay.py` | Do it (computer use): the model's protocol (an action by number or by a point in the screenshot, plus sure follow-ups), what needs your OK and what's never done, where a task may act, the step loop, its pace and waiting for the window to settle; the bar, highlight and Allow/Skip/Stop card on the app's window, and the task box |
| `sidelight/chat/asks.py`, `sidelight/ui/ask_card.py` | The chat model asking to look at your screen or offering to do a task: the marker it ends its reply with, and the card under the reply that waits for your OK |
| `sidelight/apply/`, `sidelight/ui/apply_card.py`, `profile_editor.py` | Apply (Autofill): the applicant profile; where it works: the user's tab through Sidelight's Chrome extension (`chrome_extension/`, a `chrome.debugger` relay), its native messaging host (`bridge_host.py`), the local connection and token (`wire.py`, `bridge.py`) and setting them up per browser (`extension.py`), or the application browser (a Chrome of its own); both driven over the DevTools Protocol with flattened sessions, so embedded forms are reached too; the script that reads and fills each frame, which value goes where (rules, then the model, checked), filling in live one field at a time and asking the user as it goes (`live.py`), the text of the CV (`documents.py`) and the job posting (`posting.py`) for drafts, learning the answers the user gives; the live, question, review, browser, setup and remember cards; Settings → Apply |
| `sidelight/actions/commands.py`, `sidelight/ui/run_card.py` | Run: which code blocks are commands, what makes them risky or not offered at all, running one in PowerShell or cmd (in a job object, with a time limit) with its output as it comes; the card under the reply that waits for your Run |
| `sidelight/redact.py` | Hiding secrets (tokens, keys, passwords, card numbers, your environments' secret values) in text read from the screen and in the log |
| `sidelight/environments.py`, `sidelight/ui/environments_editor.py` | Environments: secret keys in Credential Manager, `.env` import, what the model is told, what commands get; Settings → Environments |
| `sidelight/privacy.py`, `sidelight/crash.py` | What Sidelight keeps on this PC, Delete my history, the support report; crash capture and noticing a session that didn't end normally |
| `sidelight/ui/capture_shield.py` | Sidelight's windows on the screen show in screen sharing, but are hidden from capture for the moment Sidelight takes its own screenshots |
| `sidelight/voice/` | Microphone listing and recording, silence detection, pause detection, local Whisper transcription, the dictation controller |
| `sidelight/platform/` | Win32 bindings (incl. making a window smaller beside Sidelight and putting it back, job objects), global hotkeys, keyboard and mouse input (`SendInput`), UI Automation (elements, fields, controls, code editors, browser tabs, page text), app names |
| `sidelight/platform/desktop.py`, `accessibility.py`, `capabilities.py`, `macos/`, `linux/` | The same desktop for every system: `desktop` (windows, monitors, the pointer, making room, hiding from capture) and `accessibility` hand each call to Windows' code above, to the Mac's (`macos/`: Quartz window lists and events, the Accessibility API, Carbon hotkeys, the pasteboard, permissions; through pyobjc) or to the Linux stub; `capabilities` says what works here and which macOS permission is missing |
| `sidelight/llm/` | GitHub Copilot (Copilot SDK, and deleting its conversations from disk), OpenAI-compatible, Azure, Anthropic and demo providers (streaming) |
| `sidelight/chat/` | The conversation (what the model gets of it), the chat history kept on this PC (`history.py`), and the streaming worker |
| `sidelight/config.py` | Settings and secret storage |
| `sidelight/self_test.py`, `sidelight/single_instance.py`, `packaging/`, `scripts/build_app.py`, `scripts/make_mac_app.py` | `--self-test` (does every part load?), one Sidelight at a time (another version takes over from an idle one; `--quit`, `--permissions`), the one-click app: its installer, uninstaller and read-mes, and the build; on a Mac, Sidelight.app for a source folder |

## Development

```powershell
.venv\Scripts\python -m pip install -e ".[dev]"   # adds pytest, pytest-qt and ruff
.venv\Scripts\python -m pytest            # headless Qt tests (offscreen platform)
.venv\Scripts\ruff check src tests scripts
.venv\Scripts\python scripts\render_preview.py docs\preview.png --theme light   # README screenshot
.venv\Scripts\python scripts\render_preview.py docs\snip-bar.png --snip          # screenshot bar image
.venv\Scripts\python scripts\render_preview.py docs\guide.png --guide            # "Show where this goes" image
.venv\Scripts\python scripts\render_preview.py docs\displays-menu.png --displays # displays menu (your monitors)
```

On a Mac or Linux: the same commands with `.venv/bin/…` and `/` (the tests never touch the real desktop: the macOS
frameworks are replaced by fakes, and `tests/test_macos.py` checks the Mac's code with them).

[CI](.github/workflows/ci.yml) runs ruff and the tests on Windows with Python 3.11 and 3.13 (what the app is built
with), and on macOS and Ubuntu with Python 3.13, for every push to `main` and every pull request. Its actions are
pinned to commits. Apply's browser tests run a headless Chrome against a form served on 127.0.0.1 (no network), and
are skipped where Chrome isn't installed. The same tests in your own browser, through Sidelight's extension and its
helper, need [Chrome for Testing](https://googlechromelabs.github.io/chrome-for-testing/) (branded Chrome doesn't
load extensions from the command line): set `SIDELIGHT_CHROME_FOR_TESTING` to its executable. They set everything up
in temporary folders, never in your browsers.

## Roadmap

- **Copilot extras.** Reasoning-effort control for models that support it, and showing premium-request
  multipliers in the model menu.
- **Speak mode.** Spoken answers (text-to-speech) and a hands-free back-and-forth conversation, on top of the
  local dictation.
- **Live point mode.** A hover highlight that shows what will be captured, element-level snapping in the
  screenshot bar, and "expand to parent" on a capture.
- **Agent actions.** More for **Do it**: working across more than one app (with your OK for each switch), opening an
  app or a web address, and pointing at the exact line in an editor where code goes.
- **More privacy.** Screenshots with password fields and detected secrets blurred (from their UI Automation positions),
  and apps and sites Sidelight never captures (password managers, banking, private browsing windows).
- **For organizations.** An admin policy (`HKLM\Software\Policies\Sidelight`) that fixes the model provider and
  endpoint and can turn off Run, Do it or reading the screen; a code-signed app with verified updates.
- **Run, further.** One click to run a failing command (or the tests) again after a fix, so checking a fix is quick;
  still with your **Run** for every command.
- **Beyond the screen.** Attaching a file or a folder (`@file`), a repository's `git status` and diff as context, and
  changes to files as a reviewable diff with undo (with an editor extension); an app's own CLI, REST API or MCP tools
  where it has them, with clicking and typing as the fallback.
- **Helping others.** Saved playbooks (reviewed sequences of steps and commands, run again with one click), answers
  from your organization's docs and tickets, handing a session over to a person (a summary with its screenshots), and
  memory across sessions that you can see and edit; all of them opt-in.
- **Feedback.** 👍/👎 on answers and "it pointed at the wrong thing", kept on your PC.
- OCR fallback for text-only models, resizable panel, start with Windows.
