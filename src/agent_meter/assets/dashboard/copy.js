/**
 * Fixed Traditional Chinese UI copy for the local dashboard.
 *
 * Responsibility: user-visible labels and diagnostics that never interpolate
 * raw provider payloads. Non-goals: i18n framework, theme strings, or HTML.
 *
 * Inputs: provider IDs and stable error/status codes. Outputs: plain text.
 * Contract: docs/contracts/usage-api.md and docs/contracts/desktop-service.md.
 * Fallback owner: view.js chooses which copy key to show.
 */

export const PROVIDER_ORDER = Object.freeze(["codex", "cursor", "claude"]);

export const PROVIDER_LABELS = Object.freeze({
  codex: "Codex",
  cursor: "Cursor",
  claude: "Claude Code",
});

export const METER_LABELS = Object.freeze({
  "5 hour": "5 小時",
  Weekly: "每週",
});

export const COPY = Object.freeze({
  title: "Agent Meter",
  enableHelp: "啟用會從本機已登入的 provider 收集資料。",
  save: "儲存",
  saving: "儲存中…",
  settingsLegend: "選擇要顯示的服務",
  settingsSummary: "設定",
  refresh: "立即更新",
  refreshing: "更新中…",
  refreshIdle: "目前沒有可立即更新的 Codex 或 Cursor。",
  refreshFailed: "立即更新未能完成。畫面仍保留上次成功資料。",
  refreshForbidden: "無法驗證這次更新。請重新整理頁面後再試。",
  cursorUnofficial: "非官方資料來源",
  collectorOnline: "已連上本機服務",
  collectorOffline: "無法連上本機服務",
  healthIdle: "尚未開始收集",
  healthReady: "背景收集正常",
  healthDegraded: "背景收集異常",
  statusLoading: "正在讀取狀態",
  emptyEnabled: "尚未選擇任何服務。勾選後按儲存，才會開始收集。",
  collecting: "正在收集用量，請稍候。",
  snapshotUnavailable: "目前無法取得用量。這是本機服務的問題，不是「沒有用量」。",
  settingsUnreadable: "設定無法讀取。畫面不會假裝成全部停用。",
  saveFailed: "設定未能儲存。勾選尚未生效，請再試一次。",
  saveForbidden: "無法驗證這次儲存。請重新整理頁面後再試。",
  saveConflict:
    "設定已在其他分頁或視窗更新。已重新讀取目前已儲存的選擇，請確認勾選後再儲存。",
  saveInvalid: "這次儲存的內容不被接受。勾選尚未生效。",
  bootstrapFailed: "無法完成頁面初始化。請確認本機服務正在執行。",
  statusOk: "正常",
  statusStale: "資料過期（保留上次成功結果）",
  statusUnavailable: "無法使用",
  statusError: "錯誤",
  waitingReset: "等待更新",
  missing: "—",
  dataTime: "更新於",
  dataAge: "更新時間",
  remaining: "剩餘",
  used: "已用",
  limit: "上限",
  remainingAmount: "剩餘量",
  reset: "重置",
  lowQuota: "額度偏低",
  lastGoodKept: "顯示上次成功資料",
  offlineKept: "本機服務離線，仍顯示上次成功資料與原本的更新時間。",
  cardOffline: "本機服務離線",
  noLastGood: "沒有可顯示的上次成功資料。",
  claudeWaiting: "正在等待 Claude Code 狀態列資料。請在已登入的 Claude Code 工作階段觸發一次回應。",
  notInstalled: "找不到這個 provider 的本機安裝。",
  notAuthenticated: "這個 provider 尚未在本機登入。",
  notConfigured: "這個 provider 尚未設定完成。",
  unknownProvider: "未知 provider",
});

export function providerLabel(providerId) {
  if (Object.prototype.hasOwnProperty.call(PROVIDER_LABELS, providerId)) {
    return PROVIDER_LABELS[providerId];
  }
  return COPY.unknownProvider;
}

export function displayMeterLabel(label) {
  if (typeof label !== "string" || label === "") {
    return COPY.missing;
  }
  if (Object.prototype.hasOwnProperty.call(METER_LABELS, label)) {
    return METER_LABELS[label];
  }
  return label;
}

export function providerHint(providerId, snapshot) {
  if (!snapshot || typeof snapshot !== "object") {
    return "";
  }
  const error = snapshot.error;
  const code = error && typeof error.code === "string" ? error.code : "";
  const category = error && typeof error.category === "string" ? error.category : "";
  if (providerId === "claude" && (code === "waiting_statusline" || category === "not_configured")) {
    return COPY.claudeWaiting;
  }
  if (category === "not_installed") {
    return COPY.notInstalled;
  }
  if (category === "not_authenticated" || category === "auth_expired") {
    return COPY.notAuthenticated;
  }
  if (category === "not_configured") {
    return COPY.notConfigured;
  }
  return "";
}

export function statusLabel(status) {
  if (status === "ok") {
    return COPY.statusOk;
  }
  if (status === "stale") {
    return COPY.statusStale;
  }
  if (status === "unavailable") {
    return COPY.statusUnavailable;
  }
  if (status === "error") {
    return COPY.statusError;
  }
  return COPY.missing;
}

export function saveDiagnostic(code) {
  if (code === "revision_conflict") {
    return COPY.saveConflict;
  }
  if (code === "forbidden") {
    return COPY.saveForbidden;
  }
  if (code === "invalid_request") {
    return COPY.saveInvalid;
  }
  if (code === "config_error") {
    return COPY.settingsUnreadable;
  }
  return COPY.saveFailed;
}
