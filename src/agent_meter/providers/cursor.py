"""Cursor CLI `/usage` adapter.

Responsibility: collect Cursor Auto/API remaining percentages by driving the
already-logged-in Cursor CLI, then map the reconstructed screen into typed
meters. Non-goals: reading Cursor login files, calling Cursor HTTP APIs,
token refresh, Collector scheduling, and last-good cache.

Inputs: an injected clock value, a monotonic deadline, and optional CLI /
directory overrides for tests. CLI percentages are integers 0–100 used.
Reset dates are UTC month/day with no time. Outputs: ProviderCollectionSuccess
with `cursor_models` / `other_models`, or ProviderCollectionFailure.

Contract: `docs/providers/cursor.md` and `docs/contracts/provider-adapter.md`.
SECURITY: never read Keychain, `state.vscdb`, `~/.cursor/auth.json`, or fall
back to the old Connect RPC path. Only a confirmed `/usage` command may be
submitted. Retry, cache, and last-good fallback belong to the orchestrator.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from agent_meter.cache import ProviderCollectionFailure, ProviderCollectionSuccess
from agent_meter.models import Meter, QuotaMeter
from agent_meter.providers.cursor_cli import (
    CHAT_ID_FILE_NAME,
    CURSOR_PROVIDER_ID,
    CURSOR_SOURCE,
    DEFAULT_DEADLINE_SECONDS,
    QueryLock,
    allowlisted_environ,
    create_chat_id,
    discover_chat_id,
    failure,
    load_chat_id,
    prepare_cli_runtime,
    query_usage_screen,
    read_status,
    resolve_cli_command,
    save_chat_id,
    status_account_key,
    status_is_authenticated,
    workspace_is_empty,
)
from agent_meter.providers.result_dump import dump_collection_result

__all__ = ["CURSOR_PROVIDER_ID", "CURSOR_SOURCE", "collect", "parse_usage_screen"]

# PROVIDER: Auto/API labels on the CLI usage table. Included is an overview
# and is not shown. On-demand is ignored until an enabled format is measured.
_POOLS: tuple[tuple[str, str, str], ...] = (
    ("Auto", "cursor_models", "Cursor Models"),
    ("API", "other_models", "Other Models"),
)
_MONTHS = {
    "Jan": 1,
    "Feb": 2,
    "Mar": 3,
    "Apr": 4,
    "May": 5,
    "Jun": 6,
    "Jul": 7,
    "Aug": 8,
    "Sep": 9,
    "Oct": 10,
    "Nov": 11,
    "Dec": 12,
}
_USED_RE = re.compile(r"^\s*(Auto|API)\s+(\d{1,3})%\s+used\b")
_RESET_RE = re.compile(r"\bResets\s+([A-Z][a-z]{2})\s+(\d{1,2})\b")
_FAILURE_MESSAGES = {
    "no_valid_meters": "Cursor CLI usage screen has no valid quota meters",
}


def collect(
    *,
    now: int,
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
    command: Sequence[str] | None = None,
    config_dir: Path | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> ProviderCollectionSuccess | ProviderCollectionFailure:
    """Run one CLI `/usage` query and map the screen. Tests inject a fake CLI."""

    deadline = time.monotonic() + deadline_seconds
    if deadline_seconds <= 0:
        return failure("timeout", "timeout")
    resolved_home = Path.home() if home is None else home
    runtime_env = allowlisted_environ(home=resolved_home, overrides=env)
    resolved = resolve_cli_command(command, runtime_env)
    if isinstance(resolved, ProviderCollectionFailure):
        return resolved
    try:
        base, workspace, lock_path = prepare_cli_runtime(config_dir)
    except OSError:
        return failure("internal", "internal")
    lock = QueryLock(lock_path)
    if not lock.acquire(deadline):
        return failure("busy", "timeout")
    try:
        return _collect_locked(
            now=now,
            deadline=deadline,
            command=resolved,
            workspace=workspace,
            chat_id_file=base / CHAT_ID_FILE_NAME,
            home=resolved_home,
            env=runtime_env,
        )
    finally:
        lock.release()


def parse_usage_screen(
    screen: str, *, now: int
) -> ProviderCollectionSuccess | ProviderCollectionFailure:
    """Parse reconstructed `/usage` text. Unknown lines are ignored."""

    meters: list[Meter] = []
    reset_date = _reset_date(screen)
    found: dict[str, int] = {}
    for line in screen.splitlines():
        match = _USED_RE.match(line)
        if match is None:
            continue
        used = int(match.group(2))
        if used > 100:
            # CONTRACT: do not clamp or skip an out-of-range used percentage.
            return _no_valid_meters()
        found[match.group(1)] = used
    for label, meter_id, display in _POOLS:
        used_percent = found.get(label)
        if used_percent is None:
            continue
        meter_kwargs: dict[str, object] = {
            "id": meter_id,
            "label": display,
            "kind": "quota",
            "unit": "percent",
            "remaining_percentage": 100 - used_percent,
        }
        if reset_date is not None:
            meter_kwargs["reset_date"] = reset_date
        meters.append(QuotaMeter.model_validate(meter_kwargs))
    if len(meters) != len(_POOLS):
        # FALLBACK: do not invent 0% / 100% when Auto or API is missing.
        return _no_valid_meters()
    return ProviderCollectionSuccess(
        provider_id=CURSOR_PROVIDER_ID,
        source=CURSOR_SOURCE,
        collected_at=now,
        meters=tuple(meters),
    )


def _collect_locked(
    *,
    now: int,
    deadline: float,
    command: Sequence[str],
    workspace: Path,
    chat_id_file: Path,
    home: Path,
    env: Mapping[str, str],
) -> ProviderCollectionSuccess | ProviderCollectionFailure:
    if not workspace_is_empty(workspace):
        return failure("malformed_response", "malformed_response")
    before = read_status(command, env=env, deadline=deadline, cwd=workspace)
    if isinstance(before, ProviderCollectionFailure):
        return before
    if not status_is_authenticated(before):
        return failure("not_authenticated", "not_authenticated")
    before_account = status_account_key(before)

    chat_id = load_chat_id(chat_id_file)
    if chat_id is None:
        chat_id = create_chat_id(command, workspace=workspace, env=env, deadline=deadline)
        if chat_id is not None:
            save_chat_id(chat_id_file, chat_id)
        # FALLBACK: if create-chat is unavailable, open once without --resume
        # and record the chat ID that directory produced.

    screen = query_usage_screen(
        command,
        workspace=workspace,
        env=env,
        chat_id=chat_id,
        deadline=deadline,
    )
    after = read_status(command, env=env, deadline=deadline, cwd=workspace)
    if chat_id is None:
        discovered = discover_chat_id(workspace, home=home)
        if discovered is not None:
            save_chat_id(chat_id_file, discovered)

    if isinstance(screen, ProviderCollectionFailure):
        return screen
    if isinstance(after, ProviderCollectionFailure):
        return after
    if not status_is_authenticated(after):
        return failure("not_authenticated", "not_authenticated")
    after_account = status_account_key(after)
    if before_account != after_account:
        # CONTRACT: do not publish meters if the CLI account changed mid-query.
        return failure("account_changed", "malformed_response")
    return parse_usage_screen(screen, now=now)


def _no_valid_meters() -> ProviderCollectionFailure:
    return ProviderCollectionFailure(
        provider_id=CURSOR_PROVIDER_ID,
        source=CURSOR_SOURCE,
        category="malformed_response",
        message=_FAILURE_MESSAGES["no_valid_meters"],
        retryable=False,
        code="no_valid_meters",
    )


def _reset_date(screen: str) -> str | None:
    match = _RESET_RE.search(screen)
    if match is None:
        return None
    month = _MONTHS.get(match.group(1))
    day = int(match.group(2))
    if month is None or not 1 <= day <= 31:
        return None
    return f"{month:02d}-{day:02d}"


def main(argv: list[str] | None = None) -> int:
    """CLI entry for `python -m agent_meter.providers.cursor`."""

    parser = argparse.ArgumentParser(prog="agent_meter.providers.cursor")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Query Cursor CLI /usage. Required.",
    )
    args = parser.parse_args(argv)
    if not args.live:
        # SECURITY: live provider access is opt-in. Default CLI must not start
        # cursor-agent or read any Cursor login state.
        sys.stderr.write("cursor: live CLI /usage is opt-in; pass --live\n")
        return 2
    sys.stderr.write(
        "cursor: using the Cursor CLI default login; querying /usage; "
        "Agent Meter does not read Cursor credentials\n"
    )
    result = collect(now=int(time.time()))
    sys.stdout.write(
        json.dumps(dump_collection_result(result), separators=(",", ":"), ensure_ascii=True)
    )
    sys.stdout.write("\n")
    if isinstance(result, ProviderCollectionFailure):
        sys.stderr.write(f"cursor: {result.category}: {result.message}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
