# macOS 視窗 app

這份說明如何在這台 Mac 建置並開啟 Agent Meter 小視窗。它不取代 [`contracts/macos-app.md`](contracts/macos-app.md)。瀏覽器開啟 `http://127.0.0.1:8797` 的方式仍然可用（若已改埠，改開實際埠號）。

## 建置

在 checkout 內：

```bash
uv sync --locked --group dev --extra macos
bash scripts/build-macos-app.sh
```

預設會寫入 `~/Applications/Agent Meter.app`。啟動器會讀取 bundle 內記錄的 checkout 路徑，並使用該目錄的 `.venv`。這是本機簡易啟動器，不是已簽章的正式安裝包。

可改輸出位置：

```bash
bash scripts/build-macos-app.sh "/path/to/Agent Meter.app"
```

## 開啟與結束

雙擊 `Agent Meter.app`，會出現一張 208×176 的小卡，預設浮在其他視窗上面，也會擋住底下的內容。

![小卡的三種大小](screenshots/macos-mini-card-light.png)

- 移動：按住卡片任何地方拖曳。
- 縮放：拖曳邊緣或角落，最小 160×96。拉大後依序出現所有額度、「立即更新」、帳號和「設定」。
- 設定：把視窗拉到約 320×410 以上，按「設定」；按「‹ 設定」回到用量。第一次使用、還沒啟用服務時，小卡會直接顯示設定。
- 關閉：按 Cmd+W 或 Cmd+Q。小卡沒有關閉按鈕。
- 視窗寬度超過約 480 時，恢復原本的 Dashboard 排版。

- app 與服務使用同一套埠解析：`AGENT_METER_PORT` > 進階設定 > 預設 `8797`。
- 若該埠還沒有服務，app 會啟動收集服務。
- 若該埠已經是 Agent Meter，app 直接沿用。
- 若該埠被其他程式占用，app 會拒絕開啟，也不會停掉那個程式。
- 同時只能開一個 Agent Meter 視窗。
- 關掉這次由 app 啟動的視窗，或用 Cmd+Q／Dock Quit 結束 app 時，會停止它啟動的服務。app 以 `--parent-stdin` 啟動服務；行程結束後，該服務會因 stdin pipe 關閉而停止。若只是沿用原本就在跑的服務，結束 app 不會停它。

服務仍只在 `127.0.0.1`。視窗不開放 JavaScript 與 Python 之間的 bridge。

從 Finder 雙擊時，macOS 給 app 的 `PATH` 通常只有 `/usr/bin:/bin:/usr/sbin:/sbin`。app 啟動服務時仍只複製 allowlist 裡的環境變數，並在原有 `PATH` 後面補上缺少的 `~/.local/bin`、`/opt/homebrew/bin`、`/usr/local/bin`（已存在則不重複）。因此裝在 `~/.local/bin` 的 standalone `codex` 也能被找到。這次不做 nvm 或其他 Node 安裝位置偵測。

## 之後再做

簽章與公證、開機自動啟動、選單列、自動更新，以及正式打包。
