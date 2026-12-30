import assert from "node:assert/strict";
import test from "node:test";

import { COPY } from "../../src/agent_meter/assets/dashboard/copy.js";
import { createDashboard } from "../../src/agent_meter/assets/dashboard/dashboard.js";
import { createFakeTime, createMockApi, loadJson } from "./helpers.js";

function settingsDoc(revision, enabled) {
  return { settings_version: 1, revision, enabled_providers: enabled };
}

function deferred() {
  let resolve;
  const promise = new Promise((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

async function bootDashboard(api, clock) {
  const dashboard = createDashboard({
    api,
    nowMs: clock.nowMs,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    setIntervalFn: clock.setIntervalFn,
    clearIntervalFn: clock.clearIntervalFn,
    render: () => {},
  });
  dashboard.start();
  await clock.flush();
  await clock.flush();
  return dashboard;
}

test("first load keeps checkboxes empty until settings arrive, then uses GET /settings", async () => {
  const clock = createFakeTime();
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(0, []) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "idle" } }),
    getUsage: async () => ({
      ok: false,
      status: 503,
      body: loadJson("service/errors/no-enabled-providers.json"),
    }),
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
  });
  const dashboard = await bootDashboard(api, clock);
  const state = dashboard.getState();
  assert.deepEqual(state.draft, []);
  assert.deepEqual(state.confirmed.enabled_providers, []);
  assert.equal(state.usageCode, "no_enabled_providers");
  assert.equal(dashboard.getView().settingsOpen, true);
  dashboard.stop();
});

test("settings collapse after setup unless the user toggles the panel", async () => {
  const clock = createFakeTime();
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(1, ["codex"]) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => ({ ok: true, status: 200, body: loadJson("contracts/ok.json") }),
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
  });
  const dashboard = await bootDashboard(api, clock);
  assert.equal(dashboard.getView().settingsOpen, false);
  dashboard.noteSettingsPanelToggle(false);
  assert.equal(dashboard.getView().settingsOpen, false);
  dashboard.noteSettingsPanelToggle(true);
  assert.equal(dashboard.getView().settingsOpen, true);
  await clock.flush();
  assert.equal(dashboard.getView().settingsOpen, true);
  dashboard.stop();
});

test("save success persists confirmed selection; save failure keeps draft", async () => {
  const clock = createFakeTime();
  let enabled = [];
  let revision = 0;
  let failSave = false;
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(revision, enabled) }),
    getHealth: async () => ({
      ok: true,
      status: 200,
      body: { state: enabled.length === 0 ? "idle" : "ready" },
    }),
    getUsage: async () => {
      if (enabled.length === 0) {
        return {
          ok: false,
          status: 503,
          body: loadJson("service/errors/no-enabled-providers.json"),
        };
      }
      return { ok: true, status: 200, body: loadJson("contracts/ok.json") };
    },
    putSettings: async (payload) => {
      if (failSave) {
        return { ok: false, status: 503, body: loadJson("service/errors/save-failed.json") };
      }
      enabled = payload.enabledProviders;
      revision += 1;
      return { ok: true, status: 200, body: settingsDoc(revision, enabled) };
    },
  });
  const dashboard = await bootDashboard(api, clock);
  dashboard.setDraft("codex", true);
  await dashboard.save();
  assert.deepEqual(dashboard.getState().confirmed.enabled_providers, ["codex"]);
  dashboard.setDraft("cursor", true);
  failSave = true;
  await dashboard.save();
  const failed = dashboard.getState();
  assert.deepEqual(failed.draft, ["codex", "cursor"]);
  assert.deepEqual(failed.confirmed.enabled_providers, ["codex"]);
  assert.equal(failed.diagnostic, COPY.saveFailed);
  dashboard.stop();
});

test("409 reloads confirmed revision and does not silently overwrite", async () => {
  const clock = createFakeTime();
  let revision = 1;
  let enabled = ["codex"];
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(revision, enabled) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => ({ ok: true, status: 200, body: loadJson("contracts/ok.json") }),
    putSettings: async () => ({
      ok: false,
      status: 409,
      body: loadJson("service/errors/revision-conflict.json"),
    }),
  });
  const dashboard = await bootDashboard(api, clock);
  dashboard.setDraft("cursor", true);
  revision = 2;
  enabled = ["claude"];
  await dashboard.save();
  const state = dashboard.getState();
  assert.equal(state.confirmed.revision, 2);
  assert.deepEqual(state.confirmed.enabled_providers, ["claude"]);
  assert.equal(state.diagnostic, COPY.saveConflict);
  assert.equal(
    api.calls.filter((call) => call.method === "PUT").length,
    1,
  );
  dashboard.stop();
});

test("late usage response cannot restore a provider disabled by save", async () => {
  const clock = createFakeTime();
  const usageGate = deferred();
  let usageCalls = 0;
  let enabled = ["codex", "cursor"];
  let revision = 1;
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(revision, enabled) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => {
      usageCalls += 1;
      if (usageCalls === 1) {
        return { ok: true, status: 200, body: loadJson("contracts/ok.json") };
      }
      await usageGate.promise;
      return { ok: true, status: 200, body: loadJson("contracts/ok.json") };
    },
    putSettings: async (payload) => {
      enabled = payload.enabledProviders;
      revision += 1;
      return { ok: true, status: 200, body: settingsDoc(revision, enabled) };
    },
  });
  const dashboard = await bootDashboard(api, clock);
  const pending = dashboard.poller;
  void pending;
  await clock.advance(5000);
  dashboard.setDraft("cursor", false);
  await dashboard.save();
  assert.deepEqual(dashboard.getState().confirmed.enabled_providers, ["codex"]);
  assert.equal(dashboard.getView().cards.some((card) => card.providerId === "cursor"), false);
  usageGate.resolve();
  await clock.flush();
  assert.equal(dashboard.getView().cards.some((card) => card.providerId === "cursor"), false);
  dashboard.stop();
});

