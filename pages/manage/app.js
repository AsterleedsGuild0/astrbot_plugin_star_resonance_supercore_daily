const bridge = window.AstrBotPluginPage;

const TIERS = [10, 50, 100, 200, 300];
const TZ = "Asia/Shanghai";
const root = document.documentElement;
// index.html 的内联脚本提供宿主主题；设置页允许改为固定浅色或深色。
let hostScheme = root.dataset.scheme === "light" ? "light" : "dark";

const state = {
  overview: null,
  bots: [],
  groups: {},
  selectedBot: null,
  draft: null,
  search: "",
  // 小队页按群名或群号过滤群卡片；空字符串表示不过滤。
  teamSearch: "",
  confirming: null,
  teamMove: null,
  teamRegister: null,
  syncing: null,
  refreshing: new Set(),
  savingGoal: new Set(),
  markingCheckin: new Set(),
  claiming: new Map(),
  claimTasks: new Map(),
  claimOpen: null,
  // 面板代领的逐项进度：key 为 team:member，value 为 { current, done: Map<task, row> }
  claimProgress: new Map(),
  mapping: null,
  times: [],
  claimTimes: [],
  supercoreTimes: [],
  linkChecks: [],
  // #41 已关闭签到提醒的群清单，由通知模块写入，定时页显示提示。
  checkinMutedGroups: [],
  groupNotify: [],
  // 默认只展开第一个有内容的群及其首张卡片；折叠状态只保存在本次会话。
  collapsed: { groups: new Set(), teams: new Set(), personal: new Set() },
  knownGroups: new Set(),
  knownTeams: new Set(),
  knownPersonal: new Set(),
  collapseSeeded: false,
  activeTab: "teams",
  logs: {
    items: [],
    loading: false,
    error: "",
    query: "",
    autoRefresh: true,
    timer: null,
    selected: new Set(),
    pluginLevel: "",
    pluginLevelSupported: true,
    pluginLevelSaving: false,
  },
};

const $ = (id) => document.getElementById(id);

const ICONS = {
  bell: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 16V11a6 6 0 1 1 12 0v5l1.5 2h-15Z"/><path d="M10 20.5a2 2 0 0 0 4 0"/></svg>',
  bellOff: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8.5 5.3A6 6 0 0 1 18 11v5l1.5 2H9"/><path d="M6 11v5l-1.5 2H13"/><path d="M10 20.5a2 2 0 0 0 4 0"/><path d="m3.5 3.5 17 17"/></svg>',
  check: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>',
  dot: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="7"/></svg>',
  close: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6.5 6.5 11 11M17.5 6.5l-11 11"/></svg>',
  alert: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4 21 19.5H3Z"/><path d="M12 10v4.5M12 17.2v.3"/></svg>',
  crown: '<svg class="captain-crown" viewBox="0 0 28 22" aria-hidden="true"><path d="M3 6 9 10 14 2 19 10 25 6 22 19H6Z"/></svg>',
  shield: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6Z"/><path d="m8 12 3 3 5-6"/></svg>',
  trash: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 10v7M14 10v7"/></svg>',
  person: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="7" r="3.5"/><path d="M5 21v-3a7 7 0 0 1 14 0v3"/></svg>',
  people: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="9" cy="7" r="3"/><path d="M3 21v-3a6 6 0 0 1 12 0v3M16 4a3 3 0 0 1 0 6M18 13a5 5 0 0 1 3 5v3"/></svg>',
};

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function cssAttr(value) {
  return typeof CSS !== "undefined" && typeof CSS.escape === "function"
    ? CSS.escape(String(value ?? ""))
    : String(value ?? "").replace(/["\\]/g, "\\$&");
}

function zonedParts(date) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(date);
  const get = (type) => parts.find((part) => part.type === type)?.value;
  return { date: `${get("year")}-${get("month")}-${get("day")}`, time: `${get("hour")}:${get("minute")}` };
}

function relativeDay(iso, nowIso) {
  const target = zonedParts(new Date(iso));
  const now = zonedParts(new Date(nowIso));
  const tomorrow = zonedParts(new Date(new Date(nowIso).getTime() + 86400000));
  const day = target.date === now.date ? "今天" : target.date === tomorrow.date ? "明天" : target.date.slice(5).replace("-", "/");
  return { day, time: target.time };
}

function shortDate(text) {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(text || "");
  return match ? `${Number(match[2])}月${Number(match[3])}日` : "";
}

function avatar(url, label, extraClass = "", title = "") {
  const initial = esc(Array.from(String(label || "?"))[0] || "?");
  const img = url && !root.dataset.offline ? `<img class="avatar-img" src="${esc(url)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : "";
  const titleAttr = title ? ` title="${esc(title)}"` : ` aria-hidden="true"`;
  return `<span class="avatar ${extraClass}"${titleAttr}><span class="avatar-initial">${initial}</span>${img}</span>`;
}

function supercoreAvatarMeta(entity) {
  if (entity?.supercore_status !== "supercore") return { cls: "", title: "" };
  return {
    cls: "is-supercore",
    title: entity.supercore_tooltip || "超核玩家",
  };
}
const qqAvatar = (qq) => (qq && /^\d+$/.test(String(qq)) ? `https://q1.qlogo.cn/g?b=qq&nk=${encodeURIComponent(qq)}&s=100` : null);
const groupAvatar = (gid) => `https://p.qlogo.cn/gh/${encodeURIComponent(gid)}/${encodeURIComponent(gid)}/100`;

document.addEventListener("error", (event) => {
  if (event.target instanceof HTMLImageElement && event.target.classList.contains("avatar-img")) {
    event.target.remove();
  }
}, true);

function showToast(message, kind = "ok") {
  const toast = $("toast");
  toast.textContent = message;
  toast.dataset.kind = kind;
  toast.hidden = false;
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => { toast.hidden = true; }, 3600);
}

function showBanner(message) {
  $("banner-text").textContent = message;
  $("banner").hidden = false;
}

/* ------------------------------------------------------------------ 数据 */

function syncCheckinMutedGroupsFromOverview(overview) {
  const muted = overview?.settings?.group_notify;
  if (!Array.isArray(muted)) return;
  const bindings = overview?.bindings || [];
  state.groupNotify = muted.map((item) => {
    const found = bindings.find(
      (b) => String(b.platform_id) === String(item.platform_id)
        && String(b.group_id) === String(item.group_id),
    );
    return {
      platform_id: item.platform_id,
      group_id: item.group_id,
      group_name: found?.group_name || item.group_name || null,
      disabled: item.disabled || [],
    };
  });
}

async function loadOverview() {
  state.overview = await bridge.apiGet("panel/overview");
  syncCheckinMutedGroupsFromOverview(state.overview);
}

async function loadBots() {
  const data = await bridge.apiGet("panel/bots");
  state.bots = data.bots || [];
}

async function loadGroups(platformId, force = false) {
  if (!force && state.groups[platformId]?.status === "ok") return;
  state.groups[platformId] = { status: "loading", items: [] };
  renderGroups();
  try {
    const data = await bridge.apiGet("panel/groups", { platform_id: platformId, ...(force ? { refresh: "true" } : {}) });
    state.groups[platformId] = { status: "ok", items: data.groups || [] };
  } catch (error) {
    state.groups[platformId] = { status: "error", items: [], error: error.message || "无法获取群列表" };
  }
  renderGroups();
}

function syncLogRefreshTimer() {
  if (state.logs.timer) {
    clearInterval(state.logs.timer);
    state.logs.timer = null;
  }
  if (state.logs.autoRefresh && state.activeTab === "logs") {
    state.logs.timer = setInterval(() => loadLogs(), 5000);
  }
}

function setLogAutoRefresh(enabled) {
  state.logs.autoRefresh = enabled;
  const button = $("logs-auto-refresh");
  button.setAttribute("aria-checked", String(enabled));
  button.querySelector(".switch-label").textContent = enabled ? "自动刷新中" : "自动刷新";
  syncLogRefreshTimer();
}

function renderPluginLogLevelControl() {
  const wrap = $("logs-plugin-level-wrap");
  const hint = $("logs-plugin-level-hint");
  const select = $("logs-plugin-level");
  if (!wrap || !hint || !select) return;
  wrap.hidden = !state.logs.pluginLevelSupported;
  hint.hidden = state.logs.pluginLevelSupported;
  select.disabled = state.logs.pluginLevelSaving;
  if (select.value !== state.logs.pluginLevel) {
    select.value = state.logs.pluginLevel;
    select._syncPicker?.();
  }
}

async function loadPluginLogLevel() {
  try {
    const data = await bridge.apiGet("panel/log-level");
    state.logs.pluginLevelSupported = true;
    state.logs.pluginLevel = typeof data?.log_level === "string" ? data.log_level : "";
  } catch {
    state.logs.pluginLevelSupported = false;
  }
  renderPluginLogLevelControl();
}

async function savePluginLogLevel() {
  const select = $("logs-plugin-level");
  if (!select || state.logs.pluginLevelSaving) return;
  const nextLevel = select.value;
  state.logs.pluginLevelSaving = true;
  renderPluginLogLevelControl();
  try {
    const data = await bridge.apiPost("panel/log-level", { log_level: nextLevel });
    state.logs.pluginLevelSupported = true;
    state.logs.pluginLevel = typeof data?.log_level === "string" ? data.log_level : "";
    showToast(`日志级别已设为 ${state.logs.pluginLevel || "跟随全局"}`);
  } catch {
    state.logs.pluginLevelSupported = false;
    showToast("请在 AstrBot 插件配置中修改", "bad");
  } finally {
    state.logs.pluginLevelSaving = false;
    renderPluginLogLevelControl();
  }
}

async function loadLogs({ initial = false } = {}) {
  if (state.logs.loading) return;
  state.logs.loading = true;
  state.logs.error = "";
  renderLogs();
  try {
    const data = await bridge.apiGet("panel/logs", { limit: 500 });
    state.logs.items = Array.isArray(data.logs) ? [...data.logs].reverse() : [];
    const available = new Set(state.logs.items.map(logKey));
    state.logs.selected = new Set(
      [...state.logs.selected].filter((key) => available.has(key)),
    );
  } catch (error) {
    state.logs.error = error.message || "无法获取日志";
  } finally {
    state.logs.loading = false;
    renderLogs();
    if (initial) requestAnimationFrame(scrollLogsToBottom);
  }
}

function scrollLogsToBottom() {
  const list = $("logs-list");
  if (list) list.scrollTop = list.scrollHeight;
}

function selectedLogsText() {
  return selectedLogs()
    .map((row) => `${row.time} [${row.level}] ${row.message}`)
    .join("\n");
}

function fallbackCopyText(text) {
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.left = "-9999px";
  textarea.style.top = "0";
  textarea.style.opacity = "0";
  document.body.append(textarea);
  textarea.focus();
  textarea.select();
  const copied = typeof document.execCommand === "function"
    && document.execCommand("copy");
  textarea.remove();
  if (!copied) throw new Error("Clipboard fallback rejected");
}

async function copyText(text) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return;
    }
  } catch {
    // Embedded WebViews can expose Clipboard API but reject its permission.
  }
  fallbackCopyText(text);
}

async function copySelectedLogs() {
  const rows = selectedLogs();
  if (!rows.length) return;
  try {
    await copyText(selectedLogsText());
    showToast(`已复制 ${rows.length} 条日志`);
  } catch {
    showToast("复制失败，请检查浏览器剪贴板权限", "bad");
  }
}

/** 导出文件名按北京时间取名，与页面里显示的日志时间同一时区。 */
function logExportFilename(now = new Date()) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  }).formatToParts(now);
  const get = (type) => parts.find((part) => part.type === type)?.value;
  const stamp = `${get("year")}${get("month")}${get("day")}-${get("hour")}${get("minute")}${get("second")}`;
  return `超核签到日志-${stamp}.log`;
}

/** 浏览器直接落盘：AstrBot 的视图 iframe 带 allow-downloads，不需要后端中转。 */
function downloadTextFile(filename, text) {
  const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

function exportSelectedLogs() {
  const rows = selectedLogs();
  if (!rows.length) return;
  try {
    // 文件末尾补一个换行，避免最后一行与某些编辑器的行尾标记粘在一起。
    downloadTextFile(logExportFilename(), `${selectedLogsText()}\n`);
    showToast(`已导出 ${rows.length} 条日志`);
  } catch {
    showToast("导出失败，请检查浏览器下载权限", "bad");
  }
}

async function load() {
  $("banner").hidden = true;
  try {
    await Promise.all([loadOverview(), loadBots()]);
  } catch (error) {
    $("teams-loading").hidden = true;
    showBanner(`加载失败：${error.message || "后端没有响应"}`);
    return;
  }
  if (!state.selectedBot) {
    const bound = state.overview.bindings[0]?.platform_id;
    state.selectedBot = bound || state.bots[0]?.platform_id || null;
  }
  applyScheme();
  resetDraft();
  renderAll();
}

function boundGroupIds(platformId) {
  return new Set(
    (state.overview?.bindings || [])
      .filter((item) => item.platform_id === platformId)
      .map((item) => item.group_id),
  );
}

function resetDraft() {
  state.draft = state.selectedBot ? boundGroupIds(state.selectedBot) : new Set();
}

/* ------------------------------------------------------------------ 深浅色 */

/** 固定主题优先；auto 时继续跟随 AstrBot 宿主主题。 */
function applyScheme() {
  const preference = state.overview?.settings?.web_theme || "auto";
  const scheme = preference === "light" || preference === "dark" ? preference : hostScheme;
  if (root.dataset.scheme === scheme) return false;
  root.dataset.scheme = scheme;
  return true;
}

/* ------------------------------------------------------------------ 页头 */

function logKey(row) {
  return JSON.stringify([row.time || "", row.level || "", row.message || ""]);
}

function visibleLogs() {
  const query = state.logs.query.trim().toLocaleLowerCase();
  if (!query) return state.logs.items;
  return state.logs.items.filter((row) => [row.time, row.level, row.message]
    .some((value) => String(value || "").toLocaleLowerCase().includes(query)));
}

function selectedLogs() {
  return state.logs.items.filter((row) => state.logs.selected.has(logKey(row)));
}

function renderLogSelectionControls() {
  const visible = visibleLogs();
  const count = selectedLogs().length;
  const selectAllButton = $("logs-select-all");
  const copyButton = $("logs-copy");
  const exportButton = $("logs-export");
  const clearButton = $("logs-clear-selection");
  const allVisibleSelected = visible.length > 0
    && visible.every((row) => state.logs.selected.has(logKey(row)));
  if (selectAllButton) {
    selectAllButton.disabled = visible.length === 0;
    selectAllButton.textContent = allVisibleSelected ? "取消全选" : "全选";
  }
  if (copyButton) copyButton.disabled = count === 0;
  if (exportButton) exportButton.disabled = count === 0;
  if (clearButton) clearButton.disabled = count === 0;
}

/** 日志时间拆成日期与时刻两段：窄屏只保留时刻，把宽度让给正文。 */
function logTimeParts(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}:\d{2}:\d{2})/.exec(String(value || ""));
  if (!match) return { date: "", time: String(value || "") };
  return { date: `${match[2]}-${match[3]}`, time: match[4] };
}

function renderLogs() {
  const list = $("logs-list");
  if (!list) return;
  const rows = visibleLogs();
  list.setAttribute("aria-busy", String(state.logs.loading));
  renderLogSelectionControls();
  const status = $("logs-status");
  if (status) {
    const selectedCount = selectedLogs().length;
    status.textContent = `显示最近 ${state.logs.items.length} 条日志${selectedCount ? `，已勾选 ${selectedCount} 条` : ""}`;
  }
  if (state.logs.loading && !state.logs.items.length) {
    list.innerHTML = '<div class="logs-empty">正在读取日志……</div>';
    return;
  }
  if (state.logs.error && !state.logs.items.length) {
    list.innerHTML = `<div class="logs-empty is-error">${esc(state.logs.error)}</div>`;
    return;
  }
  if (!state.logs.items.length) {
    list.innerHTML = '<div class="logs-empty">当前没有可显示的日志。</div>';
    return;
  }
  if (!rows.length) {
    list.innerHTML = '<div class="logs-empty">没有匹配的日志，请更换关键词。</div>';
    return;
  }
  list.innerHTML = rows.map((row) => {
    const key = logKey(row);
    const checked = state.logs.selected.has(key);
    const stamp = logTimeParts(row.time);
    return `
    <article class="log-row log-${esc(String(row.level || "INFO").toLowerCase())}">
      <div class="log-row-meta">
        <label class="log-select" title="选择此条日志">
          <input type="checkbox" data-log-select="${esc(key)}" ${checked ? "checked" : ""} aria-label="选择 ${esc(row.time)} ${esc(row.level)} 日志">
        </label>
        <time class="log-time" datetime="${esc(row.time)}">${stamp.date ? `<span class="log-date">${esc(stamp.date)}</span>` : ""}<span class="log-clock">${esc(stamp.time)}</span></time>
        <span class="log-level-chip">${esc(row.level)}</span>
        <code class="log-message" title="${esc(row.message)}">${esc(row.message)}</code>
      </div>
    </article>`;
  }).join("");
}

function renderHeader() {
  const ov = state.overview;
  $("version").textContent = ov.version;
  const nextDay = $("next-day");
  const nextTime = $("next-time");
  if (!ov.activity.active) {
    nextDay.textContent = "活动时间外";
    nextTime.textContent = "--:--";
  } else if (ov.schedule.next_reminder) {
    const next = relativeDay(ov.schedule.next_reminder, ov.now);
    nextDay.textContent = next.day;
    nextTime.textContent = next.time;
  } else {
    nextDay.textContent = "未设置提醒时刻";
    nextTime.textContent = "--:--";
  }
  const start = shortDate(ov.activity.start);
  const end = shortDate(ov.activity.end);
  const span = start || end ? `${start || "不限"} – ${end || "不限"}` : "不限时间";
  $("activity-window").innerHTML = `${esc(span)}<span class="vital-sub">${ov.activity.active ? `剩余 <span class="num">${ov.activity.days_left}</span> 天` : "未在活动时间内"}</span>`;
  const bindings = ov.bindings;
  const bots = new Set(bindings.map((item) => item.platform_id));
  $("scope-summary").innerHTML = bindings.length
    ? `<span class="num">${bindings.length}</span> 个群<span class="vital-sub"><span class="num">${bots.size}</span> 个 Bot · 已绑定生效</span>`
    : `未绑定<span class="vital-sub">插件在所有群静默</span>`;
}

/* ------------------------------------------------------------------ 小队 */


function projection(team) {
  const pending = team.member_count - team.done_today;
  return team.points + pending + state.overview.activity.days_left * team.member_count;
}

function progressCaption(team) {
  if (team.points_known === false) return '<p class="progress-caption">积分待同步</p>';
  const goal = TIERS.includes(Number(team.goal_points)) ? Number(team.goal_points) : 100;
  const goalReached = team.goal_reached ?? Number(team.points || 0) >= goal;
  const lines = [
    goalReached
      ? `奖励目标 <span class="num">${goal}</span> 分（已达标 · 暂停签到提醒）`
      : `奖励目标 <span class="num">${goal}</span> 分（还差 <span class="num">${goal - Number(team.points || 0)}</span> 分）`,
  ];
  if (team.next_tier) {
    lines.push(`下一档 <span class="num">${team.next_tier}</span> 分，还差 <span class="num">${team.next_tier - team.points}</span> 分`);
  } else {
    lines.push("已达到全部档位");
  }
  if (state.overview.activity.active && !team.server_team_id) {
    lines.push(`全勤到活动结束约 <span class="num">${projection(team)}</span> 分`);
  }
  return `<p class="progress-caption">${lines.join('<span class="sep" aria-hidden="true">·</span>')}</p>`;
}

function goalControl(team) {
  const goal = TIERS.includes(Number(team.goal_points)) ? Number(team.goal_points) : 100;
  const saving = state.savingGoal.has(team.team_id);
  const buttons = TIERS.map((tier) => {
    const active = tier === goal;
    return `<button class="goal-option${active ? " is-active" : ""}" type="button" data-action="set-goal" data-team="${esc(team.team_id)}" data-goal="${tier}" aria-pressed="${active}" ${saving || active ? "disabled" : ""}><span class="num">${tier}</span> 分</button>`;
  }).join("");
  return `<div class="goal-control" role="group" aria-label="小队奖励目标"><span class="goal-label">奖励目标</span><div class="goal-options">${buttons}</div></div>`;
}


function safeArt(value) {
  // Plugin Pages signs static asset references only; backend embeds the bundled JPG.
  return typeof value === "string" && value.length <= 262144
    && /^data:image\/jpeg;base64,[A-Za-z0-9+/]+={0,2}$/.test(value) ? value : "";
}

function normalizeClaimers(claimers) {
  if (!Array.isArray(claimers) || !claimers.length) return [];
  return claimers.map((entry) => {
    const stateName = entry.state === "unclaimed" ? "unclaimed" : "claimed";
    const name = entry.name || (entry.mapped ? entry.group_label || "群成员" : entry.label || "队员");
    const url = entry.avatar ?? (entry.mapped ? entry.group_avatar || qqAvatar(entry.qq) : entry.activity_avatar);
    return { name, url, state: stateName };
  });
}

function resolveGiftClaimers(team) {
  if (!team.server_team_id) return [];
  if (Array.isArray(team.gift_claimers)) return normalizeClaimers(team.gift_claimers);
  const members = (team.members || []).filter((m) => m.has_credential !== false && (m.has_credential || m.gift_status === "claimed" || m.gift_status === "pending"));
  const claimed = members.filter((m) => m.gift_status === "claimed").map((m) => ({ ...m, state: "claimed" }));
  const unclaimed = members.filter((m) => m.gift_status === "pending").map((m) => ({ ...m, state: "unclaimed" }));
  return normalizeClaimers([...claimed, ...unclaimed]);
}

function resolveTierClaimers(team, tier) {
  if (!team.server_team_id) return [];
  if (Array.isArray(tier.claimers)) return normalizeClaimers(tier.claimers);
  const key = String(tier.value);
  const reached = tier.state === "reached" || Number(team.points || 0) >= Number(tier.value || 0);
  const members = (team.members || []).filter((m) => m.has_credential !== false && (m.has_credential || ["claimed", "unclaimed"].includes((m.reward_claims || {})[key])));
  const claimed = members.filter((m) => (m.reward_claims || {})[key] === "claimed").map((m) => ({ ...m, state: "claimed" }));
  const unclaimed = reached
    ? members.filter((m) => (m.reward_claims || {})[key] === "unclaimed").map((m) => ({ ...m, state: "unclaimed" }))
    : [];
  return normalizeClaimers([...claimed, ...unclaimed]);
}

function claimedAvatars(claimers) {
  if (!claimers.length) return "";
  const summary = claimers.map((c) => `${c.name}（${c.state === "claimed" ? "已领取" : "可领未领"}）`).join("、");
  const items = claimers.map((c) => {
    const label = c.state === "claimed" ? "已领取" : "可领未领";
    const cls = c.state === "unclaimed" ? "avatar-claimer is-unclaimed" : "avatar-claimer";
    return `<span class="claimer is-${esc(c.state)}" title="${esc(c.name)} ${label}">${avatar(c.url, c.name, cls)}</span>`;
  }).join("");
  return `<div class="reward-claimers" aria-label="领取状态：${esc(summary)}">${items}</div>`;
}

function renderGifts(team) {
  const gifts = team.gifts || [];
  if (!gifts.length) return "";
  const claimers = resolveGiftClaimers(team);
  const items = gifts.map((item) => {
    const image = safeArt(item.image);
    return `<li class="gift-item">
      <span class="reward-art-well">${image ? `<img class="reward-art" src="${esc(image)}" alt="" loading="lazy">` : ""}</span>
      <div class="reward-description"><h5 class="reward-name">${esc(item.name)}</h5><span class="reward-quantity">× ${esc(item.quantity)}</span></div>
    </li>`;
  }).join("");
  return `<div class="reward-row gift-row">
    <div class="reward-row-head"><h5>小队成行礼</h5><span class="reward-row-note">每月 8 日开放领取</span>${claimedAvatars(claimers)}</div>
    <ul class="gift-items" aria-label="小队成行礼">${items}</ul>
  </div>`;
}

function renderTiles(team) {
  const items = (team.rewards || []).map((tier) => {
    const image = safeArt(tier.image);
    const claimers = resolveTierClaimers(team, tier);
    return `<li class="milestone is-${esc(tier.state)}" style="--fill:${Math.min(1, Math.max(0, Number(tier.fill) || 0))}">
      <span class="milestone-axis" aria-hidden="true"></span>
      <span class="reward-art-well">${image ? `<img class="reward-art" src="${esc(image)}" alt="" loading="lazy">` : ""}</span>
      <div class="reward-description"><h5 class="reward-name">${esc(tier.name)}</h5><span class="reward-quantity">× ${esc(tier.quantity)}</span>${claimedAvatars(claimers)}</div>
      <div class="tier-summary"><span class="tier-value">${esc(tier.value)}<small> 分</small></span><span class="tier-note">${esc(tier.note)}</span></div>
    </li>`;
  }).join("");
  return `<ol class="milestones" aria-label="小队积分档位奖励">${items}</ol>`;
}

function statusChip(team) {
  const goal = TIERS.includes(Number(team.goal_points)) ? Number(team.goal_points) : 100;
  const goalReached = team.goal_reached ?? Number(team.points || 0) >= goal;
  const pending = team.members.filter((member) => member.qq && member.reminder_enabled !== false && (team.server_team_id ? member.checkin_status === "pending" : !member.done)).length;
  if (!team.bound) return `<span class="chip chip-muted">${ICONS.bellOff}群已解除绑定</span>`;
  if (team.formation_label && team.formation_state !== "ready") return `<span class="chip chip-muted">${ICONS.dot}${esc(team.formation_label)}</span>`;
  if (goalReached) {
    return `<span class="chip chip-ok">${ICONS.check}目标 <span class="num">${goal}</span> 分已达标</span>`;
  }
  if (pending === 0) {
    const unknown = team.server_team_id && team.members.some((member) => !["done", "pending"].includes(member.checkin_status));
    return `<span class="chip ${unknown ? "chip-muted" : "chip-ok"}">${unknown ? ICONS.dot : ICONS.check}${unknown ? "签到状态待核实" : team.server_team_id ? "今日无需签到提醒" : "今日全员已签"}</span>`;
  }
  const next = state.overview.schedule.next_reminder;
  const when = next && state.overview.activity.active ? relativeDay(next, state.overview.now) : null;
  const tail = when ? ` · ${when.day === "今天" ? "" : when.day}${when.time} 提醒` : "";
  return `<span class="chip chip-warn">${ICONS.bell}<span class="num">${pending}</span> 人未签${esc(tail)}</span>`;
}

// Panel task catalogue comes from the backend so the panel and the scheduled
// jobs keep one mapping. Falls back to the daily sign-in only.
const FALLBACK_CLAIM_TASKS = [{ id: "daily_checkin", label: "每日签到", note: "默认", default: true }];
const SUPERCORE_EXCLUSIVE_TASK_IDS = new Set([
  "daily_login_reward",
  "daily_task",
  "login_streak_reward",
  "daily_spend_reward",
  "spend_streak_reward",
]);

function isSupercoreExclusiveTask(task) {
  return Boolean(task?.supercore_only || SUPERCORE_EXCLUSIVE_TASK_IDS.has(task?.id));
}

function claimTasks() {
  const list = state.overview?.claim_tasks;
  return Array.isArray(list) && list.length ? list : FALLBACK_CLAIM_TASKS;
}

function defaultClaimTasks(member = null) {
  const isNonSupercore = member?.supercore_status === "non_supercore";
  const selected = claimTasks()
    .filter((task) => task.default && !(isNonSupercore && isSupercoreExclusiveTask(task)))
    .map((task) => task.id);
  return selected.length ? selected : ["daily_checkin"];
}

// Personal owners share the picker state machine, but never use their game team
// as a panel team ID or their activity UID as a notification QQ.
function personalClaimTarget(member) {
  const owner = String(member.owner_qq);
  return { team: { team_id: `personal/${owner}`, owner_qq: owner }, member: { ...member, member_id: owner } };
}

function personalOwnerForMember(member, team) {
  if (!team.bound) return null;
  for (const binding of state.overview?.bindings || []) {
    if (binding.platform_id !== team.platform_id) continue;
    const owner = (binding.personal_members || []).find((row) =>
      String(row.owner_qq) === String(member.uid)
      && String(row.team_id) === String(team.server_team_id));
    if (owner) return owner;
  }
  return null;
}

function resolveClaimTarget(id, memberId) {
  for (const binding of state.overview?.bindings || []) {
    const personal = (binding.personal_members || []).find((row) =>
      String(row.owner_qq) === memberId && id === `personal/${row.owner_qq}`);
    if (personal) return personalClaimTarget(personal);
  }
  const team = state.overview?.teams?.find((item) => item.team_id === id);
  return { team, member: team?.members?.find((item) => item.member_id === memberId) };
}

function claimSelection(member, team) {
  const key = `${team.team_id}:${member.member_id}`;
  const stored = state.claimTasks.get(key);
  if (!stored) return defaultClaimTasks(member);
  const known = new Set(claimTasks().map((task) => task.id));
  return stored.filter((id) => known.has(id));
}

const SPINNER = '<span class="btn-spinner" aria-hidden="true"></span>';

/** 某位队员本次面板代领的逐项进度；没有进行中的任务时返回 null。 */
function claimProgressFor(team, member) {
  return state.claimProgress.get(`${team.team_id}:${member.member_id}`) || null;
}

/** 代领请求进行中时轮询逐项进度；返回停止函数，调用方在结束时清理。 */
function pollClaimProgress(teamId, memberId, key, owner = null) {
  let stopped = false;
  let timer = null;
  const tick = async () => {
    if (stopped) return;
    try {
      const data = await bridge.apiGet("panel/claim-progress", owner
        ? { owner_qq: owner }
        : { team_id: teamId, member_id: memberId });
      const progress = state.claimProgress.get(key);
      if (stopped || !progress) return;
      if (data?.running) {
        progress.current = data.current || "";
        for (const row of data.results || []) progress.done.set(row.task, row);
        renderTeams();
      }
    } catch {
      // 轮询失败不打断主请求；最终结果仍由 claim 响应补齐。
    }
    if (!stopped) timer = setTimeout(tick, 700);
  };
  timer = setTimeout(tick, 700);
  return () => {
    stopped = true;
    clearTimeout(timer);
  };
}

/** 逐项状态只有三种文案，结果好坏用颜色区分，明细放在 title 里。 */
function claimRowStatus(progress, taskId) {
  const row = progress.done.get(taskId);
  if (row) {
    const ok = row.status === "claimed" || row.status === "already";
    const warn = row.status === "not_supercore" || row.status === "not_logged_in" || row.status === "ineligible";
    return { text: "执行完成", tone: ok ? "done" : warn ? "warn" : "bad", title: row.message || "" };
  }
  if (progress.current === taskId) return { text: "执行中…", tone: "running", title: "" };
  return { text: "待执行", tone: "idle", title: "" };
}

function claimTaskPicker(member, team) {
  const key = `${team.team_id}:${member.member_id}`;
  const open = state.claimOpen === key;
  const selected = claimSelection(member, team);
  const claimingMember = state.claiming.get(team.team_id);
  const busy = Boolean(claimingMember || team.claiming);
  const active = claimingMember === member.member_id || (!claimingMember && Boolean(team.claiming));
  const progress = claimProgressFor(team, member);
  const isNonSupercore = member?.supercore_status === "non_supercore";
  const items = claimTasks().map((task) => {
    const order = selected.indexOf(task.id);
    const badge = order === -1 ? "" : `<span class="claim-order" aria-hidden="true">${order + 1}</span>`;
    // 执行中把右侧说明换成逐项状态，便于看出哪一步在跑、哪一步还没跑。
    // 未勾选且没有结果的任务本次不会执行，仍然显示原来的说明。
    const status = progress && (order !== -1 || progress.done.has(task.id))
      ? claimRowStatus(progress, task.id)
      : null;
    const nonScNote = isNonSupercore && isSupercoreExclusiveTask(task) ? "非超核" : (task.note || "");
    const tail = status
      ? `<span class="claim-status is-${status.tone}"${status.title ? ` title="${esc(status.title)}"` : ""}${status.tone === "running" ? ' aria-live="polite"' : ""}>${status.tone === "running" ? SPINNER : ""}${esc(status.text)}</span>`
      : `<span class="claim-note${isNonSupercore && isSupercoreExclusiveTask(task) ? " is-non-supercore" : ""}">${esc(nonScNote)}</span>`;
    return `<li role="presentation"><button type="button" class="claim-option${order === -1 ? "" : " is-selected"}" role="option" aria-selected="${order !== -1}" data-action="toggle-claim-task" data-team="${esc(team.team_id)}" data-member="${esc(member.member_id)}" data-task="${esc(task.id)}" ${busy ? "disabled" : ""}>${badge}<span class="claim-label">${esc(task.label)}</span>${tail}</button></li>`;
  }).join("");
  const summary = selected.length
    ? selected.map((id) => claimTasks().find((task) => task.id === id)?.label || id).join(" → ")
    : "请选择任务";
  const menuId = `claim-menu-${esc(team.team_id)}-${esc(member.member_id)}`;
  return `<div class="claim-picker${open ? " is-open" : ""}">
    <button class="btn btn-quiet btn-small claim-trigger" type="button" data-action="toggle-claim-menu" data-team="${esc(team.team_id)}" data-member="${esc(member.member_id)}" aria-haspopup="listbox" aria-expanded="${open}" aria-controls="${menuId}" ${busy ? 'disabled aria-busy="true"' : ""}>${active ? SPINNER : ""}${active ? "执行中…" : team.owner_qq ? "代领" : "签到"} <span class="claim-summary">${esc(summary)}</span><span class="select-chevron" aria-hidden="true"></span></button>
    ${open ? `<div class="claim-menu" id="${menuId}" role="listbox" aria-multiselectable="true" aria-label="签到任务（按勾选顺序执行）"><ul class="claim-options" role="presentation">${items}</ul>
      <div class="claim-actions"><small>按勾选顺序执行，任务间隔 1 秒</small><button class="btn btn-primary btn-small" type="button" data-action="member-claim" data-team="${esc(team.team_id)}" data-member="${esc(member.member_id)}" ${busy || !selected.length ? "disabled" : ""}>${busy ? SPINNER : ""}${busy ? "执行中…" : "执行"}</button></div></div>` : ""}
  </div>`;
}

function alignOpenClaimMenu() {
  if (!state.claimOpen || typeof document.querySelector !== "function") return;
  const menu = document.querySelector(".claim-picker.is-open .claim-menu");
  if (!menu || typeof menu.getBoundingClientRect !== "function") return;
  menu.style.left = "";
  menu.style.right = "";
  const host = menu.closest?.(".team") || document.documentElement;
  const hostRect = host?.getBoundingClientRect?.();
  const rect = menu.getBoundingClientRect();
  if (!hostRect || !rect.width) return;
  if (rect.left < hostRect.left + 8) {
    menu.style.left = "0";
    menu.style.right = "auto";
  } else if (rect.right > hostRect.right - 8) {
    menu.style.left = "auto";
    menu.style.right = "0";
  }
}

function checkinControl(member, team) {
  if (!team.server_team_id) return "";
  const hasUsable = member.has_usable_credential ?? (member.has_credential || member.source === "server");
  if (hasUsable) {
    const owner = personalOwnerForMember(member, team);
    const target = owner ? personalClaimTarget(owner) : {member, team};
    return claimTaskPicker(target.member, target.team);
  }
  if (!member.mapped) return "";
  const marked = member.source === "self" || member.source === "admin";
  const key = `${team.team_id}:${member.member_id}`;
  const busy = state.markingCheckin.has(key);
  return `<button class="btn btn-quiet btn-small" type="button" data-action="member-checkin" data-team="${esc(team.team_id)}" data-member="${esc(member.member_id)}" data-done="${marked ? "false" : "true"}" ${busy ? "disabled" : ""}>${marked ? "撤销" : "今日已签"}</button>`;
}

function mappingControl(member, team) {
  const editor = state.mapping;
  const selected = editor?.team === team.team_id && editor.member === member.member_id;
  const autoBadge = member.mapping_source === "auto" ? '<span class="mapping-auto">自动对应</span>' : "";
  return `${autoBadge}<button class="btn btn-quiet btn-small" type="button" data-action="map" data-team="${esc(team.team_id)}" data-member="${esc(member.member_id)}" aria-expanded="${selected}" aria-controls="mapping-${esc(team.team_id)}" ${selected ? "disabled" : ""}>${member.mapped ? "更改对应" : "对应群成员"}</button>${checkinControl(member, team)}`;
}

function mappingEditor(team) {
  const editor = state.mapping;
  if (editor?.team !== team.team_id) return "";
  const member = team.members.find((item) => item.member_id === editor.member);
  if (!member) return "";
  return `<div class="mapping-surface" id="mapping-${esc(team.team_id)}" aria-label="队员对应">
    <form class="mapping-form" data-team="${esc(team.team_id)}" data-member="${esc(member.member_id)}" novalidate>
      <label class="field"><span>序号 ${esc(member.number)}（${esc(member.label || "队员")}）的群内提醒 QQ 号</span>
        <input name="qq" type="text" inputmode="numeric" autocomplete="off" spellcheck="false" placeholder="填写本群成员 QQ 号" value="${esc(editor.qq || "")}" required ${editor.saving ? "disabled" : ""} /></label>
      <button class="btn btn-primary btn-small" type="submit" ${editor.saving ? "disabled" : ""}>${editor.saving ? "正在保存…" : "保存对应"}</button>
      <button class="btn btn-quiet btn-small" type="button" data-action="cancel-map" ${editor.saving ? "disabled" : ""}>取消</button>
      ${editor.error ? `<span class="form-error" role="alert">${esc(editor.error)}</span>` : ""}
      <small>保存前会核对该 QQ 在本群。只改变提醒对象，不转移凭证。</small>
    </form>
  </div>`;
}


const MONTHLY_TASK_IDS = new Set(["team_gift", "team_point_tiers"]);

function fallbackClaimDetails(owner) {
  const entry = state.overview?.fallback_claims?.[owner];
  if (!entry) return "";
  const labels = new Map(claimTasks().map((task) => [task.id, task.label]));
  const details = (entry.tasks || []).map((row) => `<li>${esc(labels.get(row.task) || row.task)}：${esc(claimStatusText({ today_claim: row }))}</li>`).join("");
  return `<details class="personal-results"><summary>最近兜底 · ${esc(entry.day)}（北京时间）</summary>${details ? `<ul>${details}</ul>` : esc(claimStatusText({ today_claim: entry }))}</details>`;
}

function memberRow(member, team) {
  const name = member.label || "队员";
  if (!team.server_team_id) {
    return `<li class="member ${member.done ? "is-signed" : "is-pending"}">${avatar(qqAvatar(member.qq), name)}
      <span class="member-name">${esc(name)}</span><span class="member-state">${member.done ? ICONS.check + "已签" : ICONS.dot + "未签"}</span></li>`;
  }
  const groupName = member.group_label || "群成员";
  const primaryName = member.mapped ? groupName : name;
  const sc = supercoreAvatarMeta(member);
  const frontCls = ["identity-front", sc.cls].filter(Boolean).join(" ");
  const backCls = ["identity-back", sc.cls].filter(Boolean).join(" ");
  const portraits = member.mapped
    ? `${avatar(member.group_avatar || qqAvatar(member.qq), groupName, frontCls, sc.title)}${avatar(member.activity_avatar, name, backCls, sc.title)}`
    : avatar(member.activity_avatar, name, frontCls, sc.title);
  const daily = ["done", "pending"].includes(member.checkin_status) ? member.checkin_status : "unknown";
  const dailyLabels = {done: "已签", pending: "未签", unknown: "未知"};
  const sourceLabel = member.source_label || (member.source === "delta" ? "积分推算" : member.source === "admin" ? "管理员确认" : member.source === "self" ? "本人确认" : member.source === "server" ? "官方记录" : "");
  const dailyText = sourceLabel ? `${dailyLabels[daily]} · ${sourceLabel}` : dailyLabels[daily];
  return `<li class="member activity-member">
    ${member.mapped ? `<button class="btn btn-small member-unbind" type="button" data-action="member-unbind" data-team="${esc(team.team_id)}" data-member="${esc(member.member_id)}" aria-label="解绑 ${esc(name)} 与 ${esc(groupName)}">解绑</button>` : ""}
    <div class="activity-identity"><span class="identity-avatars${member.mapped ? " is-mapped" : ""}${sc.cls ? ` ${sc.cls}` : ""}"${sc.title ? ` title="${esc(sc.title)}"` : ""}>${portraits}${member.leader ? ICONS.crown : ""}</span>
      <span class="member-name"><span class="member-primary"><span class="member-number">${esc(member.number)}.</span> ${esc(primaryName)}${member.leader ? '<span class="captain-label">队长</span>' : ""}<span class="member-daily is-${daily}">${esc(dailyText)}</span></span>${member.mapped ? `<span class="activity-nickname">活动昵称：${esc(name)}</span>` : ""}</span><span class="personal-points" aria-label="个人累计 ${esc(member.points ?? "未知")} 分"><span class="num">${esc(member.points ?? "—")}</span> 分</span></div>
    <div class="member-verified" title="统计本实例已核实记录，不含本人或管理员确认">本月已核实 <span class="num">${esc(member.verified_checkin_days ?? "—")}</span> 天</div>
    <div class="member-facts">${!member.mapped ? '<span class="member-reminder">未对应 · 不提醒</span>' : member.reminder_enabled === false ? '<span class="member-reminder">提醒已退出</span>' : ""}${mappingControl(member, team)}</div>
    ${fallbackClaimDetails(member.uid)}
  </li>`;
}

function personalMonthDay(entry, member) {
  const explicit = entry?.gift_claimed_date || member?.gift_claimed_date;
  if (explicit) return String(explicit);
  for (const raw of [entry?.at, state.overview?.now]) {
    if (!raw) continue;
    const d = new Date(raw);
    if (Number.isFinite(d.getTime())) return zonedParts(d).date.slice(5);
  }
  return "";
}

function personalCurrentDayOfMonth(entry) {
  for (const raw of [state.overview?.now, entry?.at]) {
    if (!raw) continue;
    const d = new Date(raw);
    if (Number.isFinite(d.getTime())) return Number(zonedParts(d).date.slice(8, 10));
  }
  return 8;
}

function personalMonthlySection(member, entry, isNoTeam) {
  const rewards = entry?.rewards && typeof entry.rewards === "object" ? entry.rewards : {};
  if (isNoTeam && !Object.keys(rewards).length) return "";
  const giftStatus = rewards.gift;
  let giftText = "待领取";
  let giftTone = "pending";
  if (giftStatus === "claimed" || giftStatus === "already") {
    const mmdd = personalMonthDay(entry, member);
    giftText = mmdd ? `已领取（${mmdd}）` : "已领取";
    giftTone = "claimed";
  } else if (giftStatus === "unopened" || personalCurrentDayOfMonth(entry) < 8) {
    giftText = "未开放（每月 8 日起）";
    giftTone = "unopened";
  }
  const tierBlocks = TIERS.map((tier) => {
    const key = String(tier);
    const st = rewards[key];
    const isClaimed = st === "claimed" || st === "already";
    const isReached = isClaimed || (st !== undefined && st !== null && st !== "unreached" && st !== "locked");
    const tierState = isClaimed ? "claimed" : isReached ? "unclaimed" : "unreached";
    const tierLabel = isClaimed ? "已领取" : isReached ? "已达成未领取" : "未达成";
    return `<span class="personal-tier is-${tierState}" title="${esc(`${tier} 分档：${tierLabel}`)}" aria-label="${esc(`${tier} 分档：${tierLabel}`)}"><span class="num">${tier}</span></span>`;
  }).join("");
  return `<div class="personal-group personal-monthly" aria-label="本月奖励">
    <h4 class="personal-group-title">本月奖励</h4>
    <dl class="personal-facts personal-monthly-facts">
      <div><dt>成行礼</dt><dd><span class="personal-gift-badge is-${giftTone}">${esc(giftText)}</span></dd></div>
      <div><dt>积分档位</dt><dd><div class="personal-tier-blocks" role="group" aria-label="积分档位">${tierBlocks}</div></dd></div>
    </dl>
  </div>`;
}

function personalMemberRow(member, group) {
  const name = member.label || "群成员";
  const target = personalClaimTarget(member);
  const entry = member.today_claim;
  const sc = supercoreAvatarMeta(member);
  const key = personalKey(group, member.owner_qq);
  const collapsed = state.collapsed.personal.has(key);
  const bodyId = domId("personal-body", key);
  const taskLabels = new Map(claimTasks().map((task) => [task.id, task.label]));
  const rawTasks = (entry?.tasks || []).filter((row) => !MONTHLY_TASK_IDS.has(row.task));
  const details = rawTasks.map((row) => {
    if (row.task === "paid_checkin" && row.status !== "claimed" && row.status !== "already" && entry?.source !== "fallback") {
      return `<li>${esc(taskLabels.get(row.task) || row.task)}：${member.paid_checkin ? "兜底时领取" : "未开启"}</li>`;
    }
    return `<li>${esc(taskLabels.get(row.task) || row.task)}：${esc(claimStatusText({ today_claim: row }))}</li>`;
  });
  if (!rawTasks.some((row) => row.task === "daily_checkin") && !details.length) {
    details.push(`<li>每日签到：<span class="${claimStatusClass(member)}">${esc(claimStatusText(member))}</span></li>`);
  }
  const isNoTeam = member.claim_mode === "no_team" || member.team_id == null || member.team_id === "";
  if (!isNoTeam && !rawTasks.some((row) => row.task === "paid_checkin")) {
    details.push(`<li>消费签到：${member.paid_checkin ? "兜底时领取" : "未开启"}</li>`);
  }
  const teamDesc = isNoTeam
    ? `尚未加入活动小队${member.pending_identity ? " · 活动身份待确认" : ""}`
    : `活动小队：${member.team_name || member.team_id}`;
  const status = member.has_usable_credential ? claimStatusText(member) : "无可用凭证";
  const statusClass = !member.has_usable_credential || ["failed", "invalid_credential", "recent_role_unavailable"].includes(entry?.status)
    ? "chip-warn" : ["claimed", "already"].includes(entry?.status) ? "chip-ok" : "chip-muted";
  const header = `${avatar(member.avatar || qqAvatar(member.notify_qq), name, sc.cls, sc.title)}
    <span class="team-title"><span class="team-name">${esc(name)} · 个人领取</span><span class="team-meta">${esc(teamDesc)}</span></span>
    <span class="team-head-side"><span class="chip ${statusClass}">${esc(status)}</span></span>`;
  return `<article class="team personal-card${collapsed ? " is-collapsed" : ""}">
    <header class="team-head"><h3 class="card-heading">${collapseHeader("personal", key, `${name}的个人领取`, collapsed, bodyId, header)}</h3></header>
    <div class="team-collapse" id="${esc(bodyId)}"${collapsed ? " hidden" : ""}>
    <div class="personal-card-body personal-member">
    <dl class="personal-facts">
      <div><dt>最近成功使用</dt><dd>${esc(credentialTime(member.last_used_at))}${member.last_used_at ? "（北京时间）" : ""}</dd></div>
      <div><dt>失败提醒</dt><dd>${member.failure_notify === false ? "已关闭" : "已开启"}</dd></div>
    </dl>
    <div class="personal-group personal-daily" aria-label="今日">
      <h4 class="personal-group-title">今日${entry?.at ? `<span class="personal-group-time">${esc(credentialTime(entry.at))}（北京时间）</span>` : ""}</h4>
      <ul class="personal-results" aria-label="今日领取明细">${details.join("")}</ul>
    </div>
    ${personalMonthlySection(member, entry, isNoTeam)}
    ${fallbackClaimDetails(member.owner_qq)}
    <div class="member-facts">${member.has_usable_credential
      ? claimTaskPicker(target.member, target.team)
      : '<span>无可用凭证，请重新登录</span><button class="btn btn-quiet btn-small" type="button" disabled>代领</button>'}</div>
    <div class="personal-tools"><span>失败提醒与提醒时段可在通知设置中修改。</span><button class="btn btn-quiet btn-small" type="button" data-goto="notifications">通知设置</button></div>
    </div></div>
  </article>`;
}

function renderPersonalMembers(members, group) {
  return (members || []).map((member) => personalMemberRow(member, group)).join("");
}

function canMoveTeamTo(team, binding) {
  return binding.platform_id === team.platform_id && binding.group_id !== team.group_id;
}

function teamGroupLabel(groupId, name) {
  const label = name?.trim();
  return label ? `${label}（${groupId}）` : `群 ${groupId}`;
}

function teamMoveForm(team) {
  const editor = state.teamMove;
  if (editor?.team.team_id !== team.team_id) return "";
  const id = domId("team-move", team.team_id);
  const busy = editor.saving ? " disabled" : "";
  const error = editor.error ? `<p class="form-error" role="alert">${esc(editor.error)}</p>` : "";
  if (editor.moved) {
    return `<form class="team-move-form" data-team="${esc(team.team_id)}" aria-label="调整登记群" tabindex="-1" aria-busy="${editor.saving}">
      ${error}
      <div class="team-move-controls"><button class="btn btn-quiet" type="submit"${busy}>${editor.saving ? `${SPINNER}正在刷新…` : "重新加载小队"}</button></div>
    </form>`;
  }
  const bindings = state.overview.bindings;
  const current = bindings.find((binding) =>
    binding.platform_id === editor.team.platform_id && binding.group_id === editor.team.group_id);
  const alternatives = bindings.filter((binding) => canMoveTeamTo(editor.team, binding));
  return `<form class="team-move-form" data-team="${esc(team.team_id)}" aria-label="调整登记群" tabindex="-1" aria-busy="${editor.saving}">
    <p>当前登记群：<strong>${esc(teamGroupLabel(editor.team.group_id, current?.group_name))}</strong></p>
    <p id="${id}-hint">登记群的默认提醒会随小队迁到新群，仍受现有通知设置限制。个人明确设置的订阅、积分、历史记录和凭证保持不变。</p>
    <div class="team-move-controls">
      <label class="field"><span>新登记群</span>
        <select name="group_id" aria-describedby="${id}-hint" required${busy}>
          <option value="" disabled${editor.groupId ? "" : " selected"}>选择新登记群</option>
          ${alternatives.map((binding) => `<option value="${esc(binding.group_id)}"${binding.group_id === editor.groupId ? " selected" : ""}>${esc(teamGroupLabel(binding.group_id, binding.group_name))}</option>`).join("")}
        </select>
      </label>
      <button class="btn btn-primary" type="submit"${editor.saving || !alternatives.some((binding) => binding.group_id === editor.groupId) ? " disabled" : ""}>${editor.saving ? `${SPINNER}正在迁移…` : "确认迁移"}</button>
      <button class="btn btn-quiet" type="button" data-action="cancel-team-move"${busy}>取消</button>
    </div>
    ${error}
  </form>`;
}

function teamMoveAction(team) {
  const editor = state.teamMove;
  const eligible = state.overview?.bindings?.some((binding) => canMoveTeamTo(team, binding));
  const reasonId = eligible ? "" : domId("team-move-unavailable", team.team_id);
  const disabled = !eligible || editor?.saving || editor?.moved;
  return `${reasonId ? `<span class="team-move-note" id="${reasonId}">同一 Bot 没有其他已绑定的群</span>` : ""}
    <button class="btn team-move-action" type="button" data-action="open-team-move" data-team="${esc(team.team_id)}"${disabled ? " disabled" : ""}${reasonId ? ` aria-describedby="${reasonId}"` : ""}>调整登记群</button>`;
}

function teamActions(team) {
  if (state.confirming === team.team_id) {
    return `<div class="confirm" role="group" aria-label="确认删除小队">
      <span class="confirm-text">删除后小队记录和本月签到记录都会清除。</span>
      <button class="btn btn-danger" type="button" data-action="confirm-delete" data-team="${esc(team.team_id)}">确认删除</button>
      <button class="btn btn-quiet" type="button" data-action="cancel-delete">取消</button>
    </div>`;
  }
  const editor = state.teamMove;
  const disabled = editor?.team.team_id === team.team_id && (editor.saving || editor.moved);
  return `<button class="btn btn-danger-quiet" type="button" data-action="delete" data-team="${esc(team.team_id)}"${disabled ? " disabled" : ""}>删除小队</button>`;
}

function syncNote(team) {
  const at = team.synced?.at ? zonedParts(new Date(team.synced.at)) : null;
  if (team.server_team_id) {
    const tail = team.baseline_early ? " · 基准可能偏早" : "";
    return `活动服务器 · 最近同步 ${at ? `${shortDate(at.date)} ${at.time}（北京时间）` : "尚无成功同步"}${tail}`;
  }
  if (!at) return "小队积分（手动记录）";
  return `手动记录：${shortDate(at.date)} ${at.time} 记为 <span class="num">${team.synced.points}</span> 分，此后每次签到 +1`;
}

function syncForm(team) {
  if (team.server_team_id || state.syncing !== team.team_id) return "";
  return `<form class="sync-form" data-team="${esc(team.team_id)}" novalidate>
    <label class="field"><span>活动页上的小队总积分</span>
      <input type="number" min="0" max="10000" step="1" required value="${team.points}" id="sync-input" /></label>
    <button class="btn btn-primary" type="submit">保存</button>
    <button class="btn btn-quiet" type="button" data-action="cancel-sync">取消</button>
    <small class="sync-hint">保存后从此刻起重新累加签到；之前标记的已签不再重复计分。</small>
  </form>`;
}

function renderTeam(team) {
  const collapsed = state.collapsed.teams.has(team.team_id);
  const bodyId = domId("team-body", team.team_id);
  const header = `<span class="team-title">
      <span class="team-name">${esc(team.name || "未命名小队")}</span>
      <span class="team-meta">${team.formation_label ? team.formation_state === "ready" ? `首次确认开队第 <span class="num">${team.day_index}</span> 天` : esc(team.formation_label) : `成行第 <span class="num">${team.day_index}</span> 天`} · ${team.server_team_id ? "已绑定活动队伍" : "手动小队"}</span>
    </span><span class="team-head-side">${statusChip(team)}</span>`;
  return `<article class="team${team.server_team_id ? " server-team" : ""}${team.bound ? "" : " is-unbound"}${collapsed ? " is-collapsed" : ""}" data-team="${esc(team.team_id)}">
    <header class="team-head"><h3 class="card-heading">${collapseHeader("team", team.team_id, team.name || "小队", collapsed, bodyId, header)}</h3></header>
    <div class="team-collapse" id="${esc(bodyId)}"${collapsed ? " hidden" : ""}>
    <div class="team-body">
      <div class="roster-block">
        <p class="block-label">今日签到 ${esc(team.done_today)}/${esc(team.member_count)}</p>
        <ul class="roster" style="--member-count: ${team.members.length || 1}">${team.members.map((member) => memberRow(member, team)).join("")}</ul>
        ${mappingEditor(team)}
      </div>
      <div class="progress-block">
        <div class="points"><span class="points-value">${team.points_known === false ? "—" : team.points}</span><span class="points-unit">分</span>
          <span class="points-note">${syncNote(team)}</span>
          ${state.syncing === team.team_id ? "" : `<button class="btn btn-quiet btn-small" type="button" data-action="sync" data-team="${esc(team.team_id)}" ${state.refreshing.has(team.team_id) ? "disabled" : ""}>${state.refreshing.has(team.team_id) ? "正在刷新…" : team.server_team_id ? "从活动服务器刷新" : "同步积分"}</button>`}</div>
        ${syncForm(team)}
        ${progressCaption(team)}
        ${goalControl(team)}
      </div>
      <section class="reward-block">
        <h4>活动奖品</h4>
        ${renderGifts(team)}
        <div class="reward-row tier-row">
          <div class="reward-row-head"><h5>小队积分档位奖励</h5></div>
          ${renderTiles(team)}
        </div>
      </section>
    </div>
    <footer class="team-foot">
      <div class="team-foot-actions">${teamMoveAction(team)}${teamActions(team)}</div>
      ${teamMoveForm(team)}
    </footer>
    </div>
  </article>`;
}

/** 群卡片整体为折叠按钮，收起后仍显示群信息和统计。 */
function groupHeading(platformId, groupId, name, stats, collapsed = false, bodyId = "") {
  const label = (name || "").trim();
  const header = `${avatar(groupAvatar(groupId), label || groupId, "avatar-square")}
    <span class="group-title">
      <span class="group-name">${label ? esc(label) : `<span class="num">${esc(groupId)}</span>`}</span>
      <span class="group-meta">${label ? `<span class="num">${esc(groupId)}</span> · ` : ""}${esc(platformId)}</span>
    </span>${stats}`;
  return `<header class="group-head"><h2 class="card-heading">${collapseHeader("group", groupKey(platformId, groupId), label || `群 ${groupId}`, collapsed, bodyId, header)}</h2></header>`;
}

/** 群统计：小队数量与今日签到进度，让折叠状态也保留关键信息。 */
function groupStats(teams, personalMembers = []) {
  const total = teams.reduce((sum, team) => sum + team.member_count, 0);
  const signed = teams.reduce((sum, team) => sum + team.done_today, 0);
  const allDone = total > 0 && signed >= total;
  return `<span class="group-stats">
    <span class="group-stat"><span class="num">${teams.length}</span> 支小队</span>
    ${teams.length || !personalMembers.length ? `<span class="group-stat${allDone ? " is-done" : ""}">${personalMembers.length ? "小队" : ""}今日 <span class="num">${signed}</span>/<span class="num">${total}</span> 人已签</span>` : ""}
    ${personalMembers.length ? `<span class="group-stat"><span class="num">${personalMembers.length}</span> 人按个人领取</span>` : ""}
  </span>`;
}
/* 折叠：群、小队和个人卡片各自独立，状态只在本次会话内保留。 */

const ORPHAN_GROUP = "unbound";

const groupKey = (platformId, groupId) => `${platformId}/${groupId}`;
const personalKey = (group, owner) => JSON.stringify([group, String(owner)]);
const activityOwnerKey = (platform, team, owner) => JSON.stringify([platform, String(team), String(owner)]);

/** 折叠控件引用的元素 id：保留安全字符，并附上短哈希避免中文名被清理后重名。 */
function domId(prefix, value) {
  const raw = String(value);
  let hash = 0;
  for (let index = 0; index < raw.length; index += 1) {
    hash = (hash * 31 + raw.charCodeAt(index)) >>> 0;
  }
  return `${prefix}-${hash.toString(36)}-${raw.replace(/[^A-Za-z0-9_-]+/g, "-")}`;
}

function collapseHeader(kind, key, label, collapsed, controls, content) {
  return `<button class="card-toggle ${kind}-toggle" type="button" data-action="toggle-${kind}" data-${kind}-key="${esc(key)}" aria-expanded="${collapsed ? "false" : "true"}" aria-controls="${esc(controls)}" aria-label="${collapsed ? "展开" : "收起"}${esc(label)}">${content}<span class="collapse-indicator" aria-hidden="true"><span class="collapse-toggle-text">${collapsed ? "展开" : "收起"}</span><svg class="collapse-chevron" viewBox="0 0 24 24"><path d="m6 9.5 6 6 6-6"/></svg></span></button>`;
}

/** 群卡片顺序与 renderTeams 一致：先按绑定顺序，再补上已解绑的群。 */
function groupSections() {
  const ov = state.overview;
  const teams = ov.teams;
  const representedOwners = new Set();
  for (const team of teams) {
    if (!team.bound || !team.server_team_id) continue;
    for (const member of team.members) {
      if (member.uid) representedOwners.add(activityOwnerKey(team.platform_id, team.server_team_id, member.uid));
    }
  }
  const sections = ov.bindings.map((binding) => ({
    key: groupKey(binding.platform_id, binding.group_id),
    platform_id: binding.platform_id,
    group_id: binding.group_id,
    name: binding.group_name,
    personal_members: (binding.personal_members || []).filter((owner) =>
      !representedOwners.has(activityOwnerKey(binding.platform_id, owner.team_id, owner.owner_qq))),
    teams: teams.filter((team) => team.platform_id === binding.platform_id && team.group_id === binding.group_id),
  }));
  const orphans = teams.filter((team) => !team.bound);
  if (orphans.length) {
    sections.push({
      key: ORPHAN_GROUP, orphan: true, platform_id: "", group_id: "", name: "", teams: orphans,
    });
  }
  return sections;
}

/** 群卡片搜索：已绑定群按群名或群号匹配；已解绑群没有群号，退回按小队名匹配。 */
function groupMatchesSearch(section, keyword) {
  if (!keyword) return true;
  if (section.orphan) {
    return section.teams.some((team) => String(team.name || "").toLowerCase().includes(keyword));
  }
  return [section.name, section.group_id]
    .some((value) => String(value ?? "").toLowerCase().includes(keyword));
}

/** 首次展开第一个有内容的群及其首张卡片，新出现的群和卡片默认收起。 */
function syncCollapse() {
  if (!state.overview) return;
  const sections = groupSections();
  const anchorIndex = sections.findIndex((section) => section.teams.length || section.personal_members?.length);
  const anchorGroup = anchorIndex >= 0 ? sections[anchorIndex].key : null;
  const anchorTeam = anchorIndex >= 0 ? sections[anchorIndex].teams[0]?.team_id : null;
  const anchorPersonal = anchorIndex >= 0 && !anchorTeam && sections[anchorIndex].personal_members?.length
    ? personalKey(anchorGroup, sections[anchorIndex].personal_members[0].owner_qq) : null;
  const first = !state.collapseSeeded;
  for (const section of sections) {
    if (!state.knownGroups.has(section.key)) {
      state.knownGroups.add(section.key);
      if (!(first && section.key === anchorGroup)) state.collapsed.groups.add(section.key);
    }
    for (const team of section.teams) {
      if (state.knownTeams.has(team.team_id)) continue;
      state.knownTeams.add(team.team_id);
      if (!(first && team.team_id === anchorTeam)) state.collapsed.teams.add(team.team_id);
    }
    for (const member of section.personal_members || []) {
      const key = personalKey(section.key, member.owner_qq);
      if (state.knownPersonal.has(key)) continue;
      state.knownPersonal.add(key);
      if (!(first && key === anchorPersonal)) state.collapsed.personal.add(key);
    }
  }
  state.collapseSeeded = true;
}

function setAllCollapsed(collapsed) {
  if (!state.overview) return;
  const sections = groupSections();
  state.collapsed.groups = collapsed ? new Set(sections.map((section) => section.key)) : new Set();
  state.collapsed.teams = collapsed
    ? new Set(sections.flatMap((section) => section.teams).map((team) => team.team_id))
    : new Set();
  state.collapsed.personal = collapsed
    ? new Set(sections.flatMap((section) => (section.personal_members || []).map((member) => personalKey(section.key, member.owner_qq))))
    : new Set();
}

function unregisteredTeams() {
  return state.overview.unregistered_teams || [];
}

const teamRegisterTargetKey = ({ platform_id, group_id }) => JSON.stringify([platform_id, group_id]);

function teamRegisterTargets(candidate) {
  const targets = new Map();
  for (const binding of state.overview.bindings) {
    if (candidate.platform_ids.includes(binding.platform_id)) {
      targets.set(teamRegisterTargetKey(binding), binding);
    }
  }
  return targets;
}

function renderTeamRegisterForm(candidate, editor, targets) {
  const id = candidate.server_team_id;
  const attrs = `class="team-register-form" data-official-team="${esc(id)}" aria-label="登记并挂靠" tabindex="-1" aria-busy="${editor.saving}"`;
  const disabled = editor.saving ? " disabled" : "";
  const error = editor.error ? `<p class="form-error" role="alert">${esc(editor.error)}</p>` : "";
  if (editor.registeredId) {
    return `<form ${attrs}>
      ${error}
      <div class="team-move-controls"><button class="btn btn-quiet" type="submit"${disabled}>${editor.saving ? `${SPINNER}正在刷新…` : "重新加载小队"}</button></div>
    </form>`;
  }
  const hint = domId("team-register-hint", id);
  const selected = targets.has(editor.target) ? editor.target : "";
  return `<form ${attrs}>
    <p id="${hint}">只登记已存在的官方小队，不会创建官方小队，也不会改动个人提醒订阅。</p>
    <div class="team-move-controls">
      <label class="field"><span>登记群</span>
        <select name="target" aria-describedby="${hint}" required${disabled}>
          <option value="" disabled${selected ? "" : " selected"}>选择登记群</option>
          ${Array.from(targets, ([key, binding]) => {
            const label = teamGroupLabel(binding.group_id, binding.group_name);
            const bot = candidate.platform_ids.length > 1 ? ` · Bot ${binding.platform_id}` : "";
            return `<option value="${esc(key)}"${key === selected ? " selected" : ""}>${esc(label + bot)}</option>`;
          }).join("")}
        </select>
      </label>
      <button class="btn btn-primary" type="submit"${editor.saving || !selected ? " disabled" : ""}>${editor.saving ? `${SPINNER}正在登记…` : "确认登记"}</button>
      <button class="btn btn-quiet" type="button" data-action="cancel-team-register"${disabled}>取消</button>
    </div>
    ${!targets.size ? '<p class="section-note">此小队暂无可选的已绑定群。</p>' : ""}
    ${error}
  </form>`;
}

function renderUnregisteredTeams() {
  const current = unregisteredTeams();
  const editor = state.teamRegister;
  // 即使别的操作先刷新了概览，也保留已提交登记的刷新入口。
  const candidates = (editor?.saving || editor?.registeredId)
    && !current.some((candidate) => candidate.server_team_id === editor.candidate.server_team_id)
    ? [...current, editor.candidate]
    : current;
  if (!candidates.length) return "";
  const rows = candidates.map((candidate) => {
    const id = candidate.server_team_id;
    const targets = teamRegisterTargets(candidate);
    const editing = editor?.candidate.server_team_id === id;
    const disabled = !targets.size || editor?.saving || editor?.registeredId;
    return `<li class="team-register-row" data-official-team="${esc(id)}">
      <div class="team-register-head">
        <div class="team-register-info">
          <h3>${esc(candidate.name || "未命名小队")}</h3>
          <p class="section-note">可用凭证：<span class="num">${esc(candidate.credential_count)}</span> 份 · 小队编号 <span class="num">${esc(id)}</span></p>
          ${candidate.member_labels?.length ? `<p class="section-note">凭证成员：${esc(candidate.member_labels.join("、"))}</p>` : ""}
        </div>
        ${editing ? "" : `<button class="btn btn-quiet" type="button" data-action="open-team-register" data-official-team="${esc(id)}"${disabled ? " disabled" : ""}>登记并挂靠</button>`}
      </div>
      ${editing ? renderTeamRegisterForm(candidate, editor, targets) : ""}
    </li>`;
  }).join("");
  return `<section class="team-register" aria-labelledby="team-register-heading">
    <h2 class="section-title" id="team-register-heading">待登记小队</h2>
    <ul class="team-register-list">${rows}</ul>
  </section>`;
}

function renderTeams() {
  const ov = state.overview;
  const container = $("teams-content");
  $("teams-loading").hidden = true;
  container.hidden = false;
  const searchBar = $("teams-search-bar");
  const pending = renderUnregisteredTeams();
  if (searchBar) searchBar.hidden = !ov.bindings.length;
  if (!ov.bindings.length) {
    $("teams-bar").hidden = true;
    $("teams-hint").hidden = true;
    container.innerHTML = `${pending}<div class="empty">
      <h2>还没有绑定任何群</h2>
      <p>插件现在在所有群里都不响应。先选择 Bot 和它所在的群；绑定后群内即可使用“超核凭证 登录”“超核小队 建队”等命令和提醒，Bot 管理员也可在群内发送“超核功能 开启 / 超核功能 关闭”绑定或解除绑定。</p>
      <button class="btn btn-primary" type="button" data-goto="bindings">去绑定</button>
    </div>`;
    return;
  }
  syncCollapse();
  const teams = ov.teams;
  const signed = teams.reduce((sum, team) => sum + (team.bound ? team.done_today : 0), 0);
  const total = teams.reduce((sum, team) => sum + (team.bound ? team.member_count : 0), 0);
  const pOn = ov.settings?.private_login_enabled !== false;
  const gOn = ov.settings?.group_login_enabled !== false;
  const loginHint = pOn && gOn
    ? "先在群里或私聊 Bot 发送“超核凭证 登录”"
    : gOn ? "先在群里发送“超核凭证 登录”"
    : pOn ? "先私聊 Bot 发送“超核凭证 登录”"
    : "先在管理页面录入凭证";
  const keyword = state.teamSearch.trim().toLowerCase();
  const groups = groupSections();
  const matched = groups.filter((section) => groupMatchesSearch(section, keyword));
  const sections = matched.map((section) => {
    const collapsed = state.collapsed.groups.has(section.key);
    const bodyId = domId("group-body", section.key);
    if (section.orphan) {
      const header = `<span class="group-title"><span class="group-name">已解除绑定的群</span>
        <span class="group-meta">这些小队的群已解除绑定，插件在那里静默；数据保留到月底。</span></span>
        <span class="group-stats"><span class="group-stat"><span class="num">${section.teams.length}</span> 支小队</span><span class="group-stat">已解绑</span></span>`;
      return `<section class="group group-orphans${collapsed ? " is-collapsed" : ""}">
      <header class="group-head"><h2 class="card-heading">${collapseHeader("group", section.key, "已解除绑定的群", collapsed, bodyId, header)}</h2></header>
      <div class="group-collapse" id="${esc(bodyId)}"${collapsed ? " hidden" : ""}>${section.teams.map(renderTeam).join("")}</div>
    </section>`;
    }
    const body = section.teams.map(renderTeam).join("") + renderPersonalMembers(section.personal_members, section.key)
      || `<p class="group-empty">这个群还没有小队或个人领取成员。${loginHint}，再在群里发送“超核小队 建队”；未对应的活动队员可由管理员对应群成员。</p>`;
    return `<section class="group${collapsed ? " is-collapsed" : ""}">${groupHeading(section.platform_id, section.group_id, section.name, groupStats(section.teams, section.personal_members), collapsed, bodyId)}<div class="group-collapse" id="${esc(bodyId)}"${collapsed ? " hidden" : ""}>${body}</div></section>`;
  });
  const groupCount = groups.length;
  const teamCount = teams.filter((team) => team.bound).length;
  const personalCount = groups.reduce((count, section) => count + (section.personal_members?.length || 0), 0);
  const allTeams = groups.flatMap((section) => section.teams);
  const allPersonal = groups.flatMap((section) => (section.personal_members || []).map((member) => personalKey(section.key, member.owner_qq)));
  const allExpanded = !groups.some((section) => state.collapsed.groups.has(section.key))
    && !allTeams.some((team) => state.collapsed.teams.has(team.team_id))
    && !allPersonal.some((key) => state.collapsed.personal.has(key));
  const allCollapsed = groups.every((section) => state.collapsed.groups.has(section.key))
    && allTeams.every((team) => state.collapsed.teams.has(team.team_id))
    && allPersonal.every((key) => state.collapsed.personal.has(key));
  // 搜索时提示命中数量，否则只写总群数；两种情况下都不改一键展开/折叠的范围。
  const hint = keyword
    ? `匹配 <span class="num">${matched.length}</span>/<span class="num">${groupCount}</span> 个群（按群名或群号搜索），点击群卡片或小队、个人卡片的标题即可展开或收起。`
    : `共 <span class="num">${groupCount}</span> 个群，点击群卡片或小队、个人卡片的标题即可展开或收起。`;
  const body = matched.length
    ? sections.join("")
    : `<p class="list-empty">没有匹配“${esc(state.teamSearch.trim())}”的群。</p>`;
  // 顶部统计、折叠按钮与搜索框是固定节点，只更新内容，避免输入时被整段替换掉。
  $("teams-summary").innerHTML = `${personalCount ? "小队" : ""}今日 <span class="num">${signed}</span>/<span class="num">${total}</span> 人已签 · <span class="num">${teamCount}</span> 支小队${personalCount ? ` · <span class="num">${personalCount}</span> 人按个人领取` : ""}`;
  $("teams-expand-all").disabled = allExpanded;
  $("teams-collapse-all").disabled = allCollapsed;
  $("teams-bar").hidden = false;
  $("teams-hint").innerHTML = hint;
  $("teams-hint").hidden = false;
  container.innerHTML = pending + body;
}

function focusTeamCard(teamId, selector, preventScroll = false) {
  $("teams-content").querySelector(`article[data-team="${cssAttr(teamId)}"] ${selector}`)?.focus({ preventScroll });
}

function revealTeamCard(teamId, platform, group) {
  const destination = state.overview.bindings.find((binding) =>
    binding.platform_id === platform && binding.group_id === group);
  if (!destination || !state.overview.teams.some((team) =>
    team.team_id === teamId && team.bound && team.platform_id === platform && team.group_id === group)) return false;
  syncCollapse();
  state.collapsed.groups.delete(groupKey(platform, group));
  state.collapsed.teams.delete(teamId);
  if (!groupMatchesSearch({ name: destination.group_name, group_id: group }, state.teamSearch.trim().toLowerCase())) {
    state.teamSearch = "";
    $("teams-search").value = "";
  }
  return true;
}

function focusTeamRegister(id, selector, preventScroll = false) {
  $("teams-content").querySelector(`li[data-official-team="${cssAttr(id)}"] ${selector}`)?.focus({ preventScroll });
}

function teamRegisterHasFocus(id) {
  return state.activeTab === "teams" && (
    document.activeElement === document.body
    || document.activeElement?.closest?.(".team-register-form")?.dataset.officialTeam === id
  );
}

function openTeamRegister(id) {
  const editor = state.teamRegister;
  if (editor?.saving || editor?.registeredId) return;
  const candidate = unregisteredTeams().find((item) => item.server_team_id === id);
  if (!candidate || !teamRegisterTargets(candidate).size) return;
  state.teamRegister = { candidate, target: "", saving: false, registeredId: "", error: "" };
  renderTeams();
  focusTeamRegister(id, ".team-register-form select");
}

function cancelTeamRegister() {
  const editor = state.teamRegister;
  if (!editor || editor.saving || editor.registeredId) return;
  state.teamRegister = null;
  renderTeams();
  focusTeamRegister(editor.candidate.server_team_id, '[data-action="open-team-register"]');
}

async function saveTeamRegister(form) {
  const editor = state.teamRegister;
  const id = editor?.candidate.server_team_id;
  if (!editor || id !== form.dataset.officialTeam || editor.saving) return;
  if (!editor.registeredId) {
    const candidate = unregisteredTeams().find((item) => item.server_team_id === id);
    editor.target = form.elements.target.value;
    const binding = candidate && teamRegisterTargets(candidate).get(editor.target);
    if (!binding) return;
    const { platform_id, group_id } = binding;
    editor.destination = { platform_id, group_id };
  }
  editor.saving = true;
  editor.error = "";
  const hadFocus = teamRegisterHasFocus(id);
  renderTeams();
  if (hadFocus) focusTeamRegister(id, ".team-register-form", true);

  if (!editor.registeredId) {
    try {
      const result = await bridge.apiPost("panel/teams/register", { server_team_id: id, ...editor.destination });
      if (result?.registered !== true || !result.team_id) throw new Error("未收到登记确认，请核对小队列表后再试");
      editor.registeredId = result.team_id;
    } catch (error) {
      editor.saving = false;
      editor.error = `登记未确认：${error.message || "请稍后重试"}`;
      const restoreFocus = teamRegisterHasFocus(id);
      renderTeams();
      if (restoreFocus) focusTeamRegister(id, ".team-register-form select", true);
      return;
    }
  }

  try {
    await loadOverview();
  } catch {
    editor.saving = false;
    editor.error = "小队已登记，但未能刷新小队列表。请重新加载小队，无需再次登记。";
    const restoreFocus = teamRegisterHasFocus(id);
    renderTeams();
    if (restoreFocus) focusTeamRegister(id, '.team-register-form button[type="submit"]', true);
    return;
  }

  const restoreFocus = teamRegisterHasFocus(id);
  const { platform_id, group_id } = editor.destination;
  state.teamRegister = null;
  const revealed = revealTeamCard(editor.registeredId, platform_id, group_id);
  renderTeams();
  renderBindingTable();
  if (revealed && restoreFocus) focusTeamCard(editor.registeredId, '[data-action="toggle-team"]');
  showToast("小队已登记并挂靠");
}

function openTeamMove(id) {
  const editor = state.teamMove;
  if (editor?.saving || editor?.moved) return;
  const team = state.overview.teams.find((item) => item.team_id === id);
  if (!team || !state.overview.bindings.some((binding) => canMoveTeamTo(team, binding))) return;
  if (editor?.team.team_id !== id) {
    state.teamMove = { team, groupId: "", saving: false, moved: false, error: "" };
    if (state.confirming === id) state.confirming = null;
    renderTeams();
  }
  focusTeamCard(id, ".team-move-form select");
}

function cancelTeamMove() {
  const editor = state.teamMove;
  if (!editor || editor.saving || editor.moved) return;
  state.teamMove = null;
  renderTeams();
  focusTeamCard(editor.team.team_id, '[data-action="open-team-move"]');
}

function teamMoveHasFocus(teamId) {
  return state.activeTab === "teams" && (
    document.activeElement === document.body
    || document.activeElement?.closest?.(".team-move-form")?.dataset.team === teamId
  );
}

async function saveTeamMove(form) {
  const editor = state.teamMove;
  const team = editor?.team;
  if (!team || team.team_id !== form.dataset.team || editor.saving) return;
  if (!editor.moved) {
    editor.groupId = form.elements.group_id.value;
    if (!state.overview.bindings.some((binding) =>
      binding.group_id === editor.groupId && canMoveTeamTo(team, binding))) return;
  }
  editor.saving = true;
  editor.error = "";
  const hadFocus = teamMoveHasFocus(team.team_id);
  renderTeams();
  if (hadFocus) focusTeamCard(team.team_id, ".team-move-form", true);

  if (!editor.moved) {
    try {
      const result = await bridge.apiPost(`panel/teams/${encodeURIComponent(team.team_id)}/group`, {
        from_group_id: team.group_id, group_id: editor.groupId,
      });
      if (result?.moved !== true) throw new Error("未收到迁移确认，请核对登记群后再试");
      editor.moved = true;
    } catch (error) {
      editor.saving = false;
      editor.error = `迁移未确认：${error.message || "请稍后重试"}`;
      const restoreFocus = teamMoveHasFocus(team.team_id);
      renderTeams();
      if (restoreFocus) focusTeamCard(team.team_id, ".team-move-form select", true);
      return;
    }
  }

  try {
    await loadOverview();
  } catch {
    editor.saving = false;
    editor.error = "小队已迁移，但未能刷新小队列表。请重新加载小队，无需再次迁移。";
    const restoreFocus = teamMoveHasFocus(team.team_id);
    renderTeams();
    if (restoreFocus) focusTeamCard(team.team_id, '.team-move-form button[type="submit"]', true);
    showToast(editor.error, "warn");
    return;
  }

  const restoreFocus = teamMoveHasFocus(team.team_id);
  state.teamMove = null;
  const relocated = revealTeamCard(team.team_id, team.platform_id, editor.groupId);
  renderTeams();
  renderBindingTable();
  if (relocated && restoreFocus) focusTeamCard(team.team_id, '[data-action="toggle-team"]');
  showToast("小队登记群已调整");
}

/* ------------------------------------------------------------------ 绑定 */

const BOT_STATUS = {
  running: ["在线", "ok"], connected: ["在线", "ok"], pending: ["连接中", "warn"],
  error: ["异常", "bad"], stopped: ["已停止", "bad"],
};

function renderBots() {
  const list = $("bot-list");
  if (!state.bots.length) {
    list.innerHTML = '<li class="list-empty">没有找到 OneBot（aiocqhttp）平台实例。先在 AstrBot 里接入 Bot。</li>';
    return;
  }
  list.innerHTML = state.bots.map((bot) => {
    const [label, tone] = BOT_STATUS[String(bot.status).toLowerCase()] || [bot.status || "未知", "warn"];
    const count = boundGroupIds(bot.platform_id).size;
    const selected = bot.platform_id === state.selectedBot;
    return `<li class="bot${selected ? " is-selected" : ""}" role="option" aria-selected="${selected}" tabindex="0" data-bot="${esc(bot.platform_id)}">
      ${avatar(qqAvatar(bot.self_id), bot.nickname || bot.platform_id)}
      <span class="bot-text">
        <span class="bot-name">${esc(bot.nickname || bot.platform_id)}</span>
        <span class="bot-meta">${esc(bot.platform_id)}${bot.self_id ? ` · <span class="num">${esc(bot.self_id)}</span>` : ""}</span>
      </span>
      <span class="bot-side">
        <span class="status status-${tone}">${ICONS.dot}${esc(label)}</span>
        <span class="bot-count">${count ? `已绑定 <span class="num">${count}</span> 个群` : "未绑定"}</span>
      </span>
    </li>`;
  }).join("");
}

function draftDiff() {
  const original = boundGroupIds(state.selectedBot);
  const added = [...state.draft].filter((id) => !original.has(id));
  const removed = [...original].filter((id) => !state.draft.has(id));
  return { added, removed };
}

function renderPickerStatus() {
  const { added, removed } = state.selectedBot ? draftDiff() : { added: [], removed: [] };
  const dirty = added.length + removed.length > 0;
  $("picker-save").disabled = !dirty;
  $("picker-reset").disabled = !dirty;
  $("picker-status").innerHTML = dirty
    ? `未保存：新增 <span class="num">${added.length}</span> · 移除 <span class="num">${removed.length}</span>`
    : `已绑定 <span class="num">${state.draft?.size || 0}</span> 个群`;
}

function renderGroups() {
  const list = $("group-list");
  const bot = state.bots.find((item) => item.platform_id === state.selectedBot);
  $("groups-title").textContent = bot ? `${bot.nickname || bot.platform_id} 所在的群` : "群聊";
  renderPickerStatus();
  if (!state.selectedBot) {
    list.innerHTML = '<p class="list-empty">先在左侧选择一个 Bot。</p>';
    return;
  }
  const entry = state.groups[state.selectedBot];
  if (!entry || entry.status === "loading") {
    list.innerHTML = '<div class="group-skeleton"><div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div></div>';
    return;
  }
  if (entry.status === "error") {
    list.innerHTML = `<div class="list-error">${ICONS.alert}<span>${esc(entry.error)}。Bot 可能离线或响应超时。</span>
      <button class="btn btn-quiet" type="button" data-action="reload-groups">重试</button></div>`;
    return;
  }
  const keyword = state.search.trim().toLowerCase();
  const original = boundGroupIds(state.selectedBot);
  const items = entry.items.filter((group) => !keyword
    || group.group_name.toLowerCase().includes(keyword) || group.group_id.includes(keyword));
  if (!items.length) {
    list.innerHTML = keyword
      ? `<p class="list-empty">没有匹配“${esc(state.search)}”的群。</p>`
      : '<p class="list-empty">这个 Bot 还没有加入任何群。</p>';
    return;
  }
  items.sort((a, b) => Number(original.has(b.group_id)) - Number(original.has(a.group_id)));
  list.innerHTML = `<ul class="groups">${items.map((group) => {
    const checked = state.draft.has(group.group_id);
    return `<li><label class="group-option${checked ? " is-checked" : ""}">
      <input type="checkbox" data-group="${esc(group.group_id)}" ${checked ? "checked" : ""}>
      ${avatar(groupAvatar(group.group_id), group.group_name || group.group_id, "avatar-square")}
      <span class="group-option-text">
        <span class="group-option-name">${esc(group.group_name || `群 ${group.group_id}`)}</span>
        <span class="group-option-meta"><span class="num">${esc(group.group_id)}</span>${group.member_count != null ? ` · <span class="num">${group.member_count}</span> 人` : ""}</span>
      </span>
      ${original.has(group.group_id) ? '<span class="tag">已绑定</span>' : ""}
    </label></li>`;
  }).join("")}</ul>`;
}

function renderBindingTable() {
  const container = $("binding-table");
  const rows = state.overview.bindings;
  if (!rows.length) {
    container.innerHTML = '<p class="list-empty">还没有绑定任何群。</p>';
    return;
  }
  container.innerHTML = `<table class="bindings">
    <thead><tr><th scope="col">群</th><th scope="col">Bot</th><th scope="col" class="cell-num">小队</th><th scope="col"><span class="visually-hidden">操作</span></th></tr></thead>
    <tbody>${rows.map((row) => {
      const ids = `data-platform="${esc(row.platform_id)}" data-gid="${esc(row.group_id)}"`;
      const confirming = state.confirming === `unbind:${row.platform_id}/${row.group_id}`;
      const action = confirming
        ? `<div class="confirm"><span class="confirm-text">解除后插件在这个群静默。</span>
            <button class="btn btn-danger" type="button" data-action="confirm-unbind" ${ids}>解除绑定</button>
            <button class="btn btn-quiet" type="button" data-action="cancel-delete">取消</button></div>`
        : `<button class="btn btn-danger-quiet" type="button" data-action="unbind" ${ids}>解除绑定</button>`;
      return `<tr>
        <td><span class="cell-group">${avatar(groupAvatar(row.group_id), row.group_name || row.group_id, "avatar-square")}
          <span><span class="cell-title">${row.group_name ? esc(row.group_name) : `<span class="num">${esc(row.group_id)}</span>`}</span>${row.group_name ? `<span class="cell-sub num">${esc(row.group_id)}</span>` : ""}</span></span></td>
        <td>${esc(row.platform_id)}</td>
        <td class="cell-num num">${row.team_count}</td>
        <td class="cell-action">${action}</td>
      </tr>`;
    }).join("")}</tbody></table>`;
}

async function saveBindings(bindings, message) {
  try {
    await bridge.apiPost("panel/bindings", { bindings });
    await loadOverview();
    resetDraft();
    state.confirming = null;
    renderAll();
    showToast(message);
  } catch (error) {
    showToast(error.message || "保存失败", "bad");
  }
}

function currentBindings() {
  return state.overview.bindings.map(({ platform_id, group_id }) => ({
    platform_id,
    group_id,
  }));
}

/* ------------------------------------------------------------------ 凭证 */

const FALLBACK_SUPERCORE_REWARD_TASKS = [
  { id: "daily_login_reward", label: "每日登录礼", default_time: "global" },
  { id: "daily_task", label: "每日分享礼", default_time: "global" },
  { id: "login_streak_reward", label: "累登礼", default_time: "global" },
  { id: "daily_spend_reward", label: "每日消费礼", default_time: "" },
  { id: "spend_streak_reward", label: "累充礼", default_time: "" },
];
const credentials = {
  rows: null,
  consent: "",
  rewardTasks: FALLBACK_SUPERCORE_REWARD_TASKS,
  loading: false,
  saving: false,
  deleting: false,
  relogging: false,
  // 按用户名或 QQ/微信号过滤凭证列表。
  search: "",
  savingRewards: new Set(),
  rewardErrors: new Map(),
};
function clearCredentialInput() {
  $("credential-content").value = "";
  $("credential-owner").value = "";
  $("credential-confirmed").checked = false;
  $("credential-save").disabled = true;
}

function closeCredentialForm() {
  clearCredentialInput();
  $("credential-form").hidden = true;
  $("credentials-open").setAttribute("aria-expanded", "false");
  $("credential-error").textContent = "";
}

function credentialTime(value) {
  if (!value) return "尚无成功使用记录";
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "时间不可用";
  const parts = zonedParts(date);
  return `${parts.date} ${parts.time}`;
}

function claimModeCell(row) {
  const mode = row.claim_mode || (row.team_id != null && row.team_id !== "" ? "personal" : row.verified === true ? "no_team" : "inactive");
  if (mode === "team") {
    return `<span class="credential-mode-badge is-team" title="每日签到随已登记小队执行；超核专属奖励仍按个人时刻领取">${ICONS.people}<span>按小队领取</span></span>`;
  }
  if (mode === "personal") {
    const group = row.delivery_group_name || row.delivery_group_id || "";
    const sub = group ? `<span class="cell-sub">投递群：${esc(group)}</span>` : "";
    return `<span class="credential-mode-badge is-personal" title="未纳入已登记小队，按本人凭证独立领取">${ICONS.person}<span>按个人领取</span></span>${sub}`;
  }
  if (mode === "no_team") {
    const group = row.delivery_group_name || row.delivery_group_id || "";
    const sub = group ? `<span class="cell-sub">来源群：${esc(group)}</span>` : "";
    return `<span class="credential-mode-badge is-no-team" title="尚未加入活动小队，仅执行超核专属奖励；加入小队后自动切换">${ICONS.person}<span>无小队</span></span>${sub}`;
  }
  return `<span class="credential-mode-badge is-inactive" title="尚不满足普通自动领取前提，请检查凭证、小队关联与投递群">${ICONS.alert}<span>未满足领取条件</span></span>`;
}

function claimEntryFor(rowOrOwner) {
  if (rowOrOwner && typeof rowOrOwner === "object" && rowOrOwner.today_claim) {
    return rowOrOwner.today_claim;
  }
  const owner = typeof rowOrOwner === "object"
    ? String(rowOrOwner?.owner_qq || "")
    : String(rowOrOwner || "");
  const ledger = state.overview?.owner_claims || state.overview?.silent_claims || {};
  return ledger[owner];
}

function claimStatusText(rowOrOwner) {
  const entry = claimEntryFor(rowOrOwner);
  if (!entry) return "今日未尝试";
  const map = {
    pending: "领取中",
    claimed: "已领取",
    already: MONTHLY_TASK_IDS.has(entry.task) ? "此前已领" : "今日已领",
    not_logged_in: "尚未登录游戏",
    invalid_credential: "凭证失效",
    unconfirmed: "未确认",
    failed: "失败",
    no_credential: "无可用凭证",
    no_role: "未找到角色",
    recent_role_unavailable: "角色服务未返回角色",
    ineligible: "不符合条件",
    not_supercore: "仅限超核",
  };
  return map[entry.status] || "未知";
}

function claimStatusClass(rowOrOwner) {
  const entry = claimEntryFor(rowOrOwner);
  if (!entry) return "";
  if (entry.status === "claimed" || entry.status === "already") return "status status-ok";
  if (entry.status === "invalid_credential" || entry.status === "failed") return "status status-bad";
  return "";
}

function supercoreStatusBadge(row) {
  const status = row.supercore_status || "unknown";
  if (status === "supercore") {
    const tip = row.supercore_tooltip || "超核玩家";
    return `<span class="credential-supercore-badge is-supercore" title="${esc(tip)}">${ICONS.shield}<span>超核</span></span>`;
  }
  return `<span class="credential-identity-note">${status === "non_supercore" ? "非超核" : "身份待检测"}</span>`;
}

function credentialStatus(kind, text, title = text) {
  const icon = kind === "ok" ? ICONS.check : kind === "bad" ? ICONS.close : kind === "warn" ? ICONS.alert : ICONS.dot;
  return `<span class="credential-status is-${kind}" title="${esc(title)}"><span class="credential-status-icon">${icon}</span><span>${esc(text)}</span></span>`;
}

function credentialClaimStatus(row) {
  const entry = claimEntryFor(row);
  const status = entry?.status;
  const kind = ["claimed", "already"].includes(status) ? "ok"
    : ["failed", "invalid_credential", "no_credential"].includes(status) ? "bad"
      : status && status !== "pending" ? "warn" : "muted";
  return credentialStatus(kind, claimStatusText(row), `今日签到领取：${claimStatusText(row)}`);
}

function credentialRewardTimesCell(row) {
  const owner = String(row.owner_qq || "");
  const platform = String(row.platform_id || row.delivery_platform_id || "");
  const status = row.supercore_status || "unknown";
  const isNonSupercore = status === "non_supercore";
  const times = row.supercore_reward_times || {};
  const tasks = Array.isArray(credentials.rewardTasks) && credentials.rewardTasks.length
    ? credentials.rewardTasks
    : FALLBACK_SUPERCORE_REWARD_TASKS;
  const busy = credentials.savingRewards.has(owner);
  const err = credentials.rewardErrors.get(owner) || "";
  const items = tasks.map((task) => {
    const rawVal = times[task.id] !== undefined
      ? String(times[task.id] || "")
      : (status === "supercore" ? String(task.default_time || "") : "");
    const followsGlobal = rawVal === "global";
    const disabled = busy || isNonSupercore || credentials.loading || credentials.relogging || !credentials.consent;
    const id = `reward-${encodeURIComponent(owner)}-${task.id}`;
    return `<div class="credential-reward-field${rawVal ? " is-enabled" : ""}">
      <label class="credential-reward-label" for="${esc(id)}">${esc(task.label)}</label>
      <input id="${esc(id)}" type="time" step="60" class="credential-reward-input" tabindex="-1"
        data-reward-task="${esc(task.id)}" data-reward-label="${esc(task.label)}" data-owner="${esc(owner)}" data-platform="${esc(platform)}"
        data-empty-label="已关闭" data-clear-label="关闭自动领取" data-done-label="应用时刻" data-floating="true"
        data-follow-global="true" data-reward-mode="${followsGlobal ? "global" : "custom"}"
        value="${followsGlobal ? "" : esc(rawVal)}" ${disabled ? "disabled" : ""} />
    </div>`;
  }).join("");
  const note = busy ? "正在应用更改…" : isNonSupercore ? "非超核，自动领取已暂停"
    : status === "unknown" ? "可预设时刻，跟随全局需确认超核身份" : "北京时间 · 个人时刻优先，可跟随全局或关闭";
  return `<div class="credential-rewards" data-reward-owner="${esc(owner)}" aria-busy="${busy}">
    <div class="credential-rewards-grid">${items}</div>
    <small class="credential-reward-note${isNonSupercore ? " is-paused" : ""}" role="status">${esc(note)}</small>
    ${err ? `<span class="form-error credential-reward-error" role="alert">${esc(err)}</span>` : ""}
  </div>`;
}

function credentialSettingsCell(row) {
  const owner = String(row.owner_qq || "");
  const platform = String(row.platform_id || row.delivery_platform_id || "");
  const busy = credentials.savingRewards.has(owner);
  const disabled = busy || credentials.loading || credentials.saving || credentials.deleting || credentials.relogging || !credentials.consent;
  const id = `credential-paid-${encodeURIComponent(owner)}`;
  return `<div class="credential-claim-settings" aria-busy="${busy}">
    <div class="credential-paid">
      <span class="credential-settings-heading">普通自动签到</span>
      <div class="credential-paid-row">
        <span class="credential-paid-title">小队消费签到</span>
        <span class="notify-help">
          <button class="notify-help-button" type="button" data-credential-paid-help aria-label="小队消费签到说明" aria-expanded="false" aria-controls="${esc(id)}-help" aria-describedby="${esc(id)}-help">?</button>
          <span class="notify-help-popover" id="${esc(id)}-help" role="tooltip" hidden>默认关闭。开启后，普通自动签到和普通兜底均启用时在兜底时刻尝试；兜底时刻留空时改为当天最后一个普通自动领取时刻。关闭普通兜底但保留兜底时刻时不会自动尝试。关闭不影响手动代领；此项为小队积分，与超核专属每日消费礼无关。</span>
        </span>
        <button id="${esc(id)}" class="switch credential-paid-switch" type="button" role="switch" aria-label="${esc(row.nickname || owner)}的小队消费签到" aria-checked="${row.paid_checkin === true}" data-credential-paid data-owner="${esc(owner)}" data-platform="${esc(platform)}" ${disabled ? "disabled" : ""}>
          <span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span><span class="switch-label">${row.paid_checkin === true ? "已开启" : "已关闭"}</span>
        </button>
      </div>
      <small class="credential-reward-note">消费满 10 元领小队积分 2 分</small>
    </div>
    <div class="credential-exclusive"><span class="credential-settings-heading">超核专属奖励</span>${credentialRewardTimesCell(row)}</div>
  </div>`;
}

function enhanceCredentialRewardPickers(container) {
  container.querySelectorAll?.("input[data-reward-task]").forEach((input) => {
    createTimePicker(input, `${input.dataset.rewardLabel}领取时刻`);
  });
}

function syncCredentialRewards(owner, focusId = "") {
  const row = (credentials.rows || []).find((item) => String(item.owner_qq) === owner);
  const cell = $("credentials-list").querySelector(`[data-owner-row="${cssAttr(owner)}"] .credential-rewards-cell`);
  if (!row || !cell) return;
  const restoreFocus = focusId && (cell.contains(document.activeElement) || document.activeElement === document.body);
  cell.innerHTML = credentialSettingsCell(row);
  cell.setAttribute("aria-busy", "false");
  enhanceCredentialRewardPickers(cell);
  if (restoreFocus) {
    const focused = $(focusId);
    (focused?.matches?.(".credential-paid-switch") ? focused : focused?.parentNode?.querySelector(".picker-trigger"))?.focus();
  }
}

async function saveCredentialReward(input) {
  const { owner, platform, rewardTask } = input.dataset;
  if (!owner || !platform || input.disabled || credentials.savingRewards.has(owner)
    || credentials.loading || credentials.saving || credentials.deleting || credentials.relogging || !credentials.consent) return;
  const value = input.dataset.rewardMode === "global" ? "global" : String(input.value || "").trim();
  const row = (credentials.rows || []).find((item) => String(item.owner_qq) === owner);
  if (!row) return;
  if (value && value !== "global" && (!/^([01]\d|2[0-3]):[0-5]\d$/.test(value) || value <= "00:10")) {
    credentials.rewardErrors.set(owner, "领取时刻必须晚于 00:10，请重新选择。");
    syncCredentialRewards(owner, input.id);
    return;
  }
  credentials.savingRewards.add(owner);
  credentials.rewardErrors.delete(owner);
  const container = input.closest(".credential-rewards-cell");
  container?.setAttribute("aria-busy", "true");
  container?.querySelectorAll("input, .picker-trigger, .credential-paid-switch").forEach((control) => { control.disabled = true; });
  const note = container?.querySelector(".credential-rewards .credential-reward-note");
  if (note) note.textContent = "正在应用更改…";
  try {
    const res = await bridge.apiPost("panel/user-settings", {
      platform_id: platform,
      qq: owner,
      supercore_reward_times: { [rewardTask]: value },
    });
    if (!res?.supercore_reward_times || res.supercore_reward_times[rewardTask] !== value) {
      throw new Error("未确认保存结果，请刷新列表核实。");
    }
    row.supercore_reward_times = res.supercore_reward_times;
    for (const key of ["supercore_status", "supercore_tooltip"]) {
      if (res[key] !== undefined) row[key] = res[key];
    }
    showToast(value === "global" ? "此项奖励已跟随全局时刻" : value ? "奖励时刻已生效" : "已关闭此项自动领取");
  } catch (error) {
    const message = error?.message || "未确认保存结果，请刷新列表核实。";
    credentials.rewardErrors.set(owner, message);
    showToast(message, "bad");
  } finally {
    credentials.savingRewards.delete(owner);
    syncCredentialRewards(owner, input.id);
  }
}

async function saveCredentialPaid(button) {
  const { owner, platform } = button.dataset;
  if (!owner || !platform || button.disabled || credentials.savingRewards.has(owner)
    || credentials.loading || credentials.saving || credentials.deleting || credentials.relogging || !credentials.consent) return;
  const row = (credentials.rows || []).find((item) => String(item.owner_qq) === owner);
  if (!row) return;
  const value = row.paid_checkin !== true;
  credentials.savingRewards.add(owner);
  credentials.rewardErrors.delete(owner);
  const container = button.closest(".credential-rewards-cell");
  container?.setAttribute("aria-busy", "true");
  container?.querySelectorAll("input, .picker-trigger, .credential-paid-switch").forEach((control) => { control.disabled = true; });
  try {
    const res = await bridge.apiPost("panel/user-settings", { platform_id: platform, qq: owner, paid_checkin: value });
    if (res?.paid_checkin !== value) throw new Error("未确认保存结果，请刷新列表核实。");
    row.paid_checkin = value;
    showToast(value ? "已开启小队消费签到" : "已关闭小队消费签到");
  } catch (error) {
    const message = error?.message || "未确认保存结果，请刷新列表核实。";
    credentials.rewardErrors.set(owner, message);
    showToast(message, "bad");
  } finally {
    credentials.savingRewards.delete(owner);
    syncCredentialRewards(owner, button.id);
  }
}

/** 凭证搜索：扫码账号的昵称/UID，以及关联群成员的昵称/QQ 都参与匹配。 */
function credentialMatchesSearch(row, keyword) {
  if (!keyword) return true;
  const owner = String(row.owner_qq || "");
  const initiator = String(row.initiator_qq || owner);
  return [row.nickname, owner, row.initiator_label, initiator]
    .some((value) => String(value ?? "").toLowerCase().includes(keyword));
}

function renderCredentials() {
  const list = $("credentials-list");
  list.setAttribute("aria-busy", String(credentials.loading));
  const check = $("credentials-check");
  if (check) check.disabled = credentials.loading || credentials.saving || credentials.deleting
    || credentials.relogging || credentials.savingRewards.size > 0 || !credentials.consent;
  const searchBar = $("credentials-search-bar");
  if (searchBar) searchBar.hidden = !(credentials.rows || []).length;
  if (credentials.rows === null) {
    list.innerHTML = credentials.loading
      ? '<p class="list-empty">正在加载凭证与提交说明…</p>' : "";
    return;
  }
  if (!credentials.rows.length) {
    list.innerHTML = '<p class="list-empty">还没有保存凭证。队员可在群里或私聊 Bot 发送“超核凭证 登录”；扫码不可用时，管理员可在此录入。</p>';
    return;
  }
  const keyword = credentials.search.trim().toLowerCase();
  const visibleRows = credentials.rows.filter((row) => credentialMatchesSearch(row, keyword));
  if (!visibleRows.length) {
    list.innerHTML = `<p class="list-empty">没有匹配“${esc(credentials.search.trim())}”的凭证。</p>`;
    return;
  }
  const groups = new Map();
  for (const row of visibleRows) {
    const key = row.team_id == null || row.team_id === "" ? null : String(row.team_id);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  list.innerHTML = [...groups.entries()].sort(([a], [b]) => (a === null) - (b === null)).map(([id, rows]) => {
    const team = id === null ? "无小队（尚未加入活动小队）" : (rows.find((row) => row.team_name)?.team_name || "小队");
    return `<section class="credential-group">
      <h3 class="section-title">${esc(team)}${id === null ? "" : ` <span class="cell-sub">小队编号 ${esc(id)}</span>`}</h3>
      <div class="credential-table-wrap" tabindex="0" role="region" aria-label="${esc(team)}凭证列表">
      <table class="bindings credential-table">
        <thead><tr><th scope="col">账号信息</th><th scope="col">自动领取设置</th><th scope="col">状态</th><th scope="col" class="credential-action-head">操作</th></tr></thead>
        <tbody>${rows.map((row) => {
          const owner = String(row.owner_qq || "");
          const initiator = String(row.initiator_qq || owner);
          const ownerName = String(row.nickname || "").trim() || owner;
          const accountType = row.account_type === "wx" ? "wx" : row.account_type === "qc" ? "qc" : /^\d+$/.test(owner) ? "qc" : "unknown";
          const accountLabel = accountType === "wx" ? "微信 · UID" : accountType === "qc" ? "QQ" : "账号 UID";
          const ownerAvatar = String(row.avatar || "").trim() || (accountType === "qc" ? qqAvatar(owner) : "");
          const initiatorName = String(row.initiator_label || "").trim() || initiator;
          const initiatorAvatar = String(row.initiator_avatar || "").trim() || qqAvatar(initiator);
          const used = credentialTime(row.last_used_at).split(" ");
          return `<tr data-owner-row="${esc(owner)}" data-claim-mode="${esc(row.claim_mode || "")}" data-supercore-status="${esc(row.supercore_status || "unknown")}">
            <th scope="row" class="credential-owner" data-label="账号信息"><div class="credential-accounts">
              <div class="credential-account-owner"><span class="credential-item-label">扫码账号</span><span class="cell-group credential-identity">${avatar(ownerAvatar, ownerName)}<span class="credential-identity-text"><span class="credential-name-line"><span class="cell-title">${esc(ownerName)}</span>${supercoreStatusBadge(row)}</span><span class="cell-sub credential-account-id"><span class="credential-account-type">${esc(accountLabel)}</span><span class="num">${esc(owner)}</span></span></span></span></div>
              <div class="credential-initiator"><span class="credential-item-label">关联群成员</span><span class="cell-group credential-identity">${avatar(initiatorAvatar, initiatorName)}<span class="credential-identity-text"><span class="cell-title">${esc(initiatorName)}</span><span class="cell-sub num">QQ ${esc(initiator)}</span></span></span><div class="credential-route">${claimModeCell(row)}</div></div>
            </div></th>
            <td class="credential-rewards-cell" data-label="自动领取设置">${credentialSettingsCell(row)}</td>
            <td class="credential-states-cell" data-label="状态"><div class="credential-states">
              <div><span class="credential-item-label">今日签到</span>${credentialClaimStatus(row)}</div>
              <div><span class="credential-item-label">核对结果</span>${credentialStatus(row.pending_identity === true ? "warn" : row.verified === true ? "ok" : "warn", row.pending_identity === true ? "活动身份待确认" : row.verified === true ? "已核对" : "未核对", row.pending_identity === true ? "微信无小队登录，加入活动小队后自动确认活动 UID 并迁移个人设置" : row.verified === true ? "已核对" : "未核对")}</div>
              <div><span class="credential-item-label">凭证有效</span>${credentialStatus(row.invalid === true ? "bad" : row.verified === true ? "ok" : "muted", row.invalid === true ? "已失效" : row.verified === true ? "有效" : "待核对", row.invalid === true ? "凭证已失效，请重新登录" : row.verified === true ? "已核对且未被标记失效；实际有效性以服务端下次响应为准" : "尚未核对凭证")}</div>
              <div class="credential-last-used"><span class="credential-item-label">最近成功使用 · 北京时间</span><span class="num">${esc(used.join(" "))}</span></div>
            </div></td>
            <td class="cell-action credential-actions" data-label="操作"><div class="credential-action-stack">
              <button class="btn btn-quiet btn-small credential-relogin" type="button" data-credential-action="relogin" data-owner="${esc(owner)}" aria-label="重新登录 ${esc(ownerName)}" ${credentials.saving || credentials.deleting || credentials.relogging || credentials.loading || credentials.savingRewards.size || !credentials.consent ? "disabled" : ""}>重新登录</button>
              <button class="btn credential-delete btn-small" type="button" data-credential-action="delete" data-owner="${esc(owner)}" aria-label="删除 ${esc(ownerName)} 的凭证" ${credentials.saving || credentials.deleting || credentials.relogging || credentials.loading || credentials.savingRewards.size || !credentials.consent ? "disabled" : ""}>${ICONS.trash}<span>删除凭证</span></button>
            </div></td>
          </tr>`;
        }).join("")}</tbody>
      </table></div></section>`;
  }).join("");
  enhanceCredentialRewardPickers(list);
}

async function loadCredentials({ force = false } = {}) {
  if (credentials.loading || credentials.saving || credentials.deleting || credentials.relogging || credentials.savingRewards.size) return;
  closeCredentialForm();
  credentials.loading = true;
  credentials.consent = "";
  $("credentials-open").disabled = true;
  $("credentials-refresh").disabled = true;
  $("credentials-status").textContent = credentials.rows === null ? "" : "正在刷新，以下为上次加载的记录。";
  renderCredentials();
  try {
    const data = await bridge.apiGet("panel/credentials", force ? { refresh: "true" } : {});
    if (!Array.isArray(data.credentials) || typeof data.consent_text !== "string" || !data.consent_text.trim()) {
      throw new Error("Invalid credential metadata");
    }
    credentials.rows = data.credentials;
    credentials.rewardErrors.clear();
    credentials.consent = data.consent_text;
    if (Array.isArray(data.supercore_reward_tasks) && data.supercore_reward_tasks.length) {
      credentials.rewardTasks = data.supercore_reward_tasks;
    }
    $("credential-consent").textContent = credentials.consent;
  } catch {
    $("credentials-status").textContent = credentials.rows === null
      ? "凭证列表加载失败，请点击“刷新列表”重试。"
      : "刷新失败，以下为上次加载的记录；请重新刷新后再操作。";
  } finally {
    credentials.loading = false;
    $("credentials-open").disabled = !credentials.consent;
    $("credentials-refresh").disabled = false;
    renderCredentials();
  }
}

async function checkCredentials() {
  if (credentials.loading || credentials.saving || credentials.deleting
    || credentials.relogging || credentials.savingRewards.size || !credentials.consent) return;
  closeCredentialForm();
  credentials.loading = true;
  const button = $("credentials-check");
  button.textContent = "正在检测…";
  $("credentials-open").disabled = true;
  $("credentials-refresh").disabled = true;
  $("credentials-status").textContent = "正在强制检测所有凭证，包括已标记失效的凭证…";
  renderCredentials();
  let result;
  try {
    result = await bridge.apiPost("panel/credentials/check", {});
    if (typeof result?.message !== "string"
      || !["total", "valid", "invalid", "failed"].every((key) => Number.isInteger(result[key]) && result[key] >= 0)
      || result.total !== result.valid + result.invalid + result.failed) {
      throw new Error("未能确认检测结果，请刷新列表后重试。");
    }
  } catch (error) {
    result = null;
    const message = error?.message || "凭证检测失败，请稍后重试。";
    $("credentials-status").textContent = message;
    showToast(message, "bad");
  } finally {
    credentials.loading = false;
    button.textContent = "强制检测全部";
    $("credentials-open").disabled = !credentials.consent;
    $("credentials-refresh").disabled = false;
    renderCredentials();
  }
  if (result) {
    await loadCredentials();
    $("credentials-status").textContent = result.message
      + (credentials.consent ? "" : " 列表刷新失败，请点击“刷新列表”重试。");
    showToast(result.message, result.failed ? "bad" : undefined);
  }
  button.focus();
}

async function saveCredential(event) {
  event.preventDefault();
  if (credentials.saving) return;
  let payload = {
    owner_qq: $("credential-owner").value.trim(),
    content: $("credential-content").value,
    confirmed: $("credential-confirmed").checked,
  };
  clearCredentialInput();
  if (!credentials.consent || !payload.confirmed || !/^[1-9]\d{4,11}$/.test(payload.owner_qq) || !payload.content.trim()) {
    payload = null;
    $("credential-error").textContent = "请填写所有者 QQ、粘贴凭证并勾选确认。输入已清空，请重新录入。";
    $("credential-owner").focus();
    return;
  }
  credentials.saving = true;
  $("credential-fields").disabled = true;
  $("credentials-open").disabled = true;
  $("credentials-refresh").disabled = true;
  $("credential-save").textContent = "正在核对…";
  $("credential-error").textContent = "";
  renderCredentials();
  let saved = false;
  try {
    const pending = bridge.apiPost("panel/credentials", payload);
    payload = null;
    const result = await pending;
    if (result?.saved !== true) throw new Error("Credential not saved");
    saved = true;
  } catch {
    const message = "未能确认保存成功。请先刷新列表核实；如未保存，请检查四项请求头、所有者 QQ 和活动登录状态后重新录入。";
    if ($("credential-form").hidden) showToast(message, "bad");
    else $("credential-error").textContent = message;
  } finally {
    payload = null;
    credentials.saving = false;
    $("credential-fields").disabled = false;
    $("credential-save").textContent = "核对并保存";
    $("credentials-open").disabled = !credentials.consent;
    $("credentials-refresh").disabled = false;
    renderCredentials();
  }
  if (saved) {
    closeCredentialForm();
    showToast("凭证已保存；已有凭证已替换");
    await loadCredentials();
  }
}

$("credentials-open").addEventListener("click", () => {
  if (!credentials.consent || credentials.saving || credentials.relogging) return;
  closeCredentialForm();
  $("credential-form").hidden = false;
  $("credentials-open").setAttribute("aria-expanded", "true");
  $("credential-owner").focus();
});
$("credential-close").addEventListener("click", () => {
  closeCredentialForm();
  $("tab-credentials").focus();
});
$("credential-confirmed").addEventListener("change", () => {
  $("credential-save").disabled = !$("credential-confirmed").checked || credentials.saving || !credentials.consent;
});
$("credential-form").addEventListener("submit", saveCredential);
$("credential-form").addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closeCredentialForm();
    $("tab-credentials").focus();
  }
});
$("credentials-refresh").addEventListener("click", () => loadCredentials({ force: true }));
$("credentials-check").addEventListener("click", checkCredentials);
$("credentials-list").addEventListener("change", (event) => {
  const input = event.target.closest("input[data-reward-task]");
  if (input) saveCredentialReward(input);
});
$("credentials-list").addEventListener("click", (event) => {
  const help = event.target.closest("[data-credential-paid-help]");
  if (help) {
    toggleNotifyHelp(help);
    return;
  }
  const paid = event.target.closest("[data-credential-paid]");
  if (paid) {
    saveCredentialPaid(paid);
    return;
  }
  const button = event.target.closest("[data-credential-action]");
  if (!button || button.disabled || credentials.loading || credentials.saving || credentials.deleting || credentials.relogging
    || credentials.savingRewards.size || !credentials.consent) return;
  const owner = button.dataset.owner;
  const row = (credentials.rows || []).find((item) => String(item.owner_qq) === owner);
  if (!row) return;
  closeCredentialForm();
  closePickerMenus();
  if (button.dataset.credentialAction === "relogin") {
    openCredentialLogin(row);
    return;
  }
  openConfirm({
    title: "删除此账号的凭证？",
    text: `将删除「${row.nickname || owner}」在 Bot 中保存的凭证，自动领取将停止。此操作不可恢复，不会撤销 QQ / 微信授权。`,
    confirmText: "确认删除",
    onConfirm: () => deleteCredential(owner),
  });
});

async function deleteCredential(owner) {
  if (credentials.deleting || credentials.saving || credentials.loading || credentials.savingRewards.size) return;
  credentials.deleting = true;
  $("credentials-open").disabled = true;
  $("credentials-refresh").disabled = true;
  renderCredentials();
  let deleted = false;
  try {
    const result = await bridge.apiPost("panel/credentials/delete", { owner_qq: owner });
    if (typeof result?.deleted !== "boolean") throw new Error("Invalid deletion result");
    deleted = true;
    showToast(result.deleted ? "凭证已删除；QQ / 微信授权不会被撤销" : "凭证已不存在");
    credentials.rows = credentials.rows.filter((row) => String(row.owner_qq) !== owner);
  } catch {
    showToast("未能确认删除结果，请刷新列表核实后重试。", "bad");
  } finally {
    credentials.deleting = false;
    $("credentials-open").disabled = !credentials.consent;
    $("credentials-refresh").disabled = false;
    renderCredentials();
    $("credentials-refresh").focus();
  }
  if (deleted) await loadCredentials();
}
window.addEventListener("pagehide", closeCredentialForm);
window.addEventListener("beforeunload", clearCredentialInput);
window.addEventListener("pageshow", clearCredentialInput);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) closeCredentialForm();
});

/* ------------------------------------------------------------------ 凭证重新登录 */

let credentialLogin = null;

function renderCredentialLogin() {
  const login = credentialLogin;
  if (!login) return;
  const prepared = login.status === "prepared";
  const saved = login.status === "saved";
  $("credential-login-title").textContent = prepared ? "重新登录此账号？" : saved ? "凭证已更新" : "重新登录";
  $("credential-login-text").textContent = prepared
    ? `选择登录方式后，将清除「${login.row.nickname || login.row.owner_qq}」在 Bot 中保存的旧凭证，并重新扫码获取。\n重新登录完成前，此账号的自动领取将暂停。取消扫码、二维码过期或登录失败后，旧凭证不会自动恢复。此操作不会撤销 QQ／微信授权。\n只更新原账号凭证，不更换账号、不修改群成员绑定。点击登录按钮表示已阅读说明并确认。`
    : saved ? "原账号凭证已加密保存，原有群成员绑定、来源群和个人设置保持不变。"
      : login.cleared ? "旧凭证已清除。请使用原账号扫码；取消或失败后旧凭证不会恢复。"
        : "正在处理登录请求。是否清除旧凭证以服务端返回的状态为准。";
  $("credential-login-notice").hidden = !prepared;
  $("credential-login-channels").hidden = !prepared;
  $("credential-login-scan").hidden = prepared;
  $("credential-login-status").textContent = login.message || "";
  $("credential-login-error").textContent = login.error || "";
  const qr = $("credential-login-qr");
  const validQR = login.status === "waiting" && /^data:image\/(png|jpeg);base64,[A-Za-z0-9+/=]+$/.test(login.qr || "");
  qr.hidden = !validQR;
  if (validQR) qr.src = login.qr;
  else qr.removeAttribute("src");
  for (const [channel, account] of [["wx", "wx"], ["qq", "qc"]]) {
    const button = $(`credential-login-${channel}`);
    const matches = login.account_type === account;
    button.disabled = login.busy || !login.session_id || !matches;
    button.title = matches ? "确认清除旧凭证并重新登录原账号" : "只能使用原账号的登录方式，不能切换账号";
  }
  $("credential-login-refresh").hidden = !login.cleared || !["waiting", "failed", "expired"].includes(login.status);
  $("credential-login-refresh").disabled = login.busy;
  $("credential-login-cancel").textContent = saved ? "关闭" : "取消";
  $("credential-login-cancel").disabled = login.cancelling === true;
}

async function openCredentialLogin(row) {
  if (credentialLogin || credentials.relogging) return;
  const login = {
    row, status: "prepared", account_type: row.account_type, generation: 0,
    session_id: "", busy: true, cleared: false, qr: "", timer: null, error: "", message: "",
  };
  credentialLogin = login;
  credentials.relogging = true;
  $("credentials-open").disabled = true;
  $("credentials-refresh").disabled = true;
  $("credential-login-consent").textContent = credentials.consent;
  $("credential-login-notice").open = false;
  $("credential-login-modal").hidden = false;
  renderCredentials();
  renderCredentialLogin();
  $("credential-login-cancel").focus();
  try {
    const data = await bridge.apiPost("panel/credentials/login", { action: "prepare", owner_qq: row.owner_qq });
    if (!data?.session_id || data.status !== "prepared") throw new Error("未能建立登录会话，请刷新列表后重试。");
    if (credentialLogin !== login) {
      await bridge.apiPost("panel/credentials/login", { action: "cancel", session_id: data.session_id });
      return;
    }
    Object.assign(login, data);
  } catch (error) {
    if (credentialLogin === login) login.error = error.message || "未能建立登录会话，请刷新列表后重试。";
  } finally {
    login.busy = false;
    if (credentialLogin === login) renderCredentialLogin();
  }
}

function scheduleCredentialLoginPoll(login) {
  clearTimeout(login.timer);
  if (credentialLogin === login && ["starting", "waiting"].includes(login.status)) {
    if (Date.now() >= login.deadline) {
      login.status = "expired";
      login.qr = "";
      login.error = "登录状态查询已超时，请刷新列表核实凭证是否已保存。";
      renderCredentialLogin();
      return;
    }
    login.timer = setTimeout(() => pollCredentialLogin(login), 1500);
  }
}

async function pollCredentialLogin(login) {
  if (credentialLogin !== login || login.cancelling) return;
  const generation = login.generation;
  try {
    const data = await bridge.apiGet("panel/credentials/login-status", { session_id: login.session_id });
    if (credentialLogin !== login || login.cancelling || login.generation !== generation) return;
    if (data?.session_id !== login.session_id || !["prepared", "starting", "waiting", "saved", "failed", "expired", "cancelled"].includes(data.status)) {
      throw new Error("未能确认登录状态，请刷新列表核实。");
    }
    Object.assign(login, data, { qr: data.qr || "", error: data.status === "prepared" ? login.error : "" });
    renderCredentialLogin();
    if (login.status === "saved") {
      credentials.relogging = false;
      showToast("原账号凭证已更新");
      await loadCredentials();
    }
  } catch (error) {
    if (credentialLogin !== login || login.cancelling || login.generation !== generation) return;
    login.qr = "";
    login.error = error.message || "暂时无法查询登录状态，正在重试；请勿另行登录。";
    renderCredentialLogin();
  } finally {
    if (login.generation === generation) scheduleCredentialLoginPoll(login);
  }
}

async function startCredentialLogin(channel, refresh = false) {
  const login = credentialLogin;
  if (!login || login.busy || login.cancelling || !login.session_id) return;
  if (!refresh && (login.status !== "prepared" || login.account_type !== (channel === "wx" ? "wx" : "qc"))) return;
  login.busy = true;
  login.error = "";
  login.generation++;
  login.deadline = Date.now() + 620000;
  clearTimeout(login.timer);
  const oldStatus = login.status;
  login.status = "starting";
  login.qr = "";
  renderCredentialLogin();
  try {
    const payload = refresh ? { action: "refresh", session_id: login.session_id }
      : { action: "start", session_id: login.session_id, channel, confirmed: true };
    const data = await bridge.apiPost("panel/credentials/login", payload);
    if (credentialLogin !== login || login.cancelling) return;
    if (data?.session_id !== login.session_id || data.status !== "starting") throw new Error("未能确认登录请求结果。");
    Object.assign(login, data, { qr: data.qr || "" });
  } catch (error) {
    if (credentialLogin !== login || login.cancelling) return;
    // 请求可能已执行；查询服务端状态，不把网络错误当成“旧凭证未删除”。
    login.error = error.message || "未能确认登录请求结果，正在查询服务端状态。";
    if (oldStatus === "prepared") login.status = "starting";
  } finally {
    login.busy = false;
    if (credentialLogin === login && !login.cancelling) {
      renderCredentialLogin();
      scheduleCredentialLoginPoll(login);
    }
  }
}

async function closeCredentialLogin({ leaving = false } = {}) {
  const login = credentialLogin;
  if (!login || login.cancelling) return;
  login.cancelling = true;
  clearTimeout(login.timer);
  renderCredentialLogin();
  try {
    if (login.session_id) {
      const result = await bridge.apiPost("panel/credentials/login", { action: "cancel", session_id: login.session_id });
      if (!["cancelled", "saved"].includes(result?.status)) throw new Error("未能确认取消登录。");
    }
  } catch (error) {
    if (!leaving) {
      login.cancelling = false;
      login.error = "未能确认取消登录，请重试；扫码仍可能完成，请刷新列表核实。";
      renderCredentialLogin();
      scheduleCredentialLoginPoll(login);
      return;
    }
  }
  if (credentialLogin !== login) return;
  credentialLogin = null;
  credentials.relogging = false;
  $("credential-login-qr").removeAttribute("src");
  $("credential-login-modal").hidden = true;
  $("credentials-open").disabled = !credentials.consent;
  $("credentials-refresh").disabled = false;
  renderCredentials();
  if (!leaving) {
    await loadCredentials();
    const button = $("credentials-list").querySelector(`[data-credential-action="relogin"][data-owner="${cssAttr(String(login.row.owner_qq))}"]`);
    (button || $("credentials-refresh")).focus();
  }
}

$("credential-login-wx").addEventListener("click", () => startCredentialLogin("wx"));
$("credential-login-qq").addEventListener("click", () => startCredentialLogin("qq"));
$("credential-login-refresh").addEventListener("click", () => startCredentialLogin("", true));
$("credential-login-modal").querySelectorAll("[data-login-dismiss]").forEach((node) => {
  node.addEventListener("click", () => closeCredentialLogin());
});
$("credential-login-modal").addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    event.preventDefault();
    closeCredentialLogin();
  } else if (event.key === "Tab") {
    const controls = [...$("credential-login-modal").querySelectorAll("button, summary")]
      .filter((node) => !node.disabled && !node.hidden && node.getClientRects().length);
    if (!controls.length) return;
    event.preventDefault();
    const index = controls.indexOf(document.activeElement);
    controls[(index + (event.shiftKey ? -1 : 1) + controls.length) % controls.length].focus();
  }
});
window.addEventListener("pagehide", () => closeCredentialLogin({ leaving: true }));

/* ------------------------------------------------------------------ 通知（#40） */

const notifications = {
  data: null,
  loading: false,
  saving: new Set(),
  view: "groups",
  // 两种视图各自记住搜索词，切换维度时不丢输入。
  search: { groups: "", people: "" },
  editing: null,
  error: "",
};

/** 通知搜索：按群视图匹配群名/群号，按成员视图匹配昵称/QQ。 */
function notifyMatchesSearch(values, keyword) {
  if (!keyword) return true;
  return values.some((value) => String(value ?? "").toLowerCase().includes(keyword));
}

async function loadNotifications({ initial = false, force = false } = {}) {
  if (notifications.loading) return;
  notifications.loading = true;
  notifications.error = "";
  const content = $("notify-content");
  content?.setAttribute("aria-busy", "true");
  const status = $("notify-status");
  if (status) {
    status.textContent = notifications.data === null
      ? "正在加载通知状态…"
      : "正在刷新，以下为上次加载的数据。";
  }
  try {
    const data = await bridge.apiGet("panel/notifications", force ? { refresh: "true" } : {});
    if (!data || !Array.isArray(data.groups) || !Array.isArray(data.people)) {
      throw new Error("通知数据格式异常");
    }
    notifications.data = data;
    // #41 定时页的「哪些群关了签到提醒」提示依赖这份清单。
    state.groupNotify = data.groups || [];
    // 成功后清空状态行：群数、成员数与「全部在提醒队列中」这类汇总已由下方
    // 页签计数与每张卡片的结论表达，再写一行只会重复。
    if (status) status.textContent = "";
  } catch (error) {
    notifications.error = error?.message || "加载失败";
    if (status) {
      status.textContent = notifications.data === null
        ? "通知状态加载失败，请点击「刷新」重试。"
        : "刷新失败，以下为上次加载的数据。";
    }
    if (initial && notifications.data === null) showToast(notifications.error, "bad");
  } finally {
    notifications.loading = false;
    content?.setAttribute("aria-busy", "false");
    renderNotifications();
  }
}

const NOTIFY_SOURCE_LABEL = {
  team: "小队队员",
  personal: "个人领取",
  "settings-only": "仅个人设置",
};

/** 一个成员当前的「会不会被 @」结论，用一句话说明，避免逐列比对。 */
function notifyVerdict(person) {
  const teams = Array.isArray(person.teams) ? person.teams : [];
  const groups = Array.isArray(person.effective_groups) ? person.effective_groups : [];
  if (teams.length && !teams.some((team) => team.in_queue)) {
    return { tone: "off", text: "不会被 @（已退出提醒队列）" };
  }
  if (!groups.length) {
    return { tone: "off", text: "不会被 @（一个通知群都没订阅）" };
  }
  if (person.workday_dnd === true || (person.reminder_windows || []).length) {
    return { tone: "warn", text: `会被 @，但受时段限制（订阅 ${groups.length} 个群）` };
  }
  return { tone: "on", text: `会被 @（订阅 ${groups.length} 个群）` };
}

function notifyPairLabel(pair, data) {
  const group = (data?.groups || []).find(
    (item) => String(item.platform_id) === String(pair.platform_id)
      && String(item.group_id) === String(pair.group_id),
  );
  return group?.group_name ? `${group.group_name}（${pair.group_id}）` : String(pair.group_id);
}

function notifySummaryChips(person) {
  const windows = Array.isArray(person.reminder_windows) ? person.reminder_windows : [];
  const chips = [];
  chips.push(windows.length
    ? `<span class="notify-tag">时段 ${esc(windows.join("、"))}</span>`
    : '<span class="notify-tag is-off">全天可 @</span>');
  chips.push(person.workday_dnd === true
    ? '<span class="notify-tag is-off">工作时间免打扰</span>'
    : '<span class="notify-tag is-off">无工作时间免打扰</span>');
  chips.push(person.failure_notify !== false
    ? '<span class="notify-tag">失败提醒开</span>'
    : '<span class="notify-tag is-off">失败提醒关</span>');
  if (person.notify_card === true) chips.push('<span class="notify-tag">附小队卡片</span>');
  return chips.join("");
}

function notifySwitch({ id, label, checked, busy, action, dataset = "" }) {
  return `<button class="switch notify-switch" type="button" role="switch"
    aria-checked="${checked ? "true" : "false"}" data-action="${esc(action)}" data-switch-id="${esc(id)}" ${dataset} ${busy ? "disabled" : ""}>
    <span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span>
    <span class="switch-label">${esc(label)}</span>
  </button>`;
}

const NOTIFY_KIND_HELP = {
  checkin: "到提醒时间时，在本群发送签到状态卡片，并提醒仍需签到且符合队列、订阅和时段设置的成员。关闭只停止这类提醒，不影响自动领取。",
  all_done: "所有队员都完成签到后，在本群发送一次完成提示。关闭不会影响签到、自动领取或其他提醒。",
  rewards: "小队有已达成但尚未领取的奖励时，提醒相应成员去领取。关闭只停止提示，不会阻止自动领取或手动领取。",
  auto_claimed: "自动代领奖励成功后，告诉相应成员已经领取了哪些奖励。关闭只停止回执，不会停止自动领取。",
  checkin_success: "默认关闭。常规自动领取实际领到每日签到积分后，在本人订阅的群 @ 本人；遵守提醒时段和免打扰，被拦截或晚间兜底时不补发。",
  tier_congrats: "小队积分达到新的奖励档位时，在本群发送恭喜消息。关闭不影响积分累计和奖励领取。",
  invalid_credential: "活动凭证失效时，提醒相关成员重新登录，避免自动领取持续失败。关闭后可能整月无人发现凭证失效；个人设置仅管理员可改。",
  failure: "个人自动领取未完成或失败时，提醒相应成员检查情况。凭证失效和超核专属奖励失败有各自的开关；关闭提示不会停止领取尝试。",
  supercore_failure: "超核专属奖励领取失败、无法确认或账号不符合超核资格时，提醒相应成员。成功、已领取或尚未满足条件时不会发送。",
};

function notifyOption({ help, warning = "", ...options }) {
  const tipId = `notify-help-${options.id}`;
  return `<span class="notify-option">
    ${notifySwitch(options)}
    <span class="notify-help">
      <button class="notify-help-button" type="button" data-action="notify-help"
        aria-label="${esc(options.label)}说明" aria-expanded="false" aria-controls="${esc(tipId)}" aria-describedby="${esc(tipId)}">?</button>
      <span class="notify-help-popover" id="${esc(tipId)}" role="tooltip" hidden>${warning ? `<span class="notify-help-warning">${esc(warning)}</span>` : ""}<span>${esc(help)}</span></span>
    </span>
  </span>`;
}

function closeNotifyHelp(except = null) {
  document.querySelectorAll('.notify-help-button[aria-expanded="true"]').forEach((button) => {
    if (button === except) return;
    button.setAttribute("aria-expanded", "false");
    if (button.nextElementSibling) button.nextElementSibling.hidden = true;
  });
}

function toggleNotifyHelp(button) {
  const popover = button.nextElementSibling;
  if (!popover) return;
  const opening = popover.hidden;
  closeNotifyHelp();
  if (!opening) return;
  button.setAttribute("aria-expanded", "true");
  popover.hidden = false;
  const anchor = button.getBoundingClientRect();
  const box = popover.getBoundingClientRect();
  const margin = 12;
  const left = Math.max(margin, Math.min(anchor.left, window.innerWidth - box.width - margin));
  const below = anchor.bottom + 8;
  const top = below + box.height <= window.innerHeight - margin
    ? below : Math.max(margin, anchor.top - box.height - 8);
  popover.style.left = `${left}px`;
  popover.style.top = `${top}px`;
}

/* ---------------------------------------------------------- 视图切换与全局 */

function notifyViewTabsHTML(data) {
  const groups = (data.groups || []).length;
  const people = (data.people || []).length;
  const tab = (id, label, count, unit, hint, icon) => {
    const selected = notifications.view === id;
    return `<button class="notify-view-tab" type="button"
      role="tab" aria-selected="${selected ? "true" : "false"}"
      data-action="notify-view" data-view="${id}">
      <span class="notify-view-icon">${icon}</span>
      <span class="notify-view-copy">
        <span class="notify-view-title">${esc(label)} <span class="num">${count} ${unit}</span></span>
        <span class="notify-view-hint">${esc(hint)}</span>
      </span>
      ${selected ? '<span class="notify-view-current" aria-hidden="true">当前</span>' : ""}
    </button>`;
  };
  // 「群设置优先」一行放在 680px 的 switcher 外面，搜索框才能贴到面板最右侧。
  return `<div class="notify-view-switcher">
    <div class="notify-view-heading"><strong>通知设置方式</strong><span>点击切换维度</span></div>
    <div class="notify-view-tabs" role="tablist" aria-label="通知视图">
      ${tab("groups", "按群", groups, "个群", "管理群通知", ICONS.people)}
      ${tab("people", "按成员", people, "人", "管理个人通知", ICONS.person)}
    </div>
  </div>
  <div class="notify-view-priority-row">
    <p class="notify-view-priority"><strong>群设置优先：</strong>群关闭某项通知后，该群内对应的个人通知也会关闭。个人原设置不变，群重新开启后按原设置生效。</p>
    <div class="search-bar notify-search-bar" id="notify-search-bar" hidden>
      <label class="search">
        <span class="visually-hidden" id="notify-search-label">搜索群名或群号</span>
        <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6.5" /><path d="m20 20-4.2-4.2" /></svg>
        <input type="search" id="notify-search" placeholder="搜索群名或群号" autocomplete="off" spellcheck="false" />
      </label>
    </div>
  </div>`;
}

function notifyGlobalHTML(data) {
  const switches = data.switches || {};
  return `<section class="notify-global">
    <h3 class="notify-global-title">全局开关</h3>
    <div class="notify-global-switches">${notifyOption({
      id: "notify_link_missing", label: "活动链接缺失提醒",
      help: "活动链接缺失时，插件会在设定的检查时间私聊 Bot 管理员，提醒补充链接。关闭只停止私聊提醒，不会自动补齐链接。",
      checked: switches.notify_link_missing !== false,
      busy: notifications.saving.has("notify_link_missing"), action: "notify-toggle-global",
    })}</div>
  </section>`;
}

/* ---------------------------------------------------------------- 按群视图 */

function notifyGroupMemberRow(member, group, data) {
  const key = `${group.platform_id}:${group.group_id}:${member.qq}`;
  const busy = notifications.saving.has(key);
  const verdict = member.subscribed
    ? (member.in_queue ? "会被 @" : "在队列外，不会 @")
    : "未订阅本群，不会 @";
  const tone = member.subscribed && member.in_queue ? "on" : "off";
  return `<li class="notify-group-member">
    <span class="notify-group-member-id">
      ${avatar(qqAvatar(member.qq), member.qq, "avatar-small")}
      <span class="num">${esc(member.qq)}</span>
      <span class="notify-tag is-${tone}">${esc(verdict)}</span>
    </span>
    <span class="notify-group-member-meta">${notifySummaryChips(member)}</span>
    ${notifyOption({
      id: `sub:${key}`,
      label: "在本群 @ 他",
      help: "开启后，这位成员可以在本群收到适合自己的提醒；是否实际发送还要看提醒队列、各项开关和个人时段设置。关闭不会影响其他群。",
      checked: member.subscribed,
      busy,
      action: "notify-toggle-group-sub",
      dataset: `data-platform="${esc(group.platform_id)}" data-group="${esc(group.group_id)}" data-qq="${esc(member.qq)}"`,
    })}
  </li>`;
}

/* 群卡片右上角的投递模式：只显示绿色「完整模式」或橙色「简易模式」，
   细节放进问号悬浮框，避免头部堆一排小字把开关挤歪。 */
const NOTIFY_MODE_META = {
  full: {
    label: "完整模式",
    tip: "本群登记了小队，每个提醒时刻发完整提醒：未签名单、状态卡片和活动链接；达成新档位时另发一条恭喜。只 @ 下面打开了「在本群 @ 他」的成员。",
  },
  light: {
    label: "简易模式",
    tip: "本群没有登记小队，只给打开了「在本群 @ 他」的成员发一条合并的文字提醒，不带卡片（本人打开了「通知卡片」的除外）。没有人打开时，本群不发任何消息。",
  },
};

function deliveryBadge(group) {
  const key = group.full_delivery ? "full" : "light";
  const meta = NOTIFY_MODE_META[key];
  const tipId = `notify-mode-tip-${esc(group.platform_id)}-${esc(group.group_id)}`;
  return `<span class="notify-mode notify-mode-${key}">
    <span class="notify-mode-label">${esc(meta.label)}</span>
    <button class="notify-mode-help" type="button" aria-describedby="${tipId}"
      aria-label="${esc(meta.label)}说明" data-action="notify-mode-help">
      <span class="notify-mode-help-mark" aria-hidden="true">?</span>
      <span class="notify-mode-tip" id="${tipId}" role="tooltip">${esc(meta.tip)}</span>
    </button>
  </span>`;
}

function notifyGroupsHTML(data) {
  const groups = data.groups || [];
  if (!groups.length) {
    return `<section class="notify-block">
      <p class="list-empty">还没有绑定任何群。先在「绑定」页添加群，通知才会生效。</p>
    </section>`;
  }
  const keyword = notifications.search.groups.trim().toLowerCase();
  const matched = groups.filter((group) => notifyMatchesSearch([group.group_name, group.group_id], keyword));
  if (!matched.length) {
    return `<section class="notify-block">
      <p class="list-empty">没有匹配“${esc(notifications.search.groups.trim())}”的群。</p>
    </section>`;
  }
  return matched.map((group) => {
    const name = group.group_name
      ? `${esc(group.group_name)}<span class="cell-sub num">${esc(group.group_id)}</span>`
      : `<span class="num">${esc(group.group_id)}</span>`;
    const members = (group.members || []).slice().sort((a, b) => {
      if (a.subscribed !== b.subscribed) return a.subscribed ? -1 : 1;
      return String(a.qq).localeCompare(String(b.qq));
    });
    const rows = members.length
      ? members.map((member) => notifyGroupMemberRow(member, group, data)).join("")
      : group.members_known === false
        ? '<li class="list-empty">群成员名单读取失败，暂时无法确认谁在这个群里。</li>'
        : '<li class="list-empty">这个群里还没有小队队员。</li>';
    // #43：老数据里可能存着「人已不在本群」的订阅，投递侧本来就过滤掉了，
    // 这里标出来，管理员可以直接清掉。
    const stale = Array.isArray(group.stale_subscribers) ? group.stale_subscribers : [];
    const staleNote = stale.length
      ? `<p class="notify-warn">${stale.map((qq) => esc(qq)).join("、")} 已不在本群，之前的订阅不会生效。</p>`
      : "";
    const disabled = group.disabled || [];
    const switches = (data.kinds || []).filter((kind) => kind.id !== "link_missing").map((kind) => {
      const key = `${kind.id}:${group.platform_id}:${group.group_id}`;
      return notifyOption({
        id: key, label: kind.label, help: NOTIFY_KIND_HELP[kind.id] || kind.note || "",
        checked: !disabled.includes(kind.id), busy: notifications.saving.has(key),
        action: "notify-toggle-group-kind",
        dataset: `data-kind="${esc(kind.id)}" data-platform="${esc(group.platform_id)}" data-group="${esc(group.group_id)}"`,
      });
    }).join("");
    return `<section class="notify-block notify-group-card">
      <header class="notify-group-head">
        <span class="cell-group">${avatar(groupAvatar(group.group_id), group.group_name || group.group_id, "avatar-square")}
          <span><span class="cell-title">${name}</span>
          <span class="cell-sub">${esc(group.platform_id)} · ${group.team_count} 支小队 · ${group.subscriber_count} 人订阅</span></span></span>
        <span class="notify-group-flags">${deliveryBadge(group)}</span>
      </header>
      <div class="notify-kind-grid">${switches}</div>
      ${disabled.includes("invalid_credential") ? `<p class="notify-warn">凭证失效提示已关闭：成员凭证失效不会被通知，可能导致整月自动领取失败。</p>` : ""}
      ${staleNote}
      <ul class="notify-group-members">${rows}</ul>
    </section>`;
  }).join("");
}

/* -------------------------------------------------------------- 按成员视图 */

function notifyPersonPreviewGroups(person, data) {
  const memberGroups = new Set((Array.isArray(person.member_group_ids) ? person.member_group_ids : []).map(String));
  return (data.groups || []).filter((group) =>
    String(group.platform_id) === String(person.platform_id)
    && group.members_known !== false && memberGroups.has(String(group.group_id)),
  );
}

function notifyPersonPreviewGroup(person, data, editor) {
  const groups = notifyPersonPreviewGroups(person, data);
  const find = (id) => groups.find((group) => String(group.group_id) === String(id));
  const selected = editor.previewGroup && find(editor.previewGroup);
  if (selected) return selected;
  for (const pair of editor.notifyGroups || []) {
    if (String(pair.platform_id) === String(person.platform_id) && find(pair.group_id)) return find(pair.group_id);
  }
  for (const team of person.teams || []) {
    if (find(team.group_id)) return find(team.group_id);
  }
  return groups[0] || null;
}

function notifyPersonEditorHTML(person, data) {
  const editor = notifications.editing;
  if (!editor || editor.qq !== person.qq || editor.platform !== person.platform_id) return "";
  const groups = data.groups || [];
  const platformGroups = groups.filter((group) => String(group.platform_id) === String(person.platform_id));
  const previewGroups = notifyPersonPreviewGroups(person, data);
  const previewGroup = notifyPersonPreviewGroup(person, data, editor);
  const membershipUnknown = platformGroups.some((group) => group.members_known === false)
    || (platformGroups.length > 0 && !Array.isArray(person.member_group_ids));
  const groupLabel = (group) => group.group_name ? `${group.group_name}（${group.group_id}）` : String(group.group_id);
  const emptyPreview = !platformGroups.length ? "暂无已绑定群，显示个人设置"
    : membershipUnknown ? "暂无法确认成员所在的群，显示个人设置"
    : "该成员不在任何已绑定群，显示个人设置";
  const groupContext = previewGroups.length > 1
    ? `<div class="notify-preview-group"><span>查看群内开关状态</span>
        <select id="notify-preview-group" data-action="notify-preview-group" aria-label="查看群内开关状态" aria-hidden="true" tabindex="-1" ${editor.saving ? "disabled" : ""}>
          ${previewGroups.map((group) => `<option value="${esc(group.group_id)}" ${group === previewGroup ? "selected" : ""}>${esc(groupLabel(group))}</option>`).join("")}
        </select>
        <span>切换群仅用于查看，个人设置跨群共用</span>
      </div>`
    : `<p class="notify-preview-group">${previewGroup ? `当前查看：${esc(groupLabel(previewGroup))}` : emptyPreview}</p>`;
  const membershipNote = membershipUnknown
    ? '<p class="notify-warn">部分群的成员名单读取失败或成员数据未就绪，暂不显示这些群。</p>' : "";
  const subscribed = Array.isArray(editor.notifyGroups) ? editor.notifyGroups : [];
  const hiddenSubscription = subscribed.some((pair) => !previewGroups.some((group) =>
    String(group.platform_id) === String(pair.platform_id) && String(group.group_id) === String(pair.group_id),
  ));
  const hiddenSubscriptionNote = hiddenSubscription
    ? '<p class="notify-warn">未显示的历史订阅会保留，只有确认成员在群时才会实际投递。</p>' : "";
  const emptyDelivery = !platformGroups.length ? "没有已绑定的群可订阅。"
    : membershipUnknown ? "暂无法确认成员所在的群，无法选择投递范围。"
    : "该成员不在任何已绑定群，无法选择投递范围。";
  const chips = previewGroups.length
    ? previewGroups.map((group) => {
      const key = `${group.platform_id}:${group.group_id}`;
      const active = subscribed.some((pair) => `${pair.platform_id}:${pair.group_id}` === key);
      const label = group.group_name ? `${group.group_name}（${group.group_id}）` : String(group.group_id);
      return `<button class="notify-chip${active ? " is-on" : ""}" type="button"
        data-action="notify-toggle-group" data-pair="${esc(key)}"
        aria-pressed="${active ? "true" : "false"}" ${editor.saving ? "disabled" : ""}>
        ${esc(label)}${active ? ICONS.check : ""}
      </button>`;
    }).join("")
    : `<p class="list-empty">${emptyDelivery}</p>`;
  const teams = Array.isArray(person.teams) ? person.teams : [];
  const queue = teams.length
    ? teams.map((team) => {
      const key = `${team.team_id}:${person.qq}`;
      return `<div class="notify-queue-row">
        <span class="cell-sub">${esc(team.name)}</span>
        <span class="status ${team.in_queue ? "status-ok" : "status-warn"}">${team.in_queue ? "在队列" : "已退出"}</span>
        <button class="btn btn-quiet btn-small" type="button" data-action="notify-queue"
          data-team="${esc(team.team_id)}" data-qq="${esc(person.qq)}"
          data-queue-action="${team.in_queue ? "leave" : "join"}"
          ${notifications.saving.has(key) ? "disabled" : ""}>${team.in_queue ? "退出提醒队列" : "加入提醒队列"}</button>
      </div>`;
    }).join("")
    : '<span class="cell-sub">不在任何小队，提醒队列不适用</span>';
  return `<div class="notify-editor" data-editor-for="${esc(person.qq)}">
    <form class="notify-person-form" data-qq="${esc(person.qq)}" data-platform="${esc(person.platform_id)}" novalidate>
      <fieldset class="notify-fieldset">
        <legend>提醒队列</legend>
        <p class="section-note">签到提醒的用户级控制由提醒队列、订阅群、个人时段三项组成；退出队列后状态卡片与名单里仍会显示名字。</p>
        <div class="notify-queue-list">${queue}</div>
      </fieldset>
      <fieldset class="notify-fieldset">
        <legend>投递范围</legend>
        <p class="section-note">决定在哪些群 @ 该成员。未订阅任何群时，不会在任何群 @ 该成员。</p>
        <div class="notify-chip-list">${chips}</div>
        ${membershipNote}${hiddenSubscriptionNote}
        <div class="notify-fieldset-row">
          ${notifyOption({
            id: "notify_card",
            label: "通知卡片",
            help: "开启后，在登记群以外的通知群提醒这位成员时，也会附上小队状态卡片。关闭只影响额外附卡，不影响提醒文字。",
            checked: editor.notifyCard,
            busy: editor.saving,
            action: "notify-toggle-card",
          })}
        </div>
      </fieldset>
      <fieldset class="notify-fieldset">
        <legend>打扰控制</legend>
        <p class="section-note">时段外不 @ 他，状态卡片照常发送；凭证失效提示不受这些设置限制。</p>
        <label class="field notify-window-raw"><span>可被 @ 的时段（HH:MM-HH:MM，多个用英文逗号分隔，留空为全天可 @）</span>
          <input type="text" name="raw_windows" autocomplete="off" spellcheck="false"
            placeholder="例如 18:00-24:00 或 12:00-13:00,19:00-24:00"
            value="${esc(editor.rawWindows)}" ${editor.saving ? "disabled" : ""} /></label>
        <div class="notify-fieldset-row">
          ${notifyOption({
            id: "workday_dnd",
            label: "工作时间免打扰",
            help: "开启后，法定工作日 08:00–18:00 不 @ 这位成员；状态卡片照常发送，凭证失效提示不受此限制。",
            checked: editor.workdayDnd,
            busy: editor.saving,
            action: "notify-toggle-dnd",
          })}
        </div>
      </fieldset>
      <fieldset class="notify-fieldset">
        <legend>通知类型</legend>
        ${groupContext}${membershipNote}
        <div class="notify-kind-grid notify-person-kind-grid">${(data.kinds || []).filter((kind) => kind.user_level && kind.id !== "checkin").map((kind) => {
          const blocked = (previewGroup?.disabled || []).includes(kind.id);
          const personalOn = (editor.notifyKinds || {})[kind.id] ?? (kind.user_default !== false);
          const warning = blocked
            ? `该开关已被群设置关闭，在当前群不会发送。个人原设置为${personalOn ? "开启" : "关闭"}，群重新开启后仍按原设置生效。`
            : "";
          return notifyOption({
            id: `person:${kind.id}`, label: kind.label,
            help: `${NOTIFY_KIND_HELP[kind.id] || kind.note || ""} 个人设置适用于所有群，每个群是否发送还取决于该群的开关。`,
            warning, checked: !blocked && personalOn, busy: editor.saving || blocked,
            action: "notify-toggle-person-kind", dataset: `data-kind="${esc(kind.id)}"`,
          });
        }).join("")}</div>
      </fieldset>
      <div class="notify-actions">
        <button class="btn btn-primary btn-small" type="submit" ${editor.saving ? "disabled" : ""}>${editor.saving ? "正在保存…" : "保存设置"}</button>
        <button class="btn btn-quiet btn-small" type="button" data-action="notify-clear-windows" ${editor.saving ? "disabled" : ""}>恢复全天可 @</button>
        <button class="btn btn-quiet btn-small" type="button" data-action="notify-cancel-person" ${editor.saving ? "disabled" : ""}>取消</button>
        ${editor.error ? `<span class="form-error" role="alert">${esc(editor.error)}</span>` : ""}
      </div>
    </form>
  </div>`;
}

function notifyPeopleHTML(data) {
  const people = data.people || [];
  if (!people.length) {
    return `<section class="notify-block">
      <p class="list-empty">还没有成员被对应到小队，也没有保存任何个人通知设置。</p>
    </section>`;
  }
  const keyword = notifications.search.people.trim().toLowerCase();
  const matched = people.filter((person) => notifyMatchesSearch([person.label, person.qq], keyword));
  const cards = matched.map((person) => {
    const key = `${person.platform_id}:${person.qq}`;
    const editing = notifications.editing?.qq === person.qq
      && notifications.editing?.platform === person.platform_id;
    const verdict = notifyVerdict(person);
    const groups = Array.isArray(person.effective_groups) ? person.effective_groups : [];
    const groupText = groups.length
      ? groups.map((pair) => notifyPairLabel(pair, data)).join("、")
      : "一个都不订阅";
    const name = String(person.label || "").trim();
    const bodyId = domId("notify-person-body", key);
    // 卡片头部整行就是折叠按钮：与小队卡片一致，点标题展开或收起编辑器。
    const header = `${avatar(qqAvatar(person.qq), name || person.qq, "avatar-small")}
      <span class="notify-person-id">
        <span class="cell-title">${name ? esc(name) : `<span class="num">${esc(person.qq)}</span>`}</span>
        ${name ? `<span class="cell-sub num">${esc(person.qq)}</span>` : ""}
      </span>
      <span class="notify-person-side">
        <span class="status">${esc(NOTIFY_SOURCE_LABEL[person.source] || person.source)}</span>
        <span class="notify-verdict is-${esc(verdict.tone)}">${esc(verdict.text)}</span>
      </span>`;
    return `<article class="notify-person${editing ? " is-editing" : ""}" data-person="${esc(key)}">
      <header class="notify-person-head"><h3 class="card-heading"><button class="card-toggle notify-person-toggle" type="button"
        data-action="notify-edit-person" data-qq="${esc(person.qq)}" data-platform="${esc(person.platform_id)}"
        aria-expanded="${editing ? "true" : "false"}" aria-controls="${esc(bodyId)}"
        aria-label="${editing ? "收起" : "展开"}${esc(name || person.qq)}的通知设置">${header}<span class="collapse-indicator" aria-hidden="true"><span class="collapse-toggle-text">${editing ? "收起" : "展开"}</span><svg class="collapse-chevron" viewBox="0 0 24 24"><path d="m6 9.5 6 6 6-6"/></svg></span></button></h3></header>
      <div class="notify-person-body" id="${esc(bodyId)}"${editing ? "" : " hidden"}>
      <dl class="notify-person-facts">
        <div><dt>通知群</dt><dd>${esc(groupText)}</dd></div>
        <div><dt>个人设置</dt><dd class="notify-tags">${notifySummaryChips(person)}</dd></div>
      </dl>
      ${editing ? notifyPersonEditorHTML(person, data) : ""}
      </div>
    </article>`;
  }).join("");
  const body = matched.length
    ? cards
    : `<p class="list-empty">没有匹配“${esc(notifications.search.people.trim())}”的成员。</p>`;
  return `<section class="notify-block notify-people">
    <p class="section-note">每个开关都与群内命令写同一份数据。点击成员卡片的标题展开后按分类修改，保存后立即生效。</p>
    ${body}
  </section>`;
}

/* ---------------------------------------------------------------- 命令对照 */

/** 搜索框随视图切换：按群搜群名/群号，按成员搜昵称/QQ。 */
function syncNotifySearchControl() {
  const bar = $("notify-search-bar");
  const input = $("notify-search");
  if (!bar || !input) return;
  const peopleView = notifications.view === "people";
  const placeholder = peopleView ? "搜索用户名或 QQ" : "搜索群名或群号";
  // 搜索框跟着「群设置优先」那一行渲染，数据没到时不显示空输入框。
  bar.hidden = !notifications.data;
  input.placeholder = placeholder;
  const label = $("notify-search-label");
  if (label) label.textContent = placeholder;
  // 重绘时保留输入框里的内容与光标，避免打字时被替换掉。
  const value = notifications.search[notifications.view];
  if (input.value !== value) input.value = value;
}

/**
 * 重绘通知页。
 *
 * `bodyOnly` 只换列表内容，保留页签与搜索框那一层。搜索框就在页签那一层里，
 * 整层重设 innerHTML 会把正在输入的输入框一起换掉，焦点跳到 BODY，
 * 之后敲的字符都进不来（#55）。输入时用 `bodyOnly: true`。
 */
function renderNotifications({ bodyOnly = false } = {}) {
  const container = $("notify-content");
  if (!container) return;
  const data = notifications.data;
  const globalSlot = $("notify-global");
  if (data === null) {
    container.innerHTML = notifications.loading
      ? '<div class="loading"><div class="skeleton skeleton-head"></div><div class="skeleton skeleton-card"></div></div>'
      : "";
    if (globalSlot) globalSlot.innerHTML = "";
    syncNotifySearchControl();
    return;
  }
  // 全局开关固定在页签顶部，不随「按群 / 按成员」切换而重绘位置。
  if (globalSlot) globalSlot.innerHTML = notifyGlobalHTML(data);
  const body = notifications.view === "people"
    ? notifyPeopleHTML(data)
    : notifyGroupsHTML(data);
  // 页签与搜索框渲染在 #notify-view-body 外面，列表单独一层，搜索时只动这一层。
  const bodySlot = $("notify-view-body");
  if (bodyOnly && bodySlot) {
    bodySlot.innerHTML = body;
  } else {
    container.innerHTML = [
      notifyViewTabsHTML(data),
      `<div class="notify-view-body" id="notify-view-body">${body}</div>`,
    ].join("");
  }
  syncNotifySearchControl();
  // 单测只取通知段时会缺设置控件与定时模块的函数，这里按需调用。
  if (typeof enhanceSelect === "function") enhanceSelect(container.querySelector?.('[data-action="notify-preview-group"]'));
  if (typeof renderCheckinMutedNote === "function") renderCheckinMutedNote();
}

function notifyEditingFor(button) {
  const platform = button.dataset.platform || "";
  const qq = button.dataset.qq || "";
  const person = (notifications.data?.people || []).find(
    (row) => row.qq === qq && row.platform_id === platform,
  );
  if (!person) return null;
  return {
    platform,
    qq,
    notifyGroups: Array.isArray(person.notify_groups)
      ? person.notify_groups.map((pair) => ({...pair}))
      : // 未显式设置时用生效值起步，保存后变成显式订阅。
        (person.effective_groups || []).map((pair) => ({...pair})),
    notifyCard: person.notify_card === true,
    rawWindows: Array.isArray(person.reminder_windows) ? person.reminder_windows.join(",") : "",
    workdayDnd: person.workday_dnd === true,
    notifyKinds: {...(person.notify_kinds || {})},
    previewGroup: "",
    saving: false,
    error: "",
  };
}

async function saveNotifyPerson(form) {
  const editor = notifications.editing;
  if (!editor || editor.saving) return;
  const rawText = String(new FormData(form).get("raw_windows") ?? "").trim();
  editor.rawWindows = rawText;
  editor.error = "";
  editor.saving = true;
  renderNotifications();
  try {
    await bridge.apiPost("panel/user-settings", {
      platform_id: editor.platform,
      qq: editor.qq,
      reminder_windows: rawText,
      workday_dnd: Boolean(editor.workdayDnd),
      notify_kinds: editor.notifyKinds,
      notify_groups: Array.isArray(editor.notifyGroups) ? editor.notifyGroups : [],
      notify_card: Boolean(editor.notifyCard),
    });
    notifications.editing = null;
    await Promise.all([loadNotifications(), loadOverview().catch(() => {})]);
    renderAll();
    showToast("通知设置已保存");
  } catch (error) {
    editor.saving = false;
    editor.error = error?.message || "保存失败，请检查时段格式";
    renderNotifications();
  }
}

const NOTIFY_SWITCH_META = {
  notify_link_missing: { label: "活动链接缺失提醒", off: "关闭后链接缺失时不再私聊管理员。" },
  invalid_credential: { label: "凭证失效提示", off: "关闭后成员凭证失效不会被通知，可能导致整月自动领取失败。" },
};

async function toggleNotifyGlobal(button) {
  const key = button.dataset.switchId;
  if (!key || notifications.saving.has(key)) return;
  const current = notifications.data?.switches?.[key] !== false;
  const next = !current;
  // 关闭是「少发一类消息」，影响所有群，容易误触，所以只在关闭时二次确认。
  if (!next) {
    const meta = NOTIFY_SWITCH_META[key] || { label: "通知开关", off: "" };
    openConfirm({
      title: `关闭「${meta.label}」？`,
      text: `${meta.off}\n\n这项设置影响所有群与所有人。`,
      confirmText: "确认关闭",
      onConfirm: () => applyNotifyGlobal(key, next),
    });
    return;
  }
  await applyNotifyGlobal(key, next);
}

async function applyNotifyGlobal(key, next) {
  if (notifications.saving.has(key)) return;
  notifications.saving.add(key);
  renderNotifications();
  try {
    await bridge.apiPost("panel/settings", { [key]: next });
    notifications.data.switches[key] = next;
    await loadOverview().catch(() => {});
    renderAll();
    showToast(next ? "已开启" : "已关闭");
  } catch (error) {
    showToast(error?.message || "保存失败", "bad");
  } finally {
    notifications.saving.delete(key);
    renderNotifications();
  }
}

async function toggleGroupNotify(button) {
  const {platform, group, kind} = button.dataset;
  if (!platform || !group || !kind) return;
  const key = `${kind}:${platform}:${group}`;
  if (notifications.saving.has(key)) return;
  const row = (notifications.data?.groups || []).find(
    (item) => String(item.platform_id) === platform && String(item.group_id) === group,
  );
  const next = (row?.disabled || []).includes(kind);
  const meta = (notifications.data?.kinds || []).find((item) => item.id === kind);
  if (!next) {
    openConfirm({
      title: `关闭本群「${meta?.label || kind}」？`,
      text: NOTIFY_SWITCH_META[kind]?.off || "关闭后本群不再收到此类消息，其他群不受影响。",
      risk: kind === "invalid_credential", confirmText: "确认关闭",
      onConfirm: () => applyGroupNotify(platform, group, kind, false),
    });
    return;
  }
  await applyGroupNotify(platform, group, kind, true);
}

async function applyGroupNotify(platform, group, kind, next) {
  const key = `${kind}:${platform}:${group}`;
  if (notifications.saving.has(key)) return;
  notifications.saving.add(key);
  renderNotifications();
  try {
    await bridge.apiPost("panel/group-notify", {platform_id: platform, group_id: group, kind, muted: !next});
    await Promise.all([loadNotifications(), loadOverview()]);
    renderAll();
    showToast(next ? "已开启本群通知" : "已关闭本群通知");
  } catch (error) {
    showToast(error?.message || "保存失败", "bad");
  } finally {
    notifications.saving.delete(key);
    renderNotifications();
  }
}

async function toggleGroupSubscription(button) {
  const platform = button.dataset.platform || "";
  const group = button.dataset.group || "";
  const qq = button.dataset.qq || "";
  if (!platform || !group || !qq) return;
  const key = `${platform}:${group}:${qq}`;
  if (notifications.saving.has(key)) return;
  const person = (notifications.data?.people || []).find(
    (row) => row.qq === qq && row.platform_id === platform,
  );
  const subscribed = (person?.effective_groups || []).some(
    (pair) => String(pair.platform_id) === platform && String(pair.group_id) === group,
  );
  notifications.saving.add(key);
  renderNotifications();
  try {
    await bridge.apiPost("panel/notification-queue", {
      target: "group",
      platform_id: platform,
      group_id: group,
      qq,
      action: subscribed ? "leave" : "join",
    });
    await loadNotifications();
    showToast(subscribed ? "已取消在本群 @ 他" : "已在本群 @ 他");
  } catch (error) {
    showToast(error?.message || "操作失败", "bad");
  } finally {
    notifications.saving.delete(key);
    renderNotifications();
  }
}

async function changeNotifyQueue(button) {
  const teamId = button.dataset.team;
  const qq = button.dataset.qq;
  const action = button.dataset.queueAction;
  if (!teamId || !qq || !action) return;
  const key = `${teamId}:${qq}`;
  if (notifications.saving.has(key)) return;
  notifications.saving.add(key);
  renderNotifications();
  try {
    const res = await bridge.apiPost("panel/notification-queue", {
      target: "team",
      team_id: teamId,
      qq,
      action,
    });
    await loadNotifications();
    await loadOverview().catch(() => {});
    renderAll();
    showToast(res?.in_queue ? "已加入提醒队列" : "已退出提醒队列");
  } catch (error) {
    showToast(error?.message || "操作失败", "bad");
  } finally {
    notifications.saving.delete(key);
    renderNotifications();
  }
}

$("notify-refresh")?.addEventListener("click", () => loadNotifications({ force: true }));

// 全局开关在 #notify-global，视图主体在 #notify-content，两者都会被重绘替换，
// 所以统一挂在页签容器 #panel-notifications 上（它不随渲染重建）。
$("panel-notifications")?.addEventListener("click", async (event) => {
  const target = event.target.closest("[data-action]");
  if (!target || target.disabled) return;
  const action = target.dataset.action;
  const fromKeyboard = event.detail === 0;
  const onSwitch = () => fromKeyboard || Boolean(event.target.closest(".switch-track"));

  if (action === "notify-mode-help") {
    // 问号只负责展开说明，不触发任何写入；展开状态交给 CSS 的 hover/focus 处理。
    return;
  }
  if (action === "notify-help") {
    toggleNotifyHelp(target);
    return;
  }
  if (action === "notify-toggle-global") {
    if (!onSwitch()) return;
    await toggleNotifyGlobal(target);
    return;
  }
  if (action === "notify-toggle-group-kind") {
    if (!onSwitch()) return;
    await toggleGroupNotify(target);
    return;
  }
  if (action === "notify-view") {
    notifications.view = target.dataset.view === "people" ? "people" : "groups";
    renderNotifications();
    $("notify-content")?.querySelector(`[data-action="notify-view"][data-view="${notifications.view}"]`)?.focus();
    return;
  }
  if (action === "notify-toggle-group-sub") {
    if (!onSwitch()) return;
    await toggleGroupSubscription(target);
    return;
  }
  if (action === "notify-queue") {
    await changeNotifyQueue(target);
    return;
  }
  if (action === "notify-edit-person") {
    if (notifications.editing?.saving) return;
    const editing = notifications.editing;
    const closing = Boolean(editing)
      && editing.qq === target.dataset.qq
      && editing.platform === target.dataset.platform;
    notifications.editing = closing ? null : notifyEditingFor(target);
    renderNotifications();
    // 重绘后旧按钮已移除，把焦点交回同一张卡片的新头部，键盘可以继续操作。
    $("notify-content")?.querySelector(
      `[data-action="notify-edit-person"][data-qq="${cssAttr(target.dataset.qq)}"][data-platform="${cssAttr(target.dataset.platform)}"]`,
    )?.focus();
    return;
  }
  if (action === "notify-cancel-person") {
    if (notifications.editing?.saving) return;
    notifications.editing = null;
    renderNotifications();
    return;
  }
  if (action === "notify-clear-windows") {
    const editor = notifications.editing;
    if (!editor || editor.saving) return;
    editor.rawWindows = "";
    const form = target.closest(".notify-person-form");
    const input = form?.querySelector('input[name="raw_windows"]');
    if (input) input.value = "";
    editor.error = "";
    return;
  }
  if (action === "notify-toggle-group") {
    const editor = notifications.editing;
    if (!editor || editor.saving) return;
    const pair = String(target.dataset.pair || "");
    if (!pair.includes(":")) return;
    const [platformId, groupId] = pair.split(":");
    const person = (notifications.data?.people || []).find(
      (row) => row.qq === editor.qq && row.platform_id === editor.platform,
    );
    if (!person || !notifyPersonPreviewGroups(person, notifications.data).some(
      (group) => String(group.platform_id) === platformId && String(group.group_id) === groupId,
    )) return;
    const exists = editor.notifyGroups.some(
      (item) => String(item.platform_id) === platformId && String(item.group_id) === groupId,
    );
    editor.notifyGroups = exists
      ? editor.notifyGroups.filter(
        (item) => !(String(item.platform_id) === platformId && String(item.group_id) === groupId),
      )
      : [...editor.notifyGroups, {platform_id: platformId, group_id: groupId}];
    editor.error = "";
    renderNotifications();
    return;
  }
  if (action === "notify-toggle-person-kind") {
    if (!onSwitch()) return;
    const editor = notifications.editing;
    const kind = target.dataset.kind;
    if (!editor || editor.saving || !kind) return;
    const person = (notifications.data?.people || []).find(
      (row) => row.qq === editor.qq && row.platform_id === editor.platform,
    );
    const group = person && notifyPersonPreviewGroup(person, notifications.data, editor);
    if ((group?.disabled || []).includes(kind)) return;
    const apply = () => { editor.notifyKinds[kind] = editor.notifyKinds[kind] === false; renderNotifications(); };
    if (kind === "invalid_credential" && editor.notifyKinds[kind] !== false) {
      openConfirm({title: "关闭成员凭证失效提示？", text: NOTIFY_SWITCH_META.invalid_credential.off,
        risk: true, confirmText: "确认关闭", onConfirm: apply});
    } else apply();
    return;
  }
  if (action === "notify-toggle-dnd" || action === "notify-toggle-failure" || action === "notify-toggle-card") {
    if (!onSwitch()) return;
    const editor = notifications.editing;
    if (!editor || editor.saving) return;
    if (action === "notify-toggle-dnd") editor.workdayDnd = !editor.workdayDnd;
    else if (action === "notify-toggle-failure") editor.failureNotify = !editor.failureNotify;
    else editor.notifyCard = !editor.notifyCard;
    renderNotifications();
    return;
  }
});

$("notify-content")?.addEventListener("input", (event) => {
  // 搜索框跟着视图重绘，必须用委托，不能直接绑在输入框上。
  if (event.target.id === "notify-search") {
    notifications.search[notifications.view] = event.target.value;
    // 只换列表：整层重绘会把正在输入的搜索框本身也替换掉，焦点跳到 BODY（#55）。
    renderNotifications({ bodyOnly: true });
    return;
  }
  if (event.target.matches('.notify-person-form input[name="raw_windows"]') && notifications.editing) {
    notifications.editing.rawWindows = event.target.value;
  }
});

$("notify-content")?.addEventListener("change", (event) => {
  if (!event.target.matches('[data-action="notify-preview-group"]')) return;
  const editor = notifications.editing;
  if (!editor || editor.saving) return;
  editor.previewGroup = event.target.value;
  renderNotifications();
  $("notify-content")?.querySelector(".notify-preview-group .select-trigger")?.focus();
});

document.addEventListener("click", (event) => {
  if (!event.target.closest?.(".notify-help")) closeNotifyHelp();
});
for (const id of ["panel-notifications", "panel-schedule", "panel-credentials"]) {
  $(id)?.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const button = document.querySelector('.notify-help-button[aria-expanded="true"]');
    if (!button) return;
    closeNotifyHelp();
    button.focus();
  });
}
document.addEventListener("scroll", (event) => {
  if (!event.target.closest?.(".notify-help-popover")) closeNotifyHelp();
}, true);
window.addEventListener?.("resize", () => closeNotifyHelp());

$("notify-content")?.addEventListener("submit", async (event) => {
  const form = event.target.closest(".notify-person-form");
  if (!form) return;
  event.preventDefault();
  await saveNotifyPerson(form);
});

/* ------------------------------------------------------------------ 设置控件 */

const pad2 = (value) => String(value).padStart(2, "0");
const localNow = () => {
  const now = new Date();
  return {
    year: now.getFullYear(), month: now.getMonth(), day: now.getDate(),
    hour: now.getHours(), minute: now.getMinutes(),
  };
};

function parseLocalDateTime(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(value || "");
  if (!match) return null;
  return {
    year: Number(match[1]), month: Number(match[2]) - 1, day: Number(match[3]),
    hour: Number(match[4]), minute: Number(match[5]),
  };
}

function dispatchPickerChange(input) {
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.dispatchEvent(new Event("change", { bubbles: true }));
}

function closePickerMenus(except = null) {
  document.querySelectorAll(".select-menu, .picker-popover").forEach((menu) => {
    if (menu !== except) menu.hidden = true;
  });
  document.querySelectorAll(".select-trigger[aria-expanded='true'], .picker-trigger[aria-expanded='true']")
    .forEach((trigger) => {
      if (!except || trigger.getAttribute("aria-controls") !== except.id) trigger.setAttribute("aria-expanded", "false");
    });
}

// 弹层的点击处理会重建弹层，被点的按钮此时已脱离文档，target.closest() 找不到外层容器。
// composedPath() 是派发时固定的路径，不受之后的 DOM 重建影响。
const clickedInside = (event, selector) =>
  event.composedPath().some((node) => node instanceof Element && node.matches(selector));

document.addEventListener("click", (event) => {
  if (!clickedInside(event, ".custom-select, .picker-shell")) closePickerMenus();
  if (state.claimOpen && !clickedInside(event, ".claim-picker")) {
    state.claimOpen = null;
    renderTeams();
  }
});

window.addEventListener("resize", () => closePickerMenus());
document.addEventListener("scroll", (event) => {
  if (!event.target?.closest?.(".picker-popover") && document.querySelector(".picker-popover.is-floating:not([hidden])")) closePickerMenus();
}, true);

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    const pickerTrigger = document.querySelector(".picker-trigger[aria-expanded='true']");
    closePickerMenus();
    pickerTrigger?.focus();
    if (state.claimOpen) {
      event.preventDefault();
      const sep = state.claimOpen.lastIndexOf(":");
      const teamId = sep === -1 ? state.claimOpen : state.claimOpen.slice(0, sep);
      const memberId = sep === -1 ? "" : state.claimOpen.slice(sep + 1);
      state.claimOpen = null;
      renderTeams();
      document.querySelector(
        `.claim-trigger[data-team="${cssAttr(teamId)}"][data-member="${cssAttr(memberId)}"]`,
      )?.focus();
    }
    return;
  }
  const trigger = event.target?.closest?.(".claim-trigger");
  if (trigger && !trigger.disabled && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
    event.preventDefault();
    const key = `${trigger.dataset.team}:${trigger.dataset.member}`;
    if (state.claimOpen !== key) {
      state.claimOpen = key;
      renderTeams();
      alignOpenClaimMenu();
    }
    const options = [
      ...document.querySelectorAll(".claim-picker.is-open .claim-option:not(:disabled)"),
    ];
    options[event.key === "ArrowUp" ? options.length - 1 : 0]?.focus();
    return;
  }
  const menu = event.target?.closest?.(".claim-menu");
  if (menu && ["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
    const options = [...menu.querySelectorAll(".claim-option:not(:disabled)")];
    if (!options.length) return;
    event.preventDefault();
    const index = options.indexOf(document.activeElement);
    if (event.key === "Home") {
      options[0]?.focus();
    } else if (event.key === "End") {
      options[options.length - 1]?.focus();
    } else if (event.key === "ArrowDown") {
      options[index === -1 ? 0 : (index + 1) % options.length]?.focus();
    } else {
      options[index <= 0 ? options.length - 1 : index - 1]?.focus();
    }
  }
});

function enhanceSelect(select) {
  if (!select || select.dataset.customized) return;
  select.dataset.customized = "true";
  const wrapper = document.createElement("span");
  wrapper.className = "custom-select";
  select.parentNode.insertBefore(wrapper, select);
  wrapper.append(select);
  select.classList.add("custom-select-native");

  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "select-trigger";
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");
  const menu = document.createElement("div");
  menu.className = "select-menu";
  menu.id = `${select.id}-menu`;
  menu.hidden = true;
  menu.setAttribute("role", "listbox");
  trigger.setAttribute("aria-controls", menu.id);
  wrapper.prepend(trigger, menu);

  const render = () => {
    const selected = select.options[select.selectedIndex];
    const label = select.getAttribute("aria-label");
    const description = select.getAttribute("aria-describedby");
    trigger.disabled = select.disabled;
    if (label) trigger.setAttribute("aria-label", `${label}：${selected?.textContent || "请选择"}`);
    if (description) trigger.setAttribute("aria-describedby", description);
    trigger.setAttribute("aria-invalid", String(select.getAttribute("aria-invalid") === "true"));
    trigger.innerHTML = `<span>${esc(selected?.textContent || "请选择")}</span><span class="select-chevron" aria-hidden="true"></span>`;
    menu.innerHTML = [...select.options].map((option) => {
      const badge = option.disabled && option.dataset?.disabledBadge;
      return `<button type="button" class="select-option${option.selected ? " is-selected" : ""}" role="option" aria-selected="${option.selected}" data-value="${esc(option.value)}"${option.disabled ? ' disabled aria-disabled="true"' : ""}><span>${esc(option.textContent)}</span>${badge ? `<span class="select-option-badge">${esc(badge)}</span>` : ""}</button>`;
    }).join("");
  };
  const setOpen = (open) => {
    if (open) closePickerMenus(menu);
    menu.hidden = !open;
    trigger.setAttribute("aria-expanded", String(open));
    if (open) (menu.querySelector(".is-selected:not(:disabled)") || menu.querySelector(".select-option:not(:disabled)"))?.focus();
  };
  trigger.addEventListener("click", () => setOpen(menu.hidden));
  trigger.addEventListener("keydown", (event) => {
    if (["Enter", " ", "ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      setOpen(true);
    }
  });
  menu.addEventListener("click", (event) => {
    const option = event.target.closest(".select-option");
    if (!option || option.disabled) return;
    select.value = option.dataset.value;
    dispatchPickerChange(select);
    render();
    setOpen(false);
    trigger.focus();
  });
  menu.addEventListener("keydown", (event) => {
    const options = [...menu.querySelectorAll(".select-option:not(:disabled)")];
    const index = options.indexOf(document.activeElement);
    if (event.key === "Escape") {
      event.preventDefault();
      setOpen(false);
      trigger.focus();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!options.length) return;
      options[(index + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length]?.focus();
    } else if (event.key === "Home" || event.key === "End") {
      event.preventDefault();
      options[event.key === "Home" ? 0 : options.length - 1]?.focus();
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      document.activeElement?.click();
    }
  });
  select.addEventListener("change", render);
  select._syncPicker = render;
  render();
}

function createPickerShell(input, className, label) {
  if (!input || input.dataset.customized) return null;
  input.dataset.customized = "true";
  const wrapper = document.createElement("span");
  wrapper.className = `picker-shell ${className}`;
  input.parentNode.insertBefore(wrapper, input);
  wrapper.append(input);
  input.classList.add("picker-native");
  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "picker-trigger";
  trigger.setAttribute("aria-haspopup", "dialog");
  trigger.setAttribute("aria-label", label);
  trigger.setAttribute("aria-expanded", "false");
  const popover = document.createElement("div");
  popover.className = "picker-popover";
  popover.setAttribute("role", "dialog");
  popover.setAttribute("aria-label", label);
  popover.id = `${input.id}-popover`;
  popover.hidden = true;
  trigger.setAttribute("aria-controls", popover.id);
  wrapper.prepend(trigger, popover);
  return { wrapper, input, trigger, popover };
}

function formatDateTime(value) {
  const parts = parseLocalDateTime(value);
  if (!parts) return "不限时间";
  return `${parts.year}年${parts.month + 1}月${parts.day}日 ${pad2(parts.hour)}:${pad2(parts.minute)}`;
}

function createDateTimePicker(input, label) {
  const shell = createPickerShell(input, "datetime-picker", label);
  if (!shell) return;
  const { trigger, popover } = shell;
  const draft = { value: "", year: 0, month: 0, day: 0, hour: 0, minute: 0, viewYear: 0, viewMonth: 0 };
  const updateTrigger = () => {
    trigger.innerHTML = `<span class="picker-trigger-icon" aria-hidden="true">◷</span><span>${esc(formatDateTime(input.value))}</span><span class="picker-chevron" aria-hidden="true"></span>`;
    trigger.classList.toggle("is-empty", !input.value);
  };
  const currentParts = () => parseLocalDateTime(input.value) || localNow();
  const render = () => {
    const first = new Date(draft.viewYear, draft.viewMonth, 1);
    const leading = first.getDay();
    const days = new Date(draft.viewYear, draft.viewMonth + 1, 0).getDate();
    const today = localNow();
    const monthLabel = new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "long" }).format(first);
    const cells = [];
    for (let index = 0; index < leading; index += 1) cells.push('<span class="calendar-empty" aria-hidden="true"></span>');
    for (let day = 1; day <= days; day += 1) {
      const selected = draft.year === draft.viewYear && draft.month === draft.viewMonth && draft.day === day;
      const isToday = today.year === draft.viewYear && today.month === draft.viewMonth && today.day === day;
      cells.push(`<button type="button" class="calendar-day${selected ? " is-selected" : ""}${isToday ? " is-today" : ""}" data-day="${day}">${day}</button>`);
    }
    popover.innerHTML = `<div class="picker-head"><button type="button" class="picker-nav" data-month="-1" aria-label="上个月">‹</button><strong>${esc(monthLabel)}</strong><button type="button" class="picker-nav" data-month="1" aria-label="下个月">›</button></div>
      <div class="calendar-weekdays"><span>日</span><span>一</span><span>二</span><span>三</span><span>四</span><span>五</span><span>六</span></div>
      <div class="calendar-grid">${cells.join("")}</div>
      <div class="picker-time-row"><span>时间</span><label><span class="visually-hidden">小时</span><input class="picker-number" data-part="hour" inputmode="numeric" maxlength="2" value="${pad2(draft.hour)}" /></label><b>:</b><label><span class="visually-hidden">分钟</span><input class="picker-number" data-part="minute" inputmode="numeric" maxlength="2" value="${pad2(draft.minute)}" /></label></div>
      <div class="picker-actions"><button type="button" class="btn btn-quiet btn-small" data-picker-action="clear">清除</button><span></span><button type="button" class="btn btn-primary btn-small" data-picker-action="done">完成</button></div>`;
  };
  const open = () => {
    const parts = currentParts();
    Object.assign(draft, parts, { viewYear: parts.year, viewMonth: parts.month });
    render();
    closePickerMenus(popover);
    popover.hidden = false;
    trigger.setAttribute("aria-expanded", "true");
    popover.querySelector(".picker-number")?.focus();
  };
  const close = () => {
    popover.hidden = true;
    trigger.setAttribute("aria-expanded", "false");
  };
  const commit = () => {
    const hour = Math.min(23, Math.max(0, Number(draft.hour) || 0));
    const minute = Math.min(59, Math.max(0, Number(draft.minute) || 0));
    input.value = `${draft.year}-${pad2(draft.month + 1)}-${pad2(draft.day)}T${pad2(hour)}:${pad2(minute)}`;
    dispatchPickerChange(input);
    updateTrigger();
    close();
    trigger.focus();
  };
  trigger.addEventListener("click", () => (popover.hidden ? open() : close()));
  popover.addEventListener("click", (event) => {
    const monthButton = event.target.closest("[data-month]");
    if (monthButton) {
      draft.viewMonth += Number(monthButton.dataset.month);
      if (draft.viewMonth < 0) { draft.viewMonth = 11; draft.viewYear -= 1; }
      if (draft.viewMonth > 11) { draft.viewMonth = 0; draft.viewYear += 1; }
      render();
      return;
    }
    const dayButton = event.target.closest("[data-day]");
    if (dayButton) {
      draft.day = Number(dayButton.dataset.day);
      draft.year = draft.viewYear;
      draft.month = draft.viewMonth;
      render();
      return;
    }
    const action = event.target.closest("[data-picker-action]")?.dataset.pickerAction;
    if (action === "clear") {
      input.value = "";
      dispatchPickerChange(input);
      updateTrigger();
      close();
      trigger.focus();
    } else if (action === "done") commit();
  });
  popover.addEventListener("input", (event) => {
    const part = event.target.dataset.part;
    if (!part) return;
    const value = String(event.target.value).replace(/\D/g, "").slice(0, 2);
    draft[part] = Number(value || 0);
    event.target.value = value;
  });
  input._syncPicker = updateTrigger;
  input.addEventListener("change", updateTrigger);
  updateTrigger();
}

function createTimePicker(input, label) {
  const shell = createPickerShell(input, "time-picker", label);
  if (!shell) return;
  const { trigger, popover } = shell;
  const allow24 = input.dataset?.allow24 === "true";
  const floating = input.dataset?.floating === "true";
  const emptyLabel = input.dataset?.emptyLabel || label;
  const draft = { hour: 0, minute: 0 };
  const updateTrigger = () => {
    const display = input.dataset?.rewardMode === "global" ? "跟随全局" : input.value || emptyLabel;
    trigger.innerHTML = `<span class="picker-trigger-icon" aria-hidden="true">◷</span><span>${esc(display)}</span><span class="picker-chevron" aria-hidden="true"></span>`;
    trigger.classList.toggle("is-empty", !input.value && input.dataset?.rewardMode !== "global");
    trigger.disabled = input.disabled;
    trigger.setAttribute("aria-label", `${label}：${display}`);
  };
  const render = () => {
    const hourCount = allow24 ? 25 : 24;
    const hours = Array.from({ length: hourCount }, (_, hour) => `<button type="button" class="time-option${draft.hour === hour ? " is-selected" : ""}" data-hour="${hour}">${pad2(hour)}</button>`).join("");
    const minuteOptions = draft.hour === 24 ? [0] : Array.from({ length: 60 }, (_, minute) => minute);
    const minutes = minuteOptions.map((minute) => `<button type="button" class="time-option${draft.minute === minute ? " is-selected" : ""}" data-minute="${minute}">${pad2(minute)}</button>`).join("");
    popover.innerHTML = `<div class="time-picker-title">${esc(label)}</div><div class="time-option-groups"><div><span class="time-option-label">小时</span><div class="time-options hours">${hours}</div></div><div><span class="time-option-label">分钟</span><div class="time-options minutes">${minutes}</div></div></div><div class="picker-actions"><button type="button" class="btn btn-quiet btn-small" data-picker-action="clear">${esc(input.dataset?.clearLabel || "清除")}</button><span></span>${input.dataset?.followGlobal === "true" ? '<button type="button" class="btn btn-quiet btn-small" data-picker-action="global">跟随全局</button>' : ""}<button type="button" class="btn btn-primary btn-small" data-picker-action="done">${esc(input.dataset?.doneLabel || "完成")}</button></div>`;
  };
  const open = () => {
    const match = /^(\d{2}):(\d{2})$/.exec(input.value);
    draft.hour = match ? Number(match[1]) : 12;
    draft.minute = match ? Number(match[2]) : 0;
    if (draft.hour === 24) draft.minute = 0;
    render();
    closePickerMenus(popover);
    popover.hidden = false;
    trigger.setAttribute("aria-expanded", "true");
    if (floating) {
      popover.classList.add("is-floating");
      const bounds = trigger.getBoundingClientRect();
      const width = popover.getBoundingClientRect().width;
      const height = Math.min(popover.scrollHeight, window.innerHeight - 24);
      popover.style.left = `${Math.max(12, Math.min(bounds.left, window.innerWidth - width - 12))}px`;
      popover.style.top = `${Math.max(12, bounds.bottom + height + 8 < window.innerHeight ? bounds.bottom + 8 : bounds.top - height - 8)}px`;
      popover.style.maxHeight = `${window.innerHeight - 24}px`;
    }
  };
  const close = () => {
    popover.hidden = true;
    trigger.setAttribute("aria-expanded", "false");
  };
  trigger.addEventListener("click", () => (popover.hidden ? open() : close()));
  popover.addEventListener("click", (event) => {
    const hour = event.target.closest("[data-hour]")?.dataset.hour;
    const minute = event.target.closest("[data-minute]")?.dataset.minute;
    if (hour != null) {
      draft.hour = Number(hour);
      if (draft.hour === 24) draft.minute = 0;
      render();
    }
    if (minute != null) { draft.minute = draft.hour === 24 ? 0 : Number(minute); render(); }
    const action = event.target.closest("[data-picker-action]")?.dataset.pickerAction;
    if (action === "clear" || action === "global" && input.dataset?.followGlobal === "true") {
      input.value = "";
      if (input.dataset?.followGlobal === "true") input.dataset.rewardMode = action === "global" ? "global" : "custom";
      dispatchPickerChange(input);
      updateTrigger();
      close();
      trigger.focus();
    } else if (action === "done") {
      if (input.dataset?.followGlobal === "true") input.dataset.rewardMode = "custom";
      input.value = `${pad2(draft.hour)}:${pad2(draft.minute)}`;
      dispatchPickerChange(input);
      updateTrigger();
      close();
      trigger.focus();
    }
  });
  input._syncPicker = updateTrigger;
  input.addEventListener("change", updateTrigger);
  updateTrigger();
}

/* ------------------------------------------------------------------ 定时与设置 */

function setupCustomSettingsControls() {
  enhanceSelect($("card-theme"));
  enhanceSelect($("web-theme"));
  enhanceSelect($("logs-plugin-level"));
  for (const kind of ["claim", "supercore"]) {
    enhanceSelect($(`${kind}-time-source`));
    createTimePicker($(`${kind}-time-input`), "新增领取时刻");
  }
  createTimePicker($("time-input"), "新增提醒时刻");
  createTimePicker($("link-check-input"), "新增巡检时刻");
  for (const [id, label] of [
    ["fallback-claim-time", "兜底领取时刻"],
    ["month-end-reset-time", "月末自动清空时间"],
  ]) createTimePicker($(id), label);
}

/* 流程编号按用途分组展示，组内顺序即页面顺序；一组一块四列网格。 */
const FLOW_GROUPS = [
  { title: "小队", items: [["team_info", "小队信息"], ["team_points", "小队积分"], ["quota", "本人资格"]] },
  {
    title: "签到与任务",
    items: [
      ["daily_checkin", "每日签到"], ["paid_checkin", "氪金签到"],
      ["share_daily_task", "每日任务分享"], ["claim_daily_task", "每日任务领取"],
    ],
  },
  {
    title: "登录礼",
    items: [
      ["daily_login_reward", "每日登录礼"], ["login_streak_7", "累登礼 7 天"],
      ["login_streak_15", "累登礼 15 天"], ["login_streak_28", "累登礼 28 天"],
    ],
  },
  {
    title: "消费与累充",
    items: [
      ["daily_spend_reward", "每日消费礼"], ["spend_198", "消费累充 198 元"],
      ["spend_328", "消费累充 328 元"], ["spend_648", "消费累充 648 元"],
      ["spend_1280", "消费累充 1280 元"], ["spend_1980", "消费累充 1980 元"],
      ["spend_3280", "消费累充 3280 元"],
    ],
  },
  {
    title: "小队奖励",
    items: [
      ["team_gift", "成行礼"], ["team_points_10", "积分礼 10"], ["team_points_50", "积分礼 50"],
      ["team_points_100", "积分礼 100"], ["team_points_200", "积分礼 200"], ["team_points_300", "积分礼 300"],
    ],
  },
];

function renderTimes() {
  $("time-list").innerHTML = state.times.length
    ? state.times.map((time) => `<li class="time-chip"><span class="num">${esc(time)}</span>
        <button type="button" class="time-remove" data-time="${esc(time)}" aria-label="删除 ${esc(time)}">${ICONS.close}</button></li>`).join("")
    : '<li class="list-empty">没有提醒时刻，插件不会发提醒。</li>';
  renderCheckinMutedNote();
}

// #41 有群关掉签到提醒时，在提醒时刻卡片上点明是哪几个群，避免「以为提醒坏了」。
// 关闭清单由通知模块写入 state.checkinMutedGroups，这里只负责渲染。
function renderScheduleNotifyNotes() {
  const groups = state.groupNotify || [];
  const definitions = [
    ["checkin-muted-note", ["checkin", "all_done", "tier_congrats"]],
    ["claim-notify-note", ["rewards", "auto_claimed", "checkin_success", "failure", "invalid_credential"]],
    ["supercore-notify-note", ["supercore_failure", "invalid_credential"]],
  ];
  const labels = {checkin: "签到提醒", all_done: "全员已签提示", tier_congrats: "档位恭喜", rewards: "领奖提示", auto_claimed: "代领回执", checkin_success: "签到成功", failure: "个人失败提醒", supercore_failure: "超核奖励失败", invalid_credential: "凭证失效提示"};
  for (const [id, kinds] of definitions) {
    const note = $(id);
    if (!note) continue;
    const lines = groups.flatMap((group) => {
      const closed = (group.disabled || []).filter((kind) => kinds.includes(kind));
      if (!closed.length) return [];
      const risk = closed.includes("invalid_credential") ? "（风险：成员凭证失效不会被通知）" : "";
      return [`${group.group_name || group.group_id} 已关闭${closed.map((kind) => labels[kind]).join("、")}${risk}`];
    });
    note.hidden = !lines.length;
    note.textContent = lines.join("；");
  }
  const link = $("link-notify-note");
  if (link) {
    link.hidden = state.overview?.settings?.notify_link_missing !== false;
    link.textContent = link.hidden ? "" : "已关闭活动链接缺失提醒";
  }
}
function renderCheckinMutedNote() { renderScheduleNotifyNotes(); }

function renderLinkChecks() {
  $("link-check-list").innerHTML = state.linkChecks.length
    ? state.linkChecks.map((time) => `<li class="time-chip"><span class="num">${esc(time)}</span>
        <button type="button" class="time-remove" data-link-check="${esc(time)}" aria-label="删除 ${esc(time)}">${ICONS.close}</button></li>`).join("")
    : '<li class="list-empty">没有巡检时刻，链接缺失时不会提醒管理员。</li>';
}

const SCHEDULE_SWITCH_FIELDS = {
  "daily-claim-enabled": "daily_claim_enabled",
  "supercore-rewards-enabled": "supercore_rewards_enabled",
  "fallback-daily-enabled": "fallback_daily_enabled",
  "fallback-supercore-enabled": "fallback_supercore_enabled",
  "credential-check-enabled": "credential_check_enabled",
};

const FALLBACK_SWITCH_PARENTS = {
  "fallback-daily-enabled": ["daily_claim_enabled", "普通自动签到", "fallback-daily-help-warning"],
  "fallback-supercore-enabled": ["supercore_rewards_enabled", "超核专属奖励", "fallback-supercore-help-warning"],
};

function renderFallbackControls() {
  const settings = state.overview.settings;
  const paused = [];
  for (const [id, [parent, label, warningId]] of Object.entries(FALLBACK_SWITCH_PARENTS)) {
    const enabled = settings[parent] !== false;
    $(id).disabled = !enabled;
    setSwitch(id, enabled && settings[SCHEDULE_SWITCH_FIELDS[id]] !== false);
    const warning = $(warningId);
    warning.hidden = enabled;
    warning.textContent = enabled ? "" : `${label}功能已关闭，此项兜底已暂停。原设置保留，重新启用后恢复。`;
    if (!enabled) paused.push(label);
  }
  $("fallback-claim-time").disabled = paused.length === 2;
  $("fallback-claim-time")._syncPicker?.();
  const note = $("fallback-disabled-note");
  note.hidden = !paused.length;
  note.textContent = paused.length
    ? `${paused.map((label) => `${label}功能已关闭，对应兜底已暂停`).join("；")}。原设置保留，启用对应功能后恢复。`
    : "";
}

function fillSchedule() {
  const settings = state.overview.settings;
  for (const [id, key] of Object.entries(SCHEDULE_SWITCH_FIELDS)) setSwitch(id, settings[key] !== false);
  state.times = [...(settings.reminder_times || [])].sort();
  renderTimes();
  state.linkChecks = [...(settings.activity_link_check_times || [])].sort();
  renderLinkChecks();
  const credentialInterval = $("credential-check-interval");
  if (credentialInterval && !credentialInterval.dataset.dirty) {
    credentialInterval.value = settings.credential_check_interval_minutes ?? 60;
  }
  const credentialJitter = $("credential-check-jitter");
  if (credentialJitter && !credentialJitter.dataset.dirty) {
    credentialJitter.value = settings.credential_check_jitter_minutes ?? 20;
  }
  syncCredentialCheckSaveButton();
  syncCredentialCheckJitterSaveButton();
  for (const kind of ["claim", "supercore"]) {
    // 未点“保存”的提前分钟数不能被其它设置的实时保存回滚。
    const before = $(`${kind}-before-minutes`);
    if (before && !before.dataset.dirty) before.value = settings[`${kind}_before_minutes`] ?? (kind === "claim" ? 10 : 9);
    syncClaimSaveButton(kind);
    const source = settings[`${kind}_time_source`] === "custom" ? "custom" : "derive";
    $(`${kind}-time-source`).value = source;
    state[`${kind}Times`] = [...(settings[`${kind}_times`] || [])].sort();
    applyClaimTimeSource(source, kind);
    renderClaimTimes(kind);
    $(`${kind}-time-input`)._syncPicker?.();
  }
  $("fallback-claim-time").value = settings.fallback_claim_time ?? "23:30";
  renderFallbackControls();
  $("link-check-input")._syncPicker?.();
  $("time-input")._syncPicker?.();
  $("claim-time-input")._syncPicker?.();
  updateClaimPreview();
  $("schedule-error").textContent = "";
}

/** 当前生效的领取时刻：custom 用独立列表，derive 由提醒时刻推算。 */
function claimPreviewTimes(kind = "claim") {
  if ($(`${kind}-time-source`)?.value === "custom") return [...(state[`${kind}Times`] || [])].sort();
  const offset = Number($(`${kind}-before-minutes`)?.value || 0);
  return state.times.map((time) => {
    const [hour, minute] = time.split(":").map(Number);
    const total = (hour * 60 + minute - offset + 1440) % 1440;
    return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
  });
}

/** 两种来源都渲染到同一块 .claim-times，卡片高度因此不随来源切换变化。 */
function renderClaimTimes(kind = "claim") {
  const list = $(`${kind}-time-list`);
  if (!list) return;
  const custom = $(`${kind}-time-source`)?.value === "custom";
  const times = claimPreviewTimes(kind);
  const caption = $(`${kind}-times-caption`);
  if (caption) {
    const target = state.overview?.schedule?.[kind === "claim" ? "next_claim" : "next_supercore_reward"];
    const enabled = state.overview?.settings?.[kind === "claim" ? "daily_claim_enabled" : "supercore_rewards_enabled"] !== false;
    const dirty = !custom && $(`${kind}-before-minutes`)?.dataset.dirty;
    const when = target ? relativeDay(target, state.overview.now || new Date().toISOString()) : null;
    const status = !enabled ? "已暂停" : dirty ? "预览，待保存" : when ? `下次执行：${when.day} ${when.time}` : "暂无待执行任务";
    caption.textContent = `${custom ? "领取时刻" : "推算的领取时刻"} · 北京时间 (${status})`;
  }
  if (!times.length) {
    const empty = kind === "supercore"
      ? "未设置全局领取时刻，个人时刻可在凭证页配置。"
      : custom ? "未设置常规领取时刻。" : "提醒时刻为空，无法推算领取时刻。";
    list.innerHTML = `<li class="list-empty">${empty}</li>`;
    return;
  }
  // 推算结果只读，不能单独删除；独立时刻可以逐个删。
  list.innerHTML = times.map((time) => custom
    ? `<li class="time-chip"><span class="num">${esc(time)}</span>
        <button type="button" class="time-remove" data-${kind}-time="${esc(time)}" aria-label="删除 ${esc(time)}">${ICONS.close}</button></li>`
    : `<li class="time-chip is-derived"><span class="num">${esc(time)}</span></li>`).join("");
}

/** derive 时列出推算结果，custom 时列出手填的独立时刻，两种来源共用同一块区域。 */
function applyClaimTimeSource(source, kind = "claim") {
  const custom = source === "custom";
  const beforeRow = $(`${kind}-before-row`);
  const customAdd = $(`${kind}-custom-add`);
  if (beforeRow) beforeRow.hidden = custom;
  if (customAdd) customAdd.hidden = !custom;
  const note = $(`${kind}-times-note`);
  if (note) {
    note.hidden = false;
    note.textContent = custom
      ? kind === "supercore"
        ? "留空关闭全局默认时刻，个人时刻优先；必须晚于 00:10。"
        : "留空表示不执行常规领取，兜底单独控制；必须晚于 00:10。"
      : "跟随提醒时刻推算；改上面的分钟数后点「保存」生效。";
  }
}

/** 提前分钟数只有点右侧“保存”才提交，其余定时设置改动即保存。 */
function syncClaimSaveButton(kind = "claim") {
  const button = $(`${kind}-before-save`);
  const input = $(`${kind}-before-minutes`);
  if (!button || !input) return;
  const saved = state.overview?.settings?.[`${kind}_before_minutes`] ?? (kind === "claim" ? 10 : 9);
  button.disabled = !input.dataset.dirty || Number(input.value) === Number(saved);
}

/** 凭证巡检间隔与随机波动只有点各自右侧“保存”才提交。 */
function syncCredentialCheckSaveButton() {
  const button = $("credential-check-save");
  const input = $("credential-check-interval");
  if (!button || !input) return;
  const saved = state.overview?.settings?.credential_check_interval_minutes ?? 60;
  button.disabled = !input.dataset.dirty || Number(input.value) === Number(saved);
}

function syncCredentialCheckJitterSaveButton() {
  const button = $("credential-check-jitter-save");
  const input = $("credential-check-jitter");
  if (!button || !input) return;
  const saved = state.overview?.settings?.credential_check_jitter_minutes ?? 20;
  button.disabled = !input.dataset.dirty || Number(input.value) === Number(saved);
}

async function saveCredentialCheckInterval() {
  const button = $("credential-check-save");
  const input = $("credential-check-interval");
  const value = Number(input.value);
  if (!Number.isInteger(value) || value < 1 || value > 1440) {
    $("schedule-error").textContent = "凭证巡检间隔必须是 1 到 1440 分钟的整数";
    return;
  }
  button.disabled = true;
  $("schedule-error").textContent = "";
  const saved = await patchSchedule("credential_check_interval_minutes", value);
  // 保存失败时保留未保存标记：输入框继续显示待保存的值，保存按钮保持可用。
  if (saved) {
    delete input.dataset.dirty;
    showToast(`凭证巡检间隔已保存为 ${value} 分钟`);
  }
  syncCredentialCheckSaveButton();
}

async function saveCredentialCheckJitter() {
  const button = $("credential-check-jitter-save");
  const input = $("credential-check-jitter");
  const value = Number(input.value);
  if (!Number.isInteger(value) || value < 0 || value > 1440) {
    $("schedule-error").textContent = "凭证巡检随机波动必须是 0 到 1440 分钟的整数";
    return;
  }
  // 与服务端同一条约束：波动不能吃掉整个间隔。
  const interval = state.overview?.settings?.credential_check_interval_minutes ?? 60;
  if (value >= interval) {
    $("schedule-error").textContent = `随机波动必须小于巡检间隔（当前 ${interval} 分钟）`;
    return;
  }
  button.disabled = true;
  $("schedule-error").textContent = "";
  const saved = await patchSchedule("credential_check_jitter_minutes", value);
  if (saved) {
    delete input.dataset.dirty;
    showToast(
      value === 0 ? "随机波动已关闭，将按固定间隔巡检" : `随机波动已保存为 ±${value} 分钟`
    );
  }
  syncCredentialCheckJitterSaveButton();
}

/** 没有提醒时刻时保留原选择，但禁止再次选择跟随模式。 */
function syncClaimSourceAvailability(kind) {
  const source = $(`${kind}-time-source`);
  const noReminders = !state.times.length;
  const follow = source.querySelector?.('option[value="derive"]');
  if (follow) follow.disabled = noReminders;
  const invalid = noReminders && source.value === "derive";
  source.setAttribute("aria-invalid", String(invalid));
  $(`${kind}-source-warning`).hidden = !invalid;
  source._syncPicker?.();
}

/** 领取时刻变动后重绘共用的时刻区域，并刷新来源选项。 */
function updateClaimPreview() {
  for (const kind of ["claim", "supercore"]) {
    syncClaimSourceAvailability(kind);
    renderClaimTimes(kind);
  }
}

function renderFlowMap(flowMap, actId) {
  // 未设置活动地址或单个可选流程未解析到时，对应格子显示占位符。
  const cleared = !flowMap || Object.keys(flowMap).length === 0;
  const values = cleared ? {} : flowMap;
  const cell = (label, value) => {
    const missing = cleared || value === undefined || value === null || value === "" || value === 0;
    return `<span class="flow-map-item${missing ? " is-cleared" : ""}"><span>${esc(label)}</span><code>${missing ? "—" : esc(value)}</code></span>`;
  };
  // actId 不属于任何流程分组：单独成组并占满整行，四列网格里不会空出三格。
  const head = `<div class="flow-map-group is-single">
      <h3 class="flow-map-title">活动</h3>
      <div class="flow-map">${cell("活动 actId", actId)}</div>
    </div>`;
  $("flow-map-list").innerHTML = head + FLOW_GROUPS.map((group) => `
    <div class="flow-map-group">
      <h3 class="flow-map-title">${esc(group.title)}</h3>
      <div class="flow-map">${group.items.map(([key, label]) => cell(label, values[key])).join("")}</div>
    </div>`).join("");
}

function fillSettings() {
  const settings = state.overview.settings;
  // 地址输入框里有未保存的编辑时不覆盖，避免其它设置的实时保存把输入冲掉。
  const url = $("activity-url");
  if (!url.dataset.dirty) url.value = settings.activity_url || "";
  $("month-end-reset-time").value = settings.month_end_reset_time ?? "23:59";
  $("month-end-reset-time")._syncPicker?.();
  $("card-theme").value = settings.card_theme || "light";
  $("card-theme")._syncPicker?.();
  $("web-theme").value = settings.web_theme || "auto";
  $("web-theme")._syncPicker?.();
  setSwitch("private-login-enabled", settings.private_login_enabled !== false);
  setSwitch("group-login-enabled", settings.group_login_enabled !== false);
  setSwitch("auto-team-rewards", settings.auto_team_rewards === true);
  renderFlowMap(settings.activity_flow_map, settings.act_id);
  $("settings-error").textContent = "";
}

function setSwitch(id, checked) {
  $(id)?.setAttribute("aria-checked", String(Boolean(checked)));
}

const switchState = (id) => $(id)?.getAttribute("aria-checked") === "true";

/** 设置页所有控件都走这里：只提交变化的字段，保存后重新渲染。 */
async function patchSettings(patch, { toast = "", scheme = false } = {}) {
  try {
    await bridge.apiPost("panel/settings", patch);
    await loadOverview();
    renderAll();
    if (scheme) applyScheme();
    if (toast) showToast(toast);
    return true;
  } catch (error) {
    // 与定时页一致：失败时回到服务端的真实值，开关和下拉不停在未生效的状态。
    await loadOverview().catch(() => {});
    renderAll();
    $("settings-error").textContent = error.message || "保存失败";
    showToast(error.message || "保存失败", "bad");
    return false;
  }
}

/** 定时页实时保存：每次只提交一个字段，校验仍由后端统一负责。 */
async function patchSchedule(key, value) {
  try {
    await bridge.apiPost("panel/settings", { [key]: value });
    await loadOverview();
    renderAll();
    showToast("定时已更新，后台任务已重新安排");
    return true;
  } catch (error) {
    // 失败时回滚到服务端的真实值，避免界面显示未生效的设置。
    await loadOverview().catch(() => {});
    renderAll();
    $("schedule-error").textContent = error.message || "保存失败";
    showToast(error.message || "保存失败", "bad");
    return false;
  }
}

const SCHEDULE_TIME_FIELDS = {
  "fallback-claim-time": "fallback_claim_time",
};

/** 提前分钟数单独保存；其它定时字段改动即保存。 */
async function saveClaimBeforeMinutes(kind = "claim") {
  const button = $(`${kind}-before-save`);
  const input = $(`${kind}-before-minutes`);
  const value = Number(input.value);
  if (!Number.isInteger(value) || value < 0 || value > 720) {
    $("schedule-error").textContent = "提前尝试分钟数必须是 0 到 720 的整数";
    return;
  }
  button.disabled = true;
  $("schedule-error").textContent = "";
  const saved = await patchSchedule(`${kind}_before_minutes`, value);
  // 保存失败时保留未保存标记：输入框继续显示待保存的值，保存按钮保持可用。
  if (saved) {
    delete input.dataset.dirty;
    showToast(`提前尝试分钟数已保存为 ${value} 分钟`);
  }
  syncClaimSaveButton(kind);
  renderClaimTimes(kind);
}

/* ------------------------------------------------------------------ 居中确认弹窗 */

const CLEAR_URL_WARNING = "清空超核活动地址后所有功能不可用，流程编号映射也会清空，需要 BOT 管理页重新设置地址，是否确认？";

let confirmState = null;

/** 页面中心的二次确认弹窗：聚焦确认按钮，Esc/遮罩/取消都还原焦点。 */
function openConfirm({ title, text, confirmText = "确认", onConfirm, risk = false }) {
  const modal = $("confirm-modal");
  confirmState = { onConfirm, opener: document.activeElement };
  $("confirm-title").textContent = title;
  $("confirm-text").textContent = text;
  $("confirm-text").classList.toggle("notify-risk", risk);
  $("confirm-ok").textContent = confirmText;
  $("confirm-ok").disabled = false;
  modal.hidden = false;
  $("confirm-cancel").focus();
}

function closeConfirm() {
  const modal = $("confirm-modal");
  if (modal.hidden) return;
  modal.hidden = true;
  const opener = confirmState?.opener;
  confirmState = null;
  opener?.focus?.();
}

