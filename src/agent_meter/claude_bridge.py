"""Claude Code status-line bridge into the private mailbox（B2-05）.

Responsibility: read the service descriptor, parse one bounded stdin payload
with the existing Claude adapter, and land a typed normalized event.
Non-goals: changing `python -m agent_meter.providers.claude` stdout, polling
the Claude API, writing Claude settings, or sending raw stdin over HTTP.

Inputs: status-line stdin JSON (bounded), mailbox descriptor, injected clocks
and RuntimePaths. Outputs: latest-event mailbox file; empty stdout; sanitized
stderr only when handoff fails. Units: `observed_at` is UTC Unix seconds
taken when this stdin is received; stdin size is bytes.

Contract: `docs/contracts/claude-mailbox.md` and `docs/providers/claude.md`.
Retry/cache/fallback belong to the resident service after it consumes the
event. This process must not stall Claude Code interaction.
"""

from __future__ import annotations

import io
import secrets
import select
import sys
import time
from collections.abc import Callable
from typing import BinaryIO, TextIO

from agent_meter.cache import ProviderCollectionFailure, ProviderCollectionSuccess
from agent_meter.claude_mailbox import (
    ClaudeMailboxDescriptor,
    ClaudeMailboxError,
    ClaudeMailboxFailureEvent,
    ClaudeMailboxStore,
    ClaudeMailboxSuccessEvent,
)
from agent_meter.clocks import SystemWallClock, WallClock
from agent_meter.models import QuotaMeter
from agent_meter.paths import RuntimePaths, resolve_runtime_paths
from agent_meter.providers.claude import (
    CLAUDE_PROVIDER_ID,
    CLAUDE_SOURCE,
    DEFAULT_MAX_STDIN_BYTES,
    collect_statusline_bytes,
)

# CONTRACT: Claude Code waits on this command. Bound every blocking step so
# a stuck service or mailbox cannot freeze the status line（B2-05）.
BRIDGE_TIMEOUT_SECONDS = 2.0
BRIDGE_FAILURE_STDERR = "claude-bridge: mailbox unavailable\n"
BRIDGE_TIMEOUT_STDERR = "claude-bridge: timed out\n"

NowNs = Callable[[], int]


def run_bridge(
    stdin: BinaryIO,
    stdout: TextIO,
    stderr: TextIO,
    *,
    paths: RuntimePaths,
    wall_clock: WallClock | None = None,
    now_ns: NowNs | None = None,
    max_bytes: int = DEFAULT_MAX_STDIN_BYTES,
    timeout_seconds: float = BRIDGE_TIMEOUT_SECONDS,
    store: ClaudeMailboxStore | None = None,
) -> int:
    """Handoff one status-line event. stdout stays empty; mailbox is the output."""

    del stdout  # CONTRACT: bridge stdout is unused so Claude UI does not show JSON.
    clock = wall_clock if wall_clock is not None else SystemWallClock()
    order = now_ns if now_ns is not None else time.time_ns
    mailbox = store if store is not None else ClaudeMailboxStore(paths)
    deadline = time.monotonic() + timeout_seconds

    try:
        descriptor = mailbox.load_descriptor()
    except ClaudeMailboxError:
        _drain_stdin(stdin, max_bytes=max_bytes, deadline=deadline)
        _write_stderr(stderr, BRIDGE_FAILURE_STDERR)
        return 1
    if not _bridge_should_accept(descriptor):
        # FALLBACK: disabled or service not ready is a safe no-op. Drain stdin
        # without parsing so Claude is not blocked, and do not write an event.
        _drain_stdin(stdin, max_bytes=max_bytes, deadline=deadline)
        return 0

    assert descriptor is not None
    try:
        raw = _read_stdin_bounded(stdin, max_bytes=max_bytes, deadline=deadline)
    except TimeoutError:
        _write_stderr(stderr, BRIDGE_TIMEOUT_STDERR)
        return 1
    except OSError:
        _write_stderr(stderr, BRIDGE_FAILURE_STDERR)
        return 1

    # CONTRACT: observed_at is the receive clock for this stdin, not file mtime.
    observed_at = clock.now()
    event_order = order()
    if len(raw) > max_bytes:
        result: ProviderCollectionSuccess | ProviderCollectionFailure = ProviderCollectionFailure(
            provider_id=CLAUDE_PROVIDER_ID,
            source=CLAUDE_SOURCE,
            category="malformed_response",
            message="Claude status-line input exceeds the size limit",
            retryable=False,
            code="input_too_large",
        )
    else:
        # SECURITY: raw bytes stay inside the parser boundary. They are not
        # written to the mailbox, stdout, or stderr（B2-05）.
        result = collect_statusline_bytes(raw, now=observed_at)

    event = _event_from_result(
        result,
        descriptor=descriptor,
        observed_at=observed_at,
        event_order=event_order,
        event_id=secrets.token_hex(16),
    )
    if time.monotonic() > deadline:
        _write_stderr(stderr, BRIDGE_TIMEOUT_STDERR)
        return 1
    try:
        mailbox.write_event_if_newer(event)
    except ClaudeMailboxError:
        _write_stderr(stderr, BRIDGE_FAILURE_STDERR)
        return 1
    return 0


