"""Execute shipped unbinding controls and confirmation flow with fictional data."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed for shipped UI tests")
def test_unbind_confirmation_cancel_success_failure_and_rendering():
    root = Path(__file__).resolve().parents[1]
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const full = fs.readFileSync(process.argv[1], 'utf8');
const prefix = full.split('/* ------------------------------------------------------------------ 绑定 */')[0];
const confirm = full.slice(full.indexOf('let confirmState = null;'), full.indexOf('$("confirm-modal").addEventListener'));
const click = full.slice(full.indexOf('document.addEventListener("click", async (event) => {'), full.indexOf('$("picker-reset").addEventListener'));
const elements = {};
const get = id => elements[id] ||= {hidden:true, disabled:false, textContent:'', classList:{toggle() {}}, focus(){}, addEventListener(){}};
let handler;
const calls = [];
let mode = 'ok';
const context = vm.createContext({
  window: {AstrBotPluginPage: {apiPost: async (path, body) => {
    calls.push([path, body]);
    if (mode === 'error') throw new Error('后端拒绝解绑');
    if (mode === 'invalid') return {unmapped:false};
    return {unmapped:true};
  }}, matchMedia: () => ({matches:false})},
  document: {documentElement:{dataset:{scheme:'light'}}, getElementById:get, activeElement:{focus(){}}, addEventListener(kind, fn){if(kind==='click') handler=fn;}},
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + '\n' + confirm + '\n' + click, context);
vm.runInContext(`
const team = {team_id:'fictional-team', server_team_id:8123, members:[]};
const member = {member_id:'22', qq:'990000002', uid:'990000002', label:'活动远帆<', group_label:'群远帆', number:1, mapped:true, points:7, leader:true, has_usable_credential:false};
team.members.push(member);
state.overview = {teams:[team], settings:{}};
this.memberHTML = memberRow(member, team);
this.unmappedHTML = memberRow({...member,mapped:false},team);
let refreshes=0, renders=0;
const toasts=[];
loadOverview = async () => {refreshes++;};
renderAll = () => {renders++;};
showToast = (text,kind) => toasts.push([text,kind]);
this.readResults = () => ({refreshes,renders,toasts});
`, context);
assert(context.memberHTML.includes('data-action="member-unbind"'));
assert(context.memberHTML.includes('活动远帆&lt;'));
assert(!context.unmappedHTML.includes('data-action="member-unbind"'));
const target={dataset:{action:'member-unbind',team:'fictional-team',member:'22'},classList:{contains:()=>false}};
const event={target:{closest:()=>target}};
(async () => {
  await handler(event);
  assert.equal(calls.length,0);
  assert.equal(get('confirm-modal').hidden,false);
  assert(get('confirm-text').textContent.includes('活动远帆<'));
  assert(get('confirm-text').textContent.includes('群远帆'));
  assert(get('confirm-text').textContent.includes('QQ 相同，后续同步时会按现有规则自动重新绑定'));
  vm.runInContext('closeConfirm()',context);
  assert.equal(calls.length,0);
  await handler(event);
  await vm.runInContext('runConfirm()',context);
  assert.equal(calls.length,1);
  assert.equal(calls[0][0],'panel/teams/fictional-team/unmapping');
  assert.equal(calls[0][1].qq,'990000002');
  assert.equal(calls[0][1].member_id,'22');
  assert.equal(context.readResults().refreshes,1);
  assert.equal(context.readResults().renders,1);
  for (const failure of ['error','invalid']) {
    mode=failure;
    await handler(event);
    await vm.runInContext('runConfirm()',context);
    assert.equal(context.readResults().refreshes,1);
    assert.equal(context.readResults().renders,1);
    assert.equal(context.readResults().toasts.at(-1)[1],'bad');
  }
  assert.equal(get('confirm-modal').hidden,true);
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    subprocess.run([shutil.which("node"), "-e", script, str(root / "pages/manage/app.js")], check=True, capture_output=True, text=True, encoding="utf-8")
    css = (root / "pages/manage/style.css").read_text(encoding="utf-8")
    rule = css.split(".member-unbind {", 1)[1].split("}", 1)[0]
    assert "position: absolute" in rule and "right: 10px" in rule
    assert "border-color: #c53434" in rule and "background: #ffffff" in rule


def test_management_command_examples_use_new_groups():
    root = Path(__file__).resolve().parents[1]
    html = (root / "pages/manage/index.html").read_text(encoding="utf-8")
    js = (root / "pages/manage/app.js").read_text(encoding="utf-8")
    assert "超核凭证 删除" in html
    assert "超核功能 开启 / 超核功能 关闭" in html
    assert "超核功能 开启 / 超核功能 关闭" in js
    for source in (html, js):
        assert "超核 删除凭证" not in source
        assert "超核 开启 / 关闭" not in source
