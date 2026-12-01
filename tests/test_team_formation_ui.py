"""Render shipped cards/UI: formation is not a join date or a fabricated score."""

import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from core import timeutil
from test_reminder import render, server_team, status_card


@pytest.mark.parametrize("state,caption", [
    ("collecting", "集结中 3/5"),
    ("awaiting_confirmation", "已满员，等待队长开队"),
    ("unknown", "开队状态待确认"),
    ("ready", "首次确认开队第 2 天"),
])
def test_status_card_uses_confirmation_date_and_unknown_points(state, caption):
    roster = server_team()
    roster.update(formation_state=state, current_mate=3, limit_mate=5,
                  formed_on="2026-11-08", server_points=None)
    template, data = status_card(team=roster, now=datetime(2026, 11, 9, 10, tzinfo=timeutil.TZ))
    html = render(template, data)
    assert caption in html
    assert 'class="points-value">—</span>' in html
    assert "积分待同步" in html
    assert "成行第" not in html


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js exercises the shipped UI")
def test_manage_team_headers_distinguish_formation_states_and_unknown_score():
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert/strict");
const source = fs.readFileSync(process.argv[1], "utf8");
const prefix = source.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const elements = {};
const context = vm.createContext({
  window: {matchMedia: () => ({matches: false}), AstrBotPluginPage: {}},
  document: {documentElement: {dataset: {scheme: "light"}}, addEventListener() {},
    getElementById: id => elements[id] ||= {innerHTML: "", textContent: "", hidden: false, dataset: {}}},
  Intl, Date, Map, Set, URL, console,
});
vm.runInContext(prefix, context);
vm.runInContext(`
state.overview = {activity: {active: true, days_left: 20}, schedule: {}, settings: {}, bindings: [], teams: []};
const variants = [
  ["collecting", "集结中 3/5"],
  ["awaiting_confirmation", "已满员，等待队长开队"],
  ["unknown", "开队状态待确认"],
  ["ready", "已确认开队"],
];
this.headers = variants.map(([formation_state, formation_label]) => renderTeam({
  team_id: formation_state, name: "虚构集结小队", platform_id: "bot", group_id: "123456",
  server_team_id: "8123", bound: true, day_index: 2, points: null, points_known: false,
  formation_state, formation_label, done_today: 0, member_count: 0, members: [], rewards: [], gifts: [],
}));
`, context);
for (const [index, caption] of ["集结中 3/5", "已满员，等待队长开队", "开队状态待确认"].entries()) {
  assert(context.headers[index].includes(caption));
  assert(!context.headers[index].includes("成行第"));
  assert(!context.headers[index].includes("首次确认开队第"));
}
assert(context.headers[3].includes('首次确认开队第 <span class="num">2</span> 天'));
for (const html of context.headers) {
  assert(html.includes("积分待同步"));
  assert(html.includes('class="points-value">—</span>'));
}
'''
    subprocess.run([shutil.which("node"), "-e", script, str(app)], check=True, capture_output=True, text=True, timeout=10)
