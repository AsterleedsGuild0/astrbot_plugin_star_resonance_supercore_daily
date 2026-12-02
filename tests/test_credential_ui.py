import json
from pathlib import Path
import shutil
import subprocess

import pytest

from core.credentials import CredentialStore
from test_credentials import HEADERS, OTHER, save


@pytest.mark.parametrize("account_type", ["qc", "wx"])
def test_credential_rows_expose_account_type_without_secrets(tmp_path, account_type):
    store = CredentialStore(tmp_path)
    save(store, owner=OTHER, headers={**HEADERS, "T-ACCOUNT-TYPE": account_type})
    row = store.rows()[0]
    assert row["account_type"] == account_type
    assert set(row).isdisjoint({"headers", "role", "refresh_token", "revision"})
    assert HEADERS["T-ACCESS-TOKEN"] not in json.dumps(row)
    assert HEADERS["T-OPENID"] not in json.dumps(row)


HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const credential = full.split("/* ------------------------------------------------------------------ 凭证 */")[1].split("async function loadCredentials(")[0];
const elements = {
  "credentials-list": {innerHTML: "", setAttribute() {}, querySelectorAll: () => []},
};
const posted = [];
const context = vm.createContext({
  window: {AstrBotPluginPage: {apiPost: async (path, body) => {
    posted.push({path, body});
    return {paid_checkin: body.paid_checkin, supercore_reward_times: {daily_login_reward: "21:00", ...body.supercore_reward_times}};
  }}},
  document: {documentElement: {dataset: {scheme: "light"}}, addEventListener() {},
    getElementById: id => elements[id]},
  Intl, Date, Set, Map, URL, console, encodeURIComponent,
});
vm.runInContext(prefix + "\n" + credential, context);
vm.runInContext(`
credentials.consent = "虚构测试说明";
credentials.rows = [{owner_qq: "990000001", initiator_qq: "990000011", account_type: "wx", nickname: "微信扫码账号",
  team_id: 81001, team_name: "虚构小队", platform_id: "preview", claim_mode: "personal", delivery_group_name: "虚构群",
  supercore_status: "supercore", supercore_tooltip: "超核玩家（依据：累登礼）", verified: true, invalid: false,
  today_claim: {status: "claimed"}, supercore_reward_times: {daily_login_reward: "21:00"}},
  {owner_qq: "990000002", initiator_qq: "990000012", account_type: "qc", supercore_status: "non_supercore", verified: false, invalid: true},
  {owner_qq: "wx_fictional_uid", initiator_qq: "990000013", account_type: "wx", supercore_status: "unknown"}];
`, context);
"""


def run_node(script):
    if not shutil.which("node"):
        pytest.skip("Node.js is needed to exercise the shipped static UI")
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    subprocess.run(
        [shutil.which("node"), "-e", HARNESS + script, str(app)],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def test_credential_ui_badge_account_types_status_order_and_picker_metadata():
    run_node(r"""
vm.runInContext('renderCredentials()', context);
const html = elements["credentials-list"].innerHTML;
const wx = html.split('data-owner-row="990000001"')[1].split("</tr>")[0];
const qq = html.split('data-owner-row="990000002"')[1].split("</tr>")[0];
const ownerCell = wx.split('class="credential-account-owner"')[1].split('class="credential-initiator"')[0];
assert(ownerCell.includes('credential-supercore-badge'));
assert(ownerCell.includes('微信 · UID'));
assert(!ownerCell.includes('qlogo.cn'), "numeric WeChat UID must not request a QQ avatar");
assert(wx.includes('nk=990000011'), "linked group member remains a QQ identity");
assert(qq.includes('QQ') && qq.includes('nk=990000002'));
assert(!qq.includes('credential-supercore-badge'));
assert(wx.includes('credential-status is-ok'));
assert(qq.includes('credential-status is-bad'));
const head = html.split('</thead>')[0];
assert(head.includes('账号信息') && head.includes('自动领取设置'));
assert(head.includes('状态') && head.includes('操作'));
assert.equal((head.match(/<th scope="col"/g) || []).length, 4);
assert(wx.includes('今日签到') && wx.includes('核对结果') && wx.includes('凭证有效') && wx.includes('最近成功使用'));
assert(wx.includes('按个人领取') && wx.includes('投递群：虚构群'));
assert(wx.includes('data-empty-label="已关闭"') && wx.includes('data-floating="true"'));
assert(!html.includes('save-rewards') && !html.includes('保存时刻'));
assert(wx.includes('credential-delete') && wx.includes('aria-label="删除 微信扫码账号 的凭证"'));
const paused = qq.split('data-reward-task="daily_login_reward"')[1].split('/>')[0];
assert(paused.includes('disabled'));
""")


def test_claim_modes_render_icon_badges_with_safe_group_labels():
    run_node(r"""
