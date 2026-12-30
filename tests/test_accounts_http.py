"""GET /accounts HTTP, memory, and privacy tests. Providers and clocks are fake."""

from __future__ import annotations

import io
import json
import threading
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from jsonschema.validators import Draft202012Validator

from agent_meter.account import AccountLabel
from agent_meter.account_readers import AccountReaderFactory
from agent_meter.cache import ProviderCollectionSuccess
from agent_meter.collector_service import CollectorService
from agent_meter.http_api import CSRF_HEADER, create_app
from agent_meter.http_config import DEFAULT_PORT
from agent_meter.models import QuotaMeter
from agent_meter.paths import resolve_runtime_paths
from agent_meter.provider_registry import ProviderCollectorFactory
from agent_meter.settings import EnabledProvider, SettingsWriteRequest

NOW = 2_000_000_000
PORT = DEFAULT_PORT
ORIGIN = f"http://127.0.0.1:{PORT}"
HOST = f"127.0.0.1:{PORT}"
FAKE_SECRET = "PLANTED_PROVIDER_TOKEN_VALUE_DO_NOT_EMIT"
FAKE_CSRF = "test-csrf-token-ok"
REPO_ROOT = Path(__file__).resolve().parents[1]
ACCOUNTS_SCHEMA = json.loads((REPO_ROOT / "schemas" / "accounts-v1.schema.json").read_text())
USAGE_SCHEMA = json.loads((REPO_ROOT / "schemas" / "usage-v0.1.schema.json").read_text())


class FakeClocks:
    def __init__(self) -> None:
        self._wall = NOW
        self._mono = 0.0
        self._cond = threading.Condition()
        self._pending = False

    def now(self) -> int:
        return self._wall

    def monotonic(self) -> float:
        return self._mono

    def wait(self, timeout: float | None) -> None:
        with self._cond:
            if timeout is None:
                self._cond.wait()
            else:
                self._cond.wait(timeout=0.05)
            self._pending = False

    def notify(self) -> None:
        with self._cond:
            self._pending = True
            self._cond.notify_all()

    def advance(self, seconds: float) -> None:
        with self._cond:
            self._mono += seconds
            self._wall += int(seconds)
            self._cond.notify_all()


class SpyFactory(ProviderCollectorFactory):
    def __init__(self) -> None:
        self.collect_calls: list[str] = []
        self.fail: set[str] = set()

    def collector_for(self, provider_id: EnabledProvider) -> Any:
        def collect(*, now: int, deadline_seconds: float) -> ProviderCollectionSuccess:
            del deadline_seconds
            self.collect_calls.append(provider_id)
            if provider_id in self.fail:
                raise RuntimeError(FAKE_SECRET)
            meter_id = "five_hour" if provider_id == "codex" else "cursor_models"
            return ProviderCollectionSuccess(
                provider_id=provider_id,
                source="fake",
                collected_at=now,
                meters=(
                    QuotaMeter(
                        id=meter_id,
                        label="Quota",
                        kind="quota",
                        unit="percent",
                        remaining_percentage=40,
                    ),
                ),
            )

        return collect


class FakeAccountFactory(AccountReaderFactory):
    def __init__(self) -> None:
        self.labels: dict[str, AccountLabel | None] = {
            "codex": AccountLabel(label="demo-codex@example.test", plan="plus"),
            "cursor": AccountLabel(label="demo-cursor@example.test"),
        }
        self.fail: set[str] = set()
        self.calls: list[str] = []

    def reader_for(self, provider_id: EnabledProvider) -> Any:
        def read() -> AccountLabel | None:
            self.calls.append(provider_id)
            if provider_id in self.fail:
                raise RuntimeError(FAKE_SECRET)
            return self.labels.get(provider_id)

        return read


def _wait_until(predicate: Any, *, timeout: float = 3.0) -> None:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def _paths(tmp_path: Path) -> Any:
    return resolve_runtime_paths(config_dir=tmp_path / "config", cache_dir=tmp_path / "cache")


def _service(
    tmp_path: Path,
    factory: SpyFactory,
    accounts: FakeAccountFactory,
) -> tuple[CollectorService, Any, io.StringIO, FakeClocks]:
    logs = io.StringIO()
    clocks = FakeClocks()
    service = CollectorService(
        _paths(tmp_path),
        wall_clock=clocks,
        monotonic_clock=clocks,
        wakeup=clocks,
        collector_factory=factory,
        account_reader_factory=accounts,
        stderr=logs,
        shutdown_deadline_seconds=0.5,
    )
    return service, _paths(tmp_path), logs, clocks