test("offline then recover keeps last-good until a fresh snapshot arrives", async () => {
  const clock = createFakeTime();
  let online = true;
  const api = createMockApi({
    bootstrap: async () => {
      if (!online) {
        throw new Error("offline");
      }
      return { ok: true, status: 200 };
    },
    getSettings: async () => {
      if (!online) {
        throw new Error("offline");
      }
      return { ok: true, status: 200, body: settingsDoc(1, ["codex"]) };
    },
    getHealth: async () => {
      if (!online) {
        throw new Error("offline");
      }
      return { ok: true, status: 200, body: { state: "ready" } };
    },
    getUsage: async () => {
      if (!online) {
        throw new Error("offline");
      }
      return { ok: true, status: 200, body: loadJson("contracts/ok.json") };
    },
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
  });
  const dashboard = await bootDashboard(api, clock);
  assert.equal(dashboard.getState().collectorOffline, false);
  online = false;
  await clock.advance(5000);
  const offline = dashboard.getState();
  assert.equal(offline.collectorOffline, true);
  assert.equal(offline.lastGoodSnapshot.providers.codex.meters[0].remaining_percentage, 82);
  online = true;
  await clock.advance(10_000);
  assert.equal(dashboard.getState().collectorOffline, false);
  dashboard.stop();
});

test("unload clears poll and countdown timers", async () => {
  const clock = createFakeTime();
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(0, []) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "idle" } }),
    getUsage: async () => ({
      ok: false,
      status: 503,
      body: loadJson("service/errors/no-enabled-providers.json"),
    }),
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
  });
  const dashboard = await bootDashboard(api, clock);
  assert.equal(dashboard.pendingCountdown(), 1);
  dashboard.stop();
  assert.equal(dashboard.pendingCountdown(), 0);
  assert.equal(dashboard.poller.pendingTimerCount(), 0);
  assert.equal(clock.pendingCount(), 0);
});

test("403 after restart re-bootstraps once and retries save", async () => {
  const clock = createFakeTime();
  let puts = 0;
  let boots = 0;
  const api = createMockApi({
    bootstrap: async () => {
      boots += 1;
      return { ok: true, status: 200 };
    },
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(0, []) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "idle" } }),
    getUsage: async () => ({
      ok: false,
      status: 503,
      body: loadJson("service/errors/no-enabled-providers.json"),
    }),
    putSettings: async (payload) => {
      puts += 1;
      if (puts === 1) {
        return { ok: false, status: 403, body: loadJson("service/errors/forbidden.json") };
      }
      return { ok: true, status: 200, body: settingsDoc(1, payload.enabledProviders) };
    },
  });
  const dashboard = await bootDashboard(api, clock);
  dashboard.setDraft("codex", true);
  await dashboard.save();
  assert.equal(puts, 2);
  assert.equal(boots >= 2, true);
  assert.deepEqual(dashboard.getState().confirmed.enabled_providers, ["codex"]);
  dashboard.stop();
});

test("rapid checkbox toggles stay draft until save", async () => {
  const clock = createFakeTime();
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(1, ["codex"]) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => ({ ok: true, status: 200, body: loadJson("contracts/ok.json") }),
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
  });
  const dashboard = await bootDashboard(api, clock);
  dashboard.setDraft("cursor", true);
  dashboard.setDraft("cursor", false);
  dashboard.setDraft("claude", true);
  const state = dashboard.getState();
  assert.deepEqual(state.draft, ["codex", "claude"]);
  assert.deepEqual(state.confirmed.enabled_providers, ["codex"]);
  assert.equal(dashboard.getView().cards.some((card) => card.providerId === "claude"), false);
  dashboard.stop();
});

test("other-tab settings poll updates confirmed selection", async () => {
  const clock = createFakeTime();
  let revision = 1;
  let enabled = ["codex"];
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(revision, enabled) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => ({ ok: true, status: 200, body: loadJson("contracts/ok.json") }),
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
  });
  const dashboard = await bootDashboard(api, clock);
  revision = 2;
  enabled = ["cursor"];
  await clock.advance(5000);
  const state = dashboard.getState();
  assert.equal(state.confirmed.revision, 2);
  assert.deepEqual(state.confirmed.enabled_providers, ["cursor"]);
  assert.deepEqual(state.draft, ["cursor"]);
  dashboard.stop();
});

test("saving disables duplicate submit", async () => {
  const clock = createFakeTime();
  const gate = deferred();
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(0, []) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "idle" } }),
    getUsage: async () => ({
      ok: false,
      status: 503,
      body: loadJson("service/errors/no-enabled-providers.json"),
    }),
    putSettings: async (payload) => {
      await gate.promise;
      return { ok: true, status: 200, body: settingsDoc(1, payload.enabledProviders) };
    },
  });
  const dashboard = await bootDashboard(api, clock);
  dashboard.setDraft("codex", true);
  const first = dashboard.save();
  await clock.flush();
  assert.equal(dashboard.getView().saveDisabled, true);
  await dashboard.save();
  assert.equal(api.calls.filter((call) => call.method === "PUT").length, 1);
  gate.resolve();
  await first;
  dashboard.stop();
});
