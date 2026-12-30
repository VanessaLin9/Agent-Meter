import assert from "node:assert/strict";
import test from "node:test";

import {
  formatCollectedAt,
  formatDataAge,
  formatOptionalNumber,
  formatPercentage,
  formatResetCountdown,
  formatResetDisplay,
} from "../../src/agent_meter/assets/dashboard/format.js";
import { loadJson } from "./helpers.js";

const NOW = 2_000_000_000;
// 2033-05-18 16:30:00 UTC is already 2033-05-19 00:30 in Asia/Taipei.
const CROSS_DAY_UTC = Date.UTC(2033, 4, 18, 16, 30, 0) / 1000;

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
  assert.equal(formatCollectedAt(null, "UTC"), "—");
  assert.equal(formatResetCountdown(null, NOW), "—");
  assert.equal(formatResetDisplay(null, NOW, "UTC"), "—");
});

test("past reset waits for update and does not become 100%", () => {
  assert.equal(formatResetCountdown(NOW - 1, NOW), "等待更新");
  assert.equal(formatResetCountdown(NOW, NOW), "等待更新");
  assert.equal(formatResetDisplay(NOW - 5, NOW, "UTC"), "等待更新");
  assert.notEqual(formatResetCountdown(NOW - 5, NOW), "100%");
});

test("future reset countdown uses the fake clock and stays short", () => {
  assert.equal(formatResetCountdown(NOW + 65, NOW), "1 分後");
  assert.equal(formatResetCountdown(NOW + 6 * 86400 + 21 * 3600 + 16 * 60 + 48, NOW), "6 天 21 小時後");
});

test("reset display uses injected local time plus a short countdown", () => {
  const resetAt = NOW + 6 * 86400 + 21 * 3600;
  const text = formatResetDisplay(resetAt, NOW, "UTC");
  assert.match(text, /（6 天 21 小時後）$/);
  assert.equal(text.includes("秒"), false);
  assert.equal(formatResetDisplay(resetAt, NOW, "Asia/Taipei").includes("（6 天 21 小時後）"), true);
});

test("data age uses collected_at, not generated_at", () => {
  const snapshot = loadJson("contracts/ok.json");
  assert.notEqual(snapshot.generated_at, snapshot.providers.codex.collected_at);
  assert.equal(
    formatDataAge(snapshot.providers.codex.collected_at, snapshot.generated_at),
    "20 秒前更新",
  );
  assert.equal(formatCollectedAt(snapshot.providers.codex.collected_at, "UTC"), "2033/5/18 03:33");
});

test("collected time follows the injected time zone across midnight", () => {
  assert.equal(formatCollectedAt(CROSS_DAY_UTC, "UTC"), "2033/5/18 16:30");
  assert.equal(formatCollectedAt(CROSS_DAY_UTC, "Asia/Taipei"), "2033/5/19 00:30");
  assert.notEqual(
    formatCollectedAt(CROSS_DAY_UTC, "UTC"),
    formatCollectedAt(CROSS_DAY_UTC, "Asia/Taipei"),
  );
});

test("reset local clock also crosses the date line in Asia/Taipei", () => {
  const resetAt = CROSS_DAY_UTC + 3600;
  const nowSeconds = CROSS_DAY_UTC;
  const utcText = formatResetDisplay(resetAt, nowSeconds, "UTC");
  const taipeiText = formatResetDisplay(resetAt, nowSeconds, "Asia/Taipei");
  assert.equal(utcText.startsWith("5/18 17:30"), true);
  assert.equal(taipeiText.startsWith("5/19 01:30"), true);
  assert.equal(utcText.endsWith("（1 小時後）"), true);
  assert.equal(taipeiText.endsWith("（1 小時後）"), true);
});
