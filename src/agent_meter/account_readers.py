"""Account reader factory for the resident service.

Responsibility: hand out per-provider account readers without reading login
state at factory construction time. Non-goals: usage collection, HTTP, or
Claude credential/file reads.

Inputs: an enabled provider id after a poll. Outputs: AccountLabel or None.
Claude always returns None because status-line JSON has no account field.

Contract: `docs/adr/0008-local-account-display-privacy.md`.
SECURITY: live readers run only when the production Collector uses the
default live collector factory. Tests inject fakes or the null factory.
FALLBACK: any reader exception becomes None so usage collection continues.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from agent_meter.account import AccountLabel
from agent_meter.account_codex import read_codex_account
from agent_meter.account_cursor import read_cursor_account
from agent_meter.settings import EnabledProvider

AccountReader = Callable[[], AccountLabel | None]


class AccountReaderFactory:
    """Tests inject fakes; production uses LazyLiveAccountReaderFactory."""

    def reader_for(self, provider_id: EnabledProvider) -> AccountReader:
        raise NotImplementedError


class NullAccountReaderFactory(AccountReaderFactory):
    """No-op readers so injected usage collectors never touch live login state."""

    def reader_for(self, provider_id: EnabledProvider) -> AccountReader:
        del provider_id

        def read() -> AccountLabel | None:
            return None

        return read


class LazyLiveAccountReaderFactory(AccountReaderFactory):
    """Bind Codex/Cursor account readers only when a poll asks for a label."""

    def __init__(
        self,
        *,
        stderr: TextIO | None = None,
        cursor_config_dir: Path | None = None,
        deadline_seconds: float = 8.0,
    ) -> None:
        self._stderr = stderr
        self._cursor_config_dir = cursor_config_dir
        self._deadline_seconds = deadline_seconds

    def reader_for(self, provider_id: EnabledProvider) -> AccountReader:
        if provider_id == "codex":
            return self._read_codex
        if provider_id == "cursor":
            return self._read_cursor
        return self._read_none

    def _read_codex(self) -> AccountLabel | None:
        return read_codex_account(deadline_seconds=self._deadline_seconds, stderr=self._stderr)

    def _read_cursor(self) -> AccountLabel | None:
        return read_cursor_account(
            config_dir=self._cursor_config_dir,
            deadline_seconds=self._deadline_seconds,
        )

    def _read_none(self) -> AccountLabel | None:
        # PROVIDER: Claude status-line JSON has no account field. Do not
        # read ~/.claude.json or copy fixture `account` secrets.
        return None
