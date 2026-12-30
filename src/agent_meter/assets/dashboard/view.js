/**
 * Pure view-model builder for the local dashboard.
 *
 * Responsibility: convert dashboard state into plain-text display data.
 * Non-goals: DOM writes, network, or interpreting provider raw fields.
 *
 * Inputs: confirmed settings, usage snapshot or 503 code, health, clock.
 * Units: collected_at / reset_at / now are UTC Unix seconds. Display uses
 * state.timeZone when tests inject one; otherwise the runtime local zone.
 * Contract: docs/contracts/usage-api.md. Unknown meters render generically.
 * Fallback owner: dashboard.js supplies last-good snapshots when offline.
 */

import {
  COPY,
  PROVIDER_ORDER,
  displayMeterLabel,
  providerHint,
  providerLabel,
  statusLabel,
} from "./copy.js";
import {
  formatCollectedAt,
  formatDataAge,
  formatOptionalNumber,
  formatPercentage,
  formatResetDisplay,
  formatUnitValue,
  isLowRemaining,
  isPresentNumber,
} from "./format.js";
import { projectEnabledProviders } from "./fencing.js";
import {
  cooldownHint,
  hasPolledProvider,
  remainingCooldownSeconds,
} from "./manual-refresh.js";

function meterView(meter, nowSeconds, timeZone) {
  const rawLabel = meter && typeof meter.label === "string" ? meter.label : COPY.missing;
  const kind = meter && typeof meter.kind === "string" ? meter.kind : COPY.missing;
  const unit = meter && typeof meter.unit === "string" ? meter.unit : "";
  const remainingPercentage = meter ? meter.remaining_percentage : undefined;
  const used = meter ? meter.used : undefined;
  const limit = meter ? meter.limit : undefined;
  const remaining = meter ? meter.remaining : undefined;
  const currency = meter && typeof meter.currency_code === "string" ? meter.currency_code : "";
  const resetAt = meter ? meter.reset_at : undefined;
  const showMeterBar = isPresentNumber(remainingPercentage);
  const showRemaining = showMeterBar;
  const lowQuota = isLowRemaining(remainingPercentage);
  const resetText = formatResetDisplay(resetAt, nowSeconds, timeZone);
  return {
    id: meter && typeof meter.id === "string" ? meter.id : "",
    label: displayMeterLabel(rawLabel),
    kind,
    remainingText: formatPercentage(remainingPercentage),
    remainingValue: showMeterBar ? remainingPercentage : null,
    showMeterBar,
    showRemaining,
    usedText: formatUnitValue(used, unit === "percent" ? "" : unit, currency),
    limitText: formatOptionalNumber(limit),
    remainingAmountText: formatOptionalNumber(remaining),
    showUsed: isPresentNumber(used),
    showLimit: isPresentNumber(limit),
    showRemainingAmount: isPresentNumber(remaining),
    resetText,
    showReset: resetText !== COPY.missing,
    resetPast: isPresentNumber(resetAt) && isPresentNumber(nowSeconds) && resetAt <= nowSeconds,
    lowQuota,
    lowQuotaText: lowQuota ? COPY.lowQuota : "",
  };
}

function providerCard(providerId, snapshot, nowSeconds, timeZone, { offline, lastGood }) {
  const status = snapshot && typeof snapshot.status === "string" ? snapshot.status : "error";
  const meters = snapshot && Array.isArray(snapshot.meters) ? snapshot.meters : [];
  const collectedAt = snapshot ? snapshot.collected_at : null;
  const errorMessage =
    snapshot && snapshot.error && typeof snapshot.error.message === "string"
      ? snapshot.error.message
      : "";
  const hint = providerHint(providerId, snapshot);
  const showMeters = (status === "ok" || status === "stale") && meters.length > 0;
  const collectedAtText = formatCollectedAt(collectedAt, timeZone);
  const dataAgeText = formatDataAge(collectedAt, nowSeconds);
  return {
    providerId,
    title: providerLabel(providerId),
    unofficial: providerId === "cursor",
    unofficialText: providerId === "cursor" ? COPY.cursorUnofficial : "",
    status,
    statusText: statusLabel(status),
    hint,
    errorText: errorMessage,
    collectedAtText,
    dataAgeText,
    showCollected: collectedAtText !== COPY.missing,
    showDataAge: dataAgeText !== COPY.missing,
    meters: showMeters ? meters.map((meter) => meterView(meter, nowSeconds, timeZone)) : [],
    showMeters,
    emptyMetersText: showMeters ? "" : COPY.noLastGood,
    offline,
    lastGood,
    lastGoodText: lastGood ? COPY.lastGoodKept : "",
  };
}

