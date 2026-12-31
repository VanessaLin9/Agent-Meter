# Desktop Service Contract

Machine-readable sources:

- [`../../schemas/usage-v0.1.schema.json`](../../schemas/usage-v0.1.schema.json)
- [`../../schemas/settings-v1.schema.json`](../../schemas/settings-v1.schema.json)
- [`../../schemas/settings-write-v1.schema.json`](../../schemas/settings-write-v1.schema.json)
- [`../../schemas/health-v1.schema.json`](../../schemas/health-v1.schema.json)
- [`../../schemas/error-v1.schema.json`](../../schemas/error-v1.schema.json)
- [`../../schemas/refresh-v1.schema.json`](../../schemas/refresh-v1.schema.json)
- [`../../schemas/refresh-write-v1.schema.json`](../../schemas/refresh-write-v1.schema.json)
- [`../../schemas/cache-v1.schema.json`](../../schemas/cache-v1.schema.json)
- [`../../schemas/accounts-v1.schema.json`](../../schemas/accounts-v1.schema.json)

本檔定義桌面 Collector service 的跨層 DTO、啟用語意與失敗碼。FastAPI handlers 只接線，不得改這些欄位。HTTP bind、Host／Origin、anti-CSRF 與安全標頭見 [`http-api.md`](http-api.md)。

## Shared DTO owner

| Document | Owner | Consumers |
| --- | --- | --- |
| Usage snapshot v0.1 | `src/agent_meter/models.py` | GET /usage 200、cache、ESP32 |
| Settings v1 | `src/agent_meter/settings.py` | GET /settings、disk、CAS |
| Settings write v1 | `src/agent_meter/settings.py` | PUT /settings body |
| Health v1 | `src/agent_meter/service_models.py` | GET /health |
| Error envelope v1 | `src/agent_meter/service_models.py` | 非 snapshot 的 HTTP error |
| Enablement / 503 決策 | `src/agent_meter/service_policy.py` | API 與 scheduler |
| Resident lifecycle | `src/agent_meter/collector_service.py` | start/stop、poll、generation |
| Disk cache v1 | `src/agent_meter/cache_store.py` | 重啟恢復；不得當 GET /usage body |
| Accounts v1 | `src/agent_meter/account.py` | GET /accounts；只在記憶體，不進 cache |

HTTP error envelope **不是** usage snapshot。不得把它送進 `parse_usage_snapshot`。usage v0.1 schema 維持 `providers` 至少一個 key；空清單不得靠新增 `disabled` status 或空 `providers` 混進 200。

## Settings commit order

1. 驗證 PUT body（未知欄位／ID／重複／型別 → 拒絕，不寫檔）。
2. 讀目前 disk document，比對 `expected_revision`。
3. Atomic persist 新 document（`revision + 1`）。
4. 成功後才允許 runtime 套用新的 enabled 清單並遞增 collection generation。`http_port` 只持久化，不在這個步驟重綁 listen port。
5. persist 失敗：舊設定與舊 runtime 都不動；UI 不得顯示假成功。

外部手改 `settings.json` 不做 hot reload。重啟後從最後一次成功保存的版本恢復。`http_port` 即使經由 `PUT /settings` 寫入，也不會改目前 process 的 listen port。

## Enablement and disable races

同一個 `enabled_providers` 清單同時控制收集與顯示。沒有「隱藏但仍收集」。

- 只有 enabled ID 能進入 snapshot／aggregate。
- 停用後：零新 I/O（不排程、不讀 session、不發 request、不建子程序）。
- 已送出的工作無法撤回；必須 bounded cancellation，並以 generation fencing 丟棄晚到結果。
- off→on 不得接續停用前那筆 in-flight 工作。
- last-good 可留在內部 cache，但 disabled 期間不得輸出、也不得刷新年齡。`collected_at` 仍是資料年齡。
- 啟用但未安裝／未登入仍是 `unavailable`，不得自動取消勾選。

One-shot CLI `python -m agent_meter --live` 仍收集全部已整合 adapter；空的 desktop `enabled_providers` 不得回寫去改 CLI 預設。

## Endpoints

本批只 bind `127.0.0.1`。UI 與 API 同源；settings write 與 manual refresh 是這個同源 UI 的例外寫入能力，不是 LAN 開放。Host／Origin／anti-CSRF 細節見 [`http-api.md`](http-api.md)。不得放寬成 wildcard CORS 或非 loopback bind。anti-CSRF token 不是登入認證，也不能防 same-user malware。

### GET /settings

- 首次安裝或缺檔：200，空清單、`revision=0`。
- 損壞／未知版本／權限拒絕：error envelope，`error.code=config_error`。不得改回傳成空清單。

### PUT /settings

Body：`expected_revision` + `enabled_providers`，可選 `http_port`。成功回新 settings document。省略 `http_port` 保留已存埠；`null` 清除覆寫。埠號變更需重啟才 listen。CAS mismatch：409 `revision_conflict`。驗證失敗：422 `invalid_request`。body 過大：413 `payload_too_large`。非 JSON：415 `unsupported_media_type`。Host／Origin／CSRF 失敗：403 `forbidden`。save 失敗：503 `save_failed`。

