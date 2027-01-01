"""Lazy provider collector factory for the resident service（PR #10）.

Responsibility: hand out per-provider collect callables without reading
login state, spawning processes, or sending network requests at factory
construction or `collector_for` time. Non-goals: scheduling, cache merge,
or new authentication.

Inputs: an enabled provider id at dispatch time. Outputs: a
`ProviderCollector` that may touch live state only when invoked.

Contract: `docs/contracts/collector-service.md` and
`docs/contracts/provider-adapter.md`.
"""

from __future__ import annotations

from pathlib import Path
from typing import TextIO

from agent_meter.cache import ProviderCollectionFailure, ProviderCollectionSuccess
from agent_meter.orchestrator import ProviderCollector
from agent_meter.settings import EnabledProvider


class ProviderCollectorFactory:
    """Tests inject spies; production uses LazyLiveCollectorFactory."""

    def collector_for(self, provider_id: EnabledProvider) -> ProviderCollector:
        raise NotImplementedError


class LazyLiveCollectorFactory(ProviderCollectorFactory):
    """Bind live adapters only inside the collect callable.

    SECURITY: 建構 factory 或呼叫 collector_for 不得讀 Cursor session、也不得
    spawn Codex（PR #10）。disabled provider 根本不會走到 collector_for。
    """

    def __init__(self, *, stderr: TextIO | None = None, config_dir: Path | None = None) -> None:
        self._stderr = stderr
        self._config_dir = config_dir

    def collector_for(self, provider_id: EnabledProvider) -> ProviderCollector:
        if provider_id == "codex":
            stderr = self._stderr

            def collect_codex(
                *, now: int, deadline_seconds: float
            ) -> ProviderCollectionSuccess | ProviderCollectionFailure:
                # PROVIDER: live app-server spawn stays inside this call.
                from agent_meter.providers.codex import collect as collect_codex_live

                return collect_codex_live(now=now, deadline_seconds=deadline_seconds, stderr=stderr)

            return collect_codex
        if provider_id == "cursor":
            config_dir = self._config_dir

            def collect_cursor(
                *, now: int, deadline_seconds: float
            ) -> ProviderCollectionSuccess | ProviderCollectionFailure:
                # PROVIDER: CLI /usage stays inside this call. No login files.
                from agent_meter.providers.cursor import collect as collect_cursor_live

                return collect_cursor_live(
                    now=now,
                    deadline_seconds=deadline_seconds,
                    config_dir=config_dir,
                )

            return collect_cursor
        if provider_id == "claude":
            claude_config_dir = self._config_dir

            def collect_claude(
                *, now: int, deadline_seconds: float
            ) -> ProviderCollectionSuccess | ProviderCollectionFailure:
                # PROVIDER: CLI /usage stays inside this call. No login files.
                from agent_meter.providers.claude import collect as collect_claude_live

                return collect_claude_live(
                    now=now,
                    deadline_seconds=deadline_seconds,
                    config_dir=claude_config_dir,
                )

            return collect_claude
        raise LookupError("unknown provider has no collector")
