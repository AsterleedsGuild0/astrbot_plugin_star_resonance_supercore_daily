"""用 Node 执行发布的凭证弹窗代码，不使用真实账号或网络。"""

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const full = fs.readFileSync(process.argv[1], 'utf8');
const prefix = full.split('/* ------------------------------------------------------------------ 绑定 */')[0];
const credential = full.split('/* ------------------------------------------------------------------ 凭证 */')[1].split('/* ------------------------------------------------------------------ 通知（#40） */')[0];
const elements = {};
const timers = new Map();
let timerId = 0;
const windowListeners = {};
const document = {
  documentElement: {dataset: {scheme: 'light'}},
  addEventListener() {},
  getElementById: id => getEl(id),
  activeElement: null,
};
function getEl(id) {
  if (!elements[id]) elements[id] = {
    id, value: '', textContent: '', innerHTML: '', hidden: false, disabled: false,
    checked: false, dataset: {}, attributes: {}, listeners: {},
    setAttribute(k, v) {this.attributes[k] = v;},
    removeAttribute(k) {delete this.attributes[k]; if (k === 'src') delete this.src;},
    addEventListener(event, handler) {this.listeners[event] = handler;},
    focus() {document.activeElement = this;},
    getClientRects() {
      if (this.hidden) return [];
      if (['credential-login-wx', 'credential-login-qq'].includes(id) && getEl('credential-login-channels').hidden) return [];
      if (id === 'login-summary' && getEl('credential-login-notice').hidden) return [];
      return [{}];
    },
    querySelector() {return null;},
    querySelectorAll(selector) {
      if (id !== 'credential-login-modal') return [];
      if (selector === '[data-login-dismiss]') return [getEl('credential-login-cancel'), getEl('login-scrim')];
      return ['login-summary', 'credential-login-cancel', 'credential-login-wx', 'credential-login-qq', 'credential-login-refresh'].map(getEl);
    },
  };
  return elements[id];
}
const posts = [];
let nextPost = null;
let nextGet = null;
const context = vm.createContext({
  window: {AstrBotPluginPage: {
    apiPost: async (path, body) => {
      posts.push({path, body});
      if (nextPost) return nextPost(path, body);
      if (body.action === 'prepare') return {session_id: 'fictional-session', status: 'prepared', account_type: 'qc', cleared: false};
      if (body.action === 'cancel') return {session_id: body.session_id, status: 'cancelled', cleared: false};
      return {session_id: body.session_id, status: 'starting', account_type: 'qc', cleared: false};
    },
    apiGet: async (path, query) => nextGet ? nextGet(path, query) : {session_id: query.session_id, status: 'waiting', cleared: true, qr: 'data:image/png;base64,RkFLRQ==', message: '请扫码'},
  }, addEventListener: (event, handler) => {windowListeners[event] = handler;}},
  document, Intl, Date, Set, Map, URL, console, encodeURIComponent,
  setTimeout: fn => {const id = ++timerId; timers.set(id, fn); return id;},
  clearTimeout: id => timers.delete(id),
});
vm.runInContext(prefix + '\n' + credential, context);
vm.runInContext(`
  credentials.consent = '虚构凭证使用说明';
  credentials.rows = [{owner_qq: '990000001', initiator_qq: '990000011', account_type: 'qc', nickname: '<测试账号>'}];
  state.activeTab = 'credentials';
  this.toasts = []; this.loads = 0;
  showToast = (message, kind) => toasts.push({message, kind});
  loadCredentials = async () => {loads++;};
  closePickerMenus = () => {};
`, context);
const tick = () => new Promise(resolve => setImmediate(resolve));
"""


def run_node(script):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is needed to exercise the shipped static UI")
    result = subprocess.run(
        [node, "-e", HARNESS + script, str(ROOT / "pages/manage/app.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_stacked_action_buttons_confirmation_layout_and_brand_colors():
    css = (ROOT / "pages/manage/style.css").read_text(encoding="utf-8")
    html = (ROOT / "pages/manage/index.html").read_text(encoding="utf-8")
    assert ".credential-action-stack { display: inline-flex; flex-direction: column;" in css
    assert ".credential-relogin { border-color: #9bd4f2;" in css
    assert ".credential-login-actions { justify-content: space-between;" in css
    assert ".credential-login-wx { background: #168444;" in css
    assert ".credential-login-qq { background: #3184d0;" in css
    modal = html.split('id="credential-login-modal"')[1].split('id="confirm-modal"')[0]
    assert modal.index('id="credential-login-cancel"') < modal.index('id="credential-login-wx"') < modal.index('id="credential-login-qq"')
    assert 'role="dialog"' in modal and 'aria-modal="true"' in modal
    run_node(r"""
