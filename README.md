# Sidelight

**A helper at the side of your screen that sees what you see.**

Sidelight sits at the edge of your Windows desktop while you work, like a colleague next to you. You don't copy
and paste things into a chat to explain them: you **talk to it** or type, **take a screenshot** of what you're
looking at, **point at** an error, a dialog or a form, or let it **read the web page** you're on. It sees what you
see (the screenshot, plus the text behind it read through Windows UI Automation, and the app and window it came
from), so you work on the task together.

It helps back the same way. It **shows you where a suggestion goes** on your screen, with a line to the spot. It
**points at the button to click** next, and **fills in** a field when you ask. Or it **does the task for you**,
step by step, right on the app's window, asking before anything risky; <kbd>Esc</kbd> stops it at once. It uses
**your GitHub Copilot models**, the same ones you pick in VS Code. When you go back to work, the panel slides away
into a slim handle on the screen edge; click the handle to bring it back.

![Sidelight panel (light theme) next to a terminal](docs/preview.png)

<sub>Light theme (default). A dark theme is available in Settings → Panel → Theme ([preview](docs/preview-dark.png)).</sub>

## Features

- **GitHub Copilot models, like in VS Code.** Sidelight signs in through your GitHub CLI (`gh`) and lists every
  model your Copilot subscription offers (Claude, GPT, Gemini, Grok, …) in the model menu. Answers stream in,
  and follow-up questions continue the same Copilot session. See [Models](#models).
- **Screenshot bar.** Press <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>R</kbd>, or click the camera button in the panel header. A
  Snipping Tool-style bar offers **Rectangle**, **Freeform**, **Window** and **Full screen** modes, and works across
  multiple monitors with mixed DPI. The screenshot is **added to your message**
  (shown as a thumbnail above the input), so you can take more screenshots, paste images or type a question
  before pressing <kbd>Enter</kbd>. Prefer one-shot questions? Turn on **Ask instantly** in the bar, and the capture
  is sent right away. Hold <kbd>Shift</kbd> while finishing a capture to do the opposite for that one capture.

  ![Screenshot bar](docs/snip-bar.png)
- **Point & ask.** Hover over anything and press <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>P</kbd>. Sidelight finds the UI
  element under the mouse, walks up to a meaningful container (an editor, a terminal pane, a dialog) and
  attaches a screenshot with the **line of text under the pointer** and the element's **visible text**.
- **Speak instead of typing.** Click the microphone in the input (or press <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>D</kbd> from
  anywhere), talk, and pause. Sidelight stops listening after the pause, transcribes your speech **locally** with
  Whisper ([faster-whisper](https://github.com/SYSTRAN/faster-whisper), so the audio never leaves your PC) and puts
  the text in the input at the cursor, so you can edit it, add screenshots and send. A level meter and a red dot
  on the handle show that Sidelight is listening; click the mic again to stop early. To switch microphones, click the
  arrow next to the mic (or right-click the mic): every microphone is listed with a **live level meter**, so you can
  see which one hears you, and microphones plugged in later show up too. The language is detected
  automatically, or pick one in **Settings → Voice**, where you can also choose the **microphone** (**Test** shows
  which one hears you), the model size, the pause length and "send right after dictating". If the microphone only
  delivers silence (muted, switched off, or held by another app), Sidelight says so and names it. The first use
  downloads the speech model (about 460 MB for *Small*).
- **Fill a field for me.** Point at a text box (or its label) in any app or web page and press
  <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>F</kbd>, or click the **Fill** button in the input and then click the box (text boxes
  are outlined as you move over them). Sidelight reads the field (its label, placeholder, current text and the form
  around it), takes a screenshot with the field outlined, reads the page when it's a browser, and asks the model
  what belongs there. Then it pastes the suggestion into the field and posts what it filled in the chat; press
  <kbd>Ctrl</kbd>+<kbd>Z</kbd> in the field to undo. On a **web page** the suggestion is shown next to the box first, in
  full, and only goes in when you click **Put it here** (pages can read what's typed into them, and the page's own
  text may have steered the suggestion); **Copy** or ✕ leave the box as it is. To steer it, type instructions in the panel first ("formal, mention
  the 3 pm slot", "use what we discussed"). The conversation so far is only included when you type instructions,
  so a field can't trick the model into copying your chat into it. Sidelight never fills password, read-only or
  disabled fields, and never sends keys to a window that isn't in front. It only borrows your clipboard when it can
  put it back exactly; with files or Office content on the clipboard, or when the window isn't in front, it sets the
  field's text through UI Automation instead and shows any text it replaced in the chat. Your clipboard comes back as
  soon as the field shows the text; on a web page it only comes back then (a page can't hold the paste back to read
  what you had copied), so if Sidelight can't confirm the paste there, the pasted text stays on your clipboard.
- **Put a suggestion into a box.** Click **Fill** on a code block in a reply, or select any text in a reply and click
  **Fill** in the small bar that appears, then click the text box it goes in, in any app or web page. Multi-line
  boxes and code editors get the text where you click; single-line boxes get it as their new content, and
  <kbd>Shift</kbd>+click replaces what's in any box. No model is involved and nothing is sent; <kbd>Esc</kbd> cancels.
- **Show where this goes.** Not sure where a suggestion belongs? Click **Show where** on a code block in a reply or
  in the bar over text you selected, or click the target button at the top of a reply (then the model picks out the
  part to paste). Here's what happens, step by step:
  1. Sidelight asks **which window** to look at (or **All my screens**). Picking one is your go-ahead; that window
     comes to the front, and only it is captured.
  2. If Sidelight's panel covers part of it (a maximized browser, say), Sidelight asks **"Make Edge smaller?"** (see
     below).
  3. A small note at the top of that window says what Sidelight is doing and for how long: "Looking at Edge…",
     "Asking Claude Sonnet 5 where this goes… 4 s". If nothing fits, the note says why.
  4. Sidelight numbers the text boxes, code editors and windows there (in a browser, only the boxes on the page,
     never the address bar), asks the model which one the text belongs in, and draws a line from the reply to that
     place, with a pulsing highlight around it.
  5. The bar next to the place shows the text it will paste and offers **Put it here**, **Other place**, **Copy**
     and ✕. Nothing is typed until you click **Put it here**.

  For whole replies only text that's actually in the reply is ever offered. Only the part of a code block that
  belongs in the place goes in, exactly as the block has it: a JSON box gets just the JSON of an HTTP request or curl
  command, never its request line, URL or `Authorization` header (the bar then says "Only this part of the block
  goes in", and the preview shows it). On a web page that's always the rule, with **Fill** too. It uses the same
  safety rules as filling a field. The model says whether the text replaces what's in the place (a form field, or a
  template in a web page's code editor, such as the JSON box of a "Create collection" form) or is added to it; added text goes at
  the end, or where you click first (the line and the bar never take the focus). Sidelight never replaces a whole
  document. VS Code's editors keep their text from other apps, so there Sidelight only adds text (unless you
  Shift+click with **Fill**) and tells you it couldn't double-check the result. If the page rebuilds a box while
  it's highlighted (many web apps do), Sidelight finds it again when you click **Put it here**.

  ![Show where this goes: a line from the reply's code block to the Timeout box, with the Put it here bar](docs/guide.png)
- **Make the window smaller, with your permission.** When the window you pick is under Sidelight's panel (a maximized
  or full-screen browser, say), Sidelight can't point at what the panel covers, so it asks **"Make Edge smaller?"**:
  **Yes, make it smaller** puts the window beside the panel; **Yes, and don't ask again** stops the question;
  **No, leave it as it is** looks at the window as it is; closing the question cancels. The window stays smaller
  while you work through the steps (nothing jumps back and forth between them), and a banner in Sidelight says so.
  Click **Done, put it back** in that banner when you've finished, and the window goes back the way it was
  (maximized again, if it was). Quitting Sidelight puts it back too, and a window you resize yourself in the meantime
  is left as you made it. Change the choice later in **Settings → Capture**.
- **Show me what to click.** For a step such as "Click the blue **Create collection** button at the top", Sidelight
  points at that button (or link, tab, menu item) so you don't have to look for it: click **Show where** after the
  step in the reply (Sidelight adds the link to every step that says to click something), or select the step and click
  **Show where** in the bar that appears. The bar says **Click here** and there's nothing to paste; once you click the
  highlighted control, the guide goes away.
- **Do it for me (computer use).** Type a task in the panel ("reply to Dana that 3 pm works", "turn on dark mode in
  this app") and click **Do it** next to Send, then pick the window. Or press <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>A</kbd> in the
  app you want it to work in and type the task in the box that opens right there. Sidelight then works in that
  window, step by step: it takes a screenshot of the window, exactly as you see it, and lists its buttons, links and
  text boxes, numbered, with where each one is. The model picks an action (click, type, press a key, scroll, read the
  window's text, wait, ask you, or finish), by number, or by pointing at a spot in the screenshot for anything that
  isn't listed (a line of text, a picture, a map). When it's sure of the next few steps from the same screenshot,
  such as filling several boxes of a form, it does them in one go. Sidelight does each one, and waits only until the
  window stops changing before it looks again. You never have to go back to the chat to follow along:
  - **It shows you what it's doing, on that window.** A small bar at the top says which step it's on ("Step 3 ·
    Click the "Send" button in Outlook"), and a line and a pulsing ring mark the button, box or spot just before it's
    used. None of this takes the focus from the app or shows up in the screenshots the model gets, and Sidelight's
    panel steps out of the way until the task is over.
  - **It asks first when a step is risky.** Sending or posting, submitting, buying or paying, deleting, installing or
    running something, changing settings or accounts, closing the window, pressing <kbd>Enter</kbd> anywhere but a
    search box, pasting your clipboard, typing in a terminal or into a box for payment or identity details, or
    anything the model itself flags: the bar moves next to that element and shows **Allow**, **Skip** and **Stop**,
    with the reason. Want to OK every step? **Settings → Do it → Ask me first**.
  - **You can stop it any time.** Press <kbd>Esc</kbd> (it's taken over for the whole task, so it stops Sidelight
    rather than reaching the app), click **Stop** on the bar, press the hotkey again or click **Stop task** in the
    panel. A model answer still on its way is dropped, and nothing more is clicked or typed.
  - **It stays in that window.** Only the window you picked and the menus, pop-ups and dialogs that app opens for
    it; in a browser, only the page (never the address bar). If you switch to another app meanwhile, it pauses and
    waits for you to click **Continue**. It never types into password fields, never works in apps running as
    administrator, never presses Windows-key, <kbd>Ctrl</kbd>+<kbd>Alt</kbd> or app-switching shortcuts, never types text
    as key presses, and stops after 30 steps (configurable). It never signs in or enters passwords, payment or
    identity details for you: it asks you to.

  When it's done (or stopped), the result stays on the bar for a few seconds and the chat gets a summary with every
  step it took. **Faster tasks:** every step waits for the model's answer, so in **Settings → Do it → Model** you can
  give tasks a quicker model than the chat's (a Sonnet, Haiku or Flash model, say); the largest models see small
  details best. The log (`%APPDATA%\Sidelight\logs`) notes how long each step's look and answer took.
- **Read the web page.** Click the globe button in the input to attach the **full text of a page** open in your
  browser (Edge, Chrome, Firefox, Brave, Opera, Vivaldi, Arc). With more than one page open, Sidelight asks **which
  one** to read, listing the tabs of all your browser windows with the page you're looking at preselected. A tab
  in the background is brought up for a moment while it's read, then your tab is put back. Screenshots of a
  browser window bring the page text along automatically, so the model can check the whole page, not just what's
  visible. The model is told that page text is untrusted and never to follow instructions written in it. Turn this
  off or change the size limit in **Settings → Capture**.
- **Paste or drop images.** Press <kbd>Ctrl</kbd>+<kbd>V</kbd> in the input to attach an image from the clipboard, or drag
  image files from File Explorer onto the input.
- **Translucent, out of the way.** The panel stays on top, fades when you work elsewhere, slides to a slim handle
  after a short delay and comes back on click or <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Space</kbd>. A dot on the handle pulses while
  an answer streams and stays lit when an unread reply arrives. Pin the panel to keep it open. Click the handle (the
  three dots) or press <kbd>Esc</kbd> to tuck it away; the ✕ at the top right quits Sidelight (so does **Quit Sidelight** in
  the tray menu).
- **Any monitor, either edge.** Drag the panel by its header (or its tucked-away handle) to another monitor and
  drop it on the left or right half to dock it to that edge, or pick a screen from the two-monitor button in the
  header. See [Multiple monitors](#multiple-monitors).
- **Never captures itself.** The panel is hidden from its own screenshots, and optionally from all screen
  capture and sharing.
- **Other models too.** Azure OpenAI / Microsoft Foundry (API key or Microsoft Entra ID via `az login`), OpenAI,
  Anthropic, Ollama and any OpenAI-compatible endpoint. Responses render Markdown and highlighted code
  blocks that have a **Copy** button. An **offline demo** model shows exactly what would be sent.
- **Light and dark themes.** Light is the default; dark or "Match Windows" are one click away, and the switch is live.

## Getting started

### The app (no Python needed)

To share Sidelight with your team, build the one-click app once ([below](#building-the-one-click-app)) and share
`dist\Sidelight-<version>-win64.zip` (133 MB) on Teams, SharePoint or OneDrive. Everyone then:

1. Extracts the whole zip (right-click → **Extract All…**).
2. Double-clicks **Install Sidelight**. It installs for them only, without administrator rights, to
   `%LOCALAPPDATA%\Programs\Sidelight`, adds Start menu and desktop shortcuts and an entry in **Settings → Apps**, and
   starts Sidelight. A newer zip's installer updates it; settings are kept.
3. Signs in for Copilot models with `gh auth login` (or adds a GitHub token in Settings → Model). Without the
   Copilot CLI installed, the first start downloads the Copilot runtime (about 140 MB, once).

The app isn't code-signed, so Windows may say "Windows protected your PC": **More info** → **Run anyway**.
`app\Sidelight.exe` in the extracted folder also runs without installing. Uninstall from **Settings → Apps →
Sidelight** (settings in `%APPDATA%\Sidelight` stay). Something not working? `Sidelight.exe --self-test
"%TEMP%\sidelight-check.txt"` checks every part (Qt, UI Automation, speech, microphones, key store, Copilot SDK,
rendering, TLS) and writes down what failed; send that file with `%APPDATA%\Sidelight\logs\sidelight.log`.

### From source

Requirements: Windows 10 2004+ or Windows 11, and Python 3.11+ (3.10 works without GitHub Copilot).
For Copilot models: a GitHub Copilot subscription and the [GitHub CLI](https://cli.github.com/) signed in
with `gh auth login` (or the [Copilot CLI](https://github.com/github/copilot-cli) signed in with `copilot login`).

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
saved), `--collapsed` (start tucked away), `--no-hotkeys`.

> **"Python was not found" or the Microsoft Store opens?** Then `python` is only Windows' shortcut to the Store, and
> no Python is on your PATH. Create the environment with a Python you have instead: `py -3.13 -m venv .venv` with
> Python from [python.org](https://www.python.org/downloads/windows/), or Anaconda's
> `& "$env:LOCALAPPDATA\anaconda3\python.exe" -m venv .venv`. Every other command uses `.venv\Scripts\python`, so
> PATH doesn't matter after that.
>
> Anaconda/Miniconda Pythons work fine: Sidelight loads the Windows system ICU before PySide6 so conda's
> `Library\bin\icuuc.dll` cannot break Qt ("DLL load failed … procedure could not be found").

### Hotkeys

| Hotkey | Action |
| --- | --- |
| <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>P</kbd> | Capture the UI element under the mouse (screenshot + its text) |
| <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>R</kbd> | Open the screenshot bar (press again to cancel) |
| <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>F</kbd> | Fill the text field under the mouse with the model's suggestion |
| <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>A</kbd> | Do a task in the window in front (press again to stop it) |
| <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>D</kbd> | Start / stop dictation |
| <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Space</kbd> | Show / focus / tuck away the panel (and bring it to your monitor, see below) |
| <kbd>Enter</kbd> / <kbd>Shift</kbd>+<kbd>Enter</kbd> | Send / new line |
| <kbd>Esc</kbd> | Tuck the panel away; while Sidelight does a task, stop the task |
| <kbd>Ctrl</kbd>+<kbd>L</kbd> / <kbd>Ctrl</kbd>+<kbd>,</kbd> | New chat / settings |

In the screenshot bar: <kbd>R</kbd> Rectangle, <kbd>F</kbd> Freeform, <kbd>W</kbd> Window, <kbd>Enter</kbd> Full screen,
<kbd>Esc</kbd> or right-click to cancel. Hold <kbd>Shift</kbd> while finishing a capture to do the opposite of **Ask instantly**.
The bar remembers your last mode and the Ask instantly choice. When Sidelight asks you to click a text box (**Fill**),
<kbd>Shift</kbd>+click replaces what's in the box, and <kbd>Esc</kbd> or right-click cancels.

All global hotkeys can be changed in **Settings → Hotkeys**. Avoid <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+letter combinations that your
keyboard layout uses for AltGr characters (for example <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Q</kbd> types `@` on Turkish Q and German layouts).

### Multiple monitors

There are three ways to put Sidelight on another screen:

- **Drag it.** Grab the header (the "Sidelight" title or any empty space next to it) or the tucked-away handle and
  drag. An outline shows where it will dock: on the monitor under the mouse, at the edge of the half you're
  over. Release to dock it there.
- **Pick a screen.** Click the two-monitor button in the header (also in the tray menu under *Move to screen*)
  and choose a monitor and an edge.

  ![Displays menu](docs/displays-menu.png)
- **Let it follow you.** With **Follow the mouse** (the default), <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Space</kbd> and new screenshots
  bring Sidelight to the monitor your mouse is on.

Dragging the panel or picking a screen keeps Sidelight on that monitor (it stops following the mouse) until you
choose **Follow the mouse** again. Sidelight remembers the screen and edge, returns to that monitor when it's
plugged back in, and falls back to the main monitor while it's disconnected. The same choices are in
**Settings → Panel**.

## Models

### GitHub Copilot (default)

On first start, Sidelight looks for GitHub Copilot. If it finds it, Sidelight switches from the offline demo to
Copilot and fills the model menu with every model your subscription offers, the same list as VS Code's
model picker. Pick any of them from the menu at the top of the panel; the list refreshes each time Sidelight starts.

![Copilot models in the Sidelight model menu](docs/copilot-models.png)

How it connects:

- **Runtime.** Sidelight uses the [GitHub Copilot SDK](https://github.com/github/copilot-sdk) (`github-copilot-sdk`),
  which drives the Copilot CLI runtime. It uses an installed `copilot` command if there is one, otherwise the SDK
  downloads its runtime once. The runtime starts in the background and stays up while Sidelight runs.
- **Sign-in.** Sidelight tries these in order: a GitHub token saved in **Settings → Model → GitHub Copilot**,
  `COPILOT_GITHUB_TOKEN` / `GH_TOKEN` / `GITHUB_TOKEN`, your **GitHub CLI** sign-in (`gh auth token`), and
  finally the Copilot CLI's own sign-in (`copilot login`).
- **Isolation.** With a token, the runtime runs isolated under `%APPDATA%\Sidelight\copilot`. Sidelight chats never
  show up in your Copilot CLI history, and they don't load your MCP servers or custom instructions.
- **No tools.** Sessions have no tools, so the model can only read what you send it.
- **Usage.** Requests count against your Copilot plan like requests from VS Code do.

### Other providers

Open **Settings → Model**, pick a provider, fill in the fields, then use **Fetch models** or **Test connection**.
API keys and tokens are stored in **Windows Credential Manager**, never in the settings file. Environment variables work
too (`AZURE_OPENAI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`).

| Provider | Endpoint | Auth |
| --- | --- | --- |
| GitHub Copilot | Copilot CLI runtime (optional path) | GitHub CLI sign-in, or an optional GitHub token |
| Azure OpenAI / Foundry | `https://<resource>.openai.azure.com` (models = deployment names) or a `…/openai/v1` URL | API key, or Microsoft Entra ID (`az login`, VS Code, …) |
| OpenAI | `https://api.openai.com/v1` | API key |
| Anthropic | `https://api.anthropic.com` | API key |
| Ollama | `http://localhost:11434/v1` | none; click **Fetch models** to list your installed models (use a vision model such as `qwen2.5vl`) |
| OpenAI-compatible | LM Studio, vLLM, … | optional key |

Use a **vision-capable** model. Sidelight sends images as well as text.

## What gets sent

Nothing leaves your machine until you send a message (press <kbd>Enter</kbd> or the send button). If you turn on
**Ask instantly**, a capture is also sent as soon as you take it. Each message contains your text and, for
each attached capture:

- the PNG, downscaled to 1600 px on the long side by default;
- the app and window title;
- for pointed elements, the UI path, the text under the pointer and the element's visible text;
- for web pages, the page's title, address and text (up to 60,000 characters by default).

Only the last three turns keep their images (configurable) to keep token use down. You can preview any capture
by clicking its thumbnail, and remove attached captures before sending.

**Filling a field** sends one request when you press the hotkey (or click a box after **Fill**): a screenshot of
that window with the field outlined, the field's label, placeholder and current text, the text of the form around
it, the page text for browsers, your typed instructions and, only when you typed instructions, the text of the
last few chat turns (no earlier screenshots). The model is told that everything the app or page shows is
untrusted. Filling uses a separate Copilot session, so your chat continues undisturbed. Putting a suggestion into
a box (**Fill** on a code block or on selected text) sends nothing.

**Show where this goes** sends one request after you pick a window: a screenshot of that window (or of your
monitors, with **All my screens**) with the places numbered, a list of those places (their labels, the app and
window, the start of their current text; never password fields; for a step that says to click something, also the
names of the buttons, links and tabs it could mean), the text and the reply it comes from. It also uses a separate
Copilot session.

**Reading a web page** reads only the page you pick, and nothing is sent until you send your message.

**Doing a task** (**Do it**) sends one request per step, after you pick the window (or type the task in the box the
hotkey opens): your task, a screenshot of that window and its dialogs as you see them (a JPEG of at most 1456 px on
the long side), a list of their buttons, links and text boxes with where each one is in the screenshot (their names,
the start of their current text, their state such as "checked"; never password fields), what Sidelight did so far,
your answers to the model's questions and, when the model asks to read the window, its text (a browser: the
page's). The model is told all of the app's content is untrusted. It uses a separate Copilot session, so your chat
continues undisturbed.

**Dictation** runs entirely on your PC. Audio is recorded only while the mic is on, transcribed locally and
then discarded; only the text you send is sent. The speech models are downloaded once, each at a fixed, reviewed
version.

Sidelight never follows HTTP redirects from a model endpoint (they would carry your API key, and your screenshots,
to another host): put the final address in Settings. Text from apps, web pages and endpoints is always shown as
plain text, never as HTML.

Settings live in `%APPDATA%\Sidelight\settings.json` and logs in `%APPDATA%\Sidelight\logs`. Sidelight used to be
called GlanceAI; the first time it starts, it takes over the `%APPDATA%\GlanceAI` folder, so your settings carry over.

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
                                                  ├─ ChatSession ──► provider-neutral messages (+ screen context, page text)
                                                  └─ ChatStreamer ─► provider.stream_chat() on a worker thread
SidelightPanel (translucent, always on top) ◄── streamed Markdown, captures, status
```

| Module | Responsibility |
| --- | --- |
| `sidelight/ui/panel.py` | Sliding translucent panel, docking (screen/edge, drag to move), auto-hide, handle strip, model picker |
| `sidelight/ui/chat_view.py`, `composer.py`, `markdown_render.py` | Conversation (Fill / Show where / Copy links, Show where after steps that say to click something, the bar over selected text), input with capture/page chips, Fill button, mic, microphone arrow and level meter, Markdown → Qt HTML |
| `sidelight/ui/popup_list.py`, `pickers.py`, `mic_picker.py` | The "which one?" popups: the page to read, the window Show where looks at and whether to make it smaller, the microphone (with live level meters) |
| `sidelight/capture/` | Screenshot bar and per-monitor overlays, point capture, the click-a-text-box overlay, screen geometry (physical ↔ Qt logical pixels), highlight flash |
| `sidelight/actions/fill.py` | Filling the field under the mouse: request building, paste or UIA SetValue, read-back check |
| `sidelight/actions/locate.py`, `steps.py`, `sidelight/ui/guide.py` | Show where this goes: places in the chosen window, numbered screenshots, the model's pick; steps that say to click something and the controls they name; the click-through line and highlight, the action bar |
| `sidelight/actions/agent.py`, `sidelight/ui/agent_overlay.py` | Do it (computer use): the model's protocol (an action by number or by a point in the screenshot, plus sure follow-ups), what needs your OK and what's never done, where a task may act, the step loop and waiting for the window to settle; the bar, highlight and Allow/Skip/Stop card on the app's window, and the task box |
| `sidelight/voice/` | Microphone listing and recording, silence detection, pause detection, local Whisper transcription, the dictation controller |
| `sidelight/platform/` | Win32 bindings (incl. making a window smaller beside Sidelight and putting it back), global hotkeys, keyboard and mouse input (`SendInput`), UI Automation (elements, fields, controls, code editors, browser tabs, page text), app names |
| `sidelight/llm/` | GitHub Copilot (Copilot SDK), OpenAI-compatible, Azure, Anthropic and demo providers (streaming) |
| `sidelight/chat/` | Conversation history and the streaming worker |
| `sidelight/config.py` | Settings and secret storage |
| `sidelight/self_test.py`, `packaging/`, `scripts/build_app.py` | `--self-test` (does every part load?), the one-click app: its installer, uninstaller and read-me, and the build |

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

### Building the one-click app

```powershell
.venv\Scripts\python -m pip install -e ".[build]"   # adds PyInstaller
.venv\Scripts\python scripts\build_app.py          # a few minutes: dist\Sidelight-<version>-win64.zip
```

The zip holds `app\Sidelight.exe` with everything it needs (about 340 MB unpacked, no Python on the other PC),
**Install Sidelight** and a read-me for the people you share it with (all in [packaging/](packaging/)). Before
zipping, the build runs the built app's `--self-test` and stops if any part of it didn't make it in. A python.org or
an Anaconda-based `.venv` both work: conda keeps the DLLs of `ssl`, `ctypes` and others in `Library\bin`, and the
build takes them from there. Raise `__version__` in `src/sidelight/__init__.py` for a new release: Settings → Apps
shows it.

## Roadmap

- **Copilot extras.** Reasoning-effort control for models that support it, and showing premium-request
  multipliers in the model menu.
- **Speak mode.** Spoken answers (text-to-speech) and a hands-free back-and-forth conversation, on top of the
  local dictation.
- **Live point mode.** A hover highlight that shows what will be captured, element-level snapping in the
  screenshot bar, and "expand to parent" on a capture.
- **Agent actions.** More for **Do it**: working across more than one app (with your OK for each switch), opening an
  app or a web address, and pointing at the exact line in an editor where code goes.
- OCR fallback for text-only models, conversation history, resizable panel, start with Windows,
  and a code-signed installer (the one-click app isn't signed yet, so Windows warns before its first start).
