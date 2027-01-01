"""Offline macOS window-app lifecycle: reuse, start, single instance, cleanup.

Network, process, and lock boundaries are fake. Tests never bind port 8787
or 8797, never launch the real GUI, and never call live providers.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

from agent_meter import macos_app
from agent_meter.http_config import DEFAULT_BIND_HOST, DEFAULT_PORT
from agent_meter.macos_lifecycle import (
    APP_ALREADY_RUNNING_MESSAGE,
    DASHBOARD_TITLE_MARKER,
    FOREIGN_PORT_MESSAGE,
    LOOPBACK_HOST,
    SERVICE_NOT_READY_MESSAGE,
    LoopbackResponse,
    MacLifecycleError,
    allowlisted_service_environ,
    dashboard_url,
    health_body_is_agent_meter,
    html_body_is_agent_meter,
    identify_agent_meter,
    prepare_dashboard_session,
    start_service_process,
    stop_owned_service,
)
from agent_meter.service_models import ServiceValidationError, parse_health_document

REPO_ROOT = Path(__file__).resolve().parents[1]
FAKE_SECRET = "fake-secret-macos-app-token-value"
HEALTH_IDLE = json.dumps({"state": "idle"}).encode("utf-8")
HEALTH_READY = json.dumps({"state": "ready"}).encode("utf-8")
DASHBOARD_HTML = b"<!DOCTYPE html><html><head><title>Agent Meter</title></head></html>"
FOREIGN_HTML = b"<!DOCTYPE html><html><head><title>Other App</title></head></html>"


class FakeStdin:
    def __init__(self, proc: FakeProc) -> None:
        self._proc = proc
        self.closed = False

    def close(self) -> None:
        self.closed = True
        if self._proc.returncode is None:
            self._proc.returncode = 0


class FakeProc:
    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.signals: list[int] = []
        self.stdin = FakeStdin(self)

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.signals.append(signal.SIGTERM)
        self.returncode = 0

    def kill(self) -> None:
        self.signals.append(signal.SIGKILL)
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            if timeout is not None:
                raise subprocess.TimeoutExpired(cmd="agent_meter.service", timeout=timeout)
            self.returncode = 0
        return self.returncode


class FakeLock:
    def __init__(self, *, busy: bool = False) -> None:
        self.busy = busy
        self.acquired = False
        self.released = False

    def acquire(self) -> None:
        if self.busy:
            raise MacLifecycleError(APP_ALREADY_RUNNING_MESSAGE)
        self.acquired = True

    def release(self) -> None:
        self.released = True


def _health_ok() -> LoopbackResponse:
    return LoopbackResponse(status=200, body=HEALTH_IDLE)


def _dashboard_ok() -> LoopbackResponse:
    return LoopbackResponse(status=200, body=DASHBOARD_HTML)


def test_dashboard_url_is_loopback_only() -> None:
    assert LOOPBACK_HOST == DEFAULT_BIND_HOST == "127.0.0.1"
    assert dashboard_url(DEFAULT_PORT) == "http://127.0.0.1:8797/"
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

    assert identify_agent_meter("127.0.0.1", 8797, fetch=fetch_ok) is True
    assert identify_agent_meter("127.0.0.1", 8797, fetch=fetch_health_only) is False
    assert identify_agent_meter("127.0.0.1", 8797, fetch=fetch_down) is False


def test_reuse_existing_agent_meter_does_not_start_or_stop_service() -> None:
    started: list[FakeProc] = []
    stopped: list[object] = []

    def fetch(host: str, port: int, path: str, timeout: float) -> LoopbackResponse | None:
        del host, port, timeout
        return {"/health": _health_ok(), "/": _dashboard_ok()}[path]

    def start() -> FakeProc:
        proc = FakeProc()
        started.append(proc)
        return proc

    def stop(proc: object) -> None:
        stopped.append(proc)

    session = prepare_dashboard_session(
        port=8797,
        lock=FakeLock(),
        port_is_open=lambda host, port: True,
        fetch=fetch,
        start_service=start,
        stop_service=stop,
    )
    assert session.owned is None
    assert session.url == "http://127.0.0.1:8797/"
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
            port=8797,
            lock=FakeLock(),
            port_is_open=lambda host, port: True,
            fetch=fetch,
            start_service=_record_start(started),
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
        port=8797,
        lock=FakeLock(),
        port_is_open=lambda host, port: False,
        fetch=fetch,
        start_service=start,
    )
    assert session.owned is proc
    session.close()
    assert proc.stdin.closed is True
    assert proc.poll() == 0
    assert proc.signals == []


def test_second_app_instance_is_rejected() -> None:
    with pytest.raises(MacLifecycleError, match=APP_ALREADY_RUNNING_MESSAGE):
        prepare_dashboard_session(
            port=8797,
            lock=FakeLock(busy=True),
            port_is_open=lambda host, port: False,
            fetch=lambda host, port, path, timeout: None,
            start_service=lambda: FakeProc(),
        )


def test_owned_service_timeout_stops_child() -> None:
    proc = FakeProc()
    stopped: list[object] = []

    def stop(owned: object) -> None:
        stopped.append(owned)

    with pytest.raises(MacLifecycleError, match=SERVICE_NOT_READY_MESSAGE):
        prepare_dashboard_session(
            port=8797,
            lock=FakeLock(),
            port_is_open=lambda host, port: False,
            fetch=lambda host, port, path, timeout: None,
            start_service=lambda: proc,
            stop_service=stop,
            ready_timeout_seconds=0.2,
        )
    assert stopped == [proc]


def test_stop_owned_service_closes_pipe_then_kills(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = FakeProc(pid=99)
    killed: list[tuple[int, int]] = []

    def ignore_close() -> None:
        proc.stdin.closed = True

    def fake_killpg(pid: int, sig: int) -> None:
        killed.append((pid, sig))
        if sig == signal.SIGKILL:
            proc.returncode = -9

    proc.stdin.close = ignore_close  # type: ignore[method-assign]
    monkeypatch.setattr(os, "killpg", fake_killpg)
    stop_owned_service(proc, term_timeout_seconds=0.1)
    assert proc.stdin.closed is True
    assert killed == [(99, signal.SIGKILL)]
    assert signal.SIGTERM not in proc.signals


def test_stop_owned_service_closes_parent_stdin_pipe() -> None:
    proc = FakeProc(pid=77)
    stop_owned_service(proc)
    assert proc.stdin.closed is True
    assert proc.poll() == 0
    assert proc.signals == []


def test_start_service_process_connects_parent_stdin_pipe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_args: tuple[object, ...] = ()
    captured_kwargs: dict[str, object] = {}

    class DummyProc:
        pid = 1234
        stdin = object()

    def fake_popen(*args: object, **kwargs: object) -> DummyProc:
        nonlocal captured_args, captured_kwargs
        captured_args = args
        captured_kwargs = kwargs
        return DummyProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    proc = start_service_process(port=9001)
    command = captured_args[0] if captured_args else captured_kwargs.get("args")
    assert command == [sys.executable, "-m", "agent_meter.service", "--parent-stdin"]
    assert captured_kwargs["stdin"] is subprocess.PIPE
    assert captured_kwargs["start_new_session"] is True
    assert proc.stdin is DummyProc.stdin


def test_service_environ_is_allowlisted_and_drops_planted_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", "/tmp/agent-meter-home")
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_SECRET)
    env = allowlisted_service_environ(port=9001)
    blob = json.dumps(env)
    assert FAKE_SECRET not in blob
    assert "OPENAI_API_KEY" not in env
    assert env["HOME"] == "/tmp/agent-meter-home"
    assert env["AGENT_METER_PORT"] == "9001"
    assert env["AGENT_METER_BIND_HOST"] == "127.0.0.1"
    assert "AGENT_METER_MODE" not in env
    assert "AGENT_METER_LIVE_MODE" not in env
    assert "PYTHONPATH" not in env or FAKE_SECRET not in env.get("PYTHONPATH", "")


FINDER_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def test_service_environ_adds_user_install_dirs_for_finder_path() -> None:
    home = "/tmp/agent-meter-home"
    env = allowlisted_service_environ(
        port=9001,
        source={"HOME": home, "PATH": FINDER_PATH},
    )
    path_parts = env["PATH"].split(":")
    assert path_parts[:4] == FINDER_PATH.split(":")
    assert f"{home}/.local/bin" in path_parts
    assert "/opt/homebrew/bin" in path_parts
    assert "/usr/local/bin" in path_parts
    assert path_parts.count(f"{home}/.local/bin") == 1
    assert path_parts.count("/opt/homebrew/bin") == 1
    assert path_parts.count("/usr/local/bin") == 1
    assert "OPENAI_API_KEY" not in env


def test_service_environ_path_keeps_existing_dirs_and_handles_missing_path() -> None:
    home = "/tmp/agent-meter-home"
    existing = f"/opt/homebrew/bin:{home}/.local/bin:/usr/bin"
    env = allowlisted_service_environ(
        port=9001,
        source={"HOME": home, "PATH": existing},
    )
    path_parts = env["PATH"].split(":")
    assert path_parts[:3] == existing.split(":")
    assert path_parts.count("/opt/homebrew/bin") == 1
    assert path_parts.count(f"{home}/.local/bin") == 1
    assert "/usr/local/bin" in path_parts

    missing_path_env = allowlisted_service_environ(
        port=9001,
        source={"HOME": home},
    )
    missing_parts = missing_path_env["PATH"].split(":")
    assert f"{home}/.local/bin" in missing_parts
    assert "/opt/homebrew/bin" in missing_parts
    assert "/usr/local/bin" in missing_parts
    assert "/usr/bin" in missing_parts


def test_service_environ_uses_path_home_when_home_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fallback_home = Path("/tmp/agent-meter-fallback-home")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fallback_home))
    env = allowlisted_service_environ(
        port=9001,
        source={"PATH": FINDER_PATH},
    )
    assert env["HOME"] == str(fallback_home)
    assert f"{fallback_home}/.local/bin" in env["PATH"].split(":")
    assert "OPENAI_API_KEY" not in env


def test_macos_app_source_does_not_open_js_bridge() -> None:
    source = (REPO_ROOT / "src" / "agent_meter" / "macos_app.py").read_text(encoding="utf-8")
    assert "js_api=" not in source
    assert "js_api =" not in source
    assert "create_window(" in source
    assert "addScriptMessageHandler" not in source
    assert "http://127.0.0.1:" in source or "dashboard_url" in source


def test_window_opens_as_small_frameless_card_on_top(monkeypatch: pytest.MonkeyPatch) -> None:
    created: dict[str, object] = {}

    def create_window(title: str, url: str, **options: object) -> None:
        created.update(options, title=title, url=url)

    fake_webview = ModuleType("webview")
    monkeypatch.setattr(fake_webview, "create_window", create_window, raising=False)
    monkeypatch.setattr(fake_webview, "start", lambda: None, raising=False)
    monkeypatch.setitem(sys.modules, "webview", fake_webview)
    monkeypatch.setattr(macos_app, "_install_native_window_drag", lambda: None)
    monkeypatch.setattr(macos_app, "_install_cocoa_quit_signals", lambda webview: None)

    macos_app._open_window("http://127.0.0.1:9001/")

    assert created["url"] == "http://127.0.0.1:9001/"
    assert (created["width"], created["height"]) == (208, 176)
    assert created["min_size"] == (160, 96)
    assert created["resizable"] is True
    assert created["frameless"] is True
    assert created["on_top"] is True
    assert created["easy_drag"] is False
    assert "js_api" not in created


@pytest.mark.parametrize(
    ("start", "current", "expected"),
    [
        ((100.0, 90.0), (103.0, 90.0), True),
        ((100.0, 90.0), (100.0, 84.0), True),
        ((100.0, 90.0), (102.0, 91.0), False),
        ((2.0, 90.0), (40.0, 90.0), False),
        ((206.0, 2.0), (240.0, -40.0), False),
        ((100.0, 174.0), (100.0, 220.0), False),
    ],
)
def test_window_drag_ignores_clicks_and_resize_edges(
    start: tuple[float, float], current: tuple[float, float], expected: bool
) -> None:
    assert macos_app.is_window_drag(start, current, (208.0, 176.0)) is expected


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