vm.runInContext('renderCredentials()', context);
const html = getEl('credentials-list').innerHTML;
assert(html.includes('credential-action-stack'));
assert(html.indexOf('data-credential-action="relogin"') < html.indexOf('data-credential-action="delete"'));
assert(html.includes('删除凭证') && html.includes('重新登录'));
assert(html.includes('&lt;测试账号&gt;'));
""")


def test_confirmation_does_not_start_or_delete_and_cancel_preserves_credentials():
    run_node(r"""
(async () => {
  await vm.runInContext('openCredentialLogin(credentials.rows[0])', context);
  assert.deepEqual(posts.map(p => p.body.action), ['prepare']);
  assert.equal(document.activeElement.id, 'credential-login-cancel');
  assert(getEl('credential-login-text').textContent.includes('旧凭证不会自动恢复'));
  assert(getEl('credential-login-text').textContent.includes('不修改群成员绑定'));
  assert.equal(getEl('credential-login-qq').disabled, false);
  assert.equal(getEl('credential-login-wx').disabled, true, 'cross-channel renewal must be disabled');
  await vm.runInContext('startCredentialLogin("wx")', context);
  assert.equal(posts.length, 1);
  await vm.runInContext('closeCredentialLogin()', context);
  assert.deepEqual(posts.map(p => p.body.action), ['prepare', 'cancel']);
  assert.equal(getEl('credential-login-modal').hidden, true);
  assert.equal(vm.runInContext('credentials.rows.length', context), 1);
  assert.equal(vm.runInContext('credentials.relogging', context), false);
})().catch(error => {console.error(error); process.exit(1);});
""")


def test_start_poll_qr_refresh_success_and_sensitive_image_cleanup():
    run_node(r"""
(async () => {
  await vm.runInContext('openCredentialLogin(credentials.rows[0])', context);
  await vm.runInContext('startCredentialLogin("qq")', context);
  assert.equal(posts[1].body.confirmed, true);
  assert.equal(posts[1].body.channel, 'qq');
  assert(getEl('credential-login-channels').hidden);
  assert.equal(timers.size, 1);
  await vm.runInContext('pollCredentialLogin(credentialLogin)', context);
  assert.equal(getEl('credential-login-qr').src, 'data:image/png;base64,RkFLRQ==');
  assert.equal(getEl('credential-login-refresh').hidden, false);
  await vm.runInContext('startCredentialLogin("", true)', context);
  assert.equal(posts.at(-1).body.action, 'refresh');
  assert.equal(getEl('credential-login-qr').hidden, true);
  assert.equal(getEl('credential-login-qr').src, undefined);
  nextGet = async () => ({session_id: 'fictional-session', status: 'saved', cleared: true, message: '已保存'});
  await vm.runInContext('pollCredentialLogin(credentialLogin)', context);
  assert.equal(getEl('credential-login-cancel').textContent, '关闭');
  assert.equal(getEl('credential-login-qr').src, undefined);
  assert.equal(timers.size, 0);
  assert.equal(vm.runInContext('credentials.relogging', context), false);
  assert.equal(context.loads, 1);
  await vm.runInContext('closeCredentialLogin()', context);
  assert.equal(getEl('credential-login-modal').hidden, true);
})().catch(error => {console.error(error); process.exit(1);});
""")


def test_expired_qr_shows_refresh_and_keeps_deletion_warning():
    run_node(r"""
