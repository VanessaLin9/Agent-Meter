"""Desktop Collector HTTP entrypoint. Bind is loopback-only（B2-04）.

Responsibility: construct CollectorService, validate listen settings, serve
the FastAPI app until shutdown, and optionally open the local dashboard.
Non-goals: LAN bind, multi-worker, reload, login items, auto-start,
credential reads, or writing settings from the CLI through HTTP.

Inputs: optional `--open-browser`, plus non-sensitive AGENT_METER_BIND_HOST
/ AGENT_METER_PORT. Outputs: process exit after bounded shutdown. Live
collection only happens for providers already enabled in persisted settings.
Default enablement is empty, so a fresh start performs zero provider I/O.
"""

from __future__ import annotations

import argparse
import socket
import sys
import time
import webbrowser
from collections.abc import Callable, Sequence
from threading import Thread

from agent_meter.collector_service import CollectorService
from agent_meter.http_api import create_app
from agent_meter.http_config import HttpBindError, resolve_http_bind
from agent_meter.http_server import serve_loopback
from agent_meter.instance_lock import ServiceAlreadyRunningError, ServiceLockError
from agent_meter.paths import resolve_runtime_paths

# CONTRACT: the documented desktop start command is this module. README and
# examples must use the same invocation（B2-07）.
SERVICE_MODULE = "agent_meter.service"
BROWSER_OPEN_TIMEOUT_SECONDS = 10.0
BROWSER_OPEN_FAILED_MESSAGE = "could not open a browser"
LISTEN_PREFIX = "agent_meter.service:"


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        bind = resolve_http_bind()
    except HttpBindError as exc:
        sys.stderr.write(f"{LISTEN_PREFIX} {exc}\n")
        return 1
    service = CollectorService(resolve_runtime_paths(), stderr=sys.stderr)
    try:
        # CONTRACT: take the instance lock before listen so a second process
        # exits with a fixed message and never prints a lifespan traceback.
        service.start()
    except (ServiceAlreadyRunningError, ServiceLockError) as exc:
        sys.stderr.write(f"{LISTEN_PREFIX} {exc}\n")
        return 1
    app = create_app(service=service, port=bind.port, manage_lifecycle=False)
    if args.open_browser:
        _start_browser_opener(bind.host, bind.port)
    try:
        serve_loopback(app, host=bind.host, port=bind.port, workers=bind.workers, reload=False)
    except HttpBindError as exc:
        sys.stderr.write(f"{LISTEN_PREFIX} {exc}\n")
        return 1
    finally:
        service.stop()
    return 0


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=f"python -m {SERVICE_MODULE}",
        description="Start the local Agent Meter desktop service on loopback.",
    )
    parser.add_argument(
        "--open-browser",
        action="store_true",
        help="Open the same-origin dashboard after the loopback port is listening.",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def _start_browser_opener(
    host: str,
    port: int,
    *,
    opener: Callable[[str], object] | None = None,
) -> None:
    """Open the dashboard after listen succeeds. Failure must not stop the service."""

    url = f"http://{host}:{port}/"
    open_url = opener if opener is not None else webbrowser.open

    def _run() -> None:
        deadline = time.monotonic() + BROWSER_OPEN_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            try:
                with socket.create_connection((host, port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            sys.stderr.write(f"{LISTEN_PREFIX} {BROWSER_OPEN_FAILED_MESSAGE}\n")
            return
        try:
            open_url(url)
        except Exception:
            # SECURITY: browser helper errors may contain local paths.
            sys.stderr.write(f"{LISTEN_PREFIX} {BROWSER_OPEN_FAILED_MESSAGE}\n")

    Thread(target=_run, name="agent-meter-open-browser", daemon=True).start()


if __name__ == "__main__":
    raise SystemExit(main())
