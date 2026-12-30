"""Desktop-service enablement and HTTP decision helpers（PR #8）.

Responsibility: decide which providers belong in a snapshot, which GET /usage
503 applies, and which GET /health state applies. Also owns poll cadence
numbers used by the resident scheduler. Non-goals: filesystem, FastAPI, or
adapter I/O.

Inputs: a loaded Settings document (or None when config is unreadable) plus
an optional schema-valid snapshot. Outputs: ServiceError / HealthDocument.
Units: poll interval, timeout, and backoff are seconds.

Contract: `docs/contracts/desktop-service.md`. The API layer maps these
documents to HTTP; this module does not import a web framework.
"""

from __future__ import annotations

from collections.abc import Sequence

from agent_meter.freshness import DEFAULT_STALE_AFTER_SECONDS
from agent_meter.models import ErrorCategory, UsageSnapshot
from agent_meter.service_models import ErrorEnvelope, HealthDocument, ServiceError
from agent_meter.settings import EnabledProvider, Settings

# CONTRACT: Codex poll cadence for the desktop service. Claude is
# event-driven and must not use this poller. Adapter transport may use a
# tighter deadline; the resident scheduler always passes the provider timeout.
POLL_INTERVAL_SECONDS = 300
POLL_TIMEOUT_SECONDS = 20
RETRY_BACKOFF_CAP_SECONDS = 900
# CONTRACT: Cursor CLI /usage is slower and must not share the 20s Codex cap.
CURSOR_POLL_INTERVAL_SECONDS = 900
CURSOR_POLL_TIMEOUT_SECONDS = 30
CURSOR_RETRY_BACKOFF_CAP_SECONDS = 2700
CURSOR_STALE_AFTER_SECONDS = 2700
# CONTRACT: same-origin manual refresh may start at most once per cooldown
# window. In-flight jobs are never duplicated even inside that window.
MANUAL_REFRESH_COOLDOWN_SECONDS = 60
STALE_AFTER_SECONDS = DEFAULT_STALE_AFTER_SECONDS
# CONTRACT: Claude is not a poller. The resident service only re-reads the
# mailbox on this cadence so a consumed event cannot refresh collected_at
# on every scheduler tick without a new event_id（B2-05）.
MAILBOX_POLL_INTERVAL_SECONDS = 1
POLLED_PROVIDER_IDS: tuple[EnabledProvider, ...] = ("codex", "cursor")
EVENT_DRIVEN_PROVIDER_IDS: tuple[EnabledProvider, ...] = ("claude",)
# CONTRACT: login_unusable cannot recover by waiting. The resident poller
# must not schedule another collect until re-enable or service restart.
# Adapter `retryable` stays a same-request hint; auth_expired remains
# retryable=false at the adapter but still uses 300 → 600 → 900 backoff.
_NON_RETRYING_POLL_CATEGORIES: frozenset[ErrorCategory] = frozenset({"login_unusable"})

NO_ENABLED_PROVIDERS = ServiceError(
    code="no_enabled_providers",
    message="No providers enabled",
)
SNAPSHOT_NOT_READY = ServiceError(
    code="snapshot_not_ready",
    message="Usage snapshot is not ready",
)
SNAPSHOT_UNAVAILABLE = ServiceError(
    code="snapshot_unavailable",
    message="Usage snapshot is unavailable",
)
CONFIG_ERROR = ServiceError(
    code="config_error",
    message="Settings could not be read",
)
CACHE_ERROR = ServiceError(
    code="cache_error",
    message="Usage cache could not be used",
)


def poll_interval_seconds(provider_id: str) -> int:
    """Success cadence. Cursor is 15 minutes; Codex stays 5 minutes."""

    if provider_id == "cursor":
        return CURSOR_POLL_INTERVAL_SECONDS
    return POLL_INTERVAL_SECONDS


def poll_timeout_seconds(provider_id: str) -> float:
    """Adapter deadline. Cursor is 30 seconds; other pollers stay at 20."""

    if provider_id == "cursor":
        return float(CURSOR_POLL_TIMEOUT_SECONDS)
    return float(POLL_TIMEOUT_SECONDS)


def poll_retry_delay_seconds(consecutive_failures: int, provider_id: str = "codex") -> int:
    """Seconds until the next poll. Zero failures keep the success cadence.

    CONTRACT: one job does not retry internally. Repeated failures double the
    provider interval and then stay capped. Re-enable resets the counter.
    """

    if consecutive_failures < 0:
        raise ValueError("consecutive_failures must be >= 0")
    interval = poll_interval_seconds(provider_id)
    cap = CURSOR_RETRY_BACKOFF_CAP_SECONDS if provider_id == "cursor" else RETRY_BACKOFF_CAP_SECONDS
    if consecutive_failures == 0:
        return interval
    delay = interval
    for _ in range(consecutive_failures - 1):
        delay *= 2
        if delay >= cap:
            return cap
    return delay


def should_auto_retry_poll(category: str) -> bool:
    """Whether a failed poll should be scheduled again without user action."""

    return category not in _NON_RETRYING_POLL_CATEGORIES


def enabled_provider_ids(settings: Settings) -> tuple[EnabledProvider, ...]:
    """Return the providers that may be collected, aggregated, or served."""

    # CONTRACT: the same list drives collection and display（PR #8）。Disabled
    # IDs get zero new I/O and must not appear in GET /usage.
    return tuple(settings.enabled_providers)


def is_complete_enabled_snapshot(snapshot: UsageSnapshot, enabled: Sequence[str]) -> bool:
    """True when the snapshot map is exactly the enabled set and that set is non-empty."""

    return bool(enabled) and set(snapshot.providers.keys()) == set(enabled)


def usage_error(
    *,
    settings: Settings | None,
    snapshot: UsageSnapshot | None,
    internal_failure: bool = False,
) -> ServiceError | None:
    """Return the GET /usage 503 body, or None when a v0.1 snapshot may be served."""

    # FALLBACK: config damage is not an empty enablement list（PR #8）。Empty
    # list is no_enabled_providers; unreadable settings is snapshot_unavailable.
    if settings is None:
        return SNAPSHOT_UNAVAILABLE
    if not settings.enabled_providers:
        return NO_ENABLED_PROVIDERS
    if internal_failure:
        return SNAPSHOT_UNAVAILABLE
    if snapshot is None or not is_complete_enabled_snapshot(snapshot, settings.enabled_providers):
        return SNAPSHOT_NOT_READY
    return None


def usage_error_envelope(
    *,
    settings: Settings | None,
    snapshot: UsageSnapshot | None,
    internal_failure: bool = False,
) -> ErrorEnvelope | None:
    error = usage_error(
        settings=settings,
        snapshot=snapshot,
        internal_failure=internal_failure,
    )
    if error is None:
        return None
    return ErrorEnvelope(error=error)


def health_document(
    *,
    settings: Settings | None,
    cache_fault: bool = False,
) -> HealthDocument:
    """Process-liveness document. Provider quota health lives in GET /usage."""

    if settings is None:
        return HealthDocument(state="degraded", error=CONFIG_ERROR)
    if cache_fault:
        # CONTRACT: cache_error 蓋過 idle；settings 損壞仍是 config_error（PR #9）。
        return HealthDocument(state="degraded", error=CACHE_ERROR)
    if not settings.enabled_providers:
        return HealthDocument(state="idle")
    return HealthDocument(state="ready")
