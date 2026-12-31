/**
 * Local dashboard controller: settings draft, fencing, poll, and save.
 *
 * Responsibility: keep confirmed settings as the display source of truth,
 * fence late usage responses, trigger same-origin manual refresh, and
 * expose a renderable state. Non-goals: theme, history charts, or login.
 *
 * Inputs: API client, clock, timers, and a render callback. Outputs: view
 * state. Units: nowSeconds is UTC Unix seconds from the injected clock.
 * Contract: docs/contracts/http-api.md and docs/contracts/settings.md.
 * SECURITY: CSRF token stays in the API client memory.
 * FALLBACK: offline keeps last-good usage and original collected_at.
 */

import { COPY, PROVIDER_ORDER, saveDiagnostic } from "./copy.js";
import {
  createSequenceFence,
  projectEnabledProviders,
  sameProviderList,
  settingsResponseApplies,
  usageResponseApplies,
} from "./fencing.js";
import {
  REFRESH_POLL_INTERVAL_MS,
  REFRESH_WAIT_TIMEOUT_MS,
  cooldownHint,
  hasPolledProvider,
  polledEnabledProviders,
  refreshLooksComplete,
  remainingCooldownSeconds,
  usageFingerprint,
} from "./manual-refresh.js";
import { COUNTDOWN_INTERVAL_MS, createPoller } from "./poller.js";
import {
  confirmedHttpPort,
  effectiveListenPort,
  httpPortDraftFromConfirmed,
  parseHttpPortDraft,
} from "./port.js";
import { buildViewModel } from "./view.js";

function cloneProviders(list) {
  return Array.isArray(list) ? list.filter((item) => PROVIDER_ORDER.includes(item)) : [];
}

function errorCode(body) {
  if (body && body.error && typeof body.error.code === "string") {
    return body.error.code;
  }
  return "";
}

function isNetworkFailure(error) {
  return Boolean(error);
}

function currentListenPort(injected) {
  if (typeof injected === "number" && Number.isInteger(injected) && injected > 0) {
    return injected;
  }
  const location = globalThis.location;
  if (location && typeof location.port === "string" && location.port !== "") {
    const parsed = Number(location.port);
    if (Number.isInteger(parsed) && parsed > 0) {
      return parsed;
    }
  }
  return null;
}

