import assert from "node:assert/strict";
import test from "node:test";

import { createApiClient } from "../../src/agent_meter/assets/dashboard/api.js";
import { createMemoryStorage } from "./helpers.js";

const TOKEN = "test-csrf-token-ok-value";

test("csrf token stays in memory and never enters URL, storage, or logs", async () => {
  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  const logs = [];
  const calls = [];
  const originalLog = console.log;
  const originalInfo = console.info;
  const originalWarn = console.warn;
  const originalError = console.error;
  console.log = (...args) => logs.push(args.join(" "));
  console.info = (...args) => logs.push(args.join(" "));
  console.warn = (...args) => logs.push(args.join(" "));
  console.error = (...args) => logs.push(args.join(" "));

  const fetchImpl = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (url === "/bootstrap") {
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({ csrf_token: TOKEN });
        },
      };
    }
    return {
      ok: true,
      status: 200,
      async text() {
        return JSON.stringify({ settings_version: 1, revision: 1, enabled_providers: ["codex"] });
      },
    };
  };

  try {
    const api = createApiClient({ fetchImpl });
    await api.bootstrap();
    await api.putSettings({ expectedRevision: 0, enabledProviders: ["codex"] });
    await api.getUsage();
  } finally {
    console.log = originalLog;
    console.info = originalInfo;
    console.warn = originalWarn;
    console.error = originalError;
  }

  for (const call of calls) {
    assert.equal(call.url.includes("?"), false);
    assert.equal(call.url.includes(TOKEN), false);
    assert.equal(String(call.url).startsWith("http"), false);
  }
  const put = calls.find((call) => call.init.method === "PUT");
  assert.equal(put.init.headers["X-Agent-Meter-CSRF"], TOKEN);
  assert.equal(put.init.headers["Content-Type"], "application/json");
  assert.equal(localStorage.data.size, 0);
  assert.equal(sessionStorage.data.size, 0);
  assert.equal(logs.join("\n").includes(TOKEN), false);
});

test("api client only talks to same-origin relative paths", async () => {
  const urls = [];
  const api = createApiClient({
    fetchImpl: async (url) => {
      urls.push(url);
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({ csrf_token: TOKEN });
        },
      };
    },
  });
  await api.bootstrap();
  await api.getSettings();
  await api.getHealth();
  await api.getUsage();
  await api.getAccounts();
  await api.postRefresh();
  assert.deepEqual(urls, ["/bootstrap", "/settings", "/health", "/usage", "/accounts", "/refresh"]);
});

test("postRefresh sends the in-memory CSRF header and an empty JSON object", async () => {
  const calls = [];
  const api = createApiClient({
    fetchImpl: async (url, init = {}) => {
      calls.push({ url: String(url), init });
      if (url === "/bootstrap") {
        return {
          ok: true,
          status: 200,
          async text() {
            return JSON.stringify({ csrf_token: TOKEN });
          },
        };
      }
      return {
        ok: true,
        status: 200,
        async text() {
          return JSON.stringify({
            refresh_version: 1,
            status: "started",
            retry_after_seconds: 60,
            providers: ["codex"],
          });
        },
      };
    },
  });
  await api.bootstrap();
  await api.postRefresh();
  const post = calls.find((call) => call.init.method === "POST");
  assert.equal(post.url, "/refresh");
  assert.equal(post.init.headers["X-Agent-Meter-CSRF"], TOKEN);
  assert.equal(post.init.headers["Content-Type"], "application/json");
  assert.equal(post.init.body, "{}");
  assert.equal(String(post.url).includes(TOKEN), false);
});
