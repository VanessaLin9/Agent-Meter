# Architecture Decision Records

長期有效的 Collector 工程選擇寫在這裡。產品目標、milestone 與短期任務狀態留在 Notion，不複製到 repository。

| ADR | Title |
| --- | --- |
| [0001](0001-collector-python-foundation.md) | Collector foundation uses Python 3.12 and uv quality tooling |
| [0002](0002-desktop-settings-and-service-dtos.md) | Desktop settings live outside the checkout with separate service DTOs |
| [0003](0003-resident-collector-lifecycle.md) | Resident collector uses per-provider generation and dual clocks |
| [0004](0004-loopback-http-and-anti-csrf.md) | Desktop HTTP binds loopback and uses same-origin anti-CSRF |
| [0005](0005-claude-statusline-mailbox-bridge.md) | Claude status-line events cross a private latest-event mailbox (superseded by 0013) |
| [0006](0006-desktop-startup-and-wheel-packaging.md) | Desktop MVP starts from one loopback command and a self-contained wheel |
| [0007](0007-login-unusable-and-poll-retry.md) | Unusable login is a distinct error and is not auto-retried |
| [0008](0008-local-account-display-privacy.md) | Local dashboard may show a minimal in-memory account label |
| [0009](0009-manual-refresh.md) | Desktop dashboard can request a same-origin manual refresh |
| [0010](0010-cursor-cli-usage.md) | Cursor usage is read from the CLI `/usage` screen |
| [0011](0011-macos-window-app.md) | macOS window app wraps the existing loopback dashboard |
| [0012](0012-macos-mini-card.md) | macOS window is a small frameless card on top |
| [0013](0013-claude-cli-usage.md) | Claude usage is read from the CLI `/usage` report |
