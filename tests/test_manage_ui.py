"""Exercise shipped renderer functions with fictional data, without a browser."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_claim_time_source_switching_and_flow_map_partial_rendering():
    """用 Node vm 执行 app.js：校验领取时刻来源切换、推算与独立列表渲染，以及流程编号部分缺失时的占位符。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const schedPart = full.split("/* ------------------------------------------------------------------ 定时与设置 */")[1].split("/* ------------------------------------------------------------------ 居中确认弹窗 */")[0];
const elements = {};
const getEl = (id) => {
  if (!elements[id]) {
    elements[id] = {
      id,
      value: "",
      innerHTML: "",
      textContent: "",
      hidden: false,
      disabled: false,
      dataset: {},
      attributes: {},
      setAttribute(k, v) { this.attributes[k] = String(v); },
      getAttribute(k) { return this.attributes[k] ?? null; },
    };
  }
  return elements[id];
};
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: getEl,
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + schedPart, context);
vm.runInContext(`
state.overview = {
  settings: {
    reminder_times: ["10:00", "21:00"],
    claim_before_minutes: 10,
    claim_time_source: "derive",
    claim_times: [],
    monthly_summary_time: "12:00",
    month_end_reset_time: "23:59",
    activity_link_check_times: ["12:00", "18:00"],
    activity_url: "https://act.supercore.qq.com/supercore/act/a/index.html",
    act_id: 31015,
    activity_flow_map: {quota: 521971, team_info: 522109, daily_checkin: 522114},
    card_theme: "light",
    web_theme: "auto",
    private_login_enabled: true,
    group_login_enabled: true,
    auto_team_rewards: true,
  },
};
state.times = ["10:00", "21:00"];
fillSchedule();
this.deriveHTML = $("claim-time-list").innerHTML;
this.deriveBeforeHidden = $("claim-before-row").hidden;
this.deriveCustomHidden = $("claim-custom-add").hidden;

// 切到 custom：展示独立列表，支持删除按钮，隐藏提前分钟数行
$("claim-time-source").value = "custom";
state.claimTimes = ["09:50", "19:30"];
applyClaimTimeSource("custom");
renderClaimTimes();
this.customHTML = $("claim-time-list").innerHTML;
this.customBeforeHidden = $("claim-before-row").hidden;
this.customAddHidden = $("claim-custom-add").hidden;

// fillSettings：渲染 auto-team-rewards 开关状态与部分缺失流程编号的 — 占位符（S3）
fillSettings();
this.autoRewardsChecked = $("auto-team-rewards").getAttribute("aria-checked");
this.flowHTML = $("flow-map-list").innerHTML;
`, context);

assert(context.deriveHTML.includes("09:50") && context.deriveHTML.includes("20:50"));
assert(!context.deriveHTML.includes("data-claim-time"));
assert.equal(context.deriveBeforeHidden, false);
assert.equal(context.deriveCustomHidden, true);

assert(context.customHTML.includes('data-claim-time="09:50"'));
assert(context.customHTML.includes('data-claim-time="19:30"'));
assert.equal(context.customBeforeHidden, true);
assert.equal(context.customAddHidden, false);

assert.equal(context.autoRewardsChecked, "true");
// 已解析到的项显示编号，未解析到的可选流程（如成行礼）显示 — 并带 is-cleared（S3）
assert(context.flowHTML.includes("<code>522114</code>"));
assert(context.flowHTML.includes("flow-map-item is-cleared\"><span>成行礼</span><code>—</code>"));
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_credentials_page_renders_personal_mode_failure_notify_and_consent_scope():
    """验证凭证页标出按个人领取的所有者和今日领取状态。

    失败提醒与提醒时段已统一到「通知」页签，凭证页只保留凭证本身的信息。
    """
    root = Path(__file__).resolve().parents[1]
    app = root / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const credPart = full.split("/* ------------------------------------------------------------------ 凭证 */")[1].split("async function loadCredentials(")[0];
