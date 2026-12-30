/**
 * Manual refresh helpers for the local dashboard.
 *
 * Responsibility: decide whether a refresh click is allowed, fingerprint
 * usage so the UI can tell when collection finished, and format cooldown
 * copy. Identical failures may leave the fingerprint unchanged; dashboard.js
 * then uses GET /health collecting. Non-goals: CSRF, provider I/O, or
 * changing automatic retry policy.
 *
 * Inputs: confirmed enablement, usage snapshots, remaining cooldown seconds.
 * Outputs: booleans, fingerprints, and Traditional Chinese status text.
 * Units: retry_after_seconds is whole seconds.
 * Contract: docs/contracts/http-api.md. Claude is never a polled refresh target.
 */

export const POLLED_PROVIDER_IDS = Object.freeze(["codex", "cursor"]);
export const REFRESH_WAIT_TIMEOUT_MS = 25000;
export const REFRESH_POLL_INTERVAL_MS = 500;

export function hasPolledProvider(enabled) {
  if (!Array.isArray(enabled)) {
    return false;
  }
  return enabled.some((providerId) => POLLED_PROVIDER_IDS.includes(providerId));
}

export function polledEnabledProviders(enabled) {
  if (!Array.isArray(enabled)) {
    return [];
  }
  return POLLED_PROVIDER_IDS.filter((providerId) => enabled.includes(providerId));
}

export function cooldownHint(seconds) {
  const remaining = Number.isFinite(seconds) ? Math.max(0, Math.ceil(seconds)) : 0;
  return `還要等 ${remaining} 秒才能再更新`;
}

export function usageFingerprint(snapshot, providerIds) {
  const ids = Array.isArray(providerIds) ? providerIds : [];
  if (!snapshot || typeof snapshot !== "object" || !snapshot.providers) {
    return ids.map((providerId) => `${providerId}:missing`).join("|");
  }
  return ids
    .map((providerId) => {
      const provider = snapshot.providers[providerId];
      if (!provider || typeof provider !== "object") {
        return `${providerId}:missing`;
      }
      const error = provider.error && typeof provider.error === "object" ? provider.error : {};
      const meters = Array.isArray(provider.meters) ? provider.meters : [];
      const meterBits = meters
        .map((meter) => `${meter && meter.id}:${meter && meter.remaining_percentage}`)
        .join(",");
      return [
        providerId,
        provider.status,
        provider.collected_at,
        error.category || "",
        error.code || "",
        meterBits,
      ].join(":");
    })
    .join("|");
}

export function refreshLooksComplete(beforeFingerprint, snapshot, providerIds) {
  return usageFingerprint(snapshot, providerIds) !== beforeFingerprint;
}

export function remainingCooldownSeconds(cooldownUntilMs, nowMs) {
  if (!Number.isFinite(cooldownUntilMs) || !Number.isFinite(nowMs)) {
    return 0;
  }
  const remainingMs = cooldownUntilMs - nowMs;
  if (remainingMs <= 0) {
    return 0;
  }
  return Math.ceil(remainingMs / 1000);
}
