import assert from "node:assert/strict";
import test from "node:test";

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
  });
  const document = createFakeDocument();
  renderDashboard(document, view);
  const cards = document.getElementById("provider-cards");
  assert.equal(cards.textContent.includes("剩餘 0%"), true);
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
