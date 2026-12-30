"""Offline macOS window-app lifecycle: reuse, start, single instance, cleanup.

Network, process, lock, and clock boundaries are fake. Tests never bind
port 8787, never launch the real GUI, and never call live providers.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from agent_meter.http_config import DEFAULT_BIND_HOST, DEFAULT_PORT
from agent_meter.macos_lifecycle import (
    APP_ALREADY_RUNNING_MESSAGE,
    DASHBOARD_TITLE_MARKER,
    FOREIGN_PORT_MESSAGE,
    LOOPBACK_HOST,
    SERVICE_NOT_READY_MESSAGE,
    AppAlreadyRunningError,
    FakeClock,
    LoopbackResponse,
    MacLifecycleError,
    OwnedService,
    allowlisted_service_environ,
    dashboard_url,
    health_body_is_agent_meter,
    html_body_is_agent_meter,
    identify_agent_meter,
    prepare_dashboard_session,
    stop_owned_service,
)
from agent_meter.service_models import ServiceValidationError, parse_health_document

REPO_ROOT = Path(__file__).resolve().parents[1]
FAKE_SECRET = "fake-secret-macos-app-token-value"
HEALTH_IDLE = json.dumps({"state": "idle"}).encode("utf-8")
HEALTH_READY = json.dumps({"state": "ready"}).encode("utf-8")
DASHBOARD_HTML = b"<!DOCTYPE html><html><head><title>Agent Meter</title></head></html>"
FOREIGN_HTML = b"<!DOCTYPE html><html><head><title>Other App</title></head></html>"


class FakeProc:
    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.signals: list[int] = []

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.signals.append(signal.SIGTERM)
        self.returncode = 0

    def kill(self) -> None:
        self.signals.append(signal.SIGKILL)
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class FakeLock:
    def __init__(self, *, busy: bool = False) -> None:
        self.busy = busy
        self.acquired = False
        self.released = False

    def acquire(self) -> None:
        if self.busy:
            raise AppAlreadyRunningError()
        self.acquired = True

    def release(self) -> None:
        self.released = True


def _health_ok() -> LoopbackResponse:
    return LoopbackResponse(status=200, body=HEALTH_IDLE)


def _dashboard_ok() -> LoopbackResponse:
    return LoopbackResponse(status=200, body=DASHBOARD_HTML)


def test_dashboard_url_is_loopback_only() -> None:
    assert LOOPBACK_HOST == DEFAULT_BIND_HOST == "127.0.0.1"
    assert dashboard_url(DEFAULT_PORT) == "http://127.0.0.1:8787/"
    assert dashboard_url(9001) == "http://127.0.0.1:9001/"


def test_health_identity_accepts_schema_valid_states() -> None:
    for payload in (
        {"state": "idle"},
        {"state": "ready"},
        {"state": "ready", "collecting": True},
        {
            "state": "degraded",
            "error": {"code": "config_error", "message": "Settings could not be read"},
        },
    ):
        parse_health_document(payload)
        assert health_body_is_agent_meter(200, json.dumps(payload).encode("utf-8")) is True


def test_health_identity_rejects_foreign_or_broken_bodies() -> None:
    rejected = (
        (200, b"not-json"),
        (200, b"{}"),
        (200, b'{"state":"ok"}'),
        (200, b'{"state":"idle","token":"nope"}'),
        (200, b'{"status":"ok"}'),
        (503, HEALTH_IDLE),
        (404, HEALTH_READY),
        (200, b""),
    )
    for status, body in rejected:
        assert health_body_is_agent_meter(status, body) is False
    with pytest.raises(ServiceValidationError):
        parse_health_document({"state": "ok"})


def test_dashboard_identity_requires_agent_meter_title() -> None:
    assert DASHBOARD_TITLE_MARKER == "<title>Agent Meter</title>"
    assert html_body_is_agent_meter(200, DASHBOARD_HTML) is True
    assert html_body_is_agent_meter(200, FOREIGN_HTML) is False
    assert html_body_is_agent_meter(404, DASHBOARD_HTML) is False


def test_identify_requires_health_and_dashboard() -> None:
    def fetch_ok(host: str, port: int, path: str, timeout: float) -> LoopbackResponse | None:
        del host, port, timeout
        return {"/health": _health_ok(), "/": _dashboard_ok()}[path]

    def fetch_health_only(
        host: str, port: int, path: str, timeout: float
    ) -> LoopbackResponse | None:
        del host, port, timeout
        if path == "/health":
            return _health_ok()
        return LoopbackResponse(status=200, body=FOREIGN_HTML)

    def fetch_down(host: str, port: int, path: str, timeout: float) -> LoopbackResponse | None:
        del host, port, path, timeout
        return None

    assert identify_agent_meter("127.0.0.1", 8787, fetch=fetch_ok) is True
    assert identify_agent_meter("127.0.0.1", 8787, fetch=fetch_health_only) is False
    assert identify_agent_meter("127.0.0.1", 8787, fetch=fetch_down) is False


def test_reuse_existing_agent_meter_does_not_start_or_stop_service() -> None:
    started: list[FakeProc] = []
    stopped: list[OwnedService] = []

    def fetch(host: str, port: int, path: str, timeout: float) -> LoopbackResponse | None:
        del host, port, timeout
        return {"/health": _health_ok(), "/": _dashboard_ok()}[path]

    def start() -> FakeProc:
        proc = FakeProc()
        started.append(proc)
        return proc

    def stop(owned: OwnedService) -> None:
        stopped.append(owned)

    session = prepare_dashboard_session(
        port=8787,
        lock=FakeLock(),
        port_is_open=lambda host, port: True,
        fetch=fetch,
        start_service=start,
        stop_service=stop,
        clock=FakeClock(),
    )
    assert session.owned is None
    assert session.url == "http://127.0.0.1:8787/"
    assert started == []
    session.close()
    assert stopped == []


def _record_start(started: list[object]) -> Callable[[], FakeProc]:
    def start() -> FakeProc:
        proc = FakeProc()
        started.append(proc)
        return proc

    return start


def test_foreign_listener_is_rejected_without_starting_service() -> None:
    started: list[object] = []

    def fetch(host: str, port: int, path: str, timeout: float) -> LoopbackResponse | None:
        del host, port, timeout
        if path == "/health":
            return LoopbackResponse(status=200, body=b'{"ok":true}')
        return LoopbackResponse(status=200, body=FOREIGN_HTML)

    with pytest.raises(MacLifecycleError, match=FOREIGN_PORT_MESSAGE):
        prepare_dashboard_session(
            port=8787,
            lock=FakeLock(),
            port_is_open=lambda host, port: True,
            fetch=fetch,
            start_service=_record_start(started),
            clock=FakeClock(),
        )
    assert started == []


def test_starts_owned_service_when_port_is_free() -> None:
    proc = FakeProc()
    ready = {"value": False}

    def fetch(host: str, port: int, path: str, timeout: float) -> LoopbackResponse | None:
        del host, port, timeout
        if not ready["value"]:
            return None
        return {"/health": _health_ok(), "/": _dashboard_ok()}[path]

    def start() -> FakeProc:
        ready["value"] = True
        return proc

    session = prepare_dashboard_session(
        port=8787,
        lock=FakeLock(),
        port_is_open=lambda host, port: False,
        fetch=fetch,
        start_service=start,
        clock=FakeClock(),
    )
    assert session.owned is not None
    assert session.owned.proc is proc
    session.close()
    assert proc.poll() == 0


def test_second_app_instance_is_rejected() -> None:
    with pytest.raises(AppAlreadyRunningError, match=APP_ALREADY_RUNNING_MESSAGE):
        prepare_dashboard_session(
            port=8787,
            lock=FakeLock(busy=True),
            port_is_open=lambda host, port: False,
            fetch=lambda host, port, path, timeout: None,
            start_service=lambda: FakeProc(),
            clock=FakeClock(),
        )


def test_owned_service_timeout_stops_child() -> None:
    proc = FakeProc()
    stopped: list[OwnedService] = []

    def stop(owned: OwnedService) -> None:
        stopped.append(owned)

    with pytest.raises(MacLifecycleError, match=SERVICE_NOT_READY_MESSAGE):
        prepare_dashboard_session(
            port=8787,
            lock=FakeLock(),
            port_is_open=lambda host, port: False,
            fetch=lambda host, port, path, timeout: None,
            start_service=lambda: proc,
            stop_service=stop,
            clock=FakeClock(),
            ready_timeout_seconds=0.2,
        )
    assert len(stopped) == 1
    assert stopped[0].proc is proc


def test_stop_owned_service_terminates_then_kills(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = FakeProc(pid=99)
    killed: list[tuple[int, int]] = []

    def fake_killpg(pid: int, sig: int) -> None:
        killed.append((pid, sig))
        if sig == signal.SIGKILL:
            proc.returncode = -9

    def wait_timeout(timeout: float | None = None) -> int:
        del timeout
        if proc.returncode is None:
            raise subprocess.TimeoutExpired(cmd="agent_meter.service", timeout=0.1)
        return proc.returncode

    proc.wait = wait_timeout  # type: ignore[method-assign]
    monkeypatch.setattr(os, "killpg", fake_killpg)
    stop_owned_service(OwnedService(proc=proc), term_timeout_seconds=0.1)
    assert killed == [(99, signal.SIGTERM), (99, signal.SIGKILL)]


def test_service_environ_is_allowlisted_and_drops_planted_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", "/tmp/agent-meter-home")
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_SECRET)
    monkeypatch.setenv("AGENT_METER_LIVE_MODE", "0")
    env = allowlisted_service_environ(port=8787)
    blob = json.dumps(env)
    assert FAKE_SECRET not in blob
    assert "OPENAI_API_KEY" not in env
    assert env["HOME"] == "/tmp/agent-meter-home"
    assert env["AGENT_METER_PORT"] == "8787"
    assert env["AGENT_METER_BIND_HOST"] == "127.0.0.1"
    assert env["AGENT_METER_MODE"] == "development"
    assert "PYTHONPATH" not in env or FAKE_SECRET not in env.get("PYTHONPATH", "")


def test_macos_app_source_does_not_open_js_bridge() -> None:
    source = (REPO_ROOT / "src" / "agent_meter" / "macos_app.py").read_text(encoding="utf-8")
    assert "js_api=" not in source
    assert "js_api =" not in source
    assert "create_window(" in source
    assert "http://127.0.0.1:" in source or "dashboard_url" in source


def test_macos_modules_import_without_pywebview() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import agent_meter.macos_lifecycle, agent_meter.macos_app",
        ],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", ""),
            "PYTHONNOUSERSITE": "1",
        },
    )
    assert completed.returncode == 0, completed.stderr
    assert FAKE_SECRET not in completed.stdout
    assert FAKE_SECRET not in completed.stderr


def test_lifecycle_error_messages_have_no_local_paths() -> None:
    for message in (
        APP_ALREADY_RUNNING_MESSAGE,
        FOREIGN_PORT_MESSAGE,
        SERVICE_NOT_READY_MESSAGE,
    ):
        assert "/Users/" not in message
        assert "/home/" not in message
        assert "Library/" not in message
