"""通知类型说明、群级优先展示与个人设置保留。"""

from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed for the shipped UI")
def test_notification_options_preview_group_without_changing_personal_settings():
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r'''
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const part = full.split("/* ------------------------------------------------------------------ 通知（#40） */")[1]
  .split("/* ------------------------------------------------------------------ 设置控件 */")[0];
const listeners = {};
const elements = {};
let focusedSelector = "";
function getElement(id) {
  return elements[id] ||= {
    innerHTML: "", hidden: false, textContent: "",
    setAttribute() {}, querySelector(selector) { return {focus() { focusedSelector = selector; }}; },
    addEventListener(type, fn) { listeners[`${id}:${type}`] = fn; },
  };
}
const posted = [];
const enhanced = [];
const context = vm.createContext({
  enhanceSelect: (select) => { if (select) enhanced.push(select); },
  window: {
    AstrBotPluginPage: {apiPost: async (path, body) => { posted.push({path, body}); }},
    matchMedia: () => ({matches: false}), addEventListener() {},
  },
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {}, getElementById: getElement,
    querySelectorAll: () => [], querySelector: () => null,
  },
  FormData: class { get() { return "18:00-20:00"; } },
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + part, context);
vm.runInContext(`
const kinds = [
  {id: "checkin", label: "签到提醒", user_level: true},
  {id: "all_done", label: "全员已签提示"},
  {id: "rewards", label: "领奖提示", user_level: true},
  {id: "auto_claimed", label: "代领回执", user_level: true},
  {id: "tier_congrats", label: "档位恭喜"},
  {id: "invalid_credential", label: "凭证失效提示", user_level: true, admin_only: true},
  {id: "failure", label: "个人失败提醒", user_level: true},
  {id: "supercore_failure", label: "超核奖励失败", user_level: true},
  {id: "monthly_summary", label: "月度总结"},
  {id: "link_missing", label: "活动链接缺失提醒"},
];
const groups = [
  {platform_id: "bot", group_id: "111", group_name: "第一群", disabled: ["rewards", "failure"], members_known: true, members: []},
  {platform_id: "bot", group_id: "222", group_name: "第二群", disabled: ["auto_claimed"], members_known: true, members: []},
  {platform_id: "other", group_id: "333", group_name: "其他平台群", disabled: [], members_known: true, members: []},
  {platform_id: "other", group_id: "111", group_name: "其他平台同号群", disabled: [], members_known: true, members: []},
  {platform_id: "bot", group_id: "444", group_name: "已经退群", disabled: [], members_known: true, members: []},
  {platform_id: "bot", group_id: "555", group_name: "名单未知", disabled: [], members_known: false, members: []},
];
const person = {
  platform_id: "bot", qq: "10001", teams: [], source: "personal",
  member_group_ids: ["111", "222"],
  notify_groups: [{platform_id: "bot", group_id: "444"}, {platform_id: "bot", group_id: "555"}, {platform_id: "bot", group_id: "111"}, {platform_id: "bot", group_id: "222"}],
  effective_groups: [{platform_id: "bot", group_id: "444"}, {platform_id: "bot", group_id: "555"}, {platform_id: "bot", group_id: "111"}, {platform_id: "bot", group_id: "222"}],
  reminder_windows: [], notify_kinds: {rewards: true, auto_claimed: true, failure: false},
};
notifications.data = {kinds, groups, people: [person]};
notifications.editing = notifyEditingFor({dataset: {platform: "bot", qq: "10001"}});
notifications.view = "people";
this.person = person;
this.groupHtml = notifyGroupsHTML({groups: groups.slice(0, 1), kinds});
this.globalHtml = notifyGlobalHTML({switches: {notify_link_missing: true}});
this.personHtml = () => notifyPersonEditorHTML(person, notifications.data);
this.noGroupHtml = () => notifyPersonEditorHTML(person, {groups: [], kinds});
this.noMembershipHtml = (includeUnknown) => notifyPersonEditorHTML(
  {...person, member_group_ids: []}, {groups: groups.filter((group) => includeUnknown || group.members_known), kinds},
);
this.missingMembershipHtml = () => notifyPersonEditorHTML(
  {...person, member_group_ids: undefined}, notifications.data,
);
this.edit = () => notifications.editing;
this.selectGroup = (group) => { notifications.editing.previewGroup = group; };
this.setMuted = (group, disabled) => { groups.find((item) => item.group_id === group).disabled = disabled; };
loadNotifications = async () => {};
loadOverview = async () => {};
renderAll = () => {};
showToast = () => {};
`, context);
const switchTag = (html, kind) => {
  const tags = html.match(/<button\b[^>]*data-action="notify-toggle-person-kind"[^>]*>/g) || [];
  return tags.find((tag) => tag.includes(`data-kind="${kind}"`));
};
const tooltip = (html, kind) => {
  const marker = `id="notify-help-person:${kind}"`;
  const start = html.indexOf(marker);
  assert(start >= 0, kind);
  return html.slice(start, html.indexOf('</span>\n    </span>', start));
};
const deliverySection = (html) => html.split('<legend>投递范围</legend>')[1].split('</fieldset>')[0];
const deliveryPairs = (html) => [...deliverySection(html).matchAll(/data-pair="([^"]+)"/g)].map((match) => match[1]);
const deliveryTag = (html, pair) => (deliverySection(html).match(/<button\b[^>]*data-action="notify-toggle-group"[^>]*>/g) || [])
  .find((tag) => tag.includes(`data-pair="${pair}"`));
const globalHtml = context.globalHtml;
assert(globalHtml.includes('data-action="notify-toggle-global"'));
assert(globalHtml.includes('data-action="notify-help"'));
assert(!globalHtml.includes('class="switch-note"'));
const groupHtml = context.groupHtml;
assert.equal((groupHtml.match(/data-action="notify-toggle-group-kind"/g) || []).length, 9);
assert.equal((groupHtml.match(/data-action="notify-help"/g) || []).length, 9);
assert(!groupHtml.includes('class="switch-note"'));
assert(groupHtml.includes('role="tooltip" hidden'));
let html = context.personHtml();
assert(html.includes('class="notify-kind-grid notify-person-kind-grid"'));
assert.equal((html.match(/data-action="notify-toggle-person-kind"/g) || []).length, 5);
assert(html.includes('data-action="notify-preview-group"'));
assert.deepEqual([...html.matchAll(/<option value="(\d+)"/g)].map((match) => match[1]), ["111", "222"]);
// 投递范围与下方预览群采用同一份真实成员关系：跨平台、已退群和名单未知的群都不展示。
assert.deepEqual(deliveryPairs(html), ["bot:111", "bot:222"]);
assert(deliveryTag(html, "bot:111").includes('aria-pressed="true"'));
assert(deliveryTag(html, "bot:222").includes('aria-pressed="true"'));
assert(deliverySection(html).includes("成员名单读取失败"));
assert(deliverySection(html).includes("未显示的历史订阅会保留"));
assert(html.includes('value="111" selected'));
assert(html.includes("成员名单读取失败"));
assert(switchTag(html, "rewards").includes('aria-checked="false"'));
assert(/\bdisabled\b/.test(switchTag(html, "rewards")));
assert(tooltip(html, "rewards").includes('class="notify-help-warning">该开关已被群设置关闭'));
assert(tooltip(html, "rewards").includes('个人原设置为开启'));
assert(tooltip(html, "failure").includes('个人原设置为关闭'));
assert(switchTag(html, "auto_claimed").includes('aria-checked="true"'));
assert(!/\bdisabled\b/.test(switchTag(html, "auto_claimed")));
assert(!tooltip(html, "auto_claimed").includes('notify-help-warning'));
assert(!html.includes('class="switch-note"'));
assert.equal(context.edit().notifyKinds.rewards, true);
assert.equal(context.edit().notifyKinds.failure, false);
// A stale or unknown saved preview cannot override the confirmed fallback group.
for (const invalidGroup of ["444", "555", "333"]) {
  context.selectGroup(invalidGroup);
  const fallback = context.personHtml();
  assert(fallback.includes('value="111" selected'));
  assert(/\bdisabled\b/.test(switchTag(fallback, "rewards")));
}
context.selectGroup("");
const noGroup = context.noGroupHtml();
assert(noGroup.includes("暂无已绑定群，显示个人设置"));
assert(deliverySection(noGroup).includes("没有已绑定的群可订阅"));
assert.deepEqual(deliveryPairs(noGroup), []);
assert(switchTag(noGroup, "rewards").includes('aria-checked="true"'));
assert(!/\bdisabled\b/.test(switchTag(noGroup, "rewards")));
const noMembership = context.noMembershipHtml(false);
assert(noMembership.includes("该成员不在任何已绑定群，显示个人设置"));
assert(deliverySection(noMembership).includes("该成员不在任何已绑定群"));
assert.deepEqual(deliveryPairs(noMembership), []);
assert(!noMembership.includes('data-action="notify-preview-group"'));
const unknownMembership = context.noMembershipHtml(true);
assert(unknownMembership.includes("暂无法确认成员所在的群，显示个人设置"));
assert(deliverySection(unknownMembership).includes("暂无法确认成员所在的群"));
assert(unknownMembership.includes("成员名单读取失败"));
assert.deepEqual(deliveryPairs(unknownMembership), []);
assert(!unknownMembership.includes('data-action="notify-preview-group"'));
const missingMembership = context.missingMembershipHtml();
assert(missingMembership.includes("暂无法确认成员所在的群"));
assert.deepEqual(deliveryPairs(missingMembership), []);

// The help popover is clicked open, positioned inside the viewport, and closed on a second click.
const helpButtons = [];
context.window.innerWidth = 352;
context.window.innerHeight = 800;
context.document.querySelectorAll = () => helpButtons.filter((button) => button.expanded);
function makeHelp() {
  const popover = {hidden: true, style: {}, getBoundingClientRect: () => ({width: 328, height: 160})};
  const button = {
    expanded: false, nextElementSibling: popover,
    setAttribute: (_, value) => { button.expanded = value === "true"; },
    getBoundingClientRect: () => ({left: 330, top: 770, bottom: 790}),
  };
  helpButtons.push(button);
  return button;
}
const helpA = makeHelp(), helpB = makeHelp();
context.toggleNotifyHelp(helpA);
assert.equal(helpA.expanded, true);
assert.equal(helpA.nextElementSibling.hidden, false);
assert.equal(helpA.nextElementSibling.style.left, "12px");
assert.equal(helpA.nextElementSibling.style.top, "602px");
context.toggleNotifyHelp(helpB);
assert.equal(helpA.nextElementSibling.hidden, true);
assert.equal(helpB.nextElementSibling.hidden, false);
context.toggleNotifyHelp(helpB);
assert.equal(helpB.nextElementSibling.hidden, true);

const clickDelivery = async (pair) => {
  const button = {dataset: {action: "notify-toggle-group", pair}, disabled: false};
  await listeners["panel-notifications:click"]({target: {closest: () => button}, detail: 1});
};
// Even a forged click cannot change an option blocked by the currently previewed group.
const clickKind = async (kind) => {
  const button = {dataset: {action: "notify-toggle-person-kind", kind}, disabled: false};
  const target = {closest: (selector) => selector === "[data-action]" ? button : selector === ".switch-track" ? {} : null};
  await listeners["panel-notifications:click"]({target, detail: 1});
};
(async () => {
  // 切换后按钮会重绘，焦点也要留在新视图的入口上，方便键盘继续操作。
  for (const view of ["groups", "people"]) {
    const button = {dataset: {action: "notify-view", view}, disabled: false};
    await listeners["panel-notifications:click"]({target: {closest: () => button}, detail: 0});
    assert.equal(focusedSelector, `[data-action="notify-view"][data-view="${view}"]`);
  }
  // 已隐藏的群不能通过过期或伪造的事件被勾选或取消，旧订阅保留。
  const originalGroups = JSON.stringify(context.edit().notifyGroups);
  for (const pair of ["other:333", "other:111", "bot:444", "bot:555"]) await clickDelivery(pair);
  assert.equal(JSON.stringify(context.edit().notifyGroups), originalGroups);
  await clickDelivery("bot:222");
  assert(!context.edit().notifyGroups.some((pair) => pair.group_id === "222"));
  assert(deliveryTag(context.personHtml(), "bot:222").includes('aria-pressed="false"'));
  await clickDelivery("bot:222");
  assert(context.edit().notifyGroups.some((pair) => pair.group_id === "222"));
  assert(deliveryTag(context.personHtml(), "bot:222").includes('aria-pressed="true"'));
  await clickKind("rewards");
  assert.equal(context.edit().notifyKinds.rewards, true);
  // Switching the preview in the real change handler preserves an unsaved time edit.
  listeners["notify-content:input"]({target: {
    value: "18:00-20:00", matches: () => true,
  }});
  listeners["notify-content:change"]({target: {
    value: "222", matches: () => true,
  }});
  assert.equal(context.edit().previewGroup, "222");
  assert.equal(context.edit().rawWindows, "18:00-20:00");
  assert(enhanced.length > 0, "the dynamic group selector must use the shared select control");
  assert.equal(focusedSelector, ".notify-preview-group .select-trigger");
  // In the other group rewards are enabled; its original personal preference reappears.
  html = context.personHtml();
  assert(switchTag(html, "rewards").includes('aria-checked="true"'));
  assert(!/\bdisabled\b/.test(switchTag(html, "rewards")));
  assert(switchTag(html, "auto_claimed").includes('aria-checked="false"'));
  assert(/\bdisabled\b/.test(switchTag(html, "auto_claimed")));
  assert.equal(context.edit().notifyKinds.auto_claimed, true);
  // Restore the group setting: the original personal value comes back without a write.
  context.selectGroup("111");
  context.setMuted("111", []);
  html = context.personHtml();
  assert(switchTag(html, "rewards").includes('aria-checked="true"'));
  assert(switchTag(html, "failure").includes('aria-checked="false"'));
  assert(!/\bdisabled\b/.test(switchTag(html, "failure")));
  assert.equal(posted.length, 0);
  // Saving unrelated fields keeps the stored true/false values even while the group is closed.
  context.setMuted("111", ["rewards", "failure"]);
  await context.saveNotifyPerson({});
  assert.equal(posted.length, 1);
  assert.equal(posted[0].path, "panel/user-settings");
  assert.equal(posted[0].body.notify_kinds.rewards, true);
  assert.equal(posted[0].body.notify_kinds.failure, false);
  assert.equal(posted[0].body.reminder_windows, "18:00-20:00");
  assert(posted[0].body.notify_groups.some((pair) => pair.group_id === "444"), "filtering must not remove a stale subscription");
  assert(posted[0].body.notify_groups.some((pair) => pair.group_id === "555"), "filtering must not remove a subscription whose membership is unknown");
})().catch((err) => { console.error(err); process.exit(1); });
'''
    result = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, result.stderr


