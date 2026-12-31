# Contract Index

這個目錄保存與程式碼一起版本化的實作契約。Notion 保存產品主計畫；此處只保存程式碼與 consumer 必須共同遵守、可由 review 或 tests 驗證的 invariant。

## Required reading

- [`usage-api.md`](usage-api.md)：normalized snapshot 與 HTTP semantics。
- [`settings.md`](settings.md)：provider enablement document、path layout、CAS 與權限。
- [`cache.md`](cache.md)：disk last-good envelope、重啟投影與 persistence fault。
- [`collector-service.md`](collector-service.md)：常駐 lifecycle、generation fencing、單實例鎖與排程。
- [`claude-mailbox.md`](claude-mailbox.md)：Claude status-line descriptor、latest-event mailbox 與 bridge I/O。
- [`desktop-service.md`](desktop-service.md)：GET/PUT DTO、三種 503、health state、停用 race。
- [`http-api.md`](http-api.md)：loopback bind、Host／Origin、anti-CSRF、安全標頭與 static assets。
- [`macos-app.md`](macos-app.md)：macOS 視窗 app 的啟動、沿用、單實例與關閉清理。
- [`provider-adapter.md`](provider-adapter.md)：adapter responsibility、result 與 failure taxonomy。
- [`security-and-testing.md`](security-and-testing.md)：credential boundary、redaction、fixtures 與 CI 規則。
- [`../desktop-operations.md`](../desktop-operations.md)：Desktop 啟動、停止、settings／cache 位置與手動接線。
- [`../runbooks/soak.md`](../runbooks/soak.md)：simulated soak 與 24h wall-clock soak 的分開記錄方式。
- [`../../schemas/usage-v0.1.schema.json`](../../schemas/usage-v0.1.schema.json)：GET /usage 200 contract。
- [`../../schemas/settings-v1.schema.json`](../../schemas/settings-v1.schema.json)：settings document。
- [`../../schemas/health-v1.schema.json`](../../schemas/health-v1.schema.json)：GET /health body。
- [`../../schemas/error-v1.schema.json`](../../schemas/error-v1.schema.json)：非 snapshot 的 HTTP error envelope。
- [`../../schemas/bootstrap-v1.schema.json`](../../schemas/bootstrap-v1.schema.json)：GET /bootstrap body。
- [`../../schemas/accounts-v1.schema.json`](../../schemas/accounts-v1.schema.json)：GET /accounts body。本機 Dashboard 專用，不得給 ESP32。
- [`../../schemas/refresh-v1.schema.json`](../../schemas/refresh-v1.schema.json)：POST /refresh body。
- [`../../schemas/refresh-write-v1.schema.json`](../../schemas/refresh-write-v1.schema.json)：POST /refresh 請求 body。
- [`../../schemas/cache-v1.schema.json`](../../schemas/cache-v1.schema.json)：disk cache envelope。
- [`../../schemas/claude-mailbox-descriptor-v1.schema.json`](../../schemas/claude-mailbox-descriptor-v1.schema.json)：Claude mailbox descriptor。
- [`../../schemas/claude-mailbox-event-v1.schema.json`](../../schemas/claude-mailbox-event-v1.schema.json)：Claude mailbox typed event。
- [`../architecture/overview.md`](../architecture/overview.md)：component boundaries 與 dependency direction。

## Change policy

- Contract 變更必須由 task 明確授權。
- Breaking change 必須更新 `schema_version`，並說明 consumer migration。
- Schema、文件、fixtures 與 tests 必須在同一個 change 中保持一致。
- Implementation convenience 不是單獨改變 contract 的理由。
- Notion 與 contract 衝突時，不得自行選一邊；先回報衝突並確認決策。
