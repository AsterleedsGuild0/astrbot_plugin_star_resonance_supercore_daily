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
  confirming: null,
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
  memberPrefs: null,
  times: [],
  claimTimes: [],
  linkChecks: [],
  // #41 已关闭签到提醒的群清单，由通知模块写入，定时页据此显示红字提示。
  checkinMutedGroups: [],
  // 群与小队默认只展开第一个群的第一支小队；其余折叠，状态只保存在本次会话。
  collapsed: { groups: new Set(), teams: new Set() },
  knownGroups: new Set(),
  knownTeams: new Set(),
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

function avatar(url, label, extraClass = "") {
  const initial = esc(Array.from(String(label || "?"))[0] || "?");
  const img = url && !root.dataset.offline ? `<img class="avatar-img" src="${esc(url)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : "";
  return `<span class="avatar ${extraClass}" aria-hidden="true"><span class="avatar-initial">${initial}</span>${img}</span>`;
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
  const muted = overview?.settings?.muted_checkin_groups;
  if (!Array.isArray(muted)) return;
  const bindings = overview?.bindings || [];
  state.checkinMutedGroups = muted.map((item) => {
    const found = bindings.find(
      (b) => String(b.platform_id) === String(item.platform_id)
        && String(b.group_id) === String(item.group_id),
    );
    return {
      platform_id: item.platform_id,
      group_id: item.group_id,
      group_name: found?.group_name || item.group_name || null,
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
    const data = await bridge.apiGet("panel/groups", { platform_id: platformId });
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
  const clearButton = $("logs-clear-selection");
  const allVisibleSelected = visible.length > 0
    && visible.every((row) => state.logs.selected.has(logKey(row)));
  if (selectAllButton) {
    selectAllButton.disabled = visible.length === 0;
    selectAllButton.textContent = allVisibleSelected ? "取消全选" : "全选";
  }
  if (copyButton) copyButton.disabled = count === 0;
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

function claimTasks() {
  const list = state.overview?.claim_tasks;
  return Array.isArray(list) && list.length ? list : FALLBACK_CLAIM_TASKS;
}

function defaultClaimTasks() {
  const selected = claimTasks().filter((task) => task.default).map((task) => task.id);
  return selected.length ? selected : ["daily_checkin"];
}

function claimSelection(member, team) {
  const key = `${team.team_id}:${member.member_id}`;
  const stored = state.claimTasks.get(key);
  if (!stored) return defaultClaimTasks();
  const known = new Set(claimTasks().map((task) => task.id));
  return stored.filter((id) => known.has(id));
}

const SPINNER = '<span class="btn-spinner" aria-hidden="true"></span>';

/** 某位队员本次面板代领的逐项进度；没有进行中的任务时返回 null。 */
function claimProgressFor(team, member) {
  return state.claimProgress.get(`${team.team_id}:${member.member_id}`) || null;
}

/** 代领请求进行中时轮询逐项进度；返回停止函数，调用方在结束时清理。 */
function pollClaimProgress(teamId, memberId, key) {
  let stopped = false;
  let timer = null;
  const tick = async () => {
    if (stopped) return;
    try {
      const data = await bridge.apiGet("panel/claim-progress", {
        team_id: teamId,
        member_id: memberId,
      });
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
  const items = claimTasks().map((task) => {
    const order = selected.indexOf(task.id);
    const badge = order === -1 ? "" : `<span class="claim-order" aria-hidden="true">${order + 1}</span>`;
    // 执行中把右侧说明换成逐项状态，便于看出哪一步在跑、哪一步还没跑。
    // 未勾选且没有结果的任务本次不会执行，仍然显示原来的说明。
    const status = progress && (order !== -1 || progress.done.has(task.id))
      ? claimRowStatus(progress, task.id)
      : null;
    const tail = status
      ? `<span class="claim-status is-${status.tone}"${status.title ? ` title="${esc(status.title)}"` : ""}${status.tone === "running" ? ' aria-live="polite"' : ""}>${status.tone === "running" ? SPINNER : ""}${esc(status.text)}</span>`
      : `<span class="claim-note">${esc(task.note || "")}</span>`;
    return `<li role="presentation"><button type="button" class="claim-option${order === -1 ? "" : " is-selected"}" role="option" aria-selected="${order !== -1}" data-action="toggle-claim-task" data-team="${esc(team.team_id)}" data-member="${esc(member.member_id)}" data-task="${esc(task.id)}" ${busy ? "disabled" : ""}>${badge}<span class="claim-label">${esc(task.label)}</span>${tail}</button></li>`;
  }).join("");
  const summary = selected.length
    ? selected.map((id) => claimTasks().find((task) => task.id === id)?.label || id).join(" → ")
    : "请选择任务";
  const menuId = `claim-menu-${esc(team.team_id)}-${esc(member.member_id)}`;
  return `<div class="claim-picker${open ? " is-open" : ""}">
    <button class="btn btn-quiet btn-small claim-trigger" type="button" data-action="toggle-claim-menu" data-team="${esc(team.team_id)}" data-member="${esc(member.member_id)}" aria-haspopup="listbox" aria-expanded="${open}" aria-controls="${menuId}" ${busy ? 'disabled aria-busy="true"' : ""}>${active ? SPINNER : ""}${active ? "执行中…" : "签到"} <span class="claim-summary">${esc(summary)}</span><span class="select-chevron" aria-hidden="true"></span></button>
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
  if (hasUsable) return claimTaskPicker(member, team);
  if (!member.mapped) return "";
  const marked = member.source === "self" || member.source === "admin";
  const key = `${team.team_id}:${member.member_id}`;
  const busy = state.markingCheckin.has(key);
  return `<button class="btn btn-quiet btn-small" type="button" data-action="member-checkin" data-team="${esc(team.team_id)}" data-member="${esc(member.member_id)}" data-done="${marked ? "false" : "true"}" ${busy ? "disabled" : ""}>${marked ? "撤销" : "今日已签"}</button>`;
}

function memberPrefsSummary(member) {
  const windows = Array.isArray(member.reminder_windows) ? member.reminder_windows : [];
  const parts = [];
  if (windows.length) parts.push(`时段 ${windows.join(", ")}`);
  if (member.workday_dnd === true) parts.push("工作日免打扰");
  return parts.length ? parts.join(" · ") : "全天可 @";
}

function memberPrefsControl(member, team) {
  if (!member.mapped || !member.qq) return "";
  const editor = state.memberPrefs;
  const memberKey = String(member.member_id || member.qq || "");
  const selected = editor?.team === team.team_id && editor.member === memberKey;
  const summary = memberPrefsSummary(member);
  const hasCustom = (Array.isArray(member.reminder_windows) && member.reminder_windows.length > 0) || member.workday_dnd === true;
  return `<button class="btn btn-quiet btn-small member-prefs-trigger${hasCustom ? " is-configured" : ""}" type="button" data-action="member-prefs" data-team="${esc(team.team_id)}" data-member="${esc(memberKey)}" aria-expanded="${selected}" aria-controls="member-prefs-${esc(team.team_id)}">提醒时段：${esc(summary)}</button>`;
}

function notifyGroupLabel(pair) {
  const group = (state.overview?.bindings || []).find(
    (item) => String(item.platform_id) === String(pair.platform_id) && String(item.group_id) === String(pair.group_id)
  );
  const name = group?.group_name || "";
  return name ? `${name}（${pair.group_id}）` : String(pair.group_id);
}

function notifyGroupsEditor(team, editor) {
  const current = Array.isArray(editor.notifyGroups) ? editor.notifyGroups : [];
  const registered = String(team.group_id || "");
  const chips = current.length
    ? current.map((pair) => {
      const key = `${pair.platform_id}:${pair.group_id}`;
      const mark = String(pair.group_id) === registered ? '<span class="mapping-auto">登记群</span>' : "";
      return `<li class="time-chip"><span class="num">${esc(notifyGroupLabel(pair))}</span>${mark}<button type="button" class="time-remove" data-action="remove-notify-group" data-pair="${esc(key)}" aria-label="移出 ${esc(pair.group_id)}" ${editor.saving ? "disabled" : ""}>${ICONS.close}</button></li>`;
    }).join("")
    : '<li class="list-empty">一个通知群都没有订阅：卡片里仍显示名字，但不会被 @</li>';
  const candidates = (state.overview?.bindings || []).filter(
    (item) => !current.some((pair) => String(pair.platform_id) === String(item.platform_id) && String(pair.group_id) === String(item.group_id))
  );
  const options = candidates
    .map((item) => `<option value="${esc(`${item.platform_id}:${item.group_id}`)}">${esc(item.group_name ? `${item.group_name}（${item.group_id}）` : item.group_id)}</option>`)
    .join("");
  return `<div class="notify-groups-block">
    <div class="member-prefs-head"><strong>通知群</strong>
      <small>与群内指令「超核 在此通知」「超核 此处不通知」共用同一份跨月设置；可多选，也可以一个都不订阅。</small></div>
    <ul class="time-list member-window-list">${chips}</ul>
    <div class="member-prefs-controls">
      <label class="field"><span>添加通知群（仅列已绑定的群）</span>
        <select name="notify_group" ${editor.saving || !candidates.length ? "disabled" : ""}>${options || '<option value="">没有可添加的已绑定群</option>'}</select></label>
      <button class="btn btn-quiet btn-small" type="button" data-action="add-notify-group" data-team="${esc(team.team_id)}" ${editor.saving || !candidates.length ? "disabled" : ""}>添加</button>
    </div>
    <div class="member-prefs-switches">
      <button class="switch" type="button" data-action="toggle-notify-card" role="switch" aria-checked="${editor.notifyCard ? "true" : "false"}" ${editor.saving ? "disabled" : ""}>
        <span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span>
        <span class="switch-label">通知卡片</span>
        <span class="switch-note">在登记群以外的通知群也附上小队卡片；登记群始终附卡片</span>
      </button>
    </div>
  </div>`;
}