async function runConfirm() {
  if (!confirmState) return;
  const { onConfirm } = confirmState;
  $("confirm-ok").disabled = true;
  try {
    await onConfirm();
  } finally {
    closeConfirm();
  }
}

$("confirm-modal").addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !$("confirm-ok").disabled) {
    event.preventDefault();
    closeConfirm();
  } else if (event.key === "Tab") {
    event.preventDefault();
    const next = document.activeElement === $("confirm-cancel") && !$("confirm-ok").disabled
      ? $("confirm-ok") : $("confirm-cancel");
    next.focus();
  }
});

async function clearActivityUrl() {
  // 流程编号只能由解析写入，清空走专用接口而不是设置接口。
  try {
    await bridge.apiPost("panel/clear-activity", {});
    await loadOverview();
    renderAll();
    $("activity-url").value = "";
    delete $("activity-url").dataset.dirty;
    $("activity-parse-status").textContent = "地址已清空；请由 Bot 管理员在管理页重新设置本期地址。";
    showToast("活动地址与流程编号映射已清空");
    return true;
  } catch (error) {
    $("settings-error").textContent = error.message || "清空失败";
    showToast(error.message || "清空失败", "bad");
    return false;
  }
}


/* ------------------------------------------------------------------ 标签页 */

// Legacy tab order: const TABS = ["teams", "bindings", "settings", "credentials", "logs"];
const TABS = ["teams", "bindings", "schedule", "notifications", "credentials", "logs", "settings"];

function selectTab(name, focus = false) {
  state.activeTab = name;
  if (name !== "credentials") {
    closeCredentialForm();
    closeCredentialLogin({ leaving: true });
  }
  for (const tab of TABS) {
    const button = $(`tab-${tab}`);
    const active = tab === name;
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
    $(`panel-${tab}`).hidden = !active;
    if (active && focus) button.focus();
  }
  if (name === "bindings" && state.selectedBot) loadGroups(state.selectedBot);
  if (name === "credentials") loadCredentials();
  if (name === "notifications") loadNotifications();
  if (name === "logs") {
    loadPluginLogLevel();
    loadLogs({ initial: true });
  }
  syncLogRefreshTimer();
}

/* ------------------------------------------------------------------ 渲染与事件 */

function renderAll() {
  renderHeader();
  renderTeams();
  renderBots();
  renderGroups();
  renderBindingTable();
  fillSchedule();
  fillSettings();
  renderNotifications();
  renderLogs();
}

document.addEventListener("click", async (event) => {
  const target = event.target.closest("[data-action], [data-goto], [data-bot], .time-remove");
  if (!target) return;
  if (target.dataset.goto) {
    selectTab(target.dataset.goto, true);
    return;
  }
  if (target.dataset.bot) {
    state.selectedBot = target.dataset.bot;
    state.search = "";
    $("group-search").value = "";
    resetDraft();
    renderBots();
    loadGroups(state.selectedBot);
    return;
  }
  if (target.classList.contains("time-remove")) {
    if (target.dataset.linkCheck !== undefined) {
      state.linkChecks = state.linkChecks.filter((time) => time !== target.dataset.linkCheck);
      renderLinkChecks();
      patchSchedule("activity_link_check_times", state.linkChecks);
      return;
    }
    for (const kind of ["claim", "supercore"]) {
      if (target.dataset[`${kind}Time`] !== undefined) {
        state[`${kind}Times`] = state[`${kind}Times`].filter((time) => time !== target.dataset[`${kind}Time`]);
        renderClaimTimes(kind);
        patchSchedule(`${kind}_times`, state[`${kind}Times`]);
        return;
      }
    }
    state.times = state.times.filter((time) => time !== target.dataset.time);
    renderTimes();
    updateClaimPreview();
    patchSchedule("reminder_times", state.times);
    return;
  }
  const action = target.dataset.action;
  if (["toggle-group", "toggle-team", "toggle-personal"].includes(action)) {
    const kind = action.slice("toggle-".length);
    const key = target.dataset[`${kind}Key`];
    if (!key) return;
    const collapsed = state.collapsed[kind === "group" ? "groups" : kind === "team" ? "teams" : "personal"];
    if (collapsed.has(key)) collapsed.delete(key);
    else collapsed.add(key);
    renderTeams();
    document.querySelector(`[data-action="${action}"][data-${kind}-key="${cssAttr(key)}"]`)?.focus();
  } else if (action === "expand-all" || action === "collapse-all") {
    setAllCollapsed(action === "collapse-all");
    renderTeams();
    document.querySelector(`[data-action="${action}"]`)?.focus();
  } else if (action === "open-team-register") {
    openTeamRegister(target.dataset.officialTeam);
  } else if (action === "cancel-team-register") {
    cancelTeamRegister();
  } else if (action === "open-team-move") {
    openTeamMove(target.dataset.team);
  } else if (action === "cancel-team-move") {
    cancelTeamMove();
  } else if (action === "delete") {
    if (state.teamMove?.team.team_id === target.dataset.team) {
      if (state.teamMove.saving || state.teamMove.moved) return;
      state.teamMove = null;
    }
    state.confirming = target.dataset.team;
    renderTeams();
    document.querySelector(`article[data-team="${CSS.escape(state.confirming)}"] [data-action="cancel-delete"]`)?.focus();
  } else if (action === "cancel-delete") {
    state.confirming = null;
    renderTeams();
    renderBindingTable();
  } else if (action === "confirm-delete") {
    try {
      await bridge.apiPost(`panel/teams/${target.dataset.team}/delete`, {});
      state.confirming = null;
      await loadOverview();
      renderAll();
      showToast("小队已删除");
    } catch (error) {
      showToast(error.message || "删除失败", "bad");
    }
  } else if (action === "member-unbind") {
    const team = state.overview?.teams.find((item) => item.team_id === target.dataset.team);
    const member = team?.members.find((item) => item.member_id === target.dataset.member);
    if (!member?.mapped || state.mapping?.saving) return;
    openConfirm({
      title: "解绑小队成员",
      text: `确认解除『${member.label || "活动队员"}』与『${member.group_label || member.qq}』的对应关系？此操作仅解除对应关系及提醒关联，不会删除活动队员、积分、奖励历史或凭证。如果活动队员的 QQ 与群成员的 QQ 相同，后续同步时会按现有规则自动重新绑定。`,
      confirmText: "确认解绑",
      onConfirm: async () => {
        try {
          const result = await bridge.apiPost(`panel/teams/${encodeURIComponent(team.team_id)}/unmapping`, { member_id: member.member_id, qq: member.qq });
          if (result?.unmapped !== true) throw new Error("解绑未确认成功，请刷新后核对");
          state.mapping = null;
          await loadOverview();
          renderAll();
          showToast("已解除成员对应关系及提醒关联");
        } catch (error) {
          showToast(error.message || "解绑失败，请刷新后核对", "bad");
        }
      },
    });
  } else if (action === "map") {
    if (state.mapping?.saving) return;
    state.mapping = { team: target.dataset.team, member: target.dataset.member, qq: "", error: "" };
    renderTeams();
    document.querySelector(".mapping-form input")?.focus();
  } else if (action === "cancel-map") {
    if (state.mapping?.saving) return;
    state.mapping = null;
    renderTeams();
  } else if (action === "member-checkin") {
    const id = target.dataset.team;
    const memberId = target.dataset.member;
    const done = target.dataset.done === "true";
    const key = `${id}:${memberId}`;
    if (!id || !memberId || state.markingCheckin.has(key)) return;
    state.markingCheckin.add(key);
    renderTeams();
    try {
      await bridge.apiPost(`panel/teams/${encodeURIComponent(id)}/checkin`, { member_id: memberId, done });
      await loadOverview();
      renderAll();
      showToast(done ? "已标记为今日已签（管理员确认）" : "已撤销今日确认");
    } catch (error) {
      showToast(error.message || "操作失败", "bad");
    } finally {
      state.markingCheckin.delete(key);
      renderTeams();
    }
  } else if (action === "toggle-claim-menu") {
    const key = `${target.dataset.team}:${target.dataset.member}`;
    const closing = state.claimOpen === key;
    state.claimOpen = closing ? null : key;
    // 收起菜单时丢弃上一次的执行结果，下次展开回到常规说明文字。
    if (closing) state.claimProgress.delete(key);
    renderTeams();
    if (state.claimOpen) {
      alignOpenClaimMenu();
      document.querySelector(".claim-picker.is-open .claim-option:not(:disabled)")?.focus();
    }
  } else if (action === "toggle-claim-task") {
    const { team: id, member: memberId, task } = target.dataset;
    const { team, member } = resolveClaimTarget(id, memberId);
    if (!id || !memberId || !task || !member || (team.owner_qq && !member.has_usable_credential) || state.claiming.has(id) || team?.claiming) return;
    const key = `${id}:${memberId}`;
    const selected = claimSelection(member, team);
    // Selection order is execution order: unchecking keeps the rest, re-checking appends.
    state.claimTasks.set(
      key,
      selected.includes(task) ? selected.filter((item) => item !== task) : [...selected, task],
    );
    renderTeams();
    alignOpenClaimMenu();
    document.querySelector(
      `.claim-option[data-team="${cssAttr(id)}"][data-member="${cssAttr(memberId)}"][data-task="${cssAttr(task)}"]`,
    )?.focus();
  } else if (action === "member-claim") {
    const id = target.dataset.team;
    const memberId = target.dataset.member;
    const { team, member } = resolveClaimTarget(id, memberId);
    if (!id || !memberId || !member || (team.owner_qq && !member.has_usable_credential) || state.claiming.has(id) || team?.claiming) return;
    const tasks = claimSelection(member, team);
    if (!tasks.length) return;
    const key = `${id}:${memberId}`;
    state.claiming.set(id, memberId);
    // 保持菜单展开：逐项状态就显示在任务列表右侧，关掉就看不到了。
    state.claimOpen = key;
    state.claimProgress.set(key, { current: tasks[0], done: new Map(), finished: false });
    renderTeams();
    alignOpenClaimMenu();
    const stopPolling = pollClaimProgress(id, memberId, key, team.owner_qq);
    try {
      const res = team.owner_qq
        ? await bridge.apiPost(`panel/personal/${encodeURIComponent(team.owner_qq)}/claim`, { tasks })
        : await bridge.apiPost(`panel/teams/${encodeURIComponent(id)}/claim`, { member_id: memberId, tasks });
      const rows = Array.isArray(res?.results) ? res.results : [];
      const progress = state.claimProgress.get(key);
      if (progress) {
        // 请求返回后补齐最终结果，轮询可能漏掉最后一两项；保留状态供用户查看。
        progress.current = "";
        progress.finished = true;
        rows.forEach((row) => progress.done.set(row.task, row));
        renderTeams();
        alignOpenClaimMenu();
      }
      await loadOverview();
      renderAll();
      const label = (taskId) => claimTasks().find((task) => task.id === taskId)?.label || taskId;
      // The toast renders textContent, so multi-line joins would collapse anyway.
      const summary = rows.map((row) => `${label(row.task)}：${row.message}`).join("；");
      const ok = rows.length > 0 && rows.every((row) => row.status === "claimed" || row.status === "already");
      const failed = !rows.length || rows.some((row) => ["failed", "invalid_credential", "no_credential", "no_role", "recent_role_unavailable"].includes(row.status));
      showToast(summary || "操作未完成", ok ? "ok" : failed ? "bad" : "warn");
      if (ok) state.claimTasks.delete(key);
    } catch (error) {
      state.claimProgress.delete(key);
      showToast(error.message || "签到失败", "bad");
    } finally {
      stopPolling();
      state.claiming.delete(id);
      renderTeams();
    }
  } else if (action === "set-goal") {
    const id = target.dataset.team;
    const goal = Number(target.dataset.goal);
    if (!id || !TIERS.includes(goal) || state.savingGoal.has(id)) return;
    state.savingGoal.add(id);
    renderTeams();
    try {
      const res = await bridge.apiPost(`panel/teams/${encodeURIComponent(id)}/goal`, { goal_points: goal });
      await loadOverview();
      renderAll();
      showToast(res?.goal_reached ? `已将奖励目标设为 ${goal} 分（已达标，暂停签到提醒）` : `已将奖励目标设为 ${goal} 分`);
    } catch (error) {
      showToast(error.message || "目标设置失败", "bad");
    } finally {
      state.savingGoal.delete(id);
      renderTeams();
    }
  } else if (action === "sync") {
    const id = target.dataset.team;
    const team = state.overview.teams.find((item) => item.team_id === id);
    if (team?.server_team_id) {
      if (state.refreshing.has(id)) return;
      state.refreshing.add(id);
      renderTeams();
      try {
        await bridge.apiPost(`panel/teams/${encodeURIComponent(id)}/points`, {});
        await loadOverview();
        showToast("已从活动服务器刷新");
      } catch (error) {
        showToast(error.message || "刷新失败，仍显示最近成功同步的数据", "bad");
      } finally {
        state.refreshing.delete(id);
        renderTeams();
      }
    } else {
      state.syncing = id;
      renderTeams();
      $("sync-input")?.select();
    }
  } else if (action === "cancel-sync") {
    state.syncing = null;
    renderTeams();
  } else if (action === "unbind") {
    state.confirming = `unbind:${target.dataset.platform}/${target.dataset.gid}`;
    renderBindingTable();
  } else if (action === "confirm-unbind") {
    const { platform: platformId, gid: groupId } = target.dataset;
    await saveBindings(
      currentBindings().filter((item) => !(item.platform_id === platformId && item.group_id === groupId)),
      "已解除绑定，插件在该群静默",
    );
  } else if (action === "reload-groups") {
    loadGroups(state.selectedBot, true);
  }
});

document.addEventListener("keydown", (event) => {
  const bot = event.target.closest?.("[data-bot]");
  if (bot && (event.key === "Enter" || event.key === " ")) {
    event.preventDefault();
    bot.click();
  }
});

$("teams-content").addEventListener("change", (event) => {
  const registration = event.target.closest(".team-register-form");
  if (registration) {
    const editor = state.teamRegister;
    if (!editor || editor.saving || editor.registeredId) return;
    editor.target = event.target.value;
    registration.querySelector('[type="submit"]').disabled = !editor.target;
    return;
  }
  const form = event.target.closest(".team-move-form");
  const editor = state.teamMove;
  if (!form || !editor || editor.saving || editor.moved) return;
  editor.groupId = event.target.value;
  form.querySelector('[type="submit"]').disabled = !editor.groupId;
});

$("teams-content").addEventListener("submit", (event) => {
  const registration = event.target.closest(".team-register-form");
  if (registration) {
    event.preventDefault();
    return saveTeamRegister(registration);
  }
  const form = event.target.closest(".team-move-form");
  if (!form) return;
  event.preventDefault();
  return saveTeamMove(form);
});

$("teams-content").addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (event.target.closest(".team-register-form")) {
    event.preventDefault();
    cancelTeamRegister();
    return;
  }
  if (!event.target.closest(".team-move-form")) return;
  event.preventDefault();
  cancelTeamMove();
});

$("group-list").addEventListener("change", (event) => {
  const box = event.target.closest("input[data-group]");
  if (!box) return;
  if (box.checked) state.draft.add(box.dataset.group);
  else state.draft.delete(box.dataset.group);
  box.closest(".group-option")?.classList.toggle("is-checked", box.checked);
  renderPickerStatus();
});

$("group-search").addEventListener("input", (event) => {
  state.search = event.target.value;
  renderGroups();
});

$("teams-search")?.addEventListener("input", (event) => {
  state.teamSearch = event.target.value;
  renderTeams();
});

$("credentials-search")?.addEventListener("input", (event) => {
  credentials.search = event.target.value;
  renderCredentials();
});

$("picker-reset").addEventListener("click", () => {
  resetDraft();
  renderGroups();
});

$("picker-save").addEventListener("click", () => {
  const others = currentBindings().filter((item) => item.platform_id !== state.selectedBot);
  const mine = [...state.draft].map((groupId) => ({
    platform_id: state.selectedBot,
    group_id: groupId,
  }));
  saveBindings([...others, ...mine], "绑定已保存");
});

for (const kind of ["claim", "supercore"]) {
  $(`${kind}-time-source`).addEventListener("change", async (event) => {
    const source = event.target.value;
    if (source === "derive" && !state.times.length) {
      $(`${kind}-time-source`).value = state.overview.settings[`${kind}_time_source`] === "custom" ? "custom" : "derive";
      syncClaimSourceAvailability(kind);
      return;
    }
    syncClaimSourceAvailability(kind);
    // 首次切到独立时刻，用当前推算结果作为初始列表，单次请求原子保存。
    if (source === "custom" && !(state.overview.settings[`${kind}_times`] || []).length) {
      $(`${kind}-time-source`).value = "derive";
      const seed = [...new Set(claimPreviewTimes(kind))].filter((time) => time > "00:10").sort();
      $(`${kind}-time-source`).value = source;
      state[`${kind}Times`] = seed;
      applyClaimTimeSource(source, kind);
      renderClaimTimes(kind);
      try {
        await bridge.apiPost("panel/settings", { [`${kind}_time_source`]: source, [`${kind}_times`]: seed });
        await loadOverview();
        renderAll();
        showToast("定时已更新，后台任务已重新安排");
      } catch (error) {
        await loadOverview().catch(() => {});
        renderAll();
        $("schedule-error").textContent = error.message || "保存失败";
        showToast(error.message || "保存失败", "bad");
      }
      return;
    }
    applyClaimTimeSource(source, kind);
    renderClaimTimes(kind);
    await patchSchedule(`${kind}_time_source`, source);
  });

  $(`${kind}-time-add`).addEventListener("click", () => {
    const input = $(`${kind}-time-input`);
    const value = input.value;
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(value)) {
      $("schedule-error").textContent = "请输入完整的时刻，例如 09:50";
      return;
    }
    if (value <= "00:10") {
      $("schedule-error").textContent = "领取时刻必须晚于 00:10";
      return;
    }
    if ((state[`${kind}Times`] || []).includes(value)) {
      $("schedule-error").textContent = "这个领取时刻已经存在";
      return;
    }
    state[`${kind}Times`] = [...(state[`${kind}Times`] || []), value].sort();
    input.value = "";
    input._syncPicker?.();
    $("schedule-error").textContent = "";
    renderClaimTimes(kind);
    patchSchedule(`${kind}_times`, state[`${kind}Times`]);
  });

  $(`${kind}-before-minutes`).addEventListener("input", (event) => {
    event.target.dataset.dirty = "true";
    renderClaimTimes(kind);
    syncClaimSaveButton(kind);
  });
  $(`${kind}-before-save`).addEventListener("click", () => saveClaimBeforeMinutes(kind));
}

$("credential-check-interval").addEventListener("input", (event) => {
  event.target.dataset.dirty = "true";
  $("schedule-error").textContent = "";
  syncCredentialCheckSaveButton();
});
$("credential-check-save").addEventListener("click", saveCredentialCheckInterval);

$("credential-check-jitter").addEventListener("input", (event) => {
  event.target.dataset.dirty = "true";
  $("schedule-error").textContent = "";
  syncCredentialCheckJitterSaveButton();
});
$("credential-check-jitter-save").addEventListener("click", saveCredentialCheckJitter);

$("time-add").addEventListener("click", () => {
  const value = $("time-input").value;
  if (!/^\d{2}:\d{2}$/.test(value)) {
    $("schedule-error").textContent = "请输入完整的时刻，例如 21:00";
    return;
  }
  // Legacy default is equivalent to `value <= "00:10"`; the cutoff is now configurable.
  const offset = Number($("claim-before-minutes").value || 10);
  if (offset > 0 && Number(value.slice(0, 2)) * 60 + Number(value.slice(3)) <= offset) {
    $("schedule-error").textContent = "提醒时刻必须晚于自动签到提前时间";
    return;
  }
  if (!state.times.includes(value)) state.times = [...state.times, value].sort();
  $("time-input").value = "";
  $("schedule-error").textContent = "";
  renderTimes();
  updateClaimPreview();
  patchSchedule("reminder_times", state.times);
});

$("link-check-add").addEventListener("click", () => {
  const value = $("link-check-input").value;
  if (!/^\d{2}:\d{2}$/.test(value)) {
    $("schedule-error").textContent = "请输入完整的巡检时刻，例如 12:00";
    return;
  }
  if (!state.linkChecks.includes(value)) {
    state.linkChecks = [...state.linkChecks, value].sort();
  }
  $("link-check-input").value = "";
  $("schedule-error").textContent = "";
  renderLinkChecks();
  patchSchedule("activity_link_check_times", state.linkChecks);
});

// 定时页改为实时保存：时间选择器改完即提交，提交事件只做阻止默认，避免回车刷新页面。
$("schedule-form").addEventListener("change", (event) => {
  const key = SCHEDULE_TIME_FIELDS[event.target.id];
  if (!key || event.target.disabled) return;
  patchSchedule(key, event.target.value);
});
$("schedule-form").addEventListener("click", async (event) => {
  const help = event.target.closest("[data-schedule-help]");
  if (help) {
    toggleNotifyHelp(help);
    return;
  }
  const button = event.target.closest("[data-schedule-switch]");
  if (!button || button.disabled) return;
  if (event.detail !== 0 && !event.target.closest(".switch-track")) return;
  const key = SCHEDULE_SWITCH_FIELDS[button.id];
  if (!key) return;
  button.disabled = true;
  try {
    const next = !switchState(button.id);
    setSwitch(button.id, next);
    await patchSchedule(key, next);
  } finally {
    button.disabled = false;
    renderFallbackControls();
  }
});
$("schedule-form").addEventListener("submit", (event) => event.preventDefault());
$("settings-form").addEventListener("submit", (event) => event.preventDefault());

$("activity-parse").addEventListener("click", async () => {
  const url = $("activity-url").value.trim();
  if (!url) {
    $("settings-error").textContent = "请先填写每月活动 URL 地址";
    return;
  }
  const button = $("activity-parse");
  button.disabled = true;
  // 编号全部来自后端对活动页的实时解析，页面不保留任何内置编号。
  $("activity-parse-status").textContent = "正在解析活动页…";
  const result = await bridge.apiPost("panel/parse-activity", {
    activity_url: url,
    apply: true,
  });
  button.disabled = false;
  if (result?.error || !result?.parsed) {
    $("settings-error").textContent = result?.error || "解析失败，请检查链接";
    $("activity-parse-status").textContent = "";
    return;
  }
  delete $("activity-url").dataset.dirty;
  const parsed = result.parsed;
  // 解析结果已写入设置：重新拉取并整页渲染，流程编号映射才会立刻更新。
  await loadOverview();
  renderAll();
  $("activity-url").value = parsed.activity_url || url;
  $("activity-parse-status").textContent =
    `已解析 actId ${parsed.act_id}：${Object.keys(parsed.flows || {}).length} 项流程编号已更新，` +
    `活动时间 ${parsed.activity_start || "未知"} ~ ${parsed.activity_end || "未知"}。`;
});

$("activity-url").addEventListener("input", (event) => {
  event.target.dataset.dirty = "true";
  $("settings-error").textContent = "";
});

$("activity-clear").addEventListener("click", () => {
  openConfirm({
    title: "清空超核活动地址",
    text: CLEAR_URL_WARNING,
    confirmText: "确认清空",
    onConfirm: clearActivityUrl,
  });
});
$("confirm-ok").addEventListener("click", runConfirm);
document.querySelectorAll("[data-modal-dismiss]").forEach((node) => {
  node.addEventListener("click", () => closeConfirm());
});

// 设置页其它控件改动即保存。
$("month-end-reset-time").addEventListener("change", (event) => {
  patchSettings(
    { month_end_reset_time: event.target.value },
    { toast: event.target.value ? `月末自动清空时间已更新为 ${event.target.value}` : "已关闭月末自动清空" },
  );
});
$("card-theme").addEventListener("change", (event) => {
  patchSettings({ card_theme: event.target.value }, { toast: "群卡片配色已更新" });
});
$("web-theme").addEventListener("change", (event) => {
  patchSettings({ web_theme: event.target.value }, { scheme: true, toast: "WebUI 配色已更新" });
});
for (const [id, key] of [
  ["private-login-enabled", "private_login_enabled"],
  ["group-login-enabled", "group_login_enabled"],
]) {
  $(id).addEventListener("click", (event) => {
    // 只有点开关本体才切换；点文字或说明不触发（键盘 Enter/Space 仍可用）。
    const fromKeyboard = event.detail === 0;
    if (!fromKeyboard && !event.target.closest(".switch-track")) return;
    const next = !switchState(id);
    setSwitch(id, next);
    const mode = key === "private_login_enabled" ? "私聊" : "群聊";
    patchSettings({ [key]: next }, { toast: `${mode}凭证登录与删除已${next ? "开启" : "关闭"}` });
  });
}

// 自动领取范围：会真正提交领取请求，文案要说清开与关的差别。
$("auto-team-rewards").addEventListener("click", (event) => {
  const fromKeyboard = event.detail === 0;
  if (!fromKeyboard && !event.target.closest(".switch-track")) return;
  const next = !switchState("auto-team-rewards");
  setSwitch("auto-team-rewards", next);
  patchSettings(
    { auto_team_rewards: next },
    { toast: next ? "已开启小队奖励自动领取" : "已关闭小队奖励自动领取" }
  );
});

$("logs-refresh").addEventListener("click", loadLogs);
$("logs-plugin-level")?.addEventListener("change", savePluginLogLevel);
$("logs-select-all").addEventListener("click", () => {
  const rows = visibleLogs();
  const allSelected = rows.length > 0
    && rows.every((row) => state.logs.selected.has(logKey(row)));
  rows.forEach((row) => {
    const key = logKey(row);
    if (allSelected) state.logs.selected.delete(key);
    else state.logs.selected.add(key);
  });
  renderLogs();
});
$("logs-copy").addEventListener("click", copySelectedLogs);
$("logs-export").addEventListener("click", exportSelectedLogs);
$("logs-clear-selection").addEventListener("click", () => {
  state.logs.selected.clear();
  renderLogs();
});
$("logs-list").addEventListener("change", (event) => {
  const checkbox = event.target.closest("input[data-log-select]");
  if (!checkbox) return;
  const key = checkbox.dataset.logSelect;
  if (checkbox.checked) state.logs.selected.add(key);
  else state.logs.selected.delete(key);
  renderLogs();
});
$("logs-search").addEventListener("input", (event) => {
  state.logs.query = event.target.value;
  renderLogs();
});
$("logs-auto-refresh").addEventListener("click", (event) => {
  // 与设置页开关一致：只点轨道才切换，点文字不触发。
  const fromKeyboard = event.detail === 0;
  if (!fromKeyboard && !event.target.closest(".switch-track")) return;
  setLogAutoRefresh(!state.logs.autoRefresh);
});

document.addEventListener("submit", async (event) => {
  const form = event.target.closest(".mapping-form");
  if (!form) return;
  event.preventDefault();
  const editor = state.mapping;
  if (!editor || editor.saving) return;
  const qq = String(new FormData(form).get("qq") || "").trim();
  editor.qq = qq;
  if (!/^[1-9]\d{4,11}$/.test(qq)) {
    editor.error = "请填写 5 到 12 位的群内提醒 QQ 号";
    renderTeams();
    document.querySelector(".mapping-form input")?.focus();
    return;
  }
  editor.error = "";
  editor.saving = true;
  renderTeams();
  try {
    await bridge.apiPost(`panel/teams/${encodeURIComponent(form.dataset.team)}/mapping`, { member_id: form.dataset.member, qq });
    state.mapping = null;
    await loadOverview();
    renderAll();
    showToast("提醒对象已对应，凭证所有者未改变");
  } catch (error) {
    editor.saving = false;
    editor.error = error.message || "对应失败，请核对 QQ 号是否在本群";
    renderTeams();
    document.querySelector(".mapping-form input")?.select();
    return;
  }
  editor.saving = false;
  renderTeams();
});

document.addEventListener("submit", async (event) => {
  const form = event.target.closest(".sync-form");
  if (!form) return;
  event.preventDefault();
  const value = Number($("sync-input").value);
  if (!Number.isInteger(value) || value < 0 || value > 10000) {
    showToast("积分必须是 0 到 10000 的整数", "bad");
    return;
  }
  try {
    await bridge.apiPost(`panel/teams/${form.dataset.team}/points`, { points: value });
    state.syncing = null;
    await loadOverview();
    renderAll();
    showToast(`小队积分已同步为 ${value} 分`);
  } catch (error) {
    showToast(error.message || "同步失败", "bad");
  }
});
$("banner-retry").addEventListener("click", load);

document.querySelector(".tabs").addEventListener("click", (event) => {
  const tab = event.target.closest('[role="tab"]');
  if (tab && !tab.disabled) selectTab(tab.id.replace("tab-", ""));
});

document.querySelector(".tabs").addEventListener("keydown", (event) => {
  const index = TABS.indexOf(document.activeElement?.id?.replace("tab-", ""));
  if (index < 0) return;
  const moves = { ArrowRight: 1, ArrowLeft: -1 };
  if (event.key in moves) {
    event.preventDefault();
    selectTab(TABS[(index + moves[event.key] + TABS.length) % TABS.length], true);
  } else if (event.key === "Home" || event.key === "End") {
    event.preventDefault();
    selectTab(event.key === "Home" ? TABS[0] : TABS[TABS.length - 1], true);
  }
});

bridge.onContext((context) => {
  if (typeof context?.isDark !== "boolean") return;
  hostScheme = context.isDark ? "dark" : "light";
  if (applyScheme() && state.overview) renderTeams();
});

applyScheme();
setupCustomSettingsControls();
setLogAutoRefresh(state.logs.autoRefresh);
const initialContext = await bridge.ready();
if (typeof initialContext?.isDark === "boolean") {
  hostScheme = initialContext.isDark ? "dark" : "light";
  applyScheme();
}
await load();
