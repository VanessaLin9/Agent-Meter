/**
 * Local dashboard account labels and hide toggle.
 *
 * Responsibility: GET /accounts, keep labels in page memory, paint them
 * under card titles, honor a hide switch, and reread labels after an
 * accepted manual refresh. Non-goals: usage rendering, settings
 * persistence, login, or writing browser storage.
 *
 * Inputs: same-origin fetch, Document, a hide checkbox, and optional
 * timers. Outputs: DOM text under each provider card. Units: follow-up
 * windows and poll intervals are milliseconds. Contract: GET /accounts.
 * SECURITY: labels and the hide switch stay in page memory. They are not
 * written to browser storage, cookies, or backend settings.
 * FALLBACK: fetch failure leaves quota cards unchanged and omits labels.
 */

import { REFRESH_WAIT_TIMEOUT_MS } from "./manual-refresh.js";

const ACCOUNTS_PATH = "/accounts";
// CONTRACT: Codex/Cursor account readers use an 8s deadline after usage
// is published. Follow-up polling stays inside usage wait plus that bound.
export const ACCOUNT_READ_DEADLINE_MS = 8000;
export const ACCOUNT_FOLLOWUP_POLL_MS = 500;
export const ACCOUNT_FOLLOWUP_WINDOW_MS = REFRESH_WAIT_TIMEOUT_MS + ACCOUNT_READ_DEADLINE_MS;

function assertSafePath(path) {
  if (typeof path !== "string" || !path.startsWith("/") || path.includes("?") || path.includes("#")) {
    throw new Error("API path must be a same-origin relative path without query or hash");
  }
}

export function formatAccountText(entry) {
  if (!entry || typeof entry !== "object") {
    return "";
  }
  const label = typeof entry.label === "string" ? entry.label.trim() : "";
  if (label === "") {
    return "";
  }
  const plan = typeof entry.plan === "string" ? entry.plan.trim() : "";
  return plan === "" ? label : `${label} · ${plan}`;
}

export function createAccountUi({
  fetchImpl,
  document,
  getAbortSignal,
  nowMs,
  setTimeoutFn,
  clearTimeoutFn,
  followupWindowMs,
  followupPollMs,
} = {}) {
  const fetchFn = fetchImpl ?? globalThis.fetch.bind(globalThis);
  const doc = document ?? globalThis.document;
  const clock = typeof nowMs === "function" ? nowMs : () => Date.now();
  const schedule =
    typeof setTimeoutFn === "function" ? setTimeoutFn : globalThis.setTimeout.bind(globalThis);
  const cancel =
    typeof clearTimeoutFn === "function" ? clearTimeoutFn : globalThis.clearTimeout.bind(globalThis);
  const windowMs = Number.isFinite(followupWindowMs) ? followupWindowMs : ACCOUNT_FOLLOWUP_WINDOW_MS;
  const pollMs = Number.isFinite(followupPollMs) ? followupPollMs : ACCOUNT_FOLLOWUP_POLL_MS;
  let accounts = {};
  let hidden = false;
  let stopped = false;
  let requestSeq = 0;
  let followupGeneration = 0;
  let followupTimerId = null;
  let followupDelayResolve = null;

  function currentAccounts() {
    return accounts && typeof accounts === "object" ? accounts : {};
  }

  function paint() {
    const cards = doc.getElementById("provider-cards");
    if (!cards) {
      return;
    }
    for (const card of cards.children) {
      const providerId = card.getAttribute("data-provider");
      if (!providerId) {
        continue;
      }
      const existing = [...card.children].find((node) => node.className === "card-account");
      const text = hidden ? "" : formatAccountText(currentAccounts()[providerId]);
      if (text === "") {
        if (existing) {
          card.removeChild(existing);
        }
        continue;
      }
      const node = existing ?? doc.createElement("p");
      node.className = "card-account";
      node.textContent = text;
      if (!existing) {
        const header = [...card.children].find((child) => child.className === "card-header");
        if (header && header.nextSibling) {
          card.insertBefore(node, header.nextSibling);
        } else if (header) {
          card.appendChild(node);
        } else {
          card.appendChild(node);
        }
      }
    }
  }

  function clearFollowupTimer() {
    if (followupTimerId !== null) {
      cancel(followupTimerId);
      followupTimerId = null;
    }
    if (followupDelayResolve) {
      const resolve = followupDelayResolve;
      followupDelayResolve = null;
      resolve();
    }
  }

  function delay(ms) {
    return new Promise((resolve) => {
      followupDelayResolve = resolve;
      followupTimerId = schedule(() => {
        followupTimerId = null;
        followupDelayResolve = null;
        resolve();
      }, ms);
    });
  }

  async function refresh() {
    if (stopped) {
      return;
    }
    assertSafePath(ACCOUNTS_PATH);
    const seq = requestSeq + 1;
    requestSeq = seq;
    try {
      const signal = typeof getAbortSignal === "function" ? getAbortSignal() : undefined;
      const response = await fetchFn(ACCOUNTS_PATH, {
        method: "GET",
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
      // CONTRACT: a slower earlier GET /accounts must not replace a newer one.
      if (stopped || seq !== requestSeq) {
        return;
      }
      if (response.status === 200 && body && body.accounts && typeof body.accounts === "object") {
        accounts = body.accounts;
      } else {
        accounts = {};
      }
    } catch {
      if (stopped || seq !== requestSeq) {
        return;
      }
      // FALLBACK: keep quota UI; drop labels rather than showing a stale account
      // after a failed read.
      accounts = {};
    }
    paint();
  }

  async function followManualRefresh() {
    if (stopped) {
      return;
    }
    followupGeneration += 1;
    const generation = followupGeneration;
    clearFollowupTimer();
    const deadline = clock() + Math.max(windowMs, 0);
    await refresh();
    while (!stopped && generation === followupGeneration && clock() < deadline) {
      await delay(pollMs);
      if (stopped || generation !== followupGeneration) {
        return;
      }
      await refresh();
    }
  }

  function setHidden(nextHidden) {
    hidden = Boolean(nextHidden);
    paint();
  }

  function isHidden() {
    return hidden;
  }

  function bindToggle(toggle) {
    if (!toggle) {
      return;
    }
    toggle.checked = hidden;
    toggle.addEventListener("change", () => {
      setHidden(Boolean(toggle.checked));
    });
  }

  function stop() {
    stopped = true;
    followupGeneration += 1;
    requestSeq += 1;
    clearFollowupTimer();
  }

  return {
    refresh,
    followManualRefresh,
    paint,
    setHidden,
    isHidden,
    bindToggle,
    stop,
    getAccounts() {
      return { ...currentAccounts() };
    },
  };
}

export { ACCOUNTS_PATH };
