# ADR 0005: Claude status-line events cross a private latest-event mailbox

- Status: Superseded by [ADR 0013](0013-claude-cli-usage.md)
- Date: 2026-12-24
- Task: [B2-05 Claude status-line normalized Event Bridge](https://app.notion.com/p/3eadf30cc71c81398559cb376e5a44a4)

## Context

Claude quota arrives as structured status-line stdin, not a pollable API. The resident service cannot re-read an old input file and stamp a new `collected_at`. Raw stdin must stay inside a bounded parser boundary and must not travel over HTTP.

## Decision

- Keep `python -m agent_meter.providers.claude` as the typed parser CLI.
- Add `python -m agent_meter.claude_bridge` as the status-line handoff entry.
- Service publishes a credential-free descriptor (`enabled` + generations). Bridge no-ops when the service is down or Claude is disabled.
- Land only one typed normalized event in a private mailbox. Compare `observed_at` and `event_order`; never treat mtime as freshness.
- Service consumes the mailbox only while Claude is enabled, and fences disable/restart with a new generation. Each `start()` issues a fresh unpredictable `service_generation` token so a new process cannot accept leftover events from the previous run.

## Consequences

GET /usage still reads the projected snapshot. Last-good restore is unchanged. Users wire and unwire the Claude status-line command themselves; Agent Meter does not edit Claude settings or read Claude credentials. Live Claude cross-check remains a manual step and is not implied by offline tests.
