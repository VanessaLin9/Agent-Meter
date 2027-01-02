"""Claude Code CLI `/usage` adapter.

Responsibility: ask the logged-in Claude Code CLI for `/usage` and map its
structured `usage_report` into typed meters. Non-goals: reading Claude login
files, calling Anthropic APIs, parsing the human-readable `/usage` text,
Collector scheduling, and last-good cache.

Inputs: an injected clock value, a deadline in seconds, and optional CLI /
directory overrides for tests. Upstream `percent` is 0–100 used and
`resets_at` is ISO 8601. Outputs: ProviderCollectionSuccess with
`five_hour` / `weekly` (remaining percentage, UTC Unix seconds), or
ProviderCollectionFailure.

Contract: `docs/providers/claude.md` and `docs/contracts/provider-adapter.md`.
Retry, cache, and last-good fallback belong to the orchestrator.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path

from agent_meter.cache import ProviderCollectionFailure, ProviderCollectionSuccess
from agent_meter.models import QuotaMeter
from agent_meter.private_files import PrivateFileError
from agent_meter.providers.claude_cli import (
    CLAUDE_PROVIDER_ID,
    CLAUDE_SOURCE,
    DEFAULT_DEADLINE_SECONDS,
    allowlisted_environ,
    failure,
    prepare_workspace,
    resolve_cli_command,
    run_cli,
)
from agent_meter.providers.result_dump import dump_collection_result

__all__ = ["CLAUDE_PROVIDER_ID", "CLAUDE_SOURCE", "collect", "parse_usage_stream"]

# PROVIDER: `/usage` is a local command: no model call and no quota cost.
# SECURITY: safe mode keeps user hooks, plugins, and MCP servers from running
# on every poll; no tools are available and no transcript is saved. A CLI too
# old to know `--safe-mode` exits before it can treat `/usage` as a prompt.
_USAGE_ARGS = (
    "-p",
    "/usage",
    "--output-format",
    "stream-json",
    "--verbose",
    "--safe-mode",
    "--strict-mcp-config",
    "--no-session-persistence",
    "--tools",
    "",
)
_STATUS_ARGS = ("auth", "status")

# PROVIDER: rows are classified by `kind`, never by order or label. Other
# kinds, such as `weekly_scoped`, are ignored.
_WINDOWS: tuple[tuple[str, str, str], ...] = (
    ("session", "five_hour", "5 hour"),
    ("weekly_all", "weekly", "Weekly"),
)


def collect(
    *,
    now: int,
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
    command: Sequence[str] | None = None,
    config_dir: Path | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> ProviderCollectionSuccess | ProviderCollectionFailure:
    """Run one CLI `/usage` query. Tests inject a fake CLI."""

    deadline = time.monotonic() + deadline_seconds
    resolved_home = Path.home() if home is None else home
    runtime_env = allowlisted_environ(home=resolved_home, overrides=env)
    resolved = resolve_cli_command(command, home=resolved_home, env=runtime_env)
    if resolved is None:
        return failure("not_installed")
    try:
        workspace = prepare_workspace(config_dir)
    except (OSError, PrivateFileError):
        return failure("internal")
    completed = run_cli(
        [*resolved, *_USAGE_ARGS],
        cwd=workspace,
        env=runtime_env,
        deadline=deadline,
        is_last_line=_is_result_message,
    )
    if isinstance(completed, ProviderCollectionFailure):
        return completed
    result = parse_usage_stream(completed, now=now)
    if isinstance(result, ProviderCollectionSuccess):
        return result
    # CONTRACT: a missing report looks the same when logged out. Ask the CLI
    # only after a failed query, so a normal poll runs one process.
    status = run_cli([*resolved, *_STATUS_ARGS], cwd=workspace, env=runtime_env, deadline=deadline)
    if isinstance(status, ProviderCollectionFailure):
        return result
    return _login_failure(status) or result


def parse_usage_stream(
    output: str, *, now: int
) -> ProviderCollectionSuccess | ProviderCollectionFailure:
    """Map stream-json output. Only `usage_report.rate_limits.limits` is read."""

    # SECURITY: never copy the text content, session, or unknown fields.
    report = next(_usage_reports(output), None)
    if report is None:
        return failure("unreadable_output")
    if "rate_limits" not in report:
        return failure("unreadable_output")
    rate_limits = report["rate_limits"]
    if rate_limits is None:
        # PROVIDER: null means Claude Code could not get the plan's usage.
        return failure("usage_unavailable")
    if not isinstance(rate_limits, dict) or "limits" not in rate_limits:
        return failure("unreadable_output")
    limits = rate_limits["limits"]
    if limits is None:
        return failure("usage_unavailable")
    if not isinstance(limits, list):
        return failure("unreadable_output")

    meters: list[QuotaMeter] = []
    for kind, meter_id, label in _WINDOWS:
        rows = [row for row in limits if isinstance(row, dict) and row.get("kind") == kind]
        if len(rows) > 1:
            # FALLBACK: two rows of one kind are ambiguous. Do not guess.
            return failure("no_valid_meters")
        meter = _parse_row(rows[0], meter_id=meter_id, label=label) if rows else None
        if meter is not None:
            meters.append(meter)
    if not meters:
        # FALLBACK: do not invent 0% / 100% when every window is unusable.
        return failure("no_valid_meters")
    return ProviderCollectionSuccess(
        provider_id=CLAUDE_PROVIDER_ID,
        source=CLAUDE_SOURCE,
        collected_at=now,
        meters=tuple(meters),
    )


def _usage_reports(output: str) -> Iterator[dict[str, object]]:
    for line in output.splitlines():
        message = _json_object(line)
        if message is None or message.get("type") != "assistant":
            continue
        report = message.get("usage_report")
        if isinstance(report, dict):
            yield report


def _is_result_message(line: str) -> bool:
    # PROVIDER: stream-json ends with one `result` message, after the report.
    message = _json_object(line)
    return message is not None and message.get("type") == "result"


def _login_failure(output: str) -> ProviderCollectionFailure | None:
    """Explain a failed query by login state. None keeps the original failure."""

    # SECURITY: only these two fields are read; the payload may name an account.
    status = _json_object(output)
    if status is None:
        return None
    if status.get("loggedIn") is False:
        return failure("not_authenticated")
    method = status.get("authMethod")
    if status.get("loggedIn") is True and isinstance(method, str) and method != "claude.ai":
        # PROVIDER: API-key and cloud-provider logins have no plan usage.
        return failure("no_plan_usage")
    return None


def _json_object(text: str) -> dict[str, object] | None:
    try:
        payload: object = json.loads(text)
    except (ValueError, RecursionError):
        # SECURITY: do not surface the decoder error; it can quote the input.
        return None
    return payload if isinstance(payload, dict) else None


def _parse_row(row: dict[str, object], *, meter_id: str, label: str) -> QuotaMeter | None:
    remaining = _remaining_percentage(row.get("percent"))
    if remaining is None:
        # CONTRACT: missing, non-numeric, or out-of-range percentages are
        # skipped, never clamped to 0 or 100.
        return None
    meter: dict[str, object] = {
        "id": meter_id,
        "label": label,
        "kind": "quota",
        "unit": "percent",
        "remaining_percentage": remaining,
    }
    reset_at = _unix_seconds(row.get("resets_at"))
    if reset_at is not None:
        meter["reset_at"] = reset_at
    return QuotaMeter.model_validate(meter)


def _remaining_percentage(used: object) -> int | float | None:
    if isinstance(used, bool) or not isinstance(used, (int, float)):
        return None
    if not math.isfinite(used) or not 0 <= used <= 100:
        return None
    return 100 - used


def _unix_seconds(value: object) -> int | None:
    # CONTRACT: reset_at is UTC Unix seconds. A timestamp without an offset is
    # ambiguous, so it is omitted instead of read as local time.
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return None
        seconds = int(parsed.timestamp())
    except (ValueError, OverflowError):
        return None
    return seconds if seconds >= 0 else None


def main(argv: list[str] | None = None) -> int:
    """CLI entry for `python -m agent_meter.providers.claude`."""

    parser = argparse.ArgumentParser(prog="agent_meter.providers.claude")
    parser.add_argument("--live", action="store_true", help="Query Claude Code /usage. Required.")
    args = parser.parse_args(argv)
    if not args.live:
        # SECURITY: live provider access is opt-in.
        sys.stderr.write("claude: live CLI /usage is opt-in; pass --live\n")
        return 2
    sys.stderr.write(
        "claude: using the Claude Code login; querying /usage; "
        "Agent Meter does not read Claude credentials\n"
    )
    result = collect(now=int(time.time()))
    sys.stdout.write(
        json.dumps(dump_collection_result(result), separators=(",", ":"), ensure_ascii=True)
    )
    sys.stdout.write("\n")
    if isinstance(result, ProviderCollectionFailure):
        sys.stderr.write(f"claude: {result.category}: {result.message}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