for (const [mode, cls, label] of [
  ['team', 'is-team', '按小队领取'],
  ['personal', 'is-personal', '按个人领取'],
  ['no_team', 'is-no-team', '无小队'],
  ['inactive', 'is-inactive', '未满足领取条件'],
]) {
  const html = vm.runInContext(`claimModeCell({claim_mode: '${mode}', delivery_group_name: '<测试群>'})`, context);
  assert(html.includes(`credential-mode-badge ${cls}`));
  assert(html.includes('<svg') && html.includes('aria-hidden="true"'));
  assert(html.includes(label) && html.includes('title='));
  assert(!html.includes('class="status'));
  if (mode === 'personal') assert(html.includes('投递群：&lt;测试群&gt;'));
  else if (mode === 'no_team') assert(html.includes('来源群：&lt;测试群&gt;'));
  else assert(!html.includes('投递群：') && !html.includes('来源群：'));
}
assert(vm.runInContext('claimModeCell({team_id: 81001})', context).includes('is-personal'));
assert(vm.runInContext('claimModeCell({verified: true})', context).includes('is-no-team'));
assert(vm.runInContext('claimModeCell({})', context).includes('is-inactive'));
assert(vm.runInContext('claimModeCell({claim_mode: "unexpected"})', context).includes('is-inactive'));
""")


def test_credential_reward_autosave_patch_lock_rollback_and_clear():
    run_node(r"""
(async () => {
  vm.runInContext(`
    this.syncs = []; this.toasts = [];
    syncCredentialRewards = (owner, id) => syncs.push({owner, id});
    showToast = (message, kind) => toasts.push({message, kind});
    this.input = {id: "reward-1", value: "22:30", disabled: false,
      dataset: {owner: "990000001", platform: "preview", rewardTask: "daily_spend_reward"}, closest: () => null};
  `, context);
  await vm.runInContext('saveCredentialReward(input)', context);
  assert.equal(posted.length, 1);
  assert.equal(posted[0].path, 'panel/user-settings');
  assert.deepEqual(JSON.parse(JSON.stringify(posted[0].body.supercore_reward_times)), {daily_spend_reward: '22:30'});
  assert.equal(vm.runInContext('credentials.rows[0].supercore_reward_times.daily_spend_reward', context), '22:30');
  await vm.runInContext('input.value = ""; saveCredentialReward(input)', context);
  assert.equal(posted[1].body.supercore_reward_times.daily_spend_reward, '');
  assert.equal(vm.runInContext('credentials.rows[0].supercore_reward_times.daily_login_reward', context), '21:00');
  await vm.runInContext('input.value = "00:10"; saveCredentialReward(input)', context);
  assert.equal(posted.length, 2, 'invalid time must not be posted');
  vm.runInContext(`
    bridge.apiPost = () => new Promise((resolve, reject) => {this.resolveSave=resolve; this.rejectSave=reject;});
    input.value = "23:00";
  `, context);
  const pending = vm.runInContext('saveCredentialReward(input)', context);
  await vm.runInContext('saveCredentialReward(input)', context);
  assert(vm.runInContext('credentials.savingRewards.has("990000001")', context));
  vm.runInContext('rejectSave(new Error("模拟网络失败"))', context);
  await pending;
  assert.equal(vm.runInContext('credentials.rows[0].supercore_reward_times.daily_spend_reward', context), '');
  assert(!vm.runInContext('credentials.savingRewards.has("990000001")', context));
  assert(vm.runInContext('credentials.rewardErrors.get("990000001")', context).includes('模拟网络失败'));
  vm.runInContext('bridge.apiPost = async () => ({}); input.value = "23:30";', context);
  await vm.runInContext('saveCredentialReward(input)', context);
  assert(vm.runInContext('credentials.rewardErrors.get("990000001")', context).includes('未确认保存'));
  assert.equal(vm.runInContext('credentials.rows[0].supercore_reward_times.daily_spend_reward', context), '');
})().catch(error => {console.error(error); process.exit(1);});
""")


def test_credential_paid_switch_saves_per_account_and_preserves_state_on_error():
    run_node(r"""
