"""Manual refresh endpoint, cooldown, and in-flight dedup. Offline fakes only."""

from __future__ import annotations

import io
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jsonschema.validators import Draft202012Validator

from agent_meter.cache import ProviderCollectionFailure, ProviderCollectionSuccess
from agent_meter.collector_service import CollectorService
from agent_meter.http_api import CSRF_HEADER, create_app
from agent_meter.http_config import DEFAULT_PORT
from agent_meter.models import QuotaMeter, parse_usage_snapshot
from agent_meter.paths import resolve_runtime_paths
from agent_meter.provider_registry import ProviderCollectorFactory
from agent_meter.providers.claude import CLAUDE_PROVIDER_ID
from agent_meter.providers.codex_rpc import CODEX_SOURCE
from agent_meter.providers.cursor_rpc import CURSOR_SOURCE
from agent_meter.service_policy import MANUAL_REFRESH_COOLDOWN_SECONDS, POLL_INTERVAL_SECONDS
from agent_meter.settings import EnabledProvider, SettingsWriteRequest
from agent_meter.settings_store import SettingsStore

NOW = 2_000_000_000
PORT = DEFAULT_PORT
ORIGIN = f"http://127.0.0.1:{PORT}"
HOST = f"127.0.0.1:{PORT}"
FAKE_SECRET = "PLANTED_PROVIDER_TOKEN_VALUE_DO_NOT_EMIT"
FAKE_CSRF = "test-csrf-token-ok"
PRIVATE_PATH_MARKER = "/Users/example/Library/Application Support/Agent Meter/settings.json"
REPO_ROOT = Path(__file__).resolve().parents[1]
REFRESH_SCHEMA = json.loads((REPO_ROOT / "schemas" / "refresh-v1.schema.json").read_text())
ERROR_SCHEMA = json.loads((REPO_ROOT / "schemas" / "error-v1.schema.json").read_text())
USAGE_SCHEMA = json.loads((REPO_ROOT / "schemas" / "usage-v0.1.schema.json").read_text())
HEALTH_SCHEMA = json.loads((REPO_ROOT / "schemas" / "health-v1.schema.json").read_text())


class FakeClocks:
    def __init__(self, wall: int = NOW) -> None:
        self._wall = wall
        self._mono = 0.0
        self._cond = threading.Condition()
        self._epoch = 0
        self._pending = False

    def now(self) -> int:
        with self._cond:
            return self._wall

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


class SpyFactory(ProviderCollectorFactory):
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.collect_calls: list[str] = []
        self._results: dict[str, Any] = {}
        self._blocks: dict[str, threading.Event] = {}
        self.entered: dict[str, threading.Event] = {}

    def set_result(self, provider_id: str, result: object) -> None:
        self._results[provider_id] = result

    def block(self, provider_id: str) -> threading.Event:
        event = threading.Event()
        self._blocks[provider_id] = event
        return event

    def collector_for(self, provider_id: EnabledProvider) -> Any:
        entered = self.entered.setdefault(provider_id, threading.Event())

        def collect(
            *, now: int, deadline_seconds: float
        ) -> ProviderCollectionSuccess | ProviderCollectionFailure:
            with self._lock:
                bound = self._results[provider_id]
            entered.set()
            gate = self._blocks.get(provider_id)
            if gate is not None:
                gate.wait(timeout=30)
            with self._lock:
                self.collect_calls.append(provider_id)
            if isinstance(bound, BaseException):
                raise bound
            return bound  # type: ignore[no-any-return]

        return collect


