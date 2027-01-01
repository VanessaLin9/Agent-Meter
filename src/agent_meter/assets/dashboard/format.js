/**
 * Display formatters for normalized meter fields.
 *
 * Responsibility: turn optional numbers, timestamps, and reset times into
 * plain text. Non-goals: fetching, DOM, or provider-specific parsing.
 *
 * Inputs: remaining_percentage / used / reset_at / collected_at, plus an
 * optional IANA timeZone for tests. Units: timestamps are UTC Unix seconds;
 * percentages are 0–100. Display clocks use the injected zone or the runtime
 * local zone.
 * Contract: docs/contracts/usage-api.md. Missing is not zero.
 * Fallback owner: view.js. generated_at is never used as data age.
 */

import { COPY } from "./copy.js";

export const LOW_REMAINING_PERCENT = 20;

export function isPresentNumber(value) {
  return typeof value === "number" && Number.isFinite(value);
}

export function isLowRemaining(value) {
  // CONTRACT: 20% 以下 includes 20. Color is not the only signal; callers add text.
  return isPresentNumber(value) && value <= LOW_REMAINING_PERCENT;
}

export function formatOptionalNumber(value) {
  // CONTRACT: 0 is a real value. Do not use truthy fallbacks.
  if (!isPresentNumber(value)) {
    return COPY.missing;
  }
  return String(value);
}

export function formatPercentage(value) {
  if (!isPresentNumber(value)) {
    return COPY.missing;
  }
  return `${String(value)}%`;
}

function isUnixSeconds(value) {
  return isPresentNumber(value) && value >= 0 && Number.isInteger(value);
}

function zonedParts(unixSeconds, timeZone) {
  const date = new Date(unixSeconds * 1000);
  if (Number.isNaN(date.getTime())) {
    return null;
  }
  const options = {
    year: "numeric",
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  };
  if (typeof timeZone === "string" && timeZone !== "") {
    options.timeZone = timeZone;
  }
  try {
    // CONTRACT: tests inject timeZone so results do not depend on the machine zone.
    const parts = new Intl.DateTimeFormat("en-US", options).formatToParts(date);
    const mapped = {};
    for (const part of parts) {
      mapped[part.type] = part.value;
    }
    if (!mapped.year || !mapped.month || !mapped.day || !mapped.hour || !mapped.minute) {
      return null;
    }
    return mapped;
  } catch {
    // FALLBACK: unknown timeZone names must not crash the dashboard.
    return null;
  }
}

function formatZonedClock(unixSeconds, timeZone, { withYear }) {
  if (!isUnixSeconds(unixSeconds)) {
    return COPY.missing;
  }
  const parts = zonedParts(unixSeconds, timeZone);
  if (!parts) {
    return COPY.missing;
  }
  const clock = `${parts.hour}:${parts.minute}`;
  if (withYear) {
    return `${parts.year}/${parts.month}/${parts.day} ${clock}`;
  }
  return `${parts.month}/${parts.day} ${clock}`;
}

export function formatCollectedAt(collectedAt, timeZone) {
  return formatZonedClock(collectedAt, timeZone, { withYear: true });
}

export function formatLocalMonthDayTime(unixSeconds, timeZone) {
  return formatZonedClock(unixSeconds, timeZone, { withYear: false });
}

export function formatDataAge(collectedAt, nowSeconds) {
  if (!isPresentNumber(collectedAt) || !isPresentNumber(nowSeconds)) {
    return COPY.missing;
  }
  // CONTRACT: age is shown in minutes, hours, or days. Sub-minute ages are not raw seconds.
  const age = Math.max(0, Math.floor(nowSeconds - collectedAt));
  if (age < 60) {
    return COPY.updatedJustNow;
  }
  const minutes = Math.floor(age / 60);
  if (minutes < 60) {
    return `${String(minutes)} ${COPY.updatedMinutesAgo}`;
  }
  const hours = Math.floor(age / 3600);
  if (hours < 24) {
    return `${String(hours)} ${COPY.updatedHoursAgo}`;
  }
  return `${String(Math.floor(age / 86400))} ${COPY.updatedDaysAgo}`;
}

