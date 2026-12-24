"""uvicorn runner that refuses non-loopback bind and extra workers（B2-04）.

Responsibility: start one uvicorn worker on a validated HttpBind.
Non-goals: Collector scheduling, CSRF issuance, or reading credentials.

Inputs: a FastAPI app plus optional host/port/workers/reload. Outputs:
blocks until shutdown. Contract: `docs/contracts/http-api.md`.
"""

from __future__ import annotations

from typing import Any

import uvicorn

from agent_meter.http_config import HttpBind, resolve_http_bind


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
    duplicate Collectors.
    """

    bind = resolve_http_bind(host=host, port=port, workers=workers, reload=reload)
    uvicorn.run(
        app,
        host=bind.host,
        port=bind.port,
        workers=bind.workers,
        reload=False,
        access_log=False,
        log_level="warning",
    )
    return bind
