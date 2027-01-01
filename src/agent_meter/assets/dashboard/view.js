/**
 * Pure view-model builder for the local dashboard.
 *
 * Responsibility: convert dashboard state into display data for render.js.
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
  providerShortHint,
  statusLabel,
} from "./copy.js";
import { formatAccountText } from "./account.js";
import {
  formatPercentage,
  formatResetDate,
  formatResetDisplay,
  formatShortReset,
  formatShortResetDate,
  formatUnitValue,
  formatUpdatedLine,
  isLowRemaining,
  isPresentNumber,
} from "./format.js";
import { projectEnabledProviders } from "./fencing.js";
import { buildMiniView } from "./mini.js";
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
  const resetDate = meter && typeof meter.reset_date === "string" ? meter.reset_date : "";
  const showMeterBar = isPresentNumber(remainingPercentage);
  const lowQuota = isLowRemaining(remainingPercentage);
  // CONTRACT: reset_date is a UTC calendar day with no clock time. Do not
  // invent a local timestamp or countdown for Cursor CLI resets.
  // View owns the full reset line; render only paints resetText.
  const resetDateText = resetDate === "" ? COPY.missing : formatResetDate(resetDate);
  let resetText = COPY.missing;
  let resetPast = false;
  if (resetDateText !== COPY.missing) {
    resetText = resetDateText;
  } else {
    const resetDisplay = formatResetDisplay(resetAt, nowSeconds, timeZone);
    if (resetDisplay !== COPY.missing) {
      resetText = `重置 ${resetDisplay}`;
    }
    resetPast =
      isPresentNumber(resetAt) && isPresentNumber(nowSeconds) && resetAt <= nowSeconds;
  }
  const shortResetDate = formatShortResetDate(resetDate);
  const amountUnit = unit === "percent" ? "" : unit;
  return {
    id: meter && typeof meter.id === "string" ? meter.id : "",
    label: displayMeterLabel(rawLabel),
    kind,
    remainingText: formatPercentage(remainingPercentage),
    remainingValue: showMeterBar ? remainingPercentage : null,
    showMeterBar,
    usedText: formatUnitValue(used, amountUnit, currency),
    limitText: formatUnitValue(limit, amountUnit, currency),
    remainingAmountText: formatUnitValue(remaining, amountUnit, currency),
    showUsed: isPresentNumber(used),
    showLimit: isPresentNumber(limit),
    showRemainingAmount: isPresentNumber(remaining),
    resetText,
    showReset: resetText !== COPY.missing,
    resetPast,
    shortResetText: shortResetDate || formatShortReset(resetAt, nowSeconds),
    // The mini card hides this zone mark when there is no room for it.
    shortResetZone: shortResetDate === "" ? "" : " UTC",
    // CONTRACT: render paints these display decisions; it does not re-judge quota or reset state.
    resetClass: resetPast ? "meter-reset is-waiting" : "meter-reset",
    lowQuota,
    lowQuotaText: lowQuota ? COPY.lowQuota : "",
    wrapClass: lowQuota ? "meter is-low" : "meter",
  };
}

function providerCard(providerId, snapshot, nowSeconds, timeZone, { offline, lastGood, accountText }) {
  const status = snapshot && typeof snapshot.status === "string" ? snapshot.status : "error";
  const meters = snapshot && Array.isArray(snapshot.meters) ? snapshot.meters : [];
  const collectedAt = snapshot ? snapshot.collected_at : null;
  // CONTRACT: cards show category copy from copy.js. Backend English
  // error.message stays in the snapshot for machines and is not painted.
  const hint = providerHint(providerId, snapshot);
  const showMeters = (status === "ok" || status === "stale") && meters.length > 0;
  const updatedText = formatUpdatedLine(collectedAt, nowSeconds, timeZone);
  return {
    providerId,
    title: providerLabel(providerId),
    unofficial: providerId === "cursor",
    unofficialText: providerId === "cursor" ? COPY.cursorUnofficial : "",
    status,
    statusText: statusLabel(status),
    hint,
    shortHint: providerShortHint(providerId, snapshot),
    collectedAt,
    accountText: typeof accountText === "string" ? accountText : "",
    updatedText,
    showUpdated: updatedText !== COPY.missing,
    meters: showMeters ? meters.map((meter) => meterView(meter, nowSeconds, timeZone)) : [],
    showMeters,
    emptyMetersText: showMeters ? "" : COPY.noLastGood,
    offline,
    lastGood,
    lastGoodText: lastGood ? COPY.lastGoodKept : "",
  };
}

function accountTextFor(state, providerId) {
  if (state.hideAccounts) {
    return "";
  }
  const accounts = state.accounts && typeof state.accounts === "object" ? state.accounts : {};
  return formatAccountText(accounts[providerId]);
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

const HEALTH_STATUS_TEXT = Object.freeze({
  idle: COPY.healthIdle,
  ready: COPY.healthReady,
  degraded: COPY.healthDegraded,
});

function healthStatusText(stateName) {
  if (
    typeof stateName === "string" &&
    Object.prototype.hasOwnProperty.call(HEALTH_STATUS_TEXT, stateName)
  ) {
    return HEALTH_STATUS_TEXT[stateName];
  }
  return "";
}

function combinedStatusText(state) {
  if (state.collectorOffline) {
    return COPY.collectorOffline;
  }
  return healthStatusText(state.health && state.health.state) || COPY.statusLoading;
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
        accountText: accountTextFor(state, providerId),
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
        accountText: accountTextFor(state, providerId),
      }),
    );
  }

  const healthState = state.health && state.health.state ? state.health.state : "";

  const checkboxes = PROVIDER_ORDER.map((providerId) => ({
    providerId,
    label: providerLabel(providerId),
    unofficial: providerId === "cursor",
    unofficialText: providerId === "cursor" ? COPY.cursorUnofficial : "",
    checked: draft.includes(providerId),
  }));

  const statusText = combinedStatusText(state);
  const banner = usageBanner(state);
  const settingsDefaultOpen = !confirmed || enabled.length === 0 || Boolean(state.settingsError);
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
    statusText,
    collectorOffline: Boolean(state.collectorOffline),
    healthState,
    banner,
    diagnostic: typeof state.diagnostic === "string" ? state.diagnostic : "",
    checkboxes,
    cards,
    showEmpty: enabled.length === 0 && banner !== COPY.emptyEnabled,
    emptyText: COPY.emptyEnabled,
    // CONTRACT: first use (no enabled provider) keeps settings open; later visits collapse.
    settingsDefaultOpen,
    settingsOpen:
      typeof state.settingsOpen === "boolean" ? state.settingsOpen : settingsDefaultOpen,
    mini: buildMiniView({ state, cards }),
    httpPortDraft: typeof state.httpPortDraft === "string" ? state.httpPortDraft : "",
  };
}
