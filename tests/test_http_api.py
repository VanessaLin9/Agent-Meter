"""In-process loopback HTTP API tests. Clock, providers, and disk stay fake."""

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
from agent_meter.cache_store import PersistentSnapshotCache, SnapshotCacheStore
from agent_meter.collector_service import CollectorService
from agent_meter.http_api import CSRF_HEADER, create_app
from agent_meter.http_config import (
    DEFAULT_BIND_HOST,
    DEFAULT_PORT,
    HttpBindError,
    resolve_http_bind,
)
from agent_meter.http_server import serve_loopback
from agent_meter.models import QuotaMeter, parse_usage_snapshot
from agent_meter.paths import resolve_runtime_paths
from agent_meter.provider_registry import ProviderCollectorFactory
from agent_meter.providers.claude import CLAUDE_PROVIDER_ID, CLAUDE_SOURCE
from agent_meter.providers.codex_rpc import CODEX_PROVIDER_ID, CODEX_SOURCE
from agent_meter.providers.cursor import CURSOR_PROVIDER_ID, CURSOR_SOURCE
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
USAGE_SCHEMA = json.loads((REPO_ROOT / "schemas" / "usage-v0.1.schema.json").read_text())
SETTINGS_SCHEMA = json.loads((REPO_ROOT / "schemas" / "settings-v1.schema.json").read_text())
HEALTH_SCHEMA = json.loads((REPO_ROOT / "schemas" / "health-v1.schema.json").read_text())
ERROR_SCHEMA = json.loads((REPO_ROOT / "schemas" / "error-v1.schema.json").read_text())
BOOTSTRAP_SCHEMA = json.loads((REPO_ROOT / "schemas" / "bootstrap-v1.schema.json").read_text())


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
) -> ProviderCollectionSuccess:
    return ProviderCollectionSuccess(
        provider_id=provider_id,
        source=source,
        collected_at=NOW,
        meters=(_quota(meter_id=meter_id, label=label, remaining_percentage=remaining_percentage),),
    )


def _failure(provider_id: str, source: str) -> ProviderCollectionFailure:
    return ProviderCollectionFailure(
        provider_id=provider_id,
        source=source,
        category="not_authenticated",
        message="Provider is not authenticated",
        retryable=False,
    )


def _save_settings(paths: Any, *providers: EnabledProvider) -> None:
    SettingsStore(paths).save(
        SettingsWriteRequest(expected_revision=0, enabled_providers=list(providers))
    )


def _make_service(
    tmp_path: Path,
    factory: SpyFactory,
    *,
    cache: PersistentSnapshotCache | None = None,
    settings_store: SettingsStore | None = None,
) -> tuple[CollectorService, Any, io.StringIO]:
    paths = _paths(tmp_path)
    logs = io.StringIO()
    clocks = FakeClocks()
    service = CollectorService(
        paths,
        wall_clock=clocks,
        monotonic_clock=clocks,
        wakeup=clocks,
        collector_factory=factory,
        settings_store=settings_store,
        cache=cache,
        stderr=logs,
        shutdown_deadline_seconds=0.5,
    )
    return service, paths, logs


def _client(service: CollectorService) -> TestClient:
    app = create_app(service=service, port=PORT, csrf_token=FAKE_CSRF)
    return TestClient(app, base_url=ORIGIN)


def _headers(**extra: str) -> dict[str, str]:
    headers = {"Host": HOST}
    headers.update(extra)
    return headers


def _put_headers(**extra: str) -> dict[str, str]:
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


def _assert_security_headers(response: Any) -> None:
    csp = response.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "script-src 'self'" in csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert "access-control-allow-origin" not in {key.lower() for key in response.headers}


def _settings_bytes(paths: Any) -> bytes | None:
    path = paths.settings_file
    if not path.exists():
        return None
    data = path.read_bytes()
    assert isinstance(data, bytes)
    return data


@pytest.fixture
def idle_app(tmp_path: Path) -> Iterator[tuple[TestClient, CollectorService, Any, SpyFactory]]:
    factory = SpyFactory()
    service, paths, _logs = _make_service(tmp_path, factory)
    with _client(service) as client:
        yield client, service, paths, factory