def _wait_until(predicate: Any, *, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not met before timeout")


def _paths(tmp_path: Path) -> Any:
    return resolve_runtime_paths(config_dir=tmp_path / "config", cache_dir=tmp_path / "cache")


def _quota(*, meter_id: str, label: str, remaining_percentage: float) -> QuotaMeter:
    return QuotaMeter(
        id=meter_id,
        label=label,
        kind="quota",
        unit="percent",
        remaining_percentage=remaining_percentage,
        reset_at=NOW + 600,
    )


def _success(
    provider_id: str,
    source: str,
    *,
    remaining_percentage: float,
    meter_id: str,
    label: str,
    collected_at: int = NOW,
) -> ProviderCollectionSuccess:
    return ProviderCollectionSuccess(
        provider_id=provider_id,
        source=source,
        collected_at=collected_at,
        meters=(_quota(meter_id=meter_id, label=label, remaining_percentage=remaining_percentage),),
    )


def _failure(
    provider_id: str,
    source: str,
    *,
    retryable: bool = False,
) -> ProviderCollectionFailure:
    return ProviderCollectionFailure(
        provider_id=provider_id,
        source=source,
        category="not_authenticated",
        message="Provider is not authenticated",
        retryable=retryable,
    )


def _save_settings(paths: Any, *providers: EnabledProvider) -> None:
    SettingsStore(paths).save(
        SettingsWriteRequest(expected_revision=0, enabled_providers=list(providers))
    )


def _make_service(
    tmp_path: Path, factory: SpyFactory, clocks: FakeClocks
) -> tuple[CollectorService, Any]:
    paths = _paths(tmp_path)
    service = CollectorService(
        paths,
        wall_clock=clocks,
        monotonic_clock=clocks,
        wakeup=clocks,
        collector_factory=factory,
        stderr=io.StringIO(),
        shutdown_deadline_seconds=0.5,
    )
    return service, paths


def _client(service: CollectorService) -> TestClient:
    app = create_app(service=service, port=PORT, csrf_token=FAKE_CSRF)
    return TestClient(app, base_url=ORIGIN)


def _headers(**extra: str) -> dict[str, str]:
    headers = {"Host": HOST}
    headers.update(extra)
    return headers


def _write_headers(**extra: str) -> dict[str, str]:
    headers = {
        "Host": HOST,
        "Origin": ORIGIN,
        "Content-Type": "application/json",
        CSRF_HEADER: FAKE_CSRF,
    }
    headers.update(extra)
    return headers


def _assert_error(response: Any, *, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status
    payload = response.json()
    assert isinstance(payload, dict)
    Draft202012Validator(ERROR_SCHEMA).validate(payload)
    assert payload["error"]["code"] == code
    rendered = response.text
    assert FAKE_SECRET not in rendered
    assert PRIVATE_PATH_MARKER not in rendered
    assert "Traceback" not in rendered
    assert FAKE_CSRF not in rendered
    return payload


def _post_refresh(client: TestClient, **header_extra: str) -> Any:
    return client.post("/refresh", headers=_write_headers(**header_extra), json={})


def _codex_ok(*, remaining: float = 82, collected_at: int = NOW) -> ProviderCollectionSuccess:
    return _success(
        "codex",
        CODEX_SOURCE,
        remaining_percentage=remaining,
        meter_id="five_hour",
        label="5 hour",
        collected_at=collected_at,
    )


def _cursor_ok(*, remaining: float = 36.55, collected_at: int = NOW) -> ProviderCollectionSuccess:
    return _success(
        "cursor",
        CURSOR_SOURCE,
        remaining_percentage=remaining,
        meter_id="cursor_models",
        label="Cursor Models",
        collected_at=collected_at,
    )


def _cursor_login_unusable() -> ProviderCollectionFailure:
    return ProviderCollectionFailure(
        provider_id="cursor",
        source=CURSOR_SOURCE,
        category="login_unusable",
        message="Provider login state cannot be used",
        retryable=False,
    )


@pytest.fixture
def idle_app(
    tmp_path: Path,
) -> Iterator[tuple[TestClient, CollectorService, Any, SpyFactory, FakeClocks]]:
    factory = SpyFactory()
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    with _client(service) as client:
        yield client, service, paths, factory, clocks


def test_manual_refresh_collects_enabled_codex_and_cursor_skipping_claude(
    tmp_path: Path,
) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _codex_ok())
    factory.set_result("cursor", _cursor_ok())
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "codex", "cursor", "claude")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        first_calls = list(factory.collect_calls)
        assert first_calls.count("codex") == 1
        assert first_calls.count("cursor") == 1
        assert CLAUDE_PROVIDER_ID not in first_calls
        factory.set_result("codex", _codex_ok(remaining=70, collected_at=NOW + 12))
        factory.set_result("cursor", _cursor_ok(remaining=20, collected_at=NOW + 12))
        response = _post_refresh(client)
        assert response.status_code == 200
        payload = response.json()
        Draft202012Validator(REFRESH_SCHEMA).validate(payload)
        assert payload["status"] == "started"
        assert payload["providers"] == ["codex", "cursor"]
        assert payload["retry_after_seconds"] == MANUAL_REFRESH_COOLDOWN_SECONDS
        _wait_until(lambda: factory.collect_calls.count("codex") == 2)
        _wait_until(lambda: factory.collect_calls.count("cursor") == 2)
        _wait_until(
            lambda: (
                client.get("/usage", headers=_headers()).json()["providers"]["codex"]["meters"][0][
                    "remaining_percentage"
                ]
                == 70
            )
        )
        usage = client.get("/usage", headers=_headers())
        assert usage.status_code == 200
        Draft202012Validator(USAGE_SCHEMA).validate(usage.json())
        parse_usage_snapshot(usage.json())
        assert usage.json()["providers"]["codex"]["collected_at"] == NOW + 12
        assert usage.json()["providers"]["cursor"]["meters"][0]["remaining_percentage"] == 20
        assert CLAUDE_PROVIDER_ID not in factory.collect_calls
        assert FAKE_SECRET not in response.text
        assert FAKE_CSRF not in response.text


