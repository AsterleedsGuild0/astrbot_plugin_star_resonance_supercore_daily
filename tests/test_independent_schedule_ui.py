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
const saved = {daily_claim_enabled: true, supercore_rewards_enabled: true, fallback_daily_enabled: true, fallback_supercore_enabled: false, supercore_reward_default_time: "20:50"};
const el = id => elements[id] ||= {
  id, value: "", innerHTML: "", textContent: "", dataset: {}, attrs: {}, disabled: false,
  setAttribute(name, value) { this.attrs[name] = value; }, getAttribute(name) { return this.attrs[name]; },
  addEventListener(type, fn) { listeners[id + ":" + type] = fn; },
};
const context = vm.createContext({
  window: {AstrBotPluginPage: {apiPost: async (path, body) => {
    posted.push({path, body}); if (fail) throw new Error("synthetic save failure"); Object.assign(saved, body);
  }}, matchMedia: () => ({matches: false})},
  document: {documentElement: {dataset: {scheme: "light"}}, addEventListener() {}, getElementById: el},
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + schedule + "\n" + handler, context);
context.restore = () => vm.runInContext('state.overview = this.data; fillSchedule();', context);
context.data = {settings: {...saved}, now: "2026-11-10T10:00:00+08:00", schedule: {next_claim: "2026-11-10T16:50:00+08:00", next_supercore_reward: "2026-11-10T20:50:00+08:00"}};
context.restore();
context.loadOverview = async () => {context.data.settings = {...saved}; context.restore();};
context.renderAll = () => context.restore();
context.showToast = () => {};
assert(el("daily-claim-next").textContent.includes("16:50"));
assert(el("supercore-reward-next").textContent.includes("20:50"));
assert.equal(el("fallback-supercore-enabled").getAttribute("aria-checked"), "false");
const click = async (id, keyboard = false, track = true) => {
  const button = el(id);
  await listeners["schedule-form:click"]({detail: keyboard ? 0 : 1, target: {closest: selector => selector === "[data-schedule-switch]" ? button : track ? {} : null}});
};
(async () => {
  await click("daily-claim-enabled", false, false);
  assert.equal(posted.length, 0, "clicking text must not toggle the control");
  for (const [id, key] of [["daily-claim-enabled", "daily_claim_enabled"], ["supercore-rewards-enabled", "supercore_rewards_enabled"], ["fallback-daily-enabled", "fallback_daily_enabled"], ["fallback-supercore-enabled", "fallback_supercore_enabled"]]) {
    const old = saved[key];
    await click(id, true);
    assert.equal(JSON.stringify(posted.at(-1)), JSON.stringify({path: "panel/settings", body: {[key]: !old}}));
    assert.equal(el(id).getAttribute("aria-checked"), String(!old));
    assert.equal(el(id).disabled, false);
  }
  assert(el("daily-claim-next").textContent.includes("已暂停"));
  assert(el("supercore-reward-next").textContent.includes("已暂停"));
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
