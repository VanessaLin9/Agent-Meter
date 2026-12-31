# macOS Window App Contract

本檔定義 macOS 視窗 app 如何顯示既有 Dashboard，以及它和 loopback Collector 的生命週期關係。HTTP bind、Host 與安全標頭仍以 [`http-api.md`](http-api.md) 為準。

## Ownership

| Concern | Owner |
| --- | --- |
| 單實例、沿用或啟動服務、關閉清理 | `src/agent_meter/macos_lifecycle.py` |
| 視窗與 pywebview | `src/agent_meter/macos_app.py` |
| 本機 `.app` 啟動器 | `scripts/build-macos-app.sh` |
| Collector / HTTP | 既有 `service.py` 與 loopback API |

## Invariants

- 視窗只載入 `http://127.0.0.1:<port>/`。port 與服務使用同一套解析：`AGENT_METER_PORT` > settings `http_port` > 預設 `8797`。啟動器不得寫死埠號。
- 預設視窗約 380×560，可調整大小。
- 不得傳 pywebview `js_api`，不開放 JS bridge。
- 同時只能有一個 macOS app 實例。鎖檔在 checkout 外的 runtime config 目錄，名稱 `macos-app.lock`。
- 沿用既有服務前，必須確認該 port 上的是 Agent Meter：`GET /health` 通過 health v1，且 `GET /` 含 `<title>Agent Meter</title>`。只看到 port 被占用不夠。
- 若 port 被其他服務占用，app 拒絕啟動，也不停止那個服務。
- 若 port 空著，app 啟動 `python -m agent_meter.service --parent-stdin` 子程序，並以 stdin pipe 連到該子程序。子程序環境使用 allowlist，不繼承完整 parent environment。傳給子程序的 `AGENT_METER_PORT` 必須是這次已解析的 listen port，不得把預設值當成環境變數覆寫而蓋掉進階設定。
- 只有帶 `--parent-stdin` 的服務會在 stdin EOF 時走 bounded shutdown。獨立執行的 `python -m agent_meter.service` 不監看 stdin，即使啟動器把 stdin 接成 pipe。
- 結束 app（含關閉視窗、Cmd+Q、Dock Quit）、收到 SIGINT／SIGTERM、啟動失敗、或 app 行程結束導致 pipe 關閉時，只停止這次由它啟動的服務。正常停止只觸發一次 graceful shutdown：關掉 parent stdin pipe，逾時再 SIGKILL。服務的 SIGTERM 必須跑完 Collector `finally`／`stop()`，重複 SIGTERM 不得打斷這段清理，才能清掉另開 process group 的 Codex／Cursor 子程序。沿用中的既有 Collector 繼續跑。
- 服務仍只 bind `127.0.0.1`。

## Non-goals

簽章、公證、開機自動啟動、選單列、自動更新、正式安裝包。Linux CI 不安裝 pywebview。