def test_notification_view_cards_have_distinct_interactive_states():
    css = (Path(__file__).resolve().parents[1] / "pages/manage/style.css").read_text(encoding="utf-8")
    assert ".notify-view-tab:hover" in css
    assert '.notify-view-tab[aria-selected="true"]' in css
    assert "border: 1px solid var(--line-strong)" in css.split(".notify-view-tab {", 1)[1].split("}", 1)[0]
    selected = css.split('.notify-view-tab[aria-selected="true"] {', 1)[1].split("}", 1)[0]
    assert "border-color: var(--accent)" in selected
    assert "background: var(--accent-soft)" in selected


def test_notification_option_styles_support_responsive_layout_and_warning():
    css = (Path(__file__).resolve().parents[1] / "pages/manage/style.css").read_text(encoding="utf-8")
    assert "grid-template-columns: repeat(3, minmax(0, 1fr))" in css
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in css
    assert ".notify-help-popover[hidden]" in css
    assert ".notify-preview-group .custom-select" in css
    assert ".notify-preview-group .select-trigger:disabled" in css
    warning = css.split(".notify-help-warning {", 1)[1].split("}", 1)[0]
    assert "color: var(--warn)" in warning


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed for the shipped UI")
def test_shared_select_keeps_accessible_label_disabled_state_and_keyboard_close():
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r'''
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const code = full.slice(full.indexOf("function enhanceSelect("), full.indexOf("function createPickerShell("));
const created = [];
let focused = null;
class Element {
  constructor() { this.attrs = {}; this.listeners = {}; this.classList = {add() {}}; }
  setAttribute(name, value) { this.attrs[name] = value; }
  getAttribute(name) { return this.attrs[name] || null; }
  addEventListener(type, listener) { this.listeners[type] = listener; }
  prepend() {}
  append() {}
  focus() { focused = this; }
  querySelector() { return {focus() { focused = "option"; }}; }
  querySelectorAll() { return []; }
}
const select = new Element();
Object.assign(select, {
  id: "notify-preview-group", dataset: {}, disabled: true, selectedIndex: 0,
  parentNode: {insertBefore() {}},
  options: [{textContent: "第一群", value: "111", selected: true}, {textContent: "第二群", value: "222", selected: false}],
});
select.setAttribute("aria-label", "查看群内开关状态");
const context = vm.createContext({
  document: {createElement: () => {const element = new Element(); created.push(element); return element;}},
  esc: String, closePickerMenus() {}, dispatchPickerChange() {},
});
vm.runInContext(code, context);
context.enhanceSelect(select);
const [wrapper, trigger, menu] = created;
assert.equal(wrapper.className, "custom-select");
assert.equal(trigger.disabled, true);
assert.equal(trigger.getAttribute("aria-label"), "查看群内开关状态：第一群");
assert.equal(trigger.getAttribute("aria-controls"), "notify-preview-group-menu");
select.disabled = false;
select.selectedIndex = 1;
select._syncPicker();
assert.equal(trigger.disabled, false);
assert.equal(trigger.getAttribute("aria-label"), "查看群内开关状态：第二群");
trigger.listeners.click();
assert.equal(menu.hidden, false);
assert.equal(trigger.getAttribute("aria-expanded"), "true");
assert.equal(focused, "option");
let prevented = false;
menu.listeners.keydown({key: "Escape", preventDefault() { prevented = true; }});
assert(prevented);
assert.equal(menu.hidden, true);
assert.equal(trigger.getAttribute("aria-expanded"), "false");
assert.equal(focused, trigger);
context.enhanceSelect(select);
assert.equal(created.length, 3, "enhancing twice must not wrap the select twice");
'''
    result = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed for the shipped UI")
