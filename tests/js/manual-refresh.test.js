import assert from "node:assert/strict";
import test from "node:test";

import { COPY } from "../../src/agent_meter/assets/dashboard/copy.js";
import { createDashboard } from "../../src/agent_meter/assets/dashboard/dashboard.js";
import {
  cooldownHint,
  hasPolledProvider,
  refreshLooksComplete,
  usageFingerprint,
} from "../../src/agent_meter/assets/dashboard/manual-refresh.js";
import { buildViewModel } from "../../src/agent_meter/assets/dashboard/view.js";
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

function refreshDoc(status, retryAfter, providers) {
  return {
    refresh_version: 1,
    status,
    retry_after_seconds: retryAfter,
    providers,
  };
}

async function bootDashboard(api, clock, extra = {}) {
  const dashboard = createDashboard({
    api,
    nowMs: clock.nowMs,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    setIntervalFn: clock.setIntervalFn,
    clearIntervalFn: clock.clearIntervalFn,
    render: () => {},
    ...extra,
  });
  dashboard.start();
  await clock.flush();
  await clock.flush();
  return dashboard;
}

test("cooldown hint tells the user how many seconds remain", () => {
  assert.equal(cooldownHint(12), "還要等 12 秒才能再更新");
  assert.equal(hasPolledProvider(["claude"]), false);
  assert.equal(hasPolledProvider(["codex", "claude"]), true);
});

test("refreshLooksComplete notices last-good stale after a failed collect", () => {
  const before = usageFingerprint(loadJson("contracts/ok.json"), ["codex"]);
  const stale = loadJson("contracts/ok.json");
  stale.providers.codex.status = "stale";
  stale.providers.codex.error = {
    category: "timeout",
    message: "Provider collection failed",
    retryable: true,
  };
  assert.equal(refreshLooksComplete(before, stale, ["codex"]), true);
  assert.equal(refreshLooksComplete(before, loadJson("contracts/ok.json"), ["codex"]), false);
});

test("manual refresh button posts once, shows progress, then updates usage", async () => {
  const clock = createFakeTime();
  const gate = deferred();
  let remaining = 82;
  let collectedAt = 1_999_999_980;
  let refreshCalls = 0;
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(1, ["codex"]) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => {
      const snapshot = loadJson("contracts/ok.json");
      snapshot.providers = { codex: snapshot.providers.codex };
      snapshot.providers.codex.meters[0].remaining_percentage = remaining;
      snapshot.providers.codex.collected_at = collectedAt;
      return { ok: true, status: 200, body: snapshot };
    },
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
    postRefresh: async () => {
      refreshCalls += 1;
      await gate.promise;
      remaining = 70;
      collectedAt = 2_000_000_012;
      return { ok: true, status: 200, body: refreshDoc("started", 60, ["codex"]) };
    },
  });
  const dashboard = await bootDashboard(api, clock);
  const pending = dashboard.requestManualRefresh();
  await clock.flush();
  assert.equal(dashboard.getView().refreshDisabled, true);
  assert.equal(dashboard.getView().refreshLabel, COPY.refreshing);
  await dashboard.requestManualRefresh();
  assert.equal(refreshCalls, 1);
  gate.resolve();
  await pending;
  await clock.flush();
  const view = dashboard.getView();
  assert.equal(view.cards[0].meters[0].remainingText, "70%");
  assert.equal(view.refreshDisabled, true);
  assert.match(view.refreshStatus, /還要等 60 秒才能再更新/);
  dashboard.stop();
});

test("cooldown response shows remaining seconds and does not pretend success", async () => {
  const clock = createFakeTime();
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(1, ["codex"]) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => ({ ok: true, status: 200, body: loadJson("contracts/ok.json") }),
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
    postRefresh: async () => ({
      ok: true,
      status: 200,
      body: refreshDoc("cooldown", 42, []),
    }),
  });
  const dashboard = await bootDashboard(api, clock);
  await dashboard.requestManualRefresh();
  const view = dashboard.getView();
  assert.equal(view.refreshStatus, "還要等 42 秒才能再更新");
  assert.equal(view.refreshDisabled, true);
  dashboard.stop();
});

test("refresh button stays disabled when only Claude is enabled", async () => {
  const clock = createFakeTime();
  const snapshot = loadJson("contracts/ok.json");
  snapshot.providers = { claude: snapshot.providers.claude };
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(1, ["claude"]) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => ({ ok: true, status: 200, body: snapshot }),
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
    postRefresh: async () => ({ ok: true, status: 200, body: refreshDoc("idle", 0, []) }),
  });
  const dashboard = await bootDashboard(api, clock);
  assert.equal(dashboard.getView().refreshDisabled, true);
  await dashboard.requestManualRefresh();
  assert.equal(
    api.calls.filter((call) => call.path === "/refresh").length,
    0,
  );
  dashboard.stop();
});

test("failed refresh keeps last-good meters on screen", async () => {
  const clock = createFakeTime();
  let failed = false;
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(1, ["codex"]) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => {
      const snapshot = loadJson("contracts/ok.json");
      snapshot.providers = { codex: snapshot.providers.codex };
      if (failed) {
        snapshot.providers.codex.status = "stale";
        snapshot.providers.codex.error = {
          category: "timeout",
          message: "Provider collection failed",
          retryable: true,
        };
      }
      return { ok: true, status: 200, body: snapshot };
    },
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
    postRefresh: async () => {
      failed = true;
      return { ok: true, status: 200, body: refreshDoc("started", 60, ["codex"]) };
    },
  });
  const dashboard = await bootDashboard(api, clock);
  await dashboard.requestManualRefresh();
  await clock.flush();
  const card = dashboard.getView().cards[0];
  assert.equal(card.status, "stale");
  assert.equal(card.meters[0].remainingText, "82%");
  dashboard.stop();
});

test("accepted manual refresh notifies account follow-up before usage wait ends", async () => {
  const clock = createFakeTime();
  const gate = deferred();
  let remaining = 82;
  let collectedAt = 1_999_999_980;
  let accepted = 0;
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(1, ["codex"]) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => {
      const snapshot = loadJson("contracts/ok.json");
      snapshot.providers = { codex: snapshot.providers.codex };
      snapshot.providers.codex.meters[0].remaining_percentage = remaining;
      snapshot.providers.codex.collected_at = collectedAt;
      return { ok: true, status: 200, body: snapshot };
    },
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
    postRefresh: async () => {
      remaining = 70;
      collectedAt = 2_000_000_012;
      return { ok: true, status: 200, body: refreshDoc("started", 60, ["codex"]) };
    },
  });
  const dashboard = await bootDashboard(api, clock, {
    onRefreshAccepted: () => {
      accepted += 1;
      return gate.promise;
    },
  });
  const pending = dashboard.requestManualRefresh();
  await clock.flush();
  assert.equal(accepted, 1);
  assert.equal(dashboard.getView().cards[0].meters[0].remainingText, "70%");
  gate.resolve();
  await pending;
  dashboard.stop();
});

test("cooldown and idle refresh do not start account follow-up", async () => {
  const clock = createFakeTime();
  let accepted = 0;
  const cooldownApi = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(1, ["codex"]) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => ({ ok: true, status: 200, body: loadJson("contracts/ok.json") }),
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
    postRefresh: async () => ({
      ok: true,
      status: 200,
      body: refreshDoc("cooldown", 42, []),
    }),
  });
  const cooldownDashboard = await bootDashboard(cooldownApi, clock, {
    onRefreshAccepted: () => {
      accepted += 1;
    },
  });
  await cooldownDashboard.requestManualRefresh();
  assert.equal(accepted, 0);
  cooldownDashboard.stop();

  const idleClock = createFakeTime();
  const snapshot = loadJson("contracts/ok.json");
  snapshot.providers = { claude: snapshot.providers.claude };
  const idleApi = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({ ok: true, status: 200, body: settingsDoc(1, ["claude"]) }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "ready" } }),
    getUsage: async () => ({ ok: true, status: 200, body: snapshot }),
    putSettings: async () => ({ ok: false, status: 500, body: {} }),
    postRefresh: async () => ({ ok: true, status: 200, body: refreshDoc("idle", 0, []) }),
  });
  const idleDashboard = await bootDashboard(idleApi, idleClock, {
    onRefreshAccepted: () => {
      accepted += 1;
    },
  });
  await idleDashboard.requestManualRefresh();
  assert.equal(accepted, 0);
  idleDashboard.stop();
});

test("view model exposes refresh button labels", () => {
  const view = buildViewModel({
    confirmed: { revision: 1, enabled_providers: ["codex"] },
    draft: ["codex"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot: loadJson("contracts/ok.json"),
    lastGoodSnapshot: loadJson("contracts/ok.json"),
    usageCode: "",
    collectorOffline: false,
    nowSeconds: 2_000_000_000,
    refreshing: true,
    refreshStatus: COPY.refreshing,
    refreshRetryAfterSeconds: 0,
  });
  assert.equal(view.refreshLabel, COPY.refreshing);
  assert.equal(view.refreshDisabled, true);
  assert.equal(view.refreshStatus, COPY.refreshing);
});
