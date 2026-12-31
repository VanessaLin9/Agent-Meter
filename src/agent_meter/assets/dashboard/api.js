/**
 * Same-origin loopback API client for the desktop dashboard.
 *
 * Responsibility: GET bootstrap/settings/health/usage/accounts, PUT settings,
 * and POST refresh. Non-goals: provider login, token persistence, or live
 * upstream calls.
 *
 * Inputs: relative paths on the current origin. Outputs: parsed JSON plus
 * HTTP status. CSRF token stays in this module's memory only.
 * Contract: docs/contracts/http-api.md.
 * SECURITY: token never enters URL, storage, cookie, or console.
 * Retry owner: dashboard.js may re-bootstrap once after HTTP 403.
 */

const CSRF_HEADER = "X-Agent-Meter-CSRF";

const PATHS = Object.freeze({
  bootstrap: "/bootstrap",
  settings: "/settings",
  health: "/health",
  usage: "/usage",
  accounts: "/accounts",
  refresh: "/refresh",
});

function assertSafePath(path) {
  if (typeof path !== "string" || !path.startsWith("/") || path.includes("?") || path.includes("#")) {
    throw new Error("API path must be a same-origin relative path without query or hash");
  }
}

export function createApiClient({ fetchImpl, getAbortSignal } = {}) {
  const fetchFn = fetchImpl ?? globalThis.fetch.bind(globalThis);
  // SECURITY: anti-CSRF token lives only in this closure.
  let csrfToken = null;

  async function send(path, init) {
    assertSafePath(path);
    const signal = typeof getAbortSignal === "function" ? getAbortSignal() : undefined;
    const response = await fetchFn(path, {
      ...init,
      credentials: "same-origin",
      cache: "no-store",
      signal,
    });
    const text = await response.text();
    let body = null;
    if (text !== "") {
      try {
        body = JSON.parse(text);
      } catch {
        body = null;
      }
    }
    return { ok: response.ok, status: response.status, body };
  }

  return {
    abortAndReset() {
      csrfToken = null;
    },
    hasToken() {
      return typeof csrfToken === "string" && csrfToken !== "";
    },
    async bootstrap() {
      const result = await send(PATHS.bootstrap, { method: "GET" });
      const token = result.body && typeof result.body.csrf_token === "string" ? result.body.csrf_token : "";
      if (result.status === 200 && token !== "") {
        csrfToken = token;
        return { ok: true, status: 200 };
      }
      csrfToken = null;
      return { ok: false, status: result.status, body: result.body };
    },
    async getSettings() {
      return send(PATHS.settings, { method: "GET" });
    },
    async getHealth() {
      return send(PATHS.health, { method: "GET" });
    },
    async getUsage() {
      return send(PATHS.usage, { method: "GET" });
    },
    async getAccounts() {
      return send(PATHS.accounts, { method: "GET" });
    },
    async putSettings({ expectedRevision, enabledProviders, httpPort }) {
      if (typeof csrfToken !== "string" || csrfToken === "") {
        return { ok: false, status: 403, body: { error: { code: "forbidden" } } };
      }
      const body = {
        expected_revision: expectedRevision,
        enabled_providers: enabledProviders,
      };
      if (httpPort !== undefined) {
        body.http_port = httpPort;
      }
      return send(PATHS.settings, {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          [CSRF_HEADER]: csrfToken,
        },
        body: JSON.stringify(body),
      });
    },
    async postRefresh() {
      // SECURITY: same in-memory CSRF header as PUT /settings. Token never
      // enters the URL or a persisted store.
      if (typeof csrfToken !== "string" || csrfToken === "") {
        return { ok: false, status: 403, body: { error: { code: "forbidden" } } };
      }
      return send(PATHS.refresh, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          [CSRF_HEADER]: csrfToken,
        },
        body: "{}",
      });
    },
  };
}

export { CSRF_HEADER, PATHS };
