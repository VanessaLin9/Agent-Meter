# ADR 0004: Desktop HTTP binds loopback and uses same-origin anti-CSRF

- Status: Accepted for Batch 2 desktop service
- Date: 2026-12-24
- Task: [B2-04 Loopback HTTP API 與 Provider 設定端點](https://app.notion.com/p/3eadf30cc71c811287f6fea1f4b69c74)

## Context

B2-03 delivered a resident Collector without HTTP. The desktop UI needs same-origin reads of the normalized snapshot and a way to change non-sensitive enablement. Binding localhost is not authentication: a malicious page can still target loopback, and DNS rebinding can disguise Host.

## Decision

- Bind only `127.0.0.1`. Port stays a non-sensitive setting. One worker, no reload.
- Check Host on every request. Reject non-loopback Host, `Origin: null`, and cross-site Origin. Do not use CORS as CSRF defense.
- PUT `/settings` additionally requires a per-process unpredictable anti-CSRF token in `X-Agent-Meter-CSRF`, a matching Origin, and JSON. The token is served only by same-origin `GET /bootstrap` and stays in memory.
- Document that the token is not login authentication and does not protect against same-user malware.

## Consequences

A webpage on another origin cannot enable providers through the browser. Local malware running as the same user remains out of scope. LAN bind and device authentication stay deferred.