function memberPrefsEditor(team) {
  const editor = state.memberPrefs;
  if (editor?.team !== team.team_id) return "";
  const member = team.members.find((item) => String(item.member_id || item.qq || "") === editor.member);
  if (!member) return "";
  const displayName = member.mapped ? member.group_label || member.label || "队员" : member.label || "队员";
  const windows = Array.isArray(editor.windows) ? editor.windows : [];
  const chips = windows.length
    ? windows.map((win) => `<li class="time-chip"><span class="num">${esc(win)}</span><button type="button" class="time-remove" data-action="remove-member-window" data-window="${esc(win)}" aria-label="删除 ${esc(win)}" ${editor.saving ? "disabled" : ""}>${ICONS.close}</button></li>`).join("")
    : '<li class="list-empty">未限制时段（全天可 @）</li>';
  return `<div class="mapping-surface member-prefs-surface" id="member-prefs-${esc(team.team_id)}" aria-label="队员提醒时段设置">
    <form class="member-prefs-form" data-team="${esc(team.team_id)}" data-member="${esc(editor.member)}" novalidate>
      <div class="member-prefs-head">
        <strong>${esc(member.number ? `序号 ${member.number}（${displayName}）` : displayName)}的个人提醒设置</strong>
        <small>与群内指令「超核 提醒时段」「超核 工作日免打扰」共用同一份跨月设置；时段外状态卡片照常发送，只是不 @ 该队员。</small>
      </div>
      <ul class="time-list member-window-list">${chips}</ul>
      <div class="member-prefs-controls">
        <label class="field"><span>开始时刻</span><input type="text" id="member-win-start-${esc(team.team_id)}" value="${esc(editor.startInput || "18:00")}" ${editor.saving ? "disabled" : ""} /></label>
        <label class="field"><span>结束时刻（支持 24:00）</span><input type="text" id="member-win-end-${esc(team.team_id)}" value="${esc(editor.endInput || "24:00")}" data-allow-24="true" ${editor.saving ? "disabled" : ""} /></label>
        <button class="btn btn-quiet btn-small" type="button" data-action="add-member-window" data-team="${esc(team.team_id)}" ${editor.saving ? "disabled" : ""}>添加时段</button>
        <label class="field member-window-raw"><span>或直接填写时段（多个用英文逗号分隔）</span><input type="text" name="raw_windows" autocomplete="off" spellcheck="false" placeholder="例如 12:00-13:00,19:00-24:00；留空表示全天可 @" value="${esc(windows.join(","))}" ${editor.saving ? "disabled" : ""} /></label>
      </div>
      <div class="member-prefs-switches">
        <button class="switch" type="button" data-action="toggle-member-dnd" role="switch" aria-checked="${editor.workdayDnd ? "true" : "false"}" ${editor.saving ? "disabled" : ""}>
          <span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span>
          <span class="switch-label">工作日免打扰</span>
          <span class="switch-note">法定工作日（含调休上班日）08:00–18:00 不 @，休息日照常提醒</span>
        </button>
      </div>
      ${notifyGroupsEditor(team, editor)}
      <div class="member-prefs-actions">
        <button class="btn btn-primary btn-small" type="submit" ${editor.saving ? "disabled" : ""}>${editor.saving ? "正在保存…" : "保存设置"}</button>
        <button class="btn btn-quiet btn-small" type="button" data-action="clear-member-windows" ${editor.saving ? "disabled" : ""}>恢复全天可 @</button>
        <button class="btn btn-quiet btn-small" type="button" data-action="cancel-member-prefs" ${editor.saving ? "disabled" : ""}>关闭</button>
        ${editor.error ? `<span class="form-error" role="alert">${esc(editor.error)}</span>` : ""}
      </div>
    </form>
  </div>`;
}
function mappingControl(member, team) {
  const editor = state.mapping;
  const selected = editor?.team === team.team_id && editor.member === member.member_id;
  const autoBadge = member.mapping_source === "auto" ? '<span class="mapping-auto">自动对应</span>' : "";
  return `${autoBadge}<button class="btn btn-quiet btn-small" type="button" data-action="map" data-team="${esc(team.team_id)}" data-member="${esc(member.member_id)}" aria-expanded="${selected}" aria-controls="mapping-${esc(team.team_id)}" ${selected ? "disabled" : ""}>${member.mapped ? "更改对应" : "对应群成员"}</button>${memberPrefsControl(member, team)}${checkinControl(member, team)}`;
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


function memberRow(member, team) {
  const name = member.label || "队员";
  if (!team.server_team_id) {
    return `<li class="member ${member.done ? "is-signed" : "is-pending"}">${avatar(qqAvatar(member.qq), name)}
      <span class="member-name">${esc(name)}</span><span class="member-state">${member.done ? ICONS.check + "已签" : ICONS.dot + "未签"}${memberPrefsControl({ ...member, mapped: Boolean(member.qq) }, team)}</span></li>`;
  }
  const groupName = member.group_label || "群成员";
  const primaryName = member.mapped ? groupName : name;
  const portraits = member.mapped
    ? `${avatar(member.group_avatar || qqAvatar(member.qq), groupName, "identity-front")}${avatar(member.activity_avatar, name, "identity-back")}`
    : avatar(member.activity_avatar, name, "identity-front");
  const daily = ["done", "pending"].includes(member.checkin_status) ? member.checkin_status : "unknown";
  const dailyLabels = {done: "已签", pending: "未签", unknown: "未知"};
  const sourceLabel = member.source_label || (member.source === "delta" ? "积分推算" : member.source === "admin" ? "管理员确认" : member.source === "self" ? "本人确认" : member.source === "server" ? "官方记录" : "");
  const dailyText = sourceLabel ? `${dailyLabels[daily]} · ${sourceLabel}` : dailyLabels[daily];
  return `<li class="member activity-member">
    <div class="activity-identity"><span class="identity-avatars${member.mapped ? " is-mapped" : ""}">${portraits}${member.leader ? ICONS.crown : ""}</span>
      <span class="member-name"><span class="member-primary"><span class="member-number">${esc(member.number)}.</span> ${esc(primaryName)}${member.leader ? '<span class="captain-label">队长</span>' : ""}<span class="member-daily is-${daily}">${esc(dailyText)}</span></span>${member.mapped ? `<span class="activity-nickname">活动昵称：${esc(name)}</span>` : ""}</span><span class="personal-points" aria-label="个人累计 ${esc(member.points ?? "未知")} 分"><span class="num">${esc(member.points ?? "—")}</span> 分</span></div>
    <div class="member-facts">${!member.mapped ? '<span class="member-reminder">未对应 · 不提醒</span>' : member.reminder_enabled === false ? '<span class="member-reminder">提醒已退出</span>' : ""}${mappingControl(member, team)}</div>
  </li>`;
}

function teamActions(team) {
  if (state.confirming === team.team_id) {
    return `<div class="confirm" role="group" aria-label="确认删除小队">
      <span class="confirm-text">删除后小队记录和本月签到记录都会清除。</span>
      <button class="btn btn-danger" type="button" data-action="confirm-delete" data-team="${esc(team.team_id)}">确认删除</button>
      <button class="btn btn-quiet" type="button" data-action="cancel-delete">取消</button>
    </div>`;
  }
  return `<button class="btn btn-danger-quiet" type="button" data-action="delete" data-team="${esc(team.team_id)}">删除小队</button>`;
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
  return `<article class="team${team.server_team_id ? " server-team" : ""}${team.bound ? "" : " is-unbound"}${collapsed ? " is-collapsed" : ""}" data-team="${esc(team.team_id)}">
    <header class="team-head">
      <div class="team-title">
        <h3>${esc(team.name || "未命名小队")}</h3>
        <p class="team-meta">成行第 <span class="num">${team.day_index}</span> 天 · ${team.server_team_id ? "已绑定活动队伍" : "手动小队"}</p>
      </div>
      <div class="team-head-side">
        ${statusChip(team)}
        ${collapseToggle("team", team.team_id, team.name || "小队", collapsed, bodyId)}
      </div>
    </header>
    <div class="team-collapse" id="${esc(bodyId)}"${collapsed ? " hidden" : ""}>
    <div class="team-body">
      <div class="roster-block">
        <p class="block-label">今日签到 ${esc(team.done_today)}/${esc(team.member_count)}</p>
        <ul class="roster" style="--member-count: ${team.members.length || 1}">${team.members.map((member) => memberRow(member, team)).join("")}</ul>
        ${mappingEditor(team)}
        ${memberPrefsEditor(team)}
      </div>
      <div class="progress-block">
        <div class="points"><span class="points-value">${team.points}</span><span class="points-unit">分</span>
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
      ${teamActions(team)}
    </footer>
    </div>
  </article>`;
}

/** 群卡片头部：头像 + 群名 + 群号，右侧是小队/签到统计和折叠按钮。 */
function groupHeading(platformId, groupId, name, stats, extra) {
  const label = (name || "").trim();
  return `<header class="group-head">
    ${avatar(groupAvatar(groupId), label || groupId, "avatar-square")}
    <div class="group-title">
      <h2>${label ? esc(label) : `<span class="num">${esc(groupId)}</span>`}</h2>
      <p class="group-meta">${label ? `<span class="num">${esc(groupId)}</span> · ` : ""}${esc(platformId)}</p>
    </div>
    ${stats}
    ${extra}
  </header>`;
}

/** 群统计：小队数量与今日签到进度，让折叠状态也保留关键信息。 */
function groupStats(teams) {
  const total = teams.reduce((sum, team) => sum + team.member_count, 0);
  const signed = teams.reduce((sum, team) => sum + team.done_today, 0);
  const allDone = total > 0 && signed >= total;
  return `<p class="group-stats">
    <span class="group-stat"><span class="num">${teams.length}</span> 支小队</span>
    <span class="group-stat${allDone ? " is-done" : ""}">今日 <span class="num">${signed}</span>/<span class="num">${total}</span> 人已签</span>
  </p>`;
}
/* 折叠：群卡片与小队卡片各自独立收起，状态只在本次会话内保留。 */

const ORPHAN_GROUP = "unbound";

const groupKey = (platformId, groupId) => `${platformId}/${groupId}`;

/** 折叠控件引用的元素 id：保留安全字符，并附上短哈希避免中文名被清理后重名。 */
function domId(prefix, value) {
  const raw = String(value);
  let hash = 0;
  for (let index = 0; index < raw.length; index += 1) {
    hash = (hash * 31 + raw.charCodeAt(index)) >>> 0;
  }
  return `${prefix}-${hash.toString(36)}-${raw.replace(/[^A-Za-z0-9_-]+/g, "-")}`;
}

function collapseToggle(kind, key, label, collapsed, controls) {
  const action = kind === "group" ? "toggle-group" : "toggle-team";
  const attr = kind === "group" ? "data-group-key" : "data-team-key";
  return `<button class="collapse-toggle" type="button" data-action="${action}" ${attr}="${esc(key)}" aria-expanded="${collapsed ? "false" : "true"}" aria-controls="${esc(controls)}" aria-label="${collapsed ? "展开" : "收起"}${esc(label)}"><span class="collapse-toggle-text">${collapsed ? "展开" : "收起"}</span><svg class="collapse-chevron" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9.5 6 6 6-6"/></svg></button>`;
}

/** 群卡片顺序与 renderTeams 一致：先按绑定顺序，再补上已解绑的群。 */
function groupSections() {
  const ov = state.overview;
  const teams = ov.teams;
  const sections = ov.bindings.map((binding) => ({
    key: groupKey(binding.platform_id, binding.group_id),
    platform_id: binding.platform_id,
    group_id: binding.group_id,
    name: binding.group_name,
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

/** 首次渲染只展开第一支小队及其所在的群，其余默认收起；此后新出现的群和小队同样默认收起。 */
function syncCollapse() {
  if (!state.overview) return;
  const sections = groupSections();
  const anchorIndex = sections.findIndex((section) => section.teams.length);
  const anchorGroup = anchorIndex >= 0 ? sections[anchorIndex].key : null;
  const anchorTeam = anchorIndex >= 0 ? sections[anchorIndex].teams[0]?.team_id : null;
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
}

function renderTeams() {
  const ov = state.overview;
  const container = $("teams-content");
  $("teams-loading").hidden = true;
  container.hidden = false;
  if (!ov.bindings.length) {
    container.innerHTML = `<div class="empty">
      <h2>还没有绑定任何群</h2>
      <p>插件现在在所有群里都不响应。先选择 Bot 和它所在的群；绑定后群内即可使用“超核 登录”“超核 建队”等命令和提醒，Bot 管理员也可在群内发送“超核 开启 / 关闭”绑定或解除绑定。</p>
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
    ? "先在群里或私聊 Bot 发送“超核 登录”"
    : gOn ? "先在群里发送“超核 登录”"
    : pOn ? "先私聊 Bot 发送“超核 登录”"
    : "先在管理页面录入凭证";
  const groups = groupSections();
  const sections = groups.map((section) => {
    const collapsed = state.collapsed.groups.has(section.key);
    const bodyId = domId("group-body", section.key);
    const label = section.orphan ? "已解除绑定的群" : (section.name || "").trim() || `群 ${section.group_id}`;
    const extra = collapseToggle("group", section.key, label, collapsed, bodyId);
    if (section.orphan) {
      const orphanStats = `<p class="group-stats"><span class="group-stat"><span class="num">${section.teams.length}</span> 支小队</span><span class="group-stat">已解绑</span></p>`;
      return `<section class="group group-orphans${collapsed ? " is-collapsed" : ""}">
      <header class="group-head"><div class="group-title"><h2>已解除绑定的群</h2>
      <p class="group-meta">这些小队的群已解除绑定，插件在那里静默；数据保留到月底。</p></div>${orphanStats}${extra}</header>
      <div class="group-collapse" id="${esc(bodyId)}"${collapsed ? " hidden" : ""}>${section.teams.map(renderTeam).join("")}</div>
    </section>`;
    }
    const body = section.teams.length
      ? section.teams.map(renderTeam).join("")
      : `<p class="group-empty">这个群还没有小队。${loginHint}，再在群里发送“超核 建队”；未对应的活动队员可由管理员对应群成员。</p>`;
    return `<section class="group${collapsed ? " is-collapsed" : ""}">${groupHeading(section.platform_id, section.group_id, section.name, groupStats(section.teams), extra)}<div class="group-collapse" id="${esc(bodyId)}"${collapsed ? " hidden" : ""}>${body}</div></section>`;
  });
  const groupCount = groups.length;
  const teamCount = teams.filter((team) => team.bound).length;
  const allTeams = groups.flatMap((section) => section.teams);
  const allExpanded = !groups.some((section) => state.collapsed.groups.has(section.key))
    && !allTeams.some((team) => state.collapsed.teams.has(team.team_id));
  const allCollapsed = groups.every((section) => state.collapsed.groups.has(section.key))
    && allTeams.every((team) => state.collapsed.teams.has(team.team_id));
  container.innerHTML = `<div class="teams-bar">
    <p class="summary">今日 <span class="num">${signed}</span>/<span class="num">${total}</span> 人已签 · <span class="num">${teamCount}</span> 支小队</p>
    <div class="collapse-actions" role="group" aria-label="群与小队折叠">
      <button class="btn btn-quiet btn-small" type="button" data-action="expand-all"${allExpanded ? " disabled" : ""}>一键展开全部</button>
      <button class="btn btn-quiet btn-small" type="button" data-action="collapse-all"${allCollapsed ? " disabled" : ""}>一键折叠全部</button>
    </div>
  </div>
  <p class="collapse-hint">共 <span class="num">${groupCount}</span> 个群，点击群或小队右上角的“展开/收起”单独控制。</p>${sections.join("")}`;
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

const credentials = { rows: null, consent: "", loading: false, saving: false, deleting: false, confirming: null, editing: null };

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
  const mode = row.claim_mode || (row.team_id != null && row.team_id !== "" ? "personal" : "inactive");
  if (mode === "team") {
    return '<span class="status">按小队领取</span>';
  }
  if (mode === "personal") {
    const group = row.delivery_group_name || row.delivery_group_id || "";
    const sub = group ? `<span class="cell-sub">投递群：${esc(group)}</span>` : "";
    return `<span class="status status-personal">按个人领取</span>${sub}`;
  }
  return '<span class="status status-warn">未满足前提</span>';
}

function failureNotifyCell(row) {
  const mode = row.claim_mode || (row.team_id != null && row.team_id !== "" ? "personal" : "inactive");
  const owner = String(row.owner_qq || "");
  const initiator = String(row.initiator_qq || owner);
  const platform = String(row.delivery_platform_id || row.origin_platform_id || state.overview?.bindings?.[0]?.platform_id || "aiocqhttp");
  const windows = Array.isArray(row.reminder_windows) ? row.reminder_windows : [];
  const dnd = row.workday_dnd === true;
  const winSummary = [
    windows.length ? `时段 ${windows.join(", ")}` : "全天可 @",
    dnd ? "工作日免打扰" : "",
  ].filter(Boolean).join(" · ");
  const editBtn = `<button class="btn btn-quiet btn-small credential-prefs-btn" type="button" data-credential-action="edit-prefs" data-owner="${esc(owner)}" data-qq="${esc(initiator)}" data-platform="${esc(platform)}">${esc(winSummary)}</button>`;
  if (mode === "team") {
    return `<span class="cell-sub">随小队提醒</span>${editBtn}`;
  }
  const checked = row.failure_notify === true;
  const statusSpan = checked
    ? '<span class="status status-ok">已开启</span>'
    : '<span class="cell-sub">未开启（仅失效提醒）</span>';
  const toggle = `<button class="switch credential-failure-switch" type="button" role="switch" aria-checked="${checked}" aria-label="切换 ${esc(initiator)} 的个人失败提醒" data-credential-action="toggle-failure-notify" data-owner="${esc(owner)}" data-qq="${esc(initiator)}" data-platform="${esc(platform)}"><span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span></button>`;
  return `<div class="credential-notify-wrap">${toggle}${statusSpan}</div>${editBtn}`;
}

function credentialPrefsRow(row) {
  const owner = String(row.owner_qq || "");
  const editor = credentials.editing;
  if (!editor || editor.owner !== owner) return "";
  const initiator = String(row.initiator_qq || owner);
  const name = String(row.initiator_label || row.nickname || initiator);
  return `<tr class="credential-prefs-row" data-owner-prefs="${esc(owner)}"><td colspan="9">
    <form class="credential-prefs-form" data-owner="${esc(owner)}" data-qq="${esc(editor.qq)}" data-platform="${esc(editor.platform)}" novalidate>
      <div class="member-prefs-head">
        <strong>${esc(name)}（<span class="num">${esc(editor.qq)}</span>）的个人提醒设置</strong>
        <small>修改提醒时段、工作日免打扰与失败提醒开关，立即写入跨月个人设置。</small>
      </div>
      <div class="member-prefs-controls">
        <label class="field member-window-raw"><span>可被 @ 的时段（HH:MM-HH:MM，多个用英文逗号分隔，留空为全天可 @）</span>
          <input type="text" name="raw_windows" autocomplete="off" spellcheck="false" placeholder="例如 18:00-24:00 或 12:00-13:00,19:00-24:00" value="${esc(editor.rawWindows)}" ${editor.saving ? "disabled" : ""} /></label>
        <button class="switch" type="button" data-credential-action="toggle-edit-dnd" data-owner="${esc(owner)}" role="switch" aria-checked="${editor.workdayDnd ? "true" : "false"}" ${editor.saving ? "disabled" : ""}>
          <span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span>
          <span class="switch-label">工作日免打扰（08:00–18:00 不 @）</span>
        </button>
        <button class="switch" type="button" data-credential-action="toggle-edit-failure" data-owner="${esc(owner)}" role="switch" aria-checked="${editor.failureNotify ? "true" : "false"}" ${editor.saving ? "disabled" : ""}>
          <span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span>
          <span class="switch-label">个人自动领取失败提醒</span>
        </button>
      </div>
      <div class="member-prefs-actions">
        <button class="btn btn-primary btn-small" type="submit" ${editor.saving ? "disabled" : ""}>${editor.saving ? "正在保存…" : "保存设置"}</button>
        <button class="btn btn-quiet btn-small" type="button" data-credential-action="clear-prefs" data-owner="${esc(owner)}" ${editor.saving ? "disabled" : ""}>清除时段</button>
        <button class="btn btn-quiet btn-small" type="button" data-credential-action="close-prefs" data-owner="${esc(owner)}" ${editor.saving ? "disabled" : ""}>取消</button>
        ${editor.error ? `<span class="form-error" role="alert">${esc(editor.error)}</span>` : ""}
      </div>
    </form>
  </td></tr>`;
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
    already: "今日已领",
    not_logged_in: "尚未登录游戏",
    invalid_credential: "凭证失效",
    unconfirmed: "未确认",
    failed: "失败",
    no_credential: "无可用凭证",
    no_role: "未找到角色",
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

function renderCredentials() {
  const list = $("credentials-list");
  list.setAttribute("aria-busy", String(credentials.loading));
  if (credentials.rows === null) {
    list.innerHTML = credentials.loading
      ? '<p class="list-empty">正在加载凭证与提交说明…</p>' : "";
    return;
  }
  if (!credentials.rows.length) {
    list.innerHTML = '<p class="list-empty">还没有保存凭证。队员可在群里或私聊 Bot 发送“超核 登录”；扫码不可用时，管理员可在此录入。</p>';
    return;
  }
  const groups = new Map();
  for (const row of credentials.rows) {
    const key = row.team_id == null || row.team_id === "" ? null : String(row.team_id);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  list.innerHTML = [...groups.entries()].sort(([a], [b]) => (a === null) - (b === null)).map(([id, rows]) => {
    const team = id === null ? "未关联小队" : (rows.find((row) => row.team_name)?.team_name || "小队");
    return `<section class="credential-group">
      <h3 class="section-title">${esc(team)}${id === null ? "" : ` <span class="cell-sub">小队编号 ${esc(id)}</span>`}</h3>
      <div class="credential-table-wrap" tabindex="0" role="region" aria-label="${esc(team)}凭证列表">
      <table class="bindings credential-table">
        <thead><tr><th scope="col">所有者 QQ（扫码账号）</th><th scope="col">关联群成员（发起人）</th><th scope="col">领取方式</th><th scope="col">失败提醒</th><th scope="col">今日领取</th><th scope="col">核对结果</th><th scope="col">最近成功使用（北京时间）</th><th scope="col">失效状态</th><th scope="col">操作</th></tr></thead>
        <tbody>${rows.map((row) => {
          const owner = String(row.owner_qq || "");
          const initiator = String(row.initiator_qq || owner);
          const ownerName = String(row.nickname || "").trim() || owner;
          const ownerAvatar = String(row.avatar || "").trim() || qqAvatar(owner);
          const initiatorName = String(row.initiator_label || "").trim() || initiator;
          const initiatorAvatar = String(row.initiator_avatar || "").trim() || qqAvatar(initiator);
          const confirming = credentials.confirming === owner;
          return `<tr data-owner-row="${esc(owner)}" data-claim-mode="${esc(row.claim_mode || "")}">
            <th scope="row" class="credential-owner"><span class="cell-group credential-identity">${avatar(ownerAvatar, ownerName)}<span><span class="cell-title">${esc(ownerName)}</span><span class="cell-sub num">${esc(owner)}</span></span></span></th>
            <td class="credential-initiator"><span class="cell-group credential-identity">${avatar(initiatorAvatar, initiatorName)}<span><span class="cell-title">${esc(initiatorName)}</span><span class="cell-sub num">${esc(initiator)}</span></span></span></td>
            <td class="credential-mode">${claimModeCell(row)}</td>
            <td class="credential-notify">${failureNotifyCell(row)}</td>
            <td><span class="${claimStatusClass(row)}">${esc(claimStatusText(row))}</span></td>
            <td>${row.verified === true ? "已核对" : "未核对"}</td>
            <td class="num">${esc(credentialTime(row.last_used_at))}</td>
            <td><span class="${row.invalid === true ? "status status-bad" : ""}">${row.invalid === true ? "已失效" : "未标记失效"}</span></td>
            <td class="cell-action">${confirming
              ? `<div class="confirm"><span class="confirm-text">删除此行凭证？不可恢复；不会撤销 QQ 授权。</span>
                <button class="btn btn-danger" type="button" data-credential-action="confirm" data-owner="${esc(owner)}" ${credentials.deleting ? "disabled" : ""}>${credentials.deleting ? "删除中…" : "确认删除"}</button>
                <button class="btn btn-quiet" type="button" data-credential-action="cancel" data-owner="${esc(owner)}" ${credentials.deleting ? "disabled" : ""}>取消</button></div>`
              : `<button class="btn btn-danger-quiet" type="button" data-credential-action="delete" data-owner="${esc(owner)}" ${credentials.saving || credentials.deleting || credentials.loading || !credentials.consent ? "disabled" : ""}>删除</button>`}</td>
          </tr>${credentialPrefsRow(row)}`;
        }).join("")}</tbody>
      </table></div></section>`;
  }).join("");
}

async function loadCredentials() {
  if (credentials.loading || credentials.saving || credentials.deleting) return;
  closeCredentialForm();
  credentials.confirming = null;
  credentials.loading = true;
  credentials.consent = "";
  $("credentials-open").disabled = true;
  $("credentials-refresh").disabled = true;
  $("credentials-status").textContent = credentials.rows === null ? "" : "正在刷新，以下为上次加载的记录。";
  renderCredentials();
  try {
    const data = await bridge.apiGet("panel/credentials");
    if (!Array.isArray(data.credentials) || typeof data.consent_text !== "string" || !data.consent_text.trim()) {
      throw new Error("Invalid credential metadata");
    }
    credentials.rows = data.credentials;
    credentials.consent = data.consent_text;
    $("credential-consent").textContent = credentials.consent;
    $("credentials-status").textContent = `共 ${credentials.rows.length} 份凭证；仅展示管理信息，不回显凭证。`;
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
  credentials.confirming = null;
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
  if (!credentials.consent || credentials.saving) return;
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
$("credentials-refresh").addEventListener("click", loadCredentials);
$("credentials-list").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-credential-action]");
  if (!button || button.disabled || credentials.loading || credentials.saving || credentials.deleting || !credentials.consent) return;
  const owner = button.dataset.owner;
  const action = button.dataset.credentialAction;
  if (action === "toggle-failure-notify") {
    const fromKeyboard = event.detail === 0;
    if (!fromKeyboard && !event.target.closest(".switch-track")) return;
    const qq = button.dataset.qq || owner;
    const platform = button.dataset.platform || "aiocqhttp";
    const row = (credentials.rows || []).find((item) => String(item.owner_qq) === owner);
    const next = !(row?.failure_notify === true);
    try {
      const res = await bridge.apiPost("panel/user-settings", {
        platform_id: platform,
        qq,
        failure_notify: next,
      });
      if (row) row.failure_notify = Boolean(res?.failure_notify);
      await loadOverview();
      renderCredentials();
      renderTeams();
      showToast(next ? "已开启个人失败提醒" : "已关闭个人失败提醒");
    } catch (error) {
      showToast(error.message || "保存失败", "bad");
      renderCredentials();
    }
    return;
  }
  if (action === "edit-prefs") {
    const row = (credentials.rows || []).find((item) => String(item.owner_qq) === owner);
    if (!row) return;
    if (credentials.editing?.owner === owner) {
      credentials.editing = null;
    } else {
      credentials.editing = {
        owner,
        qq: button.dataset.qq || String(row.initiator_qq || owner),
        platform: button.dataset.platform || String(row.delivery_platform_id || row.origin_platform_id || "aiocqhttp"),
        rawWindows: Array.isArray(row.reminder_windows) ? row.reminder_windows.join(",") : "",
        workdayDnd: row.workday_dnd === true,
        failureNotify: row.failure_notify === true,
        saving: false,
        error: "",
      };
    }
    renderCredentials();
    return;
  }
  if (action === "close-prefs") {
    credentials.editing = null;
    renderCredentials();
    return;
  }
  if (action === "clear-prefs") {
    if (credentials.editing?.owner === owner) {
      credentials.editing.rawWindows = "";
      credentials.editing.error = "";
      renderCredentials();
    }
    return;
  }
  if (action === "toggle-edit-dnd" || action === "toggle-edit-failure") {
    const fromKeyboard = event.detail === 0;
    if (!fromKeyboard && !event.target.closest(".switch-track")) return;
    if (credentials.editing?.owner !== owner) return;
    const form = button.closest(".credential-prefs-form");
    if (form) {
      const input = form.querySelector('input[name="raw_windows"]');
      if (input) credentials.editing.rawWindows = input.value;
    }
    if (action === "toggle-edit-dnd") credentials.editing.workdayDnd = !credentials.editing.workdayDnd;
    else credentials.editing.failureNotify = !credentials.editing.failureNotify;
    renderCredentials();
    return;
  }
  if (action === "delete" || action === "cancel") {
    closeCredentialForm();
    credentials.confirming = action === "delete" ? owner : null;
    renderCredentials();
    const next = action === "delete" ? "cancel" : "delete";
    [...$("credentials-list").querySelectorAll(`[data-credential-action="${next}"]`)]
      .find((item) => item.dataset.owner === owner)?.focus();
    return;
  }
  if (action !== "confirm" || credentials.confirming !== owner) return;
  credentials.deleting = true;
  $("credentials-open").disabled = true;
  $("credentials-refresh").disabled = true;
  renderCredentials();
  let deleted = false;
  try {
    const result = await bridge.apiPost("panel/credentials/delete", { owner_qq: owner });
    if (typeof result?.deleted !== "boolean") throw new Error("Invalid deletion result");
    deleted = true;
    showToast(result.deleted ? "凭证已删除；如需撤销授权，请到 QQ 授权管理操作" : "凭证已不存在");
    credentials.rows = credentials.rows.filter((row) => String(row.owner_qq) !== owner);
    credentials.confirming = null;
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
});
window.addEventListener("pagehide", closeCredentialForm);
window.addEventListener("beforeunload", clearCredentialInput);
window.addEventListener("pageshow", clearCredentialInput);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) closeCredentialForm();
});

/* ------------------------------------------------------------------ 通知（#40） */

const notifications = {
  data: null,
  loading: false,
  saving: new Set(),
  view: "groups",
  editing: null,
  error: "",
};

async function loadNotifications({ initial = false } = {}) {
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
    const data = await bridge.apiGet("panel/notifications");
    if (!data || !Array.isArray(data.groups) || !Array.isArray(data.people)) {
      throw new Error("通知数据格式异常");
    }
    notifications.data = data;
    // #41 定时页的「哪些群关了签到提醒」提示依赖这份清单。
    state.checkinMutedGroups = data.muted_checkin_groups || [];
    if (status) {
      const people = data.people.length;
      const groups = data.groups.length;
      const muted = (data.people || []).filter((row) => !row.teams?.some((t) => t.in_queue)).length;
      status.textContent = muted
        ? `${groups} 个群、${people} 名成员；其中 ${muted} 人不在提醒队列，不会被 @。`
        : `${groups} 个群、${people} 名成员；全部在提醒队列中。`;
    }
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
    ? '<span class="notify-tag is-off">工作日免打扰</span>'
    : '<span class="notify-tag is-off">无工作日免打扰</span>');
  chips.push(person.failure_notify === true
    ? '<span class="notify-tag">失败提醒开</span>'
    : '<span class="notify-tag is-off">失败提醒关</span>');
  if (person.notify_card === true) chips.push('<span class="notify-tag">附小队卡片</span>');
  return chips.join("");
}

function notifySwitch({ id, label, note, checked, busy, action, dataset = "" }) {
  return `<button class="switch notify-switch" type="button" role="switch"
    aria-checked="${checked ? "true" : "false"}" data-action="${esc(action)}" data-switch-id="${esc(id)}" ${dataset} ${busy ? "disabled" : ""}>
    <span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span>
    <span class="switch-label">${esc(label)}</span>
    ${note ? `<span class="switch-note">${esc(note)}</span>` : ""}
  </button>`;
}

/* ---------------------------------------------------------- 视图切换与全局 */

function notifyViewTabsHTML(data) {
  const groups = (data.groups || []).length;
  const people = (data.people || []).length;
  const tab = (id, label, count) => `<button class="notify-view-tab" type="button"
    role="tab" aria-selected="${notifications.view === id ? "true" : "false"}"
    data-action="notify-view" data-view="${id}">${esc(label)}<span class="num">${count}</span></button>`;
  return `<div class="notify-view-tabs" role="tablist" aria-label="通知视图">
    ${tab("groups", "按群", groups)}
    ${tab("people", "按成员", people)}
  </div>`;
}

function notifyGlobalHTML(data) {
  const switches = data.switches || {};
  const busyAllDone = notifications.saving.has("notify_all_done");
  const busyRewards = notifications.saving.has("notify_rewards");
  // 固定在页签顶部、两种视图共用：与下面的「某个群 / 某个人」互不影响。
  return `<section class="notify-global">
    <h3 class="notify-global-title">全局开关</h3>
    <div class="notify-global-switches">
      ${notifySwitch({
        id: "notify_all_done",
        label: "全员已签提示",
        note: "全员签到时发一次完成提示与卡片",
        checked: switches.notify_all_done !== false,
        busy: busyAllDone,
        action: "notify-toggle-global",
      })}
      ${notifySwitch({
        id: "notify_rewards",
        label: "领奖提示与代领回执",
        note: "催促未领取的奖励并回执已代领的奖励",
        checked: switches.notify_rewards !== false,
        busy: busyRewards,
        action: "notify-toggle-global",
      })}
    </div>
    <p class="notify-global-note">影响所有群与所有人。关闭后只是不发这类消息，领取与去重台账照旧，重新打开当天仍可补发。</p>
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
    ${notifySwitch({
      id: `sub:${key}`,
      label: "在本群 @ 他",
      note: "",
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
    tip: "登记群：本群有小队登记，每个提醒时刻都会发送签到提醒。\n\n消息内容：未签名单 + 状态卡片 + 活动链接，达成新档位时另外单独发一条档位恭喜。\n\n注意：只 @ 下面勾选了本群的成员；没勾的人出现在名单里但不会被 @。",
  },
  light: {
    label: "简易模式",
    tip: "副群：本群没有小队登记，只有当队里有人勾选了「在本群 @ 他」时才会收到合并文字提醒。\n\n消息内容：只有文字，不含状态卡片；除非有人在个人设置里打开了「通知卡片」，才会附图。\n\n当前没有任何人订阅本群时，这里不会发送任何消息。",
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
  return groups.map((group) => {
    const name = group.group_name
      ? `${esc(group.group_name)}<span class="cell-sub num">${esc(group.group_id)}</span>`
      : `<span class="num">${esc(group.group_id)}</span>`;
    const members = (group.members || []).slice().sort((a, b) => {
      if (a.subscribed !== b.subscribed) return a.subscribed ? -1 : 1;
      return String(a.qq).localeCompare(String(b.qq));
    });
    const rows = members.length
      ? members.map((member) => notifyGroupMemberRow(member, group, data)).join("")
      : '<li class="list-empty">还没有任何成员被对应到小队。</li>';
    // #41 群级签到提醒开关：关掉只停本群的 @ 与状态卡片，自动领取照常。
    const checkinMuted = group.checkin_muted === true;
    const checkinKey = `checkin:${group.platform_id}:${group.group_id}`;
    return `<section class="notify-block notify-group-card${checkinMuted ? " is-muted" : ""}">
      <header class="notify-group-head">
        <span class="cell-group">${avatar(groupAvatar(group.group_id), group.group_name || group.group_id, "avatar-square")}
          <span><span class="cell-title">${name}</span>
          <span class="cell-sub">${esc(group.platform_id)} · ${group.team_count} 支小队 · ${group.subscriber_count} 人订阅</span></span></span>
        <span class="notify-group-flags">${notifySwitch({
          id: checkinKey,
          label: "签到提醒",
          note: "",
          checked: !checkinMuted,
          busy: notifications.saving.has(checkinKey),
          action: "notify-toggle-group-checkin",
          dataset: `data-platform="${esc(group.platform_id)}" data-group="${esc(group.group_id)}"`,
        })}${deliveryBadge(group)}</span>
      </header>
      ${checkinMuted ? `<p class="notify-warn">本群签到提醒已关闭，本群成员收不到 @ 与状态卡片；自动领取照常。</p>` : ""}
      <ul class="notify-group-members">${rows}</ul>
    </section>`;
  }).join("");
}

/* -------------------------------------------------------------- 按成员视图 */

function notifyPersonEditorHTML(person, data) {
  const editor = notifications.editing;
  if (!editor || editor.qq !== person.qq || editor.platform !== person.platform_id) return "";
  const groups = data.groups || [];
  const subscribed = Array.isArray(editor.notifyGroups) ? editor.notifyGroups : [];
  const chips = groups.length
    ? groups.map((group) => {
      const key = `${group.platform_id}:${group.group_id}`;
      const active = subscribed.some((pair) => `${pair.platform_id}:${pair.group_id}` === key);
      const label = group.group_name ? `${group.group_name}（${group.group_id}）` : String(group.group_id);
      return `<button class="notify-chip${active ? " is-on" : ""}" type="button"
        data-action="notify-toggle-group" data-pair="${esc(key)}"
        aria-pressed="${active ? "true" : "false"}" ${editor.saving ? "disabled" : ""}>
        ${esc(label)}${active ? ICONS.check : ""}
      </button>`;
    }).join("")
    : '<p class="list-empty">没有已绑定的群可订阅。</p>';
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
        <p class="section-note">决定是否 @ 他。退出后状态卡片与名单里仍会显示名字。</p>
        <div class="notify-queue-list">${queue}</div>
      </fieldset>
      <fieldset class="notify-fieldset">
        <legend>投递范围</legend>
        <p class="section-note">决定在哪些群 @ 他。一个都不选时，他在任何群都不会被 @。</p>
        <div class="notify-chip-list">${chips}</div>
        <div class="notify-fieldset-row">
          ${notifySwitch({
            id: "notify_card",
            label: "通知卡片",
            note: "在登记群以外的通知群也附上小队卡片",
            checked: editor.notifyCard,
            busy: editor.saving,
            action: "notify-toggle-card",
          })}
        </div>
      </fieldset>
      <fieldset class="notify-fieldset">
        <legend>打扰控制</legend>
        <p class="section-note">时段外不 @ 他，状态卡片照常发送；凭证失效提示不受这些设置限制。</p>
        <label class="field member-window-raw"><span>可被 @ 的时段（HH:MM-HH:MM，多个用英文逗号分隔，留空为全天可 @）</span>
          <input type="text" name="raw_windows" autocomplete="off" spellcheck="false"
            placeholder="例如 18:00-24:00 或 12:00-13:00,19:00-24:00"
            value="${esc(editor.rawWindows)}" ${editor.saving ? "disabled" : ""} /></label>
        <div class="notify-fieldset-row">
          ${notifySwitch({
            id: "workday_dnd",
            label: "工作日免打扰",
            note: "法定工作日 08:00–18:00 不 @",
            checked: editor.workdayDnd,
            busy: editor.saving,
            action: "notify-toggle-dnd",
          })}
        </div>
      </fieldset>
      <fieldset class="notify-fieldset">
        <legend>失败提醒</legend>
        <p class="section-note">只对没有登记小队、由插件单独代领的人生效；领取成功与已领保持静默。</p>
        <div class="notify-fieldset-row">
          ${notifySwitch({
            id: "failure_notify",
            label: "自动领取失败提醒",
            note: "未登录游戏、结果未确认或领取失败时 @ 本人",
            checked: editor.failureNotify,
            busy: editor.saving,
            action: "notify-toggle-failure",
          })}
        </div>
      </fieldset>
      <div class="member-prefs-actions">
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
  const cards = people.map((person) => {
    const key = `${person.platform_id}:${person.qq}`;
    const editing = notifications.editing?.qq === person.qq
      && notifications.editing?.platform === person.platform_id;
    const verdict = notifyVerdict(person);
    const groups = Array.isArray(person.effective_groups) ? person.effective_groups : [];
    const groupText = groups.length
      ? groups.map((pair) => notifyPairLabel(pair, data)).join("、")
      : "一个都不订阅";
    return `<article class="notify-person${editing ? " is-editing" : ""}" data-person="${esc(key)}">
      <header class="notify-person-head">
        ${avatar(qqAvatar(person.qq), person.qq, "avatar-small")}
        <div class="notify-person-id">
          <span class="cell-title num">${esc(person.qq)}</span>
          <span class="status">${esc(NOTIFY_SOURCE_LABEL[person.source] || person.source)}</span>
        </div>
        <span class="notify-verdict is-${esc(verdict.tone)}">${esc(verdict.text)}</span>
        <button class="btn btn-quiet btn-small" type="button"
          data-action="notify-edit-person" data-qq="${esc(person.qq)}" data-platform="${esc(person.platform_id)}"
          aria-expanded="${editing ? "true" : "false"}">${editing ? "收起" : "编辑"}</button>
      </header>
      <dl class="notify-person-facts">
        <div><dt>通知群</dt><dd>${esc(groupText)}</dd></div>
        <div><dt>个人设置</dt><dd class="notify-tags">${notifySummaryChips(person)}</dd></div>
      </dl>
      ${editing ? notifyPersonEditorHTML(person, data) : ""}
    </article>`;
  }).join("");
  return `<section class="notify-block notify-people">
    <p class="section-note">每个开关都与群内命令写同一份数据。展开「编辑」后按分类修改，保存后立即生效。</p>
    ${cards}
  </section>`;
}

/* ---------------------------------------------------------------- 命令对照 */

function renderNotifications() {
  const container = $("notify-content");
  if (!container) return;
  const data = notifications.data;
  const globalSlot = $("notify-global");
  if (data === null) {
    container.innerHTML = notifications.loading
      ? '<div class="loading"><div class="skeleton skeleton-head"></div><div class="skeleton skeleton-card"></div></div>'
      : "";
    if (globalSlot) globalSlot.innerHTML = "";
    return;
  }
  // 全局开关固定在页签顶部，不随「按群 / 按成员」切换而重绘位置。
  if (globalSlot) globalSlot.innerHTML = notifyGlobalHTML(data);
  const body = notifications.view === "people"
    ? notifyPeopleHTML(data)
    : notifyGroupsHTML(data);
  container.innerHTML = [notifyViewTabsHTML(data), body].join("");
  // 单测只取通知段时会缺定时模块的函数，这里按需调用。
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
    failureNotify: person.failure_notify === true,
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
      failure_notify: Boolean(editor.failureNotify),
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
  notify_all_done: {
    label: "全员已签提示",
    off: "关闭后全员已签时不再发送完成提示与卡片；凭证失效提示与代领回执照常发送。当天已发过的那次不会撤回，重新打开后当天仍可补发。",
  },
  notify_rewards: {
    label: "领奖提示与代领回执",
    off: "关闭后不再催促未领取的奖励，也不再回执已代领的奖励；签到提醒、档位恭喜卡片与凭证失效提示不受影响。被关掉的提示不记账，重新打开后当天仍可补发。",
  },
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

async function toggleGroupCheckin(button) {
  const platform = button.dataset.platform || "";
  const group = button.dataset.group || "";
  if (!platform || !group) return;
  const key = `checkin:${platform}:${group}`;
  if (notifications.saving.has(key)) return;
  const row = (notifications.data?.groups || []).find(
    (item) => String(item.platform_id) === platform && String(item.group_id) === group,
  );
  // 点击是「切换」：当前关着（muted=true）就点开，当前开着就点关。
  const next = row?.checkin_muted === true;
  // 关闭会停掉本群的 @ 与状态卡片，容易误触，所以只在关闭时二次确认。
  if (!next) {
    openConfirm({
      title: "关闭本群的签到提醒？",
      text: "关闭后本群不再收到签到提醒的 @ 与状态卡片。\n\n自动领取、领奖催促、代领回执与凭证失效提示都不受影响。",
      confirmText: "确认关闭",
      onConfirm: () => applyGroupCheckin(platform, group, false),
    });
    return;
  }
  await applyGroupCheckin(platform, group, true);
}

async function applyGroupCheckin(platform, group, next) {
  const key = `checkin:${platform}:${group}`;
  if (notifications.saving.has(key)) return;
  notifications.saving.add(key);
  renderNotifications();
  try {
    await bridge.apiPost("panel/group-checkin", {
      platform_id: platform,
      group_id: group,
      muted: !next,
    });
    const row = (notifications.data?.groups || []).find(
      (item) => String(item.platform_id) === platform && String(item.group_id) === group,
    );
    if (row) row.checkin_muted = !next;
    const currentMuted = Array.isArray(state.checkinMutedGroups) ? state.checkinMutedGroups : [];
    const filtered = currentMuted.filter(
      (item) => !(String(item.platform_id) === platform && String(item.group_id) === group),
    );
    state.checkinMutedGroups = next
      ? filtered
      : [...filtered, { platform_id: platform, group_id: group, group_name: row?.group_name || null }];
    await loadOverview().catch(() => {});
    renderAll();
    showToast(next ? "已开启本群签到提醒" : "已关闭本群签到提醒");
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

$("notify-refresh")?.addEventListener("click", () => loadNotifications());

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
  if (action === "notify-toggle-global") {
    if (!onSwitch()) return;
    await toggleNotifyGlobal(target);
    return;
  }
  if (action === "notify-toggle-group-checkin") {
    if (!onSwitch()) return;
    await toggleGroupCheckin(target);
    return;
  }
  if (action === "notify-view") {
    notifications.view = target.dataset.view === "people" ? "people" : "groups";
    renderNotifications();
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
    if (editing && editing.qq === target.dataset.qq && editing.platform === target.dataset.platform) {
      notifications.editing = null;
    } else {
      notifications.editing = notifyEditingFor(target);
    }
    renderNotifications();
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

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closePickerMenus();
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
    trigger.innerHTML = `<span>${esc(selected?.textContent || "请选择")}</span><span class="select-chevron" aria-hidden="true"></span>`;
    menu.innerHTML = [...select.options].map((option) => `<button type="button" class="select-option${option.selected ? " is-selected" : ""}" role="option" aria-selected="${option.selected}" data-value="${esc(option.value)}">${esc(option.textContent)}</button>`).join("");
  };
  const setOpen = (open) => {
    if (open) closePickerMenus(menu);
    menu.hidden = !open;
    trigger.setAttribute("aria-expanded", String(open));
    if (open) menu.querySelector(".is-selected")?.focus();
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
    if (!option) return;
    select.value = option.dataset.value;
    dispatchPickerChange(select);
    render();
    setOpen(false);
    trigger.focus();
  });
  menu.addEventListener("keydown", (event) => {
    const options = [...menu.querySelectorAll(".select-option")];
    const index = options.indexOf(document.activeElement);
    if (event.key === "Escape") {
      event.preventDefault();
      setOpen(false);
      trigger.focus();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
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
  const draft = { hour: 0, minute: 0 };
  const updateTrigger = () => {
    trigger.innerHTML = `<span class="picker-trigger-icon" aria-hidden="true">◷</span><span>${input.value ? esc(input.value) : esc(label)}</span><span class="picker-chevron" aria-hidden="true"></span>`;
    trigger.classList.toggle("is-empty", !input.value);
  };
  const render = () => {
    const hourCount = allow24 ? 25 : 24;
    const hours = Array.from({ length: hourCount }, (_, hour) => `<button type="button" class="time-option${draft.hour === hour ? " is-selected" : ""}" data-hour="${hour}">${pad2(hour)}</button>`).join("");
    const minuteOptions = draft.hour === 24 ? [0] : Array.from({ length: 60 }, (_, minute) => minute);
    const minutes = minuteOptions.map((minute) => `<button type="button" class="time-option${draft.minute === minute ? " is-selected" : ""}" data-minute="${minute}">${pad2(minute)}</button>`).join("");
    popover.innerHTML = `<div class="time-picker-title">${esc(label)}</div><div class="time-option-groups"><div><span class="time-option-label">小时</span><div class="time-options hours">${hours}</div></div><div><span class="time-option-label">分钟</span><div class="time-options minutes">${minutes}</div></div></div><div class="picker-actions"><button type="button" class="btn btn-quiet btn-small" data-picker-action="clear">清除</button><span></span><button type="button" class="btn btn-primary btn-small" data-picker-action="done">完成</button></div>`;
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
    if (action === "clear") {
      input.value = "";
      dispatchPickerChange(input);
      updateTrigger();
      close();
      trigger.focus();
    } else if (action === "done") {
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

function setupCustomSettingsControls() {
  enhanceSelect($("card-theme"));
  enhanceSelect($("web-theme"));
  enhanceSelect($("logs-plugin-level"));
  enhanceSelect($("claim-time-source"));
  createTimePicker($("time-input"), "新增提醒时刻");
  createTimePicker($("link-check-input"), "新增巡检时刻");
  createTimePicker($("claim-time-input"), "新增领取时刻");
  for (const [id, label] of [
    ["monthly-summary-time", "月末总结时间"],
    ["month-end-reset-time", "月末失效与解散时间"],
    ["daily-task-time", "每日任务执行时间"],
    ["daily-login-reward-time", "每日登录礼执行时间"],
    ["login-streak-reward-time", "累登礼执行时间"],
    ["daily-spend-reward-time", "每日消费礼执行时间"],
    ["spend-streak-reward-time", "消费累充礼执行时间"],
  ]) createTimePicker($(id), label);
}
function enhanceMemberPrefsPickers(teamId) {
  const startInput = $(`member-win-start-${teamId}`);
  const endInput = $(`member-win-end-${teamId}`);
  if (startInput) createTimePicker(startInput, "开始时刻");
  if (endInput) createTimePicker(endInput, "结束时刻");
}

/* ------------------------------------------------------------------ 定时与设置 */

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
function renderCheckinMutedNote() {
  const note = $("checkin-muted-note");
  if (!note) return;
  const muted = state.checkinMutedGroups || [];
  if (!muted.length) {
    note.hidden = true;
    note.textContent = "";
    return;
  }
  const labels = muted.map((item) => item.group_name || String(item.group_id));
  note.hidden = false;
  note.textContent = `${labels.join("、")} 已关闭签到提醒：这些群不会收到 @ 与状态卡片，自动领取照常。可在「通知」页按群重新开启。`;
}

function renderLinkChecks() {
  $("link-check-list").innerHTML = state.linkChecks.length
    ? state.linkChecks.map((time) => `<li class="time-chip"><span class="num">${esc(time)}</span>
        <button type="button" class="time-remove" data-link-check="${esc(time)}" aria-label="删除 ${esc(time)}">${ICONS.close}</button></li>`).join("")
    : '<li class="list-empty">没有巡检时刻，链接缺失时不会提醒管理员。</li>';
}

function fillSchedule() {
  const settings = state.overview.settings;
  state.times = [...(settings.reminder_times || [])].sort();
  renderTimes();
  state.linkChecks = [...(settings.activity_link_check_times || [])].sort();
  renderLinkChecks();
  // 未点“保存”的提前分钟数不能被其它设置的实时保存回滚。
  const before = $("claim-before-minutes");
  if (before && !before.dataset.dirty) before.value = settings.claim_before_minutes ?? 10;
  syncClaimSaveButton();
  // 领取时刻来源与自定义列表
  const source = settings.claim_time_source === "custom" ? "custom" : "derive";
  $("claim-time-source").value = source;
  $("claim-time-source")._syncPicker?.();
  state.claimTimes = [...(settings.claim_times || [])].sort();
  // 先定来源再渲染，列表才知道该显示推算结果还是独立时刻。
  applyClaimTimeSource(source);
  renderClaimTimes();
  $("monthly-summary-time").value = settings.monthly_summary_time || "12:00";
  $("month-end-reset-time").value = settings.month_end_reset_time || "23:59";
  for (const id of ["daily-task-time", "daily-login-reward-time", "login-streak-reward-time", "daily-spend-reward-time", "spend-streak-reward-time"]) {
    $(id).value = settings[id.replaceAll("-", "_")] || "";
    $(id)._syncPicker?.();
  }
  $("monthly-summary-time")._syncPicker?.();
  $("month-end-reset-time")._syncPicker?.();
  $("link-check-input")._syncPicker?.();
  $("time-input")._syncPicker?.();
  $("claim-time-input")._syncPicker?.();
  updateClaimPreview();
  $("schedule-error").textContent = "";
}

/** 当前生效的领取时刻：custom 用独立列表，derive 由提醒时刻推算。 */
function claimPreviewTimes() {
  if ($("claim-time-source")?.value === "custom") return [...(state.claimTimes || [])].sort();
  const offset = Number($("claim-before-minutes")?.value || 0);
  return state.times.map((time) => {
    const [hour, minute] = time.split(":").map(Number);
    const total = (hour * 60 + minute - offset + 1440) % 1440;
    return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
  });
}

/** 两种来源都渲染到同一块 .claim-times，卡片高度因此不随来源切换变化。 */
function renderClaimTimes() {
  const list = $("claim-time-list");
  if (!list) return;
  const custom = $("claim-time-source")?.value === "custom";
  const times = claimPreviewTimes();
  if (!times.length) {
    list.innerHTML = `<li class="list-empty">${custom ? "没有领取时刻，不会自动领取。" : "提醒时刻为空，不会自动领取。"}</li>`;
    return;
  }
  // 推算结果只读，不能单独删除；独立时刻可以逐个删。
  list.innerHTML = times.map((time) => custom
    ? `<li class="time-chip"><span class="num">${esc(time)}</span>
        <button type="button" class="time-remove" data-claim-time="${esc(time)}" aria-label="删除 ${esc(time)}">${ICONS.close}</button></li>`
    : `<li class="time-chip"><span class="num">${esc(time)}</span></li>`).join("");
}

/** derive 时列出推算结果，custom 时列出手填的独立时刻，两种来源共用同一块区域。 */
function applyClaimTimeSource(source) {
  const custom = source === "custom";
  const beforeRow = $("claim-before-row");
  const customAdd = $("claim-custom-add");
  if (beforeRow) beforeRow.hidden = custom;
  if (customAdd) customAdd.hidden = !custom;
  const note = $("claim-times-note");
  if (note) {
    note.textContent = custom
      ? "留空表示不自动领取；必须晚于 00:10。独立于提醒时刻运行，小队与个人自动领取共用这份列表。"
      : "跟随提醒时刻推算；改上面的分钟数后点「保存」生效。";
  }
}

/** 提前分钟数只有点右侧“保存”才提交，其余定时设置改动即保存。 */
function syncClaimSaveButton() {
  const button = $("claim-before-save");
  const input = $("claim-before-minutes");
  if (!button || !input) return;
  const saved = state.overview?.settings?.claim_before_minutes ?? 10;
  button.disabled = !input.dataset.dirty || Number(input.value) === Number(saved);
}

/** 领取时刻变动后重绘共用的时刻区域，并刷新保存按钮状态。 */
function updateClaimPreview() {
  renderClaimTimes();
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
  "monthly-summary-time": "monthly_summary_time",
  "month-end-reset-time": "month_end_reset_time",
  "daily-task-time": "daily_task_time",
  "daily-login-reward-time": "daily_login_reward_time",
  "login-streak-reward-time": "login_streak_reward_time",
  "daily-spend-reward-time": "daily_spend_reward_time",
  "spend-streak-reward-time": "spend_streak_reward_time",
};

/** 提前分钟数单独保存；其它定时字段改动即保存。 */
async function saveClaimBeforeMinutes() {
  const button = $("claim-before-save");
  const input = $("claim-before-minutes");
  const value = Number(input.value);
  if (!Number.isInteger(value) || value < 0 || value > 720) {
    $("schedule-error").textContent = "提前尝试分钟数必须是 0 到 720 的整数";
    return;
  }
  button.disabled = true;
  $("schedule-error").textContent = "";
  const saved = await patchSchedule("claim_before_minutes", value);
  // 保存失败时保留未保存标记：输入框继续显示待保存的值，保存按钮保持可用。
  if (saved) {
    delete input.dataset.dirty;
    showToast(`提前尝试分钟数已保存为 ${value} 分钟`);
  }
  syncClaimSaveButton();
}

/* ------------------------------------------------------------------ 居中确认弹窗 */

const CLEAR_URL_WARNING = "清空超核活动地址后所有功能不可用，流程编号映射也会清空，需要 BOT 管理页重新设置地址，是否确认？";

let confirmState = null;

/** 页面中心的二次确认弹窗：聚焦确认按钮，Esc/遮罩/取消都还原焦点。 */
function openConfirm({ title, text, confirmText = "确认", onConfirm }) {
  const modal = $("confirm-modal");
  confirmState = { onConfirm, opener: document.activeElement };
  $("confirm-title").textContent = title;
  $("confirm-text").textContent = text;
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
  if (name !== "credentials") closeCredentialForm();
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
    if (target.dataset.claimTime !== undefined) {
      state.claimTimes = state.claimTimes.filter((time) => time !== target.dataset.claimTime);
      renderClaimTimes();
      updateClaimPreview();
      patchSchedule("claim_times", state.claimTimes);
      return;
    }
    state.times = state.times.filter((time) => time !== target.dataset.time);
    renderTimes();
    updateClaimPreview();
    patchSchedule("reminder_times", state.times);
    return;
  }
  const action = target.dataset.action;
  if (action === "toggle-group") {
    const key = target.dataset.groupKey;
    if (!key) return;
    if (state.collapsed.groups.has(key)) {
      state.collapsed.groups.delete(key);
      // 展开群后如果小队全折叠，仍然看不到内容，因此顺带展开第一支。
      const section = groupSections().find((item) => item.key === key);
      const hidden = (section?.teams || []).filter((team) => state.collapsed.teams.has(team.team_id));
      if (section?.teams.length && hidden.length === section.teams.length) {
        state.collapsed.teams.delete(section.teams[0].team_id);
      }
    } else {
      state.collapsed.groups.add(key);
    }
    renderTeams();
    document.querySelector(`[data-action="toggle-group"][data-group-key="${CSS.escape(key)}"]`)?.focus();
  } else if (action === "toggle-team") {
    const key = target.dataset.teamKey;
    if (!key) return;
    if (state.collapsed.teams.has(key)) state.collapsed.teams.delete(key);
    else state.collapsed.teams.add(key);
    renderTeams();
    document.querySelector(`[data-action="toggle-team"][data-team-key="${CSS.escape(key)}"]`)?.focus();
  } else if (action === "expand-all" || action === "collapse-all") {
    setAllCollapsed(action === "collapse-all");
    renderTeams();
    document.querySelector(`[data-action="${action}"]`)?.focus();
  } else if (action === "delete") {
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
  } else if (action === "map") {
    if (state.mapping?.saving) return;
    state.mapping = { team: target.dataset.team, member: target.dataset.member, qq: "", error: "" };
    renderTeams();
    document.querySelector(".mapping-form input")?.focus();
  } else if (action === "cancel-map") {
    if (state.mapping?.saving) return;
    state.mapping = null;
    renderTeams();
  } else if (action === "member-prefs") {
    if (state.memberPrefs?.saving) return;
    const teamId = target.dataset.team;
    const memberKey = target.dataset.member;
    if (state.memberPrefs?.team === teamId && state.memberPrefs?.member === memberKey) {
      state.memberPrefs = null;
      renderTeams();
      return;
    }
    const team = state.overview?.teams?.find((item) => item.team_id === teamId);
    const member = team?.members?.find((item) => String(item.member_id || item.qq || "") === memberKey);
    if (!team || !member) return;
    state.mapping = null;
    state.memberPrefs = {
      team: teamId,
      member: memberKey,
      windows: Array.isArray(member.reminder_windows) ? [...member.reminder_windows] : [],
      workdayDnd: member.workday_dnd === true,
      notifyGroups: Array.isArray(member.notify_groups) ? member.notify_groups.map((pair) => ({...pair})) : [],
      notifyCard: member.notify_card === true,
      startInput: "18:00",
      endInput: "24:00",
      saving: false,
      error: "",
    };
    renderTeams();
    enhanceMemberPrefsPickers(teamId);
  } else if (action === "cancel-member-prefs") {
    if (state.memberPrefs?.saving) return;
    state.memberPrefs = null;
    renderTeams();
  } else if (action === "add-member-window") {
    const editor = state.memberPrefs;
    if (!editor || editor.saving) return;
    const startEl = $(`member-win-start-${editor.team}`);
    const endEl = $(`member-win-end-${editor.team}`);
    const start = (startEl?.value || editor.startInput || "").trim();
    const end = (endEl?.value || editor.endInput || "").trim();
    editor.startInput = start || "18:00";
    editor.endInput = end || "24:00";
    if (!/^\d{2}:\d{2}$/.test(start) || !/^\d{2}:\d{2}$/.test(end)) {
      editor.error = "请选择完整的开始时刻与结束时刻";
      renderTeams();
      enhanceMemberPrefsPickers(editor.team);
      return;
    }
    if (start >= end) {
      editor.error = start > end
        ? `不支持跨午夜时段 ${start}-${end}，请拆成两段（如 ${start}-24:00 与 00:00-${end}）`
        : "时段开始时刻必须早于结束时刻";
      renderTeams();
      enhanceMemberPrefsPickers(editor.team);
      return;
    }
    const win = `${start}-${end}`;
    if (!editor.windows.includes(win)) {
      editor.windows = [...editor.windows, win].sort();
    }
    editor.error = "";
    renderTeams();
    enhanceMemberPrefsPickers(editor.team);
  } else if (action === "remove-member-window") {
    const editor = state.memberPrefs;
    if (!editor || editor.saving) return;
    const win = target.dataset.window;
    editor.windows = editor.windows.filter((item) => item !== win);
    editor.error = "";
    renderTeams();
    enhanceMemberPrefsPickers(editor.team);
  } else if (action === "clear-member-windows") {
    const editor = state.memberPrefs;
    if (!editor || editor.saving) return;
    editor.windows = [];
    editor.error = "";
    renderTeams();
    enhanceMemberPrefsPickers(editor.team);
  } else if (action === "toggle-member-dnd") {
    const fromKeyboard = event.detail === 0;
    if (!fromKeyboard && !event.target.closest(".switch-track")) return;
    const editor = state.memberPrefs;
    if (!editor || editor.saving) return;
    const form = target.closest(".member-prefs-form");
    const rawInput = form?.querySelector('input[name="raw_windows"]');
    if (rawInput) {
      editor.windows = rawInput.value.split(",").map((s) => s.trim()).filter(Boolean);
    }
    editor.workdayDnd = !editor.workdayDnd;
    renderTeams();
    enhanceMemberPrefsPickers(editor.team);
  } else if (action === "add-notify-group") {
    const editor = state.memberPrefs;
    if (!editor || editor.saving) return;
    const form = target.closest(".member-prefs-form");
    const select = form?.querySelector('select[name="notify_group"]');
    const value = String(select?.value || "");
    if (!value.includes(":")) return;
    const [platformId, groupId] = value.split(":");
    editor.notifyGroups = Array.isArray(editor.notifyGroups) ? editor.notifyGroups : [];
    if (!editor.notifyGroups.some((pair) => String(pair.platform_id) === platformId && String(pair.group_id) === groupId)) {
      editor.notifyGroups = [...editor.notifyGroups, {platform_id: platformId, group_id: groupId}];
    }
    editor.error = "";
    renderTeams();
    enhanceMemberPrefsPickers(editor.team);
  } else if (action === "remove-notify-group") {
    const editor = state.memberPrefs;
    if (!editor || editor.saving) return;
    const pair = String(target.dataset.pair || "");
    editor.notifyGroups = (Array.isArray(editor.notifyGroups) ? editor.notifyGroups : [])
      .filter((item) => `${item.platform_id}:${item.group_id}` !== pair);
    editor.error = "";
    renderTeams();
    enhanceMemberPrefsPickers(editor.team);
  } else if (action === "toggle-notify-card") {
    const fromKeyboard = event.detail === 0;
    if (!fromKeyboard && !event.target.closest(".switch-track")) return;
    const editor = state.memberPrefs;
    if (!editor || editor.saving) return;
    editor.notifyCard = !editor.notifyCard;
    renderTeams();
    enhanceMemberPrefsPickers(editor.team);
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
    const team = state.overview?.teams?.find((item) => item.team_id === id);
    const member = team?.members?.find((item) => item.member_id === memberId);
    if (!id || !memberId || !task || !member || state.claiming.has(id) || team?.claiming) return;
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
    const team = state.overview?.teams?.find((item) => item.team_id === id);
    const member = team?.members?.find((item) => item.member_id === memberId);
    if (!id || !memberId || !member || state.claiming.has(id) || team?.claiming) return;
    const tasks = claimSelection(member, team);
    if (!tasks.length) return;
    const key = `${id}:${memberId}`;
    state.claiming.set(id, memberId);
    // 保持菜单展开：逐项状态就显示在任务列表右侧，关掉就看不到了。
    state.claimOpen = key;
    state.claimProgress.set(key, { current: tasks[0], done: new Map(), finished: false });
    renderTeams();
    alignOpenClaimMenu();
    const stopPolling = pollClaimProgress(id, memberId, key);
    try {
      const res = await bridge.apiPost(`panel/teams/${encodeURIComponent(id)}/claim`, { member_id: memberId, tasks });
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
      const failed = !rows.length || rows.some((row) => ["failed", "invalid_credential", "no_credential", "no_role"].includes(row.status));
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

$("claim-time-source").addEventListener("change", async (event) => {
  const source = event.target.value;
  applyClaimTimeSource(source);
  updateClaimPreview();
  // 首次切到 custom 时一并带出当前推算时刻作为初始列表，单次请求原子保存。
  if (source === "custom" && !(state.overview.settings.claim_times || []).length) {
    const seed = state.times.map((time) => {
      const offset = Number($("claim-before-minutes")?.value || 0);
      const [hour, minute] = time.split(":").map(Number);
      const total = (hour * 60 + minute - offset + 1440) % 1440;
      return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
    });
    const unique = [...new Set(seed)].filter((time) => time > "00:10").sort();
    if (unique.length) {
      state.claimTimes = unique;
      renderClaimTimes();
      await patchSettings(
        { claim_time_source: source, claim_times: unique },
        { toast: "定时已更新，后台任务已重新安排" },
      );
      return;
    }
  }
  await patchSchedule("claim_time_source", source);
});

$("claim-time-add").addEventListener("click", () => {
  const value = $("claim-time-input").value;
  if (!/^\d{2}:\d{2}$/.test(value)) {
    $("schedule-error").textContent = "请输入完整的时刻，例如 09:50";
    return;
  }
  if (value <= "00:10") {
    $("schedule-error").textContent = "领取时刻必须晚于 00:10";
    return;
  }
  if (state.claimTimes.includes(value)) {
    $("schedule-error").textContent = "这个领取时刻已经存在";
    return;
  }
  state.claimTimes = [...state.claimTimes, value].sort();
  $("claim-time-input").value = "";
  $("schedule-error").textContent = "";
  renderClaimTimes();
  updateClaimPreview();
  patchSchedule("claim_times", state.claimTimes);
});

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

$("claim-before-minutes").addEventListener("input", (event) => {
  event.target.dataset.dirty = "true";
  updateClaimPreview();
  syncClaimSaveButton();
});
$("claim-before-save").addEventListener("click", saveClaimBeforeMinutes);
// 定时页改为实时保存：时间选择器改完即提交，提交事件只做阻止默认，避免回车刷新页面。
$("schedule-form").addEventListener("change", (event) => {
  const key = SCHEDULE_TIME_FIELDS[event.target.id];
  if (!key) return;
  patchSchedule(key, event.target.value);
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
    patchSettings({ [key]: next }, { toast: next ? "已开启扫码登录" : "已关闭扫码登录" });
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
  const form = event.target.closest(".member-prefs-form");
  if (!form) return;
  event.preventDefault();
  const editor = state.memberPrefs;
  if (!editor || editor.saving) return;
  const rawText = String(new FormData(form).get("raw_windows") ?? "").trim();
  editor.windows = rawText ? rawText.split(",").map((s) => s.trim()).filter(Boolean) : [];
  editor.error = "";
  editor.saving = true;
  renderTeams();
  enhanceMemberPrefsPickers(editor.team);
  const team = state.overview?.teams?.find((item) => item.team_id === editor.team);
  const member = team?.members?.find((item) => String(item.member_id || item.qq || "") === editor.member);
  try {
    await bridge.apiPost(`panel/teams/${encodeURIComponent(editor.team)}/member-settings`, {
      member_id: member?.member_id ? String(member.member_id) : "",
      qq: member?.qq ? String(member.qq) : "",
      reminder_windows: rawText,
      workday_dnd: Boolean(editor.workdayDnd),
      notify_groups: Array.isArray(editor.notifyGroups) ? editor.notifyGroups : [],
      notify_card: Boolean(editor.notifyCard),
    });
    state.memberPrefs = null;
    await loadOverview();
    if (credentials.rows !== null) await loadCredentials().catch(() => {});
    renderAll();
    showToast("队员个人提醒设置已保存");
  } catch (error) {
    editor.saving = false;
    editor.error = error.message || "保存失败，请检查时段格式";
    renderTeams();
    enhanceMemberPrefsPickers(editor.team);
  }
});

document.addEventListener("submit", async (event) => {
  const form = event.target.closest(".credential-prefs-form");
  if (!form) return;
  event.preventDefault();
  const editor = credentials.editing;
  if (!editor || editor.saving) return;
  const rawText = String(new FormData(form).get("raw_windows") ?? "").trim();
  editor.rawWindows = rawText;
  editor.error = "";
  editor.saving = true;
  renderCredentials();
  try {
    const res = await bridge.apiPost("panel/user-settings", {
      platform_id: editor.platform,
      qq: editor.qq,
      reminder_windows: rawText,
      workday_dnd: Boolean(editor.workdayDnd),
      failure_notify: Boolean(editor.failureNotify),
    });
    const row = (credentials.rows || []).find((item) => String(item.owner_qq) === editor.owner);
    if (row && res) {
      row.reminder_windows = Array.isArray(res.reminder_windows) ? res.reminder_windows : [];
      row.workday_dnd = Boolean(res.workday_dnd);
      row.failure_notify = Boolean(res.failure_notify);
    }
    credentials.editing = null;
    await loadOverview();
    renderAll();
    renderCredentials();
    showToast("个人提醒设置已保存");
  } catch (error) {
    editor.saving = false;
    editor.error = error.message || "保存失败，请检查时段格式";
    renderCredentials();
  }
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
