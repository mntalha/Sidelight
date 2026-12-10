"""Run: a command from a reply, run on this computer once the user has read it and allowed it.

The model can't run anything. A code block in its reply tagged as PowerShell or cmd (or as a shell) gets a Run link
on Windows; on a Mac or Linux, one tagged zsh, bash or sh (or as a shell, which runs in the user's own shell), run
with ``-c``. Clicking it shows the whole command, where it would run, with which environment, and what about it is
risky. Only the user's Run starts it: as the user (never when Sidelight itself runs as administrator or root), in the
folder they pick, with the values of the environment in use as environment variables ($env:NAME in PowerShell, $NAME
in a Unix shell), without a window and without input (a command that asks a question fails instead of waiting).
Everything it prints shows as it comes. Stop, or the time limit, ends it together with every process it started (a
job object on Windows, its process group elsewhere). Its output goes to the model only when the user sends it, and
then with secrets hidden.
"""

from __future__ import annotations

import base64
import codecs
import contextlib
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from sidelight.capture.models import CommandOutput
from sidelight.llm.copilot import find_executable
from sidelight.platform import BACKEND, desktop
from sidelight.redact import has_hidden, redact

log = logging.getLogger(__name__)

POWERSHELL, CMD = "powershell", "cmd"
SYSTEM = "windows" if BACKEND == "windows" else "posix"  # which shells Run uses: Windows' or a Unix shell
UNIX_SHELLS = ("zsh", "bash", "sh", "dash", "ksh")
UNIX_SHELL_LANGS = {"shell", "console", "terminal", "shell-session", "shellsession"}  # the user's own shell
POWERSHELL_LANGS = {"powershell", "pwsh", "ps1", "ps", "posh", "shell", "sh", "bash", "zsh", "console", "terminal"}
CMD_LANGS = {"cmd", "bat", "batch", "dos", "winbatch"}
MAX_COMMAND_CHARS = 8000
KEEP_HEAD, KEEP_TAIL = 100_000, 300_000  # characters of output kept: the start and the end
TICK_MS = 200
EXIT_GRACE_S = 1.5  # after the command ends, how long its output may take to arrive (an app it opened keeps the pipe)

RUN_PROMPT = """Sidelight can run commands for the user. A code block tagged powershell (or cmd) gets a Run button: \
once the user has read the command and clicked Run, it runs on their Windows PC, as them, in a folder they pick, and \
they can send you what it printed. So give each command they should run as such a block, ready to run as it is: no \
placeholders (ask for what's missing first, or use $env:NAME for a value of their environment). One step per block, \
so they can check each result. Never say you ran anything yourself."""
RUN_PROMPT_UNIX = """Sidelight can run commands for the user. A code block tagged zsh, bash or sh gets a Run button: once \
the user has read the command and clicked Run, it runs on their {system}, as them, in a folder they pick, and they \
can send you what it printed. So give each command they should run as such a block, ready to run as it is: no \
placeholders (ask for what's missing first, or use $NAME for a value of their environment). One step per block, so \
they can check each result. Never say you ran anything yourself. PowerShell and cmd don't run there."""

