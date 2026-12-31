"""Desktop CLI startup, wheel install, and fixed error messages（B2-07）.

Subprocess checks stay offline: default enablement is empty, HOME is a temp
dir, and no live provider login state is read.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import httpx
import pytest

from agent_meter.http_config import PORT_IN_USE_MESSAGE
from agent_meter.schema_resources import PACKAGED_SCHEMA_NAMES, read_schema_text
from agent_meter.service import main as service_main

REPO_ROOT = Path(__file__).resolve().parents[1]
LOOPBACK = "127.0.0.1"
PRIVATE_PATH_MARKERS = ("/Users/", "/home/", "Library/Application Support")


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((LOOPBACK, 0))
    port = int(sock.getsockname()[1])
    sock.close()
    assert port not in {8787, 8797}
    return port


def _wait_http(port: int, path: str = "/health", *, timeout: float = 5.0) -> httpx.Response:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            response = httpx.get(
                f"http://{LOOPBACK}:{port}{path}",
                headers={"Host": f"{LOOPBACK}:{port}"},
                timeout=0.3,
            )
            return response
        except httpx.HTTPError as exc:
            last_error = exc
            time.sleep(0.05)
    raise AssertionError(f"service did not become ready: {last_error}")


def _service_env(home: Path, port: int) -> dict[str, str]:
    env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", ""),
        "AGENT_METER_PORT": str(port),
        "AGENT_METER_BIND_HOST": "127.0.0.1",
        "AGENT_METER_MODE": "development",
        "AGENT_METER_LIVE_MODE": "0",
        "PYTHONNOUSERSITE": "1",
    }
    return env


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


@pytest.fixture
def built_wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out_dir = tmp_path_factory.mktemp("wheel")
    subprocess.run(
        [
            "uv",
            "build",
            "--wheel",
            "--offline",
            "--no-build-isolation",
            "--out-dir",
            str(out_dir),
        ],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    wheels = list(out_dir.glob("agent_meter-*.whl"))
    assert len(wheels) == 1
    return wheels[0]


def test_schema_resources_cover_public_contract_files() -> None:
    for name in PACKAGED_SCHEMA_NAMES:
        payload = json.loads(read_schema_text(name))
        assert payload["$schema"].endswith("draft/2020-12/schema")
        repo = json.loads((REPO_ROOT / "schemas" / name).read_text(encoding="utf-8"))
        assert payload == repo


def test_wheel_contains_assets_and_schemas(built_wheel: Path) -> None:
    with zipfile.ZipFile(built_wheel) as archive:
        names = set(archive.namelist())
    assert "agent_meter/assets/index.html" in names
    assert "agent_meter/assets/app.js" in names
    assert "agent_meter/assets/dashboard/dashboard.js" in names
    for schema in PACKAGED_SCHEMA_NAMES:
        assert f"agent_meter/schemas/{schema}" in names


def test_cli_rejects_open_browser_unknown_flag() -> None:
    with pytest.raises(SystemExit):
        service_main(["--live"])


def test_unsafe_bind_cli_message_is_fixed(monkeypatch: pytest.MonkeyPatch) -> None:
    from io import StringIO

    monkeypatch.setenv("AGENT_METER_BIND_HOST", "0.0.0.0")
    captured = StringIO()
    monkeypatch.setattr(sys, "stderr", captured)
    assert service_main([]) == 1
    text = captured.getvalue()
    assert "HTTP bind host must be 127.0.0.1" in text
    _assert_safe_cli_text(text)


def test_checkout_service_starts_offline_from_other_cwd(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "agent_meter.service"],
        cwd=cwd,
        env=_service_env(home, port),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        health = _wait_http(port)
        assert health.status_code == 200
        assert health.json() == {"state": "idle"}
        index = httpx.get(
            f"http://{LOOPBACK}:{port}/",
            headers={"Host": f"{LOOPBACK}:{port}"},
            timeout=1.0,
        )
        assert index.status_code == 200
        assert "Agent Meter" in index.text
        bootstrap = httpx.get(
            f"http://{LOOPBACK}:{port}/bootstrap",
            headers={"Host": f"{LOOPBACK}:{port}"},
            timeout=1.0,
        )
        token = bootstrap.json()["csrf_token"]
        saved = httpx.put(
            f"http://{LOOPBACK}:{port}/settings",
            headers={
                "Host": f"{LOOPBACK}:{port}",
                "Origin": f"http://{LOOPBACK}:{port}",
                "Content-Type": "application/json",
                "X-Agent-Meter-CSRF": token,
            },
            json={"expected_revision": 0, "enabled_providers": []},
            timeout=1.0,
        )
        assert saved.status_code == 200
        assert saved.json()["enabled_providers"] == []
    finally:
        _stop(proc)
        stderr = proc.stderr.read() if proc.stderr is not None else ""
        stdout = proc.stdout.read() if proc.stdout is not None else ""
        _assert_safe_cli_text(stderr)
        assert stdout == ""

    port2 = _free_port()
    restarted = subprocess.Popen(
        [sys.executable, "-m", "agent_meter.service"],
        cwd=cwd,
        env=_service_env(home, port2),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        health = _wait_http(port2)
        assert health.json() == {"state": "idle"}
        settings = httpx.get(
            f"http://{LOOPBACK}:{port2}/settings",
            headers={"Host": f"{LOOPBACK}:{port2}"},
            timeout=1.0,
        )
        assert settings.json()["revision"] == 1
        assert settings.json()["enabled_providers"] == []
    finally:
        _stop(restarted)


def test_wheel_install_starts_without_repo_cwd(built_wheel: Path, tmp_path: Path) -> None:
    target = tmp_path / "install"
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--offline",
            "--no-deps",
            "--target",
            str(target),
            str(built_wheel),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    home = tmp_path / "home"
    home.mkdir()
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    port = _free_port()
    env = _service_env(home, port)
    launcher = (
        "import sys; "
        f"sys.path.insert(0, {str(target)!r}); "
        "import agent_meter, pathlib; "
        f"assert pathlib.Path(agent_meter.__file__).resolve().is_relative_to(pathlib.Path({str(target)!r}).resolve()); "
        "from agent_meter.schema_resources import read_schema_text; "
        "read_schema_text('usage-v0.1.schema.json'); "
        "from agent_meter.service import main; "
        "raise SystemExit(main([]))"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", launcher],
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        health = _wait_http(port)
        assert health.json() == {"state": "idle"}
        asset = httpx.get(
            f"http://{LOOPBACK}:{port}/assets/dashboard/api.js",
            headers={"Host": f"{LOOPBACK}:{port}"},
            timeout=1.0,
        )
        assert asset.status_code == 200
        assert "createApiClient" in asset.text
    finally:
        _stop(proc)
        stderr = proc.stderr.read() if proc.stderr is not None else ""
        _assert_safe_cli_text(stderr)


def test_port_conflict_error_is_fixed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    port = _free_port()
    occupant = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    occupant.bind((LOOPBACK, port))
    occupant.listen(1)
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "agent_meter.service"],
            cwd=tmp_path,
            env=_service_env(home, port),
            capture_output=True,
            text=True,
            timeout=5,
        )
    finally:
        occupant.close()
    assert proc.returncode == 1
    assert PORT_IN_USE_MESSAGE in proc.stderr
    _assert_safe_cli_text(proc.stderr)
    assert proc.stdout == ""


def test_second_instance_error_is_fixed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    port1 = _free_port()
    port2 = _free_port()
    first = subprocess.Popen(
        [sys.executable, "-m", "agent_meter.service"],
        cwd=tmp_path,
        env=_service_env(home, port1),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_http(port1)
        second = subprocess.run(
            [sys.executable, "-m", "agent_meter.service"],
            cwd=tmp_path,
            env=_service_env(home, port2),
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert second.returncode == 1
        assert "Collector service is already running" in second.stderr
        _assert_safe_cli_text(second.stderr)
        assert second.stdout == ""
    finally:
        _stop(first)


def test_damaged_settings_error_is_fixed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    config = home / "Library" / "Application Support" / "Agent Meter"
    config.mkdir(parents=True)
    config.chmod(0o700)
    settings = config / "settings.json"
    settings.write_text("{not-json", encoding="utf-8")
    settings.chmod(0o600)
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "agent_meter.service"],
        cwd=tmp_path,
        env=_service_env(home, port),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        health = _wait_http(port)
        assert health.json()["state"] == "degraded"
        assert health.json()["error"]["code"] == "config_error"
        settings_response = httpx.get(
            f"http://{LOOPBACK}:{port}/settings",
            headers={"Host": f"{LOOPBACK}:{port}"},
            timeout=1.0,
        )
        assert settings_response.status_code == 503
        assert settings_response.json()["error"]["code"] == "config_error"
        _assert_safe_cli_text(settings_response.text)
    finally:
        _stop(proc)
        stderr = proc.stderr.read() if proc.stderr is not None else ""
        assert "Settings could not be read" in stderr
        _assert_safe_cli_text(stderr)
