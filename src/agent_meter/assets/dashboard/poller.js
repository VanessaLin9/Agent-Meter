/**
 * Bounded dashboard poller with overlap protection and unload cleanup.
 *
 * Responsibility: run one refresh cycle about every 5 seconds, back off up
 * to 30 seconds after failure, and stop timers on demand. Non-goals:
 * provider collection or using generated_at as freshness.
 *
 * Inputs: injected clock/timers and an async cycle that returns success.
 * Units: delays are milliseconds.
 * Contract: GET endpoints never start collection.
 * Fallback owner: dashboard.js marks Collector offline after cycle failure.
 */

export const POLL_INTERVAL_MS = 5000;
export const MAX_BACKOFF_MS = 30000;
export const COUNTDOWN_INTERVAL_MS = 1000;

export function nextBackoffMs(consecutiveFailures, intervalMs = POLL_INTERVAL_MS, maxMs = MAX_BACKOFF_MS) {
  if (consecutiveFailures <= 0) {
    return intervalMs;
  }
  const delay = intervalMs * 2 ** consecutiveFailures;
  return delay > maxMs ? maxMs : delay;
}

export function createPoller({
  runCycle,
  setTimeoutFn,
  clearTimeoutFn,
  intervalMs = POLL_INTERVAL_MS,
  maxBackoffMs = MAX_BACKOFF_MS,
}) {
  let timerId = null;
  let stopped = true;
  let inFlight = false;
  let failures = 0;
  let generation = 0;

  function clearTimer() {
    if (timerId !== null) {
      clearTimeoutFn(timerId);
      timerId = null;
    }
  }

  function schedule(delay) {
    clearTimer();
    if (stopped) {
      return;
    }
    const scheduledGeneration = generation;
    timerId = setTimeoutFn(() => {
      timerId = null;
      if (stopped || scheduledGeneration !== generation) {
        return;
      }
      void tick();
    }, delay);
  }

  async function tick() {
    if (stopped || inFlight) {
      return;
    }
    inFlight = true;
    let ok = false;
    try {
      ok = Boolean(await runCycle());
    } catch {
      ok = false;
    } finally {
      inFlight = false;
    }
    if (stopped) {
      return;
    }
    if (ok) {
      // FALLBACK: recovery resyncs immediately on this successful cycle, then
      // returns to the normal interval.
      failures = 0;
      schedule(intervalMs);
      return;
    }
    failures += 1;
    schedule(nextBackoffMs(failures, intervalMs, maxBackoffMs));
  }

  return {
    start() {
      stopped = false;
      generation += 1;
      failures = 0;
      void tick();
    },
    stop() {
      stopped = true;
      generation += 1;
      clearTimer();
    },
    isStopped() {
      return stopped;
    },
    pendingTimerCount() {
      return timerId === null ? 0 : 1;
    },
    consecutiveFailures() {
      return failures;
    },
    inFlight() {
      return inFlight;
    },
  };
}
