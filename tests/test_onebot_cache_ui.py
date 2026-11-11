"""面板普通加载复用缓存，显式刷新要求读取最新名单。"""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_explicit_refresh_buttons_request_fresh_onebot_data():
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const credentialPart = full.split("/* ------------------------------------------------------------------ 凭证 */")[1]
  .split("/* ------------------------------------------------------------------ 通知（#40） */")[0];
const notifyPart = full.split("/* ------------------------------------------------------------------ 通知（#40） */")[1]
  .split("/* ------------------------------------------------------------------ 设置控件 */")[0];
const elements = {}, requests = [];
function element(id) {
  return elements[id] ||= {
    value: "", innerHTML: "", hidden: false, disabled: false, textContent: "", handlers: {},
    setAttribute() {}, removeAttribute() {}, querySelectorAll() { return []; },
    addEventListener(type, handler) { this.handlers[type] = handler; },
  };
}
const context = vm.createContext({
  window: {addEventListener() {}, matchMedia: () => ({matches: false}), AstrBotPluginPage: {
    apiGet: async (path, query = {}) => {
      requests.push({path, query});
      if (path === "panel/credentials") return {credentials: [], consent_text: "fictional consent"};
      if (path === "panel/notifications") return {groups: [], people: []};
      if (path === "panel/groups") return {groups: []};
      throw new Error(path);
    },
  }},
  document: {documentElement: {dataset: {scheme: "light"}},
    getElementById: element, addEventListener() {}},
  Intl, Date, Set, Map, URL, console, setTimeout, clearTimeout,
});
vm.runInContext(prefix + "\n" + credentialPart + "\n" + notifyPart, context);
vm.runInContext(`
renderCredentials = () => {};
renderNotifications = () => {};
closeCredentialForm = () => {};
function renderGroups() {}
`, context);
(async () => {
  await context.loadCredentials();
  await context.loadNotifications();
  assert.equal(requests[0].query.refresh, undefined);
  assert.equal(requests[1].query.refresh, undefined);
  await element("credentials-refresh").handlers.click();
  await element("notify-refresh").handlers.click();
  assert.equal(requests[2].path, "panel/credentials");
  assert.equal(requests[2].query.refresh, "true");
  assert.equal(requests[3].path, "panel/notifications");
  assert.equal(requests[3].query.refresh, "true");
  await context.loadGroups("aiocqhttp");
  await context.loadGroups("aiocqhttp");
  assert.equal(requests.length, 5);
  await context.loadGroups("aiocqhttp", true);
  assert.equal(requests[5].query.refresh, "true");
})().catch(error => { console.error(error); process.exit(1); });
'''
    result = subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    assert result.returncode == 0, result.stderr
