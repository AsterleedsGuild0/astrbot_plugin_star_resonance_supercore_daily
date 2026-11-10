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
const handler = full.slice(full.indexOf('$("schedule-form").addEventListener("click"'), full.indexOf('$("schedule-form").addEventListener("submit"'));
const elements = {}, listeners = {}, posted = [];
let fail = false;
const saved = {daily_claim_enabled: true, supercore_rewards_enabled: true, fallback_daily_enabled: true, fallback_supercore_enabled: false,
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
  await listeners["schedule-form:click"]({detail: keyboard ? 0 : 1, target: {closest: selector => selector === "[data-schedule-switch]" ? button : track ? {} : null}});
};
(async () => {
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
  for (const [id, key] of [["daily-claim-enabled", "daily_claim_enabled"], ["supercore-rewards-enabled", "supercore_rewards_enabled"], ["fallback-daily-enabled", "fallback_daily_enabled"], ["fallback-supercore-enabled", "fallback_supercore_enabled"]]) {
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
})().catch(error => {console.error(error); process.exit(1);});
'''
    result = subprocess.run([shutil.which("node"), "-e", script, str(app)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr
