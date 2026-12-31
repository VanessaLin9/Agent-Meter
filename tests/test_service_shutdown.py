"""Offline service shutdown: SIGTERM finally, --parent-stdin EOF, standalone stay-up.

Starts an idle Collector on a free loopback port with a temp HOME. Tests never
bind 8787 or 8797, never launch the macOS GUI, and never enable live providers.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

LOOPBACK = "127.0.0.1"
PRIVATE_PATH_MARKERS = ("/Users/", "/home/", "Library/Application Support")
PARENT_STDIN_FLAG = "--parent-stdin"


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((LOOPBACK, 0))
    port = int(sock.getsockname()[1])
    sock.close()
    assert port not in {8787, 8797}
    return port


def _service_env(home: Path, port: int) -> dict[str, str]:
    return {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", ""),
        "AGENT_METER_PORT": str(port),
        "AGENT_METER_BIND_HOST": "127.0.0.1",
        "PYTHONNOUSERSITE": "1",
    }


def _wait_http(port: int, *, timeout: float = 5.0) -> httpx.Response:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return httpx.get(
                f"http://{LOOPBACK}:{port}/health",
                headers={"Host": f"{LOOPBACK}:{port}"},
                timeout=0.3,
            )
        except httpx.HTTPError as exc:
            last_error = exc
            time.sleep(0.05)
    raise AssertionError(f"service did not become ready: {last_error}")


def _assert_safe_cli_text(text: str) -> None:
    assert "Traceback" not in text
    for marker in PRIVATE_PATH_MARKERS:
        assert marker not in text


def _stop(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _start_service(
    home: Path,
    port: int,
    *,
    stdin: int | None = None,
    parent_stdin: bool = False,
) -> subprocess.Popen[str]:
    command = [sys.executable, "-m", "agent_meter.service"]
    if parent_stdin:
        command.append(PARENT_STDIN_FLAG)
    return subprocess.Popen(
        command,
        env=_service_env(home, port),
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_sigterm_exits_cleanly_and_releases_instance_lock(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    port = _free_port()
    proc = _start_service(home, port)
    try:
        health = _wait_http(port)
        assert health.status_code == 200
        assert health.json() == {"state": "idle"}
        proc.send_signal(signal.SIGTERM)
        try:
            proc.send_signal(signal.SIGTERM)
        except ProcessLookupError:
            pass
        returncode = proc.wait(timeout=5)
        stderr = proc.stderr.read() if proc.stderr is not None else ""
        stdout = proc.stdout.read() if proc.stdout is not None else ""
        # CONTRACT: SIGTERM must run Collector stop/finally, not die from SIG_DFL.
        assert returncode == 0
        assert stdout == ""
        _assert_safe_cli_text(stderr)
    finally:
        _stop(proc)

    port2 = _free_port()
    restarted = _start_service(home, port2)
    try:
        health = _wait_http(port2)
        assert health.json() == {"state": "idle"}
    finally:
        _stop(restarted)


def test_parent_stdin_eof_stops_owned_service(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    port = _free_port()
    proc = _start_service(home, port, stdin=subprocess.PIPE, parent_stdin=True)
    try:
        health = _wait_http(port)
        assert health.json() == {"state": "idle"}
        assert proc.stdin is not None
        proc.stdin.close()
        returncode = proc.wait(timeout=5)
        stderr = proc.stderr.read() if proc.stderr is not None else ""
        stdout = proc.stdout.read() if proc.stdout is not None else ""
        assert returncode == 0
        assert stdout == ""
        _assert_safe_cli_text(stderr)
        assert "Fatal Python error" not in stderr
        assert "_enter_buffered_busy" not in stderr
    finally:
        if proc.stdin is not None and not proc.stdin.closed:
            proc.stdin.close()
        _stop(proc)

    port2 = _free_port()
    restarted = _start_service(home, port2)
    try:
        health = _wait_http(port2)
        assert health.json() == {"state": "idle"}
    finally:
        _stop(restarted)


def test_standalone_service_ignores_pipe_stdin_without_flag(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    port = _free_port()
    proc = _start_service(home, port, stdin=subprocess.PIPE)
    try:
        health = _wait_http(port)
        assert health.json() == {"state": "idle"}
        assert proc.stdin is not None
        proc.stdin.close()
        time.sleep(0.4)
        assert proc.poll() is None
        still = _wait_http(port, timeout=1.0)
        assert still.json() == {"state": "idle"}
    finally:
        if proc.stdin is not None and not proc.stdin.closed:
            proc.stdin.close()
        _stop(proc)


def test_closing_owned_pipe_does_not_stop_standalone_service(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    owned_port = _free_port()
    owned = _start_service(home, owned_port, stdin=subprocess.PIPE, parent_stdin=True)
    other_home = tmp_path / "other-home"
    other_home.mkdir()
    standalone_port = _free_port()
    standalone = _start_service(other_home, standalone_port, stdin=subprocess.PIPE)
    try:
        assert _wait_http(owned_port).json() == {"state": "idle"}
        assert _wait_http(standalone_port).json() == {"state": "idle"}
        assert owned.stdin is not None
        owned.stdin.close()
        assert owned.wait(timeout=5) == 0
        time.sleep(0.3)
        assert standalone.poll() is None
        assert _wait_http(standalone_port, timeout=1.0).json() == {"state": "idle"}
    finally:
        if owned.stdin is not None and not owned.stdin.closed:
            owned.stdin.close()
        if standalone.stdin is not None and not standalone.stdin.closed:
            standalone.stdin.close()
        _stop(owned)
        _stop(standalone)
