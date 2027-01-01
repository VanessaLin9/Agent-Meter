# macOS Window App Contract

本檔定義 macOS 視窗 app 如何顯示既有 Dashboard，以及它和 loopback Collector 的生命週期關係。HTTP bind、Host 與安全標頭仍以 [`http-api.md`](http-api.md) 為準。

## Ownership

| Concern | Owner |
| --- | --- |
| 單實例、沿用或啟動服務、關閉清理 | `src/agent_meter/macos_lifecycle.py` |
| 視窗與 pywebview | `src/agent_meter/macos_app.py` |
| 小卡內容與排版 | `src/agent_meter/assets/dashboard/mini.js`、`src/agent_meter/assets/mini.css` |
| 本機 `.app` 啟動器 | `scripts/build-macos-app.sh` |
| Collector / HTTP | 既有 `service.py` 與 loopback API |

## Invariants

- 視窗只載入 `http://127.0.0.1:<port>/`。port 與服務使用同一套解析：`AGENT_METER_PORT` > settings `http_port` > 預設 `8797`。啟動器不得寫死埠號。
- 預設視窗 208×176，最小 160×96，可從邊緣和角落縮放。沒有標題列，也沒有關閉按鈕；用 Cmd+W 或 Cmd+Q 關閉。
- 視窗預設浮在其他視窗上面。
- 按住卡片可移動視窗，使用 AppKit 原生拖曳，不透過 JS。邊緣 6 pt 留給縮放；移動不到 3 pt 仍算點擊。
- 視窗寬度在 30rem 以內或高度在 12rem 以內時顯示小卡，其他尺寸維持原本的 Dashboard。小卡沿用同一份 view model，不另外判斷額度規則。
- 不得傳 pywebview `js_api`，不開放 JS bridge。
- 同時只能有一個 macOS app 實例。鎖檔在 checkout 外的 runtime config 目錄，名稱 `macos-app.lock`。
- 沿用既有服務前，必須確認該 port 上的是 Agent Meter：`GET /health` 通過 health v1，且 `GET /` 含 `<title>Agent Meter</title>`。只看到 port 被占用不夠。
- 若 port 被其他服務占用，app 拒絕啟動，也不停止那個服務。
- 若 port 空著，app 啟動 `python -m agent_meter.service --parent-stdin` 子程序，並以 stdin pipe 連到該子程序。子程序環境使用 allowlist，不繼承完整 parent environment。傳給子程序的 `AGENT_METER_PORT` 必須是這次已解析的 listen port，不得把預設值當成環境變數覆寫而蓋掉進階設定。
- 只有帶 `--parent-stdin` 的服務會在 stdin EOF 時走 bounded shutdown。獨立執行的 `python -m agent_meter.service` 不監看 stdin，即使啟動器把 stdin 接成 pipe。
- 結束 app（含關閉視窗、Cmd+Q、Dock Quit）、收到 SIGINT／SIGTERM、啟動失敗、或 app 行程結束導致 pipe 關閉時，只停止這次由它啟動的服務。正常停止只觸發一次 graceful shutdown：關掉 parent stdin pipe，逾時再 SIGKILL。服務的 SIGTERM 必須跑完 Collector `finally`／`stop()`，重複 SIGTERM 不得打斷這段清理，才能清掉另開 process group 的 Codex／Cursor／Claude 子程序。沿用中的既有 Collector 繼續跑。
- 服務仍只 bind `127.0.0.1`。

## Mini card

| 可用空間 | 顯示內容 |
| --- | --- |
| 很小 | 名稱、剩餘百分比、進度條 |
| 小（208×176） | 再加剩最少的額度種類與重置時間 |
| 矮而寬（約 430×96） | 各服務並排，內容同「小」 |
| 中（260×336） | 所有額度、更新時間、「立即更新」 |
| 大（320×410） | 再加帳號、完整提示與「設定」 |

- 切換點以字級（em）計算，所以文字放大時會減少內容，不會重疊。
- 每個服務只用剩最少的額度當主要數字；服務順序固定為 Codex、Cursor、Claude。
- 額度偏低（20% 以下，含 20%）時，名稱、數字、進度條變色，並加上有文字標籤的警示圖示。
- 沒有百分比時顯示「—」，不得顯示成 0%。
- Collector 離線時保留上次的數字，並顯示最舊一筆資料的時間。單一服務過期或無法取得時，只改變那一列。
- 尚未啟用任何服務，或設定無法讀取時，任何尺寸都直接顯示設定。
- Cursor 只有 UTC 重置日期：小尺寸只寫日期，中、大尺寸標示 UTC，不補時刻或倒數。

## Non-goals

簽章、公證、開機自動啟動、選單列、自動更新、正式安裝包。Linux CI 不安裝 pywebview。
