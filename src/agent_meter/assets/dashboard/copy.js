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

// Short names for the mini card, where a row is about 180 px wide.
const MINI_PROVIDER_LABELS = new Map([["claude", "Claude"]]);

export const METER_LABELS = Object.freeze({
  "5 hour": "5 小時",
  Weekly: "每週",
});

export const COPY = Object.freeze({
  title: "Agent Meter",
  enableHelp: "啟用後會從本機已登入的服務收集資料。",
  save: "儲存",
  saving: "儲存中…",
  settingsLegend: "選擇要顯示的服務",
  refresh: "立即更新",
  refreshing: "更新中…",
  refreshIdle: "目前沒有可立即更新的服務。",
  refreshFailed: "立即更新未能完成。畫面仍保留上次成功資料。",
  refreshForbidden: "無法驗證這次更新。請重新整理頁面後再試。",
  cursorUnofficial: "非官方資料來源",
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
  portInvalid: "埠號必須是 1 到 65535 的整數。留空則回到預設 8797。",
  portRestartRequired: "埠號已儲存。請重新啟動服務後才會生效。",
  advancedSettings: "進階設定",
  bindHostFixed: "監聽位址固定為 127.0.0.1，無法修改。",
  portHelp: "留空則使用預設埠 8797。若已設定 AGENT_METER_PORT，仍以環境變數為準。",
  bootstrapFailed: "無法完成頁面初始化。請確認本機服務正在執行。",
  statusOk: "正常",
  statusStale: "資料過期（保留上次成功結果）",
  statusUnavailable: "無法使用",
  statusError: "錯誤",
  waitingReset: "等待更新",
  missing: "—",
  updatedJustNow: "剛剛更新",
  updatedMinutesAgo: "分鐘前更新",
  updatedHoursAgo: "小時前更新",
  updatedDaysAgo: "天前更新",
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
  claudeNotInstalled:
    "找不到 Claude Code。請先安裝 Claude 桌面版或 Claude Code，再按「立即更新」。",
  claudeNotAuthenticated:
    "Claude Code 尚未登入。桌面版的登入不會共用，需要另外登入一次，步驟見 docs/providers/claude.md。",
  claudeNoPlan: "目前的 Claude Code 登入讀不到訂閱方案額度。請改用 Claude 訂閱帳號登入。",
  claudeUpstream:
    "Claude Code 這次沒有回傳額度。請稍後再試；若一直如此，請重新登入 Claude Code。",
  notInstalled: "找不到本機安裝。請先安裝後再重新啟用。",
  notAuthenticated: "尚未在本機登入。請先登入後再試。",
  authExpired: "登入已過期。請重新登入後再試。",
  loginUnusable:
    "這份登入資料目前無法使用。若之後恢復，可按「立即更新」、重新啟用，或重新啟動服務再試一次。",
  notConfigured: "尚未設定完成。請依說明完成設定後再試。",
  timeout: "收集逾時。請稍後再試。",
  network: "網路連線失敗。請檢查網路後稍後再試。",
  upstream: "對方服務暫時無法提供資料。請稍後再試。",
  malformedResponse: "收到的資料無法使用。請稍後再試。",
  cacheError: "本機快取無法使用。請稍後再試，或重新啟動服務。",
  internalError: "收集時發生內部錯誤。請稍後再試。",
  unknownError: "收集失敗。請稍後再試。",
  unknownProvider: "未知服務",
  miniOffline: "離線",
  miniSetup: "勾選要顯示的服務，再按儲存。",
  miniSettingsUnreadable: "設定無法讀取",
  miniCollecting: "正在收集用量",
  miniUnavailable: "目前無法取得用量",
  miniNoData: "尚無資料",
  miniClaudeNoPlan: "讀不到方案額度",
  miniClaudeUpstream: "沒有回傳額度",
});

// CONTRACT: Map lookup ignores prototype keys such as toString / __proto__.
const HINT_BY_CATEGORY = new Map([
  ["not_configured", COPY.notConfigured],
  ["not_installed", COPY.notInstalled],
  ["not_authenticated", COPY.notAuthenticated],
  ["auth_expired", COPY.authExpired],
  ["login_unusable", COPY.loginUnusable],
  ["timeout", COPY.timeout],
  ["network", COPY.network],
  ["upstream", COPY.upstream],
  ["malformed_response", COPY.malformedResponse],
  ["cache", COPY.cacheError],
  ["internal", COPY.internalError],
]);

// CONTRACT: same categories as HINT_BY_CATEGORY, short enough for one mini row.
const SHORT_HINT_BY_CATEGORY = new Map([
  ["not_configured", "尚未設定"],
  ["not_installed", "找不到安裝"],
  ["not_authenticated", "尚未登入"],
  ["auth_expired", "登入已過期"],
  ["login_unusable", "登入無法使用"],
  ["timeout", "收集逾時"],
  ["network", "網路連線失敗"],
  ["upstream", "對方服務異常"],
  ["malformed_response", "資料無法使用"],
  ["cache", "快取無法使用"],
  ["internal", "內部錯誤"],
]);

// CONTRACT: Claude needs its own login step, so these replace the generic hints.
const CLAUDE_HINT_BY_CATEGORY = new Map([
  ["not_installed", COPY.claudeNotInstalled],
  ["not_authenticated", COPY.claudeNotAuthenticated],
  ["not_configured", COPY.claudeNoPlan],
  ["upstream", COPY.claudeUpstream],
]);
const CLAUDE_SHORT_HINT_BY_CATEGORY = new Map([
  ["not_configured", COPY.miniClaudeNoPlan],
  ["upstream", COPY.miniClaudeUpstream],
]);

const STATUS_LABELS = new Map([
  ["ok", COPY.statusOk],
  ["stale", COPY.statusStale],
  ["unavailable", COPY.statusUnavailable],
  ["error", COPY.statusError],
]);

const SAVE_DIAGNOSTICS = new Map([
  ["revision_conflict", COPY.saveConflict],
  ["forbidden", COPY.saveForbidden],
  ["invalid_request", COPY.saveInvalid],
  ["config_error", COPY.settingsUnreadable],
]);

function copyFor(table, key, fallback) {
  if (typeof key !== "string") {
    return fallback;
  }
  const value = table.get(key);
  return value === undefined ? fallback : value;
}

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
  const category = error && typeof error.category === "string" ? error.category : "";
  if (!category) {
    return "";
  }
  const generic = copyFor(HINT_BY_CATEGORY, category, COPY.unknownError);
  return providerId === "claude" ? copyFor(CLAUDE_HINT_BY_CATEGORY, category, generic) : generic;
}

export function miniProviderLabel(providerId) {
  return MINI_PROVIDER_LABELS.get(providerId) ?? providerLabel(providerId);
}

export function providerShortHint(providerId, snapshot) {
  const error = snapshot && typeof snapshot === "object" ? snapshot.error : null;
  if (!error || typeof error !== "object") {
    return COPY.miniNoData;
  }
  const generic = copyFor(SHORT_HINT_BY_CATEGORY, error.category, COPY.miniNoData);
  return providerId === "claude"
    ? copyFor(CLAUDE_SHORT_HINT_BY_CATEGORY, error.category, generic)
    : generic;
}

export function statusLabel(status) {
  return copyFor(STATUS_LABELS, status, COPY.missing);
}

export function saveDiagnostic(code) {
  return copyFor(SAVE_DIAGNOSTICS, code, COPY.saveFailed);
}
