"""Exercise personal cards and the shared claim handlers with fictional owners."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_personal_cards_shared_selection_and_owner_progress():
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const credentials = full.split("/* ------------------------------------------------------------------ 凭证 */")[1].split("async function loadCredentials(")[0];
const events = full.slice(full.indexOf('document.addEventListener("click", async'), full.indexOf('$("group-list").addEventListener'));
const handlers = [], elements = {}, posted = [], polled = [];
let resolvePost;
const timers = new Map();
let nextTimer = 0;
const context = vm.createContext({
  window: {matchMedia: () => ({matches: false}), AstrBotPluginPage: {
    apiGet: async (path, query) => { polled.push({path, query}); return {running: true, current: "paid_checkin", results: [{task: "daily_checkin", status: "already"}]}; },
    apiPost: (path, body) => { posted.push({path, body}); return new Promise(resolve => {resolvePost = resolve;}); },
  }},
  document: {documentElement: {dataset: {scheme: "light"}},
    getElementById: id => elements[id] ||= Object.assign(new EventTarget(), {
      innerHTML: "", textContent: "", hidden: false, dataset: {},
    }),
    addEventListener: (kind, fn) => { if (kind === "click") handlers.push(fn); },
    querySelector: () => null,
  },
  setTimeout: fn => { timers.set(++nextTimer, fn); return nextTimer; },
  clearTimeout: id => timers.delete(id), Intl, Date, Map, Set, URL, console,
});
vm.runInContext(prefix + "\n" + credentials, context);
vm.runInContext(`
state.overview = {
  bindings: [{platform_id: "bot", group_id: "100", group_name: "测试群", personal_members: [{
    owner_qq: "1234567890123456789012345678", notify_qq: "20001", label: '<玩家&"一>', avatar: '',
    team_name: '<游戏队>', team_id: 'server-team', last_used_at: '2026-11-07T08:00:00+08:00',
    failure_notify: false, has_usable_credential: true,
    today_claim: {status: 'already', at: '2026-11-08T08:00:00+08:00', gift_claimed_date: '11-08', tasks: [{task: 'daily_checkin', status: 'already'}, {task: 'paid_checkin', status: 'ineligible'}, {task: 'team_gift', status: 'already'}, {task: 'team_point_tiers', status: 'claimed'}], rewards: {gift: 'already', '10': 'claimed', '50': 'ineligible', '100': 'claimed'}},
  }, {owner_qq: '30001', notify_qq: '20002', label: '失效成员', team_id: 'server-team', has_usable_credential: false, today_claim: null}]}],
  now: '2026-11-07T08:00:00+08:00',
  teams: [], activity: {active: true, days_left: 20}, settings: {}, schedule: {},
  claim_tasks: [{id: 'daily_checkin', label: '每日签到', default: true}, {id: 'paid_checkin', label: '消费签到', default: false}, {id: 'team_gift', label: '小队成行礼', default: false}, {id: 'team_point_tiers', label: '小队积分档位奖励', default: false}],
};
this.owner = state.overview.bindings[0].personal_members[0].owner_qq;
syncCollapse();
renderTeams();
`, context);
let html = elements['teams-content'].innerHTML;
assert(html.includes('个人领取'));
assert(!html.includes('这个群还没有小队'));
assert(html.includes('class="group-stat"><span class="num">2</span> 人按个人领取'));
assert(!html.includes('<玩家'));
assert(html.includes('&lt;玩家&amp;&quot;一&gt;'));
assert(html.includes('&lt;游戏队&gt;'));
assert(html.includes('消费签到：未开启'));
assert(html.includes('本月奖励'));
assert(html.includes('已领取（11-08）'));
assert(html.includes('未开放（每月 8 日起）'));
assert(!html.includes('小队成行礼：'));
vm.runInContext(`
state.overview.fallback_claims = {[this.owner]: {day: '2026-11-09', tasks: [{task: 'daily_checkin', status: 'already'}, {task: 'team_gift', status: 'already'}, {task: 'team_point_tiers', status: 'already'}]}};
renderTeams();
`, context);
html = elements['teams-content'].innerHTML;
assert(html.includes('最近兜底 · 2026-11-09（北京时间）'));
assert(html.includes('<li>每日签到：今日已领</li>'));
assert(html.includes('<li>小队成行礼：此前已领</li>'));
assert(html.includes('<li>小队积分档位奖励：此前已领</li>'));
assert(!html.includes('小队成行礼：今日'));
assert(!html.includes('小队积分档位奖励：今日'));
assert(html.includes('class="personal-tier is-claimed" title="10 分档：已领取"'));
assert(html.includes('class="personal-tier is-unclaimed" title="50 分档：已达成未领取"'));
assert(html.includes('class="personal-tier is-claimed" title="100 分档：已领取"'));
assert(html.includes('class="personal-tier is-unreached" title="200 分档：未达成"'));
assert(html.includes('最近成功使用') && html.includes('2026-11-07 08:00'));
assert(html.includes('失败提醒') && html.includes('已关闭'));
assert(html.includes('data-goto="notifications"'));
assert(html.includes('无可用凭证') && html.includes('disabled>代领'));
assert(!html.includes('nk=' + context.owner));
assert(html.includes('nk=20001'));
assert.equal(vm.runInContext('state.collapsed.groups.size', context), 0);
assert.equal(vm.runInContext('state.collapsed.personal.has(personalKey(groupKey("bot", "100"), this.owner))', context), false);
assert.equal(vm.runInContext('state.collapsed.personal.has(personalKey(groupKey("bot", "100"), "30001"))', context), true);
assert(html.includes('aria-label="收起&lt;玩家&amp;&quot;一&gt;的个人领取"'));
vm.runInContext('async function loadOverview() {} function renderAll() { renderTeams(); }', context);
vm.runInContext(events, context);
const event = (action, task, owner = context.owner) => ({target: {
  dataset: {action, team: 'personal/' + owner, member: owner, task},
  classList: {contains: () => false}, closest() { return this; },
}});
(async () => {
  for (const fn of handlers) await fn(event('toggle-claim-menu'));
  for (const fn of handlers) await fn(event('toggle-claim-task', 'paid_checkin'));
  html = elements['teams-content'].innerHTML;
  assert(html.includes('每日签到 → 消费签到'));
  const pending = Promise.all(handlers.map(fn => fn(event('member-claim'))));
  const [timerId, tick] = timers.entries().next().value;
  timers.delete(timerId);
  await tick();
  assert.equal(posted[0].path, 'panel/personal/' + encodeURIComponent(context.owner) + '/claim');
  assert.deepEqual(JSON.parse(JSON.stringify(posted[0].body)), {tasks: ['daily_checkin', 'paid_checkin']});
  assert.deepEqual(JSON.parse(JSON.stringify(polled[0])), {path: 'panel/claim-progress', query: {owner_qq: context.owner}});
  html = elements['teams-content'].innerHTML;
  assert(html.includes('claim-status is-done') && html.includes('claim-status is-running'));
  resolvePost({results: [{task: 'daily_checkin', status: 'already', message: '今日已领'}, {task: 'paid_checkin', status: 'ineligible', message: '未达条件'}]});
  await pending;
  assert(elements['teams-content'].innerHTML.includes('claim-status is-warn'));
  assert.equal(vm.runInContext('state.claiming.size', context), 0);
  // Missing credentials and entries outside bound personal_members cannot dispatch.
  for (const fn of handlers) await fn(event('member-claim', null, '30001'));
  for (const fn of handlers) await fn(event('member-claim', null, 'unbound'));
  assert.equal(posted.length, 1);
  // URL-reserved characters remain data, never path separators.
  vm.runInContext(`state.overview.bindings[0].personal_members[0].owner_qq = 'owner/with?reserved';`, context);
  const safePending = Promise.all(handlers.map(fn => fn(event('member-claim', null, 'owner/with?reserved'))));
  assert.equal(posted[1].path, 'panel/personal/owner%2Fwith%3Freserved/claim');
  resolvePost({results: [{task: 'daily_checkin', status: 'claimed', message: '已领'}]});
  await safePending;
})().catch(error => { console.error(error); process.exit(1); });
'''
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
