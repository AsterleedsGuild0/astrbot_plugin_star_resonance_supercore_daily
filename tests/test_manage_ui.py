"""Exercise shipped renderer functions with fictional data, without a browser."""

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
assert(context.memberHTML.includes('data-action="member-claim"') && visible(context.memberHTML).includes("签到"));
assert(!context.deltaHTML.includes('data-action="member-claim"'));
assert(!context.unmappedHTML.includes('data-action="member-claim"'));
assert(context.claimingSelfHTML.includes('disabled aria-busy="true"') && visible(context.claimingSelfHTML).includes("正在签到…"));
assert(context.claimingPeerHTML.includes('disabled aria-busy="true"'));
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
    )
