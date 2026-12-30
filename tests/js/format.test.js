import assert from "node:assert/strict";
import test from "node:test";

import {
  formatCollectedAt,
  formatDataAge,
  formatOptionalNumber,
  formatPercentage,
  formatResetCountdown,
  formatResetDate,
} from "../../src/agent_meter/assets/dashboard/format.js";
import { loadJson } from "./helpers.js";

const NOW = 2_000_000_000;

test("zero remaining percentage is a real value", () => {
  const snapshot = loadJson("contracts/ok-zero-and-full.json");
  const zero = snapshot.providers.codex.meters[0].remaining_percentage;
  assert.equal(zero, 0);
  assert.equal(formatPercentage(zero), "0%");
  assert.equal(formatOptionalNumber(0), "0");
});

test("null and missing values render as em dash, not zero", () => {
  assert.equal(formatPercentage(null), "—");
  assert.equal(formatPercentage(undefined), "—");
  assert.equal(formatOptionalNumber(null), "—");
  assert.equal(formatCollectedAt(null), "—");
  assert.equal(formatResetCountdown(null, NOW), "—");
});

test("past reset waits for update and does not become 100%", () => {
  assert.equal(formatResetCountdown(NOW - 1, NOW), "等待更新");
  assert.equal(formatResetCountdown(NOW, NOW), "等待更新");
  assert.notEqual(formatResetCountdown(NOW - 5, NOW), "100%");
});

test("future reset countdown uses the fake clock", () => {
  assert.equal(formatResetCountdown(NOW + 65, NOW), "1 分 5 秒");
});

test("cursor reset date shows UTC month and day without a countdown", () => {
  assert.equal(formatResetDate("03-07"), "3 月 7 日重置（UTC）");
  assert.equal(formatResetDate("13-07"), "—");
});

test("data age uses collected_at, not generated_at", () => {
  const snapshot = loadJson("contracts/ok.json");
  assert.notEqual(snapshot.generated_at, snapshot.providers.codex.collected_at);
  assert.equal(formatDataAge(snapshot.providers.codex.collected_at, snapshot.generated_at), "20 秒");
  assert.equal(formatCollectedAt(snapshot.providers.codex.collected_at), "2033-05-18 03:33:00 UTC");
});
