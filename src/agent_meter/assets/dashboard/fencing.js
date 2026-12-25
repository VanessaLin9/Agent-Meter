/**
 * Sequence and settings-revision fencing for dashboard HTTP results.
 *
 * Responsibility: drop late GET /usage or GET /settings responses so a
 * disabled provider cannot reappear and a stale poll cannot undo a save.
 * Non-goals: server-side collection generation fencing.
 *
 * Inputs: monotonically increasing request tokens and confirmed revision.
 * Outputs: whether a response may update UI state.
 * Contract: docs/contracts/desktop-service.md enablement races.
 * Fallback owner: dashboard.js ignores rejected responses.
 */

export function createSequenceFence() {
  let current = 0;
  return {
    next() {
      current += 1;
      return current;
    },
    isCurrent(token) {
      return token === current;
    },
    current() {
      return current;
    },
    invalidate() {
      current += 1;
      return current;
    },
  };
}

export function usageResponseApplies({
  requestSeq,
  latestSeq,
  requestRevision,
  confirmedRevision,
}) {
  // CONTRACT: a usage response is valid only for the revision it was issued under.
  if (requestSeq !== latestSeq) {
    return false;
  }
  if (requestRevision !== confirmedRevision) {
    return false;
  }
  return true;
}

export function settingsResponseApplies({
  requestSeq,
  latestSeq,
  requestEpoch,
  currentEpoch,
  incomingRevision,
  confirmedRevision,
}) {
  if (requestSeq !== latestSeq) {
    return false;
  }
  if (requestEpoch !== currentEpoch) {
    return false;
  }
  if (
    typeof incomingRevision === "number" &&
    typeof confirmedRevision === "number" &&
    incomingRevision < confirmedRevision
  ) {
    return false;
  }
  return true;
}

export function projectEnabledProviders(snapshot, enabledProviders) {
  if (!snapshot || typeof snapshot !== "object" || !snapshot.providers) {
    return null;
  }
  const enabled = Array.isArray(enabledProviders) ? enabledProviders : [];
  const providers = {};
  for (const providerId of enabled) {
    if (Object.prototype.hasOwnProperty.call(snapshot.providers, providerId)) {
      providers[providerId] = snapshot.providers[providerId];
    }
  }
  return {
    schema_version: snapshot.schema_version,
    generated_at: snapshot.generated_at,
    status: snapshot.status,
    providers,
  };
}

export function sameProviderList(left, right) {
  const a = Array.isArray(left) ? left : [];
  const b = Array.isArray(right) ? right : [];
  if (a.length !== b.length) {
    return false;
  }
  const setB = new Set(b);
  return a.every((item) => setB.has(item));
}
