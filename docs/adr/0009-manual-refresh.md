# ADR 0009: Desktop dashboard can request a same-origin manual refresh

- Status: Accepted. Superseded for Claude by [ADR 0013](0013-claude-cli-usage.md): Claude is now polled and refreshed.
- Date: 2026-12-30
- Task: [桌面初版改善 4：加上立即更新按鈕](https://app.notion.com/p/446df30cc71c81fe8f86d82dbba4c0b0)

## Context

Desktop MVP originally treated manual provider refresh as a non-goal. Codex and Cursor refresh every 300 seconds, and a failure can wait up to 900 seconds before the next automatic attempt. Users who want the latest numbers immediately had no control.

GET endpoints must stay read-only. A new write needs the same CSRF boundary as `PUT /settings`. Claude remains an event-driven mailbox source and must not be polled.

## Decision

- Add `POST /refresh` with the same Host, Origin, JSON, body-size, and anti-CSRF checks as `PUT /settings`.
- The handler only asks `CollectorService` to mark enabled Codex/Cursor due. It does not call adapters and does not wait for collection to finish.
- Allow at most one accepted manual refresh every 60 seconds. Return remaining whole seconds so the UI can say how long to wait.
- Never start a second collect for a provider that already has an in-flight job.
- Manual refresh retries even when the previous error was non-retryable. Automatic retry/backoff stays unchanged.
- Failed manual collection keeps last-good meters through the existing cache merge.

## Consequences

The dashboard can show a refresh button and progress without turning GET `/usage` into a collector. Parallel work on automatic retry policy still needs a combined check after merge. Claude is unchanged: enabling it still waits for status-line input.
