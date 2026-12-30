import assert from "node:assert/strict";
import test from "node:test";

import { createAccountUi, formatAccountText } from "../../src/agent_meter/assets/dashboard/account.js";
import { renderDashboard } from "../../src/agent_meter/assets/dashboard/render.js";
import { buildViewModel } from "../../src/agent_meter/assets/dashboard/view.js";
import { createFakeDocument, createMemoryStorage, loadJson } from "./helpers.js";

function viewWithCodex() {
  return buildViewModel({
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
  });
}

test("account labels render under the card title and hide without storage", async () => {
  const document = createFakeDocument();
  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  renderDashboard(document, viewWithCodex());
  const ui = createAccountUi({
    document,
    fetchImpl: async (url) => {
      assert.equal(url, "/accounts");
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({
            schema_version: "1",
            accounts: { codex: { label: "demo-codex@example.test", plan: "plus" } },
          });
        },
      };
    },
  });
  await ui.refresh();
  const cards = document.getElementById("provider-cards");
  assert.equal(cards.textContent.includes("demo-codex@example.test · plus"), true);
  ui.setHidden(true);
  assert.equal(cards.textContent.includes("demo-codex@example.test"), false);
  assert.equal(localStorage.data.size, 0);
  assert.equal(sessionStorage.data.size, 0);
});

test("missing account data does not remove quota text", async () => {
  const document = createFakeDocument();
  renderDashboard(document, viewWithCodex());
  const ui = createAccountUi({
    document,
    fetchImpl: async () => {
      throw new Error("offline");
    },
  });
  await ui.refresh();
  const cards = document.getElementById("provider-cards");
  assert.equal(cards.textContent.includes("剩餘"), true);
  assert.equal(cards.textContent.includes("demo-codex@example.test"), false);
});

test("formatAccountText ignores empty labels", () => {
  assert.equal(formatAccountText({ label: "demo-codex@example.test" }), "demo-codex@example.test");
  assert.equal(formatAccountText({}), "");
});
