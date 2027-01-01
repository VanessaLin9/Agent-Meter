"""macOS window app that shows the existing loopback Dashboard.

Responsibility: start or reuse the local Collector, open one pywebview
window, and stop only the service this app launched. The window is a small
frameless card that floats above other windows, resizes from its edges, and
moves when the card body is dragged. Cmd+W or Cmd+Q closes it. Non-goals: signing,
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
from typing import Any

from agent_meter.http_config import HttpBindError, resolve_http_bind
from agent_meter.macos_lifecycle import (
    DashboardSession,
    MacLifecycleError,
    prepare_dashboard_session,
)

WINDOW_TITLE = "Agent Meter"
# CONTRACT: sizes are in points and match the card layouts in assets/mini.css.
WINDOW_WIDTH = 208
WINDOW_HEIGHT = 176
WINDOW_MIN_SIZE = (160, 96)
RESIZE_EDGE_POINTS = 6.0
DRAG_START_POINTS = 3.0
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
        frameless=True,
        # FALLBACK: pywebview 6.2.1's own drag puts the window above the screen
        # when pulled past the top edge, so the native drag below replaces it.
        easy_drag=False,
        on_top=True,
    )
    drag_monitor = _install_native_window_drag()
    _install_cocoa_quit_signals(webview)
    webview.start()
    # Keep the monitor referenced until the Cocoa loop ends.
    del drag_monitor


def is_window_drag(
    start: tuple[float, float],
    current: tuple[float, float],
    size: tuple[float, float],
) -> bool:
    """Return True when a pointer move should drag the whole window.

    Points use the window's coordinate space. Presses on the resize edge stay
    with AppKit, and tiny moves stay clicks so page buttons keep working.
    """

    x, y = start
    width, height = size
    on_edge = (
        x < RESIZE_EDGE_POINTS
        or y < RESIZE_EDGE_POINTS
        or x > width - RESIZE_EDGE_POINTS
        or y > height - RESIZE_EDGE_POINTS
    )
    if on_edge:
        return False
    return max(abs(current[0] - x), abs(current[1] - y)) >= DRAG_START_POINTS


def _install_native_window_drag() -> object | None:
    """Move the frameless window with AppKit's own drag, without a JS bridge."""

    try:
        appkit = importlib.import_module("AppKit")
    except ImportError:
        return None

    pressed: list[Any] = []

    def _on_mouse(event: Any) -> Any:
        # FALLBACK: an exception here would reach AppKit and abort the whole app.
        try:
            return _handle_mouse(event)
        except Exception:
            pressed.clear()
            return event

    def _handle_mouse(event: Any) -> Any:
        window = event.window()
        if window is None:
            return event
        if event.type() == appkit.NSEventTypeLeftMouseDown:
            pressed[:] = [event]
            return event
        if event.type() == appkit.NSEventTypeLeftMouseUp:
            pressed.clear()
            return event
        if not pressed:
            return event
        down = pressed[0]
        start, current = down.locationInWindow(), event.locationInWindow()
        frame_size = window.frame().size
        if not is_window_drag(
            (start.x, start.y),
            (current.x, current.y),
            (frame_size.width, frame_size.height),
        ):
            return event
        pressed.clear()
        window.performWindowDragWithEvent_(down)
        return None

    mask = (
        appkit.NSEventMaskLeftMouseDown
        | appkit.NSEventMaskLeftMouseDragged
        | appkit.NSEventMaskLeftMouseUp
    )
    monitor: object = appkit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(mask, _on_mouse)
    return monitor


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
