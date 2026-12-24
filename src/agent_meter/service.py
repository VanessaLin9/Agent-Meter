"""Desktop Collector HTTP entrypoint. Bind is loopback-only（B2-04）.

Responsibility: construct CollectorService, validate listen settings, and
serve the FastAPI app until shutdown. Non-goals: LAN bind, multi-worker,
reload, login items, or writing settings from the CLI through HTTP.

Inputs: optional non-sensitive AGENT_METER_BIND_HOST / AGENT_METER_PORT.
Outputs: process exit after bounded shutdown. Live collection only happens
for providers already enabled in the persisted settings file.
"""

from __future__ import annotations

import sys

from agent_meter.collector_service import CollectorService
from agent_meter.http_api import create_app
from agent_meter.http_config import HttpBindError, resolve_http_bind
from agent_meter.http_server import serve_loopback
from agent_meter.instance_lock import ServiceAlreadyRunningError, ServiceLockError
from agent_meter.paths import resolve_runtime_paths


def main() -> int:
    try:
        bind = resolve_http_bind()
    except HttpBindError as exc:
        sys.stderr.write(f"agent_meter.service: {exc}\n")
        return 1
    service = CollectorService(resolve_runtime_paths(), stderr=sys.stderr)
    app = create_app(service=service, port=bind.port)
    try:
        serve_loopback(app, host=bind.host, port=bind.port, workers=bind.workers, reload=False)
    except (ServiceAlreadyRunningError, ServiceLockError) as exc:
        sys.stderr.write(f"agent_meter.service: {exc}\n")
        return 1
    except HttpBindError as exc:
        sys.stderr.write(f"agent_meter.service: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