def main() -> int:
    """CLI entry for `python -m agent_meter.claude_bridge`."""

    return run_bridge(
        sys.stdin.buffer,
        sys.stdout,
        sys.stderr,
        paths=resolve_runtime_paths(),
    )


def _bridge_should_accept(descriptor: ClaudeMailboxDescriptor | None) -> bool:
    return descriptor is not None and descriptor.service_ready and descriptor.claude_enabled


def _event_from_result(
    result: ProviderCollectionSuccess | ProviderCollectionFailure,
    *,
    descriptor: ClaudeMailboxDescriptor,
    observed_at: int,
    event_order: int,
    event_id: str,
) -> ClaudeMailboxSuccessEvent | ClaudeMailboxFailureEvent:
    if isinstance(result, ProviderCollectionSuccess):
        return ClaudeMailboxSuccessEvent(
            event_version=1,
            event_id=event_id,
            event_order=event_order,
            service_generation=descriptor.service_generation,
            provider_generation=descriptor.provider_generation,
            observed_at=observed_at,
            result="success",
            provider_id="claude",
            source="claude_statusline",
            meters=tuple(meter for meter in result.meters if isinstance(meter, QuotaMeter)),
        )
    return ClaudeMailboxFailureEvent(
        event_version=1,
        event_id=event_id,
        event_order=event_order,
        service_generation=descriptor.service_generation,
        provider_generation=descriptor.provider_generation,
        observed_at=observed_at,
        result="failure",
        provider_id="claude",
        source="claude_statusline",
        category=result.category,
        message=result.message,
        retryable=result.retryable,
        code=result.code,
    )


def _read_stdin_bounded(stdin: BinaryIO, *, max_bytes: int, deadline: float) -> bytes:
    _wait_for_stdin(stdin, deadline=deadline)
    return stdin.read(max_bytes + 1)


def _drain_stdin(stdin: BinaryIO, *, max_bytes: int, deadline: float) -> None:
    try:
        _read_stdin_bounded(stdin, max_bytes=max_bytes, deadline=deadline)
    except (TimeoutError, OSError):
        return


def _wait_for_stdin(stdin: BinaryIO, *, deadline: float) -> None:
    try:
        fd = stdin.fileno()
    except (AttributeError, OSError, io.UnsupportedOperation):
        return
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    ready, _, _ = select.select([fd], [], [], remaining)
    if not ready:
        raise TimeoutError


def _write_stderr(stderr: TextIO, message: str) -> None:
    try:
        stderr.write(message)
    except OSError:
        # FALLBACK: broken pipe on diagnostics must not raise into Claude.
        return


if __name__ == "__main__":
    raise SystemExit(main())
