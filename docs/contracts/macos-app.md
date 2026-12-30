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

- 視窗只載入 `http://127.0.0.1:<port>/`。預設 port 仍是 `8787`。
- 預設視窗約 380×560，可調整大小。
- 不得傳 pywebview `js_api`，不開放 JS bridge。
- 同時只能有一個 macOS app 實例。鎖檔在 checkout 外的 runtime config 目錄，名稱 `macos-app.lock`。
- 沿用既有服務前，必須確認該 port 上的是 Agent Meter：`GET /health` 通過 health v1，且 `GET /` 含 `<title>Agent Meter</title>`。只看到 port 被占用不夠。
- 若 port 被其他服務占用，app 拒絕啟動，也不停止那個服務。
- 若 port 空著，app 啟動 `python -m agent_meter.service` 子程序。子程序環境使用 allowlist，不繼承完整 parent environment。
- 結束 app、收到 SIGINT／SIGTERM、或啟動失敗時，只停止這次由它啟動的服務與其 process group。沿用中的既有 Collector 繼續跑。
- 服務仍只 bind `127.0.0.1`。

## Non-goals

簽章、公證、開機自動啟動、選單列、自動更新、正式安裝包。Linux CI 不安裝 pywebview。
