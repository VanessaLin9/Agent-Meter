"""Private latest-event mailbox for Claude status-line handoff（B2-05）.

Responsibility: publish the service descriptor, atomically store one typed
normalized event, and reject unsafe paths. Non-goals: parsing raw Claude
stdin, HTTP, last-good merge, or reading Claude credentials.

Inputs: RuntimePaths plus typed descriptor/event documents. Outputs: those
documents or a sanitized miss. Units: `observed_at` is UTC Unix seconds;
`event_order` is a monotonic receive-order integer; `service_generation` is
a 32-hex token unique to each `start()`; `provider_generation` is a
non-negative integer; file size is bytes.

Contract: `docs/contracts/claude-mailbox.md`. The bridge writes events; the
resident service consumes them. Last-good fallback stays in `cache.py`.
"""

from __future__ import annotations

import json
import os
import stat
import threading
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, ValidationError, field_validator

from agent_meter.cache import ProviderCollectionFailure, ProviderCollectionSuccess
from agent_meter.models import (
    ContractModel,
    ErrorCategory,
    ErrorMessage,
    OptionalErrorCode,
    QuotaMeter,
    UnixSeconds,
)
from agent_meter.paths import RuntimePaths
from agent_meter.private_files import (
    FILE_MODE,
    PrivateFileError,
    ReplaceFn,
    atomic_replace,
    is_absent,
    parse_json_object,
    prepare_private_dir,
    read_bounded_nofollow,
    reject_unsafe_dir,
    reject_unsafe_file,
)
from agent_meter.providers.claude import CLAUDE_PROVIDER_ID, CLAUDE_SOURCE

PUBLIC_DESCRIPTOR_SCHEMA_ID = (
    "https://agent-meter.local/schemas/claude-mailbox-descriptor-v1.schema.json"
)
PUBLIC_EVENT_SCHEMA_ID = "https://agent-meter.local/schemas/claude-mailbox-event-v1.schema.json"
DESCRIPTOR_VERSION: Literal[1] = 1
EVENT_VERSION: Literal[1] = 1
MAX_MAILBOX_BYTES = 16 * 1024
# CONTRACT: observed_at more than this many seconds ahead of the service
# clock is unusable. Clock rollback freshness must not keep a far-future
# stamp ok forever（B2-05）.
MAX_FUTURE_SKEW_SECONDS = 5
EventId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
# CONTRACT: service_generation is unpredictable per start(), so a new OS
# process cannot collide with leftover mailbox events from the previous run.
ServiceGeneration = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
NonNegativeInt = Annotated[int, Field(ge=0)]


class ClaudeMailboxError(Exception):
    """Unsafe, unreadable, or unwritable mailbox. Message never includes bytes."""

    def __init__(self) -> None:
        super().__init__("Claude mailbox could not be used")


class ClaudeMailboxDescriptor(ContractModel):
    """Service-published fence. SECURITY: no credential, path, or account field."""

    descriptor_version: Literal[1]
    service_ready: bool
    claude_enabled: bool
    service_generation: ServiceGeneration
    provider_generation: NonNegativeInt


class ClaudeMailboxSuccessEvent(ContractModel):
    """Allowlisted normalized success. Raw status-line keys are forbidden."""

    event_version: Literal[1]
    event_id: EventId
    event_order: NonNegativeInt
    service_generation: ServiceGeneration
    provider_generation: NonNegativeInt
    observed_at: UnixSeconds
    result: Literal["success"]
    provider_id: Literal["claude"]
    source: Literal["claude_statusline"]
    meters: tuple[QuotaMeter, ...] = Field(min_length=1)

    @field_validator("meters", mode="before")
    @classmethod
    def meters_from_json_array(cls, value: object) -> object:
        # CONTRACT: mailbox JSON stores meters as an array; the typed model
        # keeps an immutable tuple（B2-05）.
        if isinstance(value, list):
            return tuple(value)
        return value


class ClaudeMailboxFailureEvent(ContractModel):
    """Sanitized parse/collection failure. Never copies raw stdin."""

    event_version: Literal[1]
    event_id: EventId
    event_order: NonNegativeInt
    service_generation: ServiceGeneration
    provider_generation: NonNegativeInt
    observed_at: UnixSeconds
    result: Literal["failure"]
    provider_id: Literal["claude"]
    source: Literal["claude_statusline"]
    category: ErrorCategory
    message: ErrorMessage
    retryable: bool
    code: OptionalErrorCode = None

    @field_validator("code", mode="before")
    @classmethod
    def code_rejects_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("null is not allowed; omit the field")
        return value