def test_default_bind_is_loopback_and_example_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AGENT_METER_PORT", raising=False)
    bind = resolve_http_bind()
    assert bind.host == DEFAULT_BIND_HOST == "127.0.0.1"
    assert bind.port == DEFAULT_PORT == 8797
    assert bind.workers == 1
    assert bind.reload is False


@pytest.mark.parametrize(
    "host",
    ["0.0.0.0", "::", "localhost", "192.168.1.10", "127.0.0.2", "[::1]"],
)
def test_unsafe_bind_host_is_rejected(host: str) -> None:
    with pytest.raises(HttpBindError):
        resolve_http_bind(host=host)


@pytest.mark.parametrize("workers", [0, 2, 4])
def test_multi_worker_is_rejected(workers: int) -> None:
    with pytest.raises(HttpBindError):
        resolve_http_bind(workers=workers)


def test_reload_is_rejected() -> None:
    with pytest.raises(HttpBindError):
        resolve_http_bind(reload=True)


def test_serve_loopback_refuses_unsafe_bind_without_listening() -> None:
    factory = SpyFactory()
    service = CollectorService(
        resolve_runtime_paths(
            config_dir=Path("/tmp/unused-config"), cache_dir=Path("/tmp/unused-cache")
        ),
        collector_factory=factory,
    )
    app = create_app(service=service, port=PORT, csrf_token=FAKE_CSRF)
    with pytest.raises(HttpBindError):
        serve_loopback(app, host="0.0.0.0", port=PORT)
    with pytest.raises(HttpBindError):
        serve_loopback(app, host=DEFAULT_BIND_HOST, port=PORT, workers=2)
    assert factory.collect_calls == []


def test_get_settings_first_install_and_health_idle(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory],
) -> None:
    client, _service, _paths, factory = idle_app
    settings = client.get("/settings", headers=_headers())
    assert settings.status_code == 200
    Draft202012Validator(SETTINGS_SCHEMA).validate(settings.json())
    assert settings.json() == {
        "settings_version": 1,
        "revision": 0,
        "enabled_providers": [],
    }
    health = client.get("/health", headers=_headers())
    assert health.status_code == 200
    Draft202012Validator(HEALTH_SCHEMA).validate(health.json())
    assert health.json() == {"state": "idle"}
    usage = client.get("/usage", headers=_headers())
    _assert_error(usage, status=503, code="no_enabled_providers")
    _assert_security_headers(settings)
    _assert_security_headers(health)
    _assert_security_headers(usage)
    assert factory.collect_calls == []


