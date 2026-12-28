# 0006. Desktop MVP starts from one loopback command and a self-contained wheel

## Status

Accepted

## Context

B2-03 到 B2-06 已分別完成 settings、cache、常駐 Collector、loopback API、Claude mailbox 與 Dashboard。若啟動仍依賴 Git checkout、目前工作目錄，或缺少固定錯誤訊息，clean install 無法當成 Desktop MVP 交付。

原本 v0.1 release gate 仍要求 24 小時真實 soak、Claude live cross-check 與 ESP32。那些驗證與 Desktop 離線可啟動是分開的。

## Decision

- 單一文件化啟動命令是 `python -m agent_meter.service`，checkout 內沿用 `uv run --locked`。
- 可選 `--open-browser` 只打開本機 loopback Dashboard。
- 預設 loopback、全 provider 關閉、不自動 login、不讀 credential、不改 auto-start。
- Wheel 包含 `assets/` 與 public JSON Schema 副本。Repo-root `schemas/` 仍是 committed source of truth。
- Port 衝突、第二 instance、settings 損壞使用固定且不含本機路徑的錯誤。
- Offline E2E 與 simulated soak 用 fake provider／clock，走真實 HTTP、UI assets 與 disk cache。
- 24 小時 wall-clock live soak 必須由使用者另行同意。

## Consequences

- 安裝後的 process 可以從任意 cwd 提供 Dashboard。
- CI 繼續完全 offline。Live smoke 與 24h soak 留在 runbook，未跑就標 pending。
- Desktop MVP 可交付，不代表整體 v0.1 release 完成。
