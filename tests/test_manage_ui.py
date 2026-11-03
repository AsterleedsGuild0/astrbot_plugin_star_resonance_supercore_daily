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
const member = {member_id: "fictional-captain", number: 1, qq: "1002", label: "青岚", group_label: "群中小岚", leader: true, points: 31, mapped: true, reminder_enabled: true, mapping_source: "auto", gift_status: "claimed", reward_claims: {"10": "claimed"}};
const team = {team_id: "local-sample", server_team_id: "server-sample", members: [member], points: 51, next_tier: 100};
this.memberHTML = memberRow(member, team);
this.caption = progressCaption(team);
this.unmappedHTML = memberRow({...member, member_id: "fictional-other", number: 2, label: "浮光", qq: null, leader: false, mapped: false, reminder_enabled: false, mapping_source: null, gift_status: "unknown", reward_claims: {}}, team);
state.mapping = {team: team.team_id, member: "fictional-other", loading: false, items: [{qq: "2003", label: "晨星"}]};
this.mappingHTML = mappingControl({...member, member_id: "fictional-other", number: 2, mapping_source: null}, team);
this.sourceNote = syncNote({...team, synced: {points: 51, at: "2026-11-08T09:00:00+08:00"}});
this.rewardHTML = renderTiles({...team, rewards: [{value: 10, name: "超元气甜品", quantity: 2, image: "data:image/jpeg;base64,YQ==", state: "reached", fill: 1, note: "已达成"}]});
this.rejectedRewardHTML = renderTiles({...team, rewards: [{image: "data:image/svg+xml;base64,YQ=="}]});
`, context);
for (const value of ["captain-crown", "队长", "青岚", "群中小岚", "31", "成行礼 · 已领取", "本人已领取 10 分档", "自动对应"]) assert(context.memberHTML.includes(value), value);
assert(!context.memberHTML.includes('data-action="map"'));
assert(!context.memberHTML.replace(/<[^>]*>/g, "").includes("1002"));
assert(context.unmappedHTML.includes("未对应 · 不会被 @"));
assert(context.unmappedHTML.includes("本人领取状态未知"));
assert(context.unmappedHTML.includes('data-member="fictional-other"'));
assert(context.mappingHTML.includes("序号 2 对应的群成员"));
assert(context.mappingHTML.includes('value="2003"'));
assert(!context.mappingHTML.replace(/<[^>]*>/g, "").includes("2003"));
assert(!context.caption.includes("全勤"));
assert(context.sourceNote.includes("活动服务器"));
assert(context.sourceNote.includes("09:00"));
assert(context.rewardHTML.includes('src="data:image/jpeg;base64,YQ=="'));
assert(context.rewardHTML.includes("超元气甜品"));
assert(!context.rejectedRewardHTML.includes("<img"));
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
    )
