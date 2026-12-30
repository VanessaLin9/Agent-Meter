/**
 * Account label formatting for the local dashboard.
 *
 * Responsibility: turn a GET /accounts entry into a single display line.
 * Non-goals: fetching, DOM writes, settings persistence, or login.
 *
 * Inputs: one accounts-map entry. Outputs: plain text, or empty when the
 * label is missing. Contract: GET /accounts.
 * SECURITY: callers must keep labels in page memory only.
 */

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
