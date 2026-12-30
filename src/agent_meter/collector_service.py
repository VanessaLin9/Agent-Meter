"""Resident Collector lifecycle, scheduling, and generation fencing（PR #10）.

Responsibility: start/stop one service instance, apply settings after CAS
persist, poll Codex/Cursor independently, accept same-origin manual refresh
requests, consume Claude mailbox events, refresh in-memory account labels,
and expose read-only usage/health/accounts projections. Non-goals: FastAPI,
parsing raw Claude stdin, new provider auth, or a second merge/fallback policy.

Inputs: RuntimePaths, injected wall/monotonic clocks, a collector factory,
and SettingsWriteRequest. Outputs: UsageSnapshot or the existing error
envelope; HealthDocument; Settings. Units: poll interval/timeout/backoff
are seconds; generation is a per-provider integer; timestamps are UTC Unix
seconds.

Contract: `docs/contracts/collector-service.md` and
`docs/contracts/desktop-service.md`. Retry/cache/fallback stay in
`cache.py` / `cache_store.py`; this module only decides when to call them.
"""

from __future__ import annotations

import math
import secrets
import time
from threading import Condition, Lock, Thread
from typing import TextIO

from agent_meter.account import AccountLabel, AccountsDocument, build_accounts_document
from agent_meter.account_readers import (
    AccountReaderFactory,
    LazyLiveAccountReaderFactory,
    NullAccountReaderFactory,
)
from agent_meter.aggregation import build_snapshot
from agent_meter.cache import (
    ProviderCollectionFailure,
    ProviderCollectionSuccess,
    merge_collection_results,
)
from agent_meter.cache_store import CacheSaveError, PersistentSnapshotCache, SnapshotCacheStore
from agent_meter.claude_mailbox import (
    ClaudeMailboxDescriptor,
    ClaudeMailboxError,
    ClaudeMailboxStore,
    collection_result_from_event,
    event_sort_key,
    observed_at_is_usable,
)
from agent_meter.clocks import (
    ConditionWakeup,
    MonotonicClock,
    SystemMonotonicClock,
    SystemWallClock,
    Wakeup,
    WallClock,
)
from agent_meter.freshness import StaleSettings
from agent_meter.instance_lock import ServiceInstanceLock
from agent_meter.models import UsageSnapshot
from agent_meter.orchestrator import ProviderCollector, invoke_collector
from agent_meter.paths import RuntimePaths
from agent_meter.provider_registry import LazyLiveCollectorFactory, ProviderCollectorFactory
from agent_meter.providers.claude import CLAUDE_PROVIDER_ID, CLAUDE_SOURCE
from agent_meter.providers.codex_rpc import CODEX_PROVIDER_ID, CODEX_SOURCE
from agent_meter.providers.cursor import CURSOR_PROVIDER_ID, CURSOR_SOURCE
from agent_meter.service_models import (
    ErrorEnvelope,
    HealthDocument,
    RefreshDocument,
    refresh_document,
)
from agent_meter.service_policy import (
    CURSOR_POLL_TIMEOUT_SECONDS,
    CURSOR_STALE_AFTER_SECONDS,
    MAILBOX_POLL_INTERVAL_SECONDS,
    MANUAL_REFRESH_COOLDOWN_SECONDS,
    POLL_TIMEOUT_SECONDS,
    POLLED_PROVIDER_IDS,
    SNAPSHOT_UNAVAILABLE,
    STALE_AFTER_SECONDS,
    health_document,
    poll_interval_seconds,
    poll_retry_delay_seconds,
    poll_timeout_seconds,
    should_auto_retry_poll,
    usage_error_envelope,
)
from agent_meter.settings import (
    ENABLED_PROVIDER_IDS,
    EnabledProvider,
    Settings,
    SettingsWriteRequest,
)
from agent_meter.settings_store import SettingsConfigError, SettingsStore

# CONTRACT: shutdown waits this long for in-flight collect + persist, then
# returns（PR #10）。Adapters must honor deadline_seconds; leftover threads
# cannot be killed, so collect/persist workers are daemon and must not pin
# the process after stop() returns.
SHUTDOWN_DEADLINE_SECONDS = max(POLL_TIMEOUT_SECONDS, CURSOR_POLL_TIMEOUT_SECONDS) + 5.0


