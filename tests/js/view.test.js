import assert from "node:assert/strict";
import test from "node:test";

import { COPY } from "../../src/agent_meter/assets/dashboard/copy.js";
import { buildViewModel } from "../../src/agent_meter/assets/dashboard/view.js";
import { loadJson } from "./helpers.js";

const NOW = 2_000_000_000;

function baseState(overrides = {}) {
  return {
    confirmed: { revision: 1, enabled_providers: ["codex", "cursor", "claude"] },
    draft: ["codex", "cursor", "claude"],
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: { state: "ready" },
    snapshot: loadJson("contracts/ok.json"),
    lastGoodSnapshot: loadJson("contracts/ok.json"),
    usageCode: "",
    collectorOffline: false,
    nowSeconds: NOW,
    timeZone: "UTC",
    ...overrides,
  };
}

test("renders multiple meters and keeps zero as zero", () => {
  const view = buildViewModel(
    baseState({
      confirmed: { revision: 1, enabled_providers: ["codex"] },
      draft: ["codex"],
      snapshot: loadJson("contracts/ok-zero-and-full.json"),
    }),
  );
  assert.equal(view.cards.length, 1);
  assert.equal(view.cards[0].meters.length, 2);
  assert.equal(view.cards[0].meters[0].remainingText, "0%");
  assert.equal(view.cards[0].meters[1].remainingText, "100%");
  assert.equal(view.cards[0].meters[1].resetText, "—");
  assert.equal(view.cards[0].meters[0].label, "每週");
  assert.equal(view.cards[0].meters[1].label, "5 小時");
  assert.equal(view.cards[0].meters[0].showUsed, false);
  assert.equal(view.cards[0].meters[0].showLimit, false);
  assert.equal(view.cards[0].meters[0].showRemainingAmount, false);
  assert.equal(view.cards[0].meters[0].lowQuota, true);
  assert.equal(view.cards[0].meters[1].lowQuota, false);
});

test("arbitrary meter labels are preserved as text", () => {
  const snapshot = loadJson("contracts/ok.json");
  snapshot.providers.codex.meters[0].label = "<script>alert(1)</script>";
  const view = buildViewModel(
    baseState({
      confirmed: { revision: 1, enabled_providers: ["codex"] },
      snapshot,
    }),
  );
  assert.equal(view.cards[0].meters[0].label, "<script>alert(1)</script>");
});

test("stale error and unavailable statuses stay distinct", () => {
  const view = buildViewModel(baseState({ snapshot: loadJson("contracts/partial.json") }));
  const byId = Object.fromEntries(view.cards.map((card) => [card.providerId, card]));
  assert.equal(byId.codex.status, "ok");
  assert.equal(byId.cursor.status, "stale");
  assert.equal(byId.cursor.statusText, COPY.statusStale);
  assert.equal(byId.claude.status, "unavailable");
  assert.equal(byId.claude.showMeters, false);
  assert.match(byId.claude.hint, /尚未在本機登入/);
  assert.equal(byId.cursor.unofficial, true);
});

test("claude waiting and cursor unofficial hints are understandable", () => {
  const snapshot = loadJson("contracts/error.json");
  snapshot.providers.claude.error = {
    category: "not_configured",
    message: "Waiting for Claude status-line input",
    retryable: true,
    code: "waiting_statusline",
  };
  const view = buildViewModel(baseState({ snapshot }));
  const claude = view.cards.find((card) => card.providerId === "claude");
  const cursor = view.cards.find((card) => card.providerId === "cursor");
  assert.equal(claude.hint, COPY.claudeWaiting);
  assert.equal(cursor.hint, COPY.notInstalled);
  assert.equal(cursor.unofficial, true);
  assert.equal(cursor.unofficialText, COPY.cursorUnofficial);
});

test("offline keeps last-good meters and original collected_at", () => {
  const snapshot = loadJson("contracts/ok.json");
  const view = buildViewModel(
    baseState({
      collectorOffline: true,
      snapshot,
      lastGoodSnapshot: snapshot,
    }),
  );
  assert.equal(view.collectorOffline, true);
  assert.equal(view.banner, COPY.offlineKept);
  assert.equal(view.cards[0].lastGood, true);
  assert.equal(view.cards[0].updatedText, "剛剛更新（5/18 03:33）");
  assert.equal(view.cards[0].showUpdated, true);
  assert.equal(view.cards[0].meters[0].remainingText, "82%");
});

test("offline without last-good does not invent numbers", () => {
  const view = buildViewModel(
    baseState({
      collectorOffline: true,
      snapshot: null,
      lastGoodSnapshot: null,
    }),
  );
  assert.equal(view.banner, COPY.collectorOffline);
  assert.equal(view.cards[0].showMeters, false);
  assert.equal(view.cards[0].meters.length, 0);
});

test("all disabled is an empty settings screen", () => {
  const view = buildViewModel(
    baseState({
      confirmed: { revision: 0, enabled_providers: [] },
      draft: [],
      snapshot: null,
      lastGoodSnapshot: null,
      usageCode: "no_enabled_providers",
      health: { state: "idle" },
    }),
  );
  assert.equal(view.cards.length, 0);
  assert.equal(view.banner, COPY.emptyEnabled);
  assert.equal(view.showEmpty, false);
});

test("snapshot_not_ready is collecting, snapshot_unavailable is a service problem", () => {
  const pending = buildViewModel(
    baseState({
      snapshot: null,
      lastGoodSnapshot: null,
      usageCode: "snapshot_not_ready",
    }),
  );
  assert.equal(pending.banner, COPY.collecting);
  const unavailable = buildViewModel(
    baseState({
      snapshot: null,
      lastGoodSnapshot: null,
      usageCode: "snapshot_unavailable",
    }),
  );
  assert.equal(unavailable.banner, COPY.snapshotUnavailable);
});

test("past reset is waiting, not refilled to 100%", () => {
  const snapshot = loadJson("contracts/ok.json");
  snapshot.providers.codex.meters[0].reset_at = NOW - 10;
  const view = buildViewModel(
    baseState({
      confirmed: { revision: 1, enabled_providers: ["codex"] },
      snapshot,
    }),
  );
  assert.equal(view.cards[0].meters[0].resetText, COPY.waitingReset);
  assert.equal(view.cards[0].meters[0].resetPast, true);
  assert.notEqual(view.cards[0].meters[0].remainingText, "100%");
});

test("amount meters keep used and limit, and hide missing amount rows", () => {
  const view = buildViewModel(
    baseState({
      confirmed: { revision: 1, enabled_providers: ["cursor"] },
      draft: ["cursor"],
      snapshot: loadJson("contracts/ok-with-spend.json"),
    }),
  );
  const meters = Object.fromEntries(view.cards[0].meters.map((meter) => [meter.id, meter]));
  assert.equal(meters.cursor_models.showUsed, false);
  assert.equal(meters.cursor_models.showLimit, false);
  assert.equal(meters.cursor_models.showRemainingAmount, false);
  assert.equal(meters.on_demand.showUsed, true);
  assert.equal(meters.on_demand.usedText, "4.5 USD");
  assert.equal(meters.on_demand.showLimit, false);
  assert.equal(meters.on_demand.showRemainingAmount, false);
  assert.equal(meters.on_demand.showRemaining, false);

  const withLimit = loadJson("contracts/ok-with-spend.json");
  withLimit.providers.cursor.meters[2].limit = 20;
  withLimit.providers.cursor.meters[2].remaining = 15.5;
  const filled = buildViewModel(
    baseState({
      confirmed: { revision: 1, enabled_providers: ["cursor"] },
      draft: ["cursor"],
      snapshot: withLimit,
    }),
  );
  const spend = filled.cards[0].meters.find((meter) => meter.id === "on_demand");
  assert.equal(spend.showLimit, true);
  assert.equal(spend.limitText, "20 USD");
  assert.equal(spend.showRemainingAmount, true);
  assert.equal(spend.remainingAmountText, "15.5 USD");
  withLimit.providers.cursor.meters[2].used = 0;
  const zeroSpend = buildViewModel(
    baseState({
      confirmed: { revision: 1, enabled_providers: ["cursor"] },
      draft: ["cursor"],
      snapshot: withLimit,
    }),
  ).cards[0].meters.find((meter) => meter.id === "on_demand");
  assert.equal(zeroSpend.showUsed, true);
  assert.equal(zeroSpend.usedText, "0 USD");
});

test("low remaining quota is flagged at 20 percent and keeps a text warning", () => {
  const snapshot = loadJson("contracts/ok.json");
  snapshot.providers.codex.meters[0].remaining_percentage = 20;
  snapshot.providers.codex.meters[1].remaining_percentage = 21;
  const view = buildViewModel(
    baseState({
      confirmed: { revision: 1, enabled_providers: ["codex"] },
      snapshot,
    }),
  );
  assert.equal(view.cards[0].meters[0].lowQuota, true);
  assert.equal(view.cards[0].meters[0].lowQuotaText, COPY.lowQuota);
  assert.equal(view.cards[0].meters[1].lowQuota, false);
  assert.equal(view.cards[0].meters[1].lowQuotaText, "");
});

test("combined status line uses plain language and settings collapse after setup", () => {
  const ready = buildViewModel(baseState());
  assert.equal(ready.statusText, COPY.healthReady);
  assert.equal(ready.collectorText, COPY.healthReady);
  assert.equal(ready.settingsDefaultOpen, false);
  const firstUse = buildViewModel(
    baseState({
      confirmed: { revision: 0, enabled_providers: [] },
      draft: [],
      snapshot: null,
      lastGoodSnapshot: null,
      usageCode: "no_enabled_providers",
      health: { state: "idle" },
    }),
  );
  assert.equal(firstUse.statusText, COPY.healthIdle);
  assert.equal(firstUse.settingsDefaultOpen, true);
  const offline = buildViewModel(baseState({ collectorOffline: true }));
  assert.equal(offline.statusText, COPY.collectorOffline);
  const degraded = buildViewModel(baseState({ health: { state: "degraded" } }));
  assert.equal(degraded.statusText, COPY.healthDegraded);
});

test("reset text uses injected time zone and a short countdown", () => {
  const snapshot = loadJson("contracts/ok.json");
  snapshot.providers.codex.meters[0].reset_at = NOW + 6 * 86400 + 21 * 3600;
  const utc = buildViewModel(
    baseState({
      confirmed: { revision: 1, enabled_providers: ["codex"] },
      snapshot,
      timeZone: "UTC",
    }),
  );
  const taipei = buildViewModel(
    baseState({
      confirmed: { revision: 1, enabled_providers: ["codex"] },
      snapshot,
      timeZone: "Asia/Taipei",
    }),
  );
  assert.equal(utc.cards[0].meters[0].resetText.includes("（6 天 21 小時後）"), true);
  assert.equal(taipei.cards[0].meters[0].resetText.includes("（6 天 21 小時後）"), true);
  assert.notEqual(utc.cards[0].meters[0].resetText, taipei.cards[0].meters[0].resetText);
});

test("disabled providers never receive cards even if snapshot still has them", () => {
  const view = buildViewModel(
    baseState({
      confirmed: { revision: 2, enabled_providers: ["codex"] },
      snapshot: loadJson("contracts/ok.json"),
    }),
  );
  assert.deepEqual(
    view.cards.map((card) => card.providerId),
    ["codex"],
  );
});
