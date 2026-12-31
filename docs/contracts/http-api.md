# Loopback HTTP API Contract

Machine-readable sources:

- [`../../schemas/usage-v0.1.schema.json`](../../schemas/usage-v0.1.schema.json)
- [`../../schemas/settings-v1.schema.json`](../../schemas/settings-v1.schema.json)
- [`../../schemas/settings-write-v1.schema.json`](../../schemas/settings-write-v1.schema.json)
- [`../../schemas/health-v1.schema.json`](../../schemas/health-v1.schema.json)
- [`../../schemas/error-v1.schema.json`](../../schemas/error-v1.schema.json)
- [`../../schemas/bootstrap-v1.schema.json`](../../schemas/bootstrap-v1.schema.json)
- [`../../schemas/accounts-v1.schema.json`](../../schemas/accounts-v1.schema.json)
- [`../../schemas/refresh-v1.schema.json`](../../schemas/refresh-v1.schema.json)
- [`../../schemas/refresh-write-v1.schema.json`](../../schemas/refresh-write-v1.schema.json)

DTO 欄位與三種 GET /usage 503 仍以 [`desktop-service.md`](desktop-service.md) 為準。本檔定義 B2-04 的 bind、Host／Origin、anti-CSRF、安全標頭與 static assets。

## Bind and process

- Listen host 固定 `127.0.0.1`。拒絕 `0.0.0.0`、`::`、LAN 位址與 hostname bind。
- Port 是非敏感設定。解析優先順序：`AGENT_METER_PORT` > settings `http_port` > 預設 `8797`。空的環境變數視為未設定。非法環境變數拒絕啟動，不改用其他埠。settings 損壞時忽略已存埠，改走預設（除非環境變數已指定），process 仍以 degraded 啟動。
- 單一 uvicorn worker；禁止 reload 與多 worker，避免重複啟動 Collector。
- loopback **不是**認證。它只降低遠端暴露。
- 文件化啟動命令是 `python -m agent_meter.service`；checkout 內用 `uv run --locked python -m agent_meter.service`。可選 `--open-browser` 只在 loopback port 開始 listen 後打開本機 Dashboard。
- 預設不啟用 provider、不自動 login、不讀 credential、不改系統 auto-start。
- Port 占用回固定訊息 `HTTP port is already in use`。同一 runtime 的第二個 instance 回 `Collector service is already running`。這些 CLI 錯誤不得含 errno 原文或本機路徑。

## Trust boundary checks

Middleware 必須在任何 handler side effect 之前檢查：

1. `Host` 只能是 `127.0.0.1`、`localhost` 或 `[::1]`，且 port 等於實際 listen port。拒絕外部 Host 與 DNS rebinding。
2. 若請求帶 `Origin`，必須是對應的 `http://` loopback origin。拒絕 `Origin: null` 與異源。
3. 所有 read（含 `/usage`、`/health`、`/settings`、`/bootstrap`、`/accounts`、static）都做 Host 檢查。
4. 不啟用 CORS，更不得使用 wildcard `Access-Control-Allow-Origin`。CORS 不是 CSRF 防禦。
5. `GET /accounts` 另外檢查 Fetch Metadata：若帶 `Sec-Fetch-Site`，只接受 `same-origin` 或 `none`。`cross-site` 與 `same-site` 一律 403，避免其他網站讀到帳號標籤。

## Endpoints

| Method | Path | 成功 | 說明 |
| --- | --- | --- | --- |
| GET | `/usage` | 200 usage v0.1 | 只讀投影。`ok`／`partial`／`error` 都是 200。三種 503 見 desktop-service。輸出前再驗證，不得送半份 JSON。 |
| GET | `/health` | 200 health v1 | `idle`／`ready`／`degraded`。HTTP 200 只代表 process 活著。cache 落地失敗可 `degraded`，但仍提供有效 snapshot。optional `collecting` 表示 Codex／Cursor 正在收集或已到期待收集。 |
| GET | `/settings` | 200 settings v1 | 首次安裝空清單。損壞為 503 `config_error`。 |
| PUT | `/settings` | 200 settings v1 | 見下方寫入規則。 |
| POST | `/refresh` | 200 refresh v1 | 見下方立即更新規則。 |
| GET | `/bootstrap` | 200 bootstrap v1 | 同源 UI 取得記憶體中的 anti-CSRF token。 |
| GET | `/accounts` | 200 accounts v1 | 本機 Dashboard 專用。只含目前啟用 provider 的最少帳號標籤。不得出現在 `/usage`、`/health`、`/settings`、`/bootstrap`。回應必須 `Cache-Control: no-store`。投影失敗回 500，不得假裝成空清單。 |
| GET | `/`、`/assets/*` | package assets | 同源本機 Dashboard（HTML／CSS／ES modules）。 |

GET 不得觸發 upstream collection。多個 browser tab 重複 GET 不得增加 provider 呼叫。慢 provider 不得阻塞 API。`POST /refresh` 只排程收集，不等待 provider 結束。

關閉 `/docs`、`/redoc`、`/openapi.json`。

## PUT /settings

寫入是同源 UI 的例外能力，不是 LAN 開放。CLI 本批不透過此端點寫設定；內部直接呼叫 settings service。

必要條件，缺一即拒絕且 runtime／disk 不變：

- `Host` 通過 allowlist
- `Origin` 存在且為同源 loopback origin（缺 Origin 也拒絕）
- `Content-Type: application/json`
- header `X-Agent-Meter-CSRF` 等於本次 process 啟動時產生的 token
- body ≤ 16 KiB
- body 通過 settings-write v1：必要欄位是 `expected_revision` 與已知 `enabled_providers`；可選 `http_port`（1–65535 的整數，或 `null` 表示清除覆寫）

| 情況 | HTTP | `error.code` |
| --- | --- | --- |
| Host／Origin／CSRF 失敗 | 403 | `forbidden` |
| 非 JSON Content-Type | 415 | `unsupported_media_type` |
| body 過大 | 413 | `payload_too_large` |
| 未知欄位／未知 provider／型別錯誤 | 422 | `invalid_request` |
| CAS 衝突 | 409 | `revision_conflict` |
| 寫入失敗 | 503 | `save_failed` |
| 設定檔損壞 | 503 | `config_error` |

錯誤 body 只有固定 `code`／`message`。不得回顯 Pydantic input、traceback、token 或本機路徑。persist 失敗不得回假成功。

## POST /refresh

立即更新是同源 UI 的第二個寫入能力。保護條件與 `PUT /settings` 相同：Host allowlist、必須帶同源 Origin、`Content-Type: application/json`、`X-Agent-Meter-CSRF`、body ≤ 16 KiB。缺一即拒絕，且不得開始收集。

Body 必須是空 JSON object `{}`。未知欄位或非 object 回 422 `invalid_request`。

成功一律 200 與 refresh v1：

| `status` | 意義 |
| --- | --- |
| `started` | 至少一個已啟用的 Codex／Cursor 被排成立刻收集。`providers` 列出這些 ID。`retry_after_seconds` 為 60。 |
| `in_progress` | 已啟用的主動輪詢 provider 都已在收集中，沒有發出第二個請求。 |
| `cooldown` | 距上次接受的立即更新未滿 60 秒。`retry_after_seconds` 是剩餘整秒。不收集。 |
| `idle` | 沒有已啟用的 Codex／Cursor。Claude 即使已啟用也不主動查詢。不開始冷卻。 |

只更新已啟用的 Codex 與 Cursor。同一 provider 同時最多一個 in-flight job。手動更新不論上一次錯誤是否 retryable，都會再收集一次；自動重試／退避策略不變。失敗時仍走既有 last-good merge，不得清掉上次成功資料。

| 情況 | HTTP | `error.code` |
| --- | --- | --- |
| Host／Origin／CSRF 失敗 | 403 | `forbidden` |
| 非 JSON Content-Type | 415 | `unsupported_media_type` |
| body 過大 | 413 | `payload_too_large` |
| 未知欄位／非 object | 422 | `invalid_request` |
| 設定檔損壞 | 503 | `config_error` |
| service 未執行 | 503 | `snapshot_unavailable` |

## Anti-CSRF token

- 每次 process 啟動以密碼學安全亂數產生，只放記憶體。
- 同源 `GET /bootstrap` 提供給 UI。不得放進 URL、log、`localStorage` 或 Git。
- 此 token **不是**使用者登入憑證，也**不是**防 same-user malware 的認證。同一使用者下的惡意程式若能讀 loopback 回應，就能取得 token。它要擋的是惡意網頁對 loopback 的跨站寫入。

## Browser headers and static files

同源頁面不得載入外部 script／font／CDN。回應加上：

- `Content-Security-Policy`：`default-src 'self'`，`frame-ancestors 'none'`
- `X-Content-Type-Options: nosniff`
- `Cache-Control: no-store`（含 runtime JSON 與 bootstrap）

Static mount 只提供 `agent_meter` package 內 `assets/`。不得提供 Git checkout 或 runtime 目錄。解碼後的 `..` 與 symlink 逃逸一律拒絕。Wheel 必須包含這些 static assets 與 public JSON Schema 副本（`agent_meter/schemas/`），啟動不得依賴 Git checkout 或目前工作目錄。

## Ownership

- Bind policy：`src/agent_meter/http_config.py`
- Host／Origin／CSRF／安全標頭：`src/agent_meter/http_security.py`
- FastAPI handlers：`src/agent_meter/http_api.py`
- In-memory account labels：`src/agent_meter/account.py`
- uvicorn runner：`src/agent_meter/http_server.py`
- Process entry：`src/agent_meter/service.py`
- Collector lifecycle／fallback：`src/agent_meter/collector_service.py`
