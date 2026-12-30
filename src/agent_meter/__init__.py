"""Agent Meter Collector package root.

Collector 可安裝 package 標記（PR #1）。Normalized snapshot models live in
`agent_meter.models`（PR #2）。One-shot orchestration lives in
`agent_meter.orchestrator`（PR #7）. Desktop settings and service DTOs live
in `agent_meter.settings`, `paths`, `settings_store`, `cache_store`, `service_models`, and
`service_policy`. The resident collector lives in `collector_service`（B2-03）.
Claude status-line mailbox handoff lives in `claude_bridge` and
`claude_mailbox`（B2-05）. Loopback HTTP lives in `http_api.py`（B2-04）.
Desktop startup, packaged schemas, and the soak/E2E boundary live in
`service.py` and `schema_resources.py`（B2-07）. The optional macOS window
app lives in `macos_app.py` and `macos_lifecycle.py`.

Inputs: none. This module has no runtime I/O.
Outputs: package metadata used by quality checks and later modules.

The usage snapshot contract remains `docs/contracts/usage-api.md` and
`schemas/usage-v0.1.schema.json`. Settings and desktop HTTP documents are
`docs/contracts/settings.md` and `docs/contracts/desktop-service.md`.
Persistent cache restore lives in `cache_store.py`. Resident lifecycle is
`docs/contracts/collector-service.md`. Bind, Host/Origin, and anti-CSRF
rules are `docs/contracts/http-api.md`. Packaged schema lookup is
`schema_resources.py`.
"""

__version__ = "0.1.0"