def test_usage_ok_partial_and_error_are_http_200(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result(
        "codex",
        _success(
            "codex", CODEX_SOURCE, remaining_percentage=82, meter_id="five_hour", label="5 hour"
        ),
    )
    factory.set_result(
        "cursor",
        _success(
            "cursor",
            CURSOR_SOURCE,
            remaining_percentage=36.55,
            meter_id="cursor_models",
            label="Cursor Models",
        ),
    )
    service, paths, _logs = _make_service(tmp_path, factory)
    _save_settings(paths, "codex", "cursor")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        ok = client.get("/usage", headers=_headers())
        assert ok.status_code == 200
        Draft202012Validator(USAGE_SCHEMA).validate(ok.json())
        parse_usage_snapshot(ok.json())
        assert ok.json()["status"] == "ok"
        assert set(ok.json()["providers"]) == {"codex", "cursor"}

    factory_partial = SpyFactory()
    factory_partial.set_result(
        "codex",
        _success(
            "codex", CODEX_SOURCE, remaining_percentage=82, meter_id="five_hour", label="5 hour"
        ),
    )
    factory_partial.set_result("cursor", _failure("cursor", CURSOR_SOURCE))
    partial_dir = tmp_path / "partial"
    partial_dir.mkdir()
    service_partial, paths_partial, _logs = _make_service(partial_dir, factory_partial)
    _save_settings(paths_partial, "codex", "cursor")
    with _client(service_partial) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        partial = client.get("/usage", headers=_headers())
        assert partial.status_code == 200
        Draft202012Validator(USAGE_SCHEMA).validate(partial.json())
        assert partial.json()["status"] == "partial"

    factory_error = SpyFactory()
    factory_error.set_result("codex", _failure("codex", CODEX_SOURCE))
    error_dir = tmp_path / "error"
    error_dir.mkdir()
    service_error, paths_error, _logs = _make_service(error_dir, factory_error)
    _save_settings(paths_error, "codex")
    with _client(service_error) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        error = client.get("/usage", headers=_headers())
        assert error.status_code == 200
        Draft202012Validator(USAGE_SCHEMA).validate(error.json())
        assert error.json()["status"] == "error"
        health = client.get("/health", headers=_headers())
        assert health.json() == {"state": "ready"}


def test_usage_snapshot_not_ready_and_unavailable(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result(
        "codex",
        _success(
            "codex", CODEX_SOURCE, remaining_percentage=82, meter_id="five_hour", label="5 hour"
        ),
    )
    gate = factory.block("codex")
    service, paths, _logs = _make_service(tmp_path, factory)
    _save_settings(paths, "codex")
    with _client(service) as client:
        _wait_until(
            lambda: factory.entered.get("codex") is not None and factory.entered["codex"].is_set()
        )
        started = time.monotonic()
        pending = client.get("/usage", headers=_headers())
        elapsed = time.monotonic() - started
        _assert_error(pending, status=503, code="snapshot_not_ready")
        assert elapsed < 1.0
        health = client.get("/health", headers=_headers())
        Draft202012Validator(HEALTH_SCHEMA).validate(health.json())
        assert health.json()["state"] == "ready"
        assert health.json()["collecting"] is True
        gate.set()

    damaged = tmp_path / "damaged"
    damaged.mkdir()
    factory_damaged = SpyFactory()
    service_damaged, paths_damaged, _logs = _make_service(damaged, factory_damaged)
    paths_damaged.config_dir.mkdir(mode=0o700)
    paths_damaged.settings_file.write_text("{not-json", encoding="utf-8")
    paths_damaged.settings_file.chmod(0o600)
    with _client(service_damaged) as client:
        usage = client.get("/usage", headers=_headers())
        _assert_error(usage, status=503, code="snapshot_unavailable")
        settings = client.get("/settings", headers=_headers())
        _assert_error(settings, status=503, code="config_error")
        health = client.get("/health", headers=_headers())
        assert health.status_code == 200
        Draft202012Validator(HEALTH_SCHEMA).validate(health.json())
        assert health.json()["state"] == "degraded"
        assert health.json()["error"]["code"] == "config_error"
        assert factory_damaged.collect_calls == []


def test_health_degraded_cache_error_still_serves_snapshot(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result(
        "codex",
        _success(
            "codex", CODEX_SOURCE, remaining_percentage=82, meter_id="five_hour", label="5 hour"
        ),
    )
    paths = _paths(tmp_path)

    def _boom(_source: Path, _destination: Path) -> None:
        raise OSError(f"disk full {PRIVATE_PATH_MARKER} {FAKE_SECRET}")

    cache = PersistentSnapshotCache(
        SnapshotCacheStore(paths, replace=_boom),
        FakeClocks(),
    )
    service, _paths_obj, logs = _make_service(tmp_path, factory, cache=cache)
    _save_settings(paths, "codex")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        _wait_until(lambda: client.get("/health", headers=_headers()).json()["state"] == "degraded")
        health = client.get("/health", headers=_headers())
        assert health.status_code == 200
        assert health.json()["error"]["code"] == "cache_error"
        usage = client.get("/usage", headers=_headers())
        assert usage.status_code == 200
        Draft202012Validator(USAGE_SCHEMA).validate(usage.json())
        assert FAKE_SECRET not in usage.text
        assert FAKE_SECRET not in health.text
        assert PRIVATE_PATH_MARKER not in health.text
        assert FAKE_SECRET not in logs.getvalue()


def test_put_settings_success_and_revision_conflict(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory],
) -> None:
    client, _service, paths, factory = idle_app
    first = client.put(
        "/settings",
        headers=_put_headers(),
        json={"expected_revision": 0, "enabled_providers": ["codex"]},
    )
    assert first.status_code == 200
    Draft202012Validator(SETTINGS_SCHEMA).validate(first.json())
    assert first.json()["revision"] == 1
    assert first.json()["enabled_providers"] == ["codex"]
    conflict = client.put(
        "/settings",
        headers=_put_headers(),
        json={"expected_revision": 0, "enabled_providers": ["cursor"]},
    )
    _assert_error(conflict, status=409, code="revision_conflict")
    current = client.get("/settings", headers=_headers())
    assert current.json()["revision"] == 1
    assert current.json()["enabled_providers"] == ["codex"]
    assert json.loads(paths.settings_file.read_text(encoding="utf-8"))["enabled_providers"] == [
        "codex"
    ]
    factory.set_result(
        "codex",
        _success(
            "codex", CODEX_SOURCE, remaining_percentage=82, meter_id="five_hour", label="5 hour"
        ),
    )


def test_put_save_failure_is_not_false_success(tmp_path: Path) -> None:
    factory = SpyFactory()
    paths = _paths(tmp_path)
    SettingsStore(paths).save(SettingsWriteRequest(expected_revision=0, enabled_providers=[]))
    before = paths.settings_file.read_bytes()

    def _boom(_source: Path, _destination: Path) -> None:
        raise OSError(f"replace failed {PRIVATE_PATH_MARKER} {FAKE_SECRET}")

    failing = SettingsStore(paths, replace=_boom)
    service, _paths_obj, logs = _make_service(tmp_path, factory, settings_store=failing)
    with _client(service) as client:
        response = client.put(
            "/settings",
            headers=_put_headers(),
            json={"expected_revision": 1, "enabled_providers": ["codex"]},
        )
        _assert_error(response, status=503, code="save_failed")
        current = client.get("/settings", headers=_headers())
        assert current.json()["revision"] == 1
        assert current.json()["enabled_providers"] == []
        assert paths.settings_file.read_bytes() == before
        assert FAKE_SECRET not in logs.getvalue()
        assert factory.collect_calls == []


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.example:8787"},
        {"Host": "127.0.0.1.evil.example:8787"},
        {"Host": "127.0.0.1:9"},
        {"Host": "localhost:8787.evil"},
        {"Host": ""},
    ],
)
def test_malicious_or_mismatched_host_is_rejected_on_reads(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory],
    headers: dict[str, str],
) -> None:
    client, _service, paths, factory = idle_app
    before = _settings_bytes(paths)
    for path in ("/usage", "/health", "/settings", "/bootstrap", "/"):
        response = client.get(path, headers=headers)
        _assert_error(response, status=403, code="forbidden")
    assert _settings_bytes(paths) == before
    assert factory.collect_calls == []