(async () => {
  vm.runInContext(`
    this.syncs = []; this.toasts = [];
    syncCredentialRewards = (owner, id) => syncs.push({owner, id});
    showToast = (message, kind) => toasts.push({message, kind});
    this.button = {id: "credential-paid-990000002", disabled: false,
      dataset: {owner: "990000002", platform: "preview"}, closest: () => null};
  `, context);
  const html = vm.runInContext('credentialSettingsCell(credentials.rows[1])', context);
  const toggle = html.match(/<button[^>]*data-credential-paid\s[^>]*>/)[0];
  assert(toggle.includes('aria-checked="false"') && !toggle.includes('disabled'));
  await vm.runInContext('saveCredentialPaid(button)', context);
  assert.equal(posted[0].path, 'panel/user-settings');
  assert.equal(posted[0].body.qq, '990000002');
  assert.equal(posted[0].body.paid_checkin, true);
  assert.equal(vm.runInContext('credentials.rows[1].paid_checkin', context), true);
  assert.equal(vm.runInContext('credentials.rows[0].paid_checkin', context), undefined);
  vm.runInContext('bridge.apiPost = async () => {throw new Error("模拟失败")}', context);
  await vm.runInContext('saveCredentialPaid(button)', context);
  assert.equal(vm.runInContext('credentials.rows[1].paid_checkin', context), true);
  assert(vm.runInContext('credentials.rewardErrors.get("990000002")', context).includes('模拟失败'));
})().catch(error => {console.error(error); process.exit(1);});
""")


def test_credential_reward_global_mode_display_save_and_failure_rollback():
    run_node(r"""
(async () => {
  vm.runInContext(`
    syncCredentialRewards = () => {};
    showToast = () => {};
    credentials.rows[0].supercore_reward_times.daily_login_reward = "global";
    this.input = {id: "reward-1", value: "", disabled: false,
      dataset: {owner: "990000001", platform: "preview", rewardTask: "daily_login_reward", rewardMode: "global"}, closest: () => null};
  `, context);
  const cell = vm.runInContext('credentialRewardTimesCell(credentials.rows[0])', context);
  assert(cell.includes('data-follow-global="true"'));
  assert(cell.includes('data-reward-mode="global"'));
  assert(!cell.includes('value="global"'), "native time inputs must not contain a non-time value");
  await vm.runInContext('saveCredentialReward(input)', context);
  assert.equal(posted[0].body.supercore_reward_times.daily_login_reward, 'global');
  assert.equal(vm.runInContext('credentials.rows[0].supercore_reward_times.daily_login_reward', context), 'global');
  await vm.runInContext('input.dataset.rewardMode = "custom"; input.value = "22:30"; saveCredentialReward(input)', context);
  assert.equal(posted[1].body.supercore_reward_times.daily_login_reward, '22:30');
  vm.runInContext('bridge.apiPost = async () => {throw new Error("模拟失败")}; input.value = ""; input.dataset.rewardMode = "global";', context);
  await vm.runInContext('saveCredentialReward(input)', context);
  assert.equal(vm.runInContext('credentials.rows[0].supercore_reward_times.daily_login_reward', context), '22:30');
})().catch(error => {console.error(error); process.exit(1);});
""")


def test_credential_delete_requires_modal_confirmation():
    run_node(r"""
const listeners = {};
const list = elements['credentials-list'];
list.addEventListener = (event, handler) => {listeners[event] = handler;};
const handler = full.split('$("credentials-list").addEventListener("click", (event) => {')[1]
  .split('async function deleteCredential(owner)')[0];
vm.runInContext(`
  this.deleted = [];
  closeCredentialForm = () => {};
  closePickerMenus = () => {};
  openConfirm = (options) => {this.confirmation = options;};
  deleteCredential = async owner => deleted.push(owner);
`, context);
vm.runInContext('$("credentials-list").addEventListener("click", (event) => {' + handler, context);
listeners.click({target: {closest: selector => selector === '[data-credential-action]' ? {disabled: false, dataset: {owner: '990000001'}} : null}});
assert.equal(context.deleted.length, 0);
assert(context.confirmation.title.includes('删除'));
assert(context.confirmation.text.includes('QQ / 微信授权'));
assert.equal(context.confirmation.confirmText, '确认删除');
context.confirmation.onConfirm();
assert.deepEqual(Array.from(context.deleted), ['990000001']);
""")


def test_force_check_locks_controls_refreshes_rows_and_reports_failures():
    run_node(r"""
for (const id of ['credentials-check', 'credentials-open', 'credentials-refresh', 'credentials-status',
  'credential-form', 'credential-content', 'credential-owner', 'credential-confirmed',
  'credential-save', 'credential-error', 'credential-consent']) {
  elements[id] = {textContent: '', value: '', checked: false, disabled: false,
    setAttribute() {}, focus() {}};
}
vm.runInContext('this.toasts = []; showToast = (message, kind) => toasts.push({message, kind});', context);
vm.runInContext('async function loadCredentials(' + full.split('async function loadCredentials(')[1]
  .split('async function saveCredential(')[0], context);
(async () => {
  let resolvePost;
  context.window.AstrBotPluginPage.apiPost = async (path) => {
    posted.push({path});
    return await new Promise(resolve => {resolvePost = resolve;});
  };
  let gets = 0;
  context.window.AstrBotPluginPage.apiGet = async path => {
    assert.equal(path, 'panel/credentials');
    gets++;
    return {credentials: [{owner_qq: '990000001', verified: true, invalid: true}], consent_text: '说明'};
  };
  const pending = vm.runInContext('checkCredentials()', context);
  assert.equal(elements['credentials-check'].disabled, true);
  assert.equal(elements['credentials-refresh'].disabled, true);
  assert.equal(elements['credentials-open'].disabled, true);
  assert.equal(elements['credentials-check'].textContent, '正在检测…');
  await vm.runInContext('checkCredentials()', context);
  assert.equal(posted.length, 1);
  resolvePost({total: 3, valid: 1, invalid: 1, failed: 1, message: '有效 1 份，失效 1 份，检测失败 1 份'});
  await pending;
  assert.equal(posted[0].path, 'panel/credentials/check');
  assert.equal(gets, 1);
  assert.equal(vm.runInContext('credentials.rows[0].invalid', context), true);
  assert(elements['credentials-status'].textContent.includes('检测失败 1 份'));
  assert.equal(elements['credentials-check'].disabled, false);
  assert.equal(elements['credentials-check'].textContent, '强制检测全部');
  context.window.AstrBotPluginPage.apiPost = async () => {throw Error('凭证检测正在进行，请稍后再试。');};
  await vm.runInContext('checkCredentials()', context);
  assert(elements['credentials-status'].textContent.includes('正在进行'));
  assert.equal(gets, 1);
  assert.equal(elements['credentials-refresh'].disabled, false);
  assert.equal(vm.runInContext('credentials.loading', context), false);
  context.window.AstrBotPluginPage.apiPost = async () => ({total: 0, valid: 0, invalid: 0, failed: 0, message: '共 0 份'});
  context.window.AstrBotPluginPage.apiGet = async () => {throw Error('synthetic load failure');};
  await vm.runInContext('checkCredentials()', context);
  assert(elements['credentials-status'].textContent.includes('共 0 份'));
  assert(elements['credentials-status'].textContent.includes('列表刷新失败'));
})().catch(error => {console.error(error); process.exitCode = 1;});
""")