export function createDashboard({
  api,
  nowMs,
  setTimeoutFn,
  clearTimeoutFn,
  setIntervalFn,
  clearIntervalFn,
  render,
  listenPort,
}) {
  const settingsFence = createSequenceFence();
  const usageFence = createSequenceFence();
  const healthFence = createSequenceFence();

  const state = {
    confirmed: null,
    draft: [],
    httpPortDraft: "",
    draftDirty: false,
    saving: false,
    diagnostic: "",
    settingsError: "",
    health: null,
    snapshot: null,
    lastGoodSnapshot: null,
    usageCode: "",
    collectorOffline: false,
    settingsOpen: true,
    settingsOpenLocked: false,
    nowSeconds: Math.floor(nowMs() / 1000),
    settingsEpoch: 0,
    refreshing: false,
    refreshStatus: "",
    cooldownUntilMs: 0,
    accounts: {},
    hideAccounts: false,
  };

  let countdownId = null;
  let stopped = true;
  let abortController = typeof AbortController === "function" ? new AbortController() : null;

  function paint() {
    if (typeof render === "function") {
      render(buildViewModel(state));
    }
  }

  function defaultSettingsOpen() {
    const enabled =
      state.confirmed && Array.isArray(state.confirmed.enabled_providers)
        ? state.confirmed.enabled_providers
        : [];
    return !state.confirmed || enabled.length === 0 || Boolean(state.settingsError);
  }

  function syncSettingsOpenDefault() {
    // CONTRACT: once the user toggles settings, poll/save must not override it.
    if (!state.settingsOpenLocked) {
      state.settingsOpen = defaultSettingsOpen();
    }
  }

  function applyConfirmed(document, { syncDraft }) {
    const httpPort = confirmedHttpPort(document);
    state.confirmed = {
      revision: document.revision,
      enabled_providers: cloneProviders(document.enabled_providers),
      http_port: httpPort,
    };
    state.settingsError = "";
    syncSettingsOpenDefault();
    if (syncDraft || !state.draftDirty) {
      state.draft = cloneProviders(state.confirmed.enabled_providers);
      state.httpPortDraft = httpPortDraftFromConfirmed(httpPort);
      state.draftDirty = false;
    }
    if (state.snapshot) {
      state.snapshot = projectEnabledProviders(state.snapshot, state.confirmed.enabled_providers);
    }
    if (state.lastGoodSnapshot) {
      state.lastGoodSnapshot = projectEnabledProviders(
        state.lastGoodSnapshot,
        state.confirmed.enabled_providers,
      );
    }
    if (state.confirmed.enabled_providers.length === 0) {
      // CONTRACT: all-disabled is the empty settings screen, not fake meters.
      state.usageCode = "no_enabled_providers";
      state.snapshot = null;
    }
  }

  function markDraftDirty() {
    const confirmedList = state.confirmed ? state.confirmed.enabled_providers : [];
    const confirmedPortDraft = httpPortDraftFromConfirmed(
      state.confirmed ? state.confirmed.http_port : null,
    );
    state.draftDirty =
      !sameProviderList(state.draft, confirmedList) || state.httpPortDraft !== confirmedPortDraft;
  }

  async function ensureBootstrap() {
    if (api.hasToken()) {
      return true;
    }
    const result = await api.bootstrap();
    return Boolean(result && result.ok);
  }

  async function refreshSettings() {
    const seq = settingsFence.next();
    const epoch = state.settingsEpoch;
    const result = await api.getSettings();
    if (
      !settingsResponseApplies({
        requestSeq: seq,
        latestSeq: settingsFence.current(),
        requestEpoch: epoch,
        currentEpoch: state.settingsEpoch,
        incomingRevision: result.body && result.body.revision,
        confirmedRevision: state.confirmed ? state.confirmed.revision : null,
      })
    ) {
      return result;
    }
    if (result.status === 200 && result.body && typeof result.body.revision === "number") {
      const incoming = cloneProviders(result.body.enabled_providers);
      const incomingPort = confirmedHttpPort(result.body);
      const changed =
        !state.confirmed ||
        result.body.revision !== state.confirmed.revision ||
        !sameProviderList(incoming, state.confirmed.enabled_providers) ||
        incomingPort !== state.confirmed.http_port;
      if (changed && state.draftDirty && state.confirmed) {
        applyConfirmed(result.body, { syncDraft: false });
        state.diagnostic = COPY.saveConflict;
      } else {
        applyConfirmed(result.body, { syncDraft: !state.draftDirty });
      }
      return result;
    }
    if (result.status === 503 && errorCode(result.body) === "config_error") {
      state.settingsError = "config_error";
      state.diagnostic = COPY.settingsUnreadable;
      syncSettingsOpenDefault();
    }
    return result;
  }

  async function refreshHealth() {
    const seq = healthFence.next();
    const result = await api.getHealth();
    if (!healthFence.isCurrent(seq)) {
      return result;
    }
    if (result.status === 200 && result.body) {
      state.health = result.body;
    }
    return result;
  }

  async function refreshAccounts() {
    try {
      const result = await api.getAccounts();
      if (
        result.status === 200 &&
        result.body &&
        result.body.accounts &&
        typeof result.body.accounts === "object"
      ) {
        state.accounts = result.body.accounts;
      } else {
        state.accounts = {};
      }
    } catch {
      // FALLBACK: keep quota UI; drop labels rather than showing a stale account.
      state.accounts = {};
    }
  }

  async function refreshUsage() {
    const seq = usageFence.next();
    const requestRevision = state.confirmed ? state.confirmed.revision : -1;
    const result = await api.getUsage();
    if (
      !usageResponseApplies({
        requestSeq: seq,
        latestSeq: usageFence.current(),
        requestRevision,
        confirmedRevision: state.confirmed ? state.confirmed.revision : -1,
      })
    ) {
      return result;
    }
    if (result.status === 200 && result.body && result.body.providers) {
      const enabled = state.confirmed ? state.confirmed.enabled_providers : [];
      const projected = projectEnabledProviders(result.body, enabled);
      state.snapshot = projected;
      state.lastGoodSnapshot = projected;
      state.usageCode = "";
      return result;
    }
    const code = errorCode(result.body);
    if (result.status === 503 && code) {
      state.usageCode = code;
      if (code === "no_enabled_providers") {
        state.snapshot = null;
      }
      // FALLBACK: snapshot_not_ready / unavailable keep last-good only when
      // those providers are still confirmed enabled; never invent meters.
      if (code !== "no_enabled_providers" && state.lastGoodSnapshot && state.confirmed) {
        state.snapshot = projectEnabledProviders(
          state.lastGoodSnapshot,
          state.confirmed.enabled_providers,
        );
      }
    }
    return result;
  }

  async function runCycle() {
    if (stopped) {
      return false;
    }
    state.nowSeconds = Math.floor(nowMs() / 1000);
    try {
      const bootOk = await ensureBootstrap();
      if (!bootOk) {
        state.collectorOffline = true;
        state.diagnostic = state.diagnostic || COPY.bootstrapFailed;
        paint();
        return false;
      }
      // CONTRACT: settings must land before usage so revision fencing has a
      // confirmed enablement list. Parallel GET would drop the first snapshot.
      const settingsResult = await refreshSettings();
      const [healthResult, usageResult] = await Promise.all([refreshHealth(), refreshUsage()]);
      await refreshAccounts();
      const reachable =
        settingsResult.status > 0 && healthResult.status > 0 && usageResult.status > 0;
      if (!reachable) {
        throw new Error("unreachable");
      }
      state.collectorOffline = false;
      if (state.diagnostic === COPY.bootstrapFailed || state.diagnostic === COPY.collectorOffline) {
        state.diagnostic = "";
      }
      paint();
      return true;
    } catch (error) {
      if (stopped) {
        return false;
      }
      if (isNetworkFailure(error)) {
        // FALLBACK: keep last-good cards, mark offline, preserve collected_at.
        state.collectorOffline = true;
        paint();
      }
      return false;
    }
  }

  const poller = createPoller({
    runCycle,
    setTimeoutFn,
    clearTimeoutFn,
  });

  function delay(ms) {
    return new Promise((resolve) => {
      setTimeoutFn(resolve, ms);
    });
  }

  function healthIsCollecting(health) {
    return Boolean(
      health && health.status === 200 && health.body && health.body.collecting === true,
    );
  }

  async function waitForRefresh(beforeFingerprint, providerIds) {
    const deadline = nowMs() + REFRESH_WAIT_TIMEOUT_MS;
    while (nowMs() < deadline && !stopped) {
      const health = await api.getHealth();
      const usage = await api.getUsage();
      if (
        usage.status === 200 &&
        usage.body &&
        refreshLooksComplete(beforeFingerprint, usage.body, providerIds)
      ) {
        return;
      }
      // CONTRACT: identical failures such as login_unusable leave the usage
      // fingerprint unchanged. GET /health collecting=false means the
      // scheduled collect already finished.
      if (!healthIsCollecting(health)) {
        return;
      }
      await delay(REFRESH_POLL_INTERVAL_MS);
    }
  }

  function startCountdown() {
    if (countdownId !== null) {
      return;
    }
    countdownId = setIntervalFn(() => {
      if (stopped) {
        return;
      }
      // CONTRACT: countdown refresh is local only and does not collect usage.
      state.nowSeconds = Math.floor(nowMs() / 1000);
      const remaining = remainingCooldownSeconds(state.cooldownUntilMs, nowMs());
      if (!state.refreshing && remaining > 0) {
        state.refreshStatus = cooldownHint(remaining);
      } else if (!state.refreshing && remaining === 0 && state.refreshStatus.startsWith("還要等 ")) {
        state.refreshStatus = "";
      }
      paint();
    }, COUNTDOWN_INTERVAL_MS);
  }

  function stopCountdown() {
    if (countdownId !== null) {
      clearIntervalFn(countdownId);
      countdownId = null;
    }
  }

  return {
    getState() {
      return {
        ...state,
        draft: [...state.draft],
        confirmed: state.confirmed
          ? {
              revision: state.confirmed.revision,
              enabled_providers: [...state.confirmed.enabled_providers],
              http_port: state.confirmed.http_port,
            }
          : null,
      };
    },
    getView() {
      return buildViewModel(state);
    },
    abortSignal() {
      return abortController ? abortController.signal : undefined;
    },
    start() {
      stopped = false;
      abortController = typeof AbortController === "function" ? new AbortController() : null;
      startCountdown();
      poller.start();
      paint();
    },
    stop() {
      stopped = true;
      poller.stop();
      stopCountdown();
      usageFence.invalidate();
      settingsFence.invalidate();
      healthFence.invalidate();
      if (abortController) {
        abortController.abort();
      }
      api.abortAndReset();
    },
    noteSettingsPanelToggle(open) {
      const next = Boolean(open);
      if (next === state.settingsOpen) {
        // FALLBACK: programmatic open changes also fire toggle; ignore no-ops.
        return;
      }
      state.settingsOpen = next;
      state.settingsOpenLocked = true;
      paint();
    },
    setHideAccounts(hidden) {
      state.hideAccounts = Boolean(hidden);
      paint();
    },
    setDraft(providerId, enabled) {
      if (!PROVIDER_ORDER.includes(providerId) || state.saving) {
        return;
      }
      const next = new Set(state.draft);
      if (enabled) {
        next.add(providerId);
      } else {
        next.delete(providerId);
      }
      state.draft = PROVIDER_ORDER.filter((item) => next.has(item));
      markDraftDirty();
      paint();
    },
    setHttpPortDraft(raw) {
      if (state.saving) {
        return;
      }
      state.httpPortDraft = typeof raw === "string" ? raw : "";
      markDraftDirty();
      paint();
    },
    async save() {
      if (state.saving || !state.confirmed) {
        return;
      }
      state.saving = true;
      state.diagnostic = "";
      paint();
      try {
        const bootOk = await ensureBootstrap();
        if (!bootOk) {
          state.diagnostic = COPY.saveFailed;
          return;
        }
        const parsedPort = parseHttpPortDraft(state.httpPortDraft);
        if (!parsedPort.ok) {
          state.diagnostic = COPY.portInvalid;
          return;
        }
        const payload = {
          expectedRevision: state.confirmed.revision,
          enabledProviders: cloneProviders(state.draft),
          httpPort: parsedPort.value,
        };
        let result = await api.putSettings(payload);
        if (result.status === 403) {
          // FALLBACK: process restart invalidates the in-memory token. Retry once.
          api.abortAndReset();
          const reboot = await api.bootstrap();
          if (reboot && reboot.ok) {
            result = await api.putSettings(payload);
          }
        }
        if (result.status === 409) {
          const latest = await api.getSettings();
          if (latest.status === 200 && latest.body) {
            applyConfirmed(latest.body, { syncDraft: false });
          }
          state.diagnostic = COPY.saveConflict;
          return;
        }
        if (result.status === 200 && result.body && typeof result.body.revision === "number") {
          state.settingsEpoch += 1;
          settingsFence.invalidate();
          usageFence.invalidate();
          applyConfirmed(result.body, { syncDraft: true });
          const savedPort = confirmedHttpPort(result.body);
          const listen = currentListenPort(listenPort);
          // CONTRACT: a saved listen port takes effect only after restart.
          state.diagnostic =
            listen !== null && effectiveListenPort(savedPort) !== listen
              ? COPY.portRestartRequired
              : "";
          // CONTRACT: disable removes cards immediately, before the next poll.
          paint();
          return;
        }
        const code = errorCode(result.body) || (result.status === 403 ? "forbidden" : "save_failed");
        // FALLBACK: failed save keeps the draft and never looks successful.
        state.diagnostic = saveDiagnostic(code);
      } catch {
        state.diagnostic = COPY.saveFailed;
        state.collectorOffline = true;
      } finally {
        state.saving = false;
        paint();
      }
    },
    async requestManualRefresh() {
      if (state.refreshing || state.saving) {
        return;
      }
      const enabled = state.confirmed ? state.confirmed.enabled_providers : [];
      if (!hasPolledProvider(enabled) || state.collectorOffline) {
        return;
      }
      const remaining = remainingCooldownSeconds(state.cooldownUntilMs, nowMs());
      if (remaining > 0) {
        state.refreshStatus = cooldownHint(remaining);
        paint();
        return;
      }
      state.refreshing = true;
      state.refreshStatus = COPY.refreshing;
      paint();
      const watched = polledEnabledProviders(enabled);
      const before = usageFingerprint(state.snapshot, watched);
      try {
        const bootOk = await ensureBootstrap();
        if (!bootOk) {
          state.refreshStatus = COPY.refreshFailed;
          return;
        }
        let result = await api.postRefresh();
        if (result.status === 403) {
          // FALLBACK: process restart invalidates the in-memory token. Retry once.
          api.abortAndReset();
          const reboot = await api.bootstrap();
          if (reboot && reboot.ok) {
            result = await api.postRefresh();
          }
        }
        if (result.status === 403) {
          state.refreshStatus = COPY.refreshForbidden;
          return;
        }
        const body = result.body && typeof result.body === "object" ? result.body : {};
        const status = typeof body.status === "string" ? body.status : "";
        const retryAfter =
          typeof body.retry_after_seconds === "number" ? body.retry_after_seconds : 0;
        if (status === "cooldown") {
          state.cooldownUntilMs = nowMs() + retryAfter * 1000;
          state.refreshStatus = cooldownHint(retryAfter);
          return;
        }
        if (status === "idle") {
          state.refreshStatus = COPY.refreshIdle;
          return;
        }
        if (result.status !== 200 || (status !== "started" && status !== "in_progress")) {
          state.refreshStatus = COPY.refreshFailed;
          return;
        }
        if (retryAfter > 0) {
          state.cooldownUntilMs = nowMs() + retryAfter * 1000;
        }
        await waitForRefresh(before, watched);
        await refreshUsage();
        await refreshAccounts();
        const cooldownLeft = remainingCooldownSeconds(state.cooldownUntilMs, nowMs());
        state.refreshStatus = cooldownLeft > 0 ? cooldownHint(cooldownLeft) : "";
      } catch {
        // FALLBACK: keep last-good cards if the refresh request itself fails.
        state.refreshStatus = COPY.refreshFailed;
        state.collectorOffline = true;
      } finally {
        state.refreshing = false;
        paint();
      }
    },
    poller,
    pendingCountdown() {
      return countdownId === null ? 0 : 1;
    },
  };
}