function usageBanner(state) {
  if (state.collectorOffline) {
    if (state.lastGoodSnapshot) {
      return COPY.offlineKept;
    }
    return COPY.collectorOffline;
  }
  if (state.usageCode === "no_enabled_providers") {
    return COPY.emptyEnabled;
  }
  if (state.usageCode === "snapshot_not_ready") {
    return COPY.collecting;
  }
  if (state.usageCode === "snapshot_unavailable") {
    return COPY.snapshotUnavailable;
  }
  if (state.settingsError === "config_error") {
    return COPY.settingsUnreadable;
  }
  return "";
}

function combinedStatusText(state) {
  if (state.collectorOffline) {
    return COPY.collectorOffline;
  }
  if (state.health && state.health.state === "degraded") {
    return COPY.healthDegraded;
  }
  if (state.health && state.health.state === "idle") {
    return COPY.healthIdle;
  }
  if (state.health && state.health.state === "ready") {
    return COPY.healthReady;
  }
  return COPY.statusLoading;
}

export function buildViewModel(state) {
  const nowSeconds = state.nowSeconds;
  const timeZone = state.timeZone;
  const nowMs = Number.isFinite(nowSeconds) ? nowSeconds * 1000 : 0;
  const cooldownLeft = remainingCooldownSeconds(state.cooldownUntilMs, nowMs);
  const confirmed = state.confirmed;
  const enabled = confirmed && Array.isArray(confirmed.enabled_providers) ? confirmed.enabled_providers : [];
  const draft = Array.isArray(state.draft) ? state.draft : [];
  const sourceSnapshot = state.collectorOffline ? state.lastGoodSnapshot : state.snapshot;
  const projected = projectEnabledProviders(sourceSnapshot, enabled);
  const cards = [];
  // CONTRACT: only confirmed enabled providers get cards.
  for (const providerId of PROVIDER_ORDER) {
    if (!enabled.includes(providerId)) {
      continue;
    }
    const snapshot =
      projected && projected.providers && projected.providers[providerId]
        ? projected.providers[providerId]
        : null;
    cards.push(
      providerCard(providerId, snapshot, nowSeconds, timeZone, {
        offline: Boolean(state.collectorOffline),
        lastGood: Boolean(state.collectorOffline && snapshot),
      }),
    );
  }
  for (const providerId of enabled) {
    if (PROVIDER_ORDER.includes(providerId)) {
      continue;
    }
    const snapshot =
      projected && projected.providers && projected.providers[providerId]
        ? projected.providers[providerId]
        : null;
    cards.push(
      providerCard(providerId, snapshot, nowSeconds, timeZone, {
        offline: Boolean(state.collectorOffline),
        lastGood: Boolean(state.collectorOffline && snapshot),
      }),
    );
  }

  let healthText = COPY.missing;
  if (state.health && state.health.state === "idle") {
    healthText = COPY.healthIdle;
  } else if (state.health && state.health.state === "ready") {
    healthText = COPY.healthReady;
  } else if (state.health && state.health.state === "degraded") {
    healthText = COPY.healthDegraded;
  }

  const checkboxes = PROVIDER_ORDER.map((providerId) => ({
    providerId,
    label: providerLabel(providerId),
    unofficial: providerId === "cursor",
    unofficialText: providerId === "cursor" ? COPY.cursorUnofficial : "",
    checked: draft.includes(providerId),
  }));

  const statusText = combinedStatusText(state);
  return {
    title: COPY.title,
    enableHelp: COPY.enableHelp,
    settingsLegend: COPY.settingsLegend,
    saveLabel: state.saving ? COPY.saving : COPY.save,
    saveDisabled: Boolean(state.saving) || !confirmed,
    refreshLabel: state.refreshing ? COPY.refreshing : COPY.refresh,
    refreshDisabled:
      Boolean(state.refreshing) ||
      Boolean(state.saving) ||
      Boolean(state.collectorOffline) ||
      !confirmed ||
      !hasPolledProvider(enabled) ||
      cooldownLeft > 0,
    refreshStatus:
      typeof state.refreshStatus === "string" && state.refreshStatus !== ""
        ? state.refreshStatus
        : cooldownLeft > 0
          ? cooldownHint(cooldownLeft)
          : "",
    collectorText: statusText,
    statusText,
    collectorOffline: Boolean(state.collectorOffline),
    healthText,
    healthState: state.health && state.health.state ? state.health.state : "",
    banner: usageBanner(state),
    diagnostic: typeof state.diagnostic === "string" ? state.diagnostic : "",
    checkboxes,
    cards,
    showEmpty: enabled.length === 0,
    emptyText: COPY.emptyEnabled,
    // CONTRACT: first use (no enabled provider) keeps settings open; later visits collapse.
    settingsDefaultOpen: !confirmed || enabled.length === 0 || Boolean(state.settingsError),
  };
}
