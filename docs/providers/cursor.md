# Cursor Adapter Contract

## Purpose and non-goals

取得 Cursor 個人方案的 Auto（`cursor_models`）與 API（`other_models`）剩餘百分比。這是 unofficial adapter。Agent Meter 不讀 Cursor 登入資料、不呼叫 Cursor HTTP API，也不在失敗時退回舊的 `state.vscdb` + Connect RPC 路徑。

## Data source and stability

- Source ID：`cursor_cli_usage`。
- 用量來自已登入 Cursor CLI 的互動指令 `/usage`。
- 帳號來自 `cursor-agent status --format json`，只取顯示所需的明文 email。
- Parser entry：`agent_meter.providers.cursor.parse_usage_screen`。這個函式只吃重建後的畫面文字。
- CLI 顯示的是已使用整數百分比；`remaining_percentage = 100 - used`。
- `Included` 是總覽，不另外產出 meter。
- 隨用隨付關閉時不顯示。已開啟格式尚未實測，先不解析也不產出 `on_demand`。
- 重置只保留 CLI 給的 UTC 月日，寫入 optional `reset_date`（`MM-DD`），不補時刻、不寫 `reset_at`。

CLI 改版、關閉 `/usage`，或之後切換到 Grok Build，都可能讓畫面無法解析。那時應回錯誤，不顯示猜測的數字。

## Authentication boundary

- 使用 Cursor CLI 預設登入的帳號。CLI 自己處理登入；Agent Meter 不讀鑰匙圈、`state.vscdb`、`~/.cursor/auth.json` 或其他登入檔。
- 不自行 refresh token，也不把 credential 放進 request、cache、fixture、log 或 API。
- 本機 Dashboard 帳號只存在 Collector 記憶體，見 [`../adr/0008-local-account-display-privacy.md`](../adr/0008-local-account-display-privacy.md)。
- 查詢前後各讀一次 CLI status。帳號不一致時丟棄這次用量，避免卡片顯示錯帳號。
- 錯誤訊息與日誌不得包含原始終端機畫面或帳號。

## Command

- Library entry：`agent_meter.providers.cursor.collect`。
- CLI：`python -m agent_meter.providers.cursor --live`。沒有 `--live` 時不得啟動 `cursor-agent`，exit `2`。
- 固定工作目錄：`~/Library/Application Support/Agent Meter/cursor-cli/workspace/`，權限 `0700`，必須保持空白。
- 固定對話 ID 存在工作目錄外的 `cursor-cli/chat-id`，權限 `0600`。服務重啟後繼續使用。
- 第一次優先執行 `cursor-agent create-chat`。若不可用，第一次正常開啟 CLI，再記下該工作目錄產生的對話 ID。
- 之後每次：`cursor-agent --trust --mode ask --resume <chatId>`。
- 終端機固定 160×50。背景服務 PATH 找不到時，另外搜尋 `~/.local/bin`、`/opt/homebrew/bin`、`/usr/local/bin`。
- 只有確認輸入正好是 `/usage`，而且選單選中 `/usage`，才按一次 Enter。看不懂的畫面立即停止，不送出可能成為模型訊息的文字。
- 整次查詢最多 30 秒。同一時間只跑一次 Cursor 查詢。
- 成功、失敗、逾時都要結束這次啟動的程序群組與子程序；清理期間持續讀取終端機輸出。
- 每次查詢會讓這個專用目錄對應的 Cursor `worker.log` 增加約 830 bytes。本次不修改或刪除 Cursor 自己的檔案。

## Field behavior

- `Auto` → `cursor_models`。
- `API` → `other_models`。
- 兩個 pool 都要解析成功才算 success。缺值、非整數或超出 0–100 時整次失敗，不補 0。
- `reset_date` 來自 `Resets Mar 7` 這類 UTC 日期。沒有重置資料時省略。
- Dashboard 顯示例如「3 月 7 日重置（UTC）」，不做倒數。

## Failure mapping

- 找不到 CLI → `not_installed`。
- CLI 未登入 → `not_authenticated`。
- 逾時 → `timeout`。
- 找不到 `/usage`、畫面或數值看不懂、查詢中途換帳號 → `malformed_response`。
- CLI 回報讀取用量失敗 → `upstream`。
- `login_unusable` 仍留在 schema，供舊快取與其他相容路徑使用；新的 Cursor adapter 不再產出這個分類。

Last-good fallback 由 orchestrator 負責；Cursor 失敗不得影響 Codex 或 Claude。

## Offline fixtures

自行製作的畫面在 `tests/fixtures/providers/cursor/usage-happy.txt`。假 CLI 在 `fake_cli.py`。測試不啟動真正的 `cursor-agent`，也不讀登入檔。

## Manual smoke test

需使用者同意後才執行。預設 CI 不跑。

1. 確認這台主機的 Cursor CLI 已登入。
2. 執行：

```bash
uv run --locked python -m agent_meter.providers.cursor --live
```

3. 與 CLI 自己的 `/usage` 比對 Auto／API 剩餘百分比與 UTC 重置日。
4. 確認沒有殘留的本次 `cursor-agent` 程序。
5. 確認 stdout、stderr 不含原始畫面、帳號或登入資料。

## Upgrade signals

- `/usage` 指令消失或選單文字改變。
- Auto／API 列名或 `N% used` 格式改變。
- `Resets Mon D` 格式改變。
- `status --format json` 不再提供 `isAuthenticated` 或 `userInfo.email`。
- `create-chat` 或 `--resume` 行為改變。
