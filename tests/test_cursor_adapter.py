"""Cursor CLI /usage adapter tests.

Clock, the real Cursor CLI, login files, and live /usage are never used.
Screens and account values are fictional.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from agent_meter.account_cursor import read_cursor_account
from agent_meter.cache import ProviderCollectionFailure, ProviderCollectionSuccess
from agent_meter.models import QuotaMeter
from agent_meter.providers.cursor import (
    CURSOR_PROVIDER_ID,
    CURSOR_SOURCE,
    collect,
    main,
    parse_usage_screen,
)
from agent_meter.providers.cursor_cli import load_chat_id
from agent_meter.providers.result_dump import dump_collection_result

NOW = 2_000_000_000
FAKE_SECRET = "PLANTED_PROVIDER_TOKEN_VALUE_DO_NOT_EMIT"
FAKE_CLI = Path(__file__).resolve().parent / "fixtures" / "providers" / "cursor" / "fake_cli.py"
HAPPY_SCREEN = (
    Path(__file__).resolve().parent / "fixtures" / "providers" / "cursor" / "usage-happy.txt"
)
CHAT_ID = "11111111-2222-4333-8444-555555555555"


def _quota(result: ProviderCollectionSuccess, meter_id: str) -> QuotaMeter:
    matched = [meter for meter in result.meters if meter.id == meter_id]
    assert len(matched) == 1
    meter = matched[0]
    assert isinstance(meter, QuotaMeter)
    return meter


def _collect(
    tmp_path: Path,
    *,
    scenario: str = "happy",
    deadline_seconds: float = 8.0,
) -> tuple[ProviderCollectionSuccess | ProviderCollectionFailure, Path]:
    home = tmp_path / "home"
    home.mkdir()
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    log_path = tmp_path / "cli.log"
    result = collect(
        now=NOW,
        deadline_seconds=deadline_seconds,
        command=[sys.executable, str(FAKE_CLI)],
        config_dir=config_dir,
        home=home,
        env={
            "FAKE_CURSOR_SCENARIO": scenario,
            "FAKE_CURSOR_LOG": str(log_path),
            "FAKE_CURSOR_EMAIL": "demo-cursor@example.test",
            "HOME": str(home),
        },
    )
    return result, log_path


def test_parse_happy_screen_maps_auto_api_and_utc_date() -> None:
    result = parse_usage_screen(HAPPY_SCREEN.read_text(encoding="utf-8"), now=NOW)
    assert isinstance(result, ProviderCollectionSuccess)
    assert result.source == CURSOR_SOURCE
    assert [meter.id for meter in result.meters] == ["cursor_models", "other_models"]
    auto = _quota(result, "cursor_models")
    api = _quota(result, "other_models")
    assert auto.remaining_percentage == 90
    assert api.remaining_percentage == 60
    assert auto.reset_date == "03-07"
    assert api.reset_date == "03-07"
    assert auto.reset_at is None
    dumped = json.dumps(dump_collection_result(result))
    assert FAKE_SECRET not in dumped
    assert "Included" not in dumped
    assert "on_demand" not in dumped


def test_parse_percentage_boundaries_zero_and_full_are_valid() -> None:
    screen = "\n".join(
        [
            " Usage • Pro",
            "   Auto          0% used",
            "   API           100% used",
        ]
    )
    result = parse_usage_screen(screen, now=NOW)
    assert isinstance(result, ProviderCollectionSuccess)
    assert _quota(result, "cursor_models").remaining_percentage == 100
    assert _quota(result, "other_models").remaining_percentage == 0
    assert "reset_date" not in _quota(result, "cursor_models").model_dump(exclude_unset=True)


def test_parse_out_of_range_percentage_fails_closed() -> None:
    screen = "\n".join(
        [
            " Usage • Pro",
            "   Auto          101% used",
            "   API           40% used",
        ]
    )
    result = parse_usage_screen(screen, now=NOW)
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "malformed_response"


def test_parse_missing_pool_fails_closed() -> None:
    screen = "\n".join(
        [
            " Usage • Pro",
            "   Auto          10% used",
        ]
    )
    result = parse_usage_screen(screen, now=NOW)
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "malformed_response"


def test_happy_cli_query_reuses_chat_id_and_hides_secrets(tmp_path: Path) -> None:
    first, log_path = _collect(tmp_path)
    assert isinstance(first, ProviderCollectionSuccess)
    assert first.provider_id == CURSOR_PROVIDER_ID
    assert _quota(first, "cursor_models").remaining_percentage == 90
    chat_file = tmp_path / "config" / "cursor-cli" / "chat-id"
    assert load_chat_id(chat_file) == CHAT_ID
    second = collect(
        now=NOW + 1,
        deadline_seconds=8.0,
        command=[sys.executable, str(FAKE_CLI)],
        config_dir=tmp_path / "config",
        home=tmp_path / "home",
        env={
            "FAKE_CURSOR_SCENARIO": "happy",
            "FAKE_CURSOR_LOG": str(log_path),
            "FAKE_CURSOR_EMAIL": "demo-cursor@example.test",
            "HOME": str(tmp_path / "home"),
        },
    )
    assert isinstance(second, ProviderCollectionSuccess)
    log = log_path.read_text(encoding="utf-8")
    assert log.count(f"resume:{CHAT_ID}") == 2
    assert "submitted-other" not in log
    dumped = json.dumps(dump_collection_result(first)) + log
    assert FAKE_SECRET not in dumped
    assert "demo-cursor@example.test" not in dumped


def test_create_chat_fallback_records_workspace_chat_id(tmp_path: Path) -> None:
    result, log_path = _collect(tmp_path, scenario="create_chat_unavailable")
    assert isinstance(result, ProviderCollectionSuccess)
    assert "opened-without-resume" in log_path.read_text(encoding="utf-8")
    assert load_chat_id(tmp_path / "config" / "cursor-cli" / "chat-id") == CHAT_ID


def test_missing_cli_is_not_installed(tmp_path: Path) -> None:
    result = collect(
        now=NOW,
        deadline_seconds=2.0,
        command=[str(tmp_path / "missing-cursor-agent")],
        config_dir=tmp_path / "config",
        home=tmp_path / "home",
    )
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "not_installed"


def test_unauthenticated_cli_is_not_authenticated(tmp_path: Path) -> None:
    result, _log = _collect(tmp_path, scenario="not_authenticated")
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "not_authenticated"
    assert FAKE_SECRET not in result.message


def test_usage_not_selected_does_not_submit(tmp_path: Path) -> None:
    result, log_path = _collect(tmp_path, scenario="usage_not_selected")
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "malformed_response"
    log = log_path.read_text(encoding="utf-8")
    assert "submitted-other" not in log
    assert "key:'\\r'" not in log


def test_changed_screen_is_malformed(tmp_path: Path) -> None:
    result, _log = _collect(tmp_path, scenario="malformed")
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "malformed_response"
    assert FAKE_SECRET not in result.message


def test_delayed_usage_rows_wait_until_quota_is_visible(tmp_path: Path) -> None:
    result, _log = _collect(tmp_path, scenario="delayed_usage", deadline_seconds=8.0)
    assert isinstance(result, ProviderCollectionSuccess)
    assert _quota(result, "cursor_models").remaining_percentage == 90
    assert _quota(result, "other_models").remaining_percentage == 60


def test_account_changed_during_query_is_malformed(tmp_path: Path) -> None:
    result, _log = _collect(tmp_path, scenario="account_changed")
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "malformed_response"
    assert "demo-cursor@example.test" not in result.message
    assert "other-cursor@example.test" not in result.message
    assert FAKE_SECRET not in result.message


def test_status_crash_without_json_is_malformed(tmp_path: Path) -> None:
    result, _log = _collect(tmp_path, scenario="status_crash")
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "malformed_response"


def test_cli_usage_failure_is_upstream(tmp_path: Path) -> None:
    result, _log = _collect(tmp_path, scenario="upstream")
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "upstream"


def test_timeout_cleans_up_cli_process(tmp_path: Path) -> None:
    started = time.monotonic()
    result, log_path = _collect(tmp_path, scenario="timeout", deadline_seconds=1.5)
    elapsed = time.monotonic() - started
    assert isinstance(result, ProviderCollectionFailure)
    assert result.category == "timeout"
    assert elapsed < 8
    _assert_no_fake_cli_left()
    assert FAKE_SECRET not in result.message
    if log_path.exists():
        assert FAKE_SECRET not in log_path.read_text(encoding="utf-8")


def test_cleanup_kills_spawned_child(tmp_path: Path) -> None:
    result, _log = _collect(tmp_path, scenario="spawn_child")
    assert isinstance(result, ProviderCollectionSuccess)
    _assert_no_fake_cli_left()


def test_overlapping_collect_waits_or_times_out(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    env = {
        "FAKE_CURSOR_SCENARIO": "timeout",
        "FAKE_CURSOR_LOG": str(tmp_path / "cli.log"),
        "HOME": str(home),
    }
    first_done: list[ProviderCollectionFailure | ProviderCollectionSuccess] = []

    def run_first() -> None:
        first_done.append(
            collect(
                now=NOW,
                deadline_seconds=2.0,
                command=[sys.executable, str(FAKE_CLI)],
                config_dir=config_dir,
                home=home,
                env=env,
            )
        )

    import threading

    thread = threading.Thread(target=run_first)
    thread.start()
    time.sleep(0.2)
    second = collect(
        now=NOW,
        deadline_seconds=0.4,
        command=[sys.executable, str(FAKE_CLI)],
        config_dir=config_dir,
        home=home,
        env=env,
    )
    thread.join(timeout=8)
    assert isinstance(second, ProviderCollectionFailure)
    assert second.category == "timeout"
    assert first_done
    _assert_no_fake_cli_left()


def test_account_read_waits_for_the_cursor_query_lock(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    env = {
        "FAKE_CURSOR_SCENARIO": "timeout",
        "FAKE_CURSOR_LOG": str(tmp_path / "cli.log"),
        "FAKE_CURSOR_EMAIL": "demo-cursor@example.test",
        "HOME": str(home),
    }
    first_done: list[ProviderCollectionFailure | ProviderCollectionSuccess] = []

    def run_first() -> None:
        first_done.append(
            collect(
                now=NOW,
                deadline_seconds=2.0,
                command=[sys.executable, str(FAKE_CLI)],
                config_dir=config_dir,
                home=home,
                env=env,
            )
        )

    import threading

    thread = threading.Thread(target=run_first)
    thread.start()
    time.sleep(0.2)
    label = read_cursor_account(
        command=[sys.executable, str(FAKE_CLI)],
        config_dir=config_dir,
        home=home,
        env=env,
        deadline_seconds=0.4,
    )
    thread.join(timeout=8)
    assert label is None
    assert first_done
    _assert_no_fake_cli_left()


def test_account_comes_from_cli_status_and_stays_private(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "cursor-cli").mkdir()
    label = read_cursor_account(
        command=[sys.executable, str(FAKE_CLI)],
        config_dir=config_dir,
        home=home,
        env={
            "FAKE_CURSOR_SCENARIO": "happy",
            "FAKE_CURSOR_EMAIL": "demo-cursor@example.test",
            "HOME": str(home),
        },
    )
    assert label is not None
    assert label.label == "demo-cursor@example.test"
    dumped = json.dumps(label.model_dump())
    assert FAKE_SECRET not in dumped
    assert "userId" not in dumped


def test_default_cli_requires_live_flag() -> None:
    assert main([]) == 2


def _assert_no_fake_cli_left() -> None:
    output = os.popen("ps -axo pid=,command=").read()
    leftovers = [
        line
        for line in output.splitlines()
        if "fake_cli.py" in line or ("sleep 30" in line and "fake" in line)
    ]
    # The helper only flags this test's fake CLI, not unrelated Cursor sessions.
    assert leftovers == []
