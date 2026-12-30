# 0007. Unusable login is a distinct error and is not auto-retried

## Status

Accepted

## Context

Desktop MVP 第一次接上真實 Cursor 帳號時，本機 `cursorAuth/accessToken` 已是 `cursor-safe-storage` 開頭的加密內容。Adapter 仍把它當 Bearer token 送出，上游回 401 後被標成 `auth_expired`。畫面又把 `not_authenticated` 與 `auth_expired` 顯示成同一句「尚未在本機登入」，並重複英文 `error.message`。

既有 failure taxonomy 沒有能誠實描述「登入資料讀得到但格式無法使用」的類別。常駐 poller 也不看失敗種類：即使 adapter 標 `retryable=false`，仍每 5～15 分鐘再收集一次。加密格式不會因為等待而變好。

本決策不解密 Cursor 登入資料，也不讀鑰匙圈。如何重新接上加密 session 留給後續研究。

## Decision

- 新增 usage error category `login_unusable`。Schema 仍是 v0.1；這是 additive enum。
- Cursor adapter 只檢查登入資料格式：`cursor-safe-storage` 前綴，或不能當 HTTP header 值。命中時不送 request，回 `login_unusable`，`retryable=false`。
- 不得把這種失敗標成 `not_authenticated` 或 `auth_expired`。
- 常駐 poller 對 `login_unusable` 停止自動收集。重新啟用該 provider，或重新啟動服務時，再試一次。手動立即更新（ADR 0009）也會再試一次；這不恢復自動 poll。
- `auth_expired` 與其他可能恢復的失敗維持 300 → 600 → 900 秒退避。
- Adapter `retryable` 仍表示立刻重送同一請求是否有意義，不直接等於 poller 是否稍後再收集。
- Dashboard 依 category 顯示各自的繁體中文說明與下一步，不再畫出後端英文 `error.message`。
- 手動立即更新若結果仍相同，Dashboard 以 GET /health `collecting` 判斷收集結束，避免卡在「更新中」。

## Consequences

- 舊 consumer 若寫死 category 清單，需要認得 `login_unusable`。未知 category 應安全略過，不得 crash。
- 使用者若在服務仍在跑時修好 Cursor 登入格式，需要重新啟用 Cursor、重啟服務，或按手動立即更新，才會再收集。
- 解密與 Keychain 讀取仍不在本 adapter 範圍。
