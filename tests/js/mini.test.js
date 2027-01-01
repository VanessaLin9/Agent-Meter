import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

import { COPY } from "../../src/agent_meter/assets/dashboard/copy.js";
import {
  formatShortReset,
  formatShortResetDate,
} from "../../src/agent_meter/assets/dashboard/format.js";
import { renderDashboard } from "../../src/agent_meter/assets/dashboard/render.js";
import { buildViewModel } from "../../src/agent_meter/assets/dashboard/view.js";
import { ASSETS, createFakeDocument, loadJson } from "./helpers.js";

const NOW = 2_000_000_000;

function viewFor(overrides = {}) {
  const snapshot = loadJson("contracts/ok.json");
  return buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["claude", "cursor", "codex"] },
    draft: ["codex", "cursor", "claude"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot,
    lastGoodSnapshot: snapshot,
    usageCode: "",
    collectorOffline: false,
    nowSeconds: NOW,
    timeZone: "UTC",
    ...overrides,
  });
}

function findAll(node, className) {
  const own = String(node.className).split(" ").includes(className) ? [node] : [];
  return [...own, ...node.children.flatMap((child) => findAll(child, className))];
}

function paint(view) {
  const document = createFakeDocument();
  renderDashboard(document, view);
  return document;
}

test("each provider leads with its tightest quota in a fixed order", () => {
  const snapshot = loadJson("contracts/ok.json");
  snapshot.providers.codex.meters[0].remaining_percentage = 90;
  snapshot.providers.codex.meters[1].remaining_percentage = 30;
  const { rows } = viewFor({ snapshot }).mini;
  assert.deepEqual(rows.map((row) => row.providerId), ["codex", "cursor", "claude"]);
  assert.equal(rows[0].headline, "30%");
  assert.equal(rows[0].meters[0].label, "每週");
  assert.equal(rows[0].meters[1].valueText, "90%");
  assert.equal(rows[2].title, "Claude");
});

test("low quota at 20 percent marks the row with text, not color alone", () => {
  const snapshot = loadJson("contracts/ok.json");
  snapshot.providers.codex.meters[0].remaining_percentage = 20;
  snapshot.providers.claude.meters[0].remaining_percentage = 20.1;
  snapshot.providers.claude.meters[1].remaining_percentage = 90;
  const view = viewFor({ snapshot });
  assert.deepEqual(view.mini.rows.map((row) => row.low), [true, false, false]);
  const cards = paint(view).getElementById("mini-cards");
  const marks = findAll(cards, "mini-warn");
  assert.equal(marks.length, 1);
  assert.equal(marks[0].getAttribute("aria-label"), COPY.lowQuota);
});

test("zero stays 0% and missing data stays a dash", () => {
  const snapshot = loadJson("contracts/ok.json");
  snapshot.providers.codex.meters[0].remaining_percentage = 0;
  snapshot.providers.cursor = {
    ...snapshot.providers.cursor,
    status: "unavailable",
    meters: [],
    error: { category: "not_authenticated", code: "login", message: "x", retryable: false },
  };
  const { rows } = viewFor({ snapshot }).mini;
  assert.equal(rows[0].headline, "0%");
  assert.equal(rows[1].headline, COPY.missing);
  assert.equal(rows[1].statusText, "尚未登入");
  assert.notEqual(rows[2].headline, COPY.missing);
});

test("offline keeps the last numbers and names the oldest data age", () => {
  const lastGood = loadJson("contracts/ok.json");
  lastGood.providers.codex.collected_at = NOW - 7200;
  lastGood.providers.cursor.collected_at = NOW - 60;
  lastGood.providers.claude.collected_at = NOW - 60;
  const { mini } = viewFor({
    snapshot: null,
    lastGoodSnapshot: lastGood,
    collectorOffline: true,
  });
  assert.equal(mini.rows.length, 3);
  assert.equal(mini.rows.every((row) => row.outdated && row.headline !== COPY.missing), true);
  assert.equal(mini.notice, "離線，2 小時前更新");
  assert.equal(mini.updatedText, "");
  const empty = viewFor({ snapshot: null, lastGoodSnapshot: null, collectorOffline: true }).mini;
  assert.equal(empty.notice, COPY.collectorOffline);
  assert.equal(empty.rows.length, 0);
});

test("a stale provider only changes its own row", () => {
  const snapshot = loadJson("contracts/ok.json");
  snapshot.providers.cursor.status = "stale";
  snapshot.providers.cursor.collected_at = NOW - 10_800;
  const { mini } = viewFor({ snapshot });
  assert.deepEqual(mini.rows.map((row) => row.outdated), [false, true, false]);
  assert.equal(mini.rows[1].meters[0].sideText, "3 小時前更新");
  assert.equal(mini.notice, "");
});

test("settings stay reachable before any provider is enabled", () => {
  const first = viewFor({
    confirmed: { revision: 0, enabled_providers: [] },
    snapshot: null,
    lastGoodSnapshot: null,
    usageCode: "no_enabled_providers",
  });
  const document = paint(first);
  assert.equal(document.getElementById("mini-notice").textContent, COPY.miniSetup);
  assert.equal(document.getElementById("mini-cards").hidden, true);
  assert.equal(document.getElementById("settings-panel").getAttribute("data-required"), "true");

  const unreadable = viewFor({ confirmed: null, settingsError: "config_error", snapshot: null });
  assert.equal(unreadable.mini.setupRequired, true);
  assert.equal(unreadable.mini.notice, COPY.miniSettingsUnreadable);

  renderDashboard(document, viewFor());
  assert.equal(document.getElementById("settings-panel").getAttribute("data-required"), "false");
  assert.equal(document.getElementById("mini-notice").hidden, true);
});

test("first collection shows one notice instead of empty rows", () => {
  const { mini } = viewFor({
    snapshot: null,
    lastGoodSnapshot: null,
    usageCode: "snapshot_not_ready",
  });
  assert.equal(mini.notice, COPY.miniCollecting);
  assert.equal(mini.rows.length, 0);
});

test("cursor reset stays a UTC calendar day without a time or countdown", () => {
  const snapshot = loadJson("contracts/ok.json");
  for (const meter of snapshot.providers.cursor.meters) {
    delete meter.reset_at;
    meter.reset_date = "03-07";
  }
  const meter = viewFor({ snapshot }).mini.rows[1].meters[0];
  assert.equal(meter.sideText, "3/7 重置");
  assert.equal(meter.sideZone.trim(), "UTC");
  assert.equal(formatShortResetDate("13-40"), "");
  assert.equal(formatShortResetDate(undefined), "");
});

test("short reset uses the largest unit and never shows zero minutes", () => {
  assert.equal(formatShortReset(NOW + 4 * 86400 + 10, NOW), "4 天後重置");
  assert.equal(formatShortReset(NOW + 7200, NOW), "2 小時後重置");
  assert.equal(formatShortReset(NOW + 30, NOW), "1 分後重置");
  assert.equal(formatShortReset(NOW, NOW), COPY.waitingReset);
  assert.equal(formatShortReset(null, NOW), "");
});

test("hidden accounts never reach the mini card", () => {
  const accounts = { codex: { label: "demo-codex@example.test", plan: "plus" } };
  const shown = paint(viewFor({ accounts })).getElementById("mini-cards").textContent;
  const hidden = paint(viewFor({ accounts, hideAccounts: true })).getElementById("mini-cards").textContent;
  assert.equal(shown.includes("demo-codex@example.test"), true);
  assert.equal(hidden.includes("demo-codex@example.test"), false);
});

test("mini styles only apply to small viewports and follow text size", () => {
  const css = readFileSync(join(ASSETS, "mini.css"), "utf8");
  assert.equal(css.includes("@media (max-width: 30rem), (max-height: 12rem)"), true);
  assert.equal(css.includes("container-type: size"), true);
  assert.equal(/@container[^{]*px/.test(css), false);
  assert.equal(css.includes("prefers-color-scheme: dark"), true);
  const html = readFileSync(join(ASSETS, "index.html"), "utf8");
  assert.equal(html.indexOf("/assets/mini.css") > html.indexOf("/assets/app.css"), true);
});