export function formatUpdatedLine(collectedAt, nowSeconds, timeZone) {
  const ageText = formatDataAge(collectedAt, nowSeconds);
  const local = formatLocalMonthDayTime(collectedAt, timeZone);
  if (ageText === COPY.missing || local === COPY.missing) {
    return COPY.missing;
  }
  return `${ageText}（${local}）`;
}

export function formatResetDate(resetDate) {
  if (typeof resetDate !== "string") {
    return COPY.missing;
  }
  const match = /^(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$/.exec(resetDate);
  if (!match) {
    return COPY.missing;
  }
  const month = String(Number(match[1]));
  const day = String(Number(match[2]));
  return `${month} 月 ${day} 日重置（UTC）`;
}

export function formatShortReset(resetAt, nowSeconds) {
  // Largest unit only, for the mini card. Empty means there is nothing to show.
  if (!isUnixSeconds(resetAt) || !isPresentNumber(nowSeconds)) {
    return "";
  }
  const remaining = resetAt - nowSeconds;
  if (remaining <= 0) {
    return COPY.waitingReset;
  }
  if (remaining >= 86400) {
    return `${String(Math.floor(remaining / 86400))} 天後重置`;
  }
  if (remaining >= 3600) {
    return `${String(Math.floor(remaining / 3600))} 小時後重置`;
  }
  return `${String(Math.max(1, Math.floor(remaining / 60)))} 分後重置`;
}

export function formatShortResetDate(resetDate) {
  // CONTRACT: a UTC calendar day only. Never add a clock time or countdown.
  const match =
    typeof resetDate === "string"
      ? /^(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$/.exec(resetDate)
      : null;
  return match ? `${String(Number(match[1]))}/${String(Number(match[2]))} 重置` : "";
}

export function formatResetCountdown(resetAt, nowSeconds) {
  if (resetAt === null || resetAt === undefined) {
    return COPY.missing;
  }
  if (!isUnixSeconds(resetAt) || !isPresentNumber(nowSeconds)) {
    return COPY.missing;
  }
  // FALLBACK: a past reset is waiting for the next collection, never 100%.
  if (resetAt <= nowSeconds) {
    return COPY.waitingReset;
  }
  let remaining = resetAt - nowSeconds;
  const days = Math.floor(remaining / 86400);
  remaining -= days * 86400;
  const hours = Math.floor(remaining / 3600);
  remaining -= hours * 3600;
  const minutes = Math.floor(remaining / 60);
  const seconds = remaining - minutes * 60;
  if (days > 0) {
    return hours > 0 ? `${String(days)} 天 ${String(hours)} 小時後` : `${String(days)} 天後`;
  }
  if (hours > 0) {
    return minutes > 0 ? `${String(hours)} 小時 ${String(minutes)} 分後` : `${String(hours)} 小時後`;
  }
  if (minutes > 0) {
    return `${String(minutes)} 分後`;
  }
  return `${String(seconds)} 秒後`;
}

export function formatResetDisplay(resetAt, nowSeconds, timeZone) {
  if (resetAt === null || resetAt === undefined) {
    return COPY.missing;
  }
  if (!isUnixSeconds(resetAt) || !isPresentNumber(nowSeconds)) {
    return COPY.missing;
  }
  if (resetAt <= nowSeconds) {
    return COPY.waitingReset;
  }
  const local = formatLocalMonthDayTime(resetAt, timeZone);
  const countdown = formatResetCountdown(resetAt, nowSeconds);
  if (local === COPY.missing || countdown === COPY.missing) {
    return COPY.missing;
  }
  return `${local}（${countdown}）`;
}

export function formatUnitValue(value, unit, currencyCode) {
  if (!isPresentNumber(value)) {
    return COPY.missing;
  }
  if (unit === "percent") {
    return formatPercentage(value);
  }
  if (unit === "currency") {
    const code = typeof currencyCode === "string" && currencyCode !== "" ? currencyCode : "";
    return code === "" ? String(value) : `${String(value)} ${code}`;
  }
  if (typeof unit === "string" && unit !== "") {
    return `${String(value)} ${unit}`;
  }
  return String(value);
}
