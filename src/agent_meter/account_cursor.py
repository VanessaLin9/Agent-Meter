"""Cursor CLI account reader for local dashboard labels.

Responsibility: run `cursor-agent status --format json` and keep only a
plaintext email for in-memory display. Non-goals: usage collection, reading
`state.vscdb` or other login files, cache, or writing Cursor settings.

Inputs: optional CLI command, home, and config directory. Tests inject a
fake CLI. Outputs: AccountLabel or None. Missing, unauthenticated, or
non-email values are omitted.

Contract: `docs/providers/cursor.md` and
`docs/adr/0008-local-account-display-privacy.md`.
SECURITY: this module must not read Cursor credential files. Account text
stays in process memory.
FALLBACK: unreadable status omits the label; usage collection continues
independently. Account status takes the same QueryLock as `/usage`.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from agent_meter.account import AccountLabel, account_label, parse_plaintext_email
from agent_meter.cache import ProviderCollectionFailure
from agent_meter.providers.cursor_cli import (
    QueryLock,
    allowlisted_environ,
    prepare_cli_runtime,
    read_status,
    resolve_cli_command,
    status_account_key,
    status_is_authenticated,
)

_STATUS_DEADLINE_SECONDS = 8.0


def read_cursor_account(
    *,
    command: Sequence[str] | None = None,
    config_dir: Path | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    deadline_seconds: float = _STATUS_DEADLINE_SECONDS,
) -> AccountLabel | None:
    """Return a plaintext Cursor email label, or None when it cannot be shown."""

    resolved_home = Path.home() if home is None else home
    runtime_env = allowlisted_environ(home=resolved_home, overrides=env)
    resolved = resolve_cli_command(command, runtime_env)
    if isinstance(resolved, ProviderCollectionFailure):
        return None
    deadline = time.monotonic() + deadline_seconds
    try:
        _base, workspace, lock_path = prepare_cli_runtime(config_dir)
    except OSError:
        return None
    lock = QueryLock(lock_path)
    if not lock.acquire(deadline):
        return None
    try:
        payload = read_status(
            resolved,
            env=runtime_env,
            deadline=deadline,
            cwd=workspace,
        )
    finally:
        lock.release()
    if isinstance(payload, ProviderCollectionFailure):
        return None
    if not status_is_authenticated(payload):
        return None
    email = parse_plaintext_email(status_account_key(payload))
    if email is None:
        return None
    return account_label(email)
