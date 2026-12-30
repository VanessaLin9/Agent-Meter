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
  assert.equal(view.cards[0].collectedAtText, "2033-05-18 03:33:00 UTC");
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
  assert.equal(view.showEmpty, true);
  assert.equal(view.banner, COPY.emptyEnabled);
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

test("account labels stay on the card view and hide without dropping quota", () => {
  const visible = buildViewModel(
    baseState({
      confirmed: { revision: 1, enabled_providers: ["codex"] },
      draft: ["codex"],
      accounts: { codex: { label: "demo-codex@example.test", plan: "plus" } },
    }),
  );
  assert.equal(visible.cards[0].accountText, "demo-codex@example.test · plus");
  const hidden = buildViewModel(
    baseState({
      confirmed: { revision: 1, enabled_providers: ["codex"] },
      draft: ["codex"],
      accounts: { codex: { label: "demo-codex@example.test", plan: "plus" } },
      hideAccounts: true,
    }),
  );
  assert.equal(hidden.cards[0].accountText, "");
  assert.equal(hidden.cards[0].meters.length > 0, true);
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
