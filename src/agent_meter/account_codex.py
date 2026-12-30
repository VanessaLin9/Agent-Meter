"""Codex account/read mapping for local dashboard labels.

Responsibility: turn a GetAccountResponse into a minimal AccountLabel.
Non-goals: quota mapping, token refresh, cache, HTTP, or reading Codex
credential files.

Inputs: a JSON-RPC result object, or a spawned app-server via
`read_account_result`. Outputs: AccountLabel or None. Failure omits the
account and never raises into usage collection.

Contract: `docs/providers/codex.md` and
`docs/adr/0008-local-account-display-privacy.md`.
PROVIDER: account/read params must keep refreshToken false.
SECURITY: drop user ID, chatgptAccountId, billing ID, and tokens.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import TextIO

from agent_meter.account import AccountLabel, account_label, parse_plaintext_email, parse_plan_name
from agent_meter.cache import ProviderCollectionFailure
from agent_meter.providers.codex_rpc import (
    allowlisted_environ,
    default_codex_command,
    read_account_result,
)

_API_KEY_LABEL = "API key"
_BEDROCK_LABEL = "Amazon Bedrock"


def read_codex_account(
    *,
    deadline_seconds: float,
    command: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    stderr: TextIO | None = None,
) -> AccountLabel | None:
    """Read the current Codex account label. Any failure returns None."""

    resolved_env = allowlisted_environ() if env is None else dict(env)
    resolved_command: Sequence[str]
    if command is None:
        discovered = default_codex_command(resolved_env)
        if isinstance(discovered, ProviderCollectionFailure):
            return None
        resolved_command = discovered
    else:
        resolved_command = command
    deadline = time.monotonic() + max(deadline_seconds, 0.0)
    result = read_account_result(
        resolved_command,
        env=resolved_env,
        deadline=deadline,
        stderr=stderr,
    )
    if isinstance(result, ProviderCollectionFailure):
        return None
    return account_from_codex_result(result)


def account_from_codex_result(payload: object) -> AccountLabel | None:
    """Map GetAccountResponse to a display label. Unknown shapes omit."""

    if not isinstance(payload, dict):
        return None
    account = payload.get("account")
    if account is None:
        return None
    if not isinstance(account, dict):
        return None
    account_type = account.get("type")
    if account_type == "chatgpt":
        email = parse_plaintext_email(account.get("email"))
        plan = parse_plan_name(account.get("planType"))
        if email is not None:
            return account_label(email, plan)
        if plan is not None:
            return account_label(plan)
        return None
    if account_type == "apiKey":
        return account_label(_API_KEY_LABEL)
    if account_type == "amazonBedrock":
        return account_label(_BEDROCK_LABEL)
    return None
