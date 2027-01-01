# ADR 0013: Claude usage is read from the CLI `/usage` report

- Status: Accepted
- Date: 2027-01-02
- Task: [Claude 用量改用 Claude Code 的 /usage 讀取](https://app.notion.com/p/448df30cc71c814d8e3ac7ee434d8e5f)
- Supersedes: [ADR 0005](0005-claude-statusline-mailbox-bridge.md)

## Context

The status-line bridge only receives data when a terminal Claude Code session renders its status line, and the user must wire that command by hand. The owner works in the Claude desktop app, so the mailbox never received an event and the card stayed on "waiting".

Claude Code answers `/usage` in print mode with a structured `usage_report` on the assistant message. A live check on Claude Code 2.1.358 returned the five-hour and weekly windows without a model call, cost, or saved transcript.

## Decision

- Poll `claude -p /usage` and read only `usage_report.rate_limits.limits`. Do not parse the human-readable text.
- Remove the status-line parser, bridge, mailbox, their schemas, and `--claude-statusline`. Keep a single source so two readings cannot disagree.
- Use an installed `claude` first, then the newest copy bundled with the desktop app. Look it up on every query.
- Run in safe mode, without tools, in a private empty directory, with an allowlisted environment that excludes Anthropic credentials.
- Let Claude Code own the login. Ask `claude auth status` only after a failed query, and read only its login flag and method.
- Poll every 5 minutes with a 30-second deadline and the existing 300 → 600 → 900 backoff. Manual refresh includes Claude.
- Keep the Claude account label hidden.

## Consequences

Claude usage appears without terminal sessions or status-line setup, but the CLI needs its own login because the desktop app does not share one. The report type is documented as experimental: a shape change must surface as an error and keep the last good value, never a guessed number. Each poll starts one short-lived Claude Code process.

`POST /refresh` may now list `claude`. The refresh document stays at version 1 because its only consumer is the bundled dashboard. Files left by the old version in `~/Library/Caches/Agent Meter/mailbox/` are no longer read; they contain no credentials and are not deleted automatically.
