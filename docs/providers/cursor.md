# Cursor Adapter Contract

## Purpose and non-goals

取得 Cursor 個人方案的 Cursor Models、Other Models 與 billing-cycle usage。這是 unofficial adapter；不得把 Team／Enterprise Admin API 當成個人方案 contract，也不得使用 browser scraping。

## Data source and stability

- Connect RPC：`DashboardService/GetCurrentPeriodUsage`。
- Source ID：`cursor_dashboard_connect_rpc`。
- Parser entry：`agent_meter.providers.cursor.collect_period_usage`。這個函式只吃已解碼的 JSON，不讀 login state、不組 request、不發 network。
- `planUsage.autoPercentUsed` → `cursor_models` quota meter。
- `planUsage.apiPercentUsed` → `other_models` quota meter。
- 頂層 `billingCycleEnd` → 有產出的 meter 共用的 `reset_at`。
- Upstream billing cycle timestamp 是 milliseconds；normalized contract 一律轉為 Unix seconds（整數除以 1000）。小於 `10_000_000_000` 的值看起來像秒，省略 `reset_at`，不除成 1970。

因為不是 official public Individual Usage API，任何 Cursor upgrade 都可能改變 endpoint、headers 或 response shape。

## Authentication boundary

- Adapter 只讀使用 Cursor 已登入的 local state。
- macOS state 在 `~/Library/Application Support/Cursor/User/globalStorage/`：`state.vscdb` 的 `cursorAuth/accessToken`，以及 `storage.json` 的 `telemetry.machineId`／`telemetry.macMachineId`。
- `state.vscdb` 以 SQLite `mode=ro` 開啟。Adapter 不寫 Cursor 設定，也不 refresh token。
- Access token、machine identifier 與 checksum 只存在 `cursor_rpc.build_request` 到 transport 送出這段。`PreparedRequest` 的 repr 會遮住 headers。
- Client version 預設讀 `/Applications/Cursor.app/Contents/Resources/app/package.json` 的 `version`。Tests 可注入。
- 不得 log、cache、fixture 或回傳 token、machine id、checksum 或 raw response。
- 本機 Dashboard 可另外唯讀 `state.vscdb` 的 `cursorAuth/cachedEmail`。只有通過嚴格明文 email 驗證的值才能顯示；加密、二進位或非單一 email 格式一律省略，不報錯。用量失敗時仍可顯示讀得到的帳號。帳號不得進入 usage snapshot、cache 或 log。見 [`../adr/0008-local-account-display-privacy.md`](../adr/0008-local-account-display-privacy.md)。
- Token refresh 若會修改 Cursor-owned state，必須由獨立 task 明確授權。v0.1 不呼叫 refresh endpoint；401 回傳 `auth_expired`，local files 維持原樣。
- Cursor IDE 關閉時，只要既有 local session 有效，adapter 應仍可運作。

## Command

- Library entry：`agent_meter.providers.cursor.collect`。
- CLI：`python -m agent_meter.providers.cursor --live`。沒有 `--live` 時不得讀 local state，也不得發 request，exit `2`。
- Connect RPC：`POST https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage`，body `{}`。
- Checksum header 目前依 feasibility record：`00000000` + machineId + `/` + macMachineId。
- Redirect 不跟隨，避免把 `Authorization` 送到另一個 host。
- Deadline 預設 10 秒，涵蓋 connect 與 body read 的整體 monotonic 時限，不只是 socket inactivity timeout。Body 用 `read1`，在每個 available chunk 之間重算剩餘時間；不得用會內部多次 socket read 的 `HTTPResponse.read(size)`。`deadline_seconds <= 0` 直接回 `timeout`，不送 request。`TimeoutError` 與 `URLError` 包住的 `TimeoutError` 都對成 `timeout`，不得誤判成 `network`。
- Token、machine id、client version 必須能以 latin-1 放進 HTTP header。無法編碼的字元在組 request 前拒絕，不得讓 `UnicodeEncodeError` 離開 adapter。
- 若 `cursorAuth/accessToken` 以 `cursor-safe-storage` 開頭，視為加密格式。Adapter 只檢查這個前綴，不解密、不讀鑰匙圈、不把該值送出，也不記錄前綴以外的內容或長度。

## Field behavior

- `remaining_percentage = 100 - percentUsed`。
- 兩個 quota pool 分開判斷。Percentage 缺失、非數字、boolean、NaN/Inf 或超出 0–100 時，省略該 pool，不 clamp、不補 0。
- 至少一個 quota pool 合法即為 success。兩個都不合法時回傳 `malformed_response`，即使 on-demand spend 有值。
- `autoSpend`、`autoLimit`、`apiSpend`、`apiLimit` 是 optional included-pool cents。v0.1 不把它們放進 percent quota meter，避免把金額混進 percentage unit。欄位存在或缺失都不改變 success。
- On-demand 來自 `spendLimitUsage.individualUsed` / `individualLimit` / `individualRemaining`，單位是 cents。Normalized `on_demand` spend meter 使用 USD major units：cents / 100。
- `individualUsed` 缺失時省略整個 spend meter。`0` cents 是真實的 0，仍產出 meter。`individualLimit` 小於等於 0 時省略 `limit`。
- 非整百且大到無法轉成 float 的 cents 視為無法安全轉換：`individualUsed` 省略整顆 spend meter，`individualLimit`／`individualRemaining` 只省略該欄位。不得讓這個轉換例外中斷合法 quota meters。

## Failure mapping

- Cursor local state 不存在 → `not_installed`。
- 沒有 login state → `not_authenticated`。
- 登入資料存在但加密或以其他格式無法使用 → `login_unusable`，不送 request，常駐服務不自動重試。重新啟用、重啟服務，或手動立即更新時會再試一次。
- 401／明確 token expiry → `auth_expired`。
- Deadline exceeded → `timeout`。
- DNS／connection failure → `network`。
- HTTP 401 → `auth_expired`。Adapter `retryable=false`；常駐服務仍以 300 → 600 → 900 秒退避再收集，因為使用者可能重新登入。
- HTTP 5xx → `upstream`，`retryable=true`。其他 non-200（含 4xx）→ `upstream`，`retryable=false`。Production client 與 injected transport 共用這個對應。
- JSON 必須是單一 RFC 8259 value。超大整數、過深巢狀、`NaN`／`Infinity`、trailing data 都是 `malformed_response`；`storage.json` 與 client version 的同類失敗回 `not_installed`。不得把解析例外傳出 adapter。

Last-good fallback 由 orchestrator 負責；Cursor schema/auth 失敗不得影響 Codex 或 Claude。

## Offline fixtures

Sanitized fixtures 在 `tests/fixtures/providers/cursor/`。`happy.json` 植入 fake secret，用來證明 output 不會回顯 email、token、machine id、`autoSpend` 或 raw envelope。Parser tests 不讀 Cursor local state，也不呼叫 Connect RPC。

## Manual smoke test

1. 確認本機已登入 Cursor。`--live` 會唯讀 local session，並對 `api2.cursor.sh` 發出 `GetCurrentPeriodUsage`。不會 refresh token，也不會寫 Cursor 設定。
2. 執行：

```bash
uv run --locked python -m agent_meter.providers.cursor --live
```

3. stderr 應說明 read-only／不 refresh。stdout 只應是 normalized dump。
4. 與 Cursor Settings 的 Usage／Spending 比對：quota remaining 允許 1 percentage point 以內的 rounding 差；on-demand 有顯示時比對 USD 金額。
5. 關閉 Cursor IDE 後重試一次；只要 local session 仍在，應仍可取值。
6. 確認 stdout、stderr 與任何 exception 都不含 token、machine ID、checksum 或 raw response。

## Manual smoke test record

- 日期：2026-09-29。Command：`uv run --locked python -m agent_meter.providers.cursor --live`。
- Cursor IDE 開啟時：success。stderr 說明 read-only、不 refresh；stdout 僅 normalized dump。
- Cursor 完全關閉後，由外部 Terminal 再跑一次：success。沿用既有 local session，沒有額外 OAuth。
- 兩次 Cursor Models remaining 約 69.8%，Other Models remaining 100%，與 Settings Usage 差在 1 percentage point 以內。
- 兩次都省略 `reset_at` 與 on-demand spend。stdout／stderr 未出現 token、machine id、checksum 或 raw upstream body。

## Upgrade signals

- Connect RPC endpoint/method not found。
- Required client headers 改變。
- `autoPercentUsed`／`apiPercentUsed` 改名或移動。
- Billing cycle timestamp 單位改變。
- Cursor client storage format 或 token lifecycle 改變。