def test_loopback_hostnames_are_accepted(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory],
) -> None:
    client, _service, _paths, _factory = idle_app
    for host in (f"127.0.0.1:{PORT}", f"localhost:{PORT}", f"[::1]:{PORT}"):
        response = client.get("/health", headers={"Host": host})
        assert response.status_code == 200
        assert response.json() == {"state": "idle"}


@pytest.mark.parametrize(
    "origin",
    ["null", "http://evil.example", "http://127.0.0.1:9", "https://127.0.0.1:8787"],
)
def test_cross_origin_and_null_origin_are_rejected_on_reads(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory],
    origin: str,
) -> None:
    client, _service, _paths, factory = idle_app
    response = client.get("/usage", headers=_headers(Origin=origin))
    _assert_error(response, status=403, code="forbidden")
    assert factory.collect_calls == []


def test_put_requires_origin_csrf_json_and_known_fields(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory],
) -> None:
    client, _service, paths, factory = idle_app
    body = {"expected_revision": 0, "enabled_providers": ["codex"]}
    before = _settings_bytes(paths)

    missing_origin = client.put(
        "/settings",
        headers={
            "Host": HOST,
            "Content-Type": "application/json",
            CSRF_HEADER: FAKE_CSRF,
        },
        json=body,
    )
    _assert_error(missing_origin, status=403, code="forbidden")

    wrong_origin = client.put(
        "/settings",
        headers=_put_headers(Origin="http://evil.example"),
        json=body,
    )
    _assert_error(wrong_origin, status=403, code="forbidden")

    null_origin = client.put("/settings", headers=_put_headers(Origin="null"), json=body)
    _assert_error(null_origin, status=403, code="forbidden")

    missing_csrf = client.put(
        "/settings",
        headers={"Host": HOST, "Origin": ORIGIN, "Content-Type": "application/json"},
        json=body,
    )
    _assert_error(missing_csrf, status=403, code="forbidden")

    wrong_csrf = client.put(
        "/settings",
        headers=_put_headers(**{CSRF_HEADER: "wrong-token"}),
        json=body,
    )
    _assert_error(wrong_csrf, status=403, code="forbidden")

    form = client.put(
        "/settings",
        headers={
            "Host": HOST,
            "Origin": ORIGIN,
            "Content-Type": "application/x-www-form-urlencoded",
            CSRF_HEADER: FAKE_CSRF,
        },
        content="expected_revision=0&enabled_providers=codex",
    )
    _assert_error(form, status=415, code="unsupported_media_type")

    unknown = client.put(
        "/settings",
        headers=_put_headers(),
        json={
            "expected_revision": 0,
            "enabled_providers": ["codex"],
            "token": FAKE_SECRET,
        },
    )
    _assert_error(unknown, status=422, code="invalid_request")
    assert FAKE_SECRET not in unknown.text

    unknown_provider = client.put(
        "/settings",
        headers=_put_headers(),
        json={"expected_revision": 0, "enabled_providers": ["openai"]},
    )
    _assert_error(unknown_provider, status=422, code="invalid_request")

    oversized = client.put(
        "/settings",
        headers=_put_headers(),
        content=b'{"expected_revision":0,"enabled_providers":[],"pad":"' + (b"a" * 20000) + b'"}',
    )
    _assert_error(oversized, status=413, code="payload_too_large")

    assert _settings_bytes(paths) == before
    current = client.get("/settings", headers=_headers())
    assert current.json()["revision"] == 0
    assert current.json()["enabled_providers"] == []
    assert factory.collect_calls == []


