import assert from "node:assert/strict";
import test from "node:test";

import { COPY } from "../../src/agent_meter/assets/dashboard/copy.js";
import { createDashboard } from "../../src/agent_meter/assets/dashboard/dashboard.js";
import { formatAccountText } from "../../src/agent_meter/assets/dashboard/account.js";
import { renderDashboard } from "../../src/agent_meter/assets/dashboard/render.js";
import { createFakeDocument, createFakeTime, createMemoryStorage, createMockApi, loadJson } from "./helpers.js";

function settingsDoc(revision, enabled) {
  return { settings_version: 1, revision, enabled_providers: enabled };
}

test("dashboard shows account labels from GET /accounts and hide keeps quota", async () => {
  const clock = createFakeTime();
  const document = createFakeDocument();
  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(1, ["codex"]) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => ({ ok: true, status: 200, body: loadJson("contracts/ok.json") }),
    getAccounts: async () => ({
      ok: true,
      status: 200,
      body: {
        schema_version: "1",
        accounts: { codex: { label: "demo-codex@example.test", plan: "plus" } },
      },
    }),
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
  });
  const dashboard = createDashboard({
    api,
    nowMs: clock.nowMs,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    setIntervalFn: clock.setIntervalFn,
    clearIntervalFn: clock.clearIntervalFn,
    render: (view) => renderDashboard(document, view),
  });
  dashboard.start();
  await clock.flush();
  await clock.flush();
  const cards = document.getElementById("provider-cards");
  assert.equal(cards.textContent.includes("demo-codex@example.test · plus"), true);
  dashboard.setHideAccounts(true);
  assert.equal(cards.textContent.includes("demo-codex@example.test"), false);
  assert.equal(cards.textContent.includes("剩餘"), true);
  assert.equal(localStorage.data.size, 0);
  assert.equal(sessionStorage.data.size, 0);
  dashboard.stop();
});

test("account fetch failure leaves quota cards unchanged", async () => {
  const clock = createFakeTime();
  const document = createFakeDocument();
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(1, ["codex"]) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => ({ ok: true, status: 200, body: loadJson("contracts/ok.json") }),
    getAccounts: async () => {
      throw new Error("offline");
    },
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
  });
  const dashboard = createDashboard({
    api,
    nowMs: clock.nowMs,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    setIntervalFn: clock.setIntervalFn,
    clearIntervalFn: clock.clearIntervalFn,
    render: (view) => renderDashboard(document, view),
  });
  dashboard.start();
  await clock.flush();
  await clock.flush();
  const cards = document.getElementById("provider-cards");
  assert.equal(cards.textContent.includes("剩餘"), true);
  assert.equal(cards.textContent.includes("demo-codex@example.test"), false);
  assert.equal(dashboard.getView().collectorOffline, false);
  dashboard.stop();
});

test("formatAccountText ignores empty labels", () => {
  assert.equal(formatAccountText({ label: "demo-codex@example.test" }), "demo-codex@example.test");
  assert.equal(formatAccountText({}), "");
  assert.equal(COPY.title, "Agent Meter");
});
