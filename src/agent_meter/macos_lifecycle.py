"""macOS window-app lifecycle: reuse or start the loopback Collector.

Responsibility: keep a single GUI instance, identify an existing Agent Meter
on 127.0.0.1, start a child service only when the port is free, and stop
only the process group this app started. Non-goals: pywebview UI, provider
collection, LAN bind, JS bridge, or treating loopback as authentication.

Inputs: listen port, injectable port/HTTP/process/lock/clock boundaries.
Outputs: a dashboard URL plus an optional owned child. Units: timeouts are
seconds; port is a TCP port number.

Contract: `docs/contracts/macos-app.md` and `docs/contracts/http-api.md`.
Retry of provider collection stays in CollectorService. This module only
waits for the local HTTP identity check.
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Protocol

from agent_meter.http_config import DEFAULT_BIND_HOST, DEFAULT_PORT, PORT_ENV
from agent_meter.paths import resolve_runtime_paths
from agent_meter.private_files import (
    PrivateFileError,
    is_absent,
    prepare_private_dir,
    reject_unsafe_dir,
)
from agent_meter.service_models import ServiceValidationError, parse_health_document

# CONTRACT: the window always loads the existing loopback dashboard.
LOOPBACK_HOST = DEFAULT_BIND_HOST
DASHBOARD_TITLE_MARKER = "<title>Agent Meter</title>"
APP_LOCK_FILE_NAME = "macos-app.lock"
LOCK_FILE_MODE = 0o600
READY_TIMEOUT_SECONDS = 10.0
READY_POLL_SECONDS = 0.1
HTTP_TIMEOUT_SECONDS = 1.0
TERM_TIMEOUT_SECONDS = 5.0
KILL_TIMEOUT_SECONDS = 1.0

# CONTRACT: startup failures use these fixed strings. They must not include
# errno text, filesystem paths, or credential material.
APP_ALREADY_RUNNING_MESSAGE = "Agent Meter app is already running"
FOREIGN_PORT_MESSAGE = "HTTP port is already in use by another service"
SERVICE_NOT_READY_MESSAGE = "Agent Meter service did not become ready"
SERVICE_START_FAILED_MESSAGE = "Agent Meter service could not be started"
LOCK_FAILED_MESSAGE = "Agent Meter app could not lock the runtime directory"

# SECURITY: 不得整份繼承 parent env。Provider token 就算 GUI process 有，
# 也進不了 service child。
_ALLOWED_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "TZ",
        "TMPDIR",
        "TMP",
        "TEMP",
        "CODEX_HOME",
        "AGENT_METER_MODE",
        "AGENT_METER_LIVE_MODE",
        "AGENT_METER_CONFIG_DIR",
    }
)

FetchFn = Callable[[str, int, str, float], "LoopbackResponse | None"]
PortOpenFn = Callable[[str, int], bool]
StartFn = Callable[[], "ServiceProcess"]
StopFn = Callable[["OwnedService"], None]


class ServiceProcess(Protocol):
    pid: int

    def poll(self) -> int | None: ...

    def wait(self, timeout: float | None = None) -> int: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...


class SupportsAppLock(Protocol):
    def acquire(self) -> None: ...

    def release(self) -> None: ...


class Clock(Protocol):
    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class MacLifecycleError(Exception):
    """Sanitized lifecycle failure. Message never includes local paths."""


class AppAlreadyRunningError(MacLifecycleError):
    def __init__(self) -> None:
        super().__init__(APP_ALREADY_RUNNING_MESSAGE)


class AppLockError(MacLifecycleError):
    def __init__(self) -> None:
        super().__init__(LOCK_FAILED_MESSAGE)


@dataclass(frozen=True)
class LoopbackResponse:
    status: int
    body: bytes


@dataclass
class OwnedService:
    proc: ServiceProcess


@dataclass
class DashboardSession:
    """Prepared loopback dashboard. owned is None when reusing a live service."""

    url: str
    owned: OwnedService | None
    lock: SupportsAppLock
    stop_service: StopFn

    def close(self) -> None:
        # FALLBACK: 只停止這次由 app 啟動的服務。沿用中的既有 Collector 繼續跑。
        try:
            if self.owned is not None:
                self.stop_service(self.owned)
                self.owned = None
        finally:
            self.lock.release()


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class FakeClock:
    """Deterministic clock for offline lifecycle tests."""

    def __init__(self) -> None:
        self._mono = 0.0

    def monotonic(self) -> float:
        return self._mono

    def sleep(self, seconds: float) -> None:
        self._mono += seconds


class AppInstanceLock:
    """Exclusive flock so only one macOS window app runs per runtime directory."""

    def __init__(self, lock_path: Path, config_dir: Path) -> None:
        self._lock_path = lock_path
        self._config_dir = config_dir
        self._fd: int | None = None

    def acquire(self) -> None:
        if self._fd is not None:
            return
        try:
            self._prepare_lock_dir()
            if self._lock_path.is_symlink():
                raise PrivateFileError()
            flags = os.O_CREAT | os.O_RDWR
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(self._lock_path, flags, LOCK_FILE_MODE)
        except (PrivateFileError, OSError):
            raise AppLockError() from None
        try:
            info = os.fstat(fd)
            # SECURITY: hard link 的 fchmod／flock 會改到目錄外的 inode。
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError()
            os.fchmod(fd, LOCK_FILE_MODE)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = os.fstat(fd)
            path_info = os.lstat(self._lock_path)
            if (
                not stat.S_ISREG(locked.st_mode)
                or locked.st_nlink != 1
                or locked.st_ino != path_info.st_ino
                or locked.st_dev != path_info.st_dev
            ):
                raise OSError()
        except BlockingIOError:
            os.close(fd)
            raise AppAlreadyRunningError() from None
        except OSError:
            os.close(fd)
            raise AppLockError() from None
        self._fd = fd

    def _prepare_lock_dir(self) -> None:
        # SECURITY: 既有過寬 config_dir 不得 chmod 成 0700 來通過檢查。
        if is_absent(self._config_dir):
            prepare_private_dir(self._config_dir)
            return
        reject_unsafe_dir(self._config_dir, require_private_mode=True)

    def release(self) -> None:
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def dashboard_url(port: int = DEFAULT_PORT) -> str:
    # SECURITY: the GUI loads only the loopback dashboard. Host is never a
    # LAN name or wildcard address.
    return f"http://{LOOPBACK_HOST}:{port}/"


def default_app_lock() -> AppInstanceLock:
    paths = resolve_runtime_paths()
    return AppInstanceLock(paths.config_dir / APP_LOCK_FILE_NAME, paths.config_dir)


def health_body_is_agent_meter(status: int, body: bytes) -> bool:
    if status != 200:
        return False
    try:
        payload = json.loads(body.decode("utf-8"))
        parse_health_document(payload)
    except (UnicodeDecodeError, json.JSONDecodeError, ServiceValidationError, ValueError):
        return False
    return True


def html_body_is_agent_meter(status: int, body: bytes) -> bool:
    if status != 200:
        return False
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return DASHBOARD_TITLE_MARKER in text


# CONTRACT: 沿用既有服務前必須同時通過 health schema 與 Dashboard title。
# 只看到 port 開著不夠，避免把別的本機服務當成 Agent Meter。
_IDENTITY_CHECKS: tuple[tuple[str, Callable[[int, bytes], bool]], ...] = (
    ("/health", health_body_is_agent_meter),
    ("/", html_body_is_agent_meter),
)


def identify_agent_meter(
    host: str,
    port: int,
    *,
    fetch: FetchFn,
    timeout: float = HTTP_TIMEOUT_SECONDS,
) -> bool:
    if host != LOOPBACK_HOST:
        return False
    for path, checker in _IDENTITY_CHECKS:
        response = fetch(host, port, path, timeout)
        if response is None or not checker(response.status, response.body):
            return False
    return True


def port_is_open(host: str, port: int, *, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def fetch_loopback(host: str, port: int, path: str, timeout: float) -> LoopbackResponse | None:
    if host != LOOPBACK_HOST:
        return None
    connection = HTTPConnection(host, port, timeout=timeout)
    try:
        # SECURITY: loopback API rejects missing or non-allowlisted Host.
        connection.request("GET", path, headers={"Host": f"{host}:{port}"})
        response = connection.getresponse()
        body = response.read(65_536)
        return LoopbackResponse(status=int(response.status), body=body)
    except (OSError, HTTPException, TimeoutError):
        return None
    finally:
        connection.close()


def allowlisted_service_environ(
    *,
    port: int,
    source: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Copy only allowlisted keys, then pin loopback bind settings."""

    parent = source if source is not None else os.environ
    env = {key: parent[key] for key in _ALLOWED_ENV_KEYS if key in parent and parent[key] != ""}
    env["AGENT_METER_BIND_HOST"] = LOOPBACK_HOST
    env[PORT_ENV] = str(port)
    env.setdefault("AGENT_METER_MODE", "development")
    env.setdefault("AGENT_METER_LIVE_MODE", "0")
    return env


def start_service_process(*, port: int) -> subprocess.Popen[bytes]:
    env = allowlisted_service_environ(port=port)
    try:
        return subprocess.Popen(
            [sys.executable, "-m", "agent_meter.service"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
    except OSError:
        raise MacLifecycleError(SERVICE_START_FAILED_MESSAGE) from None


def stop_owned_service(
    owned: OwnedService,
    *,
    term_timeout_seconds: float = TERM_TIMEOUT_SECONDS,
) -> None:
    """Stop the service process group this app started. Bounded, then SIGKILL."""

    proc = owned.proc
    if proc.poll() is not None:
        return
    _signal_group_or_proc(proc, signal.SIGTERM)
    try:
        proc.wait(timeout=term_timeout_seconds)
        return
    except subprocess.TimeoutExpired:
        pass
    # FALLBACK: SIGTERM 不夠時再 SIGKILL，避免 app 結束後留下服務子程序。
    _signal_group_or_proc(proc, signal.SIGKILL)
    try:
        proc.wait(timeout=KILL_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return


def _signal_group_or_proc(proc: ServiceProcess, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
        return
    except OSError:
        pass
    try:
        if sig == signal.SIGKILL:
            proc.kill()
        else:
            proc.terminate()
    except OSError:
        return


def prepare_dashboard_session(
    *,
    port: int = DEFAULT_PORT,
    host: str = LOOPBACK_HOST,
    lock: SupportsAppLock | None = None,
    port_is_open: PortOpenFn = port_is_open,
    fetch: FetchFn = fetch_loopback,
    start_service: StartFn | None = None,
    stop_service: StopFn = stop_owned_service,
    clock: Clock | None = None,
    ready_timeout_seconds: float = READY_TIMEOUT_SECONDS,
) -> DashboardSession:
    """Reuse a verified Agent Meter, or start one child service for this app."""

    if host != LOOPBACK_HOST:
        raise MacLifecycleError("HTTP bind host must be 127.0.0.1")
    resolved_lock = lock if lock is not None else default_app_lock()
    resolved_clock = clock if clock is not None else SystemClock()
    resolved_lock.acquire()
    owned: OwnedService | None = None
    try:
        if port_is_open(host, port):
            if identify_agent_meter(host, port, fetch=fetch):
                return DashboardSession(
                    url=dashboard_url(port),
                    owned=None,
                    lock=resolved_lock,
                    stop_service=stop_service,
                )
            raise MacLifecycleError(FOREIGN_PORT_MESSAGE)
        starter = start_service if start_service is not None else _start_default(port)
        try:
            proc = starter()
        except MacLifecycleError:
            raise
        except OSError:
            raise MacLifecycleError(SERVICE_START_FAILED_MESSAGE) from None
        owned = OwnedService(proc=proc)
        _wait_until_ready(
            host=host,
            port=port,
            proc=proc,
            fetch=fetch,
            clock=resolved_clock,
            timeout_seconds=ready_timeout_seconds,
        )
        return DashboardSession(
            url=dashboard_url(port),
            owned=owned,
            lock=resolved_lock,
            stop_service=stop_service,
        )
    except Exception:
        if owned is not None:
            stop_service(owned)
        resolved_lock.release()
        raise


def _start_default(port: int) -> StartFn:
    def _start() -> subprocess.Popen[bytes]:
        return start_service_process(port=port)

    return _start


def _wait_until_ready(
    *,
    host: str,
    port: int,
    proc: ServiceProcess,
    fetch: FetchFn,
    clock: Clock,
    timeout_seconds: float,
) -> None:
    deadline = clock.monotonic() + timeout_seconds
    while clock.monotonic() < deadline:
        if proc.poll() is not None:
            # FALLBACK: child 已退出時，若 port 上已是 Agent Meter，交給呼叫端
            # 視為啟動失敗並清掉 owned child；不把外國服務當成成功。
            raise MacLifecycleError(SERVICE_NOT_READY_MESSAGE)
        if identify_agent_meter(host, port, fetch=fetch):
            return
        clock.sleep(READY_POLL_SECONDS)
    raise MacLifecycleError(SERVICE_NOT_READY_MESSAGE)
