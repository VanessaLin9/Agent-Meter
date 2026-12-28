"""Claude status-line bridge and mailbox tests. Fully offline and deterministic."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from jsonschema.validators import Draft202012Validator

from agent_meter.claude_bridge import (
    BRIDGE_FAILURE_STDERR,
    BRIDGE_TIMEOUT_STDERR,
    run_bridge,
)
from agent_meter.claude_mailbox import (
    PUBLIC_DESCRIPTOR_SCHEMA_ID,
    PUBLIC_EVENT_SCHEMA_ID,
    ClaudeMailboxDescriptor,
    ClaudeMailboxError,
    ClaudeMailboxStore,
    ClaudeMailboxSuccessEvent,
    dump_descriptor,
    dump_event,
    event_is_newer,
    parse_event,
)
from agent_meter.collector_service import CollectorService
from agent_meter.freshness import DEFAULT_STALE_AFTER_SECONDS
from agent_meter.models import QuotaMeter, UsageSnapshot
from agent_meter.paths import RuntimePaths, resolve_runtime_paths
from agent_meter.provider_registry import ProviderCollectorFactory
from agent_meter.providers.claude import CLAUDE_SOURCE
from agent_meter.service_policy import MAILBOX_POLL_INTERVAL_SECONDS
from agent_meter.settings import EnabledProvider, SettingsWriteRequest
from agent_meter.settings_store import SettingsStore

NOW = 2_000_000_000
FAKE_SECRET = "PLANTED_PROVIDER_TOKEN_VALUE_DO_NOT_EMIT"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "providers" / "claude"
SCHEMA_DIR = Path(__file__).resolve().parents[1] / "schemas"
EVENT_ID_A = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
EVENT_ID_B = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
SERVICE_GENERATION_A = "11111111111111111111111111111111"


class FakeClocks:
    def __init__(self, wall: int = NOW) -> None:
        self._wall = wall
        self._mono = 0.0
        self._order = 1
        self._cond = threading.Condition()
        self._epoch = 0
        self._pending = False

    def now(self) -> int:
        with self._cond:
            return self._wall

    def now_ns(self) -> int:
        with self._cond:
            value = self._order
            self._order += 1
            return value

    def monotonic(self) -> float:
        with self._cond:
            return self._mono

    def wait(self, timeout: float | None) -> None:
        with self._cond:
            if self._pending:
                self._pending = False
                return
            epoch = self._epoch
            if timeout is None:
                while self._epoch == epoch and not self._pending:
                    self._cond.wait()
                self._pending = False
                return
            deadline = self._mono + timeout
            while self._mono < deadline and self._epoch == epoch and not self._pending:
                self._cond.wait()
            self._pending = False

    def notify(self) -> None:
        with self._cond:
            self._pending = True
            self._epoch += 1
            self._cond.notify_all()

    def advance(self, seconds: float) -> None:
        with self._cond:
            self._mono += seconds
            self._wall += int(seconds)
            self._cond.notify_all()


class IdleFactory(ProviderCollectorFactory):
    def collector_for(self, provider_id: EnabledProvider) -> Any:
        def collect(*, now: int, deadline_seconds: float) -> Any:
            raise AssertionError(f"unexpected collect for {provider_id}")

        return collect


class SpyMailbox(ClaudeMailboxStore):
    def __init__(self, paths: RuntimePaths) -> None:
        super().__init__(paths)
        self.load_event_calls = 0
        self.load_descriptor_calls = 0

    def load_event(self) -> Any:
        self.load_event_calls += 1
        return super().load_event()

    def load_descriptor(self) -> Any:
        self.load_descriptor_calls += 1
        return super().load_descriptor()


def _paths(tmp_path: Path) -> RuntimePaths:
    return resolve_runtime_paths(config_dir=tmp_path / "config", cache_dir=tmp_path / "cache")


def _fixture_bytes(name: str) -> bytes:
    return (FIXTURE_DIR / name).read_bytes()


def _save_settings(paths: RuntimePaths, *providers: EnabledProvider) -> None:
    SettingsStore(paths).save(
        SettingsWriteRequest(expected_revision=0, enabled_providers=list(providers))
    )


def _wait_until(predicate: Any, *, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not met before timeout")


def _make_service(
    tmp_path: Path,
    clocks: FakeClocks,
    *,
    mailbox: ClaudeMailboxStore | None = None,
) -> tuple[CollectorService, RuntimePaths, io.StringIO]:
    paths = _paths(tmp_path)
    logs = io.StringIO()
    service = CollectorService(
        paths,
        wall_clock=clocks,
        monotonic_clock=clocks,
        wakeup=clocks,
        collector_factory=IdleFactory(),
        mailbox=mailbox,
        stderr=logs,
        shutdown_deadline_seconds=0.5,
    )
    return service, paths, logs


def _publish_ready(paths: RuntimePaths, *, enabled: bool, generation: int = 1) -> None:
    ClaudeMailboxStore(paths).publish_descriptor(
        ClaudeMailboxDescriptor(
            descriptor_version=1,
            service_ready=True,
            claude_enabled=enabled,
            service_generation=SERVICE_GENERATION_A,
            provider_generation=generation,
        )
    )


def _run_bridge(
    paths: RuntimePaths,
    raw: bytes,
    clocks: FakeClocks,
    *,
    max_bytes: int = 1_048_576,
) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    code = run_bridge(
        io.BytesIO(raw),
        stdout,
        stderr,
        paths=paths,
        wall_clock=clocks,
        now_ns=clocks.now_ns,
        max_bytes=max_bytes,
    )
    return code, stdout.getvalue(), stderr.getvalue()


def _claude_snapshot(service: CollectorService) -> Any:
    view = service.usage()
    assert isinstance(view, UsageSnapshot)
    return view.providers["claude"]


def _wait_claude_ok(service: CollectorService, clocks: FakeClocks) -> Any:
    def _ready() -> bool:
        clocks.notify()
        view = service.usage()
        return isinstance(view, UsageSnapshot) and view.providers["claude"].status == "ok"

    _wait_until(_ready)
    return _claude_snapshot(service)


def _poll_mailbox(clocks: FakeClocks) -> None:
    clocks.notify()
    clocks.advance(MAILBOX_POLL_INTERVAL_SECONDS)


def _success_event(
    *,
    event_id: str = EVENT_ID_A,
    event_order: int = 1,
    observed_at: int = NOW,
    service_generation: str = SERVICE_GENERATION_A,
    provider_generation: int = 1,
    remaining: float = 76.5,
) -> ClaudeMailboxSuccessEvent:
    return ClaudeMailboxSuccessEvent(
        event_version=1,
        event_id=event_id,
        event_order=event_order,
        service_generation=service_generation,
        provider_generation=provider_generation,
        observed_at=observed_at,
        result="success",
        provider_id="claude",
        source="claude_statusline",
        meters=(
            QuotaMeter(
                id="five_hour",
                label="5 hour",
                kind="quota",
                unit="percent",
                remaining_percentage=remaining,
            ),
        ),
    )


def _load_schema(name: str) -> Draft202012Validator:
    schema = json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def test_descriptor_and_event_schemas_accept_allowlisted_documents(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    clocks = FakeClocks()
    _publish_ready(paths, enabled=True)
    code, stdout, stderr = _run_bridge(paths, _fixture_bytes("happy.json"), clocks)
    assert code == 0
    assert stdout == ""
    assert stderr == ""
    descriptor = json.loads(paths.mailbox_descriptor_file.read_text(encoding="utf-8"))
    event = json.loads(paths.mailbox_event_file.read_text(encoding="utf-8"))
    _load_schema("claude-mailbox-descriptor-v1.schema.json").validate(descriptor)
    _load_schema("claude-mailbox-event-v1.schema.json").validate(event)
    assert descriptor["$id"] if "$id" in descriptor else True
    assert PUBLIC_DESCRIPTOR_SCHEMA_ID.endswith("descriptor-v1.schema.json")
    assert PUBLIC_EVENT_SCHEMA_ID.endswith("event-v1.schema.json")
    serialized = json.dumps(event)
    assert FAKE_SECRET not in serialized
    assert "account" not in event
    assert "session_id" not in event
    assert event["observed_at"] == NOW
    assert event["result"] == "success"
    assert event["source"] == CLAUDE_SOURCE


def test_stdin_fixture_bridge_service_normalized_snapshot(tmp_path: Path) -> None:
    clocks = FakeClocks()
    service, paths, logs = _make_service(tmp_path, clocks)
    _save_settings(paths, "claude")
    service.start()
    try:
        waiting = _claude_snapshot(service)
        assert waiting.status == "unavailable"
        code, stdout, stderr = _run_bridge(paths, _fixture_bytes("happy.json"), clocks)
        assert code == 0
        assert stdout == ""
        assert stderr == ""
        _poll_mailbox(clocks)
        snapshot = _wait_claude_ok(service, clocks)
        assert snapshot.collected_at == NOW
        assert snapshot.meters[0].remaining_percentage == 76.5
        assert FAKE_SECRET not in json.dumps(service.usage().model_dump(mode="json"))
        assert FAKE_SECRET not in logs.getvalue()
        event_text = paths.mailbox_event_file.read_text(encoding="utf-8")
        assert FAKE_SECRET not in event_text
        assert stat.S_IMODE(paths.mailbox_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(paths.mailbox_event_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(paths.mailbox_descriptor_file.stat().st_mode) == 0o600
    finally:
        service.stop()


def test_original_claude_cli_stdout_contract_is_unchanged() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "agent_meter.providers.claude"],
        input=_fixture_bytes("happy.json"),
        capture_output=True,
        check=False,
        timeout=5,
    )
    assert completed.returncode == 0
    payload = json.loads(completed.stdout.decode("utf-8"))
    assert payload["result"] == "success"
    assert completed.stderr == b""


def test_bridge_cli_empty_stdout_and_module_entry(tmp_path: Path) -> None:
    home = tmp_path / "home"
    paths = resolve_runtime_paths(home=home)
    clocks = FakeClocks(wall=int(time.time()))
    service = CollectorService(
        paths,
        wall_clock=clocks,
        monotonic_clock=clocks,
        wakeup=clocks,
        collector_factory=IdleFactory(),
        shutdown_deadline_seconds=0.5,
    )
    _save_settings(paths, "claude")
    service.start()
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "agent_meter.claude_bridge"],
            input=_fixture_bytes("happy.json"),
            capture_output=True,
            check=False,
            timeout=5,
            env={"HOME": str(home), "PATH": os.environ.get("PATH", "")},
        )
        assert completed.returncode == 0
        assert completed.stdout == b""
        assert completed.stderr == b""
        assert FAKE_SECRET not in completed.stdout.decode("utf-8")
        _poll_mailbox(clocks)
        snapshot = _wait_claude_ok(service, clocks)
        assert snapshot.status == "ok"
    finally:
        service.stop()


def test_disabled_or_unready_bridge_is_noop_without_parsing(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    clocks = FakeClocks()
    raw = b"{not-json " + FAKE_SECRET.encode()
    code, stdout, stderr = _run_bridge(paths, raw, clocks)
    assert code == 0
    assert stdout == ""
    assert stderr == ""
    assert not paths.mailbox_event_file.exists()

    _publish_ready(paths, enabled=False)
    code, stdout, stderr = _run_bridge(paths, raw, clocks)
    assert code == 0
    assert not paths.mailbox_event_file.exists()
    assert FAKE_SECRET not in stderr


def test_disabled_collector_does_not_read_mailbox(tmp_path: Path) -> None:
    clocks = FakeClocks()
    paths = _paths(tmp_path)
    spy = SpyMailbox(paths)
    service, _paths_obj, _logs = _make_service(tmp_path, clocks, mailbox=spy)
    spy.publish_descriptor(
        ClaudeMailboxDescriptor(
            descriptor_version=1,
            service_ready=True,
            claude_enabled=False,
            service_generation=SERVICE_GENERATION_A,
            provider_generation=1,
        )
    )
    spy.write_event_if_newer(_success_event())
    service.start()
    try:
        _poll_mailbox(clocks)
        time.sleep(0.05)
        assert spy.load_event_calls == 0
        view = service.usage()
        assert not isinstance(view, UsageSnapshot) or "claude" not in view.providers
    finally:
        service.stop()


def test_missing_malformed_oversized_keep_last_good(tmp_path: Path) -> None:
    clocks = FakeClocks()
    service, paths, logs = _make_service(tmp_path, clocks)
    _save_settings(paths, "claude")
    service.start()
    try:
        _run_bridge(paths, _fixture_bytes("happy.json"), clocks)
        _poll_mailbox(clocks)
        first = _wait_claude_ok(service, clocks)
        collected_at = first.collected_at

        for raw in (
            b"",
            _fixture_bytes("malformed.json"),
            _fixture_bytes("no-fresh-api-response.json"),
            _fixture_bytes("happy.json"),
        ):
            max_bytes = 16 if raw == _fixture_bytes("happy.json") else 1_048_576
            code, stdout, stderr = _run_bridge(paths, raw, clocks, max_bytes=max_bytes)
            assert code == 0
            assert stdout == ""
            assert FAKE_SECRET not in stdout
            assert FAKE_SECRET not in stderr
            _poll_mailbox(clocks)

            def _stale() -> bool:
                clocks.notify()
                return bool(_claude_snapshot(service).status == "stale")

            _wait_until(_stale)
            stale = _claude_snapshot(service)
            assert stale.collected_at == collected_at
            assert stale.meters[0].remaining_percentage == 76.5
            event = json.loads(paths.mailbox_event_file.read_text(encoding="utf-8"))
            assert event["result"] == "failure"
            assert FAKE_SECRET not in json.dumps(event)
            assert "account" not in event

        assert FAKE_SECRET not in logs.getvalue()
    finally:
        service.stop()


def test_failure_without_last_good_uses_existing_classification(tmp_path: Path) -> None:
    clocks = FakeClocks()
    service, paths, _logs = _make_service(tmp_path, clocks)
    _save_settings(paths, "claude")
    service.start()
    try:
        code, _stdout, _stderr = _run_bridge(
            paths, _fixture_bytes("no-fresh-api-response.json"), clocks
        )
        assert code == 0
        _poll_mailbox(clocks)

        def _failed() -> bool:
            clocks.notify()
            view = service.usage()
            return isinstance(view, UsageSnapshot) and view.providers["claude"].status == "error"

        _wait_until(_failed)
        snapshot = _claude_snapshot(service)
        assert snapshot.status == "error"
        assert snapshot.collected_at is None
        assert snapshot.error.category == "malformed_response"
    finally:
        service.stop()


def test_reread_same_event_does_not_refresh_collected_at(tmp_path: Path) -> None:
    clocks = FakeClocks()
    service, paths, _logs = _make_service(tmp_path, clocks)
    _save_settings(paths, "claude")
    service.start()
    try:
        _run_bridge(paths, _fixture_bytes("happy.json"), clocks)
        _poll_mailbox(clocks)
        first = _wait_claude_ok(service, clocks)
        collected_at = first.collected_at
        event_before = paths.mailbox_event_file.read_bytes()
        os.utime(paths.mailbox_event_file, (NOW + 50, NOW + 50))
        clocks.advance(10)
        _poll_mailbox(clocks)
        time.sleep(0.05)
        again = _claude_snapshot(service)
        assert again.collected_at == collected_at
        assert again.status == "ok"
        assert paths.mailbox_event_file.read_bytes() == event_before
        clocks.advance(DEFAULT_STALE_AFTER_SECONDS)
        _poll_mailbox(clocks)

        def _stale() -> bool:
            return bool(_claude_snapshot(service).status == "stale")

        _wait_until(_stale)
        stale = _claude_snapshot(service)
        assert stale.collected_at == collected_at
    finally:
        service.stop()


def test_new_success_clears_stale(tmp_path: Path) -> None:
    clocks = FakeClocks()
    service, paths, _logs = _make_service(tmp_path, clocks)
    _save_settings(paths, "claude")
    service.start()
    try:
        _run_bridge(paths, _fixture_bytes("happy.json"), clocks)
        _poll_mailbox(clocks)
        _wait_claude_ok(service, clocks)
        clocks.advance(DEFAULT_STALE_AFTER_SECONDS)
        _poll_mailbox(clocks)
        _wait_until(lambda: _claude_snapshot(service).status == "stale")
        clocks.advance(1)
        _run_bridge(paths, _fixture_bytes("one-window.json"), clocks)
        _poll_mailbox(clocks)

        def _recovered() -> bool:
            clocks.notify()
            snapshot = _claude_snapshot(service)
            return bool(snapshot.status == "ok" and snapshot.meters[0].remaining_percentage == 90)

        _wait_until(_recovered)
        recovered = _claude_snapshot(service)
        event = json.loads(paths.mailbox_event_file.read_text(encoding="utf-8"))
        assert recovered.collected_at == event["observed_at"]
        assert recovered.meters[0].remaining_percentage == 90
    finally:
        service.stop()


def test_consecutive_events_latest_wins_and_tie_break(tmp_path: Path) -> None:
    clocks = FakeClocks()
    service, paths, _logs = _make_service(tmp_path, clocks)
    _save_settings(paths, "claude")
    service.start()
    try:
        generation = service.provider_generation("claude")
        descriptor = ClaudeMailboxStore(paths).load_descriptor()
        assert descriptor is not None
        store = ClaudeMailboxStore(paths)
        older = _success_event(
            event_id=EVENT_ID_A,
            event_order=1,
            observed_at=NOW,
            service_generation=descriptor.service_generation,
            provider_generation=generation,
            remaining=10,
        )
        newer_same_time = _success_event(
            event_id=EVENT_ID_B,
            event_order=2,
            observed_at=NOW,
            service_generation=descriptor.service_generation,
            provider_generation=generation,
            remaining=20,
        )
        assert event_is_newer(newer_same_time, older)
        store.write_event_if_newer(older)
        store.write_event_if_newer(newer_same_time)
        _poll_mailbox(clocks)
        snapshot = _wait_claude_ok(service, clocks)
        assert snapshot.meters[0].remaining_percentage == 20

        late_older = _success_event(
            event_id="cccccccccccccccccccccccccccccccc",
            event_order=3,
            observed_at=NOW - 5,
            service_generation=descriptor.service_generation,
            provider_generation=generation,
            remaining=30,
        )
        assert store.write_event_if_newer(late_older) is False
        loaded = store.load_event()
        assert loaded is not None
        assert loaded.event_id == EVENT_ID_B
        _poll_mailbox(clocks)
        time.sleep(0.05)
        still = _claude_snapshot(service)
        assert still.meters[0].remaining_percentage == 20
        assert still.collected_at == NOW
    finally:
        service.stop()


def test_future_and_malformed_timestamps_are_not_applied(tmp_path: Path) -> None:
    clocks = FakeClocks()
    service, paths, _logs = _make_service(tmp_path, clocks)
    _save_settings(paths, "claude")
    service.start()
    try:
        descriptor = ClaudeMailboxStore(paths).load_descriptor()
        assert descriptor is not None
        generation = service.provider_generation("claude")
        future = _success_event(
            observed_at=NOW + 10_000,
            service_generation=descriptor.service_generation,
            provider_generation=generation,
        )
        ClaudeMailboxStore(paths).write_event_if_newer(future)
        _poll_mailbox(clocks)
        time.sleep(0.05)
        waiting = _claude_snapshot(service)
        assert waiting.status == "unavailable"

        paths.mailbox_event_file.write_text(
            json.dumps(
                {
                    **dump_event(future),
                    "observed_at": "tomorrow",
                    "account": FAKE_SECRET,
                }
            ),
            encoding="utf-8",
        )
        os.chmod(paths.mailbox_event_file, 0o600)
        _poll_mailbox(clocks)
        time.sleep(0.05)
        still = _claude_snapshot(service)
        assert still.status == "unavailable"
        assert FAKE_SECRET not in json.dumps(service.usage().model_dump(mode="json"))
    finally:
        service.stop()


def test_restart_and_disable_enable_reject_leftover_generation(tmp_path: Path) -> None:
    clocks = FakeClocks()
    service, paths, _logs = _make_service(tmp_path, clocks)
    _save_settings(paths, "claude")
    service.start()
    try:
        _run_bridge(paths, _fixture_bytes("happy.json"), clocks)
        _poll_mailbox(clocks)
        first = _wait_claude_ok(service, clocks)
        leftover = json.loads(paths.mailbox_event_file.read_text(encoding="utf-8"))
        collected_at = first.collected_at
        service.stop()

        service.start()
        restored = _claude_snapshot(service)
        assert restored.collected_at == collected_at
        _poll_mailbox(clocks)
        time.sleep(0.05)
        after_restart = _claude_snapshot(service)
        assert after_restart.collected_at == collected_at
        current = ClaudeMailboxStore(paths).load_descriptor()
        assert current is not None
        assert leftover["service_generation"] != current.service_generation
        assert leftover["provider_generation"] != current.provider_generation

        service.apply_settings(SettingsWriteRequest(expected_revision=1, enabled_providers=[]))
        disabled_bridge = _run_bridge(paths, _fixture_bytes("one-window.json"), clocks)
        assert disabled_bridge[0] == 0
        service.apply_settings(
            SettingsWriteRequest(expected_revision=2, enabled_providers=["claude"])
        )
        _poll_mailbox(clocks)
        time.sleep(0.05)
        reenabled = _claude_snapshot(service)
        assert reenabled.collected_at == collected_at
        assert reenabled.meters[0].remaining_percentage == 76.5

        _run_bridge(paths, _fixture_bytes("one-window.json"), clocks)
        _poll_mailbox(clocks)

        def _updated() -> bool:
            clocks.notify()
            snapshot = _claude_snapshot(service)
            return bool(snapshot.status == "ok" and snapshot.meters[0].remaining_percentage == 90)

        _wait_until(_updated)
        updated = _claude_snapshot(service)
        assert updated.meters[0].remaining_percentage == 90
    finally:
        service.stop()


def test_new_process_restart_rejects_leftover_event_and_late_writer(tmp_path: Path) -> None:
    clocks = FakeClocks()
    first, paths, _logs = _make_service(tmp_path, clocks)
    _save_settings(paths, "claude")
    first.start()
    try:
        _run_bridge(paths, _fixture_bytes("happy.json"), clocks)
        _poll_mailbox(clocks)
        snapshot = _wait_claude_ok(first, clocks)
        collected_at = snapshot.collected_at
        leftover = json.loads(paths.mailbox_event_file.read_text(encoding="utf-8"))
        old_descriptor = ClaudeMailboxStore(paths).load_descriptor()
        assert old_descriptor is not None
    finally:
        first.stop()

    restarted_clocks = FakeClocks()
    second, _paths_obj, _logs = _make_service(tmp_path, restarted_clocks)
    second.start()
    try:
        restored = _claude_snapshot(second)
        assert restored.collected_at == collected_at
        assert restored.meters[0].remaining_percentage == 76.5
        current = ClaudeMailboxStore(paths).load_descriptor()
        assert current is not None
        assert current.service_generation != old_descriptor.service_generation
        assert leftover["service_generation"] == old_descriptor.service_generation
        _poll_mailbox(restarted_clocks)
        time.sleep(0.05)
        after_leftover = _claude_snapshot(second)
        assert after_leftover.collected_at == collected_at
        assert after_leftover.meters[0].remaining_percentage == 76.5

        late = _success_event(
            event_id="dddddddddddddddddddddddddddddddd",
            event_order=99,
            observed_at=NOW + 20,
            service_generation=old_descriptor.service_generation,
            provider_generation=old_descriptor.provider_generation,
            remaining=11,
        )
        ClaudeMailboxStore(paths).write_event_if_newer(late)
        _poll_mailbox(restarted_clocks)
        time.sleep(0.05)
        after_late = _claude_snapshot(second)
        assert after_late.collected_at == collected_at
        assert after_late.meters[0].remaining_percentage == 76.5

        # Late writer may occupy latest-event.json with a newer observed_at.
        # A legitimate post-restart event must still win by receive time.
        restarted_clocks.advance(30)
        _run_bridge(paths, _fixture_bytes("one-window.json"), restarted_clocks)
        _poll_mailbox(restarted_clocks)

        def _updated() -> bool:
            restarted_clocks.notify()
            view = _claude_snapshot(second)
            return bool(view.status == "ok" and view.meters[0].remaining_percentage == 90)

        _wait_until(_updated)
        updated = _claude_snapshot(second)
        assert updated.meters[0].remaining_percentage == 90
        new_event = json.loads(paths.mailbox_event_file.read_text(encoding="utf-8"))
        assert new_event["service_generation"] == current.service_generation
        assert updated.collected_at == new_event["observed_at"]
    finally:
        second.stop()


def test_late_writer_with_old_generation_is_ignored(tmp_path: Path) -> None:
    clocks = FakeClocks()
    service, paths, _logs = _make_service(tmp_path, clocks)
    _save_settings(paths, "claude")
    service.start()
    try:
        descriptor = ClaudeMailboxStore(paths).load_descriptor()
        assert descriptor is not None
        old_generation = descriptor.provider_generation
        service.apply_settings(SettingsWriteRequest(expected_revision=1, enabled_providers=[]))
        service.apply_settings(
            SettingsWriteRequest(expected_revision=2, enabled_providers=["claude"])
        )
        late = _success_event(
            provider_generation=old_generation,
            service_generation=descriptor.service_generation,
            remaining=11,
        )
        ClaudeMailboxStore(paths).write_event_if_newer(late)
        _poll_mailbox(clocks)
        time.sleep(0.05)
        snapshot = _claude_snapshot(service)
        assert snapshot.status == "unavailable"
    finally:
        service.stop()


def test_readonly_mailbox_and_symlink_do_not_clobber_or_leak(tmp_path: Path) -> None:
    clocks = FakeClocks()
    service, paths, logs = _make_service(tmp_path, clocks)
    _save_settings(paths, "claude")
    service.start()
    try:
        _run_bridge(paths, _fixture_bytes("happy.json"), clocks)
        _poll_mailbox(clocks)
        first = _wait_claude_ok(service, clocks)
        collected_at = first.collected_at
        os.chmod(paths.mailbox_dir, 0o500)
        code, stdout, stderr = _run_bridge(paths, _fixture_bytes("one-window.json"), clocks)
        assert code == 1
        assert stdout == ""
        assert stderr == BRIDGE_FAILURE_STDERR
        assert FAKE_SECRET not in stderr
        os.chmod(paths.mailbox_dir, 0o700)
        _poll_mailbox(clocks)
        time.sleep(0.05)
        kept = _claude_snapshot(service)
        assert kept.collected_at == collected_at
        assert kept.meters[0].remaining_percentage == 76.5

        outside = tmp_path / "outside.json"
        outside.write_text(FAKE_SECRET, encoding="utf-8")
        paths.mailbox_event_file.unlink()
        os.symlink(outside, paths.mailbox_event_file)
        code, stdout, stderr = _run_bridge(paths, _fixture_bytes("one-window.json"), clocks)
        assert code == 1
        assert stderr == BRIDGE_FAILURE_STDERR
        assert outside.read_text(encoding="utf-8") == FAKE_SECRET
        assert FAKE_SECRET not in logs.getvalue()
    finally:
        if paths.mailbox_dir.exists():
            os.chmod(paths.mailbox_dir, 0o700)
        service.stop()


def test_service_offline_bridge_exits_quickly_without_raw_output(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    clocks = FakeClocks()
    started = time.monotonic()
    code, stdout, stderr = _run_bridge(
        paths, _fixture_bytes("happy.json") + FAKE_SECRET.encode(), clocks
    )
    elapsed = time.monotonic() - started
    assert elapsed < 2.0
    assert code == 0
    assert stdout == ""
    assert stderr == ""
    assert not paths.mailbox_event_file.exists()


def test_broken_stderr_pipe_does_not_raise(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    clocks = FakeClocks()
    _publish_ready(paths, enabled=True)
    os.chmod(paths.mailbox_dir, 0o500)

    class BoomStderr:
        def write(self, _text: str) -> int:
            raise BrokenPipeError()

        def flush(self) -> None:
            return None

    stdout = io.StringIO()
    code = run_bridge(
        io.BytesIO(_fixture_bytes("happy.json")),
        stdout,
        BoomStderr(),  # type: ignore[arg-type]
        paths=paths,
        wall_clock=clocks,
        now_ns=clocks.now_ns,
    )
    os.chmod(paths.mailbox_dir, 0o700)
    assert code == 1
    assert stdout.getvalue() == ""


def test_timeout_stderr_is_fixed_and_sanitized(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    clocks = FakeClocks()
    _publish_ready(paths, enabled=True)

    class SlowStdin(io.BytesIO):
        def fileno(self) -> int:
            raise io.UnsupportedOperation()

        def read(self, _size: int | None = -1) -> bytes:
            time.sleep(0.05)
            return super().read(_size)

    stdout = io.StringIO()
    stderr = io.StringIO()
    code = run_bridge(
        SlowStdin(_fixture_bytes("happy.json")),
        stdout,
        stderr,
        paths=paths,
        wall_clock=clocks,
        now_ns=clocks.now_ns,
        timeout_seconds=0.0,
    )
    assert code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == BRIDGE_TIMEOUT_STDERR
    assert FAKE_SECRET not in stderr.getvalue()
    assert not paths.mailbox_event_file.exists()


def test_codex_still_collects_when_claude_has_no_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_meter.cache import ProviderCollectionSuccess

    class CodexFactory(ProviderCollectorFactory):
        def collector_for(self, provider_id: EnabledProvider) -> Any:
            def collect(*, now: int, deadline_seconds: float) -> ProviderCollectionSuccess:
                assert provider_id == "codex"
                return ProviderCollectionSuccess(
                    provider_id="codex",
                    source="codex_app_server",
                    collected_at=now,
                    meters=(
                        QuotaMeter(
                            id="five_hour",
                            label="5 hour",
                            kind="quota",
                            unit="percent",
                            remaining_percentage=82,
                        ),
                    ),
                )

            return collect

    monkeypatch.setattr(
        "agent_meter.providers.claude.collect_statusline_bytes",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("parsed raw")),
    )
    clocks = FakeClocks()
    paths = _paths(tmp_path)
    service = CollectorService(
        paths,
        wall_clock=clocks,
        monotonic_clock=clocks,
        wakeup=clocks,
        collector_factory=CodexFactory(),
        shutdown_deadline_seconds=0.5,
    )
    _save_settings(paths, "codex")
    service.start()
    try:

        def _ready() -> bool:
            view = service.usage()
            return isinstance(view, UsageSnapshot) and "codex" in view.providers

        _wait_until(_ready)
        snapshot = service.usage()
        assert isinstance(snapshot, UsageSnapshot)
        assert set(snapshot.providers) == {"codex"}
        assert snapshot.providers["codex"].status == "ok"
    finally:
        service.stop()


def test_parse_event_rejects_raw_statusline_payload() -> None:
    with pytest.raises(ClaudeMailboxError):
        parse_event(json.loads(_fixture_bytes("happy.json")))


def test_descriptor_dump_has_no_credential_fields(tmp_path: Path) -> None:
    descriptor = ClaudeMailboxDescriptor(
        descriptor_version=1,
        service_ready=True,
        claude_enabled=True,
        service_generation=SERVICE_GENERATION_A,
        provider_generation=3,
    )
    dumped = dump_descriptor(descriptor)
    assert set(dumped) == {
        "descriptor_version",
        "service_ready",
        "claude_enabled",
        "service_generation",
        "provider_generation",
    }