const elements = {
  "credentials-list": {innerHTML: "", setAttribute() {}},
};
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: (id) => elements[id] || {value: "", checked: false, disabled: false, hidden: false, textContent: "", setAttribute() {}},
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + credPart, context);
vm.runInContext(`
credentials.consent = "说明";
credentials.rows = [
  {
    owner_qq: "1001",
    initiator_qq: "1001",
    team_id: "990039",
    team_name: "正规小队",
    nickname: "小队成员甲",
    avatar: "",
    initiator_label: "小队成员甲",
    initiator_avatar: "",
    claim_mode: "team",
    failure_notify: false,
    today_claim: {status: "claimed", at: "2026-11-06T09:50:01+08:00"},
    verified: true,
    last_used_at: "2026-11-06T09:50:01+08:00",
    invalid: false,
  },
  {
    owner_qq: "1002",
    initiator_qq: "1002",
    team_id: "888001",
    team_name: "个人小队",
    nickname: "个人玩家乙",
    avatar: "",
    initiator_label: "个人玩家乙",
    initiator_avatar: "",
    claim_mode: "personal",
    delivery_group_id: "990100001",
    delivery_group_name: "虚构示例群一",
    failure_notify: true,
    today_claim: {status: "not_logged_in", at: "2026-11-06T09:50:02+08:00"},
    verified: true,
    last_used_at: "2026-11-06T09:50:02+08:00",
    invalid: false,
  },
];
renderCredentials();
this.credHTML = $("credentials-list").innerHTML;
`, context);
const html = context.credHTML;
assert(html.includes('data-owner-row="1001" data-claim-mode="team"'));
assert(html.includes("按小队领取"));
assert(html.includes('data-owner-row="1002" data-claim-mode="personal"'));
assert(html.includes("按个人领取"));
assert(html.includes("投递群：虚构示例群一"));
assert(html.includes("尚未登录游戏"));
// 失败提醒列与提醒时段编辑行已移出凭证页，统一在「通知」页签维护。
assert(!html.includes("随小队提醒"));
assert(!html.includes("失败提醒"));
assert(!html.includes("credential-prefs"));
assert(!html.includes('data-credential-action="toggle-failure-notify"'));
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_member_card_has_no_personal_reminder_editor():
    """队员卡片不再带「提醒时段」入口：个人提醒设置只在「通知」页签维护。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const source = fs.readFileSync(process.argv[1], "utf8").split("/* ------------------------------------------------------------------ 绑定 */")[0];
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {documentElement: {dataset: {scheme: "light"}}, addEventListener() {}},
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(source, context);
vm.runInContext(`
state.overview = {activity: {active: true, days_left: 20}, schedule: {}, bindings: [{platform_id: "aiocqhttp", group_id: "123456"}]};
const member = {
  member_id: "11",
  number: 1,
  qq: "1001",
  label: "青岚",
  group_label: "群中青岚",
  mapped: true,
  reminder_enabled: true,
  checkin_status: "pending",
  source: "server",
  source_label: "官方记录",
  reminder_windows: ["12:00-13:00", "19:00-24:00"],
  workday_dnd: true,
};
const team = {
  team_id: "t1",
  group_id: "123456",
  server_team_id: "7001",
  members: [member],
  points: 10,
  bound: true,
  done_today: 0,
  member_count: 1,
};
this.rowHTML = memberRow(member, team);
this.teamHTML = renderTeam(team);
this.manualHTML = memberRow({...member, qq: "1002"}, {...team, server_team_id: null, members: [member]});
`, context);
assert(!context.rowHTML.includes('data-action="member-prefs"'));
assert(!context.rowHTML.includes("提醒时段"));
assert(!context.teamHTML.includes('class="member-prefs-form"'));
assert(!context.teamHTML.includes('data-action="toggle-member-dnd"'));
assert(!context.manualHTML.includes('data-action="member-prefs"'));
// 卡片仍保留对应与签到操作，只是不再承担个人提醒设置。
assert(context.rowHTML.includes('data-action="map"'));
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
def test_server_member_and_mapping_rendering():
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const source = fs.readFileSync(process.argv[1], "utf8").split("/* ------------------------------------------------------------------ 绑定 */")[0];
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {documentElement: {dataset: {scheme: "light"}}, addEventListener() {}},
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(source, context);
vm.runInContext(`
state.overview = {activity: {active: true, days_left: 22}, schedule: {}};
const member = {member_id: "fictional-captain", number: 1, qq: "1002", label: "青岚", group_label: "群中小岚", group_avatar: "https://example.invalid/group.jpg", activity_avatar: "https://example.invalid/activity.jpg", leader: true, points: 31, verified_checkin_days: 27, mapped: true, reminder_enabled: true, checkin_status: "done", source: "server", source_label: "官方记录", mapping_source: "auto", gift_status: "claimed", reward_claims: {"10": "claimed"}};
const team = {team_id: "local-sample", server_team_id: "server-sample", members: [member], points: 51, next_tier: 100, bound: true, enabled: true, done_today: 1, member_count: 1};
this.memberHTML = memberRow(member, team);
this.deltaHTML = memberRow({...member, source: "delta", source_label: "积分推算", checkin_status: "pending", has_credential: false, has_usable_credential: false}, team);
this.selfHTML = memberRow({...member, source: "self", source_label: "", has_credential: false, has_usable_credential: false}, team);
this.adminHTML = memberRow({...member, source: "admin", source_label: "", has_credential: false, has_usable_credential: false}, team);
this.caption = progressCaption(team);
const pendingMember = {...member, member_id: "fictional-pending", number: 2, qq: "1003", label: "晚星", group_label: "群中晚星", leader: false, points: 20, gift_status: "pending", reward_claims: {"10": "unclaimed", "50": "unclaimed", "100": "unclaimed"}};
const unmapped = {...member, member_id: "fictional-other", number: 3, label: "浮光", qq: null, leader: false, points: 0, verified_checkin_days: 0, mapped: false, reminder_enabled: false, has_credential: false, has_usable_credential: false, checkin_status: "unknown", mapping_source: null, gift_status: "unknown", reward_claims: {}};
this.unmappedHTML = memberRow(unmapped, team);
this.giftHTML = renderGifts({...team, members: [member, pendingMember, unmapped], gifts: [
  {name: "超元气甜品", quantity: 2, image: "data:image/jpeg;base64,YQ=="},
  {name: "绑定蔷薇宝石", quantity: 66, image: "data:image/jpeg;base64,Yw=="},
  {name: "家园币袋子", quantity: 10, image: "data:image/jpeg;base64,ZA=="},
]});
this.fallbackHTML = memberRow({...member, group_label: ""}, team);
this.manualHTML = memberRow({...member, done: true}, {...team, server_team_id: null});
this.missingDaysHTML = memberRow({...member, verified_checkin_days: undefined}, team);
this.optedOutHTML = memberRow({...member, reminder_enabled: false}, team);
this.pendingHTML = memberRow({...member, checkin_status: "pending"}, team);
this.unknownHTML = memberRow({...member, done: false, checkin_status: "unknown", source: "", source_label: "查询失败"}, team);
this.unknownChip = statusChip({...team, members: [{...member, checkin_status: "unknown"}]});
this.pendingChip = statusChip({...team, members: [{...member, checkin_status: "pending"}]});
this.teamHTML = renderTeam(team);
state.mapping = {team: team.team_id, member: "fictional-other", qq: "", error: "只能对应本群成员"};
this.mappingHTML = renderTeam({...team, members: [member, unmapped]});
this.sourceNote = syncNote({...team, synced: {points: 51, at: "2026-11-08T09:00:00+08:00"}, baseline_early: true});
this.rewardHTML = renderTiles({...team, members: [member, pendingMember, unmapped], rewards: [
  {value: 10, name: "超元气甜品", quantity: 2, image: "data:image/jpeg;base64,YQ==", state: "reached", fill: 1, note: "已达成"},
  {value: 50, name: "染色材料盒", quantity: 2, image: "data:image/jpeg;base64,Yg==", state: "reached", fill: 1, note: "已达成"},
  {value: 100, name: "绑定蔷薇宝石", quantity: 150, image: "data:image/jpeg;base64,Yw==", state: "current", fill: 0.02, note: "51/100"},
  {value: 200, name: "绑定蔷薇宝石", quantity: 200, image: "data:image/jpeg;base64,Yw==", state: "locked", fill: 0, note: "差 149"},
  {value: 300, name: "绑定蔷薇宝石", quantity: 250, image: "data:image/jpeg;base64,Yw==", state: "locked", fill: 0, note: "差 249"},
]});
this.rejectedRewardHTML = renderTiles({...team, rewards: [{image: "data:image/svg+xml;base64,YQ=="}]});
state.claiming.set(team.team_id, member.member_id);
this.claimingSelfHTML = memberRow(member, team);
this.claimingPeerHTML = memberRow(pendingMember, team);
state.claiming.clear();
`, context);
const visible = (html) => html.replace(/<[^>]*>/g, "");
for (const value of ["captain-crown", "群中小岚", "31"]) assert(context.memberHTML.includes(value), value);
assert(visible(context.memberHTML).includes("1. 群中小岚"));
assert(visible(context.memberHTML).includes("青岚"));
assert(visible(context.memberHTML).includes("本月已核实 27 天"));
assert(visible(context.unmappedHTML).includes("本月已核实 0 天"));
assert(visible(context.missingDaysHTML).includes("本月已核实 — 天"));
assert(!visible(context.manualHTML).includes("本月已核实"));
assert(context.memberHTML.includes('class="member-daily is-done"') && visible(context.memberHTML).includes("已签 · 官方记录"));
assert(!visible(context.memberHTML).includes("本人资格"));
assert(visible(context.deltaHTML).includes("未签 · 积分推算"));
assert(visible(context.selfHTML).includes("已签 · 本人确认"));
assert(visible(context.adminHTML).includes("已签 · 管理员确认"));
assert(!context.memberHTML.includes('data-action="member-checkin"'));
assert(!context.unmappedHTML.includes('data-action="member-checkin"'));
assert(context.deltaHTML.includes('data-action="member-checkin"') && context.deltaHTML.includes('data-done="true"') && visible(context.deltaHTML).includes("今日已签"));
assert(context.selfHTML.includes('data-action="member-checkin"') && context.selfHTML.includes('data-done="false"') && visible(context.selfHTML).includes("撤销"));
assert(context.adminHTML.includes('data-action="member-checkin"') && context.adminHTML.includes('data-done="false"') && visible(context.adminHTML).includes("撤销"));
assert(context.memberHTML.includes('data-action="toggle-claim-menu"') && visible(context.memberHTML).includes("签到"));
assert(!context.deltaHTML.includes('data-action="toggle-claim-menu"'));
assert(!context.unmappedHTML.includes('data-action="toggle-claim-menu"'));
assert(context.claimingSelfHTML.includes('disabled aria-busy="true"') && visible(context.claimingSelfHTML).includes("执行中…"));
assert(context.claimingPeerHTML.includes('disabled aria-busy="true"') && !visible(context.claimingPeerHTML).includes("执行中…"));
assert(context.pendingHTML.includes('class="member-daily is-pending"'));
assert(context.unknownHTML.includes('class="member-daily is-unknown"') && visible(context.unknownHTML).includes("未知 · 查询失败"));
assert(context.optedOutHTML.includes('class="member-daily is-done"'));
assert(context.unknownChip.includes("chip-muted") && !context.unknownChip.includes("chip-ok"));
assert(context.pendingChip.includes("chip-warn"));
assert(context.teamHTML.indexOf('class="roster-block"') < context.teamHTML.indexOf('class="progress-block"'));
assert(context.teamHTML.indexOf('class="progress-block"') < context.teamHTML.indexOf('class="reward-block"'));
assert(context.teamHTML.includes('data-action="sync"') && context.teamHTML.includes('data-action="delete"'));
assert(context.teamHTML.includes('data-action="set-goal"') && visible(context.teamHTML).includes("奖励目标 100 分"));
assert(visible(context.teamHTML).includes("小队积分档位奖励") && !visible(context.teamHTML).includes("个人领取情况"));
assert(context.memberHTML.indexOf('src="https://example.invalid/group.jpg"') < context.memberHTML.indexOf('src="https://example.invalid/activity.jpg"'));
assert(context.memberHTML.includes('data-action="map"'));
assert(!visible(context.memberHTML).includes("1002"));
assert(!visible(context.memberHTML).includes("QQ"));
assert(visible(context.unmappedHTML).includes("3. 浮光"));
assert(!visible(context.unmappedHTML).includes("群中小岚"));
assert(context.unmappedHTML.includes("未对应"));
assert(context.unmappedHTML.includes("不提醒"));
assert(!context.teamHTML.includes('class="claim-table"'));
assert(visible(context.giftHTML).includes("小队成行礼") && visible(context.giftHTML).includes("家园币袋子") && visible(context.giftHTML).includes("× 66"));
assert.equal((context.giftHTML.match(/title="群中小岚 已领取"/g) || []).length, 1);
assert.equal((context.giftHTML.match(/title="群中晚星 可领未领"/g) || []).length, 1);
assert(context.giftHTML.indexOf('title="群中小岚 已领取"') < context.giftHTML.indexOf('title="群中晚星 可领未领"'));
assert(!context.giftHTML.includes("浮光"));
assert(!context.unmappedHTML.includes('src="https://example.invalid/group.jpg"'));
assert(visible(context.fallbackHTML).includes("1. 群成员"));
assert(visible(context.manualHTML).includes("青岚"));
assert(context.unmappedHTML.includes('data-member="fictional-other"'));
assert(context.mappingHTML.includes('name="qq"') && !context.mappingHTML.includes("<select"));
assert(visible(context.mappingHTML).includes("浮光") && visible(context.mappingHTML).includes("只能对应本群成员"));
assert(!context.teamHTML.includes('data-action="edit-link"'));
assert(!context.teamHTML.includes("team-link"));
assert(context.sourceNote.includes("09:00") && context.sourceNote.includes("基准可能偏早"));
assert.equal((context.rewardHTML.match(/class="milestone is-/g) || []).length, 5);
assert.equal((context.rewardHTML.match(/class="reward-art"/g) || []).length, 5);
assert.equal((context.rewardHTML.match(/title="群中小岚 已领取"/g) || []).length, 1);
assert.equal((context.rewardHTML.match(/title="群中晚星 可领未领"/g) || []).length, 2);
assert(!context.rewardHTML.includes("浮光"));
assert.equal((context.rewardHTML.match(/src="data:image\/jpeg;base64,Yw=="/g) || []).length, 3);
for (const name of ["超元气甜品", "染色材料盒", "绑定蔷薇宝石"]) assert(visible(context.rewardHTML).includes(name));
const levels = Array.from(context.rewardHTML.matchAll(/<li class="milestone is-([^"]+)"[^>]*>([\s\S]*?)<\/li>/g));
assert.deepEqual(levels.map((match) => match[1]), ["reached", "reached", "current", "locked", "locked"]);
for (const [index, threshold, quantity, note] of [[0, 10, 2, "已达成"], [1, 50, 2, "已达成"], [2, 100, 150, "51/100"], [3, 200, 200, "差 149"], [4, 300, 250, "差 249"]]) {
  const text = visible(levels[index][2]);
  assert(text.includes(threshold + " 分"));
  assert(text.includes("× " + quantity));
  assert(text.includes(note));
}
assert(!context.rejectedRewardHTML.includes("<img"));
const namedHead = vm.runInContext('groupHeading("bot-main", "100001", "示例群聊", "")', context);
const bareHead = vm.runInContext('groupHeading("bot-main", "100001", "", "")', context);
assert(visible(namedHead).includes("示例群聊") && !visible(namedHead).includes("群 100001"));
assert.equal((visible(namedHead).match(/100001/g) || []).length, 1);
assert(!visible(bareHead).includes("群 100001"));
assert.equal((visible(bareHead).match(/100001/g) || []).length, 1);
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_claim_task_picker_defaults_orders_keyboard_and_posts_selected_tasks():
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const listeners = full.slice(
  full.indexOf('document.addEventListener("keydown"'),
  full.indexOf("function enhanceSelect"),
) + "\n" + full.slice(
  full.indexOf('document.addEventListener("click", async'),
  full.indexOf('$("group-list").addEventListener'),
);

const handlers = {};
const toastEl = {textContent: "", dataset: {}, hidden: true};
let focused = null;
let currentNodes = [];

function makeNode(attrs) {
  const node = {
    ...attrs,
    disabled: Boolean(attrs.disabled),
    style: {},
    classList: {contains: () => false},
    focus() { focused = this; },
    closest(sel) {
      if (sel === ".claim-trigger" && this.kind === "trigger") return this;
      if (sel === ".claim-menu" && (this.kind === "option" || this.kind === "submit")) return menuNode;
      if (sel.includes("[data-action]")) return this.dataset?.action ? this : null;
      return null;
    },
  };
  return node;
}

let menuNode = null;
function rebuildDOMFromHTML(html) {
  currentNodes = [];
  menuNode = null;
  for (const tag of html.match(/<button\b[^>]*>/g) || []) {
    const get = (name) => (tag.match(new RegExp(`${name}="([^"]*)"`)) || [])[1] || "";
    const action = get("data-action");
    const dataset = {
      action,
      team: get("data-team"),
      member: get("data-member"),
      task: get("data-task"),
    };
    const disabled = /\bdisabled\b/.test(tag);
    const kind = action === "toggle-claim-menu" ? "trigger" : action === "toggle-claim-task" ? "option" : action === "member-claim" ? "submit" : "other";
    currentNodes.push(makeNode({kind, dataset, disabled, raw: tag}));
  }
  if (html.includes('class="claim-menu"')) {
    menuNode = {
      style: {},
      querySelectorAll(sel) {
        if (sel.includes(".claim-option")) return currentNodes.filter((n) => n.kind === "option" && !n.disabled);
        return [];
      },
    };
  }
}

const posted = [];
let pendingResolve = null;
const context = vm.createContext({
  window: {
    AstrBotPluginPage: {
      apiPost(path, body) {
        posted.push({path, body});
        return new Promise((resolve) => { pendingResolve = resolve; });
      },
    },
    matchMedia: () => ({matches: false}),
  },
  document: {
    documentElement: {dataset: {scheme: "light"}},
    get activeElement() { return focused; },
    addEventListener(type, fn) { (handlers[type] ||= []).push(fn); },
    getElementById(id) { return id === "toast" ? toastEl : {innerHTML: "", hidden: false, dataset: {}}; },
    querySelector(sel) {
      if (sel.startsWith(".claim-picker.is-open .claim-option")) {
        return currentNodes.find((n) => n.kind === "option" && !n.disabled) || null;
      }
      const team = (sel.match(/data-team="([^"]+)"/) || [])[1];
      const member = (sel.match(/data-member="([^"]+)"/) || [])[1];
      const task = (sel.match(/data-task="([^"]+)"/) || [])[1];
      if (sel.startsWith(".claim-trigger")) {
        return currentNodes.find((n) => n.kind === "trigger" && n.dataset.team === team && n.dataset.member === member) || null;
      }
      if (sel.startsWith(".claim-option")) {
        return currentNodes.find((n) => n.kind === "option" && n.dataset.team === team && n.dataset.member === member && n.dataset.task === task) || null;
      }
      return null;
    },
    querySelectorAll(sel) {
      if (sel.includes(".claim-option")) return currentNodes.filter((n) => n.kind === "option" && !n.disabled);
      return [];
    },
  },
  setTimeout: () => 1,
  clearTimeout() {},
  Intl, Date, Set, Map, URL, console,
});

vm.runInContext(prefix, context);
vm.runInContext(`
function closePickerMenus() {}
async function loadOverview() {}
function renderAll() { renderTeams(); }
let renderedHTML = "";
function renderTeams() {
  renderedHTML = (state.overview?.teams || []).map((t) => renderTeam(t)).join("");
  __syncDOM(renderedHTML);
}
`, context);
context.__syncDOM = rebuildDOMFromHTML;
vm.runInContext(listeners, context);

const visible = (html) => html.replace(/<[^>]*>/g, "");
for (const scheme of ["light", "dark"]) {
  context.document.documentElement.dataset.scheme = scheme;
  vm.runInContext(`
  state.overview = {
    now: "2026-11-05T20:00:00+08:00",
    activity: {active: true, days_left: 22},
    schedule: {},
    claim_tasks: [
      {id: "daily_checkin", label: "每日签到", note: "默认", default: true},
      {id: "paid_checkin", label: "消费签到", note: "当天消费满 10 元才可领", default: false},
      {id: "daily_login_reward", label: "每日登录礼", note: "超核专属", default: false},
    ],
    teams: [{
      team_id: "t-1",
      name: "示例小队",
      day_index: 5,
      server_team_id: "s-1",
      points: 5,
      bound: true,
      done_today: 0,
      member_count: 2,
      members: [
        {member_id: "m-1", number: 1, qq: "1002", label: "青岚", leader: true, points: 3, mapped: true, reminder_enabled: true, checkin_status: "pending", source: "server", source_label: "官方记录", has_usable_credential: true},
        {member_id: "m-2", number: 2, qq: "1003", label: "晚星", leader: false, points: 2, mapped: true, reminder_enabled: true, checkin_status: "done", source: "server", source_label: "官方记录", has_usable_credential: true},
      ],
    }],
  };
  state.claimTasks.clear();
  state.claimOpen = "t-1:m-2";
  renderTeams();
  this.defaultSelection = claimSelection(state.overview.teams[0].members[1], state.overview.teams[0]);
  this.openHTML = claimTaskPicker(state.overview.teams[0].members[1], state.overview.teams[0]);
  `, context);
  assert.deepEqual(Array.from(context.defaultSelection), ["daily_checkin"]);
  assert(context.openHTML.includes('role="listbox"') && context.openHTML.includes('aria-multiselectable="true"'));
  assert(context.openHTML.includes('<ul class="claim-options" role="presentation">'));
  assert(context.openHTML.includes('<li role="presentation"><button'));
  assert.equal((context.openHTML.match(/aria-selected="true"/g) || []).length, 1);
}

// Keyboard navigation: ArrowDown, End, Home, ArrowUp, then Escape focuses NEW m-2 trigger node.
const opts = () => currentNodes.filter((n) => n.kind === "option");
opts()[0].focus();
for (const fn of handlers.keydown) fn({key: "ArrowDown", target: focused, preventDefault() {}});
assert.equal(focused.dataset.task, "paid_checkin");
for (const fn of handlers.keydown) fn({key: "End", target: focused, preventDefault() {}});
assert.equal(focused.dataset.task, "daily_login_reward");
for (const fn of handlers.keydown) fn({key: "Home", target: focused, preventDefault() {}});
assert.equal(focused.dataset.task, "daily_checkin");
for (const fn of handlers.keydown) fn({key: "ArrowUp", target: focused, preventDefault() {}});
assert.equal(focused.dataset.task, "daily_login_reward");

const staleTrigger = currentNodes.find((n) => n.kind === "trigger" && n.dataset.member === "m-2");
for (const fn of handlers.keydown) fn({key: "Escape", target: focused, preventDefault() {}});
const freshTrigger = currentNodes.find((n) => n.kind === "trigger" && n.dataset.member === "m-2");
assert.notEqual(freshTrigger, staleTrigger);
assert.equal(focused, freshTrigger);
assert.equal(focused.dataset.member, "m-2");

(async () => {
  // Re-open m-2 via click, toggle daily_login_reward (appended as #2), then uncheck/recheck daily_checkin.
  for (const fn of handlers.click) await fn({target: freshTrigger});
  const loginOpt = () => currentNodes.find((n) => n.kind === "option" && n.dataset.task === "daily_login_reward");
  for (const fn of handlers.click) await fn({target: loginOpt()});
  const orderedHTML = vm.runInContext('claimTaskPicker(state.overview.teams[0].members[1], state.overview.teams[0])', context);
  assert(visible(orderedHTML).includes("每日签到 → 每日登录礼"));

  // Submit: while in-flight the menu stays open so the per-task status is visible.
  const submitBtn = currentNodes.find((n) => n.kind === "submit");
  const claimPromise = Promise.all(handlers.click.map((fn) => fn({target: submitBtn})));
  const busyHTML = vm.runInContext("renderedHTML", context);
  assert(busyHTML.includes('aria-busy="true"') && visible(busyHTML).includes("执行中…"));
  // 逐项状态：正在跑的那项显示“执行中…”，其余已勾选任务显示“待执行”。
  assert(busyHTML.includes('class="claim-status is-running"'));
  assert(busyHTML.includes('class="claim-status is-idle"'));
  assert(visible(busyHTML).includes("待执行"));
  assert.equal((busyHTML.match(/class="claim-status/g) || []).length, 2);
  assert.equal(posted.length, 1);
  assert.equal(posted[0].path, "panel/teams/t-1/claim");
  assert.deepEqual(JSON.parse(JSON.stringify(posted[0].body)), {
    member_id: "m-2",
    tasks: ["daily_checkin", "daily_login_reward"],
  });

  // Non-supercore warning outcome: toast is "warn" (not "ok"), and selection is preserved!
  pendingResolve({
    results: [
      {task: "daily_checkin", status: "already", message: "今日签到积分已领取"},
      {task: "daily_login_reward", status: "not_supercore", message: "仅限超核玩家"},
    ],
  });
  await claimPromise;
  assert.equal(toastEl.dataset.kind, "warn");
  assert.equal(toastEl.textContent, "每日签到：今日签到积分已领取；每日登录礼：仅限超核玩家");
  assert.deepEqual(
    Array.from(vm.runInContext('claimSelection(state.overview.teams[0].members[1], state.overview.teams[0])', context)),
    ["daily_checkin", "daily_login_reward"],
  );
  // 执行结束后菜单仍然展开，两项都显示“执行完成”，结果好坏用颜色区分。
  const doneHTML = vm.runInContext("renderedHTML", context);
  assert.equal((doneHTML.match(/执行完成/g) || []).length, 2);
  assert(!doneHTML.includes("执行中…"));
  assert(doneHTML.includes('class="claim-status is-done"'));
  assert(doneHTML.includes('class="claim-status is-warn"'));
  assert(doneHTML.includes('title="仅限超核玩家"'));

  // 收起菜单会清掉上一次的执行结果，再展开回到常规说明。
  const triggerAgain = currentNodes.find((n) => n.kind === "trigger" && n.dataset.member === "m-2");
  for (const fn of handlers.click) await fn({target: triggerAgain});
  const closedHTML = vm.runInContext("renderedHTML", context);
  assert(!closedHTML.includes('class="claim-status'));
  const reopenTrigger = currentNodes.find((n) => n.kind === "trigger" && n.dataset.member === "m-2");
  for (const fn of handlers.click) await fn({target: reopenTrigger});
  const submitAgain = currentNodes.find((n) => n.kind === "submit");
  const okPromise = Promise.all(handlers.click.map((fn) => fn({target: submitAgain})));
  pendingResolve({
    results: [
      {task: "daily_checkin", status: "already", message: "今日签到积分已领取"},
      {task: "daily_login_reward", status: "claimed", message: "已领取"},
    ],
  });
  await okPromise;
  assert.equal(toastEl.dataset.kind, "ok");
  assert.deepEqual(
    Array.from(vm.runInContext('claimSelection(state.overview.teams[0].members[1], state.overview.teams[0])', context)),
    ["daily_checkin"],
  );
})().catch((err) => { console.error(err); process.exit(1); });
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_credentials_table_renders_dual_identities_and_fallbacks():
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const credPart = full.split("/* ------------------------------------------------------------------ 凭证 */")[1].split("async function loadCredentials(")[0];
const elements = {
  "credentials-list": {innerHTML: "", setAttribute() {}},
};
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: (id) => elements[id] || {value: "", checked: false, disabled: false, hidden: false, textContent: "", setAttribute() {}},
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + credPart, context);
vm.runInContext(`
credentials.consent = "说明";
credentials.rows = [
  {
    owner_qq: "9900000001",
    initiator_qq: "9900000003",
    team_id: "990039",
    team_name: "虚构示例小队",
    nickname: "示例小号昵称",
    avatar: "https://thirdqq.qlogo.cn/g?b=oidb&k=sample&s=100",
    initiator_label: "示例群名片",
    initiator_avatar: "https://q1.qlogo.cn/g?b=qq&nk=9900000003&s=100",
    verified: true,
    last_used_at: "2026-11-04T14:08:00+08:00",
    invalid: false,
  },
  {
    owner_qq: "9900000002",
    initiator_qq: "9900000002",
    team_id: null,
    team_name: null,
    nickname: "",
    avatar: "",
    initiator_label: "",
    initiator_avatar: "",
    verified: true,
    last_used_at: "2026-11-04T14:08:00+08:00",
    invalid: false,
  },
];
renderCredentials();
this.credHTML = $("credentials-list").innerHTML;
`, context);
const html = context.credHTML;
const visible = html.replace(/<[^>]*>/g, " ");
assert(visible.includes("示例小号昵称") && visible.includes("9900000001"));
assert(visible.includes("示例群名片") && visible.includes("9900000003"));
assert(html.includes('src="https://thirdqq.qlogo.cn/g?b=oidb&amp;k=sample&amp;s=100"'));
assert(html.includes('src="https://q1.qlogo.cn/g?b=qq&amp;nk=9900000003&amp;s=100"'));
// 缺失昵称和头像时回退显示 QQ 号与默认 QQ 头像
assert(visible.includes("9900000002"));
assert(html.includes('src="https://q1.qlogo.cn/g?b=qq&amp;nk=9900000002&amp;s=100"'));
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_teams_page_collapses_groups_and_teams_with_bulk_controls():
    """默认只展开第一个群的第一支小队，并提供单卡与一键展开/折叠。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const source = fs.readFileSync(process.argv[1], "utf8").split("/* ------------------------------------------------------------------ 绑定 */")[0];