def test_bootstrap_returns_memory_token_without_caching(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory],
) -> None:
    client, _service, _paths, _factory = idle_app
    response = client.get("/bootstrap", headers=_headers())
    assert response.status_code == 200
    Draft202012Validator(BOOTSTRAP_SCHEMA).validate(response.json())
    assert response.json() == {"csrf_token": FAKE_CSRF}
    _assert_security_headers(response)
    assert "csrf_token" not in str(response.url)


def test_multiple_gets_do_not_increase_provider_calls(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result(
        "codex",
        _success(
            "codex", CODEX_SOURCE, remaining_percentage=82, meter_id="five_hour", label="5 hour"
        ),
    )
    service, paths, _logs = _make_service(tmp_path, factory)
    _save_settings(paths, "codex")
    with _client(service) as client:
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        first_calls = list(factory.collect_calls)
        for _ in range(12):
            assert client.get("/usage", headers=_headers()).status_code == 200
            assert client.get("/health", headers=_headers()).status_code == 200
            assert client.get("/settings", headers=_headers()).status_code == 200
        assert factory.collect_calls == first_calls


def test_docs_and_openapi_are_disabled(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory],
) -> None:
    client, _service, _paths, _factory = idle_app
    for path in ("/docs", "/redoc", "/openapi.json"):
        response = client.get(path, headers=_headers())
        assert response.status_code == 404
        assert FAKE_SECRET not in response.text


def test_static_placeholder_is_same_origin_and_traversal_is_blocked(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory],
) -> None:
    client, _service, paths, _factory = idle_app
    page = client.get("/", headers=_headers())
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    html = page.text
    assert "http://" not in html.replace(ORIGIN, "")
    assert "https://" not in html
    assert "cdn" not in html.lower()
    _assert_security_headers(page)

    css = client.get("/assets/app.css", headers=_headers())
    assert css.status_code == 200

    traversal_paths = [
        "/assets/../http_api.py",
        "/assets/%2e%2e/http_api.py",
        "/assets/../../pyproject.toml",
        "/assets/../../../../etc/passwd",
        "/../settings.json",
        "/assets/..%2f..%2fpyproject.toml",
    ]
    for path in traversal_paths:
        response = client.get(path, headers=_headers())
        assert response.status_code in {403, 404}
        assert "FastAPI" not in response.text
        assert "[project]" not in response.text
        assert "root:" not in response.text
        if paths.settings_file.exists():
            assert paths.settings_file.read_text(encoding="utf-8") not in response.text