def _headers(**extra: str) -> dict[str, str]:
    headers = {"Host": HOST}
    headers.update(extra)
    return headers


def test_accounts_endpoint_is_memory_only_and_absent_from_usage_cache_logs(
    tmp_path: Path,
) -> None:
    factory = SpyFactory()
    accounts = FakeAccountFactory()
    service, paths, logs, _clocks = _service(tmp_path, factory, accounts)
    app = create_app(service=service, port=PORT, csrf_token=FAKE_CSRF)
    with TestClient(app, base_url=ORIGIN) as client:
        saved = service.apply_settings(
            SettingsWriteRequest(expected_revision=0, enabled_providers=["codex", "cursor"])
        )
        assert saved.enabled_providers == ["codex", "cursor"]
        _wait_until(lambda: "codex" in accounts.calls and "cursor" in accounts.calls)
        response = client.get("/accounts", headers=_headers())
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        Draft202012Validator(ACCOUNTS_SCHEMA).validate(response.json())
        assert response.json()["accounts"]["codex"]["label"] == "demo-codex@example.test"
        usage = client.get("/usage", headers=_headers())
        assert usage.status_code == 200
        Draft202012Validator(USAGE_SCHEMA).validate(usage.json())
        health = client.get("/health", headers=_headers())
        settings = client.get("/settings", headers=_headers())
        bootstrap = client.get("/bootstrap", headers=_headers())
        blobs = [usage.text, health.text, settings.text, bootstrap.text, logs.getvalue()]
        if paths.snapshot_cache_file.exists():
            blobs.append(paths.snapshot_cache_file.read_text(encoding="utf-8"))
        if paths.settings_file.exists():
            blobs.append(paths.settings_file.read_text(encoding="utf-8"))
        for blob in blobs:
            assert "demo-codex@example.test" not in blob
            assert "demo-cursor@example.test" not in blob
            assert FAKE_SECRET not in blob


def test_disable_clears_account_immediately_and_usage_survives_account_failure(
    tmp_path: Path,
) -> None:
    factory = SpyFactory()
    accounts = FakeAccountFactory()
    accounts.fail.add("cursor")
    service, _paths_obj, logs, _clocks = _service(tmp_path, factory, accounts)
    app = create_app(service=service, port=PORT, csrf_token=FAKE_CSRF)
    with TestClient(app, base_url=ORIGIN) as client:
        service.apply_settings(
            SettingsWriteRequest(expected_revision=0, enabled_providers=["codex", "cursor"])
        )
        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        _wait_until(lambda: "codex" in accounts.calls)
        body = client.get("/accounts", headers=_headers()).json()
        assert body["accounts"]["codex"]["label"] == "demo-codex@example.test"
        assert "cursor" not in body["accounts"]
        usage = client.get("/usage", headers=_headers()).json()
        assert usage["providers"]["cursor"]["meters"]
        service.apply_settings(
            SettingsWriteRequest(expected_revision=1, enabled_providers=["cursor"])
        )
        cleared = client.get("/accounts", headers=_headers()).json()
        assert "codex" not in cleared["accounts"]
        assert FAKE_SECRET not in logs.getvalue()
        assert FAKE_SECRET not in json.dumps(cleared)


def test_cross_site_fetch_cannot_read_accounts(tmp_path: Path) -> None:
    factory = SpyFactory()
    accounts = FakeAccountFactory()
    service, _paths_obj, _logs, _clocks = _service(tmp_path, factory, accounts)
    app = create_app(service=service, port=PORT, csrf_token=FAKE_CSRF)
    with TestClient(app, base_url=ORIGIN) as client:
        forbidden_origin = client.get(
            "/accounts",
            headers=_headers(Origin="https://evil.example"),
        )
        assert forbidden_origin.status_code == 403
        forbidden_site = client.get(
            "/accounts",
            headers=_headers(**{"Sec-Fetch-Site": "cross-site"}),
        )
        assert forbidden_site.status_code == 403
        allowed = client.get(
            "/accounts",
            headers=_headers(Origin=ORIGIN, **{"Sec-Fetch-Site": "same-origin"}),
        )
        assert allowed.status_code == 200
        host_blocked = client.get("/accounts", headers={"Host": "evil.example:8787"})
        assert host_blocked.status_code == 403


