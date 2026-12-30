"""Cursor CLI process, PTY, and chat-id boundary.

Responsibility: find `cursor-agent`, run allowlisted subprocesses, keep a
private workspace plus a saved chat ID, drive one interactive `/usage`
query, and always reap the process group. Non-goals: meter mapping, cache,
HTTP, reading Cursor login files, or calling Cursor HTTP APIs.

Inputs: optional command override, config/home directories, monotonic
deadline. Outputs: reconstructed usage screen text, CLI status JSON fields
needed for login/account checks, or a typed collection failure. Units:
terminal size is columns × rows; deadline is seconds.

Contract: `docs/providers/cursor.md` and `docs/adr/0010-cursor-cli-usage.md`.
SECURITY: this module never reads Keychain, `state.vscdb`, `~/.cursor/auth.json`,
or other login files. Subprocess env is allowlisted. Screen text stays in
memory and is never logged.
FALLBACK: any failure still cleans up the process group started here.
Retry and last-good cache belong to the orchestrator.
"""

from __future__ import annotations

import codecs
import fcntl
import hashlib
import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import termios
import time
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path

from agent_meter.cache import ProviderCollectionFailure
from agent_meter.models import ErrorCategory
from agent_meter.paths import CURSOR_CLI_DIR_NAME, resolve_runtime_paths
from agent_meter.private_files import (
    FILE_MODE,
    PrivateFileError,
    atomic_replace,
    prepare_private_dir,
    read_bounded_nofollow,
    reject_unsafe_file,
)

CURSOR_PROVIDER_ID = "cursor"
CURSOR_SOURCE = "cursor_cli_usage"
DEFAULT_DEADLINE_SECONDS = 30.0
TERMINAL_COLUMNS = 160
TERMINAL_ROWS = 50
# PROVIDER: the usage modal can paint before Auto/API rows. A stable
# incomplete screen after this settle window is unreadable, not a timeout.
USAGE_SETTLE_SECONDS = 2.0
CHAT_ID_FILE_NAME = "chat-id"
WORKSPACE_DIR_NAME = "workspace"
LOCK_FILE_NAME = "query.lock"

_CHAT_ID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_UUID_SEARCH_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_ALLOWED_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "TZ",
        "TMPDIR",
        "TMP",
        "TEMP",
    }
)
_FAILURE_MESSAGES = {
    "not_installed": "Cursor CLI is not installed",
    "not_authenticated": "Cursor CLI is not logged in",
    "timeout": "Cursor CLI usage query timed out",
    "malformed_response": "Cursor CLI usage screen could not be read",
    "upstream": "Cursor CLI failed to load usage",
    "internal": "Cursor CLI usage query failed",
    "account_changed": "Cursor CLI account changed during the query",
    "busy": "Cursor CLI usage query is already running",
}
_RETRYABLE = {
    "timeout": True,
    "upstream": True,
    "busy": True,
}

# PROVIDER: slash-command palette observed on Cursor CLI 2026.12.29.
_USAGE_HELP = "Show plan and on-demand usage"
_IDLE_MARKERS = ("Plan, search, build anything", "Ask (shift+tab to cycle)")
_TRUST_MARKERS = ("workspace trust", "trust the contents", "Trust this workspace")
_UPSTREAM_MARKERS = ("Failed to load usage",)
_AUTH_MARKERS = ("Not logged in",)
_MALFORMED_MARKERS = (
    "Unknown command:",
    "not available for this plan",
    "Usage details are not available",
    "Enterprise spend details are not available",
)


def failure(code: str, category: ErrorCategory) -> ProviderCollectionFailure:
    return ProviderCollectionFailure(
        provider_id=CURSOR_PROVIDER_ID,
        source=CURSOR_SOURCE,
        category=category,
        message=_FAILURE_MESSAGES[code],
        retryable=_RETRYABLE.get(code, False),
        code=code,
    )


