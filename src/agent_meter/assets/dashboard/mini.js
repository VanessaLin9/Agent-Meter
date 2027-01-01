/**
 * Mini card for small windows: view model and DOM renderer.
 *
 * Responsibility: reduce the dashboard view model to one short row per
 * provider, with the tightest quota first. Which lines are visible at a given
 * window size is decided by CSS only (assets/mini.css).
 * Non-goals: fetching, settings persistence, or re-judging quota rules.
 *
 * Inputs: cards and flags already built by view.js. Outputs: plain display
 * data, then DOM nodes inside #mini-cards, #mini-notice, and #mini-updated.
 * Contract: docs/contracts/macos-app.md.
 * SECURITY: dynamic content is written only through textContent and DOM APIs.
 * FALLBACK: a provider without a percentage shows a dash, never 0%.
 */

import { COPY, miniProviderLabel } from "./copy.js";
import { formatDataAge, isPresentNumber } from "./format.js";

function tightestFirst(meters) {
  let tightest = null;
  for (const meter of meters) {
    if (meter.showMeterBar && (tightest === null || meter.remainingValue < tightest.remainingValue)) {
      tightest = meter;
    }
  }
  return tightest === null
    ? [...meters]
    : [tightest, ...meters.filter((meter) => meter !== tightest)];
}

function miniMeter(meter, isMain, staleText) {
  let valueText = "";
  if (meter.showMeterBar) {
    // The main percentage is already the row headline.
    valueText = isMain ? "" : meter.remainingText;
  } else if (meter.showUsed) {
    valueText = `${COPY.used} ${meter.usedText}`;
  }
  const showReset = isMain && staleText !== "" ? false : meter.shortResetText !== "";
  return {
    label: meter.label,
    valueText,
    remainingValue: meter.remainingValue,
    remainingText: meter.remainingText,
    showBar: meter.showMeterBar,
    low: meter.lowQuota,
    sideText: showReset ? meter.shortResetText : isMain ? staleText : "",
    sideZone: showReset ? meter.shortResetZone : "",
  };
}

function miniRow(card, nowSeconds) {
  const ordered = tightestFirst(card.meters);
  const main = ordered[0] ?? null;
  const outdated = card.offline || card.status === "stale";
  const age = formatDataAge(card.collectedAt, nowSeconds);
  const staleText = card.status === "stale" && age !== COPY.missing ? age : "";
  return {
    providerId: card.providerId,
    title: miniProviderLabel(card.providerId),
    accountText: card.accountText,
    headline: main && main.showMeterBar ? main.remainingText : COPY.missing,
    low: Boolean(main && main.lowQuota),
    outdated,
    statusText: main ? "" : card.shortHint,
    hint: main ? "" : card.hint,
    meters: ordered.map((meter) => miniMeter(meter, meter === main, staleText)),
  };
}

function collectedTimes(cards) {
  return cards.map((card) => card.collectedAt).filter(isPresentNumber);
}

function miniNotice({ state, cards, setupRequired }) {
  if (state.collectorOffline) {
    const times = collectedTimes(cards.filter((card) => card.meters.length > 0));
    if (times.length === 0) {
      return COPY.collectorOffline;
    }
    // CONTRACT: several providers share one line, so show the oldest data age.
    return `${COPY.miniOffline}，${formatDataAge(Math.min(...times), state.nowSeconds)}`;
  }
  if (state.settingsError === "config_error") {
    return COPY.miniSettingsUnreadable;
  }
  if (!state.confirmed) {
    return COPY.statusLoading;
  }
  if (setupRequired) {
    return COPY.miniSetup;
  }
  if (state.usageCode === "snapshot_not_ready") {
    return COPY.miniCollecting;
  }
  if (state.usageCode === "snapshot_unavailable") {
    return COPY.miniUnavailable;
  }
  return "";
}

