# Desktop 操作說明

這份文件說明如何在本機啟動、使用、停止 Agent Meter Desktop MVP。它不取代 [`contracts/`](contracts/README.md) 的 machine-readable 契約。

Desktop 功能可以離線啟動與操作。原本 v0.1 release gate 仍包含 24 小時真實 soak、Claude live cross-check 與 ESP32；那些項目未驗證前，不能宣告整體 release 完成。

## 啟動

Checkout 內：

```bash
uv run --locked python -m agent_meter.service
```

可選：啟動後打開瀏覽器。

```bash
uv run --locked python -m agent_meter.service --open-browser
```

已安裝 wheel 時：

```bash
python -m agent_meter.service
```

預設：

- 只 bind `127.0.0.1`；沒有環境變數或進階設定時埠號是 `8797`
- 全部 provider 關閉
- 不自動 login、不讀 credential
- 不改 LaunchAgent 或其他系統 auto-start

Port 解析優先順序：`AGENT_METER_PORT` > Dashboard「進階設定」的埠號 > 預設 `8797`。進階設定寫入既有 `settings.json`（權限 `0600`），驗證範圍 1–65535；留空表示清除覆寫。儲存後需重新啟動服務才會 listen 新埠。不要把 bind host 改成 `0.0.0.0` 或區網位址。埠被占用時會顯示 `HTTP port is already in use`，不會自動改用其他埠。

瀏覽器開啟 `http://127.0.0.1:8797`（若已改埠，改開實際埠號）。

## 首次勾選

1. 啟動 service。
2. 打開 Dashboard。
3. 只勾選這台主機已經自行登入、且你要收集的 provider。
4. 按「儲存」。

啟用後，service 才會對已勾選的 provider 做收集。沒勾選的 provider 不會出現在畫面上，也不會發新的 I/O。若讀得到，卡片標題下會顯示目前登入帳號；可用「隱藏帳號」方便分享畫面。這個開關重新整理後會恢復顯示。

若已啟用 Codex 或 Cursor，可按「立即更新」馬上再收集一次。60 秒內再按會提示還要等多久。Claude Code 仍只接收 status-line 資料，不會因為這個按鈕被主動查詢。

Codex 是 optional：需要 `codex` 在 `PATH`。沒安裝時，啟用後會顯示 unavailable，不會自動取消勾選。

Cursor 使用這台主機上已登入的 Cursor CLI `/usage`，且為非官方資料來源。Agent Meter 不讀 Cursor 登入資料。

Claude Code 不會被輪詢。啟用後還要手動接 status-line，見下方。

## 關閉 provider

在 Dashboard 取消勾選後按儲存。該 provider 會立刻離開畫面，之後不再排新工作。已送出的收集無法撤回，但晚到結果不會寫回。該 provider 的記憶體帳號標籤也會立刻清除。

全部取消勾選後，health 為 `idle`，`GET /usage` 回 `no_enabled_providers`。

## Settings 與 cache 位置

路徑寫成使用者目錄符號，不要把這些檔複製進 Git：

| 用途 | 位置 |
| --- | --- |
| settings | `~/Library/Application Support/Agent Meter/settings.json` |
| snapshot cache | `~/Library/Caches/Agent Meter/snapshots/` |
| Claude mailbox | `~/Library/Caches/Agent Meter/mailbox/` |

每台主機各自保存自己的 runtime 檔。不要從另一台電腦複製 token、session 或 cache 來「共用登入」。

## 停止與 restart

- 停止：在啟動 service 的終端按 Ctrl+C，或對該 process 送 SIGTERM。
- Restart：停止後再執行同一條啟動命令。Settings 與 last-good cache 會從上述目錄恢復。
- 外部手改 `settings.json` 不會 hot reload；要重啟才會讀到。在 Dashboard 儲存新埠號後，也要重啟才會改 listen port。

## Service 或瀏覽器離線

- Service 沒在跑：瀏覽器無法載入 Dashboard。先重新啟動 service。
- Service 在跑但收集失敗：Dashboard 會標示離線或保留 last-good，不會把失敗顯示成 0%。
- 單一 provider 失敗不會讓其他 provider 或整個 UI 停擺。

## 啟動錯誤

下列情況會得到固定、可理解、且不含本機路徑的錯誤：

| 情況 | 你會看到 |
| --- | --- |
| Port 已被占用 | `HTTP port is already in use` |
| 同一 runtime 已有 service | `Collector service is already running` |
| settings 損壞 | process 仍可啟動；health 為 `degraded` / `config_error`；stderr 有 `Settings could not be read` |
| bind 不是 loopback | `HTTP bind host must be 127.0.0.1` |

損壞的 settings 不會被自動改回「全部啟用」。修好或移走壞檔後再重啟。

## 各主機自行登入

Agent Meter 不提供 login UI，也不把 credential 放進 Git。

- 在要跑 Collector 的那台主機，分別完成 Codex、Cursor、Claude Code 自己的登入。
- 其他主機不能靠複製這個 repository 取得登入狀態。
- 預設啟動命令不會讀這些登入狀態。只有你在 Dashboard 勾選並儲存後，才會對已啟用的 provider 收集。

## Claude 手動接線與移除

Agent Meter **不會**自動修改 Claude 設定。細節與範例見 [`providers/claude.md`](providers/claude.md)。

1. 先啟動 service。
2. 在 Dashboard 啟用 Claude Code 並儲存。
3. 自行把 Claude Code 的 status-line command 指到 `python -m agent_meter.claude_bridge`（checkout 內可用文件中的 `uv run` 寫法）。
4. 移除時，把 Claude 設定改回原本的 status line，或刪除該段設定。停用 Agent Meter 的 Claude 後，bridge 會安全 no-op。

Claude live cross-check 仍待環境可用，offline fixture 通過不代表已完成 live 驗證。

## 非目標

這份 Desktop MVP 不處理 ESP32、LAN bind、device auth、auto-start、native installer 或 cloud deployment。