def test_manual_refresh_skips_disabled_polled_provider(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _codex_ok())
    factory.set_result("cursor", _cursor_ok())
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "codex")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        factory.set_result("codex", _codex_ok(remaining=64, collected_at=NOW + 8))
        response = _post_refresh(client)
        assert response.status_code == 200
        assert response.json()["providers"] == ["codex"]
        _wait_until(lambda: factory.collect_calls.count("codex") == 2)
        time.sleep(0.05)
        assert "cursor" not in factory.collect_calls
        assert CLAUDE_PROVIDER_ID not in factory.collect_calls


def test_manual_refresh_retries_after_non_retryable_failure_without_waiting_backoff(
    tmp_path: Path,
) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _failure("codex", CODEX_SOURCE, retryable=False))
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "codex")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        assert factory.collect_calls == ["codex"]
        factory.set_result("codex", _codex_ok(remaining=55, collected_at=NOW + 3))
        response = _post_refresh(client)
        assert response.status_code == 200
        assert response.json()["status"] == "started"
        _wait_until(lambda: factory.collect_calls == ["codex", "codex"])
        _wait_until(
            lambda: (
                client.get("/usage", headers=_headers()).json()["providers"]["codex"]["status"]
                == "ok"
            )
        )
        usage = client.get("/usage", headers=_headers())
        assert usage.json()["providers"]["codex"]["meters"][0]["remaining_percentage"] == 55


def test_cooldown_returns_remaining_seconds_and_does_not_collect(
    tmp_path: Path,
) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _codex_ok())
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "codex")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        first = _post_refresh(client)
        assert first.status_code == 200
        assert first.json()["status"] == "started"
        _wait_until(lambda: factory.collect_calls.count("codex") == 2)
        clocks.advance(10)
        second = _post_refresh(client)
        assert second.status_code == 200
        payload = second.json()
        Draft202012Validator(REFRESH_SCHEMA).validate(payload)
        assert payload["status"] == "cooldown"
        assert payload["retry_after_seconds"] == MANUAL_REFRESH_COOLDOWN_SECONDS - 10
        assert payload["providers"] == []
        time.sleep(0.05)
        assert factory.collect_calls.count("codex") == 2
        clocks.advance(MANUAL_REFRESH_COOLDOWN_SECONDS - 10)
        factory.set_result("codex", _codex_ok(remaining=41, collected_at=NOW + 70))
        third = _post_refresh(client)
        assert third.status_code == 200
        assert third.json()["status"] == "started"
        _wait_until(lambda: factory.collect_calls.count("codex") == 3)


