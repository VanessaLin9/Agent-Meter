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
from agent_meter.settings import EnabledProvider

AccountReader = Callable[[], AccountLabel | None]
AccountReaderBinder = Callable[[], AccountReader]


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
    """Bind Codex/Cursor account readers only inside the read callable."""

    def __init__(
        self,
        *,
        stderr: TextIO | None = None,
        cursor_state_dir: Path | None = None,
        deadline_seconds: float = 8.0,
    ) -> None:
        self._stderr = stderr
        self._cursor_state_dir = cursor_state_dir
        self._deadline_seconds = deadline_seconds

    def reader_for(self, provider_id: EnabledProvider) -> AccountReader:
        binders: dict[str, AccountReaderBinder] = {
            "codex": self._bind_codex_reader,
            "cursor": self._bind_cursor_reader,
        }
        binder = binders.get(provider_id)
        if binder is None:
            return self._bind_none_reader()
        return binder()

    def _bind_codex_reader(self) -> AccountReader:
        stderr = self._stderr
        deadline_seconds = self._deadline_seconds

        def read_codex() -> AccountLabel | None:
            from agent_meter.account_codex import read_codex_account

            return read_codex_account(deadline_seconds=deadline_seconds, stderr=stderr)

        return read_codex

    def _bind_cursor_reader(self) -> AccountReader:
        state_dir = self._cursor_state_dir

        def read_cursor() -> AccountLabel | None:
            from agent_meter.account_cursor import read_cursor_account

            return read_cursor_account(state_dir=state_dir)

        return read_cursor

    def _bind_none_reader(self) -> AccountReader:
        def read_none() -> AccountLabel | None:
            # PROVIDER: Claude status-line JSON has no account field. Do not
            # read ~/.claude.json or copy fixture `account` secrets.
            return None

        return read_none