def allowlisted_environ(
    *,
    home: Path | None = None,
    extra_path: Sequence[Path] = (),
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Copy only allowlisted keys. Never inherit the full parent environment."""

    env = {key: os.environ[key] for key in _ALLOWED_ENV_KEYS if key in os.environ}
    resolved_home = str(home) if home is not None else env.get("HOME", str(Path.home()))
    env["HOME"] = resolved_home
    path_parts = [str(path) for path in extra_path]
    path_parts.extend(str(path) for path in _common_bin_dirs(home))
    existing = env.get("PATH", "/usr/bin:/bin")
    env["PATH"] = ":".join([*path_parts, existing])
    env["TERM"] = "xterm-256color"
    env["COLUMNS"] = str(TERMINAL_COLUMNS)
    env["LINES"] = str(TERMINAL_ROWS)
    env["LANG"] = env.get("LANG", "en_US.UTF-8")
    if overrides:
        env.update(overrides)
    return env


def resolve_cli_command(
    command: Sequence[str] | None, env: Mapping[str, str]
) -> list[str] | ProviderCollectionFailure:
    if command is not None:
        return list(command)
    found = _which("cursor-agent", env.get("PATH", ""))
    if found is None:
        return failure("not_installed", "not_installed")
    return [found]


def cursor_cli_dir(config_dir: Path | None) -> Path:
    root = resolve_runtime_paths().config_dir if config_dir is None else config_dir
    return root / CURSOR_CLI_DIR_NAME


def prepare_cli_runtime(config_dir: Path | None) -> tuple[Path, Path, Path]:
    """Create the private CLI dir, empty workspace, and lock path."""

    base = cursor_cli_dir(config_dir)
    prepare_private_dir(base)
    workspace = base / WORKSPACE_DIR_NAME
    prepare_private_dir(workspace)
    return base, workspace, base / LOCK_FILE_NAME


def workspace_is_empty(workspace: Path) -> bool:
    try:
        next(workspace.iterdir())
    except StopIteration:
        return True
    except OSError:
        return False
    return False


def load_chat_id(chat_id_file: Path) -> str | None:
    if not chat_id_file.exists() and not chat_id_file.is_symlink():
        return None
    try:
        reject_unsafe_file(chat_id_file)
        raw = read_bounded_nofollow(chat_id_file, 80)
        text = raw.decode("utf-8").strip()
    except (OSError, UnicodeError, PrivateFileError):
        return None
    if _CHAT_ID_RE.fullmatch(text) is None:
        return None
    return text


def save_chat_id(chat_id_file: Path, chat_id: str) -> None:
    if _CHAT_ID_RE.fullmatch(chat_id) is None:
        raise PrivateFileError()
    prepare_private_dir(chat_id_file.parent)
    atomic_replace(chat_id_file, chat_id + "\n", replace=_replace_file)
    os.chmod(chat_id_file, FILE_MODE)


def create_chat_id(
    command: Sequence[str],
    *,
    workspace: Path,
    env: Mapping[str, str],
    deadline: float,
) -> str | None:
    """Ask the CLI for a new empty chat ID. Failure means use the tested fallback."""

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    try:
        completed = _run_cli(
            [*command, "create-chat"],
            cwd=workspace,
            env=env,
            timeout=remaining,
        )
    except (OSError, TimeoutError):
        return None
    if completed[0] != 0:
        return None
    match = _UUID_SEARCH_RE.search(completed[1])
    if match is None:
        return None
    return match.group(0)


def discover_chat_id(workspace: Path, *, home: Path) -> str | None:
    """Record the single chat ID created for this workspace. Do not read chat files."""

    chats_dir = home / ".cursor" / "chats" / _workspace_chats_key(workspace)
    try:
        names = [path.name for path in chats_dir.iterdir() if path.is_dir()]
    except OSError:
        return None
    ids = [name for name in names if _CHAT_ID_RE.fullmatch(name)]
    if len(ids) != 1:
        return None
    return ids[0]


def read_status(
    command: Sequence[str],
    *,
    env: Mapping[str, str],
    deadline: float,
    cwd: Path,
) -> dict[str, object] | ProviderCollectionFailure:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return failure("timeout", "timeout")
    try:
        _exit_code, stdout, _stderr = _run_cli(
            [*command, "status", "--format", "json"],
            cwd=cwd,
            env=env,
            timeout=remaining,
        )
    except TimeoutError:
        return failure("timeout", "timeout")
    except OSError:
        return failure("not_installed", "not_installed")
    payload = _parse_json_object(stdout)
    if payload is None:
        # FALLBACK: unauthenticated CLI still returns JSON. Unreadable status
        # is malformed, even when the process exits non-zero.
        return failure("malformed_response", "malformed_response")
    return payload


def status_is_authenticated(payload: Mapping[str, object]) -> bool:
    return payload.get("isAuthenticated") is True


def status_account_key(payload: Mapping[str, object]) -> str | None:
    """Stable in-memory account key. Never log or persist this value."""

    user_info = payload.get("userInfo")
    if not isinstance(user_info, dict):
        return None
    email = user_info.get("email")
    if isinstance(email, str) and email.strip() != "":
        return email.strip()
    return None


class QueryLock:
    """Exclusive lock so only one Cursor CLI query runs at a time."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._fd: int | None = None

    def acquire(self, deadline: float) -> bool:
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(self._path, flags, FILE_MODE)
        os.chmod(self._path, FILE_MODE)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._fd = fd
                return True
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    return False
                time.sleep(0.05)

    def release(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


class CliSession:
    """One PTY Cursor CLI process. Always call cleanup()."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        workspace: Path,
        env: Mapping[str, str],
        chat_id: str | None,
    ) -> None:
        args = [*command, "--trust", "--mode", "ask"]
        if chat_id is not None:
            args.extend(["--resume", chat_id])
        self.screen = TerminalScreen(TERMINAL_COLUMNS, TERMINAL_ROWS)
        self._eof = False
        master, slave = pty.openpty()
        fcntl.ioctl(
            slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", TERMINAL_ROWS, TERMINAL_COLUMNS, 0, 0),
        )
        # SECURITY: start a new session so cleanup can kill only this group.
        # Popen avoids forkpty() in the already multi-threaded Collector.
        self._proc = subprocess.Popen(
            args,
            cwd=workspace,
            env=dict(env),
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            close_fds=True,
            preexec_fn=_claim_controlling_tty,
        )
        os.close(slave)
        self.pid = self._proc.pid
        self.fd = master
        self._env = dict(env)
        self._known = {self.pid}

    def write(self, data: str | bytes) -> None:
        payload = data.encode() if isinstance(data, str) else data
        try:
            os.write(self.fd, payload)
        except OSError:
            pass

    def alive(self) -> bool:
        return self._proc.poll() is None

    def pump(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while True:
            left = end - time.monotonic()
            if self._eof:
                if left > 0:
                    time.sleep(min(left, 0.05))
                return
            ready, _, _ = select.select([self.fd], [], [], max(0.0, left))
            if ready:
                try:
                    data = os.read(self.fd, 65536)
                except OSError:
                    data = b""
                if not data:
                    self._eof = True
                    return
                self.screen.feed(data, self.write)
            if time.monotonic() >= end:
                return

    def wait_until(self, predicate: object, deadline: float) -> bool:
        check = predicate if callable(predicate) else (lambda: False)
        while time.monotonic() < deadline:
            if check():
                return True
            if not self.alive():
                return bool(check())
            self.pump(0.1)
        return bool(check())

    def text(self) -> str:
        return self.screen.text()

    def cleanup(self) -> None:
        # FALLBACK: keep reading PTY output while signalling, otherwise macOS
        # can block process exit the way the earlier probe hung.
        if self.usage_open() and self.alive():
            self.write("\x1b")
            self.pump(0.3)
        self._remember_children()
        for sig, wait_seconds in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 1.0)):
            remaining = self._living_pids()
            if not remaining:
                break
            try:
                os.killpg(self.pid, sig)
            except ProcessLookupError:
                pass
            for pid in remaining:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass
            end = time.monotonic() + wait_seconds
            while time.monotonic() < end:
                self.pump(0.1)
                if not self._living_pids():
                    break
        try:
            os.close(self.fd)
        except OSError:
            pass
        try:
            self._proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self._proc.wait(timeout=1)

    def usage_open(self) -> bool:
        text = self.text()
        return "Esc to close" in text and (
            "Monthly plan and on-demand usage" in text or "Usage •" in text
        )

    def usage_ready(self) -> bool:
        if not self.usage_open():
            return False
        text = self.text()
        return bool(re.search(r"^\s*Auto\s+\d{1,3}%\s+used\b", text, re.M)) and bool(
            re.search(r"^\s*API\s+\d{1,3}%\s+used\b", text, re.M)
        )

    def idle_prompt(self) -> bool:
        text = self.text()
        if self.usage_open() or _USAGE_HELP in text:
            return False
        if any(marker.lower() in text.lower() for marker in _TRUST_MARKERS):
            return False
        return all(marker in text for marker in _IDLE_MARKERS)

    def typed_usage(self) -> bool:
        return any(re.fullmatch(r"\s*→ /usage\s*", line) for line in self.text().splitlines())

    def usage_selected(self) -> bool:
        lines = self.text().splitlines()
        selected = [
            line
            for line in lines
            if re.fullmatch(rf"\s*→\s+/usage\s{{2,}}{re.escape(_USAGE_HELP)}\s*", line)
        ]
        other_selected = [line for line in lines if re.fullmatch(r"\s*→\s+/[\w-]+\s{2,}.+", line)]
        return self.typed_usage() and len(selected) == 1 and len(other_selected) == 1

    def classified_error(self) -> ProviderCollectionFailure | None:
        text = self.text()
        if any(marker in text for marker in _AUTH_MARKERS):
            return failure("not_authenticated", "not_authenticated")
        if any(marker in text for marker in _UPSTREAM_MARKERS):
            return failure("upstream", "upstream")
        if any(marker in text for marker in _MALFORMED_MARKERS):
            return failure("malformed_response", "malformed_response")
        return None

    def _remember_children(self) -> None:
        self._known.update(_descendant_pids(self.pid, self._env))

    def _living_pids(self) -> list[int]:
        living: list[int] = []
        for pid in sorted(self._known | _descendant_pids(self.pid, self._env)):
            self._known.add(pid)
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            except PermissionError:
                living.append(pid)
                continue
            living.append(pid)
        if self.alive() and self.pid not in living:
            living.append(self.pid)
        return living


class TerminalScreen:
    """Minimal VT screen used only to decide whether `/usage` is safe to send."""

    def __init__(self, columns: int, rows: int) -> None:
        self.w = columns
        self.h = rows
        self.saved = (0, 0)
        self.pending = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.clear()

    def clear(self) -> None:
        self.grid = [[" "] * self.w for _ in range(self.h)]
        self.x = 0
        self.y = 0

    def feed(self, data: bytes, reply: object) -> None:
        text = self.pending + self.decoder.decode(data)
        self.pending = ""
        index = 0
        write = reply if callable(reply) else (lambda _payload: None)
        while index < len(text):
            char = text[index]
            if char == "\x1b":
                consumed = self._escape(text, index, write)
                if consumed is None:
                    self.pending = text[index:]
                    break
                index += consumed
                continue
            if char == "\r":
                self.x = 0
            elif char == "\n":
                self._lf()
            elif char == "\b":
                self.x = max(0, self.x - 1)
            elif char == "\t":
                self.x = min(self.w - 1, (self.x // 8 + 1) * 8)
            elif ord(char) >= 32:
                self._put(char)
            index += 1

    def text(self) -> str:
        lines = ["".join(row).rstrip() for row in self.grid]
        return "\n".join(line for line in lines if line.strip())

    def _put(self, char: str) -> None:
        category = unicodedata.category(char)
        if category in {"Mn", "Me", "Cf"}:
            return
        width = 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        if self.x + width > self.w:
            self.x = 0
            self._lf()
        self.grid[self.y][self.x] = char
        if width == 2 and self.x + 1 < self.w:
            self.grid[self.y][self.x + 1] = ""
        self.x += width

    def _lf(self) -> None:
        self.y += 1
        if self.y >= self.h:
            self.grid.pop(0)
            self.grid.append([" "] * self.w)
            self.y = self.h - 1

    def _escape(self, text: str, index: int, write: object) -> int | None:
        if index + 1 >= len(text):
            return None
        kind = text[index + 1]
        send = write if callable(write) else (lambda _payload: None)
        if kind == "[":
            match = re.match(r"\x1b\[([0-?]*)([ -/]*)([@-~])", text[index:])
            if match is None:
                return None
            params, inter, final = match.groups()
            self._csi(params, inter, final, send)
            return len(match.group(0))
        if kind in "]P_^":
            match = re.search(r"\x07|\x1b\\", text[index + 2 :])
            if match is None:
                return None
            body = text[index + 2 : index + 2 + match.start()]
            if kind == "]" and body in {"10;?", "11;?"}:
                send(("\x1b]" + body.split(";")[0] + ";rgb:0000/0000/0000\x1b\\").encode())
            return 2 + match.end()
        if kind in "()":
            if index + 2 >= len(text):
                return None
            return 3
        if kind == "7":
            self.saved = (self.x, self.y)
        elif kind == "8":
            self.x, self.y = self.saved
        elif kind == "M":
            self.y = max(0, self.y - 1)
        return 2

    def _csi(self, params: str, _inter: str, final: str, write: object) -> None:
        send = write if callable(write) else (lambda _payload: None)
        if params.startswith(("?", ">", "<", "=")):
            if final in {"h", "l"} and params in {"?1049", "?1047", "?47"}:
                self.clear()
            return
        try:
            numbers = [int(value) if value else 0 for value in params.split(";")]
        except ValueError:
            numbers = [0]
        first = numbers[0]
        count = first or 1
        if final in {"H", "f"}:
            self.y = min(self.h - 1, count - 1)
            column = numbers[1] if len(numbers) > 1 and numbers[1] else 1
            self.x = min(self.w - 1, column - 1)
        elif final == "A":
            self.y = max(0, self.y - count)
        elif final == "B":
            self.y = min(self.h - 1, self.y + count)
        elif final == "C":
            self.x = min(self.w - 1, self.x + count)
        elif final == "D":
            self.x = max(0, self.x - count)
        elif final == "G":
            self.x = min(self.w - 1, count - 1)
        elif final == "d":
            self.y = min(self.h - 1, count - 1)
        elif final == "K":
            self._erase_line(first)
        elif final == "J":
            self._erase_display(first)
        elif final == "n" and first == 6:
            send(f"\x1b[{self.y + 1};{self.x + 1}R".encode())
        elif final == "c":
            send(b"\x1b[?1;2c")

    def _erase_line(self, mode: int) -> None:
        x = min(self.x, self.w - 1)
        start, end = (x, self.w) if mode == 0 else ((0, x + 1) if mode == 1 else (0, self.w))
        self.grid[self.y][start:end] = [" "] * (end - start)

    def _erase_display(self, mode: int) -> None:
        if mode == 0:
            self.grid[self.y][self.x :] = [" "] * (self.w - self.x)
            for row in range(self.y + 1, self.h):
                self.grid[row] = [" "] * self.w
            return
        if mode == 1:
            for row in range(self.y):
                self.grid[row] = [" "] * self.w
            self.grid[self.y][: self.x + 1] = [" "] * (self.x + 1)
            return
        self.clear()


def query_usage_screen(
    command: Sequence[str],
    *,
    workspace: Path,
    env: Mapping[str, str],
    chat_id: str | None,
    deadline: float,
) -> str | ProviderCollectionFailure:
    """Open the CLI, send `/usage` only after confirmation, then clean up."""

    session: CliSession | None = None
    try:
        session = CliSession(command, workspace=workspace, env=env, chat_id=chat_id)
        if not session.wait_until(session.idle_prompt, min(deadline, time.monotonic() + 12)):
            classified = session.classified_error()
            if classified is not None:
                return classified
            if time.monotonic() >= deadline:
                return failure("timeout", "timeout")
            return failure("malformed_response", "malformed_response")
        session.write("/")
        session.pump(0.3)
        if not re.search(r"^\s*→ /\s*$", session.text(), re.M):
            return failure("malformed_response", "malformed_response")
        for char in "usage":
            if time.monotonic() >= deadline:
                return failure("timeout", "timeout")
            session.write(char)
            session.pump(0.12)
        if not session.wait_until(session.usage_selected, min(deadline, time.monotonic() + 5)):
            # CONTRACT: never press Enter unless the typed text is exactly
            # `/usage` and that command is the selected palette item.
            return failure("malformed_response", "malformed_response")
        session.pump(0.15)
        if not session.usage_selected():
            return failure("malformed_response", "malformed_response")
        session.write("\r")
        return _read_usage_when_ready(session, deadline)
    except OSError:
        return failure("internal", "internal")
    finally:
        if session is not None:
            session.cleanup()


def _read_usage_when_ready(session: CliSession, deadline: float) -> str | ProviderCollectionFailure:
    """Wait for Auto/API rows. A stable incomplete modal is malformed."""

    def opened() -> bool:
        return session.usage_open() or session.classified_error() is not None

    if not session.wait_until(opened, deadline):
        classified = session.classified_error()
        if classified is not None:
            return classified
        return failure("timeout", "timeout")
    classified = session.classified_error()
    if classified is not None:
        return classified

    last_text = session.text()
    last_change = time.monotonic()
    while time.monotonic() < deadline:
        classified = session.classified_error()
        if classified is not None:
            return classified
        if session.usage_ready():
            session.pump(0.2)
            if session.usage_ready():
                return session.text()
        text = session.text()
        now = time.monotonic()
        if text != last_text:
            last_text = text
            last_change = now
        elif session.usage_open() and now - last_change >= USAGE_SETTLE_SECONDS:
            # FALLBACK: missing Auto/API on a settled usage screen is unreadable.
            return failure("malformed_response", "malformed_response")
        session.pump(0.1)
    if session.usage_open() and not session.usage_ready():
        return failure("malformed_response", "malformed_response")
    return failure("timeout", "timeout")


def _run_cli(
    args: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
) -> tuple[int, str, str]:
    proc = subprocess.Popen(
        list(args),
        cwd=cwd,
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _kill_process_group(proc.pid, signal.SIGTERM)
        try:
            proc.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc.pid, signal.SIGKILL)
            proc.communicate(timeout=1)
        raise TimeoutError from exc
    return proc.returncode, stdout, stderr


def _kill_process_group(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass


def _parse_json_object(text: str) -> dict[str, object] | None:
    stripped = text.strip()
    if not stripped:
        return None
    try:
        payload: object = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def _which(name: str, path: str) -> str | None:
    for directory in path.split(":"):
        if directory == "":
            continue
        candidate = Path(directory) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _common_bin_dirs(home: Path | None) -> tuple[Path, ...]:
    resolved_home = home if home is not None else Path.home()
    return (
        resolved_home / ".local" / "bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
    )


def _workspace_chats_key(workspace: Path) -> str:
    return hashlib.md5(str(workspace.resolve()).encode(), usedforsecurity=False).hexdigest()


def _descendant_pids(root_pid: int, env: Mapping[str, str]) -> set[int]:
    try:
        # SECURITY: process enumeration uses the same allowlisted env as the CLI.
        output = subprocess.check_output(
            ["ps", "-axo", "pid=,ppid="],
            text=True,
            timeout=2,
            env=dict(env),
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    children: dict[int, list[int]] = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        pid, ppid = int(parts[0]), int(parts[1])
        children.setdefault(ppid, []).append(pid)
    found: set[int] = set()
    stack = [root_pid]
    while stack:
        current = stack.pop()
        for child in children.get(current, []):
            if child not in found:
                found.add(child)
                stack.append(child)
    return found


def _claim_controlling_tty() -> None:
    try:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    except OSError:
        pass


def _replace_file(source: Path, target: Path) -> None:
    os.replace(source, target)