def test_in_flight_provider_is_not_collected_twice(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _codex_ok())
    factory.set_result("cursor", _cursor_ok())
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "codex", "cursor")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        gate = factory.block("codex")
        factory.entered["codex"].clear()
        started = _post_refresh(client)
        assert started.status_code == 200
        assert started.json()["status"] == "started"
        _wait_until(
            lambda: factory.entered.get("codex") is not None and factory.entered["codex"].is_set()
        )
        overlapping = _post_refresh(client)
        assert overlapping.status_code == 200
        assert overlapping.json()["status"] == "cooldown"
        assert overlapping.json()["retry_after_seconds"] == MANUAL_REFRESH_COOLDOWN_SECONDS
        time.sleep(0.05)
        assert factory.collect_calls.count("codex") == 1
        gate.set()
        _wait_until(lambda: factory.collect_calls.count("codex") == 2)
        _wait_until(lambda: factory.collect_calls.count("cursor") == 2)


def test_refresh_during_auto_collect_does_not_start_a_second_job(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _codex_ok())
    gate = factory.block("codex")
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "codex")
    with _client(service) as client:
        _wait_until(
            lambda: factory.entered.get("codex") is not None and factory.entered["codex"].is_set()
        )
        response = _post_refresh(client)
        assert response.status_code == 200
        payload = response.json()
        Draft202012Validator(REFRESH_SCHEMA).validate(payload)
        assert payload["status"] == "in_progress"
        assert payload["providers"] == ["codex"]
        time.sleep(0.05)
        assert factory.collect_calls == []
        gate.set()
        _wait_until(lambda: factory.collect_calls == ["codex"])
        usage = client.get("/usage", headers=_headers())
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        assert usage.status_code in {200, 503}


def test_failed_refresh_keeps_last_good_meters(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _codex_ok(remaining=82))
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "codex")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        before = client.get("/usage", headers=_headers()).json()
        assert before["providers"]["codex"]["meters"][0]["remaining_percentage"] == 82
        factory.set_result("codex", _failure("codex", CODEX_SOURCE, retryable=True))
        response = _post_refresh(client)
        assert response.status_code == 200
        _wait_until(lambda: factory.collect_calls.count("codex") == 2)
        _wait_until(
            lambda: (
                client.get("/usage", headers=_headers()).json()["providers"]["codex"]["status"]
                == "stale"
            )
        )
        usage = client.get("/usage", headers=_headers())
        assert usage.status_code == 200
        Draft202012Validator(USAGE_SCHEMA).validate(usage.json())
        provider = usage.json()["providers"]["codex"]
        assert provider["status"] == "stale"
        assert provider["meters"][0]["remaining_percentage"] == 82
        assert provider["collected_at"] == before["providers"]["codex"]["collected_at"]


def test_refresh_without_polled_providers_is_idle_and_does_not_collect(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory, FakeClocks],
) -> None:
    client, _service, paths, factory, _clocks = idle_app
    empty = _post_refresh(client)
    assert empty.status_code == 200
    Draft202012Validator(REFRESH_SCHEMA).validate(empty.json())
    assert empty.json()["status"] == "idle"
    assert empty.json()["providers"] == []
    assert factory.collect_calls == []

    saved = client.put(
        "/settings",
        headers=_write_headers(),
        json={"expected_revision": 0, "enabled_providers": ["claude"]},
    )
    assert saved.status_code == 200
    claude_only = _post_refresh(client)
    assert claude_only.status_code == 200
    assert claude_only.json()["status"] == "idle"
    time.sleep(0.05)
    assert factory.collect_calls == []
    assert SettingsStore(paths).load().enabled_providers == ["claude"]


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": HOST, "Content-Type": "application/json", CSRF_HEADER: FAKE_CSRF},
        {
            "Host": HOST,
            "Origin": "http://evil.example",
            "Content-Type": "application/json",
            CSRF_HEADER: FAKE_CSRF,
        },
        {"Host": HOST, "Origin": ORIGIN, "Content-Type": "application/json"},
        {
            "Host": HOST,
            "Origin": ORIGIN,
            "Content-Type": "application/json",
            CSRF_HEADER: "wrong-token",
        },
        {
            "Host": "evil.example:8787",
            "Origin": ORIGIN,
            "Content-Type": "application/json",
            CSRF_HEADER: FAKE_CSRF,
        },
    ],
)
def test_refresh_rejects_failed_write_protection(
    tmp_path: Path,
    headers: dict[str, str],
) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _codex_ok())
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "codex")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        before = list(factory.collect_calls)
        response = client.post("/refresh", headers=headers, json={})
        _assert_error(response, status=403, code="forbidden")
        time.sleep(0.05)
        assert factory.collect_calls == before


def test_refresh_requires_json_empty_object(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _codex_ok())
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "codex")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        before = list(factory.collect_calls)
        form = client.post(
            "/refresh",
            headers={
                "Host": HOST,
                "Origin": ORIGIN,
                "Content-Type": "application/x-www-form-urlencoded",
                CSRF_HEADER: FAKE_CSRF,
            },
            content="refresh=1",
        )
        _assert_error(form, status=415, code="unsupported_media_type")
        unknown = client.post(
            "/refresh",
            headers=_write_headers(),
            json={"token": FAKE_SECRET},
        )
        _assert_error(unknown, status=422, code="invalid_request")
        assert FAKE_SECRET not in unknown.text
        oversized = client.post(
            "/refresh",
            headers=_write_headers(),
            content=b'{"pad":"' + (b"a" * 20000) + b'"}',
        )
        _assert_error(oversized, status=413, code="payload_too_large")
        time.sleep(0.05)
        assert factory.collect_calls == before


def test_get_usage_still_does_not_collect_after_refresh_exists(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _codex_ok())
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "codex")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        before = list(factory.collect_calls)
        for _ in range(8):
            assert client.get("/usage", headers=_headers()).status_code == 200
        assert factory.collect_calls == before


def test_auto_poll_interval_is_unchanged_after_manual_refresh(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _codex_ok())
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "codex")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        assert _post_refresh(client).status_code == 200
        _wait_until(lambda: factory.collect_calls.count("codex") == 2)
        clocks.advance(POLL_INTERVAL_SECONDS - 1)
        time.sleep(0.05)
        assert factory.collect_calls.count("codex") == 2
        clocks.advance(1)
        _wait_until(lambda: factory.collect_calls.count("codex") == 3)


def test_manual_refresh_retries_login_unusable_without_restoring_auto_poll(
    tmp_path: Path,
) -> None:
    factory = SpyFactory()
    factory.set_result("cursor", _cursor_login_unusable())
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "cursor")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        usage = client.get("/usage", headers=_headers()).json()
        assert usage["providers"]["cursor"]["error"]["category"] == "login_unusable"
        assert factory.collect_calls == ["cursor"]
        idle = client.get("/health", headers=_headers()).json()
        Draft202012Validator(HEALTH_SCHEMA).validate(idle)
        assert "collecting" not in idle
        response = _post_refresh(client)
        assert response.status_code == 200
        assert response.json()["status"] == "started"
        _wait_until(lambda: factory.collect_calls == ["cursor", "cursor"])
        _wait_until(lambda: "collecting" not in client.get("/health", headers=_headers()).json())
        clocks.advance(POLL_INTERVAL_SECONDS * 3)
        time.sleep(0.05)
        assert factory.collect_calls == ["cursor", "cursor"]
        still = client.get("/usage", headers=_headers()).json()
        assert still["providers"]["cursor"]["error"]["category"] == "login_unusable"


def test_health_reports_collecting_while_manual_refresh_is_in_flight(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result("cursor", _cursor_login_unusable())
    clocks = FakeClocks()
    service, paths = _make_service(tmp_path, factory, clocks)
    _save_settings(paths, "cursor")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        gate = factory.block("cursor")
        factory.entered["cursor"].clear()
        response = _post_refresh(client)
        assert response.status_code == 200
        _wait_until(
            lambda: factory.entered.get("cursor") is not None and factory.entered["cursor"].is_set()
        )
        health = client.get("/health", headers=_headers()).json()
        Draft202012Validator(HEALTH_SCHEMA).validate(health)
        assert health["state"] == "ready"
        assert health["collecting"] is True
        gate.set()
        _wait_until(lambda: factory.collect_calls == ["cursor", "cursor"])
        _wait_until(lambda: "collecting" not in client.get("/health", headers=_headers()).json())
