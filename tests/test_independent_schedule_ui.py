"""独立定时卡片的回显、单字段保存与失败回滚。"""

from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_independent_schedule_switches_save_only_their_field_and_rollback():
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const schedule = full.split("/* ------------------------------------------------------------------ 定时与设置 */")[1].split("/* ------------------------------------------------------------------ 居中确认弹窗 */")[0];
const handler = full.slice(full.indexOf('$("schedule-form").addEventListener("change"'), full.indexOf('$("schedule-form").addEventListener("submit"'));
const elements = {}, listeners = {}, posted = [];
let fail = false;
const saved = {daily_claim_enabled: true, supercore_rewards_enabled: true, fallback_daily_enabled: true, fallback_supercore_enabled: false,
  credential_check_enabled: false, credential_check_interval_minutes: 60,
  credential_check_jitter_minutes: 20,
  reminder_times: ["10:00", "17:00", "21:00"], claim_time_source: "derive", claim_before_minutes: 10, claim_times: [],
  supercore_time_source: "derive", supercore_before_minutes: 9, supercore_times: []};
const el = id => elements[id] ||= {
  id, value: "", innerHTML: "", textContent: "", dataset: {}, attrs: {}, disabled: false,
  setAttribute(name, value) { this.attrs[name] = value; }, getAttribute(name) { return this.attrs[name]; },
  addEventListener(type, fn) { listeners[id + ":" + type] = fn; },
};
const context = vm.createContext({
  window: {AstrBotPluginPage: {apiPost: async (path, body) => {
    posted.push({path, body}); if (fail) throw new Error("synthetic save failure"); Object.assign(saved, body);
    for (const kind of ["claim", "supercore"]) if (body[`${kind}_time_source`] === "derive") saved[`${kind}_times`] = [];
  }}, matchMedia: () => ({matches: false})},
  document: {documentElement: {dataset: {scheme: "light"}}, addEventListener() {}, getElementById: el},
  Intl, Date, Set, Map, URL, console,
});
const controls = full.slice(full.indexOf('for (const kind of ["claim", "supercore"])', full.indexOf('$("picker-save").addEventListener("click"')), full.indexOf('$("time-add").addEventListener'));
vm.runInContext(prefix + "\n" + schedule + "\n" + handler + "\n" + controls, context);
context.restore = () => vm.runInContext('state.overview = this.data; fillSchedule();', context);
context.data = {settings: {...saved}, now: "2026-11-10T10:00:00+08:00", schedule: {next_claim: "2026-11-10T16:50:00+08:00", next_supercore_reward: "2026-11-10T20:50:00+08:00"}};
context.restore();
context.loadOverview = async () => {context.data.settings = {...saved}; context.restore();};
context.renderAll = () => context.restore();
context.showToast = () => {};
assert(el("claim-times-caption").textContent.includes("16:50"));
assert(el("supercore-times-caption").textContent.includes("20:50"));
assert.equal(el("fallback-supercore-enabled").getAttribute("aria-checked"), "false");
const click = async (id, keyboard = false, track = true) => {
  const button = el(id);
  await listeners["schedule-form:click"]({detail: keyboard ? 0 : 1, target: {closest: selector => selector === "[data-schedule-switch]" ? button : selector === ".switch-track" && track ? {} : null}});
};
(async () => {
  assert.equal(el("credential-check-interval").value, 60);
  assert.equal(el("credential-check-save").disabled, true);
  el("credential-check-interval").value = "45";
  listeners["credential-check-interval:input"]({target: el("credential-check-interval")});
  assert.equal(el("credential-check-save").disabled, false);
  await listeners["credential-check-save:click"]();
  assert.equal(saved.credential_check_interval_minutes, 45);
  assert.equal(el("credential-check-save").disabled, true);
  assert(!el("credential-check-interval").dataset.dirty);
  el("credential-check-interval").value = "90";
  listeners["credential-check-interval:input"]({target: el("credential-check-interval")});
  fail = true;
  await listeners["credential-check-save:click"]();
  assert.equal(el("credential-check-interval").value, "90");
  assert.equal(el("credential-check-save").disabled, false);
  fail = false;
  posted.length = 0;

  // 随机波动：默认 20，独立保存，且必须小于巡检间隔。
  assert.equal(el("credential-check-jitter").value, 20);
  assert.equal(el("credential-check-jitter-save").disabled, true);
  el("credential-check-jitter").value = "10";
  listeners["credential-check-jitter:input"]({target: el("credential-check-jitter")});
  assert.equal(el("credential-check-jitter-save").disabled, false);
  await listeners["credential-check-jitter-save:click"]();
  assert.equal(saved.credential_check_jitter_minutes, 10);
  assert.equal(el("credential-check-jitter-save").disabled, true);
  assert(!el("credential-check-jitter").dataset.dirty);
  // 波动不得大于等于间隔：本地拦下，不发请求。
  el("credential-check-jitter").value = "45";
  listeners["credential-check-jitter:input"]({target: el("credential-check-jitter")});
  const blockedCount = posted.length;
  await listeners["credential-check-jitter-save:click"]();
  assert.equal(posted.length, blockedCount, "jitter >= interval must not save");
  assert(el("schedule-error").textContent.includes("必须小于巡检间隔"));
  // 0 表示固定间隔，允许保存。
  el("credential-check-jitter").value = "0";
  listeners["credential-check-jitter:input"]({target: el("credential-check-jitter")});
  await listeners["credential-check-jitter-save:click"]();
  assert.equal(saved.credential_check_jitter_minutes, 0);
  posted.length = 0;

  for (const daily of [false, true]) for (const supercore of [false, true]) {
    for (const dailyFallback of [true, false]) for (const supercoreFallback of [true, false]) {
      Object.assign(saved, {daily_claim_enabled: daily, supercore_rewards_enabled: supercore,
        fallback_daily_enabled: dailyFallback, fallback_supercore_enabled: supercoreFallback});
      await context.loadOverview();
      for (const [id, parent, preference] of [["fallback-daily-enabled", daily, dailyFallback], ["fallback-supercore-enabled", supercore, supercoreFallback]]) {
        assert.equal(el(id).getAttribute("aria-checked"), String(parent && preference), `${id}: parent=${parent}, saved=${preference}`);
        assert.equal(el(id).disabled, !parent);
        const warning = el(id === "fallback-daily-enabled" ? "fallback-daily-help-warning" : "fallback-supercore-help-warning");
        assert.equal(warning.hidden, parent);
        if (!parent) {
          assert(warning.textContent.includes(id === "fallback-daily-enabled" ? "普通自动签到功能已关闭" : "超核专属奖励功能已关闭"));
          const count = posted.length;
          await click(id, true);
          assert.equal(posted.length, count, "disabled fallback must not save");
        }
      }
      assert.equal(saved.fallback_daily_enabled, dailyFallback);
      assert.equal(saved.fallback_supercore_enabled, supercoreFallback);
      assert.equal(el("fallback-claim-time").disabled, !daily && !supercore);
      assert.equal(el("fallback-claim-time").value, "23:30");
      if (!daily && !supercore) {
        const count = posted.length;
        await listeners["schedule-form:change"]({target: el("fallback-claim-time")});
        assert.equal(posted.length, count, "disabled time picker must not save");
      }
      assert.equal(el("fallback-disabled-note").hidden, daily && supercore);
      if (!daily) assert(el("fallback-disabled-note").textContent.includes("普通自动签到功能已关闭"));
      if (!supercore) assert(el("fallback-disabled-note").textContent.includes("超核专属奖励功能已关闭"));
    }
  }
  Object.assign(saved, {daily_claim_enabled: true, supercore_rewards_enabled: true,
    fallback_daily_enabled: true, fallback_supercore_enabled: false});
  await context.loadOverview();
  assert.equal(posted.length, 0, "rendering must preserve stored preferences without writes");
  const helpOpened = [];
  context.toggleNotifyHelp = button => { helpOpened.push(button.id); };
  Object.assign(saved, {daily_claim_enabled: false, supercore_rewards_enabled: false});
  await context.loadOverview();
  for (const id of ["fallback-daily-help-button", "fallback-supercore-help-button"]) {
    await listeners["schedule-form:click"]({target: {closest: selector => selector === "[data-schedule-help]" ? el(id) : null}});
  }
  assert.deepEqual(helpOpened, ["fallback-daily-help-button", "fallback-supercore-help-button"]);
  assert.equal(posted.length, 0, "help remains available for paused controls without changing settings");
  Object.assign(saved, {daily_claim_enabled: true, supercore_rewards_enabled: true});
  await context.loadOverview();
  assert.equal(el("claim-times-caption").textContent, "推算的领取时刻 · 北京时间 (下次执行：今天 16:50)");
  assert(el("supercore-time-list").innerHTML.includes("09:51"));
  for (const kind of ["claim", "supercore"]) {
    const before = el(`${kind}-before-minutes`);
    assert(el(`${kind}-time-list`).innerHTML.includes("is-derived"));
    assert(!el(`${kind}-time-list`).innerHTML.includes("time-remove"));
    before.value = "8";
    listeners[`${kind}-before-minutes:input`]({target: before});
    assert.equal(el(`${kind}-before-save`).disabled, false);
    assert(el(`${kind}-times-caption`).textContent.includes("待保存"));
    assert.equal(saved[`${kind}_before_minutes`], kind === "claim" ? 10 : 9);
    await listeners[`${kind}-before-save:click`]();
    assert.equal(JSON.stringify(posted.at(-1).body), JSON.stringify({[`${kind}_before_minutes`]: 8}));
    assert.equal(el(`${kind}-before-save`).disabled, true);
    assert(!before.dataset.dirty);
    assert(!el(`${kind}-times-caption`).textContent.includes("待保存"));
    el(`${kind}-time-source`).value = "custom";
    await listeners[`${kind}-time-source:change`]({target: el(`${kind}-time-source`)});
    assert.equal(JSON.stringify(posted.at(-1).body), JSON.stringify({[`${kind}_time_source`]: "custom", [`${kind}_times`]: ["09:52", "16:52", "20:52"]}));
    assert(el(`${kind}-time-list`).innerHTML.includes(`data-${kind}-time`));
    assert.equal(el(`${kind}-times-note`).hidden, false);
    assert(el(`${kind}-times-note`).textContent.includes("必须晚于 00:10"));
    assert.equal(el(`${kind}-before-row`).hidden, true);
    el(`${kind}-time-input`).value = "22:00";
    await listeners[`${kind}-time-add:click`]();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(Array.from(saved[`${kind}_times`]), ["09:52", "16:52", "20:52", "22:00"]);
    fail = true;
    el(`${kind}-time-source`).value = "derive";
    await listeners[`${kind}-time-source:change`]({target: el(`${kind}-time-source`)});
    assert.equal(el(`${kind}-time-source`).value, "custom", "failed mode changes roll back");
    fail = false;
    await listeners[`${kind}-time-source:change`]({target: {value: "derive"}});
    assert.equal(el(`${kind}-times-note`).hidden, false);
    assert.equal(saved[`${kind}_times`].length, 0);
  }
  posted.length = 0;
  await click("daily-claim-enabled", false, false);
  assert.equal(posted.length, 0, "clicking text must not toggle the control");
  for (const [id, key] of [["fallback-daily-enabled", "fallback_daily_enabled"], ["fallback-supercore-enabled", "fallback_supercore_enabled"], ["daily-claim-enabled", "daily_claim_enabled"], ["supercore-rewards-enabled", "supercore_rewards_enabled"]]) {
    const old = saved[key];
    await click(id, true);
    assert.equal(JSON.stringify(posted.at(-1)), JSON.stringify({path: "panel/settings", body: {[key]: !old}}));
    assert.equal(el(id).getAttribute("aria-checked"), String(!old));
    assert.equal(el(id).disabled, false);
  }
  assert(el("claim-times-caption").textContent.includes("已暂停"));
  assert(el("supercore-times-caption").textContent.includes("已暂停"));
  fail = true;
  await click("supercore-rewards-enabled");
  assert.equal(saved.supercore_rewards_enabled, false);
  assert.equal(el("supercore-rewards-enabled").getAttribute("aria-checked"), "false");
  assert.equal(el("supercore-rewards-enabled").disabled, false);
  assert(el("schedule-error").textContent.includes("synthetic save failure"));
  fail = false;
  Object.assign(saved, {daily_claim_enabled: true, fallback_daily_enabled: false});
  await context.loadOverview();
  context.loadOverview = async () => {
    saved.daily_claim_enabled = false;
    context.data.settings = {...saved};
    context.restore();
  };
  await click("fallback-daily-enabled", true);
  assert.equal(saved.fallback_daily_enabled, true);
  assert.equal(el("fallback-daily-enabled").getAttribute("aria-checked"), "false");
  assert.equal(el("fallback-daily-enabled").disabled, true, "save completion must respect a concurrently paused parent");
})().catch(error => {console.error(error); process.exit(1);});
'''
    result = subprocess.run([shutil.which("node"), "-e", script, str(app)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_empty_reminders_validate_both_sources_and_follow_live_changes():
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const schedule = full.split("/* ------------------------------------------------------------------ 定时与设置 */")[1].split("/* ------------------------------------------------------------------ 居中确认弹窗 */")[0];
const controls = full.slice(full.indexOf('for (const kind of ["claim", "supercore"])', full.indexOf('$("picker-save").addEventListener("click"')), full.indexOf('$("link-check-add").addEventListener'));
const marker = full.indexOf('const target = event.target.closest("[data-action], [data-goto], [data-bot], .time-remove");');
const start = full.lastIndexOf('document.addEventListener("click", async (event) => {', marker);
const remove = full.slice(start, full.indexOf('  const action = target.dataset.action;', start)) + '});';
const elements = {}, listeners = {}, posted = [];
let fail = false;
const saved = {reminder_times: [], claim_time_source: "derive", supercore_time_source: "derive", claim_times: [], supercore_times: [], claim_before_minutes: 10, supercore_before_minutes: 9};
const el = id => elements[id] ||= {
  id, value: "", innerHTML: "", textContent: "", dataset: {}, attrs: {}, hidden: false, follow: {disabled: false},
  setAttribute(name, value) { this.attrs[name] = String(value); }, getAttribute(name) { return this.attrs[name]; },
  querySelector(selector) { return selector === 'option[value="derive"]' ? this.follow : null; },
  addEventListener(type, fn) { listeners[id + ":" + type] = fn; },
};
const context = vm.createContext({
  window: {AstrBotPluginPage: {apiPost: async (path, body) => { posted.push({path, body}); if (fail) throw new Error("synthetic failure"); Object.assign(saved, body); }}, matchMedia: () => ({matches: false})},
  document: {documentElement: {dataset: {scheme: "light"}}, getElementById: el, addEventListener(type, fn) { listeners["document:" + type] = fn; }},
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + schedule + "\n" + controls + "\n" + remove, context);
context.restore = () => vm.runInContext('state.overview = this.data; fillSchedule();', context);
context.data = {settings: {...saved}, schedule: {}, now: "2026-11-10T10:00:00+08:00"};
context.loadOverview = async () => { context.data.settings = {...saved}; context.restore(); };
context.renderAll = () => context.restore();
context.showToast = () => {};
const flush = () => new Promise(resolve => setImmediate(resolve));
const check = (kind, disabled, invalid) => {
  const source = el(`${kind}-time-source`);
  assert.equal(source.follow.disabled, disabled, `${kind} follow option`);
  assert.equal(source.getAttribute("aria-invalid"), String(invalid), `${kind} invalid`);
  assert.equal(el(`${kind}-source-warning`).hidden, !invalid, `${kind} warning`);
};
(async () => {
  context.restore();
  for (const kind of ["claim", "supercore"]) {
    check(kind, true, true);
    assert.equal(el(`${kind}-time-source`).value, "derive", "stored mode must not be changed automatically");
  }
  assert.equal(posted.length, 0);
  el("claim-time-source").value = "custom";
  await listeners["claim-time-source:change"]({target: el("claim-time-source")});
  check("claim", true, false);
  check("supercore", true, true);
  assert.equal(saved.claim_time_source, "custom");
  assert.equal(saved.claim_times.length, 0);
  const before = posted.length;
  el("claim-time-source").value = "derive";
  await listeners["claim-time-source:change"]({target: el("claim-time-source")});
  assert.equal(el("claim-time-source").value, "custom", "disabled mode cannot be saved");
  assert.equal(posted.length, before);
  check("claim", true, false);

  Object.assign(saved, {reminder_times: ["10:00"], claim_time_source: "derive", supercore_time_source: "derive"});
  await context.loadOverview();
  for (const kind of ["claim", "supercore"]) check(kind, false, false);
  const target = {dataset: {time: "10:00"}, classList: {contains: name => name === "time-remove"}};
  await listeners["document:click"]({target: {closest: () => target}});
  for (const kind of ["claim", "supercore"]) check(kind, true, true);
  await flush();
  assert.equal(saved.reminder_times.length, 0);
  assert.equal(saved.claim_time_source, "derive");
  assert.equal(saved.supercore_time_source, "derive");

  el("time-input").value = "11:00";
  listeners["time-add:click"]();
  for (const kind of ["claim", "supercore"]) check(kind, false, false);
  await flush();
  assert.deepEqual(Array.from(saved.reminder_times), ["11:00"]);

  fail = true;
  target.dataset.time = "11:00";
  const removal = listeners["document:click"]({target: {closest: () => target}});
  for (const kind of ["claim", "supercore"]) check(kind, true, true);
  await removal;
  await flush();
  for (const kind of ["claim", "supercore"]) check(kind, false, false);
  assert.deepEqual(Array.from(saved.reminder_times), ["11:00"]);
  assert(el("schedule-error").textContent.includes("synthetic failure"));
})().catch(error => { console.error(error); process.exit(1); });
'''
    result = subprocess.run([shutil.which("node"), "-e", script, str(app)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr
