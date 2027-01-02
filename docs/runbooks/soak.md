# Soak runbook

長時間觀察用來確認 Desktop service 不會讓 job、child process、FD 或背景工作持續增加，讀取不會中斷，失敗退避有上限，重啟後能恢復。

報告必須分開寫：

- **simulated soak**：offline、fake provider 與 fake clock，或 idle process 的短 wall-clock 檢查
- **wall-clock soak**：真實經過的時間。24 小時真實 soak 需要使用者另行同意，並挑選要啟用的 provider

沒有同意就不要跑 24 小時 live soak，也不要讀 token 或呼叫上游。

## Simulated soak（可在 CI／本機重跑）

```bash
uv run --locked pytest tests/test_soak_simulation.py
```

這會：

- 用 fake clock 推進多個 poll interval
- 確認 `GET /usage` 在推進期間仍可讀
- 確認失敗退避不超過既有上限
- 確認 restart 後 last-good 能恢復
- 用 idle process 做數秒 wall-clock 讀取，證明預設全關時服務保持可讀

這不是 24 小時真實 soak。

## 可選：fixture／fake-provider 長時間觀察

若要在本機拉長 simulated 觀察，仍應使用 fake provider，不要啟用 live login。記錄 process 的：

- Collector 相關 thread 數
- child process 數（全關或 fake 模式應接近 0）
- FD 數
- `GET /health` 與 `GET /usage` 是否持續可讀

任何一項持續單調上升就停下來查，不要改口說已通過 24 小時 soak。

## 24 小時 wall-clock soak（pending，需同意）

開始前取得書面或明確口頭同意，並記下：

- 哪些 provider 被勾選
- 這台主機是否已自行登入
- 觀察開始與結束時間（用實際時鐘，事後補寫不算）

觀察期間每小時記錄一次模板欄位。中斷、重啟、provider 失敗都要照實寫。

記錄模板：[`templates/soak-24h-record.md`](templates/soak-24h-record.md)。

## 與 release gate 的關係

Desktop MVP 可以在 simulated soak 通過後交付離線啟動與操作。原本 v0.1 release gate 的 24 小時真實 soak、Claude live cross-check、ESP32 仍分開計算；未完成時保持 pending。Claude live cross-check 已於 2027-01-02 完成，見 [`../providers/claude.md`](../providers/claude.md#manual-smoke-test)。