def test_account_switch_updates_on_next_collect(tmp_path: Path) -> None:
    factory = SpyFactory()
    accounts = FakeAccountFactory()
    service, _paths_obj, _logs, clocks = _service(tmp_path, factory, accounts)
    app = create_app(service=service, port=PORT, csrf_token=FAKE_CSRF)
    with TestClient(app, base_url=ORIGIN) as client:
        service.apply_settings(
            SettingsWriteRequest(expected_revision=0, enabled_providers=["codex"])
        )
        _wait_until(
            lambda: (
                client.get("/accounts", headers=_headers())
                .json()["accounts"]
                .get("codex", {})
                .get("label")
                == "demo-codex@example.test"
            )
        )
        accounts.labels["codex"] = AccountLabel(label="demo-codex-b@example.test", plan="pro")
        clocks.advance(300)
        _wait_until(
            lambda: (
                client.get("/accounts", headers=_headers())
                .json()["accounts"]
                .get("codex", {})
                .get("label")
                == "demo-codex-b@example.test"
            )
        )


def _write_headers() -> dict[str, str]:
    return {
        "Host": HOST,
        "Origin": ORIGIN,
        "Content-Type": "application/json",
        CSRF_HEADER: FAKE_CSRF,
    }


class DelayedAccountFactory(FakeAccountFactory):
    """Hold the post-refresh account read so usage can publish first."""

    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()
        self.block_next = False

    def reader_for(self, provider_id: EnabledProvider) -> Any:
        inner = super().reader_for(provider_id)

        def read() -> AccountLabel | None:
            if self.block_next:
                self.release.wait(timeout=3)
            label = inner()
            if label is None or isinstance(label, AccountLabel):
                return label
            return None

        return read


def test_manual_refresh_rereads_account_after_usage_without_leaking(
    tmp_path: Path,
) -> None:
    factory = SpyFactory()
    accounts = DelayedAccountFactory()
    service, paths, logs, _clocks = _service(tmp_path, factory, accounts)
    app = create_app(service=service, port=PORT, csrf_token=FAKE_CSRF)
    with TestClient(app, base_url=ORIGIN) as client:
        service.apply_settings(
            SettingsWriteRequest(expected_revision=0, enabled_providers=["codex"])
        )
        _wait_until(
            lambda: (
                client.get("/accounts", headers=_headers())
                .json()["accounts"]
                .get("codex", {})
                .get("label")
                == "demo-codex@example.test"
            )
        )
        first_usage = client.get("/usage", headers=_headers())
        assert first_usage.status_code == 200
        accounts.labels["codex"] = AccountLabel(label="demo-codex-b@example.test", plan="pro")
        accounts.block_next = True
        refresh = client.post("/refresh", headers=_write_headers(), json={})
        assert refresh.status_code == 200
        assert refresh.json()["status"] == "started"
        _wait_until(lambda: factory.collect_calls.count("codex") == 2)
        usage = client.get("/usage", headers=_headers())
        assert usage.status_code == 200
        still_old = client.get("/accounts", headers=_headers()).json()
        assert still_old["accounts"]["codex"]["label"] == "demo-codex@example.test"
        accounts.release.set()
        _wait_until(
            lambda: (
                client.get("/accounts", headers=_headers())
                .json()["accounts"]
                .get("codex", {})
                .get("label")
                == "demo-codex-b@example.test"
            )
        )
        cooldown = client.post("/refresh", headers=_write_headers(), json={})
        assert cooldown.status_code == 200
        assert cooldown.json()["status"] == "cooldown"
        blobs = [
            usage.text,
            refresh.text,
            cooldown.text,
            client.get("/health", headers=_headers()).text,
            client.get("/settings", headers=_headers()).text,
            logs.getvalue(),
        ]
        if paths.snapshot_cache_file.exists():
            blobs.append(paths.snapshot_cache_file.read_text(encoding="utf-8"))
        if paths.settings_file.exists():
            blobs.append(paths.settings_file.read_text(encoding="utf-8"))
        for blob in blobs:
            assert "demo-codex@example.test" not in blob
            assert "demo-codex-b@example.test" not in blob
            assert FAKE_SECRET not in blob
