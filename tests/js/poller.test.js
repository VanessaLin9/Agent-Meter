import assert from "node:assert/strict";
import test from "node:test";

import {
  MAX_BACKOFF_MS,
  POLL_INTERVAL_MS,
  createPoller,
  nextBackoffMs,
} from "../../src/agent_meter/assets/dashboard/poller.js";
import { createFakeTime } from "./helpers.js";

test("backoff is bounded at 30 seconds", () => {
  assert.equal(nextBackoffMs(0), POLL_INTERVAL_MS);
  assert.equal(nextBackoffMs(1), 10_000);
  assert.equal(nextBackoffMs(2), 20_000);
  assert.equal(nextBackoffMs(3), MAX_BACKOFF_MS);
  assert.equal(nextBackoffMs(8), MAX_BACKOFF_MS);
});

test("poller waits about 5 seconds and does not overlap", async () => {
  const clock = createFakeTime();
  let runs = 0;
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  const poller = createPoller({
    runCycle: async () => {
      runs += 1;
      if (runs === 1) {
        await gate;
      }
      return true;
    },
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
  });
  poller.start();
  await clock.flush();
  assert.equal(runs, 1);
  await clock.advance(POLL_INTERVAL_MS);
  assert.equal(runs, 1);
  release();
  await clock.flush();
  await clock.advance(POLL_INTERVAL_MS);
  assert.equal(runs, 2);
  poller.stop();
});

test("failure backs off and recovery resyncs on the successful cycle", async () => {
  const clock = createFakeTime();
  const outcomes = [false, false, true];
  let runs = 0;
  const poller = createPoller({
    runCycle: async () => {
      const ok = outcomes[Math.min(runs, outcomes.length - 1)];
      runs += 1;
      return ok;
    },
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
  });
  poller.start();
  await clock.flush();
  assert.equal(runs, 1);
  await clock.advance(10_000);
  assert.equal(runs, 2);
  await clock.advance(20_000);
  assert.equal(runs, 3);
  assert.equal(poller.consecutiveFailures(), 0);
  await clock.advance(POLL_INTERVAL_MS);
  assert.equal(runs, 4);
  poller.stop();
});

test("stop clears pending timers", async () => {
  const clock = createFakeTime();
  const poller = createPoller({
    runCycle: async () => true,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
  });
  poller.start();
  await clock.flush();
  assert.equal(poller.pendingTimerCount(), 1);
  poller.stop();
  assert.equal(poller.pendingTimerCount(), 0);
  assert.equal(clock.pendingCount(), 0);
});
