"""Offline desktop E2E: real HTTP, UI assets, and disk cache（B2-07）.

Fake providers and clocks only. No live login state or upstream requests.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from jsonschema.validators import Draft202012Validator

from agent_meter.cache_store import PersistentSnapshotCache, SnapshotCacheStore
from agent_meter.models import parse_usage_snapshot
from agent_meter.schema_resources import read_schema_text
from agent_meter.service_policy import CURSOR_POLL_INTERVAL_SECONDS
from agent_meter.settings_store import SettingsStore
from e2e_harness import (
    FAKE_SECRET,
    DesktopHarness,
    SpyFactory,
    default_success_factory,
    running_harness,
    wait_until,
)

USAGE_SCHEMA = json.loads(read_schema_text("usage-v0.1.schema.json"))
ERROR_SCHEMA = json.loads(read_schema_text("error-v1.schema.json"))


def _assert_error(response: httpx.Response, *, status: int, code: str) -> None:
    assert response.status_code == status
    payload = response.json()
    Draft202012Validator(ERROR_SCHEMA).validate(payload)
    assert payload["error"]["code"] == code
    rendered = response.text
    assert FAKE_SECRET not in rendered
    assert "Traceback" not in rendered


def _usage_ready(harness: DesktopHarness) -> bool:
    return harness.get("/usage").status_code == 200


def test_ui_assets_and_idle_start_use_real_http(tmp_path: Path) -> None:
    factory = SpyFactory()
    with running_harness(tmp_path, factory) as harness:
        index = harness.get("/")
        assert index.status_code == 200
        assert "Agent Meter" in index.text
        assert 'src="/assets/app.js"' in index.text
        script = harness.get("/assets/app.js")
        dashboard = harness.get("/assets/dashboard/dashboard.js")
        css = harness.get("/assets/app.css")
        assert script.status_code == 200
        assert dashboard.status_code == 200
        assert css.status_code == 200
        settings = harness.get("/settings")
        assert settings.status_code == 200
        assert settings.json()["enabled_providers"] == []
        health = harness.get("/health")
        assert health.json() == {"state": "idle"}
        _assert_error(harness.get("/usage"), status=503, code="no_enabled_providers")
        assert factory.collect_calls == []


def test_enable_codex_and_cursor_without_claude(tmp_path: Path) -> None:
    factory = default_success_factory()
    with running_harness(tmp_path, factory) as harness:
        saved = harness.put_settings(0, ["codex", "cursor"])
        assert saved.status_code == 200
        assert saved.json()["enabled_providers"] == ["codex", "cursor"]
        wait_until(lambda: _usage_ready(harness))
        usage = harness.get("/usage")
        Draft202012Validator(USAGE_SCHEMA).validate(usage.json())
        parse_usage_snapshot(usage.json())
        assert set(usage.json()["providers"]) == {"codex", "cursor"}
        assert "claude" not in usage.json()["providers"]
        disk = json.loads(harness.paths.settings_file.read_text(encoding="utf-8"))
        assert disk["enabled_providers"] == ["codex", "cursor"]
        assert harness.paths.snapshot_cache_file.is_file()
        assert "claude" not in factory.collect_calls
        assert set(factory.collect_calls) <= {"codex", "cursor"}


def test_all_disabled_stays_idle_with_zero_io(tmp_path: Path) -> None:
    factory = default_success_factory()
    with running_harness(tmp_path, factory) as harness:
        saved = harness.put_settings(0, [])
        assert saved.status_code == 200
        health = harness.get("/health")
        assert health.json() == {"state": "idle"}
        _assert_error(harness.get("/usage"), status=503, code="no_enabled_providers")
        assert factory.collect_calls == []


def test_restart_restores_settings_and_last_good(tmp_path: Path) -> None:
    factory = default_success_factory()
    with running_harness(tmp_path, factory) as harness:
        assert harness.put_settings(0, ["codex", "cursor"]).status_code == 200
        wait_until(lambda: _usage_ready(harness))
        first = harness.get("/usage").json()
        collected = first["providers"]["codex"]["collected_at"]
        harness.restart()
        settings = harness.get("/settings")
        assert settings.json()["enabled_providers"] == ["codex", "cursor"]
        wait_until(lambda: _usage_ready(harness))
        restored = harness.get("/usage").json()
        assert restored["providers"]["codex"]["meters"][0]["remaining_percentage"] == 82
        assert restored["providers"]["codex"]["collected_at"] == collected
        assert restored["providers"]["cursor"]["meters"][0]["remaining_percentage"] == 36.55


def test_provider_timeout_keeps_last_good_without_false_zero(tmp_path: Path) -> None:
    factory = default_success_factory()
    with running_harness(tmp_path, factory) as harness:
        assert harness.put_settings(0, ["codex", "cursor"]).status_code == 200
        wait_until(lambda: _usage_ready(harness))
        factory.set_result("cursor", TimeoutError(FAKE_SECRET))
        harness.clocks.advance(CURSOR_POLL_INTERVAL_SECONDS)
        wait_until(
            lambda: "cursor" in factory.collect_calls and factory.collect_calls.count("cursor") >= 2
        )
        usage = harness.get("/usage")
        assert usage.status_code == 200
        cursor = usage.json()["providers"]["cursor"]
        assert cursor["status"] == "stale"
        remaining = cursor["meters"][0]["remaining_percentage"]
        assert remaining == 36.55
        assert remaining != 0
        # Fake collectors keep collected_at at NOW, so a 900s jump also ages Codex.
        # The invariant is that Cursor timeout must not wipe Codex meters.
        codex = usage.json()["providers"]["codex"]
        assert codex["status"] in {"ok", "stale"}
        assert codex["meters"][0]["remaining_percentage"] == 82
        assert FAKE_SECRET not in usage.text


def test_invalid_upstream_does_not_break_the_other_provider(tmp_path: Path) -> None:
    factory = default_success_factory()
    factory.set_result("cursor", {"raw": FAKE_SECRET, "remaining_percentage": 0})
    with running_harness(tmp_path, factory) as harness:
        assert harness.put_settings(0, ["codex", "cursor"]).status_code == 200
        wait_until(lambda: _usage_ready(harness))
        usage = harness.get("/usage").json()
        assert usage["providers"]["codex"]["status"] == "ok"
        assert usage["providers"]["codex"]["meters"][0]["remaining_percentage"] == 82
        cursor = usage["providers"]["cursor"]
        assert cursor["status"] in {"error", "unavailable"}
        assert cursor["meters"] == []
        assert FAKE_SECRET not in json.dumps(usage)


def test_atomic_settings_write_failure_keeps_runtime(tmp_path: Path) -> None:
    factory = default_success_factory()
    paths_holder: dict[str, Path] = {}

    def boom(_source: Path, _destination: Path) -> None:
        raise OSError(f"replace failed {FAKE_SECRET}")

    with running_harness(tmp_path, factory) as harness:
        paths_holder["settings"] = harness.paths.settings_file
        store = SettingsStore(harness.paths, replace=boom)
        harness.service._settings_store = store  # noqa: SLF001
        failed = harness.put_settings(0, ["codex"])
        _assert_error(failed, status=503, code="save_failed")
        settings = harness.get("/settings")
        assert settings.json()["enabled_providers"] == []
        assert settings.json()["revision"] == 0
        assert factory.collect_calls == []
        assert not harness.paths.settings_file.exists()


def test_save_conflict_does_not_overwrite(tmp_path: Path) -> None:
    factory = default_success_factory()
    with running_harness(tmp_path, factory) as harness:
        first = harness.put_settings(0, ["codex"])
        assert first.status_code == 200
        conflict = harness.put_settings(0, ["cursor"])
        _assert_error(conflict, status=409, code="revision_conflict")
        settings = harness.get("/settings")
        assert settings.json()["enabled_providers"] == ["codex"]
        assert settings.json()["revision"] == 1


def test_connection_recovery_after_restart(tmp_path: Path) -> None:
    factory = default_success_factory()
    harness = DesktopHarness(tmp_path, factory)
    harness.start()
    try:
        assert harness.put_settings(0, ["codex"]).status_code == 200
        wait_until(lambda: _usage_ready(harness))
        harness.stop()
        try:
            harness.get("/health")
            raise AssertionError("stopped service still accepted HTTP")
        except Exception:
            pass
        harness.restart()
        wait_until(lambda: harness.get("/health").status_code == 200)
        wait_until(lambda: _usage_ready(harness))
        usage = harness.get("/usage").json()
        assert usage["providers"]["codex"]["meters"][0]["remaining_percentage"] == 82
    finally:
        harness.stop()


def test_disable_then_restart_does_not_resurrect_provider(tmp_path: Path) -> None:
    factory = default_success_factory()
    with running_harness(tmp_path, factory) as harness:
        assert harness.put_settings(0, ["codex", "cursor"]).status_code == 200
        wait_until(lambda: _usage_ready(harness))
        disabled = harness.put_settings(1, ["codex"])
        assert disabled.status_code == 200
        wait_until(lambda: set(harness.get("/usage").json()["providers"]) == {"codex"})
        calls_after_disable = list(factory.collect_calls)
        harness.restart()
        wait_until(lambda: _usage_ready(harness))
        usage = harness.get("/usage").json()
        assert set(usage["providers"]) == {"codex"}
        assert "cursor" not in usage["providers"]
        assert factory.collect_calls.count("cursor") == calls_after_disable.count("cursor")


def test_cache_write_failure_still_serves_memory_snapshot(tmp_path: Path) -> None:
    factory = default_success_factory()

    def boom(_source: Path, destination: Path) -> None:
        raise OSError(f"disk full {destination} {FAKE_SECRET}")

    harness = DesktopHarness(tmp_path, factory)
    cache = PersistentSnapshotCache(SnapshotCacheStore(harness.paths, replace=boom), harness.clocks)
    harness.cache = cache
    harness.service._cache = cache  # noqa: SLF001
    harness.start()
    try:
        assert harness.put_settings(0, ["codex"]).status_code == 200
        wait_until(lambda: _usage_ready(harness))
        wait_until(lambda: harness.get("/health").json()["state"] == "degraded")
        usage = harness.get("/usage")
        assert usage.status_code == 200
        assert usage.json()["providers"]["codex"]["meters"][0]["remaining_percentage"] == 82
        health = harness.get("/health").json()
        assert health["error"]["code"] == "cache_error"
        assert FAKE_SECRET not in usage.text
        assert FAKE_SECRET not in harness.stderr_text()
    finally:
        harness.stop()