def test_shared_select_disables_badged_option_and_skips_it_by_keyboard():
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const code = full.slice(full.indexOf("function enhanceSelect("), full.indexOf("function createPickerShell("));
const created = [];
let focused = "", changes = 0;
const available = {focus() { focused = "available"; }};
class Element {
  constructor() { this.attrs = {}; this.listeners = {}; this.classList = {add() {}}; }
  setAttribute(name, value) { this.attrs[name] = value; }
  getAttribute(name) { return this.attrs[name] || null; }
  addEventListener(type, fn) { this.listeners[type] = fn; }
  prepend() {}
  append() {}
  focus() { focused = "trigger"; }
  querySelector(selector) { return selector === ".select-option:not(:disabled)" ? available : null; }
  querySelectorAll(selector) { assert.equal(selector, ".select-option:not(:disabled)"); return [available]; }
}
const select = new Element();
Object.assign(select, {id: "claim-time-source", dataset: {}, selectedIndex: 0, disabled: false, value: "derive",
  parentNode: {insertBefore() {}}, options: [
    {textContent: "跟随提醒时刻", value: "derive", selected: true, disabled: true, dataset: {disabledBadge: "无提醒时刻"}},
    {textContent: "使用独立领取时刻", value: "custom", selected: false, disabled: false, dataset: {}},
  ]});
