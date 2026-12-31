"""Desktop Collector HTTP entrypoint. Bind is loopback-only（B2-04）.

Responsibility: construct CollectorService, validate listen settings, serve
the FastAPI app until shutdown, and optionally open the local dashboard.
Non-goals: LAN bind, multi-worker, reload, login items, auto-start,
credential reads, or writing settings from the CLI through HTTP.

Inputs: optional `--open-browser` and `--parent-stdin`, plus non-sensitive
AGENT_METER_BIND_HOST / AGENT_METER_PORT and persisted settings http_port.
`--parent-stdin` is only for the macOS app child: EOF on stdin requests the
same bounded shutdown as SIGTERM.
Outputs: process exit after bounded shutdown. Live collection only happens
for providers already enabled in persisted settings. Default enablement is
empty, so a fresh start performs zero provider I/O.
"""

from __future__ import annotations

import argparse
import os
import signal
import socket
import sys
import time
import webbrowser
from collections.abc import Callable, Sequence
from threading import Thread
from types import FrameType

from agent_meter.collector_service import CollectorService
from agent_meter.http_api import create_app
from agent_meter.http_config import HttpBindError, resolve_http_bind
from agent_meter.http_server import serve_loopback
from agent_meter.instance_lock import ServiceAlreadyRunningError, ServiceLockError
from agent_meter.paths import resolve_runtime_paths

# CONTRACT: the documented desktop start command is this module. README and
# examples must use the same invocation（B2-07）. `--parent-stdin` is not part
# of that standalone command.
SERVICE_MODULE = "agent_meter.service"
BROWSER_OPEN_TIMEOUT_SECONDS = 10.0
BROWSER_OPEN_FAILED_MESSAGE = "could not open a browser"
LISTEN_PREFIX = "agent_meter.service:"
PARENT_STDIN_READ_BYTES = 4096
PARENT_STDIN_FLAG = "--parent-stdin"


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        bind = resolve_http_bind()
    except HttpBindError as exc:
        sys.stderr.write(f"{LISTEN_PREFIX} {exc}\n")
        return 1
    # FALLBACK: uvicorn restores the previous SIGTERM handler and re-raises.
    # The default action would skip finally and leak provider process groups.
    _install_sigterm_handler()
    # CONTRACT: only --parent-stdin watches stdin. A pipe alone is not enough;
    # uv or other launchers may start a standalone service with a pipe.
    if args.parent_stdin:
        _start_parent_stdin_watch()
    service = CollectorService(resolve_runtime_paths(), stderr=sys.stderr)
    started = False
    try:
        # CONTRACT: take the instance lock before listen so a second process
        # exits with a fixed message and never prints a lifespan traceback.
        service.start()
        started = True
        app = create_app(service=service, port=bind.port, manage_lifecycle=False)
        if args.open_browser:
            _start_browser_opener(bind.host, bind.port)
        serve_loopback(app, host=bind.host, port=bind.port, workers=bind.workers, reload=False)
    except (ServiceAlreadyRunningError, ServiceLockError) as exc:
        sys.stderr.write(f"{LISTEN_PREFIX} {exc}\n")
        return 1
    except HttpBindError as exc:
        sys.stderr.write(f"{LISTEN_PREFIX} {exc}\n")
        return 1
    finally:
        # FALLBACK: a second SIGTERM during stop() must not raise SystemExit
        # and abort provider-child cleanup.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if started:
            service.stop()
    return 0


def _install_sigterm_handler() -> None:
    signal.signal(signal.SIGTERM, _exit_after_sigterm)


def _exit_after_sigterm(signum: int, frame: FrameType | None) -> None:
    del signum, frame
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit(0)


def _start_parent_stdin_watch() -> None:
    """Ask for SIGTERM when the owning parent closes the stdin pipe."""

    try:
        fd = sys.stdin.fileno()
    except (AttributeError, OSError, ValueError):
        return

    def _run() -> None:
        try:
            # Use os.read, not sys.stdin.buffer: a daemon thread blocked in
            # BufferedReader can abort interpreter shutdown.
            while os.read(fd, PARENT_STDIN_READ_BYTES):
                pass
        except OSError:
            pass
        try:
            os.kill(os.getpid(), signal.SIGTERM)
        except OSError:
            return

    Thread(target=_run, name="agent-meter-parent-stdin", daemon=True).start()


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
    parser.add_argument(
        PARENT_STDIN_FLAG,
        action="store_true",
        help=argparse.SUPPRESS,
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
