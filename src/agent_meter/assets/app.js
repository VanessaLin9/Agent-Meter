/**
 * Browser entry for the same-origin local dashboard.
 *
 * Responsibility: bind DOM events, start polling, and clean up on unload.
 * Non-goals: persisting settings or CSRF tokens in browser storage.
 *
 * Contract: docs/contracts/http-api.md. GET refresh does not collect usage.
 * SECURITY: token stays in the API client closure. Account labels stay in
 * dashboard memory and are not written to browser storage.
 */

import { createApiClient } from "./dashboard/api.js";
import { createDashboard } from "./dashboard/dashboard.js";
import { renderDashboard } from "./dashboard/render.js";

let dashboard;
const api = createApiClient({
  fetchImpl: globalThis.fetch.bind(globalThis),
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
  const settingsPanel = document.getElementById("settings-panel");
  if (settingsPanel) {
    settingsPanel.addEventListener("toggle", () => {
      // CONTRACT: ignore toggle events caused by dashboard-driven open changes.
      dashboard.noteSettingsPanelToggle(Boolean(settingsPanel.open));
    });
  }
  const hideAccounts = document.getElementById("hide-accounts");
  if (hideAccounts) {
    hideAccounts.addEventListener("change", () => {
      dashboard.setHideAccounts(Boolean(hideAccounts.checked));
    });
  }
  const httpPort = document.getElementById("http-port");
  if (httpPort) {
    httpPort.addEventListener("input", () => {
      dashboard.setHttpPortDraft(httpPort.value);
    });
  }
}

bind();
dashboard.start();

function shutdown() {
  dashboard.stop();
}

globalThis.addEventListener("pagehide", shutdown);
globalThis.addEventListener("beforeunload", shutdown);
