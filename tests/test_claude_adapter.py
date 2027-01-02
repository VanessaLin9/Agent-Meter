"""Claude Code CLI /usage adapter tests.

The real Claude Code CLI, login state, and network are never used. Reports
and account values are fictional.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from agent_meter.cache import ProviderCollectionFailure, ProviderCollectionSuccess
from agent_meter.models import QuotaMeter
from agent_meter.providers.claude import (
    CLAUDE_PROVIDER_ID,
    CLAUDE_SOURCE,
    collect,
    main,
    parse_usage_stream,
)
from agent_meter.providers.claude_cli import (
    allowlisted_environ,
    desktop_cli,
    resolve_cli_command,
)
from agent_meter.providers.result_dump import dump_collection_result

NOW = 2_000_000_000
FAKE_SECRET = "PLANTED_PROVIDER_TOKEN_VALUE_DO_NOT_EMIT"
FAKE_EMAIL = "demo-claude@example.test"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "providers" / "claude"
FAKE_CLI = FIXTURES / "fake_claude_cli.py"
HAPPY: dict[str, Any] = json.loads((FIXTURES / "usage-happy.json").read_text(encoding="utf-8"))

type Result = ProviderCollectionSuccess | ProviderCollectionFailure


def _stream(report: object) -> str:
    return json.dumps({"type": "assistant", "usage_report": report}) + "\n"


def _with_limits(limits: object) -> str:
    return _stream({"rate_limits": {"limits": limits}})


def _row(kind: str, percent: object, resets_at: object = None) -> dict[str, object]:
    return {"kind": kind, "percent": percent, "resets_at": resets_at}


def _meters(result: Result) -> dict[str, QuotaMeter]:
    assert isinstance(result, ProviderCollectionSuccess)
    assert all(isinstance(meter, QuotaMeter) for meter in result.meters)
    return {meter.id: meter for meter in result.meters if isinstance(meter, QuotaMeter)}


def _collect(
    tmp_path: Path, scenario: str, *, deadline_seconds: float = 10.0
) -> tuple[Result, list[dict[str, Any]]]:
    home = tmp_path / "home"
    home.mkdir()
    log = tmp_path / "cli.log"
    result = collect(
        now=NOW,
        deadline_seconds=deadline_seconds,
        command=[sys.executable, str(FAKE_CLI)],
        config_dir=tmp_path / "config",
        home=home,
        env={"FAKE_CLAUDE_SCENARIO": scenario, "FAKE_CLAUDE_LOG": str(log)},
    )
    dumped = json.dumps(dump_collection_result(result))
    assert FAKE_SECRET not in dumped
    assert FAKE_EMAIL not in dumped
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return result, calls


def _gone(pid: int) -> bool:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.02)
    return False


def test_happy_query_maps_windows_and_uses_safe_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_SECRET)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", FAKE_SECRET)
    result, calls = _collect(tmp_path, "happy")
    assert isinstance(result, ProviderCollectionSuccess)
    assert (result.provider_id, result.source) == (CLAUDE_PROVIDER_ID, CLAUDE_SOURCE)
    assert result.collected_at == NOW
    assert [meter.id for meter in result.meters] == ["five_hour", "weekly"]
    meters = _meters(result)
    assert meters["five_hour"].remaining_percentage == 51.5
    assert meters["five_hour"].reset_at == NOW + 4_000
    assert meters["weekly"].remaining_percentage == 93
    assert meters["weekly"].reset_at == NOW + 604_800
    # A successful poll is exactly one process.
    assert len(calls) == 1
    args = calls[0]["args"]
    assert args[:2] == ["-p", "/usage"]
    assert {"--safe-mode", "--no-session-persistence", "--strict-mcp-config"} <= set(args)
    assert args[args.index("--tools") + 1] == ""
    assert "ANTHROPIC_API_KEY" not in calls[0]["env"]
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in calls[0]["env"]
    workspace = tmp_path / "config" / "claude-cli" / "workspace"
    assert Path(calls[0]["cwd"]) == workspace.resolve()
    assert workspace.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    ("scenario", "category"),
    [
        ("logged_out", "not_authenticated"),
        ("api_key", "not_configured"),
        ("null_limits", "upstream"),
        ("no_report", "malformed_response"),
        ("old_cli", "malformed_response"),
    ],
)
def test_failed_queries_map_to_categories(tmp_path: Path, scenario: str, category: str) -> None:
    result, calls = _collect(tmp_path, scenario)
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == category
    assert [call["args"][0] for call in calls] == ["-p", "auth"]


def test_timeout_reaps_the_cli(tmp_path: Path) -> None:
    started = time.monotonic()
    result, calls = _collect(tmp_path, "timeout", deadline_seconds=1.5)
    assert time.monotonic() - started < 8
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "timeout"
    assert result.retryable is True
    assert len(calls) == 1
    assert _gone(calls[0]["pid"])


def test_finished_query_does_not_wait_for_the_cli_to_exit(tmp_path: Path) -> None:
    started = time.monotonic()
    result, calls = _collect(tmp_path, "lingers")
    assert time.monotonic() - started < 8
    assert set(_meters(result)) == {"five_hour", "weekly"}
    assert len(calls) == 1
    assert _gone(calls[0]["pid"])


def test_lingering_logged_out_cli_still_reports_login(tmp_path: Path) -> None:
    result, calls = _collect(tmp_path, "lingers_logged_out")
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "not_authenticated"
    assert _gone(calls[0]["pid"])


def test_unfinished_stream_is_a_timeout(tmp_path: Path) -> None:
    result, calls = _collect(tmp_path, "no_result", deadline_seconds=1.5)
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "timeout"
    assert _gone(calls[0]["pid"])


def test_endless_output_is_bounded(tmp_path: Path) -> None:
    result, calls = _collect(tmp_path, "endless")
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "malformed_response"
    assert _gone(calls[0]["pid"])


def test_helper_left_by_the_cli_is_reaped(tmp_path: Path) -> None:
    result, _calls = _collect(tmp_path, "helper")
    assert isinstance(result, ProviderCollectionSuccess)
    assert _gone(int((tmp_path / "cli.log.child").read_text(encoding="utf-8")))


def test_expired_deadline_does_not_start_the_cli(tmp_path: Path) -> None:
    result = collect(
        now=NOW,
        deadline_seconds=0,
        command=[str(tmp_path / "missing")],
        config_dir=tmp_path / "config",
        home=tmp_path,
    )
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "timeout"


def test_missing_cli_is_not_installed(tmp_path: Path) -> None:
    for command, env in (([str(tmp_path / "missing")], None), (None, {"PATH": str(tmp_path)})):
        result = collect(
            now=NOW, command=command, config_dir=tmp_path / "config", home=tmp_path, env=env
        )
        assert isinstance(result, ProviderCollectionFailure)
        assert result.category == "not_installed"


def test_unsafe_workspace_is_internal(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "claude-cli").symlink_to(tmp_path)
    result = collect(now=NOW, command=["/usr/bin/false"], config_dir=config, home=tmp_path)
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "internal"


def _install(path: Path) -> Path:
    path.parent.mkdir(parents=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_cli_lookup_prefers_installed_then_newest_desktop_copy(tmp_path: Path) -> None:
    root = tmp_path / "Library" / "Application Support" / "Claude" / "claude-code"
    tail = Path("claude.app/Contents/MacOS/claude")
    _install(root / "2.1.99" / "aaaa" / tail)
    newest = _install(root / "2.1.358" / "bbbb" / tail)
    _install(root / "backup" / "cccc" / tail)
    _install(root / "9.0.0" / "dddd" / tail).chmod(0o644)
    assert desktop_cli(tmp_path) == newest
    empty = {"PATH": str(tmp_path / "empty")}
    assert resolve_cli_command(None, home=tmp_path, env=empty) == [str(newest)]
    installed = _install(tmp_path / "bin" / "claude")
    env = {"PATH": str(installed.parent)}
    assert resolve_cli_command(None, home=tmp_path, env=env) == [str(installed)]


def test_environment_is_allowlisted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNRELATED_TOKEN", FAKE_SECRET)
    env = allowlisted_environ(home=tmp_path)
    assert FAKE_SECRET not in json.dumps(env)
    assert env["HOME"] == str(tmp_path)


def test_percentage_boundaries_and_missing_reset() -> None:
    meters = _meters(
        parse_usage_stream(_with_limits([_row("session", 0), _row("weekly_all", 100)]), now=NOW)
    )
    assert meters["five_hour"].remaining_percentage == 100
    assert meters["weekly"].remaining_percentage == 0
    assert "reset_at" not in meters["five_hour"].model_dump(exclude_unset=True)


@pytest.mark.parametrize("percent", [None, True, "48", -1, 100.5, float("nan"), float("inf")])
def test_bad_percentage_drops_only_that_window(percent: object) -> None:
    output = _with_limits([_row("session", percent), _row("weekly_all", 10)])
    assert set(_meters(parse_usage_stream(output, now=NOW))) == {"weekly"}


@pytest.mark.parametrize(
    "resets_at", [None, 5, "", "tomorrow", "2033-05-18T04:40:00", "1960-01-01T00:00:00Z"]
)
def test_bad_reset_is_omitted_without_losing_the_meter(resets_at: object) -> None:
    output = _with_limits([_row("session", 20, resets_at)])
    meter = _meters(parse_usage_stream(output, now=NOW))["five_hour"]
    assert meter.remaining_percentage == 80
    assert meter.reset_at is None


def _report_without_rate_limits() -> dict[str, Any]:
    report = copy.deepcopy(HAPPY)
    del report["rate_limits"]
    return report


@pytest.mark.parametrize(
    ("output", "category"),
    [
        ("", "malformed_response"),
        ("[" * 200_000, "malformed_response"),
        (json.dumps({"type": "result", "usage_report": HAPPY}), "malformed_response"),
        (_stream("text"), "malformed_response"),
        (_stream(_report_without_rate_limits()), "malformed_response"),
        (_stream({"rate_limits": []}), "malformed_response"),
        (_stream({"rate_limits": {}}), "malformed_response"),
        (_stream({"rate_limits": None}), "upstream"),
        (_with_limits(None), "upstream"),
        (_with_limits({}), "malformed_response"),
        (_with_limits([]), "malformed_response"),
        (_with_limits(["row", _row("weekly_scoped", 5)]), "malformed_response"),
        (_with_limits([_row("session", 5), _row("session", 90)]), "malformed_response"),
    ],
)
def test_changed_or_empty_reports_fail_closed(output: str, category: str) -> None:
    result = parse_usage_stream(output, now=NOW)
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == category


def test_cli_requires_live_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--live" in captured.err
