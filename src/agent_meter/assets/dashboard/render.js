/**
 * DOM renderer for the local dashboard.
 *
 * Responsibility: paint the view model with textContent and DOM APIs.
 * Non-goals: fetching, settings persistence, or HTML string injection.
 *
 * Inputs: a view model from view.js and a Document. Outputs: updated DOM.
 * SECURITY: dynamic content is written only through textContent and DOM APIs.
 * Status is written as text, not color alone. Meter bars use <meter>.
 * FALLBACK: missing meter fields are omitted; they are not shown as dashes.
 */

import { COPY } from "./copy.js";

let settingsPanelUserToggled = false;

export function markSettingsPanelUserToggled() {
  settingsPanelUserToggled = true;
}

export function resetSettingsPanelState() {
  settingsPanelUserToggled = false;
}

function clear(node) {
  while (node.firstChild) {
    node.removeChild(node.firstChild);
  }
}

function el(document, tag, className) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  return node;
}

function textEl(document, tag, className, text) {
  const node = el(document, tag, className);
  node.textContent = text;
  return node;
}

function renderMeter(document, meter) {
  const wrap = el(document, "div", meter.lowQuota ? "meter is-low" : "meter");
  wrap.appendChild(textEl(document, "h3", "meter-label", meter.label));
  if (meter.showRemaining) {
    wrap.appendChild(textEl(document, "p", "meter-remaining", `剩餘 ${meter.remainingText}`));
  }
  if (meter.lowQuota && meter.lowQuotaText) {
    wrap.appendChild(textEl(document, "p", "meter-low", meter.lowQuotaText));
  }
  if (meter.showMeterBar) {
    const bar = document.createElement("meter");
    bar.min = 0;
    bar.max = 100;
    bar.value = meter.remainingValue;
    bar.setAttribute("aria-label", `剩餘 ${meter.remainingText}`);
    wrap.appendChild(bar);
  }
  if (meter.showUsed) {
    wrap.appendChild(textEl(document, "p", "meter-used", `已用 ${meter.usedText}`));
  }
  if (meter.showLimit) {
    wrap.appendChild(textEl(document, "p", "meter-limit", `上限 ${meter.limitText}`));
  }
  if (meter.showRemainingAmount) {
    wrap.appendChild(textEl(document, "p", "meter-amount", `剩餘量 ${meter.remainingAmountText}`));
  }
  if (meter.showReset) {
    const resetClass = meter.resetPast ? "meter-reset is-waiting" : "meter-reset";
    wrap.appendChild(textEl(document, "p", resetClass, `重置 ${meter.resetText}`));
  }
  return wrap;
}

function renderCard(document, card) {
  const article = el(document, "article", "provider-card");
  article.setAttribute("data-provider", card.providerId);
  article.setAttribute("data-status", card.status);
  if (card.offline) {
    article.setAttribute("data-offline", "true");
  }
  const header = el(document, "header", "card-header");
  header.appendChild(textEl(document, "h2", "card-title", card.title));
  header.appendChild(textEl(document, "p", "card-status", card.statusText));
  article.appendChild(header);
  if (card.unofficial) {
    article.appendChild(textEl(document, "p", "card-unofficial", card.unofficialText));
  }
  if (card.offline) {
    article.appendChild(textEl(document, "p", "card-offline", COPY.cardOffline));
  }
  if (card.lastGoodText) {
    article.appendChild(textEl(document, "p", "card-last-good", card.lastGoodText));
  }
  if (card.hint) {
    article.appendChild(textEl(document, "p", "card-hint", card.hint));
  }
  if (card.errorText) {
    article.appendChild(textEl(document, "p", "card-error", card.errorText));
  }
  if (card.showCollected) {
    article.appendChild(textEl(document, "p", "card-collected", `${COPY.dataTime} ${card.collectedAtText}`));
  }
  if (card.showDataAge) {
    article.appendChild(textEl(document, "p", "card-age", card.dataAgeText));
  }
  if (card.showMeters) {
    for (const meter of card.meters) {
      article.appendChild(renderMeter(document, meter));
    }
  } else if (card.emptyMetersText) {
    article.appendChild(textEl(document, "p", "card-empty", card.emptyMetersText));
  }
  return article;
}

export function renderDashboard(document, view) {
  const collector = document.getElementById("collector-status");
  if (collector) {
    collector.textContent = view.statusText || view.collectorText;
    collector.setAttribute("data-offline", view.collectorOffline ? "true" : "false");
  }
  const health = document.getElementById("health-status");
  if (health) {
    health.textContent = view.healthText;
    health.setAttribute("data-health", view.healthState);
    health.hidden = true;
  }
  const banner = document.getElementById("usage-banner");
  if (banner) {
    banner.textContent = view.banner;
    banner.hidden = view.banner === "";
  }
  const diagnostic = document.getElementById("save-diagnostic");
  if (diagnostic) {
    diagnostic.textContent = view.diagnostic;
    diagnostic.hidden = view.diagnostic === "";
  }
  const save = document.getElementById("save-settings");
  if (save) {
    save.textContent = view.saveLabel;
    save.disabled = view.saveDisabled;
  }
  const refresh = document.getElementById("manual-refresh");
  if (refresh) {
    refresh.textContent = view.refreshLabel;
    refresh.disabled = view.refreshDisabled;
  }
  const refreshStatus = document.getElementById("refresh-status");
  if (refreshStatus) {
    refreshStatus.textContent = view.refreshStatus;
    refreshStatus.hidden = view.refreshStatus === "";
  }
  for (const box of view.checkboxes) {
    const input = document.getElementById(`provider-${box.providerId}`);
    if (input) {
      input.checked = box.checked;
    }
  }
  const cards = document.getElementById("provider-cards");
  if (cards) {
    clear(cards);
    if (view.showEmpty) {
      cards.appendChild(textEl(document, "p", "empty-state", view.emptyText));
    }
    for (const card of view.cards) {
      cards.appendChild(renderCard(document, card));
    }
  }
  const panel = document.getElementById("settings-panel");
  if (panel && !settingsPanelUserToggled) {
    // CONTRACT: polling must not override a user-chosen open/closed state.
    panel.open = Boolean(view.settingsDefaultOpen);
  }
}
