"""In-memory account labels for the local dashboard.

Responsibility: validate the minimum display label for a signed-in provider
account and dump the GET /accounts document. Non-goals: provider I/O, usage
snapshots, disk cache, settings, ESP32, or login/switch-account flows.

Inputs: already-extracted label/plan strings. Outputs: AccountsDocument or a
sanitized validation error. Units: none.

Contract: `docs/contracts/http-api.md`, `schemas/accounts-v1.schema.json`,
and `docs/adr/0008-local-account-display-privacy.md`.
SECURITY: labels stay in Collector memory. They must not enter /usage, cache,
settings, logs, fixtures with real accounts, or ESP32 payloads.
Retry/cache/fallback: account read failure omits the label and must not
change usage collection.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import StringConstraints, ValidationError, field_validator

from agent_meter.models import ContractModel
from agent_meter.settings import EnabledProvider

PUBLIC_ACCOUNTS_SCHEMA_ID = "https://agent-meter.local/schemas/accounts-v1.schema.json"
ACCOUNTS_SCHEMA_VERSION: Literal["1"] = "1"

# CONTRACT: only a single plaintext email may be shown. Encrypted prefixes,
# binary, whitespace, or multiple addresses are omitted rather than guessed.
_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9._%+-]{0,62}[A-Za-z0-9])?@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
_PLAN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,39}$")
_LABEL_RE = re.compile(r"^[^\r\n]{1,254}$")

AccountLabelText = Annotated[str, StringConstraints(min_length=1, max_length=254)]
AccountPlanText = Annotated[str, StringConstraints(min_length=1, max_length=40)]


class AccountValidationError(ValueError):
    """Rejected accounts document. Message never includes the input."""

    def __init__(self) -> None:
        super().__init__("Rejected malformed accounts document")


class AccountLabel(ContractModel):
    """One provider's display label. SECURITY: no user ID, billing ID, or token."""

    label: AccountLabelText
    plan: AccountPlanText | None = None

    @field_validator("label")
    @classmethod
    def label_is_single_line(cls, value: str) -> str:
        if _LABEL_RE.fullmatch(value) is None:
            raise ValueError("label must be a single line")
        return value

    @field_validator("plan")
    @classmethod
    def plan_is_short_token(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if _PLAN_RE.fullmatch(value) is None:
            raise ValueError("plan is not a short display token")
        return value


class AccountsMap(ContractModel):
    """Enabled-provider labels only. Unknown keys are rejected."""

    codex: AccountLabel | None = None
    cursor: AccountLabel | None = None
    claude: AccountLabel | None = None


class AccountsDocument(ContractModel):
    """GET /accounts body. Not a usage snapshot."""

    schema_version: Literal["1"]
    accounts: AccountsMap


def parse_plaintext_email(value: object) -> str | None:
    """Return a single plaintext email, or None when the value is unsafe to show."""

    text = _as_text(value)
    if text is None:
        return None
    if text.startswith('"') and text.endswith('"') and len(text) >= 2:
        inner = text[1:-1]
        if _EMAIL_RE.fullmatch(inner) is not None:
            text = inner
    if len(text) > 254 or _EMAIL_RE.fullmatch(text) is None:
        return None
    return text


def parse_plan_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if _PLAN_RE.fullmatch(text) is None:
        return None
    return text


def account_label(label: str, plan: str | None = None) -> AccountLabel | None:
    try:
        if plan is None:
            return AccountLabel(label=label)
        return AccountLabel(label=label, plan=plan)
    except ValidationError:
        return None


def empty_accounts_document() -> AccountsDocument:
    return AccountsDocument(schema_version=ACCOUNTS_SCHEMA_VERSION, accounts=AccountsMap())


def build_accounts_document(
    labels: dict[EnabledProvider, AccountLabel],
) -> AccountsDocument:
    payload: dict[str, AccountLabel] = {}
    for provider_id, label in labels.items():
        payload[provider_id] = label
    return AccountsDocument(
        schema_version=ACCOUNTS_SCHEMA_VERSION,
        accounts=AccountsMap.model_validate(payload),
    )


def parse_accounts_document(payload: object) -> AccountsDocument:
    try:
        return AccountsDocument.model_validate(payload)
    except ValidationError:
        raise AccountValidationError() from None


def dump_accounts_document(document: AccountsDocument) -> dict[str, Any]:
    dumped = document.model_dump(mode="json", exclude_none=True)
    accounts = dumped.get("accounts")
    if isinstance(accounts, dict):
        dumped["accounts"] = {
            key: value for key, value in accounts.items() if isinstance(value, dict)
        }
    return dumped


def _as_text(value: object) -> str | None:
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, bytes):
        try:
            text = value.decode("utf-8")
        except UnicodeError:
            return None
    elif isinstance(value, str):
        text = value
    else:
        return None
    if any(ord(char) < 32 or ord(char) > 126 for char in text):
        return None
    return text.strip()
