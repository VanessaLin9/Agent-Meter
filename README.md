# Agent Meter

桌上型、always-on 的 AI agent usage dashboard。Local Collector 負責取得與統一 Cursor、Codex、Claude Code 的 quota；ESP32 + LCD 只負責讀取與顯示。

## Project plan

[Notion：Agent Usage Dashboard 實體顯示器前期研究與 Agent Meter v0.1 主計畫](https://app.notion.com/p/3cedf30cc71c81fba766c94890eb2ec1)

Notion 是專案目標、scope、milestones 與設計決策的唯一來源。實作 Agent 應唯讀參考；需要調整主計畫時，應回到 Notion 更新，不在 implementation PR 中修改專案方向。

Repository 只保存程式碼、測試、執行文件，以及實作所需的 API/schema contract。

## Collector development

Normalized usage models、aggregation／stale policy、Claude Code status-line adapter、Codex app-server adapter、Cursor CLI `/usage` adapter、一次收集三個 provider 的 orchestrator、desktop settings store、可重啟恢復的 disk cache、常駐 Collector scheduler、loopback HTTP API，以及同源本機 Dashboard 已落地。

預設不讀 credential、不發 live request。本機已登入且要產出 gitignore 的 `usage.json` 時才加 `--live`：

```bash
uv run --locked python -m agent_meter --live --output usage.json
```

`--live` 會啟動 Codex app-server，並用已登入的 Cursor CLI 查詢 `/usage`。Agent Meter 不讀 Cursor 登入資料。Codex provider 是 optional dependency，需要 `codex` 位於 `PATH`。Claude 是 event-driven status-line JSON，需另外提供檔案；沒給時 Claude 為 `unavailable`，其餘 provider 照常收集：

```bash
uv run --locked python -m agent_meter --live --claude-statusline path/to/statusline.json
```

stdout 是一份 schema-valid snapshot；diagnostics 在 stderr。產生的 `usage.json` 不得 commit。

常駐 Collector 讀 checkout 外的 settings／cache，並在 `127.0.0.1:8797` 提供同源 HTTP API。預設不啟用任何 provider，因此啟動時零 live I/O、不自動 login、不讀 credential，也不改系統 auto-start。瀏覽器開啟 `http://127.0.0.1:8797` 即可使用本機 Dashboard；首次使用時勾選 provider 後按儲存：

```bash
uv run --locked python -m agent_meter.service
```

若要啟動後自動打開本機 Dashboard：

```bash
uv run --locked python -m agent_meter.service --open-browser
```

從已建好的 wheel 安裝後，不必待在 Git checkout，也不依賴目前工作目錄：

```bash
python -m agent_meter.service
```

Port 解析優先順序是 `AGENT_METER_PORT` > Dashboard 進階設定的 `http_port` > 預設 `8797`。bind host 固定 `127.0.0.1`。進階設定可改埠號（1–65535），留空則回到預設；儲存後需重新啟動才會 listen 新埠。`GET /usage`、`GET /health`、`GET /settings` 只讀。同源頁面先 `GET /bootstrap` 取得記憶體中的 anti-CSRF token，再以 `PUT /settings` 寫入啟用清單與可選埠號，並可以 `POST /refresh` 立即更新已啟用的 Codex／Cursor。這個 token 不是登入認證，也不能防同一使用者下的惡意程式。SIGINT／SIGTERM 會做 bounded shutdown。同一 runtime 目錄不能同時跑兩個 instance。Port 被占用、第二個 instance、或 settings 損壞時，stderr／HTTP 會給固定且不含本機路徑的錯誤。占用時不會自動改用其他埠。

settings 在 `~/Library/Application Support/Agent Meter/`，cache 與 Claude mailbox 在 `~/Library/Caches/Agent Meter/`。停止服務用 Ctrl+C 或對該 process 送 SIGTERM；再執行同一條啟動命令即是 restart。完整首次勾選、關閉 provider、離線畫面、Claude 手動接線與移除、各主機自行登入，以及 optional Codex CLI 先決條件，見 [`docs/desktop-operations.md`](docs/desktop-operations.md)。長時間觀察步驟見 [`docs/runbooks/soak.md`](docs/runbooks/soak.md)；手動 smoke 見 [`docs/runbooks/manual-smoke.md`](docs/runbooks/manual-smoke.md)。Desktop MVP 可離線啟動，不代表原本 v0.1 release gate 已完成。

Claude ingest（stdin JSON → typed meters；diagnostics 在 stderr）：

```bash
uv run --locked python -m agent_meter.providers.claude < tests/fixtures/providers/claude/happy.json
```

Claude status-line bridge（獨立入口；stdout 空白；寫入 checkout 外 mailbox）。手動接線與移除方式見 [`docs/providers/claude.md`](docs/providers/claude.md)。不會自動改 Claude 設定：

```bash
uv run --locked python -m agent_meter.claude_bridge < tests/fixtures/providers/claude/happy.json
```

Codex collect 預設不啟動 live app-server。本機已登入時才可手動：

```bash
uv run --locked python -m agent_meter.providers.codex --live
```

Cursor collect 預設不啟動 CLI、不讀登入資料。本機 Cursor CLI 已登入時才可手動：

```bash
uv run --locked python -m agent_meter.providers.cursor --live
```

Required local toolchain:

- Python 3.12.14（見 `.python-version`）
- uv 0.12.13

Install:

```bash
uv sync --locked --group dev
```

Re-lock dependencies only when `pyproject.toml` changes, then review `uv.lock`.

Quality checks (format check, lint, mypy, pytest; does not rewrite the lockfile or auto-fix format):

```bash
bash scripts/quality.sh
```

Manual format fix:

```bash
uv run --locked ruff format src tests
```

Secret scan remains `bash scripts/security-check.sh`. CI runs the same `scripts/quality.sh` on Ubuntu. macOS is verified locally. After the first green runs exist, a repo admin should add the actual GitHub check-run names—expected `Quality (Linux)`—as required checks on `main`, and keep Gitleaks. That admin step is not part of this foundation change.

## Development contracts

- [Agent 開發規則](AGENTS.md)
- [Security policy](SECURITY.md)
- [Contract index](docs/contracts/README.md)
- [Architecture overview](docs/architecture/overview.md)
- [Architecture decision records](docs/adr/README.md)
- [Usage JSON Schema](schemas/usage-v0.1.schema.json)
- [Settings JSON Schema](schemas/settings-v1.schema.json)
- [Health JSON Schema](schemas/health-v1.schema.json)
- [Service error JSON Schema](schemas/error-v1.schema.json)
- [Bootstrap JSON Schema](schemas/bootstrap-v1.schema.json)
- [Accounts JSON Schema](schemas/accounts-v1.schema.json)
- [Refresh JSON Schema](schemas/refresh-v1.schema.json)
- [Disk cache JSON Schema](schemas/cache-v1.schema.json)
- [Loopback HTTP API contract](docs/contracts/http-api.md)

開發與 CI 預設完全 credential-free。Provider token 不放在 repo-local `.env`；每台執行主機各自使用 provider-owned session 或 checkout 外的 secret storage。Desktop service 的 settings 預設在 macOS `~/Library/Application Support/Agent Meter`，cache／mailbox 在 `~/Library/Caches/Agent Meter`；這些 runtime 檔不進 Git。新 service 預設不啟用任何 provider；現有 `--live` CLI 行為不變。Wheel 內含 Dashboard static assets 與 public JSON Schema。原 24 小時真實 soak、Claude live cross-check 與 ESP32 仍待驗證，不能據此宣告整體 release 完成。
