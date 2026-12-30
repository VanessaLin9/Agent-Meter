/**
 * Display formatters for normalized meter fields.
 *
 * Responsibility: turn optional numbers, timestamps, and reset times into
 * plain text. Non-goals: fetching, DOM, or provider-specific parsing.
 *
 * Inputs: remaining_percentage / used / reset_at / collected_at.
 * Units: timestamps are UTC Unix seconds; percentages are 0–100.
 * Contract: docs/contracts/usage-api.md. Missing is not zero.
 * Fallback owner: view.js. generated_at is never used as data age.
 */

import { COPY } from "./copy.js";

export function isPresentNumber(value) {
  return typeof value === "number" && Number.isFinite(value);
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

export function formatCollectedAt(collectedAt) {
  if (!isPresentNumber(collectedAt) || collectedAt < 0 || !Number.isInteger(collectedAt)) {
    return COPY.missing;
  }
  const date = new Date(collectedAt * 1000);
  if (Number.isNaN(date.getTime())) {
    return COPY.missing;
  }
  const iso = date.toISOString().replace("T", " ").replace(".000Z", " UTC");
  return iso;
}

export function formatDataAge(collectedAt, nowSeconds) {
  if (!isPresentNumber(collectedAt) || !isPresentNumber(nowSeconds)) {
    return COPY.missing;
  }
  const age = Math.max(0, Math.floor(nowSeconds - collectedAt));
  return `${String(age)} 秒`;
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

export function formatResetCountdown(resetAt, nowSeconds) {
  if (resetAt === null || resetAt === undefined) {
    return COPY.missing;
  }
  if (!isPresentNumber(resetAt) || !Number.isInteger(resetAt) || resetAt < 0) {
    return COPY.missing;
  }
  if (!isPresentNumber(nowSeconds)) {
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
  const parts = [];
  if (days > 0) {
    parts.push(`${String(days)} 天`);
  }
  if (hours > 0 || days > 0) {
    parts.push(`${String(hours)} 小時`);
  }
  if (minutes > 0 || hours > 0 || days > 0) {
    parts.push(`${String(minutes)} 分`);
  }
  parts.push(`${String(seconds)} 秒`);
  return parts.join(" ");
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