def test_unhandled_exception_and_planted_secret_are_sanitized(tmp_path: Path) -> None:
    class ExplodingService(CollectorService):
        def usage(self) -> Any:
            raise RuntimeError(f"boom {FAKE_SECRET} {PRIVATE_PATH_MARKER}")

    factory = SpyFactory()
    paths = _paths(tmp_path)
    logs = io.StringIO()
    clocks = FakeClocks()
    service = ExplodingService(
        paths,
        wall_clock=clocks,
        monotonic_clock=clocks,
        wakeup=clocks,
        collector_factory=factory,
        stderr=logs,
        shutdown_deadline_seconds=0.5,
    )
    with _client(service) as client:
        response = client.get("/usage", headers=_headers())
        _assert_error(response, status=503, code="snapshot_unavailable")
        assert FAKE_SECRET not in logs.getvalue()
        assert PRIVATE_PATH_MARKER not in logs.getvalue()
        page = client.get("/", headers=_headers())
        assert FAKE_SECRET not in page.text


def test_package_assets_are_inside_agent_meter() -> None:
    from importlib.resources import files

    assets = files("agent_meter").joinpath("assets")
    assert assets.joinpath("index.html").is_file()
    assert assets.joinpath("app.css").is_file()
    html = assets.joinpath("index.html").read_text(encoding="utf-8")
    assert "https://" not in html
    assert "cdn." not in html.lower()
    assert assets.joinpath("dashboard").joinpath("api.js").is_file()


def test_claude_ids_remain_known_providers() -> None:
    assert {CODEX_PROVIDER_ID, CURSOR_PROVIDER_ID, CLAUDE_PROVIDER_ID} == {
        "codex",
        "cursor",
        "claude",
    }
    assert CLAUDE_SOURCE


def test_put_http_port_requires_csrf_and_persists(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory],
) -> None:
    client, _service, paths, factory = idle_app
    missing_csrf = client.put(
        "/settings",
        headers={"Host": HOST, "Origin": ORIGIN, "Content-Type": "application/json"},
        json={"expected_revision": 0, "enabled_providers": [], "http_port": 19001},
    )
    _assert_error(missing_csrf, status=403, code="forbidden")
    assert _settings_bytes(paths) is None

    saved = client.put(
        "/settings",
        headers=_put_headers(),
        json={"expected_revision": 0, "enabled_providers": [], "http_port": 19001},
    )
    assert saved.status_code == 200
    Draft202012Validator(SETTINGS_SCHEMA).validate(saved.json())
    assert saved.json()["http_port"] == 19001
    current = client.get("/settings", headers=_headers())
    assert current.json()["http_port"] == 19001
    assert json.loads(paths.settings_file.read_text(encoding="utf-8"))["http_port"] == 19001
    assert factory.collect_calls == []


@pytest.mark.parametrize("http_port", [0, 65536, "9001", 9001.5, True])
def test_put_invalid_http_port_is_rejected(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory],
    http_port: object,
) -> None:
    client, _service, paths, factory = idle_app
    before = _settings_bytes(paths)
    response = client.put(
        "/settings",
        headers=_put_headers(),
        json={"expected_revision": 0, "enabled_providers": [], "http_port": http_port},
    )
    _assert_error(response, status=422, code="invalid_request")
    assert _settings_bytes(paths) == before
    assert factory.collect_calls == []


def test_put_null_http_port_clears_override(
    idle_app: tuple[TestClient, CollectorService, Any, SpyFactory],
) -> None:
    client, _service, paths, _factory = idle_app
    first = client.put(
        "/settings",
        headers=_put_headers(),
        json={"expected_revision": 0, "enabled_providers": [], "http_port": 19001},
    )
    assert first.status_code == 200
    cleared = client.put(
        "/settings",
        headers=_put_headers(),
        json={"expected_revision": 1, "enabled_providers": [], "http_port": None},
    )
    assert cleared.status_code == 200
    Draft202012Validator(SETTINGS_SCHEMA).validate(cleared.json())
    assert "http_port" not in cleared.json()
    payload = json.loads(paths.settings_file.read_text(encoding="utf-8"))
    assert "http_port" not in payload
