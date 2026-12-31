"""macOS window app that shows the existing loopback Dashboard.

Responsibility: start or reuse the local Collector, open one pywebview
window, and stop only the service this app launched. Non-goals: signing,
notarization, login items, menu bar extras, auto-update, LAN bind, or a
JavaScript bridge.

Inputs: optional AGENT_METER_PORT and persisted settings http_port, using
the same priority as the desktop service. Outputs: a GUI process that exits
after the window closes. The dashboard URL is always http://127.0.0.1:<port>/.

Contract: `docs/contracts/macos-app.md`. Collection retry/cache/fallback
stay in CollectorService. pywebview is an optional macOS extra and is
imported only when the window opens.
"""

from __future__ import annotations

import atexit
import importlib
import signal
import sys
from collections.abc import Sequence
from types import FrameType

from agent_meter.http_config import HttpBindError, resolve_http_bind
from agent_meter.macos_lifecycle import (
    DashboardSession,
    MacLifecycleError,
    prepare_dashboard_session,
)

WINDOW_TITLE = "Agent Meter"
WINDOW_WIDTH = 380
WINDOW_HEIGHT = 560
WINDOW_MIN_SIZE = (320, 420)
MACOS_ONLY_MESSAGE = "Agent Meter window app is only supported on macOS"
PYWEBVIEW_MISSING_MESSAGE = "pywebview is required to open the Agent Meter window"
LISTEN_PREFIX = "agent_meter.macos_app:"

_SESSION: DashboardSession | None = None


def main(argv: Sequence[str] | None = None) -> int:
    del argv
    if sys.platform != "darwin":
        sys.stderr.write(f"{LISTEN_PREFIX} {MACOS_ONLY_MESSAGE}\n")
        return 1
    try:
        bind = resolve_http_bind()
    except HttpBindError as exc:
        sys.stderr.write(f"{LISTEN_PREFIX} {exc}\n")
        return 1
    try:
        session = prepare_dashboard_session(port=bind.port, host=bind.host)
        _install_session(session)
        atexit.register(_shutdown_session)
        _open_window(session.url)
    except MacLifecycleError as exc:
        sys.stderr.write(f"{LISTEN_PREFIX} {exc}\n")
        return 1
    finally:
        _shutdown_session()
    return 0


def _open_window(url: str) -> None:
    try:
        import webview  # type: ignore[import-not-found]
    except ImportError:
        raise MacLifecycleError(PYWEBVIEW_MISSING_MESSAGE) from None
    # SECURITY: 不傳 js_api，避免 Dashboard 取得 Python bridge。
    webview.create_window(
        WINDOW_TITLE,
        url,
        width=WINDOW_WIDTH,
        height=WINDOW_HEIGHT,
        resizable=True,
        min_size=WINDOW_MIN_SIZE,
    )
    _install_cocoa_quit_signals(webview)
    webview.start()


def _install_cocoa_quit_signals(webview: object) -> None:
    """Wake the Cocoa loop on SIGTERM so shutdown can stop an owned service.

    Python signal handlers do not run while NSApplication is blocked in
    mach_msg. PyObjC MachSignals delivers the signal on the run loop.
    """

    try:
        mach_signals = importlib.import_module("PyObjCTools.MachSignals")
    except ImportError:
        return

    def _quit(signum: int) -> None:
        del signum
        windows = getattr(webview, "windows", [])
        for window in list(windows):
            window.destroy()

    mach_signals.signal(signal.SIGTERM, _quit)


def _install_session(session: DashboardSession) -> None:
    global _SESSION
    _SESSION = session
    handler = _signal_handler
    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)


def _signal_handler(signum: int, frame: FrameType | None) -> None:
    del frame
    _shutdown_session()
    raise SystemExit(128 + signum)


def _shutdown_session() -> None:
    global _SESSION
    session = _SESSION
    _SESSION = None
    if session is not None:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
