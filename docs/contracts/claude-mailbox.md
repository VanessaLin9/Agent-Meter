# Claude Status-line Mailbox Contract

Machine-readable sources:

- [`../../schemas/claude-mailbox-descriptor-v1.schema.json`](../../schemas/claude-mailbox-descriptor-v1.schema.json)
- [`../../schemas/claude-mailbox-event-v1.schema.json`](../../schemas/claude-mailbox-event-v1.schema.json)

本檔定義 Claude Code status-line 與常駐 Collector 之間的本機 latest-event mailbox。它不是 HTTP ingestion API，也不保存 raw stdin。

## Ownership

| Concern | Owner |
| --- | --- |
| Parse raw status-line JSON | `src/agent_meter/providers/claude.py` |
| Bridge CLI / bounded stdin | `src/agent_meter/claude_bridge.py` |
| Descriptor + latest-event files | `src/agent_meter/claude_mailbox.py` |
| Enablement、generation、consume | `src/agent_meter/collector_service.py` |
| Last-good merge / stale | `cache.py`、`freshness.py` |

`python -m agent_meter.providers.claude` 的 stdout／stderr 契約不變。Bridge 是獨立入口：`python -m agent_meter.claude_bridge`。

## Runtime files

路徑在 `RuntimePaths.mailbox_dir`（macOS 預設 `~/Library/Caches/Agent Meter/mailbox/`）：

| 檔案 | Writer | Reader |
| --- | --- | --- |
| `descriptor.json` | service | bridge |
| `latest-event.json` | bridge | service（僅 Claude enabled） |

目錄 `0700`、檔案 `0600`。拒絕 symlink、非普通檔、hard link。目的路徑固定，不接受任意 output path。寫入 atomic replace。讀取 bounded（16 KiB）。

## Descriptor

Service 在 start、settings apply、stop 時發佈：

- `service_ready`
- `claude_enabled`
- `service_generation`：每次 `start()` 新產生的 32 hex token，跨 OS process 重啟也不可重用
- `provider_generation`（Claude，非負整數）

不含 credential、path、account。Bridge 開始時讀 descriptor。停用或 service 未 ready：安全 no-op，不 parse、不寫入新 event。仍 bounded drain stdin，避免卡住 Claude。

## Event

Bridge 驗證 raw 後只落地 typed normalized success／failure：

- `event_id`：32 hex
- `event_order`：接收順序整數，供同一秒 tie-break
- `service_generation`（與當次 service `start()` token 相同）／`provider_generation`
- `observed_at`：接收這次新 stdin 時的 UTC Unix seconds
- allowlisted normalized meters 或 sanitized failure 欄位

禁止 raw stdin、account、session、transcript path、token。`collected_at` 取 `observed_at`，不是檔案 mtime。

Latest-wins：比較 `(observed_at, event_order, event_id)`。較舊 writer 不得覆蓋較新 mailbox event。不保存歷史。

## Service consume

- 只有 Claude enabled 才讀 mailbox。GET /usage 不觸發這段 I/O。
- generation 不匹配、重複 event、較舊 event 不套用。
- 已 consume 的 event 不得在每 tick 重設 `collected_at`。沒有新 event 時資料隨時間 stale。
- 新 success 解除 stale。malformed／empty／missing `rate_limits` 只以 sanitized failure 通知；有 last-good 則保留，沒有則走既有 failure 分類。
- `observed_at` 超過服務時鐘 `MAX_FUTURE_SKEW_SECONDS`（5 秒）或型別不合法：忽略，避免永遠 fresh。
- off→on 或 restart 產生新 generation。每次 `start()` 都換新的 `service_generation` token，因此新的 `CollectorService` 實例／OS process 不會再得到與上次相同的 `1`。disable 前未完成的 bridge、上次 service 殘留 event 不得套用。cache last-good 仍依既有策略恢復，且不因恢復而刷新 `collected_at`。

Scheduler 在 Claude enabled 時最多每 1 秒檢查一次 mailbox。mtime 不是新資料證明。

## Bridge stdout / stderr / exit

- stdout 保持空白。這不是 Claude 畫面上的 status line，也不是 parser CLI 的 typed JSON。
- 成功 handoff 或安全 no-op：exit 0，stderr 空白。
- mailbox 權限／symlink／寫入失敗：exit 1，stderr 固定 `claude-bridge: mailbox unavailable`。
- bounded timeout：exit 1，stderr 固定 `claude-bridge: timed out`。
- 不輸出 raw input。broken pipe 不得讓 process 卡住。

整段 bridge 預設 timeout 2 秒。

## Non-goals

不輪詢 Claude API、不讀聊天紀錄／session／帳號 token、不建遠端 ingestion API、不自動修改 Claude 設定、不改既有 parser 資料映射。
