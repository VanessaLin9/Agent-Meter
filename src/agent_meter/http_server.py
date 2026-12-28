"""uvicorn runner that refuses non-loopback bind and extra workers（B2-04）.

Responsibility: start one uvicorn worker on a validated HttpBind, and map
listen failures to fixed messages. Non-goals: Collector scheduling, CSRF
issuance, opening a browser, or reading credentials.

Inputs: a FastAPI app plus optional host/port/workers/reload. Outputs:
blocks until shutdown. Contract: `docs/contracts/http-api.md`.
"""

from __future__ import annotations

import socket
from typing import Any

import uvicorn

from agent_meter.http_config import (
    LISTEN_FAILED_MESSAGE,
    PORT_IN_USE_MESSAGE,
    HttpBind,
    HttpBindError,
    resolve_http_bind,
)


def serve_loopback(
    app: Any,
    *,
    host: str | None = None,
    port: int | None = None,
    workers: int = 1,
    reload: bool = False,
) -> HttpBind:
    """Validate bind policy, then run a single uvicorn worker.

    SECURITY: refuse before listen. Reload and extra workers would start
    duplicate Collectors. Port conflicts must not leak OSError text.
    """

    bind = resolve_http_bind(host=host, port=port, workers=workers, reload=reload)
    _ensure_port_available(bind.host, bind.port)
    try:
        uvicorn.run(
            app,
            host=bind.host,
            port=bind.port,
            workers=bind.workers,
            reload=False,
            access_log=False,
            log_level="warning",
        )
    except SystemExit as exc:
        # FALLBACK: uvicorn maps bind failure to SystemExit after printing
        # errno text. Replace that with a fixed, path-free message.
        code = exc.code
        if code in (0, None):
            return bind
        raise HttpBindError(LISTEN_FAILED_MESSAGE) from None
    except OSError:
        raise HttpBindError(LISTEN_FAILED_MESSAGE) from None
    return bind


def _ensure_port_available(host: str, port: int) -> None:
    """Refuse a busy loopback port before uvicorn prints errno diagnostics."""

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # Match a typical server bind so TIME_WAIT after restart is not a
        # false "already in use" while a live listener still fails the probe.
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((host, port))
    except OSError:
        raise HttpBindError(PORT_IN_USE_MESSAGE) from None
    finally:
        probe.close()
