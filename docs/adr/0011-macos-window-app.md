# ADR 0011: macOS window app wraps the existing loopback dashboard

- Status: Accepted
- Date: 2026-12-31
- Task: [做成 macOS 小視窗 app](https://app.notion.com/p/446df30cc71c81acbc23db105e9b5a11)

## Context

Desktop MVP already serves a same-origin Dashboard on loopback. The original default port was `8787`; the current default is `8797`, with `AGENT_METER_PORT` and persisted advanced settings able to override it. Opening that page in a browser works, but daily use needs a small resident window. The Collector, HTTP API, and Dashboard stay the source of truth.

## Decision

- Use pywebview with the macOS WebKit backend as an optional extra. Linux CI does not install it.
- The window loads the existing loopback Dashboard. Default size is about 380×560 and remains resizable. Narrow viewports get compact single-column CSS; wide layout stays unchanged.
- On launch, resolve the listen port with the same priority as the service (`AGENT_METER_PORT` > settings `http_port` > `8797`). Reuse that port only after health v1 and the Dashboard title identify Agent Meter. Otherwise start a child `python -m agent_meter.service --parent-stdin` with a stdin pipe owned by the GUI process. The child environment must pin the resolved port, not a hardcoded default that would override advanced settings.
- Keep a single GUI instance. On exit or signal, stop only the service this app started. Cocoa quit can skip Python `finally`/`atexit`, so the owned child also shuts down when that stdin pipe reaches EOF. A separately started Collector does not get `--parent-stdin` and keeps running, even if its stdin is a pipe.
- Service SIGTERM must run bounded Collector shutdown, including `finally`/`stop()`, so provider children in their own process groups are reaped. A second SIGTERM must not interrupt that cleanup. Normal app stop closes the parent stdin pipe once, then SIGKILL only after timeout.
- Do not expose a JS bridge. Keep loopback-only bind and the existing HTTP security checks.
- v1 packaging is a local `.app` launcher that records the checkout path. Signing, notarization, login items, menu bar, and auto-update stay later work.

## Consequences

The GUI is a thin host around the current service. Reviewers can keep using the browser Dashboard. The launcher depends on this machine's checkout and `.venv`. ADR 0011 follows the Cursor CLI usage decision in ADR 0010.