### POST /refresh

同源 UI 以與 `PUT /settings` 相同的防偽造檢查觸發立即更新。只收集已啟用的 Codex／Cursor；Claude 維持被動 mailbox。冷卻 60 秒，剩餘秒數放在 refresh v1 的 `retry_after_seconds`。已在收集中的 provider 不重複 dispatch。手動更新會再試一次，不論上次錯誤是否 retryable；自動 poll 退避不變。收集失敗時保留 last-good。細節與 HTTP 對應見 [`http-api.md`](http-api.md)。

### GET /health

一律表示 process 活著，不能只憑 HTTP 200 宣稱 provider 健康。body `state`：

- `idle`：設定可讀且沒有任何 enabled provider。
- `ready`：設定可讀且至少啟用一個 provider（snapshot 是否就緒不在這裡表示）。
- `degraded`：設定無法使用（`config_error`）或 cache 無法使用（`cache_error`）。

只含白名單 metadata：`state`、optional `error`，以及 optional `collecting`。`collecting=true` 表示已啟用的 Codex／Cursor 正在收集或已到期待收集。idle 時省略或為 false。這不是 provider 額度健康。

### GET /usage

成功產生 schema-valid snapshot 時仍是 200，即使 top-level `status` 是 `partial` 或 `error`。下列情況不得回 snapshot，改回 503 與 error envelope：

| `error.code` | 何時 |
| --- | --- |
| `no_enabled_providers` | 設定可讀且 `enabled_providers=[]` |
| `snapshot_not_ready` | 已啟用，但還沒有涵蓋整個 active set 的 snapshot |
| `snapshot_unavailable` | 設定損壞，或內部無法產生任何有效 snapshot |

`config_error` 不得偽裝成 `no_enabled_providers`。

### GET /accounts

本機 Dashboard 專用。成功一律 200 與 accounts v1。沒有可顯示帳號時回空 `accounts` map，不因此讓 `/usage` 失敗。投影本身失敗時回 500，不得假裝成空帳號清單。只投影目前 enabled provider；停用後該 provider 的帳號必須立刻從回應消失。細節見 [`http-api.md`](http-api.md)。

## Polling

實作於 `src/agent_meter/collector_service.py`。節奏數字在 `service_policy.py`。

- Codex：啟用後立刻收一次，之後每 300 秒、timeout 20 秒。Cursor：每 900 秒、timeout 30 秒。同 provider single-flight，不堆積錯過的 tick。
- 失敗後下次 retry：Codex 退避 300 → 600 → 900 秒；Cursor 退避 900 → 1800 → 2700 秒。一次 job 內不無限 retry。
- `login_unusable` 不自動重試。背景停止再收集該 provider。使用者重新啟用該 provider、重新啟動服務，或按手動立即更新時，會再試一次。手動立即更新不把自動 poll 重新打開。Dashboard 以 GET /health 的 `collecting` 判斷這次手動收集是否結束，即使 GET /usage fingerprint 沒變。
- `auth_expired` 與其他可能恢復的失敗（含 `not_authenticated`、`timeout`、`network`）維持上述退避。Adapter 的 `retryable` 仍表示「立刻重送同一請求是否有意義」，與常駐 poller 是否稍後再收集分開。
- 手動立即更新可在退避等待期間再收集一次，但不改變上述自動退避數字。冷卻 60 秒只限制手動更新，不改變 Codex 300 秒、Cursor 900 秒自動週期。
- `stale_after_seconds` 預設 900，沿用既有 freshness 邊界。Cursor 覆寫為 2700，避免 15 分鐘週期的正常資料被標成過期。
- Claude 是 event-driven mailbox，不套用這個 poller。
- GET /usage 只讀已產生的投影並重算 age，不觸發 provider request。

## Fallback summary

| 情況 | GET /settings | PUT /settings | GET /health | GET /usage |
| --- | --- | --- | --- | --- |
| 首次安裝／全部停用 | 200 空清單 | CAS 成功可寫入 | `idle` | 503 `no_enabled_providers` |
| 已啟用、snapshot 未齊 | 200 | CAS | `ready` | 503 `snapshot_not_ready` |
| 內部無法產生 snapshot | 200 | CAS | `ready` | 503 `snapshot_unavailable` |
| 設定損壞 | 503/error `config_error` | 拒絕寫入 | `degraded` + `config_error` | 503 `snapshot_unavailable` |
| cache 損壞或 save 失敗 | 200 | CAS | `degraded` + `cache_error` | memory last-good 或 `snapshot_not_ready` |
| CAS mismatch | — | `revision_conflict`，不寫檔 | 不變 | 不變 |
| atomic save 失敗 | 舊 document | `save_failed`，runtime 不變 | 不變 | 不變 |
