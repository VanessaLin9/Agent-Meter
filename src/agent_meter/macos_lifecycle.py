"""macOS window-app lifecycle: reuse or start the loopback Collector.

Responsibility: keep a single GUI instance, identify an existing Agent Meter
on 127.0.0.1, start a child service only when the port is free, and stop
only the process this app started. The owned child is launched with
`--parent-stdin` and a stdin pipe so parent exit still stops it if Cocoa
skips Python cleanup. Non-goals: pywebview UI, provider collection, LAN
bind, JS bridge, or treating loopback as authentication.

Inputs: listen port, injectable port/HTTP/process/lock boundaries.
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
from typing import Any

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

# FALLBACK: Finder launches with a short PATH. Keep original order, then append
# these dirs so ~/.local/bin/codex and Homebrew CLIs stay findable.
_FINDER_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
_HOMEBREW_BIN_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")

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
        "AGENT_METER_CONFIG_DIR",
    }
)


class MacLifecycleError(Exception):
    """Sanitized lifecycle failure. Message never includes local paths."""


@dataclass(frozen=True)
class LoopbackResponse:
    status: int
    body: bytes


@dataclass
class DashboardSession:
    """Prepared loopback dashboard. owned is None when reusing a live service."""

    url: str
    owned: Any | None
    lock: Any
    stop_service: Callable[[Any], None]

    def close(self) -> None:
        # FALLBACK: 只停止這次由 app 啟動的服務。沿用中的既有 Collector 繼續跑。
        try:
            if self.owned is not None:
                self.stop_service(self.owned)
                self.owned = None
        finally:
            self.lock.release()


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
            raise MacLifecycleError(LOCK_FAILED_MESSAGE) from None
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
            raise MacLifecycleError(APP_ALREADY_RUNNING_MESSAGE) from None
        except OSError:
            os.close(fd)
            raise MacLifecycleError(LOCK_FAILED_MESSAGE) from None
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


def identify_agent_meter(
    host: str,
    port: int,
    *,
    fetch: Callable[[str, int, str, float], LoopbackResponse | None],
    timeout: float = HTTP_TIMEOUT_SECONDS,
) -> bool:
    # CONTRACT: 沿用既有服務前必須同時通過 health schema 與 Dashboard title。
    if host != LOOPBACK_HOST:
        return False
    for path, checker in (
        ("/health", health_body_is_agent_meter),
        ("/", html_body_is_agent_meter),
    ):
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
    home = env.get("HOME") or str(Path.home())
    env["HOME"] = home
    env["PATH"] = _service_path(env.get("PATH", ""), home)
    env["AGENT_METER_BIND_HOST"] = LOOPBACK_HOST
    # CONTRACT: pin the already-resolved listen port. Callers must pass the
    # same env > settings > default value used for reuse checks. Passing the
    # default here would override a persisted advanced-settings port.
    env[PORT_ENV] = str(port)
    return env


def _service_path(existing: str, home: str) -> str:
    # CONTRACT: keep the caller PATH order, then add missing user install dirs.
    extras = (str(Path(home) / ".local" / "bin"), *_HOMEBREW_BIN_DIRS)
    base = existing if existing else _FINDER_PATH
    parts: list[str] = []
    seen: set[str] = set()
    for part in (*base.split(":"), *extras):
        if part and part not in seen:
            seen.add(part)
            parts.append(part)
    return ":".join(parts)


def start_service_process(*, port: int) -> subprocess.Popen[bytes]:
    env = allowlisted_service_environ(port=port)
    try:
        # CONTRACT: --parent-stdin plus an open pipe. Parent exit closes the
        # pipe even if Cocoa skips Python finally/atexit. Standalone starts
        # omit the flag and do not watch stdin.
        return subprocess.Popen(
            [sys.executable, "-m", "agent_meter.service", "--parent-stdin"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
    except OSError:
        raise MacLifecycleError(SERVICE_START_FAILED_MESSAGE) from None


def stop_owned_service(
    proc: Any,
    *,
    term_timeout_seconds: float = TERM_TIMEOUT_SECONDS,
) -> None:
    """Ask the owned child to exit once, then SIGKILL if it stays up."""

    # CONTRACT: close the parent-stdin pipe as the single graceful stop.
    # A second SIGTERM during service.stop() could abort provider cleanup.
    _close_proc_stdin(proc)
    if proc.poll() is not None:
        return
    try:
        proc.wait(timeout=term_timeout_seconds)
        return
    except subprocess.TimeoutExpired:
        pass
    # FALLBACK: pipe EOF 不夠時再 SIGKILL，避免 app 結束後留下服務子程序。
    _kill_owned_process(proc)
    try:
        proc.wait(timeout=KILL_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return


def _close_proc_stdin(proc: Any) -> None:
    stdin = getattr(proc, "stdin", None)
    close = getattr(stdin, "close", None)
    if close is None:
        return
    try:
        close()
    except OSError:
        return


def _kill_owned_process(proc: Any) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
        return
    except OSError:
        pass
    try:
        proc.kill()
    except OSError:
        return


def prepare_dashboard_session(
    *,
    port: int = DEFAULT_PORT,
    host: str = LOOPBACK_HOST,
    lock: Any | None = None,
    port_is_open: Callable[[str, int], bool] = port_is_open,
    fetch: Callable[[str, int, str, float], LoopbackResponse | None] = fetch_loopback,
    start_service: Callable[[], Any] | None = None,
    stop_service: Callable[[Any], None] = stop_owned_service,
    ready_timeout_seconds: float = READY_TIMEOUT_SECONDS,
) -> DashboardSession:
    """Reuse a verified Agent Meter, or start one child service for this app."""

    if host != LOOPBACK_HOST:
        raise MacLifecycleError("HTTP bind host must be 127.0.0.1")
    resolved_lock = lock if lock is not None else default_app_lock()
    resolved_lock.acquire()
    owned: Any | None = None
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
        try:
            if start_service is None:
                owned = start_service_process(port=port)
            else:
                owned = start_service()
        except MacLifecycleError:
            raise
        except OSError:
            raise MacLifecycleError(SERVICE_START_FAILED_MESSAGE) from None
        _wait_until_ready(
            host=host,
            port=port,
            proc=owned,
            fetch=fetch,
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


def _wait_until_ready(
    *,
    host: str,
    port: int,
    proc: Any,
    fetch: Callable[[str, int, str, float], LoopbackResponse | None],
    timeout_seconds: float,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            # FALLBACK: child 已退出時視為啟動失敗並清掉 owned child。
            raise MacLifecycleError(SERVICE_NOT_READY_MESSAGE)
        if identify_agent_meter(host, port, fetch=fetch):
            return
        time.sleep(READY_POLL_SECONDS)
    raise MacLifecycleError(SERVICE_NOT_READY_MESSAGE)
