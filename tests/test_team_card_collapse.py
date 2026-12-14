"""Exercise the team page's group, team and personal card interactions."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_group_team_and_personal_headers_are_independent_accessible_toggles():
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert/strict");
const source = fs.readFileSync(process.argv[1], "utf8");
const prefix = source.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const credentials = source.split("/* ------------------------------------------------------------------ 凭证 */")[1].split("async function loadCredentials(")[0];
const events = source.slice(source.indexOf('document.addEventListener("click", async'), source.indexOf('$("group-list").addEventListener'));
const elements = {}, handlers = [], focused = [];
const context = vm.createContext({
  window: {matchMedia: () => ({matches: false}), AstrBotPluginPage: {}},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    getElementById: id => elements[id] ||= Object.assign(new EventTarget(), {
      innerHTML: "", textContent: "", hidden: false, dataset: {},
    }),
    addEventListener: (kind, fn) => { if (kind === "click") handlers.push(fn); },
    querySelector: selector => ({focus: () => focused.push(selector)}),
  },
  Intl, Date, Map, Set, URL, console,
});
vm.runInContext(prefix + "\n" + credentials, context);
vm.runInContext(`
const team = (id, group) => ({team_id: id, name: id, group_id: group, platform_id: "bot",
  server_team_id: id, bound: true, day_index: 2, points: 1, done_today: 0, member_count: 0,
  members: [], rewards: [], gifts: []});
const personal = (id, label) => ({owner_qq: id, notify_qq: id, label,
  has_usable_credential: true, team_id: "official", team_name: "真实活动队伍", today_claim: null});
state.overview = {
  activity: {active: true, days_left: 20}, schedule: {}, settings: {},
  bindings: [
    {platform_id: "bot", group_id: "g1", group_name: "一群", personal_members: [personal("a", "小明"), personal("b", "<小红>")]},
    {platform_id: "bot", group_id: "g2", group_name: "二群", personal_members: [personal("a", "小明")]},
  ],
  teams: [team("t1", "g1"), team("t2", "g1")],
};
renderTeams();
this.group1 = groupKey("bot", "g1");
this.group2 = groupKey("bot", "g2");
this.p1 = personalKey(this.group1, "a");
this.p2 = personalKey(this.group1, "b");
this.p3 = personalKey(this.group2, "a");
`, context);
const html = () => elements["teams-content"].innerHTML;
const inState = (group, key) => vm.runInContext(`state.collapsed.${group}.has(${JSON.stringify(key)})`, context);
assert.notEqual(context.p1, context.p3, "personal state must be scoped to its group");
assert.equal((html().match(/data-action="toggle-group"/g) || []).length, 2);
assert.equal((html().match(/data-action="toggle-team"/g) || []).length, 2);
assert.equal((html().match(/data-action="toggle-personal"/g) || []).length, 3);
assert.equal((html().match(/<article class="team personal-card/g) || []).length, 3);
assert(html().includes("小明 · 个人领取") && html().includes("&lt;小红&gt; · 个人领取"));
assert(html().includes("活动小队：真实活动队伍"));
assert(html().includes('data-goto="notifications"') && html().includes('data-action="toggle-claim-menu"'));
for (const kind of ["group", "team", "personal"]) {
  const tags = [...html().matchAll(new RegExp(`<button class="[^"]*${kind}-toggle[^"]*"[^>]*>`, "g"))];
  assert(tags.length, `${kind} header is a native button`);
  assert(tags.every(([tag]) => tag.includes('aria-expanded=') && tag.includes('aria-controls=')));
  for (const [tag] of tags) {
    const id = tag.match(/aria-controls="([^"]+)"/)[1];
    assert.equal((html().match(new RegExp(`id="${id}"`, "g")) || []).length, 1);
  }
}
assert.equal(inState("groups", context.group1), false);
assert.equal(inState("groups", context.group2), true);
assert.equal(inState("teams", "t1"), false);
assert.equal(inState("teams", "t2"), true);
assert.equal(inState("personal", context.p1), true);
assert.equal(inState("personal", context.p2), true);
assert.equal(inState("personal", context.p3), true);
vm.runInContext(events, context);
const click = async (action, data = {}) => {
  const button = {dataset: {action, ...data}, classList: {contains: () => false}};
  const child = {closest: () => button};
  for (const fn of handlers) await fn({target: child});
};
(async () => {
  await click("toggle-personal", {personalKey: context.p1});
  assert.equal(inState("personal", context.p1), false);
  assert.equal(inState("personal", context.p2), true);
  assert.equal(inState("teams", "t1"), false);
  assert(focused.at(-1).includes('data-action="toggle-personal"'));
  await click("toggle-team", {teamKey: "t1"});
  assert.equal(inState("teams", "t1"), true);
  assert.equal(inState("personal", context.p1), false);
  await click("toggle-group", {groupKey: context.group1});
  await click("toggle-group", {groupKey: context.group1});
  assert.equal(inState("teams", "t1"), true, "reopening a group preserves its children's states");
  assert.equal(inState("personal", context.p1), false);
  await click("expand-all");
  assert.equal(inState("groups", context.group2), false);
  assert.equal(inState("teams", "t2"), false);
  assert.equal(inState("personal", context.p3), false);
  assert(elements["teams-expand-all"].disabled);
  await click("collapse-all");
  assert.equal(inState("groups", context.group1), true);
  assert.equal(inState("teams", "t1"), true);
  assert.equal(inState("personal", context.p1), true);
  assert.equal(inState("personal", context.p3), true);
  assert(elements["teams-collapse-all"].disabled);
  vm.runInContext(`state.overview.bindings[0].personal_members.push({owner_qq: 'new', label: '新成员'}); renderTeams();`, context);
  const newKey = vm.runInContext(`personalKey(groupKey('bot', 'g1'), 'new')`, context);
  assert.equal(inState("personal", newKey), true, "new personal cards default to collapsed");
})().catch(error => { console.error(error); process.exit(1); });
'''
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
