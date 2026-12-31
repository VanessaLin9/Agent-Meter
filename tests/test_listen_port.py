"""Listen-port resolution, settings persistence, and occupied-port failures.

Clock and providers stay unused. Tests isolate HOME, never bind 8787 or 8797,
and never start or stop a user-owned service.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from agent_meter.http_config import (
    DEFAULT_BIND_HOST,
    DEFAULT_PORT,
    PORT_IN_USE_MESSAGE,
    HttpBindError,
    resolve_http_bind,
)
from agent_meter.macos_lifecycle import allowlisted_service_environ
from agent_meter.paths import resolve_runtime_paths
from agent_meter.settings import SettingsValidationError, parse_settings, parse_settings_write
from agent_meter.settings_store import SettingsConfigError, SettingsStore

LOOPBACK = "127.0.0.1"
CUSTOM_PORT = 19001
ENV_PORT = 19002
REPO_ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((LOOPBACK, 0))
    port = int(sock.getsockname()[1])
    sock.close()
    assert port not in {8787, 8797}
    return port


def _isolate_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AGENT_METER_PORT", raising=False)
    monkeypatch.delenv("AGENT_METER_BIND_HOST", raising=False)


def _settings_path(home: Path) -> Path:
    return home / "Library" / "Application Support" / "Agent Meter" / "settings.json"


def _write_settings(home: Path, payload: dict[str, object]) -> Path:
    path = _settings_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def _store(home: Path) -> SettingsStore:
    return SettingsStore(resolve_runtime_paths(home=home))


def _service_env(home: Path, *, port: int | None = None) -> dict[str, str]:
    env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", ""),
        "AGENT_METER_BIND_HOST": "127.0.0.1",
        "AGENT_METER_MODE": "development",
        "AGENT_METER_LIVE_MODE": "0",
        "PYTHONNOUSERSITE": "1",
    }
    if port is not None:
        env["AGENT_METER_PORT"] = str(port)
    return env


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


def _stop(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def test_default_port_is_8797_without_settings_or_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    _isolate_home(monkeypatch, home)
    bind = resolve_http_bind()
    assert DEFAULT_PORT == 8797
    assert bind.host == DEFAULT_BIND_HOST == "127.0.0.1"
    assert bind.port == 8797
    assert bind.port != 8787


def test_settings_port_is_used_when_env_is_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    _isolate_home(monkeypatch, home)
    _write_settings(
        home,
        {
            "settings_version": 1,
            "revision": 1,
            "enabled_providers": [],
            "http_port": CUSTOM_PORT,
        },
    )
    bind = resolve_http_bind()
    assert bind.port == CUSTOM_PORT


def test_environment_port_overrides_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    _isolate_home(monkeypatch, home)
    _write_settings(
        home,
        {
            "settings_version": 1,
            "revision": 1,
            "enabled_providers": [],
            "http_port": CUSTOM_PORT,
        },
    )
    monkeypatch.setenv("AGENT_METER_PORT", str(ENV_PORT))
    bind = resolve_http_bind()
    assert bind.port == ENV_PORT


def test_empty_environment_port_falls_through_to_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    _isolate_home(monkeypatch, home)
    _write_settings(
        home,
        {
            "settings_version": 1,
            "revision": 1,
            "enabled_providers": [],
            "http_port": CUSTOM_PORT,
        },
    )
    monkeypatch.setenv("AGENT_METER_PORT", "")
    bind = resolve_http_bind()
    assert bind.port == CUSTOM_PORT


def test_legacy_settings_without_http_port_keep_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    _isolate_home(monkeypatch, home)
    _write_settings(
        home,
        {"settings_version": 1, "revision": 3, "enabled_providers": ["codex"]},
    )
    loaded = _store(home).load()
    assert loaded.http_port is None
    assert loaded.enabled_providers == ["codex"]
    bind = resolve_http_bind()
    assert bind.port == DEFAULT_PORT == 8797


@pytest.mark.parametrize("raw", ["0", "65536", "8797.5", "abc", " 8797", "+8797"])
def test_invalid_environment_port_is_rejected(
    raw: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    _isolate_home(monkeypatch, home)
    monkeypatch.setenv("AGENT_METER_PORT", raw)
    with pytest.raises(HttpBindError, match="HTTP bind port is out of range"):
        resolve_http_bind()


def test_damaged_settings_do_not_block_default_bind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    _isolate_home(monkeypatch, home)
    path = _settings_path(home)
    path.parent.mkdir(parents=True)
    os.chmod(path.parent, 0o700)
    path.write_text("{not-json", encoding="utf-8")
    os.chmod(path, 0o600)
    with pytest.raises(SettingsConfigError):
        _store(home).load()
    bind = resolve_http_bind()
    assert bind.port == DEFAULT_PORT


def test_http_port_round_trip_keeps_private_mode(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    store = _store(home)
    saved = store.save(
        parse_settings_write(
            {
                "expected_revision": 0,
                "enabled_providers": ["codex"],
                "http_port": CUSTOM_PORT,
            }
        )
    )
    assert saved.http_port == CUSTOM_PORT
    settings_file = _settings_path(home)
    assert stat.S_IMODE(settings_file.stat().st_mode) == 0o600
    payload = json.loads(settings_file.read_text(encoding="utf-8"))
    assert payload["http_port"] == CUSTOM_PORT
    reloaded = SettingsStore(resolve_runtime_paths(home=home)).load()
    assert reloaded == saved
    assert parse_settings(payload) == saved


def test_provider_only_write_preserves_http_port(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    store = _store(home)
    store.save(
        parse_settings_write(
            {"expected_revision": 0, "enabled_providers": [], "http_port": CUSTOM_PORT}
        )
    )
    saved = store.save(
        parse_settings_write({"expected_revision": 1, "enabled_providers": ["cursor"]})
    )
    assert saved.enabled_providers == ["cursor"]
    assert saved.http_port == CUSTOM_PORT
    assert store.load().http_port == CUSTOM_PORT


def test_null_http_port_clears_persisted_override(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    store = _store(home)
    store.save(
        parse_settings_write(
            {"expected_revision": 0, "enabled_providers": [], "http_port": CUSTOM_PORT}
        )
    )
    saved = store.save(
        parse_settings_write({"expected_revision": 1, "enabled_providers": [], "http_port": None})
    )
    assert saved.http_port is None
    payload = json.loads(_settings_path(home).read_text(encoding="utf-8"))
    assert "http_port" not in payload


@pytest.mark.parametrize("value", [0, 65536, -1, 8797.5, "9001", True])
def test_invalid_http_port_write_is_rejected(value: object) -> None:
    with pytest.raises(SettingsValidationError):
        parse_settings_write({"expected_revision": 0, "enabled_providers": [], "http_port": value})


def test_macos_child_env_uses_resolved_port_not_default() -> None:
    env = allowlisted_service_environ(port=CUSTOM_PORT, source={"HOME": "/tmp/am-home"})
    assert env["AGENT_METER_PORT"] == str(CUSTOM_PORT)
    assert env["AGENT_METER_PORT"] != "8797"
    assert env["AGENT_METER_PORT"] != "8787"


def test_service_listens_on_settings_port_and_survives_restart(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    port = _free_port()
    _write_settings(
        home,
        {
            "settings_version": 1,
            "revision": 1,
            "enabled_providers": [],
            "http_port": port,
        },
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "agent_meter.service"],
        cwd=tmp_path,
        env=_service_env(home),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        health = _wait_http(port)
        assert health.status_code == 200
        settings = httpx.get(
            f"http://{LOOPBACK}:{port}/settings",
            headers={"Host": f"{LOOPBACK}:{port}"},
            timeout=1.0,
        )
        assert settings.json()["http_port"] == port
    finally:
        _stop(proc)

    restarted = subprocess.Popen(
        [sys.executable, "-m", "agent_meter.service"],
        cwd=tmp_path,
        env=_service_env(home),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        health = _wait_http(port)
        assert health.status_code == 200
        settings = httpx.get(
            f"http://{LOOPBACK}:{port}/settings",
            headers={"Host": f"{LOOPBACK}:{port}"},
            timeout=1.0,
        )
        assert settings.json()["http_port"] == port
    finally:
        _stop(restarted)


def test_environment_port_wins_over_settings_when_service_starts(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    settings_port = _free_port()
    env_port = _free_port()
    while env_port == settings_port:
        env_port = _free_port()
    _write_settings(
        home,
        {
            "settings_version": 1,
            "revision": 1,
            "enabled_providers": [],
            "http_port": settings_port,
        },
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "agent_meter.service"],
        cwd=tmp_path,
        env=_service_env(home, port=env_port),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        health = _wait_http(env_port)
        assert health.status_code == 200
        with pytest.raises(AssertionError):
            _wait_http(settings_port, timeout=0.4)
    finally:
        _stop(proc)


def test_occupied_settings_port_keeps_fixed_error_and_does_not_switch(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    port = _free_port()
    other = _free_port()
    while other == port:
        other = _free_port()
    _write_settings(
        home,
        {
            "settings_version": 1,
            "revision": 1,
            "enabled_providers": [],
            "http_port": port,
        },
    )
    occupant = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    occupant.bind((LOOPBACK, port))
    occupant.listen(1)
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "agent_meter.service"],
            cwd=tmp_path,
            env=_service_env(home),
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert completed.returncode == 1
        assert PORT_IN_USE_MESSAGE in completed.stderr
        assert completed.stdout == ""
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind((LOOPBACK, other))
        finally:
            probe.close()
    finally:
        occupant.close()


def test_macos_app_and_launcher_do_not_hardcode_legacy_port() -> None:
    macos_app = (REPO_ROOT / "src" / "agent_meter" / "macos_app.py").read_text(encoding="utf-8")
    lifecycle = (REPO_ROOT / "src" / "agent_meter" / "macos_lifecycle.py").read_text(
        encoding="utf-8"
    )
    launcher = (REPO_ROOT / "scripts" / "build-macos-app.sh").read_text(encoding="utf-8")
    for text in (macos_app, lifecycle, launcher):
        assert "8787" not in text
        assert "8797" not in text
    assert "resolve_http_bind" in macos_app
