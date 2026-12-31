import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

import { COPY } from "../../src/agent_meter/assets/dashboard/copy.js";
import { createDashboard } from "../../src/agent_meter/assets/dashboard/dashboard.js";
import { parseHttpPortDraft } from "../../src/agent_meter/assets/dashboard/port.js";
import { ASSETS, createFakeTime, createMockApi, loadJson } from "./helpers.js";

function settingsDoc(revision, enabled, httpPort) {
  const document = { settings_version: 1, revision, enabled_providers: enabled };
  if (httpPort !== undefined) {
    document.http_port = httpPort;
  }
  return document;
}

async function bootDashboard(api, clock) {
  const dashboard = createDashboard({
    api,
    nowMs: clock.nowMs,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    setIntervalFn: clock.setIntervalFn,
    clearIntervalFn: clock.clearIntervalFn,
    listenPort: 19000,
    render: () => {},
  });
  dashboard.start();
  await clock.flush();
  await clock.flush();
  return dashboard;
}

test("index.html has a collapsed advanced settings port field and fixed bind host", () => {
  const html = readFileSync(join(ASSETS, "index.html"), "utf8");
  assert.equal(html.includes('id="advanced-settings"'), true);
  assert.equal(html.includes("進階設定"), true);
  assert.equal(html.includes('id="http-port"'), true);
  assert.equal(html.includes("127.0.0.1"), true);
  assert.equal(html.includes("8797"), true);
  assert.equal(html.includes("8787"), false);
  const advancedAt = html.indexOf('id="advanced-settings"');
  const saveAt = html.indexOf('id="save-settings"');
  assert.equal(advancedAt > 0 && saveAt > advancedAt, true);
});

test("empty port draft means unset; invalid drafts are rejected", () => {
  assert.deepEqual(parseHttpPortDraft(""), { ok: true, value: null });
  assert.deepEqual(parseHttpPortDraft("  "), { ok: true, value: null });
  assert.deepEqual(parseHttpPortDraft("8797"), { ok: true, value: 8797 });
  assert.deepEqual(parseHttpPortDraft("1"), { ok: true, value: 1 });
  assert.deepEqual(parseHttpPortDraft("65535"), { ok: true, value: 65535 });
  for (const raw of ["0", "65536", "8797.5", "abc", "90a1", "+8797", "-1"]) {
    assert.equal(parseHttpPortDraft(raw).ok, false);
  }
});

test("saving a new port persists it and asks for a restart", async () => {
  const clock = createFakeTime();
  let revision = 0;
  let enabled = [];
  let httpPort;
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({
      ok: true,
      status: 200,
      body: settingsDoc(revision, enabled, httpPort),
    }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "idle" } }),
    getUsage: async () => ({
      ok: false,
      status: 503,
      body: loadJson("service/errors/no-enabled-providers.json"),
    }),
    putSettings: async (payload) => {
      enabled = payload.enabledProviders;
      httpPort = payload.httpPort === null ? undefined : payload.httpPort;
      revision += 1;
      return { ok: true, status: 200, body: settingsDoc(revision, enabled, httpPort) };
    },
  });
  const dashboard = await bootDashboard(api, clock);
  dashboard.setHttpPortDraft("19001");
  await dashboard.save();
  const put = api.calls.find((call) => call.method === "PUT");
  assert.equal(put.payload.httpPort, 19001);
  assert.equal(dashboard.getState().confirmed.http_port, 19001);
  assert.equal(dashboard.getState().diagnostic, COPY.portRestartRequired);
  dashboard.stop();
});

test("clearing the port field saves null and restores the default after restart", async () => {
  const clock = createFakeTime();
  let revision = 1;
  let httpPort = 19001;
  const api = createMockApi({
    bootstrap: async () => ({ ok: true, status: 200 }),
    getSettings: async () => ({
      ok: true,
      status: 200,
      body: settingsDoc(revision, [], httpPort),
    }),
    getHealth: async () => ({ ok: true, status: 200, body: { state: "idle" } }),
    getUsage: async () => ({
      ok: false,
      status: 503,
      body: loadJson("service/errors/no-enabled-providers.json"),
    }),
    putSettings: async (payload) => {
      httpPort = payload.httpPort === null ? undefined : payload.httpPort;
      revision += 1;
      return { ok: true, status: 200, body: settingsDoc(revision, [], httpPort) };
    },
  });
  const dashboard = await bootDashboard(api, clock);
  assert.equal(dashboard.getState().httpPortDraft, "19001");
  dashboard.setHttpPortDraft("");
  await dashboard.save();
  const put = api.calls.find((call) => call.method === "PUT");
  assert.equal(put.payload.httpPort, null);
  assert.equal(dashboard.getState().confirmed.http_port, null);
  dashboard.stop();
});

test("invalid port draft is not sent and keeps the previous confirmation", async () => {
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
    putSettings: async () => {
      throw new Error("invalid draft must not be saved");
    },
  });
  const dashboard = await bootDashboard(api, clock);
  dashboard.setHttpPortDraft("70000");
  await dashboard.save();
  assert.equal(api.calls.filter((call) => call.method === "PUT").length, 0);
  assert.equal(dashboard.getState().diagnostic, COPY.portInvalid);
  dashboard.stop();
});
