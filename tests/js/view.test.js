import assert from "node:assert/strict";
import test from "node:test";

import {
  COPY,
  providerHint,
  saveDiagnostic,
  statusLabel,
} from "../../src/agent_meter/assets/dashboard/copy.js";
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
  assert.equal(byId.cursor.showMeters, true);
  assert.equal(byId.cursor.hint, COPY.timeout);
  assert.equal(byId.cursor.hint.includes("Cursor usage request timed out"), false);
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
  assert.match(claude.hint, /手動設定/);
  assert.match(claude.hint, /docs\/providers\/claude\.md/);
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

test("each error category has distinct Chinese copy and hides backend English", () => {
  const categories = [
    "not_configured",
    "not_installed",
    "not_authenticated",
    "auth_expired",
    "login_unusable",
    "timeout",
    "network",
    "upstream",
    "malformed_response",
    "cache",
    "internal",
  ];
  const hints = new Set();
  for (const category of categories) {
    const snapshot = loadJson("contracts/error.json");
    snapshot.providers = {
      cursor: {
        status: "unavailable",
        source: "cursor_dashboard_connect_rpc",
        collected_at: null,
        stale_after_seconds: 900,
        meters: [],
        error: {
          category,
          message: "Provider authentication expired",
          retryable: false,
        },
      },
    };
    const view = buildViewModel(
      baseState({
        confirmed: { revision: 1, enabled_providers: ["cursor"] },
        draft: ["cursor"],
        snapshot,
      }),
    );
    const card = view.cards[0];
    assert.equal(card.hint.includes("Provider authentication expired"), false);
    assert.match(card.hint, /[\u4e00-\u9fff]/);
    hints.add(card.hint);
  }
  assert.equal(hints.size, categories.length);
});

test("login, expiry, unusable login, timeout, and network copy stay distinct", () => {
  const expected = {
    not_authenticated: COPY.notAuthenticated,
    auth_expired: COPY.authExpired,
    login_unusable: COPY.loginUnusable,
    timeout: COPY.timeout,
    network: COPY.network,
  };
  const seen = new Set();
  for (const [category, copy] of Object.entries(expected)) {
    const snapshot = loadJson("contracts/unavailable-login-unusable.json");
    snapshot.providers.cursor.error.category = category;
    snapshot.providers.cursor.error.message = "English backend message must stay hidden";
    const view = buildViewModel(
      baseState({
        confirmed: { revision: 1, enabled_providers: ["cursor"] },
        draft: ["cursor"],
        snapshot,
      }),
    );
    assert.equal(view.cards[0].hint, copy);
    seen.add(copy);
  }
  assert.equal(seen.size, 5);
  assert.equal(COPY.loginUnusable.includes("請重新登入"), false);
  assert.equal(COPY.loginUnusable.includes("provider"), false);
  assert.equal(COPY.loginUnusable.includes("之後會再支援"), false);
  assert.equal(COPY.loginUnusable.includes("重新登入也不會改變"), false);
  assert.match(COPY.loginUnusable, /立即更新/);
  assert.match(COPY.loginUnusable, /重新啟用/);
  assert.match(COPY.loginUnusable, /重新啟動服務/);
});

test("hint, status, and save copy fall back for unknown and prototype keys", () => {
  const unsafeKeys = ["not_a_real_key", "toString", "__proto__", "constructor", "valueOf"];
  for (const category of unsafeKeys) {
    assert.equal(providerHint("cursor", { error: { category } }), COPY.unknownError);
  }
  assert.equal(providerHint("cursor", { error: {} }), "");
  assert.equal(providerHint("cursor", { status: "ok" }), "");
  assert.equal(providerHint("cursor", null), "");

  for (const status of unsafeKeys) {
    assert.equal(statusLabel(status), COPY.missing);
  }
  assert.equal(statusLabel("ok"), COPY.statusOk);
  assert.equal(statusLabel("stale"), COPY.statusStale);

  for (const code of unsafeKeys) {
    assert.equal(saveDiagnostic(code), COPY.saveFailed);
  }
  assert.equal(saveDiagnostic("revision_conflict"), COPY.saveConflict);
  assert.equal(saveDiagnostic("forbidden"), COPY.saveForbidden);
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
