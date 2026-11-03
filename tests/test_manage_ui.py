"""Exercise shipped renderer functions with fictional data, without a browser."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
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
const member = {member_id: "fictional-captain", number: 1, qq: "1002", label: "青岚", group_label: "群中小岚", group_avatar: "https://example.invalid/group.jpg", activity_avatar: "https://example.invalid/activity.jpg", leader: true, points: 31, mapped: true, reminder_enabled: true, mapping_source: "auto", gift_status: "claimed", reward_claims: {"10": "claimed"}};
const team = {team_id: "local-sample", server_team_id: "server-sample", members: [member], points: 51, next_tier: 100};
this.memberHTML = memberRow(member, team);
this.caption = progressCaption(team);
this.unmappedHTML = memberRow({...member, member_id: "fictional-other", number: 2, label: "浮光", qq: null, leader: false, mapped: false, reminder_enabled: false, mapping_source: null, gift_status: "unknown", reward_claims: {}}, team);
this.fallbackHTML = memberRow({...member, group_label: ""}, team);
this.manualHTML = memberRow({...member, done: true}, {...team, server_team_id: null});
this.optedOutHTML = memberRow({...member, reminder_enabled: false}, team);
state.mapping = {team: team.team_id, member: "fictional-other", loading: false, items: [{qq: "2003", label: "晨星"}]};
this.mappingHTML = mappingControl({...member, member_id: "fictional-other", number: 2, mapping_source: null}, team);
this.sourceNote = syncNote({...team, synced: {points: 51, at: "2026-11-08T09:00:00+08:00"}});
this.rewardHTML = renderTiles({...team, rewards: [
  {value: 10, name: "超元气甜品", quantity: 2, image: "data:image/jpeg;base64,YQ==", state: "reached", fill: 1, note: "已达成"},
  {value: 50, name: "染色材料盒", quantity: 2, image: "data:image/jpeg;base64,Yg==", state: "reached", fill: 1, note: "已达成"},
  {value: 100, name: "绑定蔷薇宝石", quantity: 150, image: "data:image/jpeg;base64,Yw==", state: "current", fill: 0.02, note: "51/100"},
  {value: 200, name: "绑定蔷薇宝石", quantity: 200, image: "data:image/jpeg;base64,Yw==", state: "locked", fill: 0, note: "差 149"},
  {value: 300, name: "绑定蔷薇宝石", quantity: 250, image: "data:image/jpeg;base64,Yw==", state: "locked", fill: 0, note: "差 249"},
]});
this.rejectedRewardHTML = renderTiles({...team, rewards: [{image: "data:image/svg+xml;base64,YQ=="}]});
`, context);
const visible = (html) => html.replace(/<[^>]*>/g, "");
for (const value of ["captain-crown", "队长", "群中小岚", "31", "成行礼 · 已领取", "本人已领取 10 分档", "自动对应"]) assert(context.memberHTML.includes(value), value);
assert(visible(context.memberHTML).includes("1. 群中小岚"));
assert(!visible(context.memberHTML).includes("青岚"), "activity nickname must not duplicate the primary identity");
assert(context.memberHTML.includes("活动昵称：青岚"));
assert(context.memberHTML.indexOf('src="https://example.invalid/group.jpg"') < context.memberHTML.indexOf('src="https://example.invalid/activity.jpg"'));
assert(!context.memberHTML.includes('data-action="map"'));
assert(!visible(context.memberHTML).includes("1002"));
assert(!visible(context.memberHTML).includes("QQ"));
assert(visible(context.unmappedHTML).includes("2. 浮光"));
assert(!visible(context.unmappedHTML).includes("群中小岚"));
assert(context.unmappedHTML.includes("未对应"));
assert(context.unmappedHTML.includes("不提醒"));
assert(context.unmappedHTML.includes("本人领取状态未知"));
assert(!context.unmappedHTML.includes('src="https://example.invalid/group.jpg"'));
assert(visible(context.fallbackHTML).includes("1. 群成员"));
assert(visible(context.manualHTML).includes("青岚"));
assert(visible(context.manualHTML).includes("已签"));
assert(visible(context.optedOutHTML).includes("提醒已退出"));
assert(context.unmappedHTML.includes('data-member="fictional-other"'));
assert(context.mappingHTML.includes("序号 2 对应的群成员"));
assert(context.mappingHTML.includes('value="2003"'));
assert(!context.mappingHTML.replace(/<[^>]*>/g, "").includes("2003"));
assert(!context.caption.includes("全勤"));
assert(context.sourceNote.includes("活动服务器"));
assert(context.sourceNote.includes("09:00"));
assert.equal((context.rewardHTML.match(/class="reward-group"/g) || []).length, 3);
assert.equal((context.rewardHTML.match(/<img /g) || []).length, 3);
assert.equal((context.rewardHTML.match(/src="data:image\/jpeg;base64,Yw=="/g) || []).length, 1);
for (const name of ["超元气甜品", "染色材料盒", "绑定蔷薇宝石"]) assert(visible(context.rewardHTML).includes(name));
const levels = Array.from(context.rewardHTML.matchAll(/<li class="reward-level is-([^"]+)"[^>]*>([\s\S]*?)<\/li>/g));
assert.deepEqual(levels.map((match) => match[1]), ["reached", "reached", "current", "locked", "locked"]);
for (const [index, threshold, quantity, note] of [[0, 10, 2, "已达成"], [1, 50, 2, "已达成"], [2, 100, 150, "51/100"], [3, 200, 200, "差 149"], [4, 300, 250, "差 249"]]) {
  const text = visible(levels[index][2]);
  assert(text.includes(threshold + " 分"));
  assert(text.includes("× " + quantity));
  assert(text.includes(note));
}
assert(visible(context.rewardHTML).includes("积分达成不等于本人已领取"));
assert(!context.rejectedRewardHTML.includes("<img"));
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
    )