export function buildMiniView({ state, cards }) {
  const confirmed = state.confirmed;
  const enabled =
    confirmed && Array.isArray(confirmed.enabled_providers) ? confirmed.enabled_providers : [];
  // CONTRACT: settings must stay reachable at every size until one provider is on.
  const setupRequired =
    !state.collectorOffline &&
    (Boolean(state.settingsError) || (Boolean(confirmed) && enabled.length === 0));
  // Rows would only say "no data" while the whole snapshot is missing.
  const hasSnapshot = Boolean(state.collectorOffline ? state.lastGoodSnapshot : state.snapshot);
  const rows = hasSnapshot && !setupRequired ? cards.map((card) => miniRow(card, state.nowSeconds)) : [];
  const times = collectedTimes(cards);
  return {
    rows,
    notice: miniNotice({ state, cards, setupRequired }),
    setupRequired,
    updatedText:
      state.collectorOffline || times.length === 0
        ? ""
        : formatDataAge(Math.max(...times), state.nowSeconds),
  };
}

function textNode(document, tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

function renderMeter(document, meter, isMain) {
  const wrap = document.createElement("div");
  wrap.className = `${isMain ? "mini-meter" : "mini-meter mini-more"}${meter.low ? " is-low" : ""}`;
  if (meter.showBar) {
    const bar = document.createElement("meter");
    bar.min = 0;
    bar.max = 100;
    bar.value = meter.remainingValue;
    bar.setAttribute("aria-label", `${meter.label} ${COPY.remaining} ${meter.remainingText}`);
    wrap.appendChild(bar);
  }
  const line = document.createElement("p");
  line.className = "mini-line";
  const label = meter.valueText === "" ? meter.label : `${meter.label} ${meter.valueText}`;
  line.appendChild(textNode(document, "span", "mini-label", label));
  if (meter.sideText !== "") {
    const side = textNode(document, "span", "mini-side", "");
    side.appendChild(textNode(document, "span", "", meter.sideText));
    if (meter.sideZone !== "") {
      side.appendChild(textNode(document, "span", "mini-zone", meter.sideZone));
    }
    line.appendChild(side);
  }
  wrap.appendChild(line);
  return wrap;
}

function renderRow(document, row) {
  const section = document.createElement("section");
  section.className = `mini-row${row.low ? " is-low" : ""}${row.outdated ? " is-old" : ""}`;
  section.setAttribute("data-provider", row.providerId);
  const head = document.createElement("div");
  head.className = "mini-head";
  const title = textNode(document, "h2", "mini-title", "");
  if (row.low) {
    // CONTRACT: low quota is never color alone; the mark carries a text label.
    const mark = textNode(document, "span", "mini-warn", "!");
    mark.setAttribute("role", "img");
    mark.setAttribute("aria-label", COPY.lowQuota);
    title.appendChild(mark);
  }
  title.appendChild(textNode(document, "span", "", row.title));
  head.appendChild(title);
  head.appendChild(textNode(document, "strong", "mini-value", row.headline));
  section.appendChild(head);
  if (row.accountText) {
    section.appendChild(textNode(document, "p", "mini-account", row.accountText));
  }
  row.meters.forEach((meter, index) => {
    section.appendChild(renderMeter(document, meter, index === 0));
  });
  if (row.statusText) {
    section.appendChild(textNode(document, "p", "mini-status", row.statusText));
  }
  if (row.hint) {
    section.appendChild(textNode(document, "p", "mini-hint", row.hint));
  }
  return section;
}

function paintText(document, id, text) {
  const node = document.getElementById(id);
  if (node) {
    node.textContent = text;
    node.hidden = text === "";
  }
}

export function renderMini(document, mini) {
  const list = document.getElementById("mini-cards");
  if (list) {
    list.replaceChildren(...mini.rows.map((row) => renderRow(document, row)));
    list.hidden = mini.rows.length === 0;
  }
  paintText(document, "mini-notice", mini.notice);
  paintText(document, "mini-updated", mini.updatedText);
  const panel = document.getElementById("settings-panel");
  if (panel) {
    panel.setAttribute("data-required", mini.setupRequired ? "true" : "false");
  }
}
