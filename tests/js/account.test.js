import assert from "node:assert/strict";
import test from "node:test";

import {
  ACCOUNT_FOLLOWUP_WINDOW_MS,
  createAccountUi,
  formatAccountText,
} from "../../src/agent_meter/assets/dashboard/account.js";
import { REFRESH_WAIT_TIMEOUT_MS } from "../../src/agent_meter/assets/dashboard/manual-refresh.js";
import { renderDashboard } from "../../src/agent_meter/assets/dashboard/render.js";
import { buildViewModel } from "../../src/agent_meter/assets/dashboard/view.js";
import { createFakeDocument, createFakeTime, createMemoryStorage, loadJson } from "./helpers.js";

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

function accountsResponse(label, plan) {
  return {
    ok: true,
    status: 200,
    async text() {
      return JSON.stringify({
        schema_version: "1",
        accounts: { codex: plan ? { label, plan } : { label } },
      });
    },
  };
}

function deferred() {
  let resolve;
  const promise = new Promise((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

test("older accounts responses cannot overwrite a newer label", async () => {
  const document = createFakeDocument();
  renderDashboard(document, viewWithCodex());
  const first = deferred();
  const second = deferred();
  let calls = 0;
  const ui = createAccountUi({
    document,
    fetchImpl: async () => {
      calls += 1;
      if (calls === 1) {
        await first.promise;
        return accountsResponse("demo-codex@example.test", "plus");
      }
      await second.promise;
      return accountsResponse("demo-codex-b@example.test", "pro");
    },
  });
  const older = ui.refresh();
  const newer = ui.refresh();
  second.resolve();
  await newer;
  first.resolve();
  await older;
  const cards = document.getElementById("provider-cards");
  assert.equal(cards.textContent.includes("demo-codex-b@example.test · pro"), true);
  assert.equal(cards.textContent.includes("demo-codex@example.test"), false);
});

test("manual refresh follow-up paints a late fake account and keeps hide state", async () => {
  const document = createFakeDocument();
  const clock = createFakeTime();
  renderDashboard(document, viewWithCodex());
  let label = "demo-codex@example.test";
  const ui = createAccountUi({
    document,
    nowMs: clock.nowMs,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    followupWindowMs: 1500,
    followupPollMs: 500,
    fetchImpl: async () => accountsResponse(label, "plus"),
  });
  await ui.refresh();
  ui.setHidden(true);
  const cards = document.getElementById("provider-cards");
  assert.equal(cards.textContent.includes("demo-codex@example.test"), false);
  const pending = ui.followManualRefresh();
  await clock.flush();
  label = "demo-codex-b@example.test";
  await clock.advance(500);
  assert.equal(ui.getAccounts().codex.label, "demo-codex-b@example.test");
  assert.equal(ui.isHidden(), true);
  assert.equal(cards.textContent.includes("demo-codex-b@example.test"), false);
  ui.setHidden(false);
  assert.equal(cards.textContent.includes("demo-codex-b@example.test · plus"), true);
  await clock.advance(1500);
  await pending;
  ui.stop();
  assert.equal(clock.pendingCount(), 0);
});

test("account follow-up window covers usage wait plus the 8s account deadline", () => {
  assert.equal(ACCOUNT_FOLLOWUP_WINDOW_MS, REFRESH_WAIT_TIMEOUT_MS + 8000);
});

test("stop cancels account follow-up timers and ignores late responses", async () => {
  const document = createFakeDocument();
  const clock = createFakeTime();
  renderDashboard(document, viewWithCodex());
  const gate = deferred();
  let calls = 0;
  const ui = createAccountUi({
    document,
    nowMs: clock.nowMs,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    followupWindowMs: 4000,
    followupPollMs: 500,
    fetchImpl: async () => {
      calls += 1;
      if (calls === 1) {
        return accountsResponse("demo-codex@example.test", "plus");
      }
      await gate.promise;
      return accountsResponse("demo-codex-b@example.test", "pro");
    },
  });
  await ui.refresh();
  const pending = ui.followManualRefresh();
  await clock.flush();
  ui.stop();
  gate.resolve();
  await pending;
  await clock.flush();
  assert.equal(ui.getAccounts().codex.label, "demo-codex@example.test");
  assert.equal(clock.pendingCount(), 0);
});