class ServiceNotRunningError(Exception):
    """apply_settings is only valid while the scheduler is running."""

    def __init__(self) -> None:
        super().__init__("Collector service is not running")


_PROVIDER_SOURCES: dict[str, str] = {
    CLAUDE_PROVIDER_ID: CLAUDE_SOURCE,
    CODEX_PROVIDER_ID: CODEX_SOURCE,
    CURSOR_PROVIDER_ID: CURSOR_SOURCE,
}

# FALLBACK: Claude 是 event source，不是 poller（PR #10）。啟用但沒有
# last-good、也還沒有 mailbox event 時用 not_configured／unavailable，不呼叫 Claude API。
CLAUDE_WAITING_FAILURE = ProviderCollectionFailure(
    provider_id=CLAUDE_PROVIDER_ID,
    source=CLAUDE_SOURCE,
    category="not_configured",
    message="Waiting for Claude status-line input",
    retryable=True,
    code="waiting_statusline",
)


class CollectorService:
    """Long-running enablement + poll core. HTTP handlers only call the getters."""

    def __init__(
        self,
        paths: RuntimePaths,
        *,
        wall_clock: WallClock | None = None,
        monotonic_clock: MonotonicClock | None = None,
        wakeup: Wakeup | None = None,
        collector_factory: ProviderCollectorFactory | None = None,
        account_reader_factory: AccountReaderFactory | None = None,
        settings_store: SettingsStore | None = None,
        cache: PersistentSnapshotCache | None = None,
        instance_lock: ServiceInstanceLock | None = None,
        mailbox: ClaudeMailboxStore | None = None,
        stderr: TextIO | None = None,
        shutdown_deadline_seconds: float = SHUTDOWN_DEADLINE_SECONDS,
        stale_settings: StaleSettings | None = None,
    ) -> None:
        self._paths = paths
        self._wall = wall_clock if wall_clock is not None else SystemWallClock()
        self._mono = monotonic_clock if monotonic_clock is not None else SystemMonotonicClock()
        self._wakeup = wakeup if wakeup is not None else ConditionWakeup()
        self._factory = (
            collector_factory
            if collector_factory is not None
            else LazyLiveCollectorFactory(stderr=stderr, config_dir=paths.config_dir)
        )
        if account_reader_factory is not None:
            self._account_factory = account_reader_factory
        elif collector_factory is None:
            # SECURITY: live account reads follow the same live-default as
            # usage collection. Injected test collectors get a null factory
            # so CI never starts Cursor CLI or Codex app-server for accounts.
            self._account_factory = LazyLiveAccountReaderFactory(
                stderr=stderr, cursor_config_dir=paths.config_dir
            )
        else:
            self._account_factory = NullAccountReaderFactory()
        self._settings_store = (
            settings_store if settings_store is not None else SettingsStore(paths)
        )
        self._cache = (
            cache
            if cache is not None
            else PersistentSnapshotCache(SnapshotCacheStore(paths), self._wall)
        )
        self._instance_lock = (
            instance_lock if instance_lock is not None else ServiceInstanceLock(paths)
        )
        self._mailbox = mailbox if mailbox is not None else ClaudeMailboxStore(paths)
        self._stderr = stderr
        self._shutdown_deadline_seconds = shutdown_deadline_seconds
        self._stale_settings = (
            stale_settings
            if stale_settings is not None
            else StaleSettings(
                default_stale_after_seconds=STALE_AFTER_SECONDS,
                overrides={"cursor": CURSOR_STALE_AFTER_SECONDS},
            )
        )
        self._state_lock = Lock()
        self._apply_lock = Lock()
        self._persist_lock = Lock()
        self._persist_cond = Condition()
        self._persist_pending = False
        self._persist_busy = False
        self._persist_writer: Thread | None = None
        self._lifecycle_generation = 0
        # CONTRACT: mailbox service_generation is a fresh token on every
        # start(), including a new OS process. It is not the integer
        # lifecycle counter used by persist-lock fencing（B2-05）.
        self._mailbox_service_generation = ""
        self._persist_lock_epoch = 0
        self._running = False
        self._started = False
        self._runtime_settings: Settings | None = None
        self._enabled: tuple[EnabledProvider, ...] = ()
        self._generations: dict[EnabledProvider, int] = dict.fromkeys(ENABLED_PROVIDER_IDS, 0)
        self._in_flight: dict[EnabledProvider, int] = {}
        self._next_due: dict[EnabledProvider, float] = {}
        self._last_start: dict[EnabledProvider, float] = {}
        self._failures: dict[EnabledProvider, int] = {}
        self._collectors: dict[EnabledProvider, ProviderCollector] = {}
        self._scheduler: Thread | None = None
        self._claude_consumed_key: tuple[int, int, str] | None = None
        # SECURITY: account labels live only in this process memory.
        self._accounts: dict[EnabledProvider, AccountLabel] = {}
        # CONTRACT: manual refresh cooldown uses the monotonic clock, not
        # collected_at. Restart clears it with the rest of in-memory state.
        self._manual_refresh_available_at = 0.0

    def start(self) -> None:
        """Load settings + cache, take the instance lock, and start the scheduler.

        SECURITY: enabled_providers=[] 零 live adapter I/O（PR #10）。session 讀取
        延後到 enabled poll job 真正執行。
        """

        persist = False
        with self._apply_lock:
            if self._running:
                return
            with self._persist_cond:
                # CONTRACT: acquire、lifecycle bump、清 epoch 必須與 writer
                # 的 release 在同一把 persist_cond 上互斥，否則舊 writer 會
                # 放掉新 run 的鎖（PR #10）。
                self._instance_lock.acquire()
                self._lifecycle_generation += 1
                self._mailbox_service_generation = secrets.token_hex(16)
                self._persist_lock_epoch = 0
            try:
                persist = self._restore()
                self._warn_if_settings_unreadable()
                self._ensure_persist_writer()
                self._running = True
                self._started = True
                self._scheduler = Thread(
                    target=self._run_scheduler,
                    name="agent-meter-scheduler",
                    daemon=True,
                )
                self._scheduler.start()
                self._publish_claude_descriptor(ready=True)
                if persist:
                    self._request_persist()
                self._consume_claude_mailbox_if_enabled()
            except Exception:
                persist = False
                self._running = False
                self._started = False
                self._instance_lock.release()
                raise
        self._wakeup.notify()

    def stop(self) -> None:
        """Stop scheduling, isolate in-flight generations, flush cache, release lock."""

        with self._apply_lock:
            if not self._started:
                return
            with self._state_lock:
                self._running = False
                for provider_id in ENABLED_PROVIDER_IDS:
                    self._bump_generation(provider_id)
                # CONTRACT: stop 後必須清空 enabled，否則同一 instance 再 start
                # 時 _commit_enabled 會以為沒有新增 provider，就不排程（PR #10）。
                self._enabled = ()
                self._runtime_settings = None
                self._next_due.clear()
                self._failures.clear()
                self._collectors.clear()
                self._last_start.clear()
                self._claude_consumed_key = None
                self._accounts.clear()
                self._manual_refresh_available_at = 0.0
            self._publish_claude_descriptor(ready=False)
            self._wakeup.notify()
            scheduler = self._scheduler
            self._scheduler = None
            if scheduler is not None:
                scheduler.join(timeout=self._shutdown_deadline_seconds)
            if self._cache.stored is not None:
                self._request_persist()
            self._wait_for_idle()
            self._started = False
            # CONTRACT: persist 仍可能寫 cache 時不得放鎖，否則下一 instance
            # 會寫入更新資料，晚到的舊 persist 再覆蓋（PR #10）。process 退出
            # 會關掉 lock fd。舊 writer 只能在同一個 lifecycle epoch 放鎖。
            with self._persist_cond:
                lingering = self._persist_pending or self._persist_busy
                if lingering:
                    self._persist_lock_epoch = self._lifecycle_generation
                else:
                    self._persist_lock_epoch = 0
            if not lingering:
                self._instance_lock.release()

    def apply_settings(self, request: SettingsWriteRequest) -> Settings:
        """Persist first, then commit runtime. Failure leaves the previous generation."""

        # CONTRACT: persist 成功後 runtime 才生效；成功回傳＝新清單已在跑（PR #10）。
        # stop 後／start 前不得 commit _enabled，否則再 start 會以為沒有新增
        # provider，就不重建 _next_due。
        persist = False
        with self._apply_lock:
            if not self._running:
                raise ServiceNotRunningError()
            saved = self._settings_store.save(request)
            with self._state_lock:
                persist = self._commit_enabled(saved)
            self._wakeup.notify()
            # CONTRACT: 只在 _apply_lock 內 enqueue persist，fsync 仍在 writer。
            # 若等釋放 lock 才 enqueue，stop 會以為 writer idle 並放掉 instance lock（PR #10）。
            if persist:
                self._request_persist()
            self._publish_claude_descriptor(ready=True)
        self._consume_claude_mailbox_if_enabled()
        return saved

    def usage(self) -> UsageSnapshot | ErrorEnvelope:
        """Read the current projection and re-evaluate age. Never starts a collect.

        CONTRACT: GET consumer 不得觸發 provider request（PR #10）。
        """

        try:
            with self._state_lock:
                settings = self._runtime_settings
                snapshot = None if settings is None else self._cache.public_snapshot(settings)
            envelope = usage_error_envelope(settings=settings, snapshot=snapshot)
            if envelope is not None:
                return envelope
            assert snapshot is not None
            return snapshot
        except Exception:
            # SECURITY: do not stringify the exception; it may contain locals.
            return ErrorEnvelope(error=SNAPSHOT_UNAVAILABLE)

    def health(self) -> HealthDocument:
        with self._state_lock:
            document = health_document(
                settings=self._runtime_settings,
                cache_fault=self._cache.persistence_fault is not None,
            )
            # CONTRACT: collecting is true while a polled provider is due or
            # in flight, so the dashboard can finish a manual refresh even
            # when GET /usage is unchanged（desktop improvement 1）.
            if self._collect_busy_locked():
                return document.model_copy(update={"collecting": True})
            return document

    def current_settings(self) -> Settings | None:
        with self._state_lock:
            return self._runtime_settings

    def accounts(self) -> AccountsDocument:
        """Read in-memory account labels. Never starts provider I/O.

        CONTRACT: GET /accounts is a projection only. Disabled providers are
        omitted even if a late reader has not finished.
        """

        with self._state_lock:
            enabled = set(self._enabled)
            visible = {
                provider_id: label
                for provider_id, label in self._accounts.items()
                if provider_id in enabled
            }
        return build_accounts_document(visible)

    def request_manual_refresh(self) -> RefreshDocument:
        """Ask the scheduler to collect enabled Codex/Cursor now.

        CONTRACT: GET /usage still never starts collection. This method only
        marks due work; the existing per-provider single-flight slot still
        owns dispatch. Claude is event-driven and is never polled here.
        Manual refresh ignores the previous error category and does not
        change the automatic retry/backoff policy.

        FALLBACK: cooldown and in-flight skips leave last-good snapshots
        untouched. A later collect failure still merges through cache.py.
        """

        with self._apply_lock:
            if not self._running:
                raise ServiceNotRunningError()
            with self._state_lock:
                if self._runtime_settings is None:
                    raise SettingsConfigError()
                now = self._mono.monotonic()
                remaining = self._manual_refresh_retry_after_locked(now)
                if remaining > 0:
                    return refresh_document(
                        status="cooldown",
                        retry_after_seconds=remaining,
                        providers=(),
                    )
                polled = tuple(
                    provider_id
                    for provider_id in self._enabled
                    if provider_id in POLLED_PROVIDER_IDS
                )
                if not polled:
                    return refresh_document(
                        status="idle",
                        retry_after_seconds=0,
                        providers=(),
                    )
                started: list[EnabledProvider] = []
                already: list[EnabledProvider] = []
                for provider_id in polled:
                    # CONTRACT: any generation in-flight occupies the slot.
                    # Manual refresh must not open a second collect thread.
                    if provider_id in self._in_flight:
                        already.append(provider_id)
                        continue
                    started.append(provider_id)
                    # CONTRACT: ignore _next_due / failure backoff so a
                    # non-retryable last error can still be retried by hand.
                    self._next_due[provider_id] = now
                self._manual_refresh_available_at = now + float(MANUAL_REFRESH_COOLDOWN_SECONDS)
                if started:
                    document = refresh_document(
                        status="started",
                        retry_after_seconds=MANUAL_REFRESH_COOLDOWN_SECONDS,
                        providers=tuple(started),
                    )
                else:
                    document = refresh_document(
                        status="in_progress",
                        retry_after_seconds=MANUAL_REFRESH_COOLDOWN_SECONDS,
                        providers=tuple(already),
                    )
            self._wakeup.notify()
            return document

    def _manual_refresh_retry_after_locked(self, now: float) -> int:
        remaining = self._manual_refresh_available_at - now
        if remaining <= 0:
            return 0
        return min(MANUAL_REFRESH_COOLDOWN_SECONDS, math.ceil(remaining))

    def provider_generation(self, provider_id: EnabledProvider) -> int:
        with self._state_lock:
            return self._generations[provider_id]

    def ingest_claude_event(
        self,
        result: ProviderCollectionSuccess | ProviderCollectionFailure,
        *,
        generation: int,
    ) -> None:
        """Apply a typed Claude event. Mailbox I/O stays in the consume path（B2-05）。"""

        sanitized = invoke_collector(
            CLAUDE_PROVIDER_ID,
            lambda *, now, deadline_seconds: result,
            now=self._wall.now(),
            deadline_seconds=poll_timeout_seconds(CLAUDE_PROVIDER_ID),
        )
        persist = False
        with self._apply_lock:
            with self._state_lock:
                if (
                    not self._running
                    or CLAUDE_PROVIDER_ID not in self._enabled
                    or self._generations[CLAUDE_PROVIDER_ID] != generation
                ):
                    return
                persist = self._apply_merge(sanitized)
            if persist:
                self._request_persist()

    def _restore(self) -> bool:
        try:
            settings = self._settings_store.load()
        except SettingsConfigError:
            with self._state_lock:
                self._runtime_settings = None
                self._enabled = ()
                self._accounts.clear()
            return False
        self._cache.restore(settings)
        with self._state_lock:
            # CONTRACT: start 從 disk 重建排程，不信任 stop 後殘留的 _enabled（PR #10）。
            self._enabled = ()
            self._next_due.clear()
            return self._commit_enabled(settings)

    def _warn_if_settings_unreadable(self) -> None:
        """Emit a fixed CLI diagnostic when settings cannot be loaded.

        FALLBACK: damaged settings still start the process in degraded mode
        so GET /health can report config_error. The message must not include
        a filesystem path（B2-07）.
        """

        if self._stderr is None:
            return
        with self._state_lock:
            unreadable = self._runtime_settings is None
        if not unreadable:
            return
        try:
            self._stderr.write("agent_meter.service: Settings could not be read\n")
        except Exception:
            # SECURITY: diagnostic I/O must not stringify the exception.
            pass

    def _commit_enabled(self, settings: Settings) -> bool:
        previous = set(self._enabled)
        new = set(settings.enabled_providers)
        removed = previous - new
        added = new - previous
        self._runtime_settings = settings
        persist = False
        for provider_id in removed:
            # CONTRACT: disable 與 re-enable 都 bump generation，晚到結果不可回流（PR #10）。
            self._bump_generation(provider_id)
            self._next_due.pop(provider_id, None)
            self._failures.pop(provider_id, None)
            self._collectors.pop(provider_id, None)
            # SECURITY: disable immediately drops the in-memory account label.
            self._accounts.pop(provider_id, None)
        self._enabled = tuple(settings.enabled_providers)
        for provider_id in added:
            self._bump_generation(provider_id)
            self._failures[provider_id] = 0
            if provider_id == CLAUDE_PROVIDER_ID:
                persist = self._seed_claude_waiting() or persist
            elif provider_id in POLLED_PROVIDER_IDS:
                self._next_due[provider_id] = self._mono.monotonic()
        return persist

    def _seed_claude_waiting(self) -> bool:
        stored = self._cache.stored
        if stored is not None and CLAUDE_PROVIDER_ID in stored.providers:
            return False
        return self._apply_merge(CLAUDE_WAITING_FAILURE)

    def _bump_generation(self, provider_id: EnabledProvider) -> None:
        self._generations[provider_id] = self._generations[provider_id] + 1
        if provider_id == CLAUDE_PROVIDER_ID:
            # CONTRACT: off→on／restart 後舊 consumed marker 不得擋住新 generation
            # 的第一筆 event，也不得讓舊 event 因 marker 清空而被重放（B2-05）。
            self._claude_consumed_key = None

    def _run_scheduler(self) -> None:
        while True:
            with self._state_lock:
                if not self._running:
                    return
                due = self._due_providers()
                timeout = self._sleep_timeout()
            for provider_id in due:
                self._dispatch(provider_id)
            # CONTRACT: mailbox 只在 Claude enabled 時讀。GET /usage 不觸發這段 I/O（B2-05）。
            self._consume_claude_mailbox_if_enabled()
            self._wakeup.wait(timeout)

    def _collect_busy_locked(self) -> bool:
        if self._in_flight:
            return True
        now = self._mono.monotonic()
        return any(self._is_polled_due_locked(provider_id, now) for provider_id in self._enabled)

    def _due_providers(self) -> tuple[EnabledProvider, ...]:
        now = self._mono.monotonic()
        due: list[EnabledProvider] = []
        for provider_id in self._enabled:
            # CONTRACT: 任何 generation 的 in-flight 都佔 slot。re-enable 等
            # 舊 job 結束才 dispatch，避免同一 provider 兩條 collect 並行（PR #10）。
            if provider_id in self._in_flight:
                continue
            if self._is_polled_due_locked(provider_id, now):
                due.append(provider_id)
        return tuple(due)

    def _is_polled_due_locked(self, provider_id: EnabledProvider, now: float) -> bool:
        if provider_id not in POLLED_PROVIDER_IDS:
            return False
        scheduled = self._next_due.get(provider_id)
        return scheduled is not None and scheduled <= now

    def _sleep_timeout(self) -> float | None:
        now = self._mono.monotonic()
        waits: list[float] = []
        for provider_id in self._enabled:
            if provider_id not in POLLED_PROVIDER_IDS or provider_id in self._in_flight:
                continue
            scheduled = self._next_due.get(provider_id)
            if scheduled is None:
                continue
            waits.append(max(0.0, scheduled - now))
        if CLAUDE_PROVIDER_ID in self._enabled:
            waits.append(float(MAILBOX_POLL_INTERVAL_SECONDS))
        if not waits:
            return None
        return min(waits)

    def _dispatch(self, provider_id: EnabledProvider) -> None:
        with self._state_lock:
            if (
                not self._running
                or provider_id not in self._enabled
                or provider_id in self._in_flight
                or provider_id not in POLLED_PROVIDER_IDS
            ):
                return
            generation = self._generations[provider_id]
            self._in_flight[provider_id] = generation
            self._last_start[provider_id] = self._mono.monotonic()
        try:
            collector = self._collector_for(provider_id)
            # CONTRACT: collect workers are daemon threads. ThreadPoolExecutor
            # atexit joins non-daemon workers, so a stuck adapter would keep
            # `python -m agent_meter.service` alive after stop()（PR #10）。
            thread = Thread(
                target=self._run_job,
                args=(provider_id, generation, collector),
                name=f"agent-meter-collect-{provider_id}",
                daemon=True,
            )
            thread.start()
        except Exception:
            self._finish_job(provider_id, generation, self._internal_failure(provider_id))

    def _collector_for(self, provider_id: EnabledProvider) -> ProviderCollector:
        with self._state_lock:
            cached = self._collectors.get(provider_id)
        if cached is not None:
            return cached
        collector = self._factory.collector_for(provider_id)
        with self._state_lock:
            self._collectors[provider_id] = collector
        return collector

    def _run_job(
        self,
        provider_id: EnabledProvider,
        generation: int,
        collector: ProviderCollector,
    ) -> None:
        started = self._mono.monotonic()
        result = invoke_collector(
            provider_id,
            collector,
            now=self._wall.now(),
            deadline_seconds=poll_timeout_seconds(provider_id),
        )
        duration = self._mono.monotonic() - started
        try:
            # CONTRACT: merge usage first so cards update even if the account
            # reader is slow. Keep the collect slot until the account label is
            # refreshed, so the next poll cannot overlap this provider.
            self._finish_job(provider_id, generation, result, duration, release_slot=False)
            self._refresh_account(provider_id, generation)
        finally:
            self._release_collect_slot(provider_id, generation)

    def _finish_job(
        self,
        provider_id: EnabledProvider,
        generation: int,
        result: ProviderCollectionSuccess | ProviderCollectionFailure,
        duration: float = 0.0,
        *,
        release_slot: bool = True,
    ) -> None:
        discarded = False
        retry = 0
        persist = False
        try:
            with self._state_lock:
                stale = (
                    not self._running
                    or provider_id not in self._enabled
                    or self._generations.get(provider_id) != generation
                )
                if stale:
                    # CONTRACT: 舊 generation 的 success／failure 都不寫 cache（PR #10）。
                    discarded = True
                else:
                    persist = self._apply_merge(result)
                    if isinstance(result, ProviderCollectionSuccess):
                        self._failures[provider_id] = 0
                        delay = float(poll_interval_seconds(provider_id))
                        start = self._last_start.get(provider_id, self._mono.monotonic())
                        nxt = start + delay
                        now = self._mono.monotonic()
                        self._next_due[provider_id] = now if nxt < now else nxt
                    else:
                        self._failures[provider_id] = self._failures.get(provider_id, 0) + 1
                        retry = self._failures[provider_id]
                        # FALLBACK: encrypted or otherwise unusable login
                        # cannot recover by polling. Drop the due time so the
                        # scheduler stays idle for this provider until
                        # re-enable or restart（desktop improvement 1）.
                        if should_auto_retry_poll(result.category):
                            delay = float(poll_retry_delay_seconds(retry, provider_id))
                            self._next_due[provider_id] = self._mono.monotonic() + delay
                        else:
                            self._next_due.pop(provider_id, None)
            # CONTRACT: persist enqueue 必須在釋放 collect slot 之前，stop 才
            # 看得到 writer 仍 busy（PR #10）。fsync 本身仍在獨立 writer。
            if persist:
                self._request_persist()
            self._wakeup.notify()
        finally:
            if release_slot:
                self._release_collect_slot(provider_id, generation)
        try:
            self._log_collection(
                provider_id, result, duration=duration, retry=retry, discarded=discarded
            )
        except Exception:
            # SECURITY: diagnostic I/O must not stick the collect slot or
            # stringify the exception (PR #10).
            pass

    def _apply_merge(self, result: ProviderCollectionSuccess | ProviderCollectionFailure) -> bool:
        previous = dict(self._cache.stored.providers) if self._cache.stored is not None else {}
        merged = merge_collection_results(previous, (result,), settings=self._stale_settings)
        if not merged:
            return False
        snapshot = build_snapshot(merged, now=self._wall.now())
        self._cache.remember(snapshot)
        return True

    def _ensure_persist_writer(self) -> None:
        with self._persist_cond:
            self._spawn_persist_writer_locked()

    def _request_persist(self) -> None:
        with self._persist_cond:
            self._spawn_persist_writer_locked()
            self._persist_pending = True
            self._persist_cond.notify_all()

    def _spawn_persist_writer_locked(self) -> None:
        writer = self._persist_writer
        if writer is not None and writer.is_alive():
            return
        thread = Thread(
            target=self._run_persist_writer,
            name="agent-meter-persist",
            daemon=True,
        )
        self._persist_writer = thread
        thread.start()

    def _run_persist_writer(self) -> None:
        while True:
            with self._persist_cond:
                while not self._persist_pending:
                    self._persist_cond.wait()
                self._persist_pending = False
                self._persist_busy = True
            try:
                with self._persist_lock:
                    try:
                        self._cache.persist()
                    except CacheSaveError:
                        pass
            finally:
                with self._persist_cond:
                    self._persist_busy = False
                    idle = not self._persist_pending
                    epoch = self._persist_lock_epoch
                    generation = self._lifecycle_generation
                    should_release = idle and epoch != 0 and epoch == generation
                    if should_release:
                        self._persist_lock_epoch = 0
                        self._instance_lock.release()
                    self._persist_cond.notify_all()

    def _wait_for_idle(self) -> None:
        deadline = time.monotonic() + self._shutdown_deadline_seconds
        while time.monotonic() < deadline:
            with self._state_lock:
                collecting = bool(self._in_flight)
            with self._persist_cond:
                persisting = self._persist_pending or self._persist_busy
            if not collecting and not persisting:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.01, remaining))

    def _publish_claude_descriptor(self, *, ready: bool) -> None:
        with self._state_lock:
            descriptor = ClaudeMailboxDescriptor(
                descriptor_version=1,
                service_ready=ready,
                claude_enabled=ready and CLAUDE_PROVIDER_ID in self._enabled,
                service_generation=self._mailbox_service_generation,
                provider_generation=self._generations["claude"],
            )
        try:
            self._mailbox.publish_descriptor(descriptor)
        except ClaudeMailboxError:
            # FALLBACK: mailbox 發佈失敗不得擋住其他 provider 或讓 start 失敗（B2-05）。
            return

    def _consume_claude_mailbox_if_enabled(self) -> None:
        with self._state_lock:
            if not self._running or CLAUDE_PROVIDER_ID not in self._enabled:
                # CONTRACT: disabled 時不讀 mailbox、不 parse raw、不寫 event（B2-05）。
                return
            generation = self._generations[CLAUDE_PROVIDER_ID]
            service_generation = self._mailbox_service_generation
            consumed = self._claude_consumed_key
            now = self._wall.now()
        try:
            event = self._mailbox.load_event()
        except Exception:
            # FALLBACK: mailbox permission／symlink 不得中斷 scheduler 或其他 provider。
            return
        if event is None:
            return
        if (
            event.service_generation != service_generation
            or event.provider_generation != generation
        ):
            # CONTRACT: 舊 generation／上次 service 殘留 event 不得套用（B2-05）。
            return
        if not observed_at_is_usable(event.observed_at, now=now):
            return
        key = event_sort_key(event)
        if consumed is not None and key <= consumed:
            # CONTRACT: 重讀同一 event 或較舊 event 不得重設 collected_at（B2-05）。
            return
        self.ingest_claude_event(collection_result_from_event(event), generation=generation)
        with self._state_lock:
            if (
                self._running
                and CLAUDE_PROVIDER_ID in self._enabled
                and self._generations[CLAUDE_PROVIDER_ID] == generation
            ):
                self._claude_consumed_key = key

    def _release_collect_slot(self, provider_id: EnabledProvider, generation: int) -> None:
        with self._state_lock:
            if self._in_flight.get(provider_id) == generation:
                self._in_flight.pop(provider_id, None)
        self._wakeup.notify()

    def _refresh_account(self, provider_id: EnabledProvider, generation: int) -> None:
        label: AccountLabel | None
        try:
            reader = self._account_factory.reader_for(provider_id)
            label = reader()
        except Exception:
            # FALLBACK: logout, timeout, or malformed account data clears the
            # previous label so a switched account cannot linger.
            label = None
        with self._state_lock:
            if (
                not self._running
                or provider_id not in self._enabled
                or self._generations.get(provider_id) != generation
            ):
                return
            if label is None:
                self._accounts.pop(provider_id, None)
            else:
                self._accounts[provider_id] = label

    def _internal_failure(self, provider_id: str) -> ProviderCollectionFailure:
        return ProviderCollectionFailure(
            provider_id=provider_id,
            source=_PROVIDER_SOURCES.get(provider_id, "collector"),
            category="internal",
            message="Provider collection failed",
            retryable=True,
        )

    def _log_collection(
        self,
        provider_id: str,
        result: ProviderCollectionSuccess | ProviderCollectionFailure,
        *,
        duration: float,
        retry: int,
        discarded: bool,
    ) -> None:
        if self._stderr is None:
            return
        if discarded:
            status = "discarded"
            category = "ok" if isinstance(result, ProviderCollectionSuccess) else result.category
        elif isinstance(result, ProviderCollectionSuccess):
            status = "ok"
            category = "ok"
        else:
            status = "failure"
            category = result.category
        duration_ms = int(round(duration * 1000))
        self._stderr.write(
            f"{provider_id} result={status} duration_ms={duration_ms} category={category} retry={retry}\n"
        )
