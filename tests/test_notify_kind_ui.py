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
function getElement(id) {
  return elements[id] ||= {
    innerHTML: "", hidden: false, textContent: "",
    setAttribute() {}, querySelector() { return {focus() {}}; },
    addEventListener(type, fn) { listeners[`${id}:${type}`] = fn; },
  };
}
const posted = [];
const context = vm.createContext({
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
  {platform_id: "bot", group_id: "111", group_name: "第一群", disabled: ["rewards", "failure"], members: []},
  {platform_id: "bot", group_id: "222", group_name: "第二群", disabled: ["auto_claimed"], members: []},
  {platform_id: "other", group_id: "333", group_name: "其他平台群", disabled: [], members: []},
];
const person = {
  platform_id: "bot", qq: "10001", teams: [], source: "personal",
  notify_groups: [{platform_id: "bot", group_id: "111"}, {platform_id: "bot", group_id: "222"}],
  effective_groups: [{platform_id: "bot", group_id: "111"}, {platform_id: "bot", group_id: "222"}],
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
assert(!html.includes('<option value="333"'));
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
const noGroup = context.noGroupHtml();
assert(noGroup.includes("暂无已绑定群，显示个人设置"));
assert(switchTag(noGroup, "rewards").includes('aria-checked="true"'));
assert(!/\bdisabled\b/.test(switchTag(noGroup, "rewards")));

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

// Even a forged click cannot change an option blocked by the currently previewed group.
const clickKind = async (kind) => {
  const button = {dataset: {action: "notify-toggle-person-kind", kind}, disabled: false};
  const target = {closest: (selector) => selector === "[data-action]" ? button : selector === ".switch-track" ? {} : null};
  await listeners["panel-notifications:click"]({target, detail: 1});
};
(async () => {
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


def test_notification_option_styles_support_responsive_layout_and_warning():
    css = (Path(__file__).resolve().parents[1] / "pages/manage/style.css").read_text(encoding="utf-8")
    assert "grid-template-columns: repeat(3, minmax(0, 1fr))" in css
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in css
    assert ".notify-help-popover[hidden]" in css
    warning = css.split(".notify-help-warning {", 1)[1].split("}", 1)[0]
    assert "color: var(--warn)" in warning
