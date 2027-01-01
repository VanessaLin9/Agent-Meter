import assert from "node:assert/strict";
import test from "node:test";

import { COPY } from "../../src/agent_meter/assets/dashboard/copy.js";
import { renderDashboard } from "../../src/agent_meter/assets/dashboard/render.js";
import { buildViewModel } from "../../src/agent_meter/assets/dashboard/view.js";
import { createFakeDocument, loadJson } from "./helpers.js";

test("xss payloads are rendered as text nodes only", () => {
  const snapshot = loadJson("contracts/partial.json");
  snapshot.providers.codex.meters[0].label = "<img src=x onerror=alert(1)>";
  snapshot.providers.cursor.error.message = "<script>alert(1)</script>";
  snapshot.providers.cursor.error.category = "timeout";
  const view = buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["codex", "cursor", "claude"] },
    draft: ["codex"],
    saving: false,
    diagnostic: "<b>nope</b>",
    settingsError: "",
    health: { state: "ready" },
    snapshot,
    lastGoodSnapshot: snapshot,
    usageCode: "",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    timeZone: "UTC",
  });
  const document = createFakeDocument();
  renderDashboard(document, view);
  const cards = document.getElementById("provider-cards");
  const text = cards.textContent;
  assert.equal(text.includes("<img src=x onerror=alert(1)>"), true);
  assert.equal(text.includes("<script>alert(1)</script>"), false);
  assert.equal(text.includes("Cursor usage request timed out"), false);
  assert.equal(text.includes("收集逾時。請稍後再試。"), true);
  assert.equal(document.getElementById("save-diagnostic").textContent, "<b>nope</b>");
});

test("zero remaining percentage is visible on the meter element", () => {
  const view = buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["codex"] },
    draft: ["codex"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot: loadJson("contracts/ok-zero-and-full.json"),
    lastGoodSnapshot: null,
    usageCode: "",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    timeZone: "UTC",
  });
  const document = createFakeDocument();
  renderDashboard(document, view);
  const cards = document.getElementById("provider-cards");
  assert.equal(cards.textContent.includes("剩餘 0%"), true);
  assert.equal(cards.textContent.includes(COPY.lowQuota), true);
  const meters = [];
  const walk = (node) => {
    if (node.tagName === "METER") {
      meters.push(node);
    }
    for (const child of node.children) {
      walk(child);
    }
  };
  walk(cards);
  assert.equal(meters.length, 2);
  assert.equal(meters[0].parentNode.className.includes("is-low"), true);
  assert.equal(meters[1].parentNode.className.includes("is-low"), false);
});

test("past reset keeps waiting class on the reset row", () => {
  const snapshot = loadJson("contracts/ok.json");
  snapshot.providers.codex.meters[0].reset_at = 2_000_000_000 - 10;
  const view = buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["codex"] },
    draft: ["codex"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot,
    lastGoodSnapshot: null,
    usageCode: "",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    timeZone: "UTC",
  });
  const document = createFakeDocument();
  renderDashboard(document, view);
  const resets = [];
  const walk = (node) => {
    if (typeof node.className === "string" && node.className.includes("meter-reset")) {
      resets.push(node);
    }
    for (const child of node.children) {
      walk(child);
    }
  };
  walk(document.getElementById("provider-cards"));
  assert.equal(resets.length > 0, true);
  assert.equal(resets[0].className.includes("is-waiting"), true);
  assert.equal(resets[0].textContent.includes(COPY.waitingReset), true);
});

test("cursor reset_date paints the UTC calendar day without a second 重置 prefix", () => {
  const snapshot = loadJson("contracts/ok.json");
  snapshot.providers.cursor.meters[0].reset_date = "03-07";
  delete snapshot.providers.cursor.meters[0].reset_at;
  const view = buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["cursor"] },
    draft: ["cursor"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot,
    lastGoodSnapshot: null,
    usageCode: "",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    timeZone: "UTC",
  });
  const document = createFakeDocument();
  renderDashboard(document, view);
  const resets = [];
  const walk = (node) => {
    if (typeof node.className === "string" && node.className.includes("meter-reset")) {
      resets.push(node);
    }
    for (const child of node.children) {
      walk(child);
    }
  };
  walk(document.getElementById("provider-cards"));
  assert.equal(resets[0].textContent, "3 月 7 日重置（UTC）");
  assert.equal(resets[0].textContent.includes("重置 3 月"), false);
});

test("percent-only meters hide empty amount rows", () => {
  const view = buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["codex"] },
    draft: ["codex"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot: loadJson("contracts/ok.json"),
    lastGoodSnapshot: null,
    usageCode: "",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    timeZone: "UTC",
  });
  const document = createFakeDocument();
  renderDashboard(document, view);
  const text = document.getElementById("provider-cards").textContent;
  assert.equal(text.includes("5 小時"), true);
  assert.equal(text.includes("每週"), true);
  assert.equal(text.includes("已用 —"), false);
  assert.equal(text.includes("上限 —"), false);
  assert.equal(text.includes("剩餘量 —"), false);
  assert.equal(text.includes("已用"), false);
});

test("spend meters still show used amounts", () => {
  const view = buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["cursor"] },
    draft: ["cursor"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot: loadJson("contracts/ok-with-spend.json"),
    lastGoodSnapshot: null,
    usageCode: "",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    timeZone: "UTC",
  });
  const document = createFakeDocument();
  renderDashboard(document, view);
  const text = document.getElementById("provider-cards").textContent;
  assert.equal(text.includes("已用 4.5 USD"), true);
  assert.equal(text.includes("上限 —"), false);

  const snapshot = loadJson("contracts/ok-with-spend.json");
  snapshot.providers.cursor.meters[2].limit = 20;
  snapshot.providers.cursor.meters[2].remaining = 15.5;
  const filled = buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["cursor"] },
    draft: ["cursor"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot,
    lastGoodSnapshot: null,
    usageCode: "",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    timeZone: "UTC",
  });
  const filledDocument = createFakeDocument();
  renderDashboard(filledDocument, filled);
  const filledText = filledDocument.getElementById("provider-cards").textContent;
  assert.equal(filledText.includes("上限 20 USD"), true);
  assert.equal(filledText.includes("剩餘量 15.5 USD"), true);
});

test("settings stay collapsed after setup unless the user opens them", () => {
  const readyView = buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["codex"] },
    draft: ["codex"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot: loadJson("contracts/ok.json"),
    lastGoodSnapshot: null,
    usageCode: "",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    timeZone: "UTC",
  });
  const document = createFakeDocument();
  renderDashboard(document, readyView);
  const panel = document.getElementById("settings-panel");
  assert.equal(panel.open, false);
  renderDashboard(document, { ...readyView, settingsOpen: true });
  assert.equal(panel.open, true);
  renderDashboard(document, { ...readyView, settingsOpen: true });
  assert.equal(panel.open, true);
});

test("first use keeps settings expanded and save errors stay visible", () => {
  const view = buildViewModel({
    confirmed: { revision: 0, enabled_providers: [] },
    draft: [],
    saving: false,
    diagnostic: COPY.saveFailed,
    settingsError: "",
    health: { state: "idle" },
    snapshot: null,
    lastGoodSnapshot: null,
    usageCode: "no_enabled_providers",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    timeZone: "UTC",
  });
  const document = createFakeDocument();
  renderDashboard(document, view);
  assert.equal(document.getElementById("settings-panel").open, true);
  assert.equal(document.getElementById("save-diagnostic").hidden, false);
  assert.equal(document.getElementById("save-diagnostic").textContent, COPY.saveFailed);
  assert.equal(document.getElementById("usage-banner").hidden, false);
  const bannerText = document.getElementById("usage-banner").textContent;
  const cardText = document.getElementById("provider-cards").textContent;
  assert.equal(bannerText, COPY.emptyEnabled);
  assert.equal(cardText.includes(COPY.emptyEnabled), false);
});

test("unavailable cards hide missing timestamps instead of dashes", () => {
  const view = buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["claude"] },
    draft: ["claude"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot: loadJson("contracts/partial.json"),
    lastGoodSnapshot: null,
    usageCode: "",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    timeZone: "UTC",
  });
  const document = createFakeDocument();
  renderDashboard(document, view);
  const text = document.getElementById("provider-cards").textContent;
  assert.equal(text.includes("更新於 —"), false);
  assert.equal(text.includes("—"), false);
  assert.equal(text.includes("Claude Code 尚未登入"), true);
});

test("combined status writes one plain-language line and keeps data attributes", () => {
  const view = buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["codex"] },
    draft: ["codex"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot: loadJson("contracts/ok.json"),
    lastGoodSnapshot: null,
    usageCode: "",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    timeZone: "UTC",
  });
  const document = createFakeDocument();
  renderDashboard(document, view);
  assert.equal(document.getElementById("collector-status").textContent, COPY.healthReady);
  assert.equal(document.getElementById("collector-status").getAttribute("data-offline"), "false");
  assert.equal(document.getElementById("collector-status").getAttribute("data-health"), "ready");
  assert.equal(document.getElementById("health-status"), null);
});

test("account label is painted with the card and omitted when hidden", () => {
  const view = buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["codex"] },
    draft: ["codex"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot: loadJson("contracts/ok.json"),
    lastGoodSnapshot: null,
    usageCode: "",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    accounts: { codex: { label: "demo-codex@example.test", plan: "plus" } },
  });
  const document = createFakeDocument();
  renderDashboard(document, view);
  const cards = document.getElementById("provider-cards");
  assert.equal(cards.textContent.includes("demo-codex@example.test · plus"), true);
  renderDashboard(document, { ...view, cards: view.cards.map((card) => ({ ...card, accountText: "" })) });
  assert.equal(cards.textContent.includes("demo-codex@example.test"), false);
  assert.equal(cards.textContent.includes("剩餘"), true);
});