select.setAttribute("aria-label", "领取时刻来源");
select.setAttribute("aria-describedby", "claim-source-warning");
select.setAttribute("aria-invalid", "true");
const context = vm.createContext({document: {createElement: () => {const item = new Element(); created.push(item); return item;}, activeElement: available},
  esc: String, closePickerMenus() {}, dispatchPickerChange() { changes++; }});
vm.runInContext(code, context);
context.enhanceSelect(select);
const [, trigger, menu] = created;
assert.equal(trigger.getAttribute("aria-invalid"), "true");
assert.equal(trigger.getAttribute("aria-describedby"), "claim-source-warning");
assert(menu.innerHTML.includes('disabled aria-disabled="true"'));
assert(menu.innerHTML.includes('<span class="select-option-badge">无提醒时刻</span>'));
trigger.listeners.click();
assert.equal(focused, "available", "opening must focus an enabled option");
menu.listeners.click({target: {closest: () => ({disabled: true, dataset: {value: "derive"}})}});
assert.equal(changes, 0);
assert.equal(menu.hidden, false);
menu.listeners.keydown({key: "ArrowDown", preventDefault() {}});
assert.equal(focused, "available");
select.options[0].disabled = false;
select.setAttribute("aria-invalid", "false");
select._syncPicker();
assert.equal(trigger.getAttribute("aria-invalid"), "false");
assert(!menu.innerHTML.includes("无提醒时刻"));
assert(!menu.innerHTML.includes('aria-disabled="true"'));
'''
    result = subprocess.run([shutil.which("node"), "-e", script, str(app)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr
