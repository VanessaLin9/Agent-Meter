"""Loopback bind policy for the desktop HTTP API（B2-04）.

Responsibility: resolve and validate the listen host, port, worker count,
and reload flag. Non-goals: opening sockets, CORS, CSRF, or reading
provider credentials.

Inputs: optional host/port overrides plus non-sensitive environment
defaults and the persisted advanced-settings port. Outputs: an immutable
HttpBind, or HttpBindError. Units: port is a TCP port number; workers is a
process count.

Contract: `docs/contracts/http-api.md`. The HTTP server owns uvicorn;
this module never binds.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from agent_meter.paths import RuntimePaths, resolve_runtime_paths
from agent_meter.settings_store import SettingsConfigError, SettingsStore

# CONTRACT: desktop API listen address is fixed loopback. Port may change;
# host may not. `.env.example` documents the non-sensitive default port.
DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 8797
DEFAULT_WORKERS = 1
BIND_HOST_ENV = "AGENT_METER_BIND_HOST"
PORT_ENV = "AGENT_METER_PORT"


# CONTRACT: startup failures use these fixed strings. They must not include
# errno text, filesystem paths, or credential material（B2-07）.
PORT_IN_USE_MESSAGE = "HTTP port is already in use"
LISTEN_FAILED_MESSAGE = "HTTP server could not listen"


class HttpBindError(ValueError):
    """Rejected listen configuration. Message never includes secrets."""

    def __init__(self, message: str = "HTTP bind configuration is not allowed") -> None:
        super().__init__(message)


@dataclass(frozen=True)
class HttpBind:
    """Validated loopback listen settings. workers is always 1; reload is off."""

    host: str
    port: int
    workers: int
    reload: bool


def resolve_http_bind(
    *,
    host: str | None = None,
    port: int | None = None,
    workers: int = DEFAULT_WORKERS,
    reload: bool = False,
    paths: RuntimePaths | None = None,
) -> HttpBind:
    """Return a loopback bind, or refuse LAN, wildcard, reload, and multi-worker."""

    # SECURITY: 0.0.0.0 / LAN / hostname aliases are rejected even on a
    # trusted machine. Loopback bind is exposure reduction, not authentication.
    resolved_host = host if host is not None else os.environ.get(BIND_HOST_ENV, DEFAULT_BIND_HOST)
    if resolved_host != DEFAULT_BIND_HOST:
        raise HttpBindError("HTTP bind host must be 127.0.0.1")
    resolved_port = port if port is not None else _listen_port(paths)
    if resolved_port < 1 or resolved_port > 65535:
        raise HttpBindError("HTTP bind port is out of range")
    if workers != DEFAULT_WORKERS:
        # SECURITY: extra workers would each start a Collector and contend
        # for the instance lock, or worse, duplicate live collection.
        raise HttpBindError("HTTP server must use a single worker")
    if reload:
        raise HttpBindError("HTTP server reload is not allowed")
    return HttpBind(host=resolved_host, port=resolved_port, workers=workers, reload=False)


def _listen_port(paths: RuntimePaths | None) -> int:
    # CONTRACT: AGENT_METER_PORT > persisted http_port > DEFAULT_PORT 8797.
    env_port = _port_from_env()
    if env_port is not None:
        return env_port
    settings_port = _port_from_settings(paths)
    if settings_port is not None:
        return settings_port
    return DEFAULT_PORT


def _port_from_env() -> int | None:
    raw = os.environ.get(PORT_ENV)
    if raw is None or raw == "":
        return None
    if not raw.isdigit():
        raise HttpBindError("HTTP bind port is out of range")
    value = int(raw, 10)
    if value < 1 or value > 65535:
        raise HttpBindError("HTTP bind port is out of range")
    return value


def _port_from_settings(paths: RuntimePaths | None) -> int | None:
    resolved = paths if paths is not None else resolve_runtime_paths()
    try:
        settings = SettingsStore(resolved).load()
    except SettingsConfigError:
        # FALLBACK: damaged settings still start the process in degraded
        # mode. Ignore any unreadable persisted port and keep the default
        # unless AGENT_METER_PORT already selected a value.
        return None
    return settings.http_port
