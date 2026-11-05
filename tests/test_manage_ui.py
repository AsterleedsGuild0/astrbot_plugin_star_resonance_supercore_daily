"""Exercise shipped renderer functions with fictional data, without a browser."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_reminder_time_controls_derive_claim_without_separate_claim_inputs():
    html = (Path(__file__).resolve().parents[1] / "pages/manage/index.html").read_text(encoding="utf-8")
    source = (Path(__file__).resolve().parents[1] / "pages/manage/app.js").read_text(encoding="utf-8")
    for element in ("claim-time-list", "claim-time-input", "claim-time-add"):
        assert f'id="{element}"' not in html
    assert "claim_times" not in source
    assert 'value <= "00:10"' in source
    assert 'id="time-list"' in html and "reminder_times: state.times" in source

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
const member = {member_id: "fictional-captain", number: 1, qq: "1002", label: "青岚", group_label: "群中小岚", group_avatar: "https://example.invalid/group.jpg", activity_avatar: "https://example.invalid/activity.jpg", leader: true, points: 31, mapped: true, reminder_enabled: true, checkin_status: "done", source: "server", source_label: "官方记录", mapping_source: "auto", gift_status: "claimed", reward_claims: {"10": "claimed"}};
const team = {team_id: "local-sample", server_team_id: "server-sample", members: [member], points: 51, next_tier: 100, bound: true, enabled: true, done_today: 1, member_count: 1};
this.memberHTML = memberRow(member, team);
this.deltaHTML = memberRow({...member, source: "delta", source_label: "积分推算", checkin_status: "pending", has_credential: false, has_usable_credential: false}, team);
this.selfHTML = memberRow({...member, source: "self", source_label: "", has_credential: false, has_usable_credential: false}, team);
this.adminHTML = memberRow({...member, source: "admin", source_label: "", has_credential: false, has_usable_credential: false}, team);
this.caption = progressCaption(team);
const pendingMember = {...member, member_id: "fictional-pending", number: 2, qq: "1003", label: "晚星", group_label: "群中晚星", leader: false, points: 20, gift_status: "pending", reward_claims: {"10": "unclaimed", "50": "unclaimed", "100": "unclaimed"}};
const unmapped = {...member, member_id: "fictional-other", number: 3, label: "浮光", qq: null, leader: false, mapped: false, reminder_enabled: false, has_credential: false, has_usable_credential: false, checkin_status: "unknown", mapping_source: null, gift_status: "unknown", reward_claims: {}};
this.unmappedHTML = memberRow(unmapped, team);
this.giftHTML = renderGifts({...team, members: [member, pendingMember, unmapped], gifts: [
  {name: "超元气甜品", quantity: 2, image: "data:image/jpeg;base64,YQ=="},
  {name: "绑定蔷薇宝石", quantity: 66, image: "data:image/jpeg;base64,Yw=="},
  {name: "家园币袋子", quantity: 10, image: "data:image/jpeg;base64,ZA=="},
]});
this.fallbackHTML = memberRow({...member, group_label: ""}, team);
this.manualHTML = memberRow({...member, done: true}, {...team, server_team_id: null});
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
assert(context.claimingSelfHTML.includes("disabled") && context.claimingPeerHTML.includes("disabled"));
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


def test_dropdown_hosts_are_not_clipped_by_card_overflow():
    """Cards that host a dropdown must not clip the popup at their edge."""
    root = Path(__file__).resolve().parents[1] / "pages/manage/style.css"
    style = root.read_text(encoding="utf-8")

    def rules(selector):
        return [
            body
            for found, body in re.findall(r"([^{}]+)\{([^{}]*)\}", style)
            if any(part.strip() == selector for part in found.split(","))
        ]

    # The sign-in picker lives in a team card; the theme selects live in settings.
    for selector in (".team", ".settings"):
        declarations = [decl.strip() for body in rules(selector) for decl in body.split(";")]
        assert not any(
            item == "overflow: hidden" or item.startswith("overflow:")
            and item.split(":", 1)[1].strip() == "hidden"
            for item in declarations
        ), f"{selector} must not set overflow: hidden around a dropdown"
    # The popups still need to sit above neighbouring cards.
    claim_menu = " ".join(rules(".claim-menu"))
    assert "z-index" in claim_menu and "position: absolute" in claim_menu
    assert "z-index" in " ".join(rules(".select-menu"))


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_claim_task_picker_defaults_orders_and_posts_selected_tasks():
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
state.overview = {
  activity: {active: true, days_left: 22},
  schedule: {},
  claim_tasks: [
    {id: "daily_checkin", label: "每日签到", note: "默认", default: true},
    {id: "paid_checkin", label: "消费签到", note: "当天消费满 10 元才可领", default: false},
    {id: "daily_login_reward", label: "每日登录礼", note: "超核专属", default: false},
  ],
};
const member = {member_id: "m-1", number: 1, qq: "1002", label: "青岚", leader: false, points: 5, mapped: true, reminder_enabled: true, checkin_status: "pending", source: "server", source_label: "官方记录", has_usable_credential: true};
const team = {team_id: "t-1", server_team_id: "s-1", members: [member], points: 5, bound: true, member_count: 1};
this.defaultSelection = claimSelection(member, team);
state.claimOpen = "t-1:m-1";
this.openHTML = claimTaskPicker(member, team);
state.claimTasks.set("t-1:m-1", ["daily_login_reward", "daily_checkin"]);
this.orderedHTML = claimTaskPicker(member, team);
state.claimTasks.set("t-1:m-1", []);
this.emptyHTML = claimTaskPicker(member, team);
`, context);
const visible = (html) => html.replace(/<[^>]*>/g, "");
// Default selection is exactly the daily sign-in.
assert.deepEqual(Array.from(context.defaultSelection), ["daily_checkin"]);
// The open panel is a multi-select listbox with one item selected by default.
assert(context.openHTML.includes('role="listbox"') && context.openHTML.includes('aria-multiselectable="true"'));
assert.equal((context.openHTML.match(/aria-selected="true"/g) || []).length, 1);
assert(context.openHTML.includes('data-task="daily_checkin"'));
assert(visible(context.openHTML).includes("每日签到") && visible(context.openHTML).includes("超核专属"));
assert(visible(context.openHTML).includes("按勾选顺序执行，任务间隔 1 秒"));
// Selection order drives the summary arrow and the 1/2 order badges.
assert(visible(context.orderedHTML).includes("每日登录礼 → 每日签到"));
const optionBlocks = Array.from(context.orderedHTML.matchAll(/<li>(<button[^>]*>[\s\S]*?)<\/li>/g)).map((m) => m[1]);
const badgeOf = (id) => {
  const block = optionBlocks.find((html) => html.includes(`data-task="${id}"`));
  const badge = block && block.match(/<span class="claim-order"[^>]*>(\d+)</);
  return badge ? badge[1] : null;
};
assert.equal(badgeOf("daily_login_reward"), "1");
assert.equal(badgeOf("daily_checkin"), "2");
assert.equal(badgeOf("paid_checkin"), null);
// Nothing selected disables execution.
assert(visible(context.emptyHTML).includes("请选择任务"));
assert(/data-action="member-claim"[^>]*disabled/.test(context.emptyHTML));
assert(!/data-action="member-claim"[^>]*disabled/.test(context.openHTML));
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
const credPart = full.split("/* ------------------------------------------------------------------ 凭证 */")[1].split("async function loadCredentials()")[0];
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
    getElementById: (id) => elements[id]
      || {hidden: false, textContent: "", innerHTML: "", setAttribute() {}},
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
setAllCollapsed(true);
renderTeams();
this.shutHTML = $("teams-content").innerHTML;
setAllCollapsed(false);
renderTeams();
this.openHTML = $("teams-content").innerHTML;
`, context);
const groupCollapsed = (html) => (html.match(/<section class="group[^"]*is-collapsed/g) || []).length;
const teamCollapsed = (html) => (html.match(/<article class="team[^"]*is-collapsed/g) || []).length;
// 首屏只展开第一个群的第一支小队。
assert.equal(groupCollapsed(context.defaultHTML), 1);
assert.equal(teamCollapsed(context.defaultHTML), 2);
assert(/<article class="team[^"]*"[^>]*data-team="t1"/.test(context.defaultHTML));
assert(!/is-collapsed[^"]*"[^>]*data-team="t1"/.test(context.defaultHTML));
// 群和小队各自都有右上角折叠按钮，且都绑定到自己的内容容器。
assert.equal((context.defaultHTML.match(/data-action="toggle-group"/g) || []).length, 2);
assert.equal((context.defaultHTML.match(/data-action="toggle-team"/g) || []).length, 3);
assert.equal((context.defaultHTML.match(/class="group-collapse" id="[^"]+"/g) || []).length, 2);
assert.equal((context.defaultHTML.match(/class="team-collapse" id="[^"]+"/g) || []).length, 3);
assert.equal((context.defaultHTML.match(/aria-controls="group-body-[^"]+"/g) || []).length, 2);
assert.equal((context.defaultHTML.match(/aria-controls="team-body-[^"]+"/g) || []).length, 3);
// 折叠状态通过 aria-expanded 表达，折叠的正文加 hidden。
assert.equal((context.defaultHTML.match(/class="collapse-toggle"[^>]*aria-expanded="false"/g) || []).length, 3);
assert.equal((context.defaultHTML.match(/class="collapse-toggle"[^>]*aria-expanded="true"/g) || []).length, 2);
assert.equal((context.defaultHTML.match(/class="group-collapse" id="[^"]+" hidden/g) || []).length, 1);
assert.equal((context.defaultHTML.match(/class="team-collapse" id="[^"]+" hidden/g) || []).length, 2);
// 一键折叠/展开覆盖所有群和小队。
assert.equal(groupCollapsed(context.shutHTML), 2);
assert.equal(teamCollapsed(context.shutHTML), 3);
assert.equal(groupCollapsed(context.openHTML), 0);
assert.equal(teamCollapsed(context.openHTML), 0);
// 已经全部展开或全部折叠时，对应按钮禁用。
assert(!/data-action="expand-all" disabled/.test(context.defaultHTML));
assert(!/data-action="collapse-all" disabled/.test(context.defaultHTML));
assert(/data-action="expand-all" disabled/.test(context.openHTML));
assert(/data-action="collapse-all" disabled/.test(context.shutHTML));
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
def test_group_header_is_a_card_with_stats_next_to_the_collapse_toggle():
    """群头部是卡片：统计信息与折叠按钮同排，避免按钮孤零零贴在最右边。"""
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
// 统计在群头部卡片内，并且排在折叠按钮之前。
assert(head.includes('class="group-stats"'));
assert(head.indexOf('class="group-stats"') < head.indexOf('class="collapse-toggle"'));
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
const orphanHead = context.orphanHTML.match(/<header class="group-head">[\s\S]*?<\/header>(?=[\s\S]*group-orphans)/)
  || context.orphanHTML.match(/<section class="group group-orphans[\s\S]*?<\/header>/);
assert(/class="group-stats"/.test(context.orphanHTML));
assert(/class="collapse-toggle"/.test(context.orphanHTML));
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_collapse_toggle_does_not_clip_team_card_dropdowns():
    """折叠样式不得给卡片加 overflow: hidden，否则签到下拉会被裁切。"""
    style = (Path(__file__).resolve().parents[1] / "pages/manage/style.css").read_text(encoding="utf-8")
    blocks = re.findall(r"([^{}]*is-collapsed[^{}]*)\{([^{}]*)\}", style)
    assert blocks, "collapse styles should exist"
    for selector, body in blocks:
        assert "overflow: hidden" not in body, selector