(async () => {
  await vm.runInContext('openCredentialLogin(credentials.rows[0])', context);
  await vm.runInContext('startCredentialLogin("qq")', context);
  nextGet = async () => ({session_id: 'fictional-session', status: 'expired', cleared: true, message: '二维码已过期'});
  await vm.runInContext('pollCredentialLogin(credentialLogin)', context);
  assert(getEl('credential-login-text').textContent.includes('旧凭证已清除'));
  assert(getEl('credential-login-text').textContent.includes('不会恢复'));
  assert.equal(getEl('credential-login-refresh').hidden, false);
  assert.equal(getEl('credential-login-qr').src, undefined);
  assert.equal(timers.size, 0);
})().catch(error => {console.error(error); process.exit(1);});
""")


def test_stale_prepare_and_poll_results_cannot_reopen_closed_modal():
    run_node(r"""
(async () => {
  let resolvePrepare;
  nextPost = (path, body) => body.action === 'prepare'
    ? new Promise(resolve => {resolvePrepare = resolve;})
    : Promise.resolve({status: 'cancelled'});
  const pending = vm.runInContext('openCredentialLogin(credentials.rows[0])', context);
  await vm.runInContext('closeCredentialLogin()', context);
  resolvePrepare({session_id: 'late-session', status: 'prepared', account_type: 'qc'});
  await pending;
  assert.equal(getEl('credential-login-modal').hidden, true);
  assert.equal(posts.at(-1).body.action, 'cancel');
  assert.equal(posts.at(-1).body.session_id, 'late-session');
  nextPost = null;
  await vm.runInContext('openCredentialLogin(credentials.rows[0])', context);
  await vm.runInContext('startCredentialLogin("qq")', context);
  let resolvePoll;
  nextGet = () => new Promise(resolve => {resolvePoll = resolve;});
  const poll = vm.runInContext('pollCredentialLogin(credentialLogin)', context);
  await vm.runInContext('closeCredentialLogin()', context);
  resolvePoll({session_id: 'fictional-session', status: 'waiting', cleared: true, qr: 'data:image/png;base64,RkFLRQ=='});
  await poll;
  assert.equal(getEl('credential-login-qr').src, undefined);
  assert.equal(getEl('credential-login-modal').hidden, true);
  assert.equal(timers.size, 0);
})().catch(error => {console.error(error); process.exit(1);});
""")


def test_network_uncertainty_and_cancel_failure_are_not_reported_as_success():
    run_node(r"""
(async () => {
  await vm.runInContext('openCredentialLogin(credentials.rows[0])', context);
  nextPost = async () => {throw new Error('模拟断网');};
  await vm.runInContext('startCredentialLogin("qq")', context);
  assert.equal(vm.runInContext('credentialLogin.status', context), 'starting');
  assert.equal(timers.size, 1, 'query actual status after uncertain start');
  await vm.runInContext('closeCredentialLogin()', context);
  assert.equal(getEl('credential-login-modal').hidden, false);
  assert(getEl('credential-login-error').textContent.includes('扫码仍可能完成'));
  assert(!context.toasts.some(t => t.message.includes('已取消')));
  nextPost = null;
  await vm.runInContext('closeCredentialLogin()', context);
  assert.equal(getEl('credential-login-modal').hidden, true);
})().catch(error => {console.error(error); process.exit(1);});
""")


def test_modal_keyboard_focus_cycles_and_escape_cancels():
    run_node(r"""
(async () => {
  await vm.runInContext('openCredentialLogin(credentials.rows[0])', context);
  const keydown = getEl('credential-login-modal').listeners.keydown;
  keydown({key: 'Tab', shiftKey: false, preventDefault() {}});
  assert.equal(document.activeElement.id, 'credential-login-qq');
  keydown({key: 'Tab', shiftKey: false, preventDefault() {}});
  assert.equal(document.activeElement.id, 'login-summary');
  keydown({key: 'Tab', shiftKey: true, preventDefault() {}});
  assert.equal(document.activeElement.id, 'credential-login-qq');
  keydown({key: 'Escape', preventDefault() {}});
  await tick();
  assert.equal(posts.at(-1).body.action, 'cancel');
  assert.equal(getEl('credential-login-modal').hidden, true);
})().catch(error => {console.error(error); process.exit(1);});
""")
