"""One display home per activity account; personal claim permissions stay intact."""

import shutil
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="Node.js exercises the shipped UI")

SETUP = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert/strict");
const source = fs.readFileSync(process.argv[1], "utf8");
const prefix = source.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const credentials = source.split("/* ------------------------------------------------------------------ 凭证 */")[1].split("async function loadCredentials(")[0];
const events = source.slice(source.indexOf('document.addEventListener("click", async'), source.indexOf('$("group-list").addEventListener'));
const elements = {}, handlers = [], posted = [];
let resolvePost;
const context = vm.createContext({
  window: {matchMedia: () => ({matches: false}), AstrBotPluginPage: {
    apiPost: (path, body) => { posted.push({path, body}); return new Promise(resolve => {resolvePost = resolve;}); },
  }},
  document: {documentElement: {dataset: {scheme: "light"}},
    getElementById: id => elements[id] ||= {innerHTML: "", textContent: "", hidden: false, dataset: {}, addEventListener() {}},
    addEventListener: (kind, fn) => { if (kind === "click") handlers.push(fn); },
    querySelector: () => null,
  },
  setTimeout: () => 1, clearTimeout() {}, Intl, Date, Map, Set, URL, console,
});
vm.runInContext(prefix + "\n" + credentials, context);
vm.runInContext(`
const owner = {owner_qq: "990111001", notify_qq: "990111001", label: "虚构归队成员",
  team_id: "71001", team_name: "虚构活动队", has_usable_credential: true, claim_mode: "personal",
  today_claim: {status: "already", tasks: [{task: "daily_checkin", status: "already"}]}};
const peer = {...owner, owner_qq: "990111003", label: "虚构另一账号"};
const mate = {member_id: "401", uid: owner.owner_qq, qq: owner.notify_qq,
  label: owner.label, group_label: owner.label, mapped: true, leader: true, number: 1,
  points: 5, done: false, checkin_status: "pending", has_usable_credential: true,
  reminder_enabled: false, reward_claims: {}};
const team = {team_id: "t1", server_team_id: "71001", platform_id: "bot", group_id: "123456",
  bound: true, name: "虚构活动队", members: [mate], member_count: 1, done_today: 0,
  day_index: 1, points: 5, rewards: [], gifts: []};
const binding = {platform_id: "bot", group_id: "123456", group_name: "虚构队伍群", personal_members: [owner, peer]};
state.overview = {teams: [team], bindings: [binding], settings: {}, schedule: {},
  activity: {active: true, days_left: 20}, now: "2026-11-08T10:00:00+08:00",
  claim_tasks: [{id: "daily_checkin", label: "每日签到", default: true}]};
`, context);
const html = () => elements["teams-content"].innerHTML;
'''


@pytest.mark.parametrize("case,hidden", [
    ("same_group", True), ("cross_group", True), ("numeric_team_id", True),
    ("wechat", True), ("collecting", True), ("awaiting_confirmation", True),
    ("different_team", False), ("other_bot", False), ("no_team", False),
    ("orphan", False), ("manual_team", False), ("missing_uid", False),
])
def test_one_display_home_without_hiding_unrelated_accounts(case, hidden):
    script = SETUP + r'''
const scenario = process.argv[2], hidden = process.argv[3] === "true";
context.scenario = scenario;
vm.runInContext(`
if (scenario === "cross_group") {
  binding.personal_members = [];
  state.overview.bindings.push({...binding, group_id: "222222", group_name: "虚构来源群", personal_members: [owner, peer]});
} else if (scenario === "numeric_team_id") {
  owner.team_id = 71001;
} else if (scenario === "wechat") {
  owner.owner_qq = mate.uid = "1234567890123456789012345678";
} else if (scenario === "collecting" || scenario === "awaiting_confirmation") {
  team.formation_state = scenario;
  team.formation_label = scenario === "collecting" ? "集结中 1/5" : "已满员，等待队长开队";
} else if (scenario === "different_team") {
  owner.team_id = "71002";
} else if (scenario === "other_bot") {
  team.platform_id = "other-bot";
  state.overview.bindings.push({...binding, platform_id: "other-bot", personal_members: []});
} else if (scenario === "no_team") {
  owner.team_id = null;
  owner.claim_mode = "no_team";
} else if (scenario === "orphan") {
  team.bound = false;
  team.group_id = "333333";
} else if (scenario === "manual_team") {
  team.server_team_id = null;
} else if (scenario === "missing_uid") {
  delete mate.uid;
}
renderTeams();
`, context);
assert.equal(html().includes("虚构归队成员 · 个人领取"), !hidden);
assert(html().includes("虚构另一账号 · 个人领取"), "A second account sharing the QQ must stay visible");
assert.equal((html().match(/class="team personal-card/g) || []).length, hidden ? 1 : 2);
assert(elements["teams-summary"].innerHTML.includes(`<span class="num">${hidden ? 1 : 2}</span> 人按个人领取`));
// Reclassification is reversible; no server data or account record was deleted.
if (hidden) {
  vm.runInContext('state.overview.teams = []; renderTeams();', context);
  assert(html().includes("虚构归队成员 · 个人领取"));
}
'''
    subprocess.run([NODE, "-e", script, str(APP), case, str(hidden).lower()],
                   check=True, capture_output=True, text=True, encoding="utf-8", timeout=10)


def test_hidden_personal_card_keeps_original_claim_picker_and_progress_in_team_row():
    script = SETUP + r'''
vm.runInContext(`
owner.owner_qq = mate.uid = "1234567890123456789012345678";
binding.personal_members = [];
state.overview.bindings.push({...binding, group_id: "222222", personal_members: [owner]});
async function loadOverview() {}
function renderAll() { renderTeams(); }
renderTeams();
`, context);
vm.runInContext(events, context);
assert(!html().includes('class="team personal-card'));
const button = html().match(/<button[^>]*data-action="toggle-claim-menu"[^>]*>/)[0];
const target = {
  team: button.match(/data-team="([^"]+)"/)[1],
  member: button.match(/data-member="([^"]+)"/)[1],
};
assert.equal(target.team, "personal/1234567890123456789012345678");
assert.equal(target.member, "1234567890123456789012345678");
const click = action => Promise.all(handlers.map(fn => fn({target: {
  dataset: {...target, action}, classList: {contains: () => false}, closest() { return this; },
}})));
(async () => {
  await click("toggle-claim-menu");
  const pending = click("member-claim");
  assert(html().includes("执行中…"));
  assert(!html().includes('class="team personal-card'));
  assert.equal(posted.length, 1);
  assert.equal(posted[0].path, "panel/personal/1234567890123456789012345678/claim");
  assert.deepEqual(JSON.parse(JSON.stringify(posted[0].body)), {tasks: ["daily_checkin"]});
  resolvePost({results: [{task: "daily_checkin", status: "already", message: "今日已领"}]});
  await pending;
  assert(html().includes("执行完成"));
  assert(!html().includes('class="team personal-card'));
})().catch(error => { console.error(error); process.exit(1); });
'''
    subprocess.run([NODE, "-e", script, str(APP)], check=True, capture_output=True,
                   text=True, encoding="utf-8", timeout=10)