# Everything the command prints, errors included, comes out as text in one stream (PowerShell would otherwise write
# its errors as XML), and the exit code says whether it worked: a program's own code, else 1 after a PowerShell error.
# What a program writes to stderr (git's progress, pip's warnings) is plain output: its exit code says how it went.
_PS_BEFORE = (
    "$ProgressPreference = 'SilentlyContinue'; [Console]::OutputEncoding = [Text.Encoding]::UTF8; "
    "$OutputEncoding = [Text.Encoding]::UTF8; $global:__sidelightErrors = 0; & {"
)
_PS_AFTER = """
} *>&1 | ForEach-Object {
    if ($_ -is [System.Management.Automation.ErrorRecord]) {
        if ($_.Exception -is [System.Management.Automation.RemoteException] -or \
"$($_.FullyQualifiedErrorId)" -like 'NativeCommandError*') { "$_" }
        else { $global:__sidelightErrors++; $_ }
    } else { $_ }
} | Out-String -Stream -Width 220
if ($LASTEXITCODE) { exit $LASTEXITCODE }
if ($global:__sidelightErrors) { exit 1 }
exit 0
"""
# Characters that show as nothing, or not as what they are: zero-width ones and joiners, bidi controls that reorder
# what's shown, fillers, tag characters (they can carry text nobody sees, e.g. at the end of a web address), and
# variation selectors that don't follow a symbol (several in a row can carry hidden text too; one after an emoji, as
# in ⚠️, is fine).
_INVISIBLE = re.compile(
    r"[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164\ufeff"
    r"\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
    r"|[\ufe00-\ufe0f]{2,}|(?:^|(?<=[\x00-\x7f]))[\ufe00-\ufe0f]",
    re.MULTILINE,
)
# Control characters, and line breaks shown where the shell sees none or the other way round: cmd drops a lone
# carriage return, so "echo Done␍rem & del /q *" shows a comment line, and runs del.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]|\r(?!\n)")
_FLAGS = re.IGNORECASE | re.MULTILINE
RISKS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("deletes files or folders", re.compile(
        r"\b(remove-item|ri|rm|rmdir|rd|del|erase)\s|\bformat(-volume)?\s+\w:|\bclear-disk\b|\bdiskpart\b"
        r"|\bcipher\s+/w", _FLAGS)),
    ("downloads and runs code", re.compile(
        r"\b(iex|invoke-expression)\b|downloadstring|\|\s*(sh|bash|python3?|pwsh|powershell|cmd)\b"
        r"|-e(nc|ncodedcommand)?\s+[a-z0-9+/=]{20,}|frombase64string", _FLAGS)),
    ("changes system or security settings", re.compile(
        r"\b(set-executionpolicy|bcdedit|netsh|set-mppreference|add-mppreference|set-service|schtasks"
        r"|register-scheduledtask|new-netfirewallrule|set-netfirewall\w*|disable-\w+|enable-\w+)\b"
        r"|\breg(\.exe)?\s+(add|delete|import)\b|\b(set|new|remove)-itemproperty\b[^\n]*\bhk(lm|cu)\b"
        r"|\bsc(\.exe)?\s+(config|delete|stop)\b", _FLAGS)),
    ("asks for administrator rights", re.compile(r"-verb\s+runas|\brunas\b|\bg?sudo\b", _FLAGS)),
    ("stops programs", re.compile(r"\b(stop-process|spps|taskkill|kill)\b", _FLAGS)),
    ("installs or removes software", re.compile(
        r"\b(pip3?|npm|pnpm|yarn|winget|choco|scoop|brew|apt(-get)?)\s+(install|uninstall|add|remove|i)\b"
        r"|\b(install|uninstall)-(module|package)\b|\bmsiexec\b", _FLAGS)),
    ("changes or deletes something online", re.compile(
        r"\bgit\s+push\b|\b(az|gh|kubectl|terraform|aws|gcloud)\b[^\n]*\b(delete|destroy|remove|purge|apply)\b"
        r"|-method\s+[\"']?(post|put|patch|delete)\b|\bcurl\b[^\n]*(-x|--request)\s*[\"']?(post|put|patch|delete)\b",
        _FLAGS)),
    ("writes or moves files", re.compile(
        r"\b(set-content|out-file|add-content|new-item|move-item|copy-item|rename-item|mv|cp|ren|move|copy|xcopy"
        r"|robocopy|mkdir|md)\b|[^<>=!-]>{1,2}\s*[\w$\"'.\\/~%]", _FLAGS)),
)


def run_prompt() -> str:
    """What the model is told about Run on this system."""
    if SYSTEM == "windows":
        return RUN_PROMPT
    return RUN_PROMPT_UNIX.format(system="Mac" if sys.platform == "darwin" else "computer")


def user_shell() -> str:
    """The user's own shell when Run can use it (zsh, bash, sh…); else zsh on a Mac and bash elsewhere."""
    name = os.path.basename(os.environ.get("SHELL", ""))
    if name in UNIX_SHELLS:
        return name
    return "zsh" if sys.platform == "darwin" else "bash"


def default_shell() -> str:
    """The shell for a command whose block names none."""
    return POWERSHELL if SYSTEM == "windows" else user_shell()


def shell_for(lang: str) -> str | None:
    """The shell that runs a code block tagged ``lang`` (powershell | cmd on Windows; zsh, bash, sh… elsewhere), or
    None when it isn't a command that runs here."""
    lang = lang.strip().lower()
    if SYSTEM != "windows":
        if lang in UNIX_SHELLS:
            return lang if shutil.which(lang) else user_shell()
        return user_shell() if lang in UNIX_SHELL_LANGS else None
    if lang in CMD_LANGS:
        return CMD
    if lang in POWERSHELL_LANGS:
        return POWERSHELL
    return None


def powershell() -> tuple[str, str]:
    """(path, name) of the PowerShell that runs commands: PowerShell 7 when it's installed, else Windows'."""
    pwsh = find_executable("pwsh")
    if pwsh:
        return pwsh, "PowerShell 7"
    system = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.path.join(system, r"System32\WindowsPowerShell\v1.0\powershell.exe"), "Windows PowerShell"


def shell_name(shell: str) -> str:
    if SYSTEM != "windows":
        return shell
    return "Command Prompt" if shell == CMD else powershell()[1]


def hidden_characters(text: str) -> bool:
    """Whether ``text`` has characters that don't show as what they are: invisible or bidi ones, control characters,
    stray line breaks. A command with them isn't run, and a code block with them says so."""
    return bool(_INVISIBLE.search(text) or _CONTROL.search(text))


def command_problem(text: str) -> str | None:
    """Why Sidelight won't run ``text`` at all; None when it can be offered."""
    if not text.strip():
        return "There's no command in that block."
    if len(text) > MAX_COMMAND_CHARS:
        return f"It's too long to run from here ({len(text):,} characters; at most {MAX_COMMAND_CHARS:,})."
    if _INVISIBLE.search(text):
        return "It has invisible characters in it, which can make a command look different from what it does."
    if _CONTROL.search(text):
        return "It has control characters in it, which can make a command look different from what it does."
    if has_hidden(text):
        variable = "$env:NAME" if SYSTEM == "windows" else "$NAME"
        return (
            "It has a [hidden: …] marker where a secret goes. Save the secret in an environment (Settings → "
            f"Environments) and use its variable ({variable}) instead."
        )
    return None


# What a Unix shell command can do besides: erase disks, change macOS and system settings, stop programs by name.
UNIX_RISKS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("deletes files or folders", re.compile(
        r"\bdiskutil\s+(erase\w*|zeroDisk|secureErase|partitionDisk)\b|\bmkfs(\.\w+)?\b|\bdd\b[^\n]*\bof=/dev/"
        r"|\bshred\b|\btrash\b", _FLAGS)),
    ("downloads and runs code", re.compile(r"\|\s*(zsh|dash|ksh|ruby|perl|node)\b|\bsource\s+<\(|\beval\s+\"?\$\(curl", _FLAGS)),
    ("changes system or security settings", re.compile(
        r"\b(launchctl|csrutil|spctl|systemsetup|networksetup|scutil|pfctl|dscl|nvram|pmset|tmutil|kextload|systemctl"
        r"|ufw|iptables|crontab|visudo|update-rc\.d)\b|\bdefaults\s+(write|delete)\b|\bsecurity\s+(delete|add|set)-"
        r"|\bxattr\s+-[a-z]*d[a-z]*\b[^\n]*quarantine|\bchmod\s+[^\n]*\+s\b", _FLAGS)),
    ("stops programs", re.compile(r"\b(killall|pkill)\b", _FLAGS)),
    ("installs or removes software", re.compile(
        r"\b(port|dnf|yum|pacman|zypper|snap|flatpak|gem|cargo|pipx|uv)\s+(install|uninstall|remove|add|i)\b"
        r"|\bsoftwareupdate\s+-i|\binstaller\s+-pkg\b", _FLAGS)),
    ("writes or moves files", re.compile(r"\b(touch|chmod|chown|ln|tee|rsync|ditto)\s", _FLAGS)),
)


def risks(text: str) -> list[str]:
    """What about ``text`` the user should know before running it ("deletes files or folders", …)."""
    found = [what for what, pattern in RISKS if pattern.search(text)]
    if SYSTEM != "windows":
        found += [what for what, pattern in UNIX_RISKS if pattern.search(text) and what not in found]
        found.sort(key=[what for what, _pattern in RISKS].index)
    return found


@dataclass
class CommandSpec:
    text: str
    shell: str  # powershell | cmd
    folder: str
    env: dict[str, str] = field(default_factory=dict)  # added to Sidelight's own environment for the command
    timeout_s: int = 300


@dataclass
class CommandResult:
    spec: CommandSpec
    output: str
    exit_code: int | None
    seconds: float
    outcome: str  # finished | stopped | timed out | failed
    shell_name: str = ""
    left_out: int = 0  # characters of a very long output that weren't kept (the middle)
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome == "finished" and self.exit_code == 0

    def summary(self) -> str:
        """"Finished · exit code 0 · 2.4 s", for the user."""
        took = f"{self.seconds:.1f} s"
        if self.outcome == "failed":
            return f"Couldn't run it: {self.error}"
        if self.outcome == "stopped":
            return f"Stopped after {took}"
        if self.outcome == "timed out":
            return f"Stopped: still running after {self.spec.timeout_s} s"
        return f"{'Finished' if self.exit_code == 0 else 'Failed'} · exit code {self.exit_code} · {took}"

    def attachment(self) -> CommandOutput:
        """What goes to the model when the user sends the output."""
        return CommandOutput(
            self.spec.text, self.shell_name, self.spec.folder or str(Path.home()), self.output, self.exit_code,
            self.seconds, self.outcome,
        )


def command_line(spec: CommandSpec) -> tuple[list[str], Path | None]:
    """The program and arguments that run ``spec``, and the script file to delete afterwards (cmd's)."""
    if spec.shell in UNIX_SHELLS:  # the shell's -c: the whole command, no profile asking questions, no terminal
        path = shutil.which(spec.shell) or f"/bin/{spec.shell}"
        return [path, "-c", spec.text.replace("\r\n", "\n")], None
    if spec.shell == CMD:
        fd, path = tempfile.mkstemp(prefix="sidelight-", suffix=".cmd")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\r\n") as file:
            file.write("@echo off\nchcp 65001 >nul\n" + spec.text.replace("\r\n", "\n") + "\n")
        return [os.environ.get("ComSpec") or "cmd.exe", "/d", "/c", path], Path(path)
    script = f"{_PS_BEFORE}\n{spec.text}\n{_PS_AFTER}"
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return [powershell()[0], "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded], None


class OutputBuffer:
    """What a command printed: all of it, or for a very long output its start and its end."""

    def __init__(self, head: int = KEEP_HEAD, tail: int = KEEP_TAIL) -> None:
        self._head_max, self._tail_max = head, tail
        self._head = ""
        self._tail: deque[str] = deque()
        self._tail_len = 0
        self.left_out = 0

    def add(self, text: str) -> None:
        if len(self._head) < self._head_max:
            take = text[: self._head_max - len(self._head)]
            self._head += take
            text = text[len(take) :]
        if not text:
            return
        self._tail.append(text)
        self._tail_len += len(text)
        while self._tail_len > self._tail_max:
            extra = self._tail_len - self._tail_max
            first = self._tail[0]
            if len(first) <= extra:
                self._tail.popleft()
                self._tail_len -= len(first)
                self.left_out += len(first)
            else:
                self._tail[0] = first[extra:]
                self._tail_len -= extra
                self.left_out += extra

    def text(self) -> str:
        middle = f"\n… {self.left_out:,} characters left out …\n" if self.left_out else ""
        return self._head + middle + "".join(self._tail)


@dataclass
class _Run:
    spec: CommandSpec
    process: subprocess.Popen
    job: desktop.Job
    script: Path | None
    started: float
    shell_name: str
    lock: threading.Lock = field(default_factory=threading.Lock)
    buffer: OutputBuffer = field(default_factory=OutputBuffer)
    ended: bool = False  # the output pipe closed: everything has arrived
    exited_at: float | None = None
    outcome: str = ""  # stopped | timed out (set when Sidelight ends it)


class CommandRunner(QObject):
    """Runs one command at a time; ``output(text)`` as it prints, then ``finished(CommandResult)``."""

    output = Signal(str)
    finished = Signal(object)

    _printed = Signal(object, str)
    _ended = Signal(object)

    def __init__(self, parent: QObject | None = None, *, popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> None:
        super().__init__(parent)
        self._popen = popen
        self._run: _Run | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)
        self._printed.connect(self._on_printed, Qt.ConnectionType.QueuedConnection)
        self._ended.connect(self._on_ended, Qt.ConnectionType.QueuedConnection)

    @property
    def busy(self) -> bool:
        return self._run is not None

    def start(self, spec: CommandSpec) -> str | None:
        """Start ``spec`` (the user allowed it); returns why it can't (None: it's running)."""
        if self._run is not None:
            return "A command is still running: stop it first."
        problem = command_problem(spec.text)
        if problem:
            return problem
        if desktop.process_elevated(os.getpid()):
            who = "administrator" if SYSTEM == "windows" else "root"
            return f"Sidelight is running as {who}, so it won't run commands. Start it the usual way."
        folder = Path(spec.folder or Path.home())
        if not folder.is_dir():
            return f"The folder {folder} isn't there anymore. Pick another one."
        name = shell_name(spec.shell)
        try:
            argv, script = command_line(spec)
        except OSError as exc:
            return f"Couldn't prepare the command: {exc}"
        env = dict(os.environ)
        env.update(spec.env)
        try:
            process = self._popen(
                argv,
                cwd=str(folder),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                **({} if SYSTEM == "windows" else {"start_new_session": True}),  # its own process group, for Stop
            )
        except OSError as exc:
            if script is not None:
                with contextlib.suppress(OSError):
                    script.unlink()
            return f"Couldn't start {name}: {exc}"
        job = desktop.Job()
        job.add(desktop.process_handle(process))
        run = _Run(spec, process, job, script, time.monotonic(), name)
        self._run = run
        threading.Thread(target=self._read, args=(run,), name="sidelight-command", daemon=True).start()
        self._timer.start()
        log.info("Running a command in %s in %s: %s", name, folder, redact(spec.text)[:200])
        return None

    def stop(self, outcome: str = "stopped") -> None:
        """End the command now, and every process it started."""
        run = self._run
        if run is None or run.outcome:
            return
        run.outcome = outcome
        if not run.job.terminate():
            with contextlib.suppress(OSError):
                run.process.kill()

    # ---- reading the output (worker thread) --------------------------------------------------------------------------

    def _read(self, run: _Run) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        stream = run.process.stdout
        try:
            while True:
                data = stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536)
                if not data:
                    break
                text = decoder.decode(data).replace("\r\n", "\n")
                if text:
                    with run.lock:
                        run.buffer.add(text)
                    self._printed.emit(run, text)
        except (OSError, ValueError):
            pass  # the pipe was closed under it
        tail = decoder.decode(b"", final=True)
        if tail:
            with run.lock:
                run.buffer.add(tail)
            self._printed.emit(run, tail)
        run.ended = True
        self._ended.emit(run)

    # ---- the GUI thread ------------------------------------------------------------------------------------------------

    def _on_printed(self, run: _Run, text: str) -> None:
        if run is self._run:
            self.output.emit(text)

    def _on_ended(self, run: _Run) -> None:
        if run is self._run:
            self._tick()

    def _tick(self) -> None:
        run = self._run
        if run is None:
            self._timer.stop()
            return
        now = time.monotonic()
        exited = run.process.poll() is not None
        if exited and run.exited_at is None:
            run.exited_at = now
        if exited and (run.ended or now - run.exited_at >= EXIT_GRACE_S):
            self._finish(run)
        elif not exited and now - run.started >= max(1, run.spec.timeout_s):
            self.stop("timed out")

    def _finish(self, run: _Run) -> None:
        self._run = None
        self._timer.stop()
        run.job.close()
        if run.script is not None:
            with contextlib.suppress(OSError):
                run.script.unlink()
        with run.lock:
            output, left_out = run.buffer.text(), run.buffer.left_out
        outcome = run.outcome or "finished"
        result = CommandResult(
            run.spec, output, run.process.returncode, time.monotonic() - run.started, outcome, run.shell_name, left_out
        )
        log.info("The command %s (exit code %s, %.1f s)", outcome, result.exit_code, result.seconds)
        self.finished.emit(result)
