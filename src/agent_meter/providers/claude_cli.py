"""Claude Code CLI process boundary.

Responsibility: find the `claude` executable, run one allowlisted
subprocess in a private empty directory, and always reap its process group.
Non-goals: meter mapping, login, cache, HTTP, or calling Anthropic APIs.

Inputs: optional command override, config/home directories, monotonic
deadline. Outputs: child stdout text, or a typed collection failure.
Units: deadline is monotonic seconds.

Contract: `docs/providers/claude.md` and `docs/adr/0013-claude-cli-usage.md`.
SECURITY: this module never reads Keychain, `~/.claude.json`, or other Claude
login files. Subprocess env is allowlisted. Child output stays in memory and
is never logged; child stderr is discarded.
FALLBACK: any failure still cleans up the process group started here.
Retry and last-good cache belong to the orchestrator.
"""

from __future__ import annotations

import os
import select
import signal
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from agent_meter.cache import ProviderCollectionFailure
from agent_meter.models import ErrorCategory
from agent_meter.paths import CLAUDE_CLI_DIR_NAME, resolve_runtime_paths
from agent_meter.private_files import prepare_private_dir

CLAUDE_PROVIDER_ID = "claude"
CLAUDE_SOURCE = "claude_cli_usage"
DEFAULT_DEADLINE_SECONDS = 30.0
MAX_OUTPUT_BYTES = 4_194_304
WORKSPACE_DIR_NAME = "workspace"

# PROVIDER: the Claude desktop app ships its own Claude Code under a
# versioned, hashed directory. Both parts change on update, so it is looked
# up on every query and never stored.
_DESKTOP_CLI_ROOT = Path("Library") / "Application Support" / "Claude" / "claude-code"
_DESKTOP_CLI_GLOB = "*/*/claude.app/Contents/MacOS/claude"

# SECURITY: ANTHROPIC_* and CLAUDE_CODE_* are deliberately absent, so an
# inherited API key or session token can never reach the query.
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
_FAILURES: dict[str, tuple[ErrorCategory, str, bool]] = {
    "not_installed": ("not_installed", "Claude Code is not installed", False),
    "not_authenticated": ("not_authenticated", "Claude Code is not logged in", False),
    "no_plan_usage": ("not_configured", "Claude Code login has no plan usage", False),
    "timeout": ("timeout", "Claude Code usage query timed out", True),
    "usage_unavailable": ("upstream", "Claude Code returned no plan usage", True),
    "unreadable_output": (
        "malformed_response",
        "Claude Code usage output could not be read",
        False,
    ),
    "no_valid_meters": (
        "malformed_response",
        "Claude Code usage has no valid quota meters",
        False,
    ),
    "internal": ("internal", "Claude Code usage query failed", True),
}


def failure(code: str) -> ProviderCollectionFailure:
    category, message, retryable = _FAILURES[code]
    return ProviderCollectionFailure(
        provider_id=CLAUDE_PROVIDER_ID,
        source=CLAUDE_SOURCE,
        category=category,
        message=message,
        retryable=retryable,
        code=code,
    )


def allowlisted_environ(
    *, home: Path, overrides: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Copy only allowlisted keys. Never inherit the full parent environment."""

    env = {key: os.environ[key] for key in _ALLOWED_ENV_KEYS if key in os.environ}
    env["HOME"] = str(home)
    # PROVIDER: an app started from Finder has a minimal PATH. npm installs
    # also need `node` from the same directories.
    common = (home / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"))
    env["PATH"] = ":".join([*(str(path) for path in common), env.get("PATH", "/usr/bin:/bin")])
    env.setdefault("LANG", "en_US.UTF-8")
    # PROVIDER: a background query must not start a CLI self-update.
    env["DISABLE_AUTOUPDATER"] = "1"
    if overrides:
        env.update(overrides)
    return env


def resolve_cli_command(
    command: Sequence[str] | None, *, home: Path, env: Mapping[str, str]
) -> list[str] | None:
    """Prefer an installed `claude`, then the copy inside the desktop app."""

    if command is not None:
        return list(command)
    for directory in env.get("PATH", "").split(":"):
        if directory and _is_executable(Path(directory) / "claude"):
            return [str(Path(directory) / "claude")]
    bundled = desktop_cli(home)
    return None if bundled is None else [str(bundled)]


def desktop_cli(home: Path) -> Path | None:
    """Newest Claude Code bundled with the desktop app, or None."""

    root = home / _DESKTOP_CLI_ROOT
    candidates: list[tuple[tuple[int, ...], float, Path]] = []
    try:
        for path in root.glob(_DESKTOP_CLI_GLOB):
            version = _version_key(path.relative_to(root).parts[0])
            if version is not None and _is_executable(path):
                candidates.append((version, path.stat().st_mtime, path))
    except OSError:
        # FALLBACK: the app may replace a version while it is being listed.
        pass
    return max(candidates)[2] if candidates else None


def prepare_workspace(config_dir: Path | None) -> Path:
    """Create the private working directory so no project settings apply."""

    root = resolve_runtime_paths().config_dir if config_dir is None else config_dir
    base = root / CLAUDE_CLI_DIR_NAME
    prepare_private_dir(base)
    workspace = base / WORKSPACE_DIR_NAME
    prepare_private_dir(workspace)
    return workspace


def run_cli(
    args: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    deadline: float,
    is_last_line: Callable[[str], bool] | None = None,
) -> str | ProviderCollectionFailure:
    """Run one child and return its bounded stdout.

    Reading ends at EOF, or right after the line accepted by `is_last_line`.
    """

    if deadline - time.monotonic() <= 0:
        return failure("timeout")
    try:
        proc = subprocess.Popen(
            list(args),
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return failure("not_installed")
    try:
        return _read_stdout(proc, deadline=deadline, is_last_line=is_last_line)
    finally:
        _stop_group(proc)


def _read_stdout(
    proc: subprocess.Popen[bytes],
    *,
    deadline: float,
    is_last_line: Callable[[str], bool] | None,
) -> str | ProviderCollectionFailure:
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    output = bytearray()
    line_start = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            return failure("timeout")
        chunk = os.read(fd, 65_536)
        if not chunk:
            return output.decode("utf-8", errors="replace")
        scan_from = len(output)
        output += chunk
        if len(output) > MAX_OUTPUT_BYTES:
            return failure("unreadable_output")
        # PROVIDER: the CLI can stay up for 30 seconds after its last message.
        # Waiting for exit would report a finished query as a timeout.
        while is_last_line is not None and (end := output.find(b"\n", scan_from)) != -1:
            line = output[line_start:end].decode("utf-8", errors="replace")
            line_start = scan_from = end + 1
            if is_last_line(line):
                return output[:line_start].decode("utf-8", errors="replace")


def _stop_group(proc: subprocess.Popen[bytes]) -> None:
    # CONTRACT: signal the group even after a clean exit, so a helper the CLI
    # left behind cannot pile up across polls.
    _kill_group(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass
    _kill_group(proc.pid, signal.SIGKILL)
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass
    if proc.stdout is not None:
        proc.stdout.close()


def _kill_group(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        # PROVIDER: macOS reports EPERM for a group that only has zombies.
        pass


def _is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _version_key(name: str) -> tuple[int, ...] | None:
    parts = name.split(".")
    if not all(part.isascii() and part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)
