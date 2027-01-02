# Claude Code Adapter Contract

## Purpose and non-goals

從已登入的 Claude Code CLI 取得 5 小時與每週額度。不得 scrape Claude.ai、不得自行呼叫 Anthropic API、不得解析 `/usage` 給人看的文字。決策見 [`../adr/0013-claude-cli-usage.md`](../adr/0013-claude-cli-usage.md)。

這是唯一的 Claude 資料來源。舊的狀態列（status line）接法已移除。

## Data source and stability

- Source ID：`claude_cli_usage`。
- 指令：`claude -p /usage --output-format stream-json --verbose --safe-mode --strict-mcp-config --no-session-persistence --tools ""`。
- 只讀 `type=assistant` 訊息上的 `usage_report.rate_limits.limits`。格式見 [Agent SDK 的 `SDKUsageReport`](https://code.claude.com/docs/en/agent-sdk/typescript)。官方註明這個格式是**實驗性質**，可能改變。
- `/usage` 是 CLI 的本機指令，不呼叫模型、不消耗額度。`--no-session-persistence` 讓它不留下對話紀錄。
- `--safe-mode` 停用使用者的 hooks、外掛、MCP 與 CLAUDE.md，避免每次輪詢都觸發。不認得這個選項的舊版 CLI 會直接結束，不會把 `/usage` 當成一般問題送出。

### 找 CLI 的順序

1. `~/.local/bin`、`/opt/homebrew/bin`、`/usr/local/bin`，再來是 `PATH` 裡的 `claude`。
2. Claude 桌面版內建的 Claude Code：`~/Library/Application Support/Claude/claude-code/<版本>/<雜湊>/claude.app/Contents/MacOS/claude`。路徑會隨更新改變，所以每次查詢都重新找版本號最大的一份，不寫死也不保存。

## Authentication boundary

- 登入由 Claude Code 自己管理。Agent Meter 不讀、不複製、不保存登入資料，也不讀 `~/.claude.json` 或 Keychain。
- 子程序環境使用 allowlist，不含任何 `ANTHROPIC_*` 或 `CLAUDE_CODE_*` 變數。
- 查詢失敗時才多執行一次 `claude auth status`，只讀 `loggedIn` 與 `authMethod`，用來分辨「沒登入」與其他失敗。
- 不顯示 Claude 帳號（[ADR 0008](../adr/0008-local-account-display-privacy.md)）。
- CLI 的原始輸出只留在記憶體，不寫 log、cache 或 API response。

## 登入

Claude 桌面版的登入**不會**和 Claude Code CLI 共用，需要另外登入一次。已安裝 `claude` 時：

```bash
claude auth login
```

只有桌面版時，用它內建的那一份：

```bash
"$(ls -d ~/Library/Application\ Support/Claude/claude-code/*/*/claude.app/Contents/MacOS/claude | tail -1)" auth login
```

請用 Claude 訂閱帳號登入。完成後按 Dashboard 的「立即更新」。要登出時把 `login` 換成 `logout`。

## Field behavior

| 上游 `kind` | Meter ID | 畫面 |
| --- | --- | --- |
| `session` | `five_hour` | 5 小時 |
| `weekly_all` | `weekly` | 每週 |
| 其他（例如 `weekly_scoped`） | 不使用 | 不顯示 |

- 依 `kind` 分類，不依順序或標籤。
- `remaining_percentage = 100 - percent`。`percent` 缺失、不是數字、NaN/Inf 或超出 0–100 時，該額度不產出，不得 clamp。
- `resets_at` 是 ISO 8601，轉成 UTC Unix seconds。缺失、無法解析或沒有時區時省略 `reset_at`，不影響百分比。
- 兩個額度可獨立缺席；至少一個合法即成功。同一個 `kind` 出現兩次視為無法判斷，整次失敗。

## Failure mapping

| 情況 | Category |
| --- | --- |
| 找不到 CLI 或無法執行 | `not_installed` |
| CLI 回報沒有登入 | `not_authenticated` |
| 登入方式不是 claude.ai（例如 API key），沒有方案額度 | `not_configured` |
| 超過 deadline | `timeout` |
| 已登入，但 `rate_limits` 或 `limits` 是 null | `upstream` |
| 沒有 `usage_report`、格式改變、沒有合法額度 | `malformed_response` |
| 無法建立私有工作目錄 | `internal` |

Last-good fallback 由 orchestrator 負責；Claude 失敗不得影響 Codex 或 Cursor。

## Runtime

- 每 300 秒查詢一次，timeout 30 秒，失敗退避 300 → 600 → 900 秒，900 秒後標成過期。支援「立即更新」。
- 工作目錄是私有的空目錄 `~/Library/Application Support/Agent Meter/claude-cli/workspace/`，避免套用任何專案設定。
- 收到 stream-json 的 `type=result` 結尾訊息就採用結果，不等 CLI 自己退出。CLI 送完後可能再停留數十秒。deadline 前沒收到結尾訊息、stdout 也沒關閉，才算 `timeout`。
- 每次查詢結束都會清理自己啟動的 process group，包括成功的查詢。

## Offline fixtures

`tests/fixtures/providers/claude/usage-happy.json` 是人工建立的報告；`fake_claude_cli.py` 模擬 CLI。兩者都含植入的 fake secret，用來證明輸出不會回顯未知欄位。

## Manual smoke test

使用者同意後才執行：

```bash
uv run --locked python -m agent_meter.providers.claude --live
```

stdout 只有一行 normalized JSON。與 Claude 自己顯示的用量比對百分比和重置時間。不要保存 CLI 的原始輸出。

2027-01-02 以 Claude Code 2.1.358 實測：查詢成功，約 4.5–7 秒，費用 0，沒有新增對話紀錄。**登入過期的表現尚未實測。**

同日與 Claude 桌面版的方案用量同時比對：5 小時剩 74%、每週剩 87%，兩邊百分比與重置時間都一致。

同日也量到 CLI 在 0.5 秒內送完用量，卻再過 5–28 秒才結束程序，曾因此被誤判逾時。現在收到結尾訊息就採用結果，見 [Runtime](#runtime)。

## Upgrade signals

- `usage_report` 消失，或 `rate_limits.limits` 改名、改型別。
- `session`／`weekly_all` 的 `kind` 改名。
- CLI 移除 `--safe-mode` 或 `auth status`。
- 桌面版改變內建 Claude Code 的路徑。
