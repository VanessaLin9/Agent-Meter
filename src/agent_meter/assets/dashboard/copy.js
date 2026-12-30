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

export const COPY = Object.freeze({
  title: "Agent Meter",
  enableHelp: "啟用會從本機已登入的 provider 收集資料。",
  save: "儲存",
  saving: "儲存中…",
  refresh: "立即更新",
  refreshing: "更新中…",
  refreshIdle: "目前沒有可立即更新的 Codex 或 Cursor。",
  refreshFailed: "立即更新未能完成。畫面仍保留上次成功資料。",
  refreshForbidden: "無法驗證這次更新。請重新整理頁面後再試。",
  settingsLegend: "要收集的 Provider",
  cursorUnofficial: "非官方資料來源",
  collectorOnline: "Collector 已連線",
  collectorOffline: "Collector 離線",
  healthIdle: "目前沒有啟用任何 provider",
  healthReady: "Collector 就緒",
  healthDegraded: "Collector 狀態異常",
  emptyEnabled: "尚未啟用任何 provider。勾選後按儲存，才會開始收集。",
  collecting: "正在收集 usage，請稍候。",
  snapshotUnavailable: "目前無法取得 usage。這是 service 問題，不是「沒有用量」。",
  settingsUnreadable: "設定無法讀取。畫面不會假裝成全部停用。",
  saveFailed: "設定未能儲存。勾選尚未生效，請再試一次。",
  saveForbidden: "無法驗證這次儲存。請重新整理頁面後再試。",
  saveConflict:
    "設定已在其他分頁或視窗更新。已重新讀取目前已儲存的選擇，請確認勾選後再儲存。",
  saveInvalid: "這次儲存的內容不被接受。勾選尚未生效。",
  bootstrapFailed: "無法完成頁面初始化。請確認 Collector 正在執行。",
  statusOk: "正常",
  statusStale: "資料過期（保留上次成功結果）",
  statusUnavailable: "無法使用",
  statusError: "錯誤",
  waitingReset: "等待更新",
  missing: "—",
  dataTime: "資料時間",
  dataAge: "資料年齡",
  remaining: "剩餘",
  used: "已用",
  limit: "上限",
  reset: "重置",
  lastGoodKept: "顯示上次成功資料",
  offlineKept: "Collector 離線，仍顯示上次成功資料與原本的更新時間。",
  noLastGood: "沒有可顯示的上次成功資料。",
  claudeWaiting:
    "正在等待 Claude Code 狀態列資料。需要先手動設定 Claude Code 的狀態列，步驟見 docs/providers/claude.md。設定完成後，請在已登入的 Claude Code 工作階段觸發一次回應。",
  notInstalled: "找不到這個 provider 的本機安裝。請先安裝後再重新啟用。",
  notAuthenticated: "這個 provider 尚未在本機登入。請先登入後再試。",
  authExpired: "這個 provider 的登入已過期。請重新登入後再試。",
  loginUnusable:
    "這份登入資料目前無法使用。重新登入也不會改變這個格式；Agent Meter 之後會再支援。若之後格式恢復，請重新啟用這個 provider 或重新啟動服務，就會再試一次。",
  notConfigured: "這個 provider 尚未設定完成。請依說明完成設定後再試。",
  timeout: "收集逾時。請稍後再試。",
  network: "網路連線失敗。請檢查網路後稍後再試。",
  upstream: "對方服務暫時無法提供資料。請稍後再試。",
  malformedResponse: "收到的資料無法使用。請稍後再試。",
  cacheError: "本機快取無法使用。請稍後再試，或重新啟動服務。",
  internalError: "收集時發生內部錯誤。請稍後再試。",
  unknownError: "收集失敗。請稍後再試。",
  unknownProvider: "未知 provider",
});

export function providerLabel(providerId) {
  if (Object.prototype.hasOwnProperty.call(PROVIDER_LABELS, providerId)) {
    return PROVIDER_LABELS[providerId];
  }
  return COPY.unknownProvider;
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
  if (category === "not_authenticated") {
    return COPY.notAuthenticated;
  }
  if (category === "auth_expired") {
    return COPY.authExpired;
  }
  if (category === "login_unusable") {
    return COPY.loginUnusable;
  }
  if (category === "not_configured") {
    return COPY.notConfigured;
  }
  if (category === "timeout") {
    return COPY.timeout;
  }
  if (category === "network") {
    return COPY.network;
  }
  if (category === "upstream") {
    return COPY.upstream;
  }
  if (category === "malformed_response") {
    return COPY.malformedResponse;
  }
  if (category === "cache") {
    return COPY.cacheError;
  }
  if (category === "internal") {
    return COPY.internalError;
  }
  if (category) {
    return COPY.unknownError;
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
