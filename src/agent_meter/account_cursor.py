"""Cursor cachedEmail reader for local dashboard labels.

Responsibility: read `cursorAuth/cachedEmail` from Cursor's local
state.vscdb in SQLite read-only mode and keep it only when it is a single
plaintext email. Non-goals: usage RPC, token reads, token refresh, cache,
or writing Cursor settings.

Inputs: an optional state directory. Tests inject a temp dir. Outputs:
AccountLabel or None. Encrypted, binary, or non-email values are omitted.

Contract: `docs/providers/cursor.md` and
`docs/adr/0008-local-account-display-privacy.md`.
SECURITY: this module must not read `cursorAuth/accessToken`.
FALLBACK: unreadable or encrypted email omits the label; usage collection
continues independently.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import quote

from agent_meter.account import AccountLabel, account_label, parse_plaintext_email
from agent_meter.providers.cursor_rpc import default_state_dir

_EMAIL_KEY = "cursorAuth/cachedEmail"


def read_cursor_account(*, state_dir: Path | None = None) -> AccountLabel | None:
    """Return a plaintext Cursor email label, or None when it cannot be shown."""

    root = default_state_dir() if state_dir is None else state_dir
    raw = _read_cached_email(root / "state.vscdb")
    email = parse_plaintext_email(raw)
    if email is None:
        return None
    return account_label(email)


def _read_cached_email(db_path: Path) -> object:
    if not db_path.is_file():
        return None
    quoted = quote(db_path.resolve().as_posix(), safe="/:")
    uri = f"file:{quoted}?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        return None
    try:
        try:
            row = connection.execute(
                "SELECT value FROM ItemTable WHERE key = ?",
                (_EMAIL_KEY,),
            ).fetchone()
        except sqlite3.Error:
            return None
    finally:
        connection.close()
    if row is None:
        return None
    value: object = row[0]
    return value