const elements = {
  "teams-content": {innerHTML: "", hidden: false},
  "teams-loading": {hidden: true},
};
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    // 固定节点要复用同一个对象，否则 disabled / hidden 的写入读不回来。
    getElementById: (id) => elements[id] ||= {
      hidden: false, textContent: "", innerHTML: "", disabled: false, setAttribute() {},
    },
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(source, context);
vm.runInContext(`
const member = (id, name) => ({
  member_id: id, number: 1, qq: "1002", label: name, leader: false, points: 5,
  mapped: false, reminder_enabled: true, checkin_status: "pending",
  source: "server", source_label: "官方记录",
});
const team = (id, name, groupId) => ({
  team_id: id, name, group_id: groupId, platform_id: "p1", server_team_id: "s-" + id,
  members: [member(id + "-m", "队员甲")], points: 5, next_tier: 100, bound: true,
  enabled: true, done_today: 0, member_count: 1, day_index: 3, rewards: [], gifts: [],
});
state.overview = {
  activity: {active: true, days_left: 22},
  schedule: {},
  settings: {},
  bindings: [
    {platform_id: "p1", group_id: "g1", group_name: "一群", team_count: 2},
    {platform_id: "p1", group_id: "g2", group_name: "二群", team_count: 1},
  ],
  teams: [team("t1", "一队", "g1"), team("t2", "二队", "g1"), team("t3", "三队", "g2")],
};
renderTeams();
this.defaultHTML = $("teams-content").innerHTML;
this.defaultBar = {
  expand: $("teams-expand-all").disabled,
  collapse: $("teams-collapse-all").disabled,
};
setAllCollapsed(true);
renderTeams();
this.shutHTML = $("teams-content").innerHTML;
this.shutBar = {
  expand: $("teams-expand-all").disabled,
  collapse: $("teams-collapse-all").disabled,
};
setAllCollapsed(false);
renderTeams();
this.openHTML = $("teams-content").innerHTML;
this.openBar = {
  expand: $("teams-expand-all").disabled,
  collapse: $("teams-collapse-all").disabled,
};
`, context);
const groupCollapsed = (html) => (html.match(/<section class="group[^"]*is-collapsed/g) || []).length;
const teamCollapsed = (html) => (html.match(/<article class="team[^"]*is-collapsed/g) || []).length;
// 首屏只展开第一个群的第一支小队。
assert.equal(groupCollapsed(context.defaultHTML), 1);
assert.equal(teamCollapsed(context.defaultHTML), 2);
assert(/<article class="team[^"]*"[^>]*data-team="t1"/.test(context.defaultHTML));
assert(!/is-collapsed[^"]*"[^>]*data-team="t1"/.test(context.defaultHTML));
// 群整卡和小队标题均为折叠按钮，且都绑定到自己的内容容器。
assert.equal((context.defaultHTML.match(/data-action="toggle-group"/g) || []).length, 2);
assert.equal((context.defaultHTML.match(/data-action="toggle-team"/g) || []).length, 3);
assert.equal((context.defaultHTML.match(/class="group-collapse" id="[^"]+"/g) || []).length, 2);
assert.equal((context.defaultHTML.match(/class="team-collapse" id="[^"]+"/g) || []).length, 3);
assert.equal((context.defaultHTML.match(/aria-controls="group-body-[^"]+"/g) || []).length, 2);
assert.equal((context.defaultHTML.match(/aria-controls="team-body-[^"]+"/g) || []).length, 3);
// 折叠状态通过 aria-expanded 表达，折叠的正文加 hidden。
assert.equal((context.defaultHTML.match(/class="card-toggle [^"]+"[^>]*aria-expanded="false"/g) || []).length, 3);
assert.equal((context.defaultHTML.match(/class="card-toggle [^"]+"[^>]*aria-expanded="true"/g) || []).length, 2);
assert.equal((context.defaultHTML.match(/class="group-collapse" id="[^"]+" hidden/g) || []).length, 1);
assert.equal((context.defaultHTML.match(/class="team-collapse" id="[^"]+" hidden/g) || []).length, 2);
// 一键折叠/展开覆盖所有群和小队。
assert.equal(groupCollapsed(context.shutHTML), 2);
assert.equal(teamCollapsed(context.shutHTML), 3);
assert.equal(groupCollapsed(context.openHTML), 0);
assert.equal(teamCollapsed(context.openHTML), 0);
// 已经全部展开或全部折叠时，对应按钮禁用。
// 工具栏已移到 #teams-content 之外，按钮状态改从固定节点读取。
assert.equal(context.defaultBar.expand, false);
assert.equal(context.defaultBar.collapse, false);
assert.equal(context.openBar.expand, true);
assert.equal(context.shutBar.collapse, true);
// 新出现的群默认收起；已解绑群同样可折叠。
vm.runInContext(`
state.overview.teams.push({...team("t9", "九队", "g9"), bound: false});
state.overview.bindings.push({platform_id: "p1", group_id: "g3", group_name: "三群", team_count: 0});
renderTeams();
this.lateHTML = $("teams-content").innerHTML;
`, context);
assert(/<section class="group group-orphans is-collapsed"/.test(context.lateHTML));
assert.equal((context.lateHTML.match(/data-action="toggle-group"/g) || []).length, 4);
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_group_header_is_a_clickable_card_with_stats():
    """群头部整卡可点击，统计与折叠指示保持在卡内。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const source = fs.readFileSync(process.argv[1], "utf8").split("/* ------------------------------------------------------------------ 绑定 */")[0];
const elements = {"teams-content": {innerHTML: "", hidden: false}, "teams-loading": {hidden: true}};
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {documentElement: {dataset: {scheme: "light"}}, addEventListener() {},
    getElementById: (id) => elements[id]
      || {hidden: false, textContent: "", innerHTML: "", setAttribute() {}}},
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(source, context);
vm.runInContext(`
const member = (id) => ({
  member_id: id, number: 1, qq: "1002", label: "队员甲", leader: false, points: 5,
  mapped: false, reminder_enabled: true, checkin_status: "pending",
  source: "server", source_label: "官方记录",
});
const team = (id, name, groupId, done, size) => ({
  team_id: id, name, group_id: groupId, platform_id: "p1", server_team_id: "s-" + id,
  members: [member(id + "-m")], points: 5, next_tier: 100, bound: true, enabled: true,
  done_today: done, member_count: size, day_index: 3, rewards: [], gifts: [],
});
state.overview = {
  activity: {active: true, days_left: 22},
  schedule: {},
  settings: {},
  bindings: [
    {platform_id: "p1", group_id: "g1", group_name: "示例一群", team_count: 2},
    {platform_id: "p1", group_id: "g2", group_name: "示例二群", team_count: 0},
  ],
  teams: [team("t1", "一队", "g1", 1, 2), team("t2", "二队", "g1", 2, 2)],
};
renderTeams();
this.html = $("teams-content").innerHTML;
this.stats = groupStats(state.overview.teams.slice(0, 2));
this.allDoneStats = groupStats([{done_today: 2, member_count: 2}, {done_today: 2, member_count: 2}]);
this.emptyStats = groupStats([]);
`, context);
const html = context.html;
const head = html.match(/<header class="group-head">[\s\S]*?<\/header>/)[0];
// 去掉标签后把连续空白压成一个空格，避免内联 span 之间残留空档影响断言。
const visible = head.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");
// 群名、统计和折叠指示都包含在整卡按钮中。
assert(head.includes('class="card-toggle group-toggle"'));
assert(head.includes('class="group-stats"'));
assert(head.indexOf('class="group-stats"') < head.indexOf('class="collapse-indicator"'));
assert(visible.includes("2 支小队"));
assert(/今日 3\s*\/\s*4 人已签/.test(visible));
// 全员已签时统计用已签色强调。
assert(/今日 4\s*\/\s*4 人已签/.test(context.allDoneStats.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ")));
assert(context.allDoneStats.includes("is-done"));
assert(!context.stats.includes("is-done"));
// 没有小队的群仍然显示 0，不会因为空数据崩掉。
const emptyVisible = context.emptyStats.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");
assert(emptyVisible.includes("0 支小队"));
assert(!context.emptyStats.includes("is-done"));
// 已解绑群也有统计位，保持卡片结构一致。
vm.runInContext(`
state.overview.teams.push({...team("t9", "九队", "g9", 0, 1), bound: false});
renderTeams();
this.orphanHTML = $("teams-content").innerHTML;
`, context);
const orphanHead = context.orphanHTML.match(/<section class="group group-orphans[\s\S]*?<\/header>/)[0];
assert(/class="group-stats"/.test(orphanHead));
assert(/class="card-toggle group-toggle"/.test(orphanHead));
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_pickers_stay_open_while_their_click_handler_rebuilds_the_popover():
    """#33: a click handler rebuilds the popover, then the event bubbles to document.

    The browser fixes the propagation path at dispatch time, so the document
    listener still runs after the clicked button has been detached. The pickers
    must stay open; clicking outside or pressing Escape still closes them.
    """
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const slice = full.slice(
  full.indexOf("/* ------------------------------------------------------------------ 设置控件 */"),
  full.indexOf("/* ------------------------------------------------------------------ 定时与设置 */"),
);

// Minimal DOM: enough tree, selector and event semantics for the picker code.
const parseSelector = (part) => {
  const attrs = [...part.matchAll(/\[([\w-]+)(?:=['"]?([^'"\]]*)['"]?)?\]/g)].map((m) => [m[1], m[2]]);
  const base = part.replace(/\[[^\]]*\]/g, "");
  const classes = [...base.matchAll(/\.([\w-]+)/g)].map((m) => m[1]);
  const tag = (/^[a-z]+/.exec(base) || [])[0] || "";
  return {tag, classes, attrs};
};
class El {
  constructor(tag, attrs = {}) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.parentNode = null;
    this.listeners = {};
    this.dataset = {};
    this.attrs = {};
    this.hidden = false;
    this.value = "";
    this.className = "";
    for (const [name, value] of Object.entries(attrs)) this.setAttribute(name, value);
    const self = this;
    this.classList = {
      add(...names) { for (const n of names) if (!self.classList.contains(n)) self.className = `${self.className} ${n}`.trim(); },
      remove(n) { self.className = self.className.split(/\s+/).filter((c) => c !== n).join(" "); },
      toggle(n, on) { (on ?? !self.classList.contains(n)) ? self.classList.add(n) : self.classList.remove(n); },
      contains(n) { return self.className.split(/\s+/).includes(n); },
    };
  }
  setAttribute(name, value) {
    value = String(value);
    if (name === "class") this.className = value;
    else if (name === "id") this.id = value;
    else if (name === "value") this.value = value;
    else if (name.startsWith("data-")) this.dataset[name.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase())] = value;
    else this.attrs[name] = value;
  }
  getAttribute(name) {
    if (name === "id") return this.id ?? null;
    return name in this.attrs ? this.attrs[name] : null;
  }
  append(...nodes) { for (const node of nodes) { node.remove(); node.parentNode = this; this.children.push(node); } }
  prepend(...nodes) { for (const node of [...nodes].reverse()) { node.remove(); node.parentNode = this; this.children.unshift(node); } }
  insertBefore(node, ref) { node.remove(); node.parentNode = this; this.children.splice(this.children.indexOf(ref), 0, node); }
  remove() { if (this.parentNode) { this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1); this.parentNode = null; } }
  set innerHTML(html) {
    for (const child of [...this.children]) child.remove();
    for (const match of String(html).matchAll(/<(button|input)\b([^>]*)>/g)) {
      const attrs = {};
      for (const a of match[2].matchAll(/([\w-]+)="([^"]*)"/g)) attrs[a[1]] = a[2];
      this.append(new El(match[1], attrs));
    }
  }
  matches(selector) {
    return selector.split(",").map((s) => s.trim()).some((part) => {
      if (/[\s:]/.test(part)) return false;
      const {tag, classes, attrs} = parseSelector(part);
      if (tag && this.tagName !== tag.toUpperCase()) return false;
      if (!classes.every((c) => this.classList.contains(c))) return false;
      return attrs.every(([name, value]) => {
        const actual = name.startsWith("data-")
          ? this.dataset[name.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase())]
          : this.getAttribute(name);
        return value === undefined ? actual != null : actual === value;
      });
    });
  }
  closest(selector) {
    for (let node = this; node instanceof El; node = node.parentNode) if (node.matches(selector)) return node;
    return null;
  }
  *descendants() { for (const child of this.children) { yield child; yield* child.descendants(); } }
  querySelectorAll(selector) { return [...this.descendants()].filter((node) => node.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  dispatchEvent(event) { return dispatch(this, event); }
  focus() { doc.activeElement = this; }
}

const doc = new El("#document");
doc.documentElement = new El("html");
doc.createElement = (tag) => new El(tag);
doc.activeElement = null;
const body = new El("body");
doc.append(body);

function dispatch(target, event) {
  // Like the browser: the propagation path is fixed before any listener runs.
  const path = [];
  for (let node = target; node; node = node.parentNode) path.push(node);
  event.target = target;
  event.composedPath = () => path.slice();
  event.preventDefault ||= () => {};
  for (const node of event.bubbles === false ? [target] : path) {
    for (const fn of node.listeners[event.type] || []) fn(event);
  }
  return true;
}
const click = (node) => dispatch(node, {type: "click"});

let rendered = 0;
const context = vm.createContext({
  document: doc,
  window: {addEventListener() {}},
  Element: El,
  Event: class { constructor(type, init = {}) { this.type = type; this.bubbles = Boolean(init.bubbles); } },
  state: {claimOpen: null},
  renderTeams() { rendered += 1; },
  alignOpenClaimMenu() {},
  esc: (value) => String(value),
  cssAttr: (value) => String(value),
  Intl, Date, Number, String, Array, Math, console,
});
vm.runInContext(slice, context);

function field(id, value = "") {
  const label = new El("label");
  const input = new El("input", {id, value});
  label.append(input);
  body.append(label);
  return input;
}
const outside = new El("button", {class: "outside"});
body.append(outside);
const timeInput = field("time-input");
let changes = 0;
timeInput.addEventListener("change", () => { changes += 1; });
context.createTimePicker(timeInput, "新增提醒时刻");
const timeShell = timeInput.parentNode;
const [timeTrigger, timePopover] = timeShell.children;

// Pick hour, then minute: each click re-renders the popover before bubbling to document.
click(timeTrigger);
assert.equal(timePopover.hidden, false);
const hour = timePopover.querySelector('[data-hour="19"]');
click(hour);
assert.equal(hour.parentNode, null, "the clicked hour button is detached by render()");
assert.equal(timePopover.hidden, false, "time picker closed after choosing the hour");
click(timePopover.querySelector('[data-minute="30"]'));
assert.equal(timePopover.hidden, false, "time picker closed after choosing the minute");
click(timePopover.querySelector('[data-picker-action="done"]'));
assert.equal(timeInput.value, "19:30");
assert.equal(changes, 1);
assert.equal(timePopover.hidden, true);

// Outside click and Escape still close the picker.
click(timeTrigger);
click(timePopover.querySelector('[data-hour="8"]'));
assert.equal(timePopover.hidden, false);
click(outside);
assert.equal(timePopover.hidden, true);
assert.equal(timeTrigger.getAttribute("aria-expanded"), "false");
click(timeTrigger);
assert.equal(timePopover.hidden, false);
dispatch(doc.activeElement || timeTrigger, {type: "keydown", key: "Escape"});
assert.equal(timePopover.hidden, true);

// Reward picker: follow-global sits directly before Apply and preserves the native time input.
const rewardInput = field("reward-input", "22:00");
rewardInput.setAttribute("data-follow-global", "true");
rewardInput.setAttribute("data-done-label", "应用时刻");
rewardInput.setAttribute("data-empty-label", "已关闭");
const rewardChanges = [];
rewardInput.addEventListener("change", () => rewardChanges.push([rewardInput.value, rewardInput.dataset.rewardMode]));
context.createTimePicker(rewardInput, "每日登录礼领取时刻");
const [rewardTrigger, rewardPopover] = rewardInput.parentNode.children;
click(rewardTrigger);
const actions = rewardPopover.querySelectorAll("[data-picker-action]");
assert.equal(actions.at(-2).dataset.pickerAction, "global");
assert.equal(actions.at(-1).dataset.pickerAction, "done");
click(actions.at(-2));
assert.equal(rewardInput.value, "");
assert.equal(rewardInput.dataset.rewardMode, "global");
assert(rewardTrigger.getAttribute("aria-label").includes("跟随全局"));
assert.equal(rewardPopover.hidden, true);
click(rewardTrigger);
click(rewardPopover.querySelector('[data-hour="21"]'));
click(rewardPopover.querySelector('[data-minute="30"]'));
click(rewardPopover.querySelector('[data-picker-action="done"]'));
assert.equal(rewardInput.dataset.rewardMode, "custom");
assert.equal(rewardInput.value, "21:30");
assert(rewardTrigger.getAttribute("aria-label").includes("21:30"));
click(rewardTrigger);
click(rewardPopover.querySelector('[data-picker-action="clear"]'));
assert.equal(rewardInput.dataset.rewardMode, "custom");
assert(rewardTrigger.getAttribute("aria-label").includes("已关闭"));
assert.equal(JSON.stringify(rewardChanges), JSON.stringify([["", "global"], ["21:30", "custom"], ["", "custom"]]));
assert(!timePopover.querySelector('[data-picker-action="global"]'), "ordinary pickers do not have a global mode");

// Date-time picker: changing month and choosing a day keep it open.
const dateInput = field("activity-end", "2026-11-30T23:59");
context.createDateTimePicker(dateInput, "结束时间");
const [dateTrigger, datePopover] = dateInput.parentNode.children;
click(dateTrigger);
click(datePopover.querySelector('[data-month="1"]'));
assert.equal(datePopover.hidden, false, "date picker closed after changing month");
click(datePopover.querySelector('[data-day="2"]'));
assert.equal(datePopover.hidden, false, "date picker closed after choosing a day");
click(datePopover.querySelector('[data-picker-action="done"]'));
assert.equal(dateInput.value, "2026-12-02T23:59");
assert.equal(datePopover.hidden, true);

// Claim picker: a click inside it that re-renders the team cards must not close it.
const card = new El("div", {class: "claim-picker is-open"});
const option = new El("button", {class: "claim-option"});
card.append(option);
body.append(card);
option.addEventListener("click", () => card.remove());
context.state.claimOpen = "t-1:m-1";
click(option);
assert.equal(context.state.claimOpen, "t-1:m-1", "claim menu closed by its own re-render");
assert.equal(rendered, 0);
click(outside);
assert.equal(context.state.claimOpen, null);
assert.equal(rendered, 1);
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_page_assets_carry_cache_tag_from_packaging():
    """页面资源引用不带指纹时，换版后浏览器会继续用旧 app.js。"""
    root = Path(__file__).resolve().parents[1]
    html = (root / "pages/manage/index.html").read_text(encoding="utf-8")
    # 源文件保持干净路径，指纹由打包脚本注入，避免手工维护版本号。
    assert 'href="./style.css"' in html
    assert 'src="./app.js"' in html

    sys.path.insert(0, str(root / "scripts"))
    try:
        import package_plugin
    finally:
        sys.path.pop(0)

    tag = package_plugin._resource_cache_tag()
    assert len(tag) == 12 and tag.isalnum()
    patched = package_plugin._patched_file_content(
        "pages/manage/index.html", "v0.0.0", tag
    )
    assert patched is not None
    assert f'href="./style.css?{tag}"' in patched
    assert f'src="./app.js?{tag}"' in patched
    # 其它文件不受影响。
    assert package_plugin._patched_file_content("main.py", "v0.0.0", tag) is None


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_auto_team_rewards_switch_saves_and_rolls_back_on_error():
    """设置页的 auto-team-rewards 开关：保存失败时回滚到服务端真实值，不退化。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const schedPart = full.split("/* ------------------------------------------------------------------ 定时与设置 */")[1].split("/* ------------------------------------------------------------------ 居中确认弹窗 */")[0];
const elements = {};
const getEl = (id) => {
  if (!elements[id]) {
    elements[id] = {
      id, value: "", innerHTML: "", textContent: "", hidden: false, disabled: false,
      dataset: {}, attributes: {"aria-checked": "true"},
      setAttribute(k, v) { this.attributes[k] = String(v); },
      getAttribute(k) { return this.attributes[k] ?? null; },
    };
  }
  return elements[id];
};
let shouldFail = false;
const posted = [];
const bridge = {
  apiGet: async () => ({
    version: "v0.13.1",
    now: "2026-11-06T22:00:00+08:00",
    activity: {start: "2026-11-01 00:00", end: "2026-11-30 23:59", active: true, days_left: 24},
    schedule: {reminder_times: ["10:00"], claim_times: ["09:50"]},
    settings: {
      reminder_times: ["10:00"],
      claim_before_minutes: 10,
      claim_time_source: "derive",
      claim_times: [],
      monthly_summary_time: "12:00",
      month_end_reset_time: "23:59",
      activity_link_check_times: ["12:00"],
      activity_url: "https://act.supercore.qq.com/supercore/act/a/index.html",
      act_id: 31015,
      activity_flow_map: {quota: 521971},
      card_theme: "light",
      web_theme: "auto",
      private_login_enabled: true,
      group_login_enabled: true,
      auto_team_rewards: true,
    },
    bindings: [],
    teams: [],
    silent_claims: {},
    claim_tasks: [],
  }),
  apiPost: async (route, body) => {
    posted.push([route, body]);
    if (shouldFail) throw new Error("后端拒绝");
    return {};
  },
};
const context = vm.createContext({
  window: {AstrBotPluginPage: bridge, matchMedia: () => ({matches: false})},
  matchMedia: () => ({matches: false}),
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: getEl,
  },
  assert,
  setFail(val) { shouldFail = val; },
  Intl, Date, Set, Map, URL, console, setTimeout: () => 1, clearTimeout() {},
  process,
});
const testBody = `
function renderAll() { fillSettings(); }
(async () => {
  await loadOverview();
  fillSettings();
  assert.equal($("auto-team-rewards").getAttribute("aria-checked"), "true");

  setFail(true);
  setSwitch("auto-team-rewards", false);
  assert.equal($("auto-team-rewards").getAttribute("aria-checked"), "false");
  const ok = await patchSettings({auto_team_rewards: false});
  assert.equal(ok, false);
  assert.equal($("auto-team-rewards").getAttribute("aria-checked"), "true");
  assert.equal($("settings-error").textContent, "后端拒绝");
})().catch((err) => { console.error(err); process.exit(1); });
`;
vm.runInContext(prefix + "\n" + schedPart + "\n" + testBody, context);
"""
    res = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_notifications_group_view_lists_each_member_with_verdict_and_toggle():
    """#40：按群视图要能一眼看出「这个群会 @ 谁」，并直接勾选。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const notifyPart = full.split("/* ------------------------------------------------------------------ 通知（#40） */")[1]
  .split("/* ------------------------------------------------------------------ 设置控件 */")[0];
const elements = {
  "notify-content": {innerHTML: "", setAttribute() {}, addEventListener() {}},
  "notify-global": {innerHTML: "", setAttribute() {}, addEventListener() {}},
};
const stub = () => ({
  value: "", innerHTML: "", hidden: false, textContent: "", disabled: false,
  setAttribute() {}, addEventListener() {},
});
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: (id) => elements[id] || stub(),
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + notifyPart, context);
vm.runInContext(`
notifications.data = {
  now: "2026-11-09T10:00:00+08:00",
  switches: {notify_link_missing: false},
  kinds: [{id: "checkin", label: "签到提醒"}],
  person_groups: [],
  groups: [
    {platform_id: "aiocqhttp", group_id: "123456", group_name: "登记群", full_delivery: true,
     team_count: 1, subscriber_count: 2, card_count: 0,
     members: [
       {qq: "1001", source: "team", subscribed: true, in_queue: true, notify_card: false,
        reminder_windows: ["18:00-24:00"], workday_dnd: true, failure_notify: false},
       {qq: "1002", source: "team", subscribed: false, in_queue: true, notify_card: false,
        reminder_windows: [], workday_dnd: false, failure_notify: false},
     ]},
    {platform_id: "aiocqhttp", group_id: "654321", group_name: "", full_delivery: false,
     team_count: 0, subscriber_count: 1, card_count: 1,
     members: [
       {qq: "1001", source: "team", subscribed: true, in_queue: true, notify_card: true,
        reminder_windows: [], workday_dnd: false, failure_notify: false},
     ]},
  ],
  people: [
    {platform_id: "aiocqhttp", qq: "1001", source: "team",
     teams: [{team_id: "t1", name: "示例小队", group_id: "123456", group_name: "登记群", bound: true, in_queue: true, opted_out: false}],
     notify_groups: null,
     effective_groups: [{platform_id: "aiocqhttp", group_id: "123456"}, {platform_id: "aiocqhttp", group_id: "654321"}],
     notify_card: true, reminder_windows: ["18:00-24:00"], workday_dnd: true, failure_notify: false},
    {platform_id: "aiocqhttp", qq: "1002", source: "team",
     teams: [{team_id: "t1", name: "示例小队", group_id: "123456", group_name: "登记群", bound: true, in_queue: false, opted_out: true}],
     notify_groups: [], effective_groups: [],
     notify_card: false, reminder_windows: [], workday_dnd: false, failure_notify: false},
  ],
};
notifications.view = "groups";
renderNotifications();
this.groupHTML = $("notify-content").innerHTML;
this.globalHTML = $("notify-global").innerHTML;
notifications.view = "people";
renderNotifications();
this.peopleHTML = $("notify-content").innerHTML;
this.globalHTMLAfterSwitch = $("notify-global").innerHTML;
`, context);

const groupHTML = context.groupHTML;
const groupVisible = groupHTML.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");
// 视图入口要让新用户看得出两张卡片可以切换，并说明各自的作用。
assert(groupHTML.includes("通知设置方式") && groupHTML.includes("点击切换维度"));
assert(groupVisible.includes("管理群通知") && groupVisible.includes("管理个人通知"));
assert(groupVisible.includes("群设置优先"));
assert(groupVisible.includes("该群内对应的个人通知也会关闭"));
assert(groupVisible.includes("个人原设置不变，群重新开启后按原设置生效"));
assert(context.peopleHTML.includes("群设置优先") && context.peopleHTML.includes("点击切换维度"));
assert.equal((groupHTML.match(/class="notify-view-icon"/g) || []).length, 2);
assert(groupVisible.includes("2 个群") && groupVisible.includes("2 人"));
// 视图切换存在，且当前选中「按群」。
assert(groupHTML.includes('data-action="notify-view"') && groupHTML.includes('data-view="people"'));
const viewTab = (view) => {
  const m = new RegExp(`<button[^>]*data-view="${view}"[^>]*>`).exec(groupHTML);
  return m ? m[0] : "";
};
assert(viewTab("groups").includes('aria-selected="true"'));
assert(viewTab("people").includes('aria-selected="false"'));
// 两个群各一张卡；登记群是完整模式，副群是简易模式。
assert(groupVisible.includes("完整模式") && groupVisible.includes("简易模式"));
assert(groupHTML.includes("notify-mode-full") && groupHTML.includes("notify-mode-light"));
// 细节收进问号悬浮框，头部不再堆小字。
assert(!groupVisible.includes("没有小队登记在本群"));
assert.equal((groupHTML.match(/data-action="notify-mode-help"/g) || []).length, 2);
assert(groupHTML.includes('role="tooltip"'));
assert(groupHTML.includes("本群登记了小队，每个提醒时刻发完整提醒"));
assert(groupHTML.includes("本群没有登记小队，只给打开了「在本群 @ 他」的成员发一条合并的文字提醒"));
// 群内逐人列出，已订阅与未订阅都能看到，且带勾选开关。
assert(groupVisible.includes("1001") && groupVisible.includes("1002"));
assert.equal((groupHTML.match(/data-action="notify-toggle-group-sub"/g) || []).length, 3);
assert(/data-qq="1001"[^>]*aria-checked="true"/.test(groupHTML) || /aria-checked="true"[^>]*data-qq="1001"/.test(groupHTML));
// 未订阅本群的成员开关是关闭态。
const sub1002 = groupHTML.match(/<button[^>]*data-action="notify-toggle-group-sub"[^>]*data-qq="1002"[^>]*>/);
assert(sub1002 && sub1002[0].includes('aria-checked="false"'));
// 每个人的设置摘要直接可见，不用展开。
assert(groupVisible.includes("时段 18:00-24:00") && groupVisible.includes("工作时间免打扰"));
// 全局开关独立渲染在 #notify-global，不在视图主体里。
assert(!groupHTML.includes("notify_all_done") && !groupHTML.includes("notify_rewards"));
assert(!groupHTML.includes("全局开关"));
const globalHTML = context.globalHTML;
const globalSwitch = (key) => {
  const m = new RegExp(`<button[^>]*data-switch-id="${key}"[^>]*>`).exec(globalHTML);
  return m ? m[0] : "";
};
assert(globalSwitch("notify_link_missing").includes('aria-checked="false"'));
assert.equal((groupHTML.match(/data-action="notify-toggle-group-kind"/g) || []).length, 2);
// 切换视图不影响全局开关块。
assert.equal(context.globalHTMLAfterSwitch, globalHTML);
// 不再渲染通知类型表，也不再渲染群命令对照表。
assert(!groupHTML.includes("通知类型"));
assert(!groupHTML.includes("群内等价命令"));
assert(!context.peopleHTML.includes("群内等价命令"));

const peopleHTML = context.peopleHTML;
const peopleVisible = peopleHTML.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");
const peopleTab = new RegExp(`<button[^>]*data-view="people"[^>]*>`).exec(peopleHTML)[0];
assert(peopleTab.includes('aria-selected="true"'));
// 每个人一句结论：在队列 + 有订阅 → 会被 @；退出队列 → 不会被 @。
// 1001 有个人时段，所以结论是「会被 @ 但受时段限制」，并标出订阅数。
assert(peopleVisible.includes("会被 @，但受时段限制（订阅 2 个群）"));
assert(peopleVisible.includes("不会被 @（已退出提醒队列）"));
// 通知群与个人设置直接平铺在卡片上。
assert(peopleVisible.includes("登记群（123456）"));
assert(peopleVisible.includes("一个都不订阅"));
assert(peopleHTML.includes('data-action="notify-edit-person"'));
"""
    res = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_notifications_person_editor_groups_switches_by_category():
    """#40：成员编辑器按「提醒队列 / 投递范围 / 打扰控制 / 失败提醒」分组，而不是平铺。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const notifyPart = full.split("/* ------------------------------------------------------------------ 通知（#40） */")[1]
  .split("/* ------------------------------------------------------------------ 设置控件 */")[0];
const elements = {"notify-content": {innerHTML: "", setAttribute() {}, addEventListener() {}}};
const stub = () => ({
  value: "", innerHTML: "", hidden: false, textContent: "", disabled: false,
  setAttribute() {}, addEventListener() {},
});
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: (id) => elements[id] || stub(),
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + notifyPart, context);
vm.runInContext(`
notifications.data = {
  now: "2026-11-09T10:00:00+08:00",
  switches: {notify_all_done: true, notify_rewards: true},
  person_groups: [],
  kinds: ["rewards", "auto_claimed", "failure", "supercore_failure", "invalid_credential"].map((id) => ({id, label: id, user_level: true, admin_only: id === "invalid_credential"})),
  groups: [
    {platform_id: "aiocqhttp", group_id: "123456", group_name: "登记群", full_delivery: true, team_count: 1, subscriber_count: 1, card_count: 0, members: []},
    {platform_id: "aiocqhttp", group_id: "654321", group_name: "副群", full_delivery: false, team_count: 0, subscriber_count: 0, card_count: 0, members: []},
  ],
  people: [{
    platform_id: "aiocqhttp", qq: "1001", source: "team",
    teams: [{team_id: "t1", name: "示例小队", group_id: "123456", group_name: "登记群", bound: true, in_queue: true, opted_out: false}],
    member_group_ids: ["123456", "654321"],
    notify_groups: [{platform_id: "aiocqhttp", group_id: "123456"}],
    effective_groups: [{platform_id: "aiocqhttp", group_id: "123456"}],
    notify_card: false, reminder_windows: ["18:00-24:00"], workday_dnd: true, failure_notify: true,
  }],
};
notifications.view = "people";
notifications.editing = notifyEditingFor({dataset: {qq: "1001", platform: "aiocqhttp"}});
renderNotifications();
this.html = $("notify-content").innerHTML;
`, context);

// 只看编辑器内部：成员摘要里的「失败提醒开」也会命中关键词，不能整页搜索。
const editorHTML = (context.html.match(/<div class="notify-editor"[\s\S]*?<\/form>\s*<\/div>/) || [""])[0];
assert(editorHTML.includes('class="notify-person-form"'), "editor not rendered");
const html = editorHTML;
const visible = html.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");
// 四个分组标题按顺序出现。
const order = ["提醒队列", "投递范围", "打扰控制", "通知类型"].map((label) => visible.indexOf(label));
assert(order.every((idx) => idx >= 0), "missing a group");
assert.deepEqual(order, [...order].sort((a, b) => a - b), "groups out of order");
assert.equal((html.match(/class="notify-fieldset"/g) || []).length, 4);
assert(!visible.includes("消费签到"));
// 队列分组里是加入/退出，投递范围里是通知群勾选。
assert(visible.includes("在队列") && html.includes('data-action="notify-queue"'));
assert(html.includes('data-action="notify-toggle-group"'));
assert(visible.includes("登记群（123456）") && visible.includes("副群（654321）"));
// 打扰控制里的时段输入与免打扰开关；失败提醒里的开关。
assert(html.includes('name="raw_windows"'));
assert(html.includes('data-action="notify-toggle-dnd"'));
assert.equal((html.match(/data-action="notify-toggle-person-kind"/g) || []).length, 5);
assert(visible.includes("仅管理员可改"));
// 开关回显真实值。
const byAction = (action) => {
  const m = new RegExp(`<button[^>]*data-action="${action}"[^>]*>`).exec(html);
  return m ? m[0] : "";
};
assert(byAction("notify-toggle-dnd").includes('aria-checked="true"'));
assert(byAction("notify-toggle-person-kind").includes('aria-checked="true"'));
assert(byAction("notify-toggle-card").includes('aria-checked="false"'));
// 时段输入回显。
assert(html.includes('value="18:00-24:00"'));
"""
    res = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr


def test_notifications_tab_sits_left_of_credentials():
    """#40：「通知」页签位于「凭证」左侧。"""
    root = Path(__file__).resolve().parents[1]
    html_doc = (root / "pages/manage/index.html").read_text(encoding="utf-8")
    order = [
        html_doc.index(f'id="tab-{name}"')
        for name in ("teams", "bindings", "schedule", "notifications", "credentials", "logs", "settings")
    ]
    assert order == sorted(order)
    assert order[3] < order[4], "「通知」必须在「凭证」左侧"
    panel = html_doc.split('id="panel-notifications"', 1)[1].split("</section>", 1)[0]
    assert 'id="notify-content"' in panel
    assert 'id="notify-refresh"' in panel

    app = (root / "pages/manage/app.js").read_text(encoding="utf-8")
    assert 'const TABS = ["teams", "bindings", "schedule", "notifications", "credentials", "logs", "settings"];' in app


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_notify_status_line_stays_empty_after_load():
    """通知页签不再写「N 个群、M 名成员」这类汇总，成功加载后状态行保持空白。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const notifyPart = full.split("/* ------------------------------------------------------------------ 通知（#40） */")[1]
  .split("/* ------------------------------------------------------------------ 设置控件 */")[0];
const elements = {
  "notify-content": {innerHTML: "", setAttribute() {}, addEventListener() {}},
  "notify-global": {innerHTML: "", setAttribute() {}},
  "notify-status": {textContent: "", setAttribute() {}},
};
const stub = () => ({
  value: "", innerHTML: "", hidden: false, textContent: "", disabled: false,
  setAttribute() {}, addEventListener() {},
});
const context = vm.createContext({
  window: {
    AstrBotPluginPage: {
      apiGet: async () => ({
        switches: {notify_all_done: true, notify_rewards: true},
        groups: [
          {platform_id: "aiocqhttp", group_id: "123456", group_name: "登记群", full_delivery: true, team_count: 1, subscriber_count: 1, card_count: 0, members: []},
          {platform_id: "aiocqhttp", group_id: "654321", group_name: "副群", full_delivery: false, team_count: 0, subscriber_count: 0, card_count: 0, members: []},
        ],
        people: [{platform_id: "aiocqhttp", qq: "1001", source: "team", teams: [{team_id: "t1", in_queue: true}], effective_groups: [], reminder_windows: [], workday_dnd: false, failure_notify: false}],
      }),
    },
    matchMedia: () => ({matches: false}),
  },
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: (id) => elements[id] || stub(),
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + notifyPart, context);
vm.runInContext('showToast = () => {}; renderCheckinMutedNote = () => {};', context);

(async () => {
  await context.loadNotifications();
  const text = elements["notify-status"].textContent;
  assert.equal(text, "", `状态行应为空，实际为「${text}」`);
  assert(!/个群/.test(text));
  assert(!/名成员/.test(text));
  assert(!/提醒队列中/.test(text));
  // 主体仍然渲染，群数/人数由页签计数表达。
  assert(elements["notify-content"].innerHTML.includes('class="notify-view-tabs"'));
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
"""
    res = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_notify_global_switch_confirms_only_when_turning_off():
    """#40：关闭全局开关要先二次确认，开启直接生效（避免误触关掉投递）。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const notifyPart = full.split("/* ------------------------------------------------------------------ 通知（#40） */")[1]
  .split("/* ------------------------------------------------------------------ 设置控件 */")[0];
const stub = () => ({
  value: "", innerHTML: "", hidden: false, textContent: "", disabled: false,
  setAttribute() {}, addEventListener() {},
});
const posted = [];
const confirmCalls = [];
const context = vm.createContext({
  posted,
  confirmCalls,
  window: {
    AstrBotPluginPage: {
      apiPost: async (route, body) => { posted.push([route, body]); return {}; },
      apiGet: async () => ({}),
    },
    matchMedia: () => ({matches: false}),
  },
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: () => stub(),
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + notifyPart, context);
// openConfirm / loadOverview / renderAll / showToast 都定义在被测片段之外，
// 这里用桩覆盖，只记录调用而不弹窗、不发请求。
vm.runInContext(`
openConfirm = (opts) => confirmCalls.push(opts);
showToast = () => {};
loadOverview = async () => ({});
renderAll = () => {};
notifications.data = {switches: {notify_link_missing: true}};
this.btn = (key) => ({dataset: {switchId: key}});
`, context);

(async () => {
  // 开启方向：直接生效，不弹确认。
  vm.runInContext('notifications.data.switches.notify_link_missing = false;', context);
  await context.toggleNotifyGlobal(context.btn("notify_link_missing"));
  assert.equal(context.confirmCalls.length, 0, "turning on must not confirm");
  assert.equal(JSON.stringify(context.posted.map((p) => p[1])), JSON.stringify([{notify_link_missing: true}]));

  // 关闭方向：先确认，不直接写。
  context.posted.length = 0;
  vm.runInContext('notifications.data.switches.notify_link_missing = true;', context);
  await context.toggleNotifyGlobal(context.btn("notify_link_missing"));
  assert.equal(context.posted.length, 0, "turning off must not write before confirming");
  assert.equal(context.confirmCalls.length, 1);
  const call = context.confirmCalls[0];
  assert(call.title.includes("活动链接缺失提醒"), call.title);
  assert(call.confirmText);
  // 说明里必须写清影响范围与「不记账、可补发」，避免管理员以为消息永久丢失。
  assert(call.text.includes("所有群"));
  assert(call.text.includes("链接缺失"));

  // 确认后才真正写入。
  await call.onConfirm();
  assert.equal(JSON.stringify(context.posted.map((p) => p[1])), JSON.stringify([{notify_link_missing: false}]));

  // 取消（不调用 onConfirm）则什么也不写。
  context.posted.length = 0;
  vm.runInContext('notifications.data.switches.notify_link_missing = true;', context);
  await context.toggleNotifyGlobal(context.btn("notify_link_missing"));
  assert.equal(context.posted.length, 0);
  assert.equal(context.confirmCalls.length, 2);
  assert(context.confirmCalls[1].title.includes("活动链接缺失提醒"));
})().catch((err) => { console.error(err); process.exit(1); });
"""
    res = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr


def test_notify_group_checkin_switch_confirms_only_when_turning_off():
    """#41：群级签到提醒开关关闭时要二次确认，开启直接生效。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const notifyPart = full.split("/* ------------------------------------------------------------------ 通知（#40） */")[1]
  .split("/* ------------------------------------------------------------------ 设置控件 */")[0];
const stub = () => ({
  value: "", innerHTML: "", hidden: false, textContent: "", disabled: false,
  setAttribute() {}, addEventListener() {},
});
const posted = [];
const confirmCalls = [];
const context = vm.createContext({
  posted,
  confirmCalls,
  window: {
    AstrBotPluginPage: {
      apiPost: async (route, body) => { posted.push([route, body]); return {}; },
      apiGet: async () => ({}),
    },
    matchMedia: () => ({matches: false}),
  },
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: () => stub(),
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + notifyPart, context);
vm.runInContext(`
openConfirm = (opts) => confirmCalls.push(opts);
showToast = () => {};
loadOverview = async () => ({});
renderAll = () => {};
notifications.data = {groups: [{platform_id: "aiocqhttp", group_id: "123456", disabled: []}], kinds: [{id: "checkin", label: "签到提醒"}]};
loadNotifications = async () => {};
this.btn = () => ({dataset: {platform: "aiocqhttp", group: "123456", kind: "checkin"}});
`, context);

(async () => {
  // 关闭方向：先确认，不直接写。
  await context.toggleGroupNotify(context.btn());
  assert.equal(context.posted.length, 0, "turning off must not write before confirming");
  assert.equal(context.confirmCalls.length, 1);
  const call = context.confirmCalls[0];
  assert(call.title.includes("签到提醒"), call.title);
  assert(call.confirmText);
  // 说明必须写清「自动领取照常」，避免管理员以为连领取也停了。
  assert(call.text.includes("其他群不受影响"));

  // 确认后才真正写入。
  await call.onConfirm();
  assert.equal(context.posted.length, 1);
  assert.equal(context.posted[0][0], "panel/group-notify");
  assert.equal(
    JSON.stringify(context.posted[0][1]),
    JSON.stringify({platform_id: "aiocqhttp", group_id: "123456", kind: "checkin", muted: true}),
  );

  // 开启方向：直接生效，不弹确认。
  context.posted.length = 0;
  vm.runInContext('notifications.data.groups[0].disabled = ["checkin"];', context);
  await context.toggleGroupNotify(context.btn());
  assert.equal(context.confirmCalls.length, 1, "turning on must not confirm");
  assert.equal(
    JSON.stringify(context.posted[0][1]),
    JSON.stringify({platform_id: "aiocqhttp", group_id: "123456", kind: "checkin", muted: false}),
  );
})().catch((err) => { console.error(err); process.exit(1); });
"""
    res = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr


def test_notify_group_card_shows_muted_warning():
    """#41：关掉签到提醒的群卡片要有红字提示，且开关状态跟着数据走。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const notifyPart = full.split("/* ------------------------------------------------------------------ 通知（#40） */")[1]
  .split("/* ------------------------------------------------------------------ 设置控件 */")[0];
const stub = () => ({
  value: "", innerHTML: "", hidden: false, textContent: "", disabled: false,
  setAttribute() {}, addEventListener() {},
});
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: () => stub(),
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + notifyPart, context);
vm.runInContext(`
const base = {
  platform_id: "aiocqhttp", group_id: "123456", group_name: "测试群",
  full_delivery: true, team_count: 1, subscriber_count: 1, card_count: 0,
  members: [],
};
const kinds = [{id: "invalid_credential", label: "凭证失效提示"}];
this.htmlOn = notifyGroupsHTML({kinds, groups: [{...base, disabled: []}]});
this.htmlOff = notifyGroupsHTML({kinds, groups: [{...base, disabled: ["invalid_credential"]}]});
`, context);

// 开启时：开关 aria-checked=true，不显示红字。
assert(context.htmlOn.includes('data-action="notify-toggle-group-kind"'));
assert(context.htmlOn.includes('aria-checked="true"'));
assert(!context.htmlOn.includes("notify-warn"));

// 关闭时：aria-checked=false，红字说明「收不到 @ 与状态卡片」且「自动领取照常」。
assert(context.htmlOff.includes('aria-checked="false"'));
assert(context.htmlOff.includes("notify-warn"));
assert(context.htmlOff.includes("成员凭证失效不会被通知"));
assert(context.htmlOff.includes("可能导致整月自动领取失败"));
"""
    res = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr


def test_schedule_checkin_muted_note_lists_muted_groups():
    """#41：定时页「签到提醒」卡片要列出哪些群关了提醒。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const schedPart = full.split("/* ------------------------------------------------------------------ 定时与设置 */")[1]
  .split("/* ------------------------------------------------------------------ 居中确认弹窗 */")[0];
const elements = {};
const getEl = (id) => {
  if (!elements[id]) {
    elements[id] = {
      id, value: "", innerHTML: "", textContent: "", hidden: false, disabled: false,
      dataset: {}, attributes: {},
      setAttribute(k, v) { this.attributes[k] = String(v); },
      getAttribute(k) { return this.attributes[k] ?? null; },
    };
  }
  return elements[id];
};
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: getEl,
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + schedPart, context);
vm.runInContext(`
state.times = ["10:00"];
state.groupNotify = [];
renderTimes();
this.emptyHidden = $("checkin-muted-note").hidden;
this.emptyText = $("checkin-muted-note").textContent;

state.groupNotify = [
  {platform_id: "aiocqhttp", group_id: "123456", group_name: "测试群", disabled: ["checkin"]},
  {platform_id: "aiocqhttp", group_id: "654321", group_name: null, disabled: ["tier_congrats"]},
];
renderTimes();
this.noteHidden = $("checkin-muted-note").hidden;
this.noteText = $("checkin-muted-note").textContent;
`, context);

// 没有群关闭时不显示提示。
assert.equal(context.emptyHidden, true);
assert.equal(context.emptyText, "");

// 有群关闭时显示，并逐群列名（缺名时回落到群号）。
assert.equal(context.noteHidden, false);
assert(context.noteText.includes("测试群"), context.noteText);
assert(context.noteText.includes("654321"), context.noteText);
assert(context.noteText.includes("档位恭喜"), context.noteText);
"""
    res = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr


def test_notify_mode_badge_uses_only_two_labels_with_help_tooltip():
    """群卡片的投递模式只露绿/橙两个标签，细节放问号悬浮框，头部才对齐。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const notifyPart = full.split("/* ------------------------------------------------------------------ 通知（#40） */")[1]
  .split("/* ------------------------------------------------------------------ 设置控件 */")[0];
const stub = () => ({
  value: "", innerHTML: "", hidden: false, textContent: "", disabled: false,
  setAttribute() {}, addEventListener() {},
});
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: () => stub(),
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + notifyPart, context);
vm.runInContext(`
const base = {
  platform_id: "aiocqhttp", group_id: "123456", group_name: "测试群",
  team_count: 1, subscriber_count: 1, card_count: 0, members: [],
};
this.fullBadge = deliveryBadge({...base, full_delivery: true});
this.lightBadge = deliveryBadge({...base, full_delivery: false});
this.fullText = deliveryBadge({...base, full_delivery: true}).replace(/<[^>]*>/g, " ");
this.lightText = deliveryBadge({...base, full_delivery: false}).replace(/<[^>]*>/g, " ");
`, context);

// 标签只露两个模式名，不再把细节直接堆在外显标签上。
const fullLabel = (context.fullBadge.match(/<span class="notify-mode-label">([^<]+)<\/span>/) || [])[1];
const lightLabel = (context.lightBadge.match(/<span class="notify-mode-label">([^<]+)<\/span>/) || [])[1];
assert.equal(fullLabel, "完整模式");
assert.equal(lightLabel, "简易模式");
// 绿 / 橙两套配色由类名决定。
assert(context.fullBadge.includes("notify-mode-full"));
assert(context.lightBadge.includes("notify-mode-light"));

// 问号按钮带 tooltip 关联，说明文字里写清「发不发」和卡片规则。
for (const [badge, mode] of [[context.fullBadge, "full"], [context.lightBadge, "light"]]) {
  assert(badge.includes('data-action="notify-mode-help"'), mode);
  assert(badge.includes('role="tooltip"'), mode);
  const describedBy = (badge.match(/aria-describedby="([^"]+)"/) || [])[1];
  assert(describedBy, mode);
  assert(badge.includes(`id="${describedBy}"`), `${mode} tooltip id must match aria-describedby`);
  assert(badge.includes('aria-label="'), mode);
}
assert(context.fullBadge.includes("只 @ 下面打开了「在本群 @ 他」的成员"));
assert(context.lightBadge.includes("本群没有登记小队"));
assert(context.lightBadge.includes("没有人打开时，本群不发任何消息"));
// 说明里的换行保留给 CSS 的 pre-line，而不是塞进 <br>。
assert(context.fullBadge.includes("&#39;") || !context.fullBadge.includes("<br>"));
"""
    res = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr


def test_notify_mode_tooltip_is_not_clipped_by_card():
    """悬浮框要能出卡片：自身绝对定位，且卡片与页签容器都不裁切溢出。"""
    root = Path(__file__).resolve().parents[1] / "pages/manage"
    css = (root / "style.css").read_text(encoding="utf-8")

    def block(selector):
        start = css.index(selector + " {")
        end = css.index("}", start)
        return css[start:end]

    # 悬浮框本身是绝对定位，才能相对问号定位并溢出卡片。
    tip = block(".notify-mode-tip")
    assert "position: absolute" in tip
    assert "z-index" in tip
    # 宽度用 min() 兜住窄屏，不会顶出视口。
    assert "min(340px" in tip

    # 从问号到卡片这一串祖先都不能有 overflow 裁切；`.panel` 本身没有样式定义，
    # 天然不会裁切，所以只在它有定义时才检查。
    for selector in (".notify-mode", ".notify-group-flags", ".notify-group-head",
                     ".notify-block", ".notify-group-card"):
        body = block(selector)
        assert "overflow: hidden" not in body, f"{selector} must not clip the tooltip"
    if ".panel {" in css:
        assert "overflow: hidden" not in block(".panel"), ".panel must not clip the tooltip"

    # 交互方式：hover 与键盘 focus 都要能展开，不能只靠鼠标。
    assert ".notify-mode-help:hover .notify-mode-tip" in css
    assert ".notify-mode-help:focus-visible .notify-mode-tip" in css
    # 绿 / 橙两色分别用 --signed / --warn。
    assert "--signed" in block(".notify-mode-full .notify-mode-label")
    assert "--warn" in block(".notify-mode-light .notify-mode-label")


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_overview_syncs_checkin_muted_groups_for_schedule_tab_without_opening_notifications():
    """M4 回归：未点开「通知」页签时，loadOverview 也能同步 checkinMutedGroups，使定时页显示红字提示。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const schedPart = full.split("/* ------------------------------------------------------------------ 定时与设置 */")[1]
  .split("/* ------------------------------------------------------------------ 居中确认弹窗 */")[0];
const elements = {};
const getEl = (id) => {
  if (!elements[id]) {
    elements[id] = {
      id, value: "", innerHTML: "", textContent: "", hidden: false, disabled: false,
      dataset: {}, attributes: {},
      setAttribute(k, v) { this.attributes[k] = String(v); },
      getAttribute(k) { return this.attributes[k] ?? null; },
    };
  }
  return elements[id];
};
const context = vm.createContext({
  window: {
    AstrBotPluginPage: {
      apiGet: async () => ({
        bindings: [{platform_id: "aiocqhttp", group_id: "123456", group_name: "大猫部落"}],
        settings: {group_notify: [{platform_id: "aiocqhttp", group_id: "123456", disabled: ["checkin"]}]},
      }),
    },
    matchMedia: () => ({matches: false}),
  },
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: getEl,
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + schedPart, context);
(async () => {
  await context.loadOverview();
  vm.runInContext('state.times = ["10:00"]; renderTimes();', context);
  const note = getEl("checkin-muted-note");
  assert.equal(note.hidden, false);
  assert(note.textContent.includes("大猫部落"), note.textContent);
})().catch((err) => { console.error(err); process.exit(1); });
"""
    res = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_notifications_group_view_explains_unknown_and_stale_membership():
    """#43：名单读不到时说明「无法确认」，人已退群时标出失效订阅。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const notifyPart = full.split("/* ------------------------------------------------------------------ 通知（#40） */")[1]
  .split("/* ------------------------------------------------------------------ 设置控件 */")[0];
const elements = {
  "notify-content": {innerHTML: "", setAttribute() {}, addEventListener() {}},
  "notify-global": {innerHTML: "", setAttribute() {}, addEventListener() {}},
};
const stub = () => ({
  value: "", innerHTML: "", hidden: false, textContent: "", disabled: false,
  setAttribute() {}, addEventListener() {},
});
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: (id) => elements[id] || stub(),
  },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + notifyPart, context);
vm.runInContext(`
notifications.data = {
  now: "2026-11-09T10:00:00+08:00",
  switches: {notify_all_done: true, notify_rewards: true},
  person_groups: [],
  groups: [
    // 名单读不到：既不能说「群里没人」，也不该把所有人列出来。
    {platform_id: "aiocqhttp", group_id: "111111", group_name: "读不到名单的群",
     full_delivery: false, team_count: 0, subscriber_count: 0, card_count: 0,
     members_known: false, stale_subscribers: [], members: []},
    // 名单正常，但老数据里存着一条「人已不在本群」的订阅。
    {platform_id: "aiocqhttp", group_id: "222222", group_name: "有失效订阅的群",
     full_delivery: true, team_count: 1, subscriber_count: 1, card_count: 0,
     members_known: true, stale_subscribers: ["1009"],
     members: [
       {qq: "1001", source: "team", subscribed: true, in_queue: true, notify_card: false,
        reminder_windows: [], workday_dnd: false, failure_notify: false},
     ]},
    // 名单正常且没人：这才是「群里没有队员」。
    {platform_id: "aiocqhttp", group_id: "333333", group_name: "空群",
     full_delivery: false, team_count: 0, subscriber_count: 0, card_count: 0,
     members_known: true, stale_subscribers: [], members: []},
  ],
  people: [],
};
notifications.view = "groups";
renderNotifications();
this.html = $("notify-content").innerHTML;
`, context);

const html = context.html;
const visible = html.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");
// 名单读不到：明确说明，而不是显示「还没有成员被对应到小队」。
assert(visible.includes("群成员名单读取失败，暂时无法确认谁在这个群里。"));
// 人已退群：标出失效订阅的 QQ。
assert(visible.includes("1009") && visible.includes("已不在本群"));
assert(html.includes("notify-warn"));
// 名单正常但没人：给的是「群里没有队员」，与「读不到」区分开。
assert(visible.includes("这个群里还没有小队队员。"));
"""
    res = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_log_export_downloads_selected_rows_as_log_file():
    """日志页「导出选中」把勾选的日志写成本地 .log 文件交给浏览器下载。"""
    root = Path(__file__).resolve().parents[1]
    app = root / "pages/manage/app.js"
    index = (root / "pages/manage/index.html").read_text(encoding="utf-8")

    # 按钮紧跟在「复制选中」右侧，且仍在工具栏内。
    assert index.index('id="logs-copy"') < index.index('id="logs-export"')
    assert index.index('id="logs-export"') < index.index('id="logs-search"')
    assert ">导出选中</button>" in index

    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const elements = {};
const getEl = (id) => {
  if (!elements[id]) {
    elements[id] = {
      id, value: "", innerHTML: "", textContent: "", hidden: false, disabled: false,
      dataset: {}, attributes: {},
      setAttribute(k, v) { this.attributes[k] = String(v); },
      getAttribute(k) { return this.attributes[k] ?? null; },
      addEventListener() {},
    };
  }
  return elements[id];
};
// 记录真实调用到的下载参数，而不是猜测字符串。
const downloads = [];
const revoked = [];
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: getEl,
    createElement: () => ({
      href: "", download: "",
      click() { downloads.push({filename: this.download, href: this.href}); },
      remove() {},
    }),
    body: {append() {}},
  },
  Blob: class { constructor(parts, opts) { this.parts = parts; this.type = opts && opts.type; } },
  URL: {
    createObjectURL: (blob) => { context.__lastBlob = blob; return "blob:test/1"; },
    revokeObjectURL: (url) => revoked.push(url),
  },
  Intl, Date, Set, Map, console,
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout() {},
});
vm.runInContext(prefix, context);
vm.runInContext(`
state.logs.items = [
  {time: "2026-11-08T10:00:00+08:00", level: "INFO", message: "[超核签到] 第一条"},
  {time: "2026-11-08T10:05:00+08:00", level: "ERROR", message: "[超核签到] 第二条"},
  {time: "2026-11-08T10:06:00+08:00", level: "WARNING", message: "[超核签到] 未勾选"},
];
state.logs.query = "";
const keyOf = (row) => logKey(row);
state.logs.selected = new Set([keyOf(state.logs.items[0]), keyOf(state.logs.items[1])]);
renderLogs();
this.bothEnabled = $("logs-copy").disabled === false && $("logs-export").disabled === false;
state.logs.selected.clear();
renderLogs();
this.exportDisabledWhenEmpty = $("logs-export").disabled;
state.logs.selected = new Set([keyOf(state.logs.items[2])]);
renderLogs();
exportSelectedLogs();
this.toast = $("toast").textContent;
// 文件名按北京时间取名，与页面里显示的日志时间同一时区。
this.filenameNoon = logExportFilename(new Date("2026-11-08T13:11:03+08:00"));
// 16:05:09Z 已经是北京时间次日 00:05:09。
this.filenameMidnight = logExportFilename(new Date("2026-11-08T16:05:09Z"));
`, context);

// 导出按钮与「复制选中」同生共死：有勾选时都可用，清空后都禁用。
assert.equal(context.bothEnabled, true);
assert.equal(context.exportDisabledWhenEmpty, true);

// 只导出勾选的那一条，格式与「复制选中」一致，末尾补换行。
assert.equal(downloads.length, 1);
// 导出用的是当前时间，这里只校验文件名形状；具体时间在下面用固定时刻校验。
assert.match(downloads[0].filename, /^超核签到日志-\d{8}-\d{6}\.log$/);
assert.equal(downloads[0].href, "blob:test/1");
assert.equal(context.__lastBlob.parts[0], "2026-11-08T10:06:00+08:00 [WARNING] [超核签到] 未勾选\n");
assert.equal(context.__lastBlob.type, "text/plain;charset=utf-8");
assert.deepEqual(revoked, ["blob:test/1"]);
assert.equal(context.toast, "已导出 1 条日志");

// 文件名按北京时间取名，与页面里显示的日志时间同一时区。
assert.equal(context.filenameNoon, "超核签到日志-20261108-131103.log");
assert.equal(context.filenameMidnight, "超核签到日志-20261109-000509.log");
"""
    res = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr
