"""HTTP-shaped desktop service DTOs without a web framework（PR #8）.

Responsibility: validate health, refresh, and non-snapshot error envelopes.
Non-goals: FastAPI, bind address, CORS, or calling providers.

Inputs: JSON-like mappings. Outputs: immutable documents or a sanitized
ServiceValidationError. These models are the shared DTO owner for GET /health,
POST /refresh, and HTTP error bodies; GET /usage success stays in
`models.UsageSnapshot`. Units: retry_after_seconds is whole seconds.

Contract: `docs/contracts/desktop-service.md`, `schemas/health-v1.schema.json`,
`schemas/refresh-v1.schema.json`, and `schemas/error-v1.schema.json`.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from agent_meter.models import ContractModel, ErrorMessage
from agent_meter.settings import EnabledProvider, NonNegativeInt

PUBLIC_ERROR_SCHEMA_ID = "https://agent-meter.local/schemas/error-v1.schema.json"
PUBLIC_HEALTH_SCHEMA_ID = "https://agent-meter.local/schemas/health-v1.schema.json"
PUBLIC_REFRESH_SCHEMA_ID = "https://agent-meter.local/schemas/refresh-v1.schema.json"
PUBLIC_REFRESH_WRITE_SCHEMA_ID = "https://agent-meter.local/schemas/refresh-write-v1.schema.json"

ServiceErrorCode = Literal[
    "no_enabled_providers",
    "snapshot_not_ready",
    "snapshot_unavailable",
    "config_error",
    "revision_conflict",
    "save_failed",
    "cache_error",
    "invalid_request",
    "payload_too_large",
    "unsupported_media_type",
    "forbidden",
    "internal_error",
]
USAGE_UNAVAILABLE_CODES: frozenset[ServiceErrorCode] = frozenset(
    {
        "no_enabled_providers",
        "snapshot_not_ready",
        "snapshot_unavailable",
    }
)
HealthState = Literal["idle", "ready", "degraded"]
RefreshStatus = Literal["started", "in_progress", "cooldown", "idle"]
REFRESH_VERSION: Literal[1] = 1
PolledRefreshProvider = Literal["codex", "cursor"]


class ServiceValidationError(ValueError):
    """Rejected health or error envelope. Message never includes the input."""

    def __init__(self) -> None:
        super().__init__("Rejected malformed service document")


class ServiceError(ContractModel):
    """Whitelist error body. Not an ErrorSummary and not a usage snapshot."""

    code: ServiceErrorCode
    message: ErrorMessage


class ErrorEnvelope(ContractModel):
    """GET /usage 503 body（PR #8）。Never feed this document to UsageSnapshot."""

    error: ServiceError


def _reject_health_null(value: object) -> object:
    # CONTRACT: Missing (omit) is not JSON null.
    if value is None:
        raise ValueError("null is not allowed; omit the field")
    return value


class HealthDocument(ContractModel):
    """GET /health body（PR #8）。HTTP 200 means the process is up, not provider health."""

    state: HealthState
    error: ServiceError | SkipJsonSchema[None] = None
    collecting: bool | SkipJsonSchema[None] = None

    @field_validator("collecting", mode="before")
    @classmethod
    def collecting_rejects_null(cls, value: object) -> object:
        return _reject_health_null(value)

    @model_validator(mode="after")
    def error_matches_state(self) -> Self:
        # CONTRACT: degraded is the only state that may carry an error object.
        if self.state == "degraded":
            if self.error is None:
                raise ValueError("degraded health requires error")
        elif self.error is not None:
            raise ValueError("idle and ready health must omit error")
        return self


class RefreshWriteRequest(ContractModel):
    """POST /refresh body. Empty object; extra fields are rejected."""


class RefreshDocument(ContractModel):
    """POST /refresh success body. Not a usage snapshot."""

    refresh_version: Literal[1]
    status: RefreshStatus
    retry_after_seconds: Annotated[NonNegativeInt, Field(le=60)]
    providers: list[PolledRefreshProvider]


def parse_error_envelope(payload: object) -> ErrorEnvelope:
    try:
        return ErrorEnvelope.model_validate(payload)
    except ValidationError:
        raise ServiceValidationError() from None


def dump_error_envelope(envelope: ErrorEnvelope) -> dict[str, Any]:
    return envelope.model_dump(mode="json")


def parse_health_document(payload: object) -> HealthDocument:
    try:
        return HealthDocument.model_validate(payload)
    except ValidationError:
        raise ServiceValidationError() from None


def dump_health_document(document: HealthDocument) -> dict[str, Any]:
    return document.model_dump(mode="json", exclude_unset=True)


def parse_refresh_write(payload: object) -> RefreshWriteRequest:
    try:
        return RefreshWriteRequest.model_validate(payload)
    except ValidationError:
        raise ServiceValidationError() from None


def parse_refresh_document(payload: object) -> RefreshDocument:
    try:
        return RefreshDocument.model_validate(payload)
    except ValidationError:
        raise ServiceValidationError() from None


def dump_refresh_document(document: RefreshDocument) -> dict[str, Any]:
    return document.model_dump(mode="json")


def refresh_document(
    *,
    status: RefreshStatus,
    retry_after_seconds: int,
    providers: list[EnabledProvider] | tuple[EnabledProvider, ...],
) -> RefreshDocument:
    polled: list[PolledRefreshProvider] = []
    for provider_id in providers:
        if provider_id == "codex" or provider_id == "cursor":
            polled.append(provider_id)
    return RefreshDocument(
        refresh_version=REFRESH_VERSION,
        status=status,
        retry_after_seconds=retry_after_seconds,
        providers=polled,
    )
