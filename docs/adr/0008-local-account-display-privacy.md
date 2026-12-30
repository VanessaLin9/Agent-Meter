# ADR 0008: Local dashboard may show a minimal account label

- Status: Accepted
- Date: 2026-12-30
- Task: [桌面初版改善 3：在卡片上顯示目前登入的帳號](https://app.notion.com/p/446df30cc71c81bd8dd0d6523502bc79)

## Privacy review record

- Reviewer: V / Jia-Hau
- Confirmed at: 2026-12-30 22:38 Asia/Taipei
- Decision: 「隱私規則照你寫的」
- Scope of the exception: local desktop cards only. This ADR does not relax credential handling, ESP32, `/usage`, cache, settings, or logs.

Approved privacy rules, recorded verbatim in intent:

1. Show only the minimum information needed to recognize the signed-in account, such as email or plan name. Do not collect user ID or billing ID.
2. Keep account labels in process memory only. Do not write them to cache, settings, or logs.
3. Do not put account labels in `/usage`. Serve them from a separate endpoint that only the local dashboard reads, so a later ESP32 client cannot receive them by accident.
4. When a provider is disabled, immediately clear that provider's in-memory account label.
5. Provide a hide-account toggle so the screen can be shared. The toggle lives in page memory only.
6. Tests and screenshots must use fake accounts only.

This change must not relax any restriction beyond these six rules.

## Context

On 2026-12-30 a trial user could not tell which signed-in account each card belonged to. The previous contracts forbade account identifiers in API responses until a product requirement and privacy review existed. This task is that requirement.

`GET /usage` remains the ESP32 and cache contract. Putting email on that payload would leak account labels to every usage consumer.

## Decision

- Codex: read `account/read` from the local app-server with `refreshToken: false`. Keep email and plan type, or a short `apiKey` / `amazonBedrock` label. Never keep user ID, `chatgptAccountId`, billing ID, or tokens.
- Cursor: read `cursor-agent status --format json` and keep only a single plaintext email from `userInfo.email`. Do not keep user ID, team ID, or tokens. Non-email values are omitted without failing usage collection. Show the Cursor account even when usage is unavailable, if the CLI status email is readable. Usage collection also checks that the CLI account is unchanged before and after `/usage`.
- Claude Code: official status-line stdin JSON has no account field. Do not display a Claude account, and do not read `~/.claude.json` or other Claude login files for this task.
- Store labels only in Collector memory. `GET /accounts` is loopback-only, uses the same Host / Origin checks as the dashboard, additionally rejects cross-site Fetch Metadata, and returns `Cache-Control: no-store`.
- Account read failure must not change quota collection or card meter rendering.
- Hide-account state stays in dashboard page memory. It is not written to `localStorage`, `sessionStorage`, cookies, or backend settings.

## Consequences

The local dashboard can show which signed-in account a card belongs to. ESP32, disk cache, settings, logs, and `GET /usage` stay account-free. Same-user malware that can already call loopback remains out of scope, as with the rest of the desktop API.
