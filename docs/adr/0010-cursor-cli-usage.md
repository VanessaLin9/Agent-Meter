# ADR 0010: Cursor usage is read from the CLI `/usage` screen

- Status: Accepted
- Date: 2026-12-30
- Task: [Cursor 用量改用 CLI 的 /usage 讀取](https://app.notion.com/p/446df30cc71c81578dfde50cf4502b57)

## Context

Cursor now stores the IDE login in encrypted `state.vscdb` form. The previous adapter could no longer read a usable local session, so Cursor usage collection failed. Decrypting IDE credentials, reading CLI login files, or calling unofficial Cursor HTTP APIs would put Agent Meter back on a credential path.

Cursor CLI already has an interactive `/usage` command. A dedicated empty workspace plus `--resume <chatId>` can query that screen without Agent Meter touching login material.

## Decision

- Replace the `state.vscdb` + Connect RPC Cursor adapter with Cursor CLI `/usage`.
- Do not read Keychain, `state.vscdb`, `~/.cursor/auth.json`, or other login files. Do not fall back to the old method.
- Keep one private empty workspace under the Agent Meter data directory, and persist one chat ID outside that workspace.
- Prefer `cursor-agent create-chat` for the first ID. If that command is unavailable, open the CLI once and record the chat ID created for that directory.
- Submit Enter only after the typed text is exactly `/usage` and the palette selection is `/usage`.
- Map CLI `Auto` / `API` used percentages onto existing `cursor_models` / `other_models` meters. Show remaining as `100 - used`.
- Represent the CLI UTC reset day as optional `reset_date` (`MM-DD`). Do not invent a clock time or countdown.
- Hide on-demand usage while it is disabled. Do not parse an enabled on-demand format until it has been measured.
- Read the dashboard account label from `cursor-agent status --format json`, still under ADR 0008.
- Poll Cursor every 15 minutes, keep manual refresh, use a 30-second Cursor deadline, and mark Cursor data stale after 45 minutes.
- Keep `login_unusable` in the schema for old cache compatibility. The new adapter does not emit it.

## Consequences

Agent Meter no longer needs Cursor credentials. Collection depends on the CLI screen staying recognizable. A CLI upgrade, a disabled `/usage` command, or a later Grok Build switch should surface an error instead of a guessed number. Each query appends about 830 bytes to Cursor's own `worker.log` for the dedicated workspace; this change does not edit or delete those Cursor files.
