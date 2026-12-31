"""Offline desktop E2E harness: fake providers/clock, real HTTP + disk（B2-07）.

Responsibility: start a loopback uvicorn server around CollectorService with
injected fakes, talk to the real API and static UI assets, and persist
settings/cache on disk. Non-goals: live provider login, reading real
sessions, wall-clock 24h soak, or mocking HTTP into always-success.

Inputs: tmp RuntimePaths, fake collectors, optional replace hooks. Outputs:
HTTP responses and on-disk files. Units: fake clocks are UTC Unix seconds
and monotonic seconds.

Contract: `docs/contracts/http-api.md` and `docs/contracts/desktop-service.md`.
Retry/cache/fallback stay in CollectorService; this harness only wires them.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from agent_meter.cache import ProviderCollectionFailure, ProviderCollectionSuccess
from agent_meter.cache_store import PersistentSnapshotCache, SnapshotCacheStore
from agent_meter.collector_service import CollectorService
from agent_meter.http_api import CSRF_HEADER, create_app
from agent_meter.models import ErrorCategory, QuotaMeter
from agent_meter.paths import RuntimePaths, resolve_runtime_paths
from agent_meter.provider_registry import ProviderCollectorFactory
from agent_meter.providers.claude import CLAUDE_SOURCE
from agent_meter.providers.codex_rpc import CODEX_SOURCE
from agent_meter.providers.cursor import CURSOR_SOURCE
from agent_meter.settings import EnabledProvider, SettingsWriteRequest
from agent_meter.settings_store import SettingsStore

NOW = 2_000_000_000
FAKE_SECRET = "PLANTED_PROVIDER_TOKEN_VALUE_DO_NOT_EMIT"
PRIVATE_PATH_MARKER = "/Users/example/Library/Application Support/Agent Meter/settings.json"
LOOPBACK = "127.0.0.1"


class FakeClocks:
    """Wall + monotonic + wakeup driven by tests. wait() never uses time.sleep."""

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


def wait_until(predicate: Any, *, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not met before timeout")


def free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((LOOPBACK, 0))
    port = int(sock.getsockname()[1])
    sock.close()
    assert port not in {8787, 8797}
    return port


def runtime_paths(tmp_path: Path) -> RuntimePaths:
    return resolve_runtime_paths(config_dir=tmp_path / "config", cache_dir=tmp_path / "cache")


def quota(*, meter_id: str, label: str, remaining_percentage: float) -> QuotaMeter:
    return QuotaMeter(
        id=meter_id,
        label=label,
        kind="quota",
        unit="percent",
        remaining_percentage=remaining_percentage,
        reset_at=NOW + 600,
    )


def success(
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
        meters=(quota(meter_id=meter_id, label=label, remaining_percentage=remaining_percentage),),
    )


def failure(
    provider_id: str,
    source: str,
    *,
    category: ErrorCategory = "timeout",
) -> ProviderCollectionFailure:
    return ProviderCollectionFailure(
        provider_id=provider_id,
        source=source,
        category=category,
        message=f"Provider failed {FAKE_SECRET}",
        retryable=True,
    )


def save_settings(paths: RuntimePaths, *providers: EnabledProvider) -> None:
    SettingsStore(paths).save(
        SettingsWriteRequest(expected_revision=0, enabled_providers=list(providers))
    )


def default_success_factory() -> SpyFactory:
    factory = SpyFactory()
    factory.set_result(
        "codex",
        success(
            "codex", CODEX_SOURCE, remaining_percentage=82, meter_id="five_hour", label="5 hour"
        ),
    )
    factory.set_result(
        "cursor",
        success(
            "cursor",
            CURSOR_SOURCE,
            remaining_percentage=36.55,
            meter_id="cursor_models",
            label="Cursor Models",
        ),
    )
    factory.set_result(
        "claude",
        success(
            "claude",
            CLAUDE_SOURCE,
            remaining_percentage=50,
            meter_id="five_hour",
            label="5 hour",
        ),
    )
    return factory


class DesktopHarness:
    """Real loopback HTTP + disk cache with fake collectors and clocks."""

    def __init__(
        self,
        tmp_path: Path,
        factory: SpyFactory,
        *,
        cache: PersistentSnapshotCache | None = None,
        settings_store: SettingsStore | None = None,
        port: int | None = None,
    ) -> None:
        self.paths = runtime_paths(tmp_path)
        self.factory = factory
        self.clocks = FakeClocks()
        self.port = port if port is not None else free_port()
        self.origin = f"http://{LOOPBACK}:{self.port}"
        self.host = f"{LOOPBACK}:{self.port}"
        self.logs_path = tmp_path / "service.stderr"
        self._stderr = self.logs_path.open("w", encoding="utf-8")
        self.cache = cache
        self.service = CollectorService(
            self.paths,
            wall_clock=self.clocks,
            monotonic_clock=self.clocks,
            wakeup=self.clocks,
            collector_factory=factory,
            settings_store=settings_store,
            cache=cache
            if cache is not None
            else PersistentSnapshotCache(SnapshotCacheStore(self.paths), self.clocks),
            stderr=self._stderr,
            shutdown_deadline_seconds=0.5,
        )
        self.app = create_app(service=self.service, port=self.port, manage_lifecycle=True)
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self.client = httpx.Client(base_url=self.origin, timeout=2.0)

    def start(self) -> None:
        config = uvicorn.Config(
            self.app,
            host=LOOPBACK,
            port=self.port,
            log_level="error",
            access_log=False,
            lifespan="on",
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, name="agent-meter-e2e-http", daemon=True)
        self._server = server
        self._thread = thread
        thread.start()
        wait_until(lambda: bool(getattr(server, "started", False)), timeout=5.0)
        wait_until(self._health_ok, timeout=5.0)

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        self.client.close()
        self._stderr.close()

    def restart(self) -> None:
        self.stop()
        self._stderr = self.logs_path.open("a", encoding="utf-8")
        self.service = CollectorService(
            self.paths,
            wall_clock=self.clocks,
            monotonic_clock=self.clocks,
            wakeup=self.clocks,
            collector_factory=self.factory,
            cache=PersistentSnapshotCache(SnapshotCacheStore(self.paths), self.clocks),
            stderr=self._stderr,
            shutdown_deadline_seconds=0.5,
        )
        self.app = create_app(service=self.service, port=self.port, manage_lifecycle=True)
        self.client = httpx.Client(base_url=self.origin, timeout=2.0)
        self.start()

    def _health_ok(self) -> bool:
        try:
            response = self.client.get("/health", headers={"Host": self.host})
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    def get(self, path: str) -> httpx.Response:
        return self.client.get(path, headers={"Host": self.host})

    def bootstrap_token(self) -> str:
        response = self.get("/bootstrap")
        assert response.status_code == 200
        token = response.json()["csrf_token"]
        assert isinstance(token, str) and token != ""
        return token

    def put_settings(self, expected_revision: int, enabled: list[str]) -> httpx.Response:
        token = self.bootstrap_token()
        return self.client.put(
            "/settings",
            headers={
                "Host": self.host,
                "Origin": self.origin,
                "Content-Type": "application/json",
                CSRF_HEADER: token,
            },
            content=json.dumps(
                {"expected_revision": expected_revision, "enabled_providers": enabled}
            ),
        )

    def stderr_text(self) -> str:
        self._stderr.flush()
        return self.logs_path.read_text(encoding="utf-8")


@contextmanager
def running_harness(
    tmp_path: Path,
    factory: SpyFactory | None = None,
    **kwargs: Any,
) -> Iterator[DesktopHarness]:
    harness = DesktopHarness(
        tmp_path,
        factory if factory is not None else default_success_factory(),
        **kwargs,
    )
    harness.start()
    try:
        yield harness
    finally:
        harness.stop()
