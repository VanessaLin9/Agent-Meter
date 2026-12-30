import assert from "node:assert/strict";
import test from "node:test";

import { COPY } from "../../src/agent_meter/assets/dashboard/copy.js";
import {
  formatCollectedAt,
  formatDataAge,
  formatOptionalNumber,
  formatPercentage,
  formatResetCountdown,
  formatResetDate,
  formatResetDisplay,
  formatUnitValue,
  formatUpdatedLine,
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

test("cursor reset date shows UTC month and day without a countdown", () => {
  assert.equal(formatResetDate("03-07"), "3 月 7 日重置（UTC）");
  assert.equal(formatResetDate("13-07"), "—");
});

test("reset display uses injected local time plus a short countdown", () => {
  const resetAt = NOW + 6 * 86400 + 21 * 3600;
  const text = formatResetDisplay(resetAt, NOW, "UTC");
  assert.match(text, /（6 天 21 小時後）$/);
  assert.equal(text.includes("秒"), false);
  assert.equal(formatResetDisplay(resetAt, NOW, "Asia/Taipei").includes("（6 天 21 小時後）"), true);
});

test("data age uses collected_at, not generated_at, and skips raw seconds", () => {
  const snapshot = loadJson("contracts/ok.json");
  const collectedAt = snapshot.providers.codex.collected_at;
  assert.notEqual(snapshot.generated_at, collectedAt);
  assert.equal(formatDataAge(collectedAt, snapshot.generated_at), COPY.updatedJustNow);
  assert.equal(formatDataAge(collectedAt, collectedAt + 129), `2 ${COPY.updatedMinutesAgo}`);
  assert.equal(formatDataAge(collectedAt, collectedAt + 2 * 3600), `2 ${COPY.updatedHoursAgo}`);
  assert.equal(formatDataAge(collectedAt, collectedAt + 3 * 86400), `3 ${COPY.updatedDaysAgo}`);
  assert.equal(formatDataAge(collectedAt, collectedAt + 129).includes("秒"), false);
  assert.equal(formatCollectedAt(collectedAt, "UTC"), "2033/5/18 03:33");
});

test("updated line joins relative age with injected local time", () => {
  const collectedAt = CROSS_DAY_UTC;
  const nowSeconds = collectedAt + 120;
  assert.equal(
    formatUpdatedLine(collectedAt, nowSeconds, "UTC"),
    `2 ${COPY.updatedMinutesAgo}（5/18 16:30）`,
  );
  assert.equal(
    formatUpdatedLine(collectedAt, nowSeconds, "Asia/Taipei"),
    `2 ${COPY.updatedMinutesAgo}（5/19 00:30）`,
  );
  assert.equal(formatUpdatedLine(null, nowSeconds, "UTC"), "—");
});

test("amount fields keep the currency unit, including zero", () => {
  assert.equal(formatUnitValue(0, "currency", "USD"), "0 USD");
  assert.equal(formatUnitValue(7.6, "currency", "USD"), "7.6 USD");
  assert.equal(formatUnitValue(20, "currency", "USD"), "20 USD");
  assert.equal(formatUnitValue(null, "currency", "USD"), "—");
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
