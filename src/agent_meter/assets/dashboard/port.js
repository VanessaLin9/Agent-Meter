/**
 * Parse the advanced-settings listen port draft.
 *
 * Responsibility: accept an empty field as unset, or an integer TCP port
 * in 1–65535. Non-goals: reading AGENT_METER_PORT, persisting settings, or
 * changing the bind host.
 *
 * Inputs: the raw input string. Outputs: { ok, value } where value is an
 * integer port or null when the field is cleared. Units: TCP port number.
 * Contract: docs/contracts/settings.md. Empty means fall back to default
 * 8797 on the next start unless AGENT_METER_PORT is set.
 */

export const DEFAULT_HTTP_PORT = 8797;

export function parseHttpPortDraft(raw) {
  if (typeof raw !== "string") {
    return { ok: false, value: null };
  }
  const trimmed = raw.trim();
  if (trimmed === "") {
    return { ok: true, value: null };
  }
  if (!/^[0-9]+$/.test(trimmed)) {
    return { ok: false, value: null };
  }
  const value = Number(trimmed);
  if (!Number.isInteger(value) || value < 1 || value > 65535) {
    return { ok: false, value: null };
  }
  return { ok: true, value };
}

export function confirmedHttpPort(document) {
  if (document && typeof document.http_port === "number" && Number.isInteger(document.http_port)) {
    return document.http_port;
  }
  return null;
}

export function httpPortDraftFromConfirmed(port) {
  return typeof port === "number" ? String(port) : "";
}

export function effectiveListenPort(httpPort) {
  return typeof httpPort === "number" ? httpPort : DEFAULT_HTTP_PORT;
}
