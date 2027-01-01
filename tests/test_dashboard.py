"""B2-06 same-origin dashboard against the real B2-04 loopback API.

Clock, providers, and disk stay fake. No live credentials or upstream calls.
"""

from __future__ import annotations

import io
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent_meter.cache import ProviderCollectionFailure, ProviderCollectionSuccess
from agent_meter.collector_service import CollectorService
from agent_meter.http_api import CSRF_HEADER, create_app
from agent_meter.http_config import DEFAULT_PORT
from agent_meter.http_security import CSP
from agent_meter.models import QuotaMeter
from agent_meter.paths import resolve_runtime_paths
from agent_meter.provider_registry import ProviderCollectorFactory
from agent_meter.providers.codex_rpc import CODEX_SOURCE
from agent_meter.settings import EnabledProvider, SettingsWriteRequest
from agent_meter.settings_store import SettingsStore

NOW = 2_000_000_000
PORT = DEFAULT_PORT
ORIGIN = f"http://127.0.0.1:{PORT}"
HOST = f"127.0.0.1:{PORT}"
FAKE_CSRF = "test-csrf-token-ok"
REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS = REPO_ROOT / "src" / "agent_meter" / "assets"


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

    def set_result(self, provider_id: str, result: object) -> None:
        self._results[provider_id] = result

    def collector_for(self, provider_id: EnabledProvider) -> Any:
        def collect(
            *, now: int, deadline_seconds: float
        ) -> ProviderCollectionSuccess | ProviderCollectionFailure:
            with self._lock:
                bound = self._results[provider_id]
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


def _headers(**extra: str) -> dict[str, str]:
    headers = {"Host": HOST}
    headers.update(extra)
    return headers


def _put_headers() -> dict[str, str]:
    return {
        "Host": HOST,
        "Origin": ORIGIN,
        "Content-Type": "application/json",
        CSRF_HEADER: FAKE_CSRF,
    }


def _success() -> ProviderCollectionSuccess:
    return ProviderCollectionSuccess(
        provider_id="codex",
        source=CODEX_SOURCE,
        collected_at=NOW,
        meters=(
            QuotaMeter(
                id="five_hour",
                label="5 hour",
                kind="quota",
                unit="percent",
                remaining_percentage=0,
                reset_at=NOW + 600,
            ),
        ),
    )


def _make_client(tmp_path: Path, factory: SpyFactory) -> Iterator[TestClient]:
    paths = resolve_runtime_paths(config_dir=tmp_path / "config", cache_dir=tmp_path / "cache")
    clocks = FakeClocks()
    service = CollectorService(
        paths,
        wall_clock=clocks,
        monotonic_clock=clocks,
        wakeup=clocks,
        collector_factory=factory,
        stderr=io.StringIO(),
        shutdown_deadline_seconds=0.5,
    )
    app = create_app(service=service, port=PORT, csrf_token=FAKE_CSRF)
    with TestClient(app, base_url=ORIGIN) as client:
        yield client


def _asset_texts() -> list[tuple[Path, str]]:
    files: list[tuple[Path, str]] = []
    for path in ASSETS.rglob("*"):
        if path.suffix.lower() in {".html", ".css", ".js"}:
            files.append((path, path.read_text(encoding="utf-8")))
    return files


def test_dashboard_page_and_nested_modules_are_same_origin_with_csp(tmp_path: Path) -> None:
    factory = SpyFactory()
    for client in _make_client(tmp_path, factory):
        page = client.get("/", headers=_headers())
        assert page.status_code == 200
        assert page.headers["content-security-policy"] == CSP
        html = page.text
        assert "啟用後會從本機已登入的服務收集資料。" in html
        assert 'type="module"' in html
        assert "https://" not in html
        assert "http://" not in html
        css = client.get("/assets/app.css", headers=_headers())
        assert css.status_code == 200
        assert "text/css" in css.headers["content-type"]
        module = client.get("/assets/dashboard/format.js", headers=_headers())
        assert module.status_code == 200
        assert "javascript" in module.headers["content-type"]
        nested = client.get("/assets/dashboard/dashboard.js", headers=_headers())
        assert nested.status_code == 200
        bootstrap = client.get("/bootstrap", headers=_headers())
        assert bootstrap.status_code == 200
        assert FAKE_CSRF not in str(bootstrap.url)


def test_assets_contain_no_external_urls_or_html_injection_apis() -> None:
    texts = _asset_texts()
    assert texts
    for path, text in texts:
        lowered = text.lower()
        assert "https://" not in text, path
        assert "http://" not in text, path
        assert "cdn." not in lowered, path
        assert "innerhtml" not in lowered, path
        assert "outerhtml" not in lowered, path
        assert "insertadjacenthtml" not in lowered, path
        assert "localstorage" not in lowered, path
        assert "sessionstorage" not in lowered, path


def test_enable_save_usage_and_disable_against_real_local_api(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _success())
    paths = resolve_runtime_paths(config_dir=tmp_path / "config", cache_dir=tmp_path / "cache")
    clocks = FakeClocks()
    service = CollectorService(
        paths,
        wall_clock=clocks,
        monotonic_clock=clocks,
        wakeup=clocks,
        collector_factory=factory,
        stderr=io.StringIO(),
        shutdown_deadline_seconds=0.5,
    )
    app = create_app(service=service, port=PORT, csrf_token=FAKE_CSRF)
    with TestClient(app, base_url=ORIGIN) as client:
        settings = client.get("/settings", headers=_headers())
        assert settings.status_code == 200
        assert settings.json()["enabled_providers"] == []
        assert settings.json()["revision"] == 0
        idle_usage = client.get("/usage", headers=_headers())
        assert idle_usage.status_code == 503
        assert idle_usage.json()["error"]["code"] == "no_enabled_providers"
        health = client.get("/health", headers=_headers())
        assert health.json()["state"] == "idle"

        saved = client.put(
            "/settings",
            headers=_put_headers(),
            json={"expected_revision": 0, "enabled_providers": ["codex"]},
        )
        assert saved.status_code == 200
        assert saved.json()["enabled_providers"] == ["codex"]
        assert saved.json()["revision"] == 1
        reloaded = client.get("/settings", headers=_headers())
        assert reloaded.json()["enabled_providers"] == ["codex"]

        _wait_until(lambda: client.get("/usage", headers=_headers()).status_code == 200)
        usage = client.get("/usage", headers=_headers())
        assert usage.status_code == 200
        body = usage.json()
        assert set(body["providers"]) == {"codex"}
        meter = body["providers"]["codex"]["meters"][0]
        assert meter["remaining_percentage"] == 0
        assert "generated_at" in body
        assert body["providers"]["codex"]["collected_at"] == NOW

        disabled = client.put(
            "/settings",
            headers=_put_headers(),
            json={"expected_revision": 1, "enabled_providers": []},
        )
        assert disabled.status_code == 200
        assert disabled.json()["enabled_providers"] == []
        gone = client.get("/usage", headers=_headers())
        assert gone.status_code == 503
        assert gone.json()["error"]["code"] == "no_enabled_providers"
        assert SettingsStore(paths).load().enabled_providers == []


def test_put_settings_conflict_does_not_apply_stale_revision(tmp_path: Path) -> None:
    factory = SpyFactory()
    factory.set_result("codex", _success())
    paths = resolve_runtime_paths(config_dir=tmp_path / "config", cache_dir=tmp_path / "cache")
    SettingsStore(paths).save(
        SettingsWriteRequest(expected_revision=0, enabled_providers=["codex"])
    )
    clocks = FakeClocks()
    service = CollectorService(
        paths,
        wall_clock=clocks,
        monotonic_clock=clocks,
        wakeup=clocks,
        collector_factory=factory,
        stderr=io.StringIO(),
        shutdown_deadline_seconds=0.5,
    )
    app = create_app(service=service, port=PORT, csrf_token=FAKE_CSRF)
    with TestClient(app, base_url=ORIGIN) as client:
        conflict = client.put(
            "/settings",
            headers=_put_headers(),
            json={"expected_revision": 0, "enabled_providers": ["cursor"]},
        )
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "revision_conflict"
        current = client.get("/settings", headers=_headers())
        assert current.json()["enabled_providers"] == ["codex"]
        assert current.json()["revision"] == 1


def test_package_includes_nested_dashboard_modules() -> None:
    from importlib.resources import files

    assets = files("agent_meter").joinpath("assets")
    assert assets.joinpath("index.html").is_file()
    assert assets.joinpath("dashboard").joinpath("api.js").is_file()
    assert assets.joinpath("dashboard").joinpath("dashboard.js").is_file()
    html = assets.joinpath("index.html").read_text(encoding="utf-8")
    assert "https://" not in html


def test_node_dashboard_suite_if_node_is_available() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    completed = subprocess.run(
        [
            node,
            "--test",
            "tests/js/format.test.js",
            "tests/js/fencing.test.js",
            "tests/js/view.test.js",
            "tests/js/poller.test.js",
            "tests/js/api.test.js",
            "tests/js/render.test.js",
            "tests/js/dashboard.test.js",
            "tests/js/manual-refresh.test.js",
            "tests/js/assets-security.test.js",
            "tests/js/compact-layout.test.js",
            "tests/js/mini.test.js",
        ],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
