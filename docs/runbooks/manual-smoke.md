# Manual smoke runbook

這份 runbook 只給**使用者明確同意之後**的本機手動檢查。預設 CI 與 `scripts/quality.sh` 都不跑 live provider。

執行前先確認：

- 你同意讀取哪一個 provider 的本機登入狀態
- 這次會不會對上游發出 request
- 不會把 raw response、token 或帳號資料寫進 Git、issue 或聊天

沒有同意就停在 offline／fake-provider 模式。不要因為這份文件存在就自動加 `--live`。

## Offline 可先做的檢查

這些步驟不讀 credential、不打上游：

1. 在乾淨暫存目錄或 wheel 安裝環境啟動 `python -m agent_meter.service`。
2. 打開 `http://127.0.0.1:8797`，確認 Dashboard 載入。
3. 不勾選任何 provider，確認 health 為 idle。
4. 儲存空清單後停止，再啟動，確認 settings 仍在。

記錄模板：[`templates/manual-smoke-record.md`](templates/manual-smoke-record.md)。

## Live smoke（需另行同意）

一次只檢查你同意的 provider。

### Codex

先決條件：這台主機已自行登入，且 `codex` 在 `PATH`。

1. 啟動 desktop service。
2. 只啟用 Codex。
3. 與 Codex 自己的用量畫面比對 remaining percentage 與 reset time，容許約定 rounding。
4. 不要保存 raw JSON-RPC。

也可手動：`uv run --locked python -m agent_meter.providers.codex --live`。

### Cursor

先決條件：這台主機的 Cursor CLI 已登入。這是非官方資料來源。需使用者同意後才執行。

1. 啟動 desktop service。
2. 只啟用 Cursor。
3. 與 CLI 自己的 `/usage` 比對 Auto／API 剩餘百分比與 UTC 重置日。
4. 確認沒有殘留這次啟動的 CLI 程序。
5. 不要保存原始終端機畫面、帳號或登入資料。

### Claude Code

你同意後：

1. 依 [`../providers/claude.md`](../providers/claude.md#登入) 確認 Claude Code 已登入。
2. 執行 `uv run --locked python -m agent_meter.providers.claude --live`。
3. 與 Claude 自己顯示的用量比對 5 小時、每週百分比與重置時間。
4. 確認沒有殘留這次啟動的 CLI 程序，也沒有新增對話紀錄。
5. 不要保存 CLI 原始輸出、帳號或登入資料。

## 完成後

把結果填進記錄模板。沒跑的項目標 `pending`，不要補造時間或證據。