ClaudeMailboxEvent = ClaudeMailboxSuccessEvent | ClaudeMailboxFailureEvent


def _os_replace(source: Path, destination: Path) -> None:
    os.replace(source, destination)


def dump_descriptor(descriptor: ClaudeMailboxDescriptor) -> dict[str, object]:
    return descriptor.model_dump(mode="json")


def dump_event(event: ClaudeMailboxEvent) -> dict[str, object]:
    return event.model_dump(mode="json", exclude_none=True)


def parse_descriptor(payload: object) -> ClaudeMailboxDescriptor:
    try:
        return ClaudeMailboxDescriptor.model_validate(payload)
    except ValidationError:
        raise ClaudeMailboxError() from None


def parse_event(payload: object) -> ClaudeMailboxEvent:
    if not isinstance(payload, dict):
        raise ClaudeMailboxError()
    try:
        if payload.get("result") == "success":
            return ClaudeMailboxSuccessEvent.model_validate(payload)
        if payload.get("result") == "failure":
            return ClaudeMailboxFailureEvent.model_validate(payload)
    except ValidationError:
        raise ClaudeMailboxError() from None
    raise ClaudeMailboxError()


def event_sort_key(event: ClaudeMailboxEvent) -> tuple[int, int, str]:
    # CONTRACT: latest-wins compares observed_at, then event_order, then
    # event_id. File mtime is never proof of new data（B2-05）.
    return (event.observed_at, event.event_order, event.event_id)


def event_is_newer(candidate: ClaudeMailboxEvent, current: ClaudeMailboxEvent) -> bool:
    return event_sort_key(candidate) > event_sort_key(current)


def observed_at_is_usable(observed_at: int, *, now: int) -> bool:
    # FALLBACK: malformed or far-future stamps are ignored so they cannot
    # remain fresh forever under the clock-rollback rule（B2-05）.
    if type(observed_at) is not int or observed_at < 0:
        return False
    return observed_at <= now + MAX_FUTURE_SKEW_SECONDS


def collection_result_from_event(
    event: ClaudeMailboxEvent,
) -> ProviderCollectionSuccess | ProviderCollectionFailure:
    """Rebuild the typed collector result. collected_at stays observed_at."""

    if isinstance(event, ClaudeMailboxSuccessEvent):
        return ProviderCollectionSuccess(
            provider_id=CLAUDE_PROVIDER_ID,
            source=CLAUDE_SOURCE,
            collected_at=event.observed_at,
            meters=event.meters,
        )
    return ProviderCollectionFailure(
        provider_id=CLAUDE_PROVIDER_ID,
        source=CLAUDE_SOURCE,
        category=event.category,
        message=event.message,
        retryable=event.retryable,
        code=event.code,
    )


def _reject_hard_link(path: Path) -> None:
    try:
        st = path.lstat()
    except OSError:
        raise PrivateFileError() from None
    if st.st_nlink != 1:
        raise PrivateFileError()


class ClaudeMailboxStore:
    """Read/write descriptor.json and latest-event.json under mailbox_dir."""

    def __init__(
        self,
        paths: RuntimePaths,
        *,
        replace: ReplaceFn | None = None,
    ) -> None:
        self._paths = paths
        self._replace = replace if replace is not None else _os_replace
        self._lock = threading.Lock()

    @property
    def descriptor_path(self) -> Path:
        return self._paths.mailbox_descriptor_file

    @property
    def event_path(self) -> Path:
        return self._paths.mailbox_event_file

    def publish_descriptor(self, descriptor: ClaudeMailboxDescriptor) -> None:
        payload = json.dumps(dump_descriptor(descriptor), indent=2, ensure_ascii=True) + "\n"
        with self._lock:
            try:
                self._prepare_mailbox_dirs()
                self._reject_existing_file(self.descriptor_path)
                atomic_replace(self.descriptor_path, payload, replace=self._replace)
            except (PrivateFileError, OSError):
                raise ClaudeMailboxError() from None

    def load_descriptor(self) -> ClaudeMailboxDescriptor | None:
        with self._lock:
            payload = self._load_json(self.descriptor_path)
        if payload is None:
            return None
        try:
            return parse_descriptor(payload)
        except ClaudeMailboxError:
            # FALLBACK: malformed descriptor is treated as not ready, not a
            # parse of raw stdin（B2-05）.
            return None

    def write_event_if_newer(self, event: ClaudeMailboxEvent) -> bool:
        """Replace the mailbox event only when `event` wins the sort key.

        Returns True when the file now holds `event`. A late older writer
        leaves the newer event in place（B2-05）.
        """

        payload = json.dumps(dump_event(event), indent=2, ensure_ascii=True) + "\n"
        with self._lock:
            try:
                self._prepare_mailbox_dirs()
                current = self._load_event_unlocked()
                if current is not None and not event_is_newer(event, current):
                    return current.event_id == event.event_id
                self._reject_existing_file(self.event_path)
                atomic_replace(self.event_path, payload, replace=self._replace)
                return True
            except (PrivateFileError, OSError, ClaudeMailboxError):
                raise ClaudeMailboxError() from None

    def load_event(self) -> ClaudeMailboxEvent | None:
        with self._lock:
            try:
                return self._load_event_unlocked()
            except ClaudeMailboxError:
                # FALLBACK: service consume ignores an unreadable mailbox and
                # keeps last-good. Bridge write still surfaces the fault.
                return None

    def _load_event_unlocked(self) -> ClaudeMailboxEvent | None:
        payload = self._load_json(self.event_path)
        if payload is None:
            return None
        try:
            return parse_event(payload)
        except ClaudeMailboxError:
            # FALLBACK: invalid mailbox JSON is ignored. Do not persist or
            # echo the rejected bytes（B2-05）.
            return None

    def _prepare_mailbox_dirs(self) -> None:
        # SECURITY: only the fixed mailbox leaf is a destination. Callers
        # cannot pass an arbitrary output path（B2-05）. Existing leaves must
        # already be 0700; a readonly or over-wide dir is not chmod-repaired
        # into a successful write.
        cache_dir = self._paths.cache_dir
        mailbox_dir = self._paths.mailbox_dir
        if is_absent(cache_dir):
            prepare_private_dir(cache_dir)
        else:
            # cache_dir may already exist from snapshot persist; still refuse
            # symlink／non-dir. Over-wide cache roots stay a cache-store concern.
            reject_unsafe_dir(cache_dir, require_private_mode=False)
            if cache_dir.is_dir() and not cache_dir.is_symlink():
                prepare_private_dir(cache_dir)
        if is_absent(mailbox_dir):
            prepare_private_dir(mailbox_dir)
        else:
            reject_unsafe_dir(mailbox_dir, require_private_mode=True)

    def _load_json(self, path: Path) -> object | None:
        # CONTRACT: missing file is a miss. Unsafe existing path is a fault so
        # the bridge can exit non-zero instead of treating it as not-ready.
        if is_absent(path):
            try:
                self._reject_mailbox_dirs_if_present(require_private_mode=False)
            except PrivateFileError:
                raise ClaudeMailboxError() from None
            return None
        try:
            self._reject_mailbox_dirs_if_present(require_private_mode=True)
            reject_unsafe_file(path)
            _reject_hard_link(path)
            raw = read_bounded_nofollow(path, MAX_MAILBOX_BYTES)
        except (PrivateFileError, OSError):
            raise ClaudeMailboxError() from None
        try:
            return parse_json_object(raw)
        except PrivateFileError:
            return None

    def _reject_existing_file(self, path: Path) -> None:
        if is_absent(path):
            return
        reject_unsafe_file(path)
        _reject_hard_link(path)
        if stat.S_IMODE(path.lstat().st_mode) != FILE_MODE:
            raise PrivateFileError()

    def _reject_mailbox_dirs_if_present(self, *, require_private_mode: bool) -> None:
        # SECURITY: lstat cache_dir first so a symlink root cannot hide a
        # nested mailbox leaf（B2-05）.
        cache_dir = self._paths.cache_dir
        mailbox_dir = self._paths.mailbox_dir
        if not is_absent(cache_dir):
            reject_unsafe_dir(cache_dir, require_private_mode=require_private_mode)
        if not is_absent(mailbox_dir):
            reject_unsafe_dir(mailbox_dir, require_private_mode=require_private_mode)
