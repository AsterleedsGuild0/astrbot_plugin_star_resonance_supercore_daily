"""管理页搜索框与通知成员卡片折叠：小队、凭证、通知三个页面的筛选行为。

搜索都在浏览器里按已加载的数据过滤，不新增后端参数；这里用 Node 跑真实的
渲染函数，确认输入关键词后只剩匹配的卡片，并给出「没有匹配」的空态。
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "pages/manage/app.js"
INDEX = ROOT / "pages/manage/index.html"
CSS = ROOT / "pages/manage/style.css"

HARNESS = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const bindingPart = full.split("/* ------------------------------------------------------------------ 绑定 */")[1]
  .split("/* ------------------------------------------------------------------ 凭证 */")[0];
const credentialPart = full.split("/* ------------------------------------------------------------------ 凭证 */")[1]
  .split("async function loadCredentials(")[0];
const notifyPart = full.split("/* ------------------------------------------------------------------ 通知（#40） */")[1]
  .split("/* ------------------------------------------------------------------ 设置控件 */")[0];
const elements = {}, listeners = {}, focused = [];
function element(id) {
  return elements[id] ||= {
    id, value: "", innerHTML: "", hidden: false, textContent: "", disabled: false,
    dataset: {},
    setAttribute() {}, getAttribute() { return null; },
    querySelector(selector) {
      return selector === "[data-action]" ? null : {focus() { focused.push(selector); }};
    },
    querySelectorAll() { return []; },
    addEventListener(type, fn) { listeners[`${id}:${type}`] = fn; },
    contains() { return false; },
  };
}
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false}), addEventListener() {}},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    activeElement: null,
    getElementById: element,
    querySelectorAll: () => [], querySelector: () => null,
  },
  Intl, Date, Set, Map, URL, console, encodeURIComponent,
  setTimeout: () => 0, clearTimeout() {},
});
vm.runInContext(prefix + "\n" + bindingPart + "\n" + credentialPart + "\n" + notifyPart, context);
// 测试主体在 vm 里执行，所以断言与取元素的快捷方式要一起注入。
Object.assign(context, {
  assert,
  $: (id) => elements[id] || element(id),
  focused,
  // 触发某个已注册的事件委托（如 "notify-content:input"）。
  fire: (key, event) => listeners[key](event),
  // 卡片头部按钮的点击：模拟真实的 closest("[data-action]") 委托。
  clickToggle: (qq, platform = "bot") => listeners["panel-notifications:click"]({
    target: {closest: (selector) => selector === "[data-action]"
      ? {dataset: {action: "notify-edit-person", qq, platform}} : null},
    detail: 1,
  }),
});
'''


def run_node(body):
    script = HARNESS + "Promise.resolve(vm.runInContext(" + repr_js(body) + ", context)).catch((error) => { console.error(error); process.exitCode = 1; });"
    result = subprocess.run(
        [shutil.which("node") or "node", "-e", script, str(APP)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, result.stderr


def repr_js(body):
    """把测试主体包成一个 JS 字符串字面量，交给 vm.runInContext 执行。

    主体里要用 `notifications` / `state` 这些在 vm 上下文里定义的变量，
    所以不能用普通字符串拼接，也不能依赖宿主作用域。
    """
    return "`" + body.replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${") + "`"


def test_search_bars_reuse_the_binding_page_control():
    """三处搜索框都用绑定页那套 `.search` 控件，并各自带说明文字。"""
    index = INDEX.read_text(encoding="utf-8")
    app = APP.read_text(encoding="utf-8")
    # 小队与凭证页的搜索框写在静态 HTML 里。
    for input_id, label in [
        ("teams-search", "搜索群名或群号"),
        ("credentials-search", "搜索用户名或 QQ/微信号"),
    ]:
        assert f'id="{input_id}"' in index
        # 每个输入框都在 .search 里，且带可读的标签，不只靠 placeholder。
        block = index.split(f'id="{input_id}"')[0].rsplit('<label class="search">', 1)[1]
        assert label in block
        assert '<svg viewBox="0 0 24 24" aria-hidden="true">' in block
    # 通知页的搜索框跟着「群设置优先」那一行一起渲染，同样复用 .search 控件。
    assert '<div class="search-bar notify-search-bar" id="notify-search-bar" hidden>' in app
    notify_block = app.split('<div class="search-bar notify-search-bar"', 1)[1].split('id="notify-search"', 1)[0]
    assert 'class="search"' in notify_block
    assert "搜索群名或群号" in notify_block
    assert '<svg viewBox="0 0 24 24" aria-hidden="true">' in notify_block
    # 搜索条初始隐藏，等有数据再显示，避免空页面出现无用输入框。
    for bar_id in ("teams-search-bar", "credentials-search-bar"):
        # 取整个 <div ...> 开标签，id 与 hidden 的先后顺序不影响判断。
        before, after = index.split(f'id="{bar_id}"', 1)
        tag = before.rsplit("<div", 1)[1] + after.split(">", 1)[0]
        assert "hidden" in tag
    # 通知页的搜索框跟着「群设置优先」那一行渲染，初始隐藏由 JS 控制。
    assert 'id="notify-search-bar"' not in index
    # 「群设置优先」那一行是 680px switcher 的兄弟节点：先关掉 switcher 再开这一行，
    # 它才能撑满面板宽度，把搜索框送到屏幕最右侧。若被塞进 switcher 里，开合标签会差 1。
    switcher_at = app.index('<div class="notify-view-switcher">')
    priority_at = app.index('<div class="notify-view-priority-row">')
    assert switcher_at < priority_at
    segment = app[switcher_at:priority_at]
    assert segment.count("<div") - segment.count("</div>") == 0

    css = CSS.read_text(encoding="utf-8")
    # 页面级搜索条仍然靠右；小队页把它塞进工具栏，通知页塞进「群设置优先」那一行。
    bar = css.split("\n.search-bar {", 1)[1].split("}", 1)[0]
    assert "justify-content: flex-end" in bar
    # 复用同一套 .search 尺寸，窄屏铺满。
    assert "width: min(320px, 100%)" in css.split("\n.search-bar .search {", 1)[1].split("}", 1)[0]
    assert "@media (max-width: 720px)" in css


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_teams_page_filters_group_cards_by_name_or_group_id():
    run_node(r'''
const team = (id, group) => ({team_id: id, name: id, group_id: group, platform_id: "bot",
  server_team_id: id, bound: true, day_index: 2, points: 1, done_today: 0, member_count: 0,
  members: [], rewards: [], gifts: []});
state.overview = {
  activity: {active: true, days_left: 20}, schedule: {}, settings: {},
  bindings: [
    {platform_id: "bot", group_id: "g1", group_name: "示例一群"},
    {platform_id: "bot", group_id: "g2", group_name: "示例二群"},
  ],
  teams: [team("t1", "g1"), team("t2", "g2")],
};
const cards = () => ($("teams-content").innerHTML.match(/data-action="toggle-group"/g) || []).length;
renderTeams();
assert.equal(cards(), 2);
assert.equal($("teams-search-bar").hidden, false);
state.teamSearch = "二群";
renderTeams();
assert.equal(cards(), 1);
assert($("teams-content").innerHTML.includes("示例二群"));
assert(!$("teams-content").innerHTML.includes("示例一群"));
// 群号也能搜，不用记住群名。
state.teamSearch = "g1";
renderTeams();
assert.equal(cards(), 1);
assert($("teams-content").innerHTML.includes("示例一群"));
// 搜索时提示命中数量，但仍然显示总群数。
state.teamSearch = "二群";
renderTeams();
assert($("teams-hint").innerHTML.includes('匹配 <span class="num">1</span>/<span class="num">2</span> 个群'));
state.teamSearch = "没有这个群";
renderTeams();
assert.equal(cards(), 0);
assert($("teams-content").innerHTML.includes("没有匹配“没有这个群”的群"));
// 清空后恢复全部卡片。
state.teamSearch = "";
renderTeams();
assert.equal(cards(), 2);
// 没有任何绑定时不显示搜索框。
state.overview.bindings = [];
renderTeams();
assert.equal($("teams-search-bar").hidden, true);
''')


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_team_move_retries_only_overview_after_the_move_is_confirmed():
    run_node(r'''
(async () => {
  const team = {team_id: "local/team-1", name: "示例队伍", group_id: "10001", platform_id: "bot",
    server_team_id: "team-1", bound: true, day_index: 2, points: 1, done_today: 0, member_count: 0,
    members: [], rewards: [], gifts: []};
  const bindings = [
    {platform_id: "bot", group_id: "10001", group_name: "原登记群"},
    {platform_id: "bot", group_id: "10002", group_name: "新登记群"},
    {platform_id: "other-bot", group_id: "10003", group_name: "其他 Bot 的群"},
  ];
  state.overview = {activity: {active: true, days_left: 20}, schedule: {}, settings: {}, bindings, teams: [team]};
  const content = () => $("teams-content").innerHTML;
  state.teamSearch = $("teams-search").value = "原登记群";
  renderTeams();
  assert(state.collapsed.groups.has("bot/10002"));
  openTeamMove(team.team_id);
  let options = content().match(/<option\b[^>]*>[^<]+<\/option>/g);
  assert.deepEqual(options, [
    '<option value="" disabled selected>选择新登记群</option>',
    '<option value="10002">新登记群（10002）</option>',
  ]);
  assert(focused.at(-1).endsWith(".team-move-form select"));
  cancelTeamMove();
  assert(!content().includes("确认迁移"));
  assert(focused.at(-1).endsWith('[data-action="open-team-move"]'));

  const posts = [];
  let reads = 0;
  let failFirst;
  bridge.apiPost = (path, body) => {
    posts.push(JSON.stringify([path, body]));
    if (posts.length === 1) return new Promise((resolve, reject) => { failFirst = reject; });
    return Promise.resolve({moved: true});
  };
  bridge.apiGet = async (path) => {
    assert.equal(path, "panel/overview");
    if (++reads === 1) throw new Error("网络不可用");
    return {...state.overview, teams: [{...team, group_id: "10002"}]};
  };
  openTeamMove(team.team_id);
  const form = {dataset: {team: team.team_id}, elements: {group_id: {value: "10002"}}};
  const pending = saveTeamMove(form);
  await saveTeamMove(form);
  assert.equal(posts.length, 1);
  assert(content().includes("正在迁移"));
  failFirst(new Error("目标群已退出"));
  await pending;
  assert(content().includes("目标群已退出"));
  assert(content().includes('value="10002" selected'));
  assert.equal(reads, 0);

  await saveTeamMove(form);
  assert.deepEqual(posts.map((entry) => JSON.parse(entry)), [
    ["panel/teams/local%2Fteam-1/group", {from_group_id: "10001", group_id: "10002"}],
    ["panel/teams/local%2Fteam-1/group", {from_group_id: "10001", group_id: "10002"}],
  ]);
  assert(content().includes("已迁移，但未能刷新小队列表"));
  assert(!content().includes("确认迁移"));
  await saveTeamMove({dataset: {team: team.team_id}});
  assert.equal(posts.length, 2);
  assert.equal(reads, 2);
  assert.equal($("teams-search").value, "");
  const destinationCard = content().split('data-group-key="bot/10002"')[1].split("</section>")[0];
  assert(destinationCard.includes('aria-expanded="true"'));
  assert(destinationCard.includes('data-team="local/team-1"'));
  assert.equal($("toast").textContent, "小队登记群已调整");
})()
''')


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_team_registration_selects_one_bot_group_and_retries_only_the_refresh():
    run_node(r'''
(async () => {
  const candidate = {server_team_id: "8123", name: "跨群小队", credential_count: 2,
    platform_ids: ["bot-a", "bot-b"], member_labels: ["示例松林", "示例远帆"]};
  const bindings = [
    {platform_id: "bot-a", group_id: "10001", group_name: "原群"},
    {platform_id: "bot-a", group_id: "10002", group_name: "同名群"},
    {platform_id: "bot-b", group_id: "10002", group_name: "同名群"},
    {platform_id: "other", group_id: "10003", group_name: "不可选群"},
  ];
  state.overview = {activity: {active: true}, settings: {}, bindings, teams: [],
    unregistered_teams: [candidate]};
  state.teamSearch = $("teams-search").value = "原群";
  renderTeams();
  const content = () => $("teams-content").innerHTML;
  assert(content().indexOf("待登记小队") < content().indexOf('data-group-key="bot-a/10001"'));
  assert.equal(content().match(/跨群小队/g).length, 1);
  assert(content().includes('可用凭证：<span class="num">2</span>'));
  assert(content().includes('小队编号 <span class="num">8123</span>') && content().includes("凭证成员：示例松林、示例远帆"));
  openTeamRegister(candidate.server_team_id);
  assert(content().includes('<option value="" disabled selected>选择登记群</option>'));
  assert.match(content(), /type="submit" disabled>确认登记/);
  const options = content().match(/<option\b[^>]*>[^<]+<\/option>/g).join("\n");
  assert(options.includes("同名群（10002） · Bot bot-a"));
  assert(options.includes("同名群（10002） · Bot bot-b"));
  assert(!options.includes("不可选群"));
  cancelTeamRegister();
  assert(!content().includes("确认登记"));
  assert(focused.at(-1).endsWith('[data-action="open-team-register"]'));

  const posts = [];
  let reads = 0;
  let rejectWrite;
  bridge.apiPost = (path, body) => {
    posts.push(JSON.stringify([path, body]));
    if (posts.length === 1) return new Promise((_, reject) => { rejectWrite = reject; });
    return Promise.resolve({registered: true, team_id: "local-1"});
  };
  bridge.apiGet = async (path) => {
    assert.equal(path, "panel/overview");
    if (++reads === 1) throw new Error("网络不可用");
    return {...state.overview, unregistered_teams: [], teams: [{
      team_id: "local-1", server_team_id: candidate.server_team_id, name: candidate.name,
      platform_id: "bot-b", group_id: "10002", bound: true, day_index: 2, points: 1,
      done_today: 0, member_count: 0, members: [], rewards: [], gifts: [],
    }]};
  };
  openTeamRegister(candidate.server_team_id);
  const form = {dataset: {officialTeam: candidate.server_team_id}, elements: {target: {value: ""}}};
  await saveTeamRegister(form);
  form.elements.target.value = '["other","10003"]';
  await saveTeamRegister(form);
  assert.equal(posts.length, 0);
  form.elements.target.value = '["bot-b","10002"]';
  const pending = saveTeamRegister(form);
  await saveTeamRegister(form);
  assert.equal(posts.length, 1);
  assert(content().includes("正在登记"));
  rejectWrite(new Error("目标群已退出"));
  await pending;
  assert(content().includes("目标群已退出"));
  assert.match(content(), /selected>同名群（10002） · Bot bot-b/);
  assert.equal(reads, 0);

  await saveTeamRegister(form);
  const request = ["panel/teams/register", {server_team_id: candidate.server_team_id, platform_id: "bot-b", group_id: "10002"}];
  assert.deepEqual(posts.map((entry) => JSON.parse(entry)), [request, request]);
  assert(content().includes("小队已登记，但未能刷新小队列表"));
  assert(!content().includes("确认登记"));
  await saveTeamRegister({dataset: form.dataset});
  assert.equal(posts.length, 2);
  assert.equal(reads, 2);
  assert.equal($("teams-search").value, "");
  assert(!content().includes("待登记小队"));
  const destination = content().split('data-group-key="bot-b/10002"')[1].split("</section>")[0];
  assert(destination.includes('aria-expanded="true"'));
  assert(destination.includes('data-team="local-1"'));
  assert.equal($("toast").textContent, "小队已登记并挂靠");
})()
''')


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_credentials_page_filters_by_nickname_qq_or_wechat_id():
    run_node(r'''
const row = (owner, nickname, extra = {}) => ({owner_qq: owner, initiator_qq: owner,
  nickname, team_id: "t1", team_name: "示例小队", initiator_label: nickname,
  verified: true, invalid: false, ...extra});
credentials.consent = "说明";
credentials.rows = [
  row("1001", "甲账号"),
  row("1002", "乙账号"),
  // 微信凭证：owner 是 UID，扫码人另有 QQ。
  row("wx_uid_0001", "丙微信号", {account_type: "wx", initiator_qq: "1003", initiator_label: "群丙"}),
];
const rows = () => ($("credentials-list").innerHTML.match(/data-owner-row=/g) || []).length;
renderCredentials();
assert.equal(rows(), 3);
assert.equal($("credentials-search-bar").hidden, false);
credentials.search = "乙账号";
renderCredentials();
assert.equal(rows(), 1);
assert($("credentials-list").innerHTML.includes('data-owner-row="1002"'));
// QQ 号与微信号都能搜。
credentials.search = "1001";
renderCredentials();
assert.equal(rows(), 1);
credentials.search = "wx_uid";
renderCredentials();
assert.equal(rows(), 1);
assert($("credentials-list").innerHTML.includes('data-owner-row="wx_uid_0001"'));
// 关联群成员的昵称也参与匹配。
credentials.search = "群丙";
renderCredentials();
assert.equal(rows(), 1);
credentials.search = "不存在";
renderCredentials();
assert.equal(rows(), 0);
assert($("credentials-list").innerHTML.includes("没有匹配“不存在”的凭证"));
// 没有凭证时不显示搜索框。
credentials.search = "";
credentials.rows = [];
renderCredentials();
assert.equal($("credentials-search-bar").hidden, true);
''')


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_notification_search_follows_the_active_view():
    run_node(r'''
const person = (qq, label, source = "team") => ({platform_id: "bot", qq, label, source,
  teams: [], member_group_ids: ["111"], notify_groups: null,
  effective_groups: [{platform_id: "bot", group_id: "111"}],
  reminder_windows: [], workday_dnd: false, failure_notify: true});
notifications.data = {
  switches: {}, person_groups: [], kinds: [],
  groups: [
    {platform_id: "bot", group_id: "111", group_name: "示例一群", full_delivery: true,
     team_count: 1, subscriber_count: 1, card_count: 0, members: [], disabled: []},
    {platform_id: "bot", group_id: "222", group_name: "示例二群", full_delivery: false,
     team_count: 0, subscriber_count: 0, card_count: 0, members: [], disabled: []},
  ],
  people: [person("1001", "小明"), person("1002", "小红")],
};
const groupCards = () => ($("notify-content").innerHTML.match(/notify-group-card/g) || []).length;
const personCards = () => ($("notify-content").innerHTML.match(/<article class="notify-person/g) || []).length;
notifications.view = "groups";
renderNotifications();
assert.equal($("notify-search-bar").hidden, false);
assert.equal($("notify-search").placeholder, "搜索群名或群号");
assert.equal(groupCards(), 2);
notifications.search.groups = "二群";
renderNotifications();
assert.equal(groupCards(), 1);
assert($("notify-content").innerHTML.includes("示例二群"));
notifications.search.groups = "111";
renderNotifications();
assert.equal(groupCards(), 1);
notifications.search.groups = "没有这个群";
renderNotifications();
assert($("notify-content").innerHTML.includes("没有匹配“没有这个群”的群"));
// 切换到按成员：placeholder 跟着变，按群的关键词不会串过来。
notifications.view = "people";
renderNotifications();
assert.equal($("notify-search").placeholder, "搜索用户名或 QQ");
assert.equal(personCards(), 2);
assert(!$("notify-content").innerHTML.includes("没有匹配"));
notifications.search.people = "小红";
renderNotifications();
assert.equal(personCards(), 1);
assert($("notify-content").innerHTML.includes("小红") && !$("notify-content").innerHTML.includes("小明"));
// QQ 号也能搜。
notifications.search.people = "1001";
renderNotifications();
assert.equal(personCards(), 1);
assert($("notify-content").innerHTML.includes("小明"));
notifications.search.people = "没有这个人";
renderNotifications();
assert.equal(personCards(), 0);
assert($("notify-content").innerHTML.includes("没有匹配“没有这个人”的成员"));
// 两个视图各记各的关键词。
notifications.view = "groups";
notifications.search.groups = "";
renderNotifications();
assert.equal($("notify-search").value, "");
assert.equal(groupCards(), 2);
notifications.view = "people";
renderNotifications();
assert.equal($("notify-search").value, "没有这个人");
''')


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_notification_person_header_toggles_the_editor():
    """成员卡片不再有独立「编辑」按钮：点头部整行展开/收起，与小队卡片一致。"""
    run_node(r'''
const person = (qq, label) => ({platform_id: "bot", qq, label, source: "team",
  teams: [], member_group_ids: ["111"], notify_groups: null,
  effective_groups: [{platform_id: "bot", group_id: "111"}],
  reminder_windows: [], workday_dnd: false, failure_notify: true});
notifications.data = {
  switches: {}, person_groups: [], kinds: [],
  groups: [{platform_id: "bot", group_id: "111", group_name: "示例一群", full_delivery: true,
    team_count: 1, subscriber_count: 1, card_count: 0, members: [], disabled: []}],
  people: [person("1001", "小明"), person("1002", "小红")],
};
notifications.view = "people";
renderNotifications();
const html = () => $("notify-content").innerHTML;
const toggleTag = (qq) => (html().match(/<button\b[^>]*data-action="notify-edit-person"[^>]*>/g) || [])
  .find((tag) => tag.includes(`data-qq="${qq}"`));
const bodyAttrs = (qq) => {
  const id = toggleTag(qq).match(/aria-controls="([^"]+)"/)[1];
  assert.equal((html().match(new RegExp(`id="${id}"`, "g")) || []).length, 1, "aria-controls 必须指向唯一元素");
  return html().split(`id="${id}"`)[1].split(">")[0];
};
// 头部整行是折叠按钮，不再有单独的「编辑」按钮。
assert.equal((html().match(/class="card-toggle notify-person-toggle"/g) || []).length, 2);
assert(!html().includes(">编辑</button>"));
assert(!html().includes(">收起</button>"));
assert(toggleTag("1001").includes('aria-expanded="false"'));
assert(bodyAttrs("1001").includes("hidden"));
// 卡片头显示昵称，并把 QQ 作为副标题，两者都能被搜索命中。
assert(html().includes("小明") && html().includes("1001"));
// 点击头部展开：正文出现，按钮变成「收起」。
clickToggle("1001");
assert(toggleTag("1001").includes('aria-expanded="true"'));
assert(!bodyAttrs("1001").includes("hidden"));
assert(html().includes('class="notify-person-form"'));
// 重绘后焦点回到同一张卡片的头部，键盘可以继续操作。
assert(focused.at(-1).includes('data-action="notify-edit-person"'));
assert(focused.at(-1).includes('data-qq="1001"'));
// 再点一次收起，且不影响另一张卡片。
clickToggle("1001");
assert(toggleTag("1001").includes('aria-expanded="false"'));
assert(bodyAttrs("1001").includes("hidden"));
assert(!html().includes('class="notify-person-form"'));
assert(toggleTag("1002").includes('aria-expanded="false"'));
''')


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_notification_search_keeps_the_input_node_while_typing():
    """#55：输入时不能重绘搜索框所在的层，否则输入框被换掉，焦点跳到 BODY。

    简化 DOM 里给 innerHTML 赋值不会真的移除节点，所以这里直接盯住赋值本身：
    输入时只有列表那层（#notify-view-body）可以重绘，装搜索框的 #notify-content
    不能重绘。旧实现每次输入都重设 #notify-content，会把搜索框一起换掉。
    """
    run_node(r'''
const person = (qq, label) => ({platform_id: "bot", qq, label, source: "team",
  teams: [], member_group_ids: ["111"], notify_groups: null,
  effective_groups: [{platform_id: "bot", group_id: "111"}],
  reminder_windows: [], workday_dnd: false, failure_notify: true});
notifications.data = {
  switches: {}, person_groups: [], kinds: [],
  groups: [{platform_id: "bot", group_id: "111", group_name: "示例一群", full_delivery: true,
    team_count: 1, subscriber_count: 1, card_count: 0, members: [], disabled: []}],
  people: [person("1001", "小明"), person("1002", "小红")],
};
// 记录两层各自被重绘的次数。
const repaints = {content: 0, body: 0};
const spy = (id, key) => {
  const el = $(id);
  let html = el.innerHTML;
  Object.defineProperty(el, "innerHTML", {
    get: () => html,
    set: (value) => { repaints[key] += 1; html = value; },
  });
};
spy("notify-content", "content");
spy("notify-view-body", "body");
notifications.view = "people";
renderNotifications();
// 整层渲染会重绘 #notify-content（搜索框跟着这一层一起换）。
assert.equal(repaints.content, 1);
assert.equal(repaints.body, 0);
assert($("notify-content").innerHTML.includes('id="notify-view-body"'));
// 模拟逐字输入：每次只重绘列表，装搜索框的 #notify-content 一次都不动。
const searchInput = $("notify-search");
for (const value of ["1", "10", "100", "1002"]) {
  searchInput.value = value;
  fire("notify-content:input", {target: searchInput});
  assert.equal(repaints.content, 1, `输入 ${value} 时 #notify-content 被重绘，搜索框会失焦`);
}
assert.equal(repaints.body, 4);
assert.equal(notifications.search.people, "1002");
// 列表仍然跟着关键词重绘，只剩匹配的那张卡。
assert($("notify-view-body").innerHTML.includes("小红"));
assert(!$("notify-view-body").innerHTML.includes("小明"));
// 搜索框自己的值不会被写回逻辑覆盖。
assert.equal($("notify-search").value, "1002");
// 切视图这类整层重绘照旧发生，页签与搜索框一起更新。
notifications.view = "groups";
renderNotifications();
assert.equal(repaints.content, 2);
assert.equal($("notify-search").placeholder, "搜索群名或群号");
''')
