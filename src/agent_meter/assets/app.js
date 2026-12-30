/**
 * Browser entry for the same-origin local dashboard.
 *
 * Responsibility: bind DOM events, start polling, reread account labels
 * after an accepted manual refresh, and clean up on unload.
 * Non-goals: persisting settings or CSRF tokens in browser storage.
 *
 * Contract: docs/contracts/http-api.md. GET refresh does not collect usage.
 * SECURITY: token stays in the API client closure.
 */

import { createAccountUi } from "./dashboard/account.js";
import { createApiClient } from "./dashboard/api.js";
import { createDashboard } from "./dashboard/dashboard.js";
import { renderDashboard } from "./dashboard/render.js";

let dashboard;
const api = createApiClient({
  fetchImpl: globalThis.fetch.bind(globalThis),
  getAbortSignal: () => (dashboard ? dashboard.abortSignal() : undefined),
});

const accounts = createAccountUi({
  fetchImpl: globalThis.fetch.bind(globalThis),
  document,
  getAbortSignal: () => (dashboard ? dashboard.abortSignal() : undefined),
});

dashboard = createDashboard({
  api,
  nowMs: () => Date.now(),
  setTimeoutFn: globalThis.setTimeout.bind(globalThis),
  clearTimeoutFn: globalThis.clearTimeout.bind(globalThis),
  setIntervalFn: globalThis.setInterval.bind(globalThis),
  clearIntervalFn: globalThis.clearInterval.bind(globalThis),
  render: (view) => {
    renderDashboard(document, view);
    // CONTRACT: countdown re-renders cards every second; only repaint labels.
    accounts.paint();
  },
  onRefreshAccepted: () => {
    // CONTRACT: GET /accounts stays independent of /usage. Follow-up is
    // bounded by the usage wait plus the 8s account-read deadline.
    void accounts.followManualRefresh();
  },
});

function bind() {
  const save = document.getElementById("save-settings");
  if (save) {
    save.addEventListener("click", () => {
      void dashboard.save();
    });
  }
  const refresh = document.getElementById("manual-refresh");
  if (refresh) {
    refresh.addEventListener("click", () => {
      void dashboard.requestManualRefresh();
    });
  }
  for (const providerId of ["codex", "cursor", "claude"]) {
    const input = document.getElementById(`provider-${providerId}`);
    if (input) {
      input.addEventListener("change", () => {
        dashboard.setDraft(providerId, input.checked);
      });
    }
  }
  accounts.bindToggle(document.getElementById("hide-accounts"));
}

bind();
dashboard.start();
void accounts.refresh();
const accountTimer = globalThis.setInterval(() => {
  void accounts.refresh();
}, 5000);

function shutdown() {
  dashboard.stop();
  accounts.stop();
  globalThis.clearInterval(accountTimer);
}

globalThis.addEventListener("pagehide", shutdown);
globalThis.addEventListener("beforeunload", shutdown);
