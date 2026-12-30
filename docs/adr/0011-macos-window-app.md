# ADR 0011: macOS window app wraps the existing loopback dashboard

- Status: Accepted
- Date: 2026-12-31
- Task: [做成 macOS 小視窗 app](https://app.notion.com/p/446df30cc71c81acbc23db105e9b5a11)

## Context

Desktop MVP already serves a same-origin Dashboard on `127.0.0.1:8787`. Opening that page in a browser works, but daily use needs a small resident window. The Collector, HTTP API, and Dashboard stay the source of truth.

## Decision

- Use pywebview with the macOS WebKit backend as an optional extra. Linux CI does not install it.
- The window loads the existing loopback Dashboard. Default size is about 380×560 and remains resizable. Narrow viewports get compact single-column CSS; wide layout stays unchanged.
- On launch, reuse port 8787 only after health v1 and the Dashboard title identify Agent Meter. Otherwise start a child `python -m agent_meter.service`.
- Keep a single GUI instance. On exit or signal, stop only the service process group this app started.
- Do not expose a JS bridge. Keep loopback-only bind and the existing HTTP security checks.
- v1 packaging is a local `.app` launcher that records the checkout path. Signing, notarization, login items, menu bar, and auto-update stay later work.

## Consequences

The GUI is a thin host around the current service. Reviewers can keep using the browser Dashboard. The launcher depends on this machine's checkout and `.venv`. ADR 0011 follows the Cursor CLI usage decision in ADR 0010.
