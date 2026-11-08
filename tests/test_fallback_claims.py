"""Issue #46: 晚间静默兜底领取，全部使用合成账号和响应。"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from conftest import TEST_FLOW_MAP
from test_issue30_supercore import freeze_clock, full_quota as supercore_quota
from test_plugin_smoke import panel_call
from test_silent_mode import (
    PERSONAL_OWNER, envelope, save_credential, setup, team_info,
)


def full_quota(*, paid_remain=0, **kwargs):
    data = json.loads(supercore_quota(**kwargs)["data"])
    data["holdList"][str(TEST_FLOW_MAP["paid_checkin"])]["remain"] = paid_remain
    return envelope(data)


def prepare(tmp_path, monkeypatch, *, hour=23, minute=30, day=8):
    module, plugin, context = setup(tmp_path)
    dt = datetime(2026, 11, day, hour, minute, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, dt)
    save_credential(plugin)

    async def no_sleep(_):
        pass

    plugin.activity._sleep = no_sleep
    return module, plugin, context


@pytest.mark.parametrize("value", ["23:46", "23:59", "24:00", "bad", 2330, False, None])
def test_fallback_time_rejects_invalid_values(tmp_path, monkeypatch, value):
    module, plugin, _ = prepare(tmp_path, monkeypatch)
    result = panel_call(module, plugin, "panel_save_settings", body={"fallback_claim_time": value})
    assert result[0] == "error" and result[2] == 400
    assert plugin.store.settings_snapshot()["fallback_claim_time"] == "23:30"


def test_fallback_time_defaults_disable_normalization_and_reset_validation(tmp_path, monkeypatch):
    module, plugin, _ = prepare(tmp_path, monkeypatch)
    assert plugin.store.settings_snapshot()["fallback_claim_time"] == "23:30"
    runner = plugin._scheduler._runners["fallback_claim"]
    dt = datetime(2026, 11, 8, 22, 0, tzinfo=module.timeutil.TZ)
    assert runner._next_time(dt).strftime("%H:%M") == "23:30"
    for patch in (
        {"month_end_reset_time": "23:30"},
        {"month_end_reset_time": "23:00"},
        {"fallback_claim_time": "23:45", "month_end_reset_time": "23:45"},
    ):
        result = panel_call(module, plugin, "panel_save_settings", body=patch)
        assert result[0] == "error" and result[2] == 400
    plugin.store.update_settings({"fallback_claim_time": " 23:5 "})
    assert plugin.store.settings_snapshot()["fallback_claim_time"] == "23:05"
    plugin.store.update_settings({"fallback_claim_time": ""})
    assert runner._next_time(dt) is None
    asyncio.run(plugin._run_fallback_claims())
    assert plugin.client.calls == []
    plugin.store.update_settings({"fallback_claim_time": "23:45", "month_end_reset_time": ""})
    assert plugin.store.settings_snapshot()["fallback_claim_time"] == "23:45"


def test_old_early_reset_settings_upgrade_without_crashing(tmp_path):
    from core.store import Store

    (tmp_path / "settings.json").write_text(
        json.dumps({"month_end_reset_time": "23:00"}), encoding="utf-8"
    )
    store = Store(tmp_path)
    assert store.settings_snapshot()["month_end_reset_time"] == "23:00"
    assert store.settings_snapshot()["fallback_claim_time"] == ""


def test_late_login_retries_daily_and_supercore_once_without_messages(tmp_path, monkeypatch):
    module, plugin, context = prepare(tmp_path, monkeypatch, hour=21, minute=0)
    owner = PERSONAL_OWNER
    plugin.store.record_supercore_identity("aiocqhttp", owner, "supercore")
    plugin.store.set_supercore_reward_times("aiocqhttp", owner, {
        "daily_task": "", "login_streak_reward": "",
    })
    plugin.store.set_failure_notify("aiocqhttp", owner, True)
    plugin.client.responses.extend([
        team_info(owner), full_quota(daily_remain=1),
        envelope({"ret": 40006, "msg": "请登录游戏后再来"}),
    ])
    asyncio.run(plugin._run_personal_claims("20:50", "2026-11-08"))
    plugin.client.responses.extend([
        team_info(owner), full_quota(),
        envelope({"ret": 40006, "msg": "请登录游戏后再来"}),
    ])
    asyncio.run(plugin._run_supercore_rewards())
    assert plugin.store.supercore_rewards_today()[owner]["daily_login_reward"]["status"] == "not_logged_in"
    context.sent.clear()
    plugin.client.calls.clear()
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 8, 23, 30, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([
        team_info(owner), full_quota(daily_remain=1),
        envelope({"ret": 0}), full_quota(daily_remain=0),
        envelope({"ret": 0}), full_quota(daily_remain=0, login_reward_remain=0),
    ])
    asyncio.run(plugin._run_fallback_claims())
    writes = [flow for flow in plugin.client.calls if flow not in (522109, 521971)]
    assert writes == [TEST_FLOW_MAP["daily_checkin"], TEST_FLOW_MAP["daily_login_reward"]]
    assert plugin.store.owner_claim(owner, "fallback")["status"] == "claimed"
    assert plugin.store.supercore_rewards_today()[owner]["daily_login_reward"]["status"] == "claimed"
    assert context.sent == []
    plugin.client.calls.clear()
    asyncio.run(plugin._run_fallback_claims())
    assert plugin.client.calls == []
    assert plugin.client.responses == []


@pytest.mark.parametrize("identity", ["supercore", "non_supercore", "unknown"])
def test_fallback_respects_identity_disabled_tasks_and_claimed_quota(tmp_path, monkeypatch, identity):
    _, plugin, context = prepare(tmp_path, monkeypatch)
    owner = PERSONAL_OWNER
    if identity != "unknown":
        plugin.store.record_supercore_identity("aiocqhttp", owner, identity)
    if identity != "non_supercore":
        plugin.store.set_supercore_reward_times("aiocqhttp", owner, {
            "daily_login_reward": "", "daily_task": "", "login_streak_reward": "",
            "daily_spend_reward": "23:40",
        })
    plugin.client.responses.extend([team_info(owner), full_quota(daily_remain=0)])
    asyncio.run(plugin._run_fallback_claims())
    assert plugin.client.calls == [522109, 521971]
    assert context.sent == []


def test_fallback_paid_and_team_rewards_share_prechecks_and_readback(tmp_path, monkeypatch):
    _, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.store.update_settings({"auto_team_rewards": True})
    def quota_state(*, paid=1, gift=1, tier=1):
        data = json.loads(full_quota()["data"])
        for key, remain in (("paid_checkin", paid), ("team_gift", gift)):
            data["holdList"][str(TEST_FLOW_MAP[key])] = {"remain": remain, "giftQualified": 1}
        for points in (10, 50, 100, 200, 300):
            data["holdList"][str(TEST_FLOW_MAP[f"team_points_{points}"])] = {
                "remain": tier, "giftQualified": int(points == 10),
            }
        return envelope(data)

    from test_silent_mode import team_points_payload
    plugin.client.responses.extend([
        team_info(), quota_state(), envelope({"ret": 0}), quota_state(paid=0),
        envelope({"ret": 0}), quota_state(paid=0, gift=0),
        team_points_payload(12), envelope({"ret": 0}), quota_state(paid=0, gift=0, tier=0),
    ])
    asyncio.run(plugin._run_fallback_claims())
    assert [flow for flow in plugin.client.calls if flow not in (522109, 521971, 522121)] == [
        TEST_FLOW_MAP["paid_checkin"], TEST_FLOW_MAP["team_gift"], TEST_FLOW_MAP["team_points_10"],
    ]
    assert context.sent == []


def test_fallback_invalid_credential_is_silent_until_regular_slot(tmp_path, monkeypatch):
    module, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.client.responses.extend([{"ret": 7001, "data": {}}])
    asyncio.run(plugin._run_fallback_claims())
    assert plugin.credentials.get(PERSONAL_OWNER)["invalid"] is True
    assert context.sent == []
    assert not plugin.store.notice_sent_ever(PERSONAL_OWNER, "invalid_credential")
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 9, 9, 50, tzinfo=module.timeutil.TZ))
    asyncio.run(plugin._run_claims())
    assert len(context.sent) == 1


def test_fallback_does_not_repeat_confirmed_ineligible_flow(tmp_path, monkeypatch):
    _, plugin, _ = prepare(tmp_path, monkeypatch)
    plugin.store.update_settings({"auto_team_rewards": True})
    plugin.client.responses.extend([
        team_info(), full_quota(paid_remain=1), envelope({"ret": 40004}),
    ])
    asyncio.run(plugin.activity.claim_one_owner(PERSONAL_OWNER, tasks=["paid_checkin"]))
    plugin.client.calls.clear()
    from test_silent_mode import team_points_payload
    plugin.client.responses.extend([team_info(), full_quota(paid_remain=1), team_points_payload(0)])
    asyncio.run(plugin._run_fallback_claims())
    assert TEST_FLOW_MAP["paid_checkin"] not in plugin.client.calls


@pytest.mark.parametrize("end", [(9, 0, 0), (30, 23, 59)])
def test_fallback_stops_writes_after_midnight_or_month_end_reset(tmp_path, monkeypatch, end):
    module, plugin, context = prepare(tmp_path, monkeypatch, day=30 if end[0] == 30 else 8)
    plugin.store.update_settings({"auto_team_rewards": True})
    plugin.client.responses.extend([team_info(), full_quota(daily_remain=1, paid_remain=1), envelope({"ret": 0}), full_quota(paid_remain=1)])

    async def advance_clock(_):
        day, hour, minute = end
        monkeypatch.setattr(plugin.activity, "clock", lambda: datetime(2026, 11, day, hour, minute, tzinfo=module.timeutil.TZ))

    plugin.activity._sleep = advance_clock
    asyncio.run(plugin._run_fallback_claims())
    assert TEST_FLOW_MAP["paid_checkin"] not in plugin.client.calls
    assert context.sent == []


def test_fallback_does_not_send_deferred_personal_failure_or_reward_notices(tmp_path, monkeypatch):
    module, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.store.set_failure_notify("aiocqhttp", PERSONAL_OWNER, True)
    plugin.client.responses.extend([
        team_info(), full_quota(daily_remain=1),
        envelope({"ret": 40006, "msg": "请登录游戏后再来"}),
    ])
    asyncio.run(plugin._run_fallback_claims())
    asyncio.run(plugin._flush_pending_personal_failure_notices(module.timeutil.now()))
    assert context.sent == []


@pytest.mark.parametrize("status", ["claimed", "already", "ineligible", "pending", "not_supercore"])
def test_supercore_terminal_results_are_not_retried(tmp_path, monkeypatch, status):
    _, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.store.record_supercore_identity("aiocqhttp", PERSONAL_OWNER, "supercore")
    plugin.store.set_supercore_reward_times("aiocqhttp", PERSONAL_OWNER, {
        "daily_task": "", "login_streak_reward": "",
    })
    plugin.store.finish_supercore_reward(PERSONAL_OWNER, "daily_login_reward", status)
    plugin.client.responses.extend([team_info(), full_quota()])
    asyncio.run(plugin._run_fallback_claims())
    assert plugin.client.calls == [522109, 521971]
    assert context.sent == []


def test_fallback_refresh_retry_cannot_cross_midnight(tmp_path, monkeypatch):
    module, plugin, _ = prepare(tmp_path, monkeypatch)
    plugin.client.responses.extend([team_info(), full_quota(daily_remain=1), {"ret": 7001}])

    async def refresh(_):
        monkeypatch.setattr(plugin.activity, "clock", lambda: datetime(2026, 11, 9, 0, 0, tzinfo=module.timeutil.TZ))
        return True

    monkeypatch.setattr(plugin.activity, "_try_refresh_credential", refresh)
    asyncio.run(plugin._run_fallback_claims())
    assert plugin.client.calls.count(TEST_FLOW_MAP["daily_checkin"]) == 1
    assert plugin.store.owner_claim(PERSONAL_OWNER, "fallback")["status"] == "failed"


def test_fallback_schedule_ui_wires_clearable_time_field():
    root = Path(__file__).resolve().parents[1]
    html = (root / "pages/manage/index.html").read_text(encoding="utf-8")
    js = (root / "pages/manage/app.js").read_text(encoding="utf-8")
    assert 'id="fallback-claim-time"' in html
    assert '"fallback-claim-time": "fallback_claim_time"' in js
    assert 'settings.fallback_claim_time ?? "23:30"' in js
    assert '["fallback-claim-time", "兜底领取时刻"]' in js


def test_fallback_has_its_own_schedule_card_and_scope_description():
    root = Path(__file__).resolve().parents[1]
    html = (root / "pages/manage/index.html").read_text(encoding="utf-8")
    cards = [part.split("</fieldset>", 1)[0] for part in html.split('<fieldset class="schedule-card">')[1:]]
    assert len(cards) == 5
    for number, (card, title) in enumerate(zip(cards, (
        "签到提醒", "自动签到", "兜底领取", "月末总结", "活动地址巡检",
    )), 1):
        assert f'<span class="schedule-index">{number:02d}</span>{title}</legend>' in card
    automatic, fallback = cards[1:3]
    assert 'id="fallback-claim-time"' not in automatic
    assert 'id="claim-time-source"' in automatic
    assert 'id="fallback-claim-time"' in fallback
    assert 'id="claim-time-source"' not in fallback
    for text in (
        "独立于常规自动签到时刻运行", "全程不发送群消息", "每日签到、消费签到",
        "「自动领取范围」开启时包含成行礼与已达档位礼包",
        "已确认超核成员", "本人已开启且到点的专属奖励",
        "默认 23:30，留空关闭", "不得晚于 23:45", "必须早于月末失效解散时刻",
    ):
        assert text in fallback
    assert html.count('id="fallback-claim-time"') == 1


def test_team_fallback_persists_official_checkin_and_next_day_history(tmp_path, monkeypatch):
    from test_plugin_smoke import consume
    from test_silent_mode import GROUP, group_event, team_points_payload

    module, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.client.responses.extend([team_info(), team_points_payload(5)])
    consume(plugin.cmd_create_team(group_event(sender=PERSONAL_OWNER)))
    team = plugin.store.teams()[0]
    context.sent.clear()
    plugin.client.calls.clear()
    plugin.client.responses.extend([
        team_info(), full_quota(daily_remain=1), envelope({"ret": 0}), full_quota(),
    ])
    asyncio.run(plugin._run_fallback_claims())
    team = plugin.store.get_team(team["team_id"])
    member_id = team["activity_order"][0]
    assert team["gift_states"][member_id]["checkin"] == "done"
    assert plugin.store.day_record(team["team_id"])["claims"][member_id]["status"] == "claimed"
    assert context.sent == []
    assert plugin.client.responses == []
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 9, 9, 0, tzinfo=module.timeutil.TZ))
    _, overview = panel_call(module, plugin, "panel_overview")
    assert overview["fallback_claims"][PERSONAL_OWNER]["day"] == "2026-11-08"
    assert overview["schedule"]["next_fallback_claim"] == "2026-11-09T23:30:00+08:00"
    note = plugin._fallback_claim_note(PERSONAL_OWNER)
    assert "2026-11-08" in note and "已自动领取今日签到积分" in note
    assert plugin.store.owner_claims_today() == {}
    plugin.store.delete_team(team["team_id"])
    text = asyncio.run(plugin._personal_status(f"aiocqhttp:GroupMessage:{GROUP}", PERSONAL_OWNER))
    assert "最近兜底（2026-11-08）" in text


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed for the shipped UI")
def test_fallback_ui_default_clear_and_dated_result_rendering():
    script = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const schedule = full.split("/* ------------------------------------------------------------------ 定时与设置 */")[1].split("/* ------------------------------------------------------------------ 居中确认弹窗 */")[0];
const elements = {};
const el = id => elements[id] ||= {value: "", innerHTML: "", textContent: "", dataset: {}, setAttribute() {}, getAttribute() {return null;}};
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {documentElement: {dataset: {scheme: "light"}}, addEventListener() {}, getElementById: el},
  Intl, Date, Set, Map, URL, console,
});
const statuses = full.slice(full.indexOf("function claimEntryFor("), full.indexOf("function supercoreStatusBadge("));
vm.runInContext(prefix + "\n" + schedule + "\n" + statuses, context);
vm.runInContext(`
state.overview = {settings: {}, claim_tasks: [{id: "daily_checkin", label: "每日签到"}]};
fillSchedule();
this.defaultTime = $("fallback-claim-time").value;
state.overview.settings.fallback_claim_time = "";
fillSchedule();
this.disabledTime = $("fallback-claim-time").value;
state.overview.fallback_claims = {synthetic: {day: "2026-11-08", tasks: [{task: "daily_checkin", status: "claimed"}]}};
this.historyHTML = fallbackClaimDetails("synthetic");
this.patchKey = SCHEDULE_TIME_FIELDS["fallback-claim-time"];
`, context);
assert.equal(context.defaultTime, "23:30");
assert.equal(context.disabledTime, "");
assert.equal(context.patchKey, "fallback_claim_time");
assert(context.historyHTML.includes("2026-11-08") && context.historyHTML.includes("每日签到：已领取"));
'''
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    result = subprocess.run([shutil.which("node"), "-e", script, str(app)], capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr


def test_unknown_identity_explicitly_enabled_task_still_skipped_by_fallback(tmp_path, monkeypatch):
    _, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.store.set_supercore_reward_times("aiocqhttp", PERSONAL_OWNER, {"daily_login_reward": "21:00"})
    plugin.client.responses.extend([team_info(), full_quota()])
    asyncio.run(plugin._run_fallback_claims())
    assert plugin.client.calls == [522109, 521971]
    assert context.sent == []


def test_fallback_runs_paid_checkin_even_with_team_reward_switch_off(tmp_path, monkeypatch):
    _, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.client.responses.extend([
        team_info(), full_quota(paid_remain=1), envelope({"ret": 0}), full_quota(),
    ])
    asyncio.run(plugin._run_fallback_claims())
    assert TEST_FLOW_MAP["paid_checkin"] in plugin.client.calls
    assert TEST_FLOW_MAP["team_gift"] not in plugin.client.calls
    assert context.sent == []


def test_fallback_composite_rewards_retry_only_unfinished_tiers(tmp_path, monkeypatch):
    _, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.store.record_supercore_identity("aiocqhttp", PERSONAL_OWNER, "supercore")
    plugin.store.set_supercore_reward_times("aiocqhttp", PERSONAL_OWNER, {
        "daily_login_reward": "", "daily_task": "",
    })
    plugin.store.finish_supercore_reward(PERSONAL_OWNER, "login_streak_reward", "claimed")
    plugin.store.record_flow_ineligible(PERSONAL_OWNER, TEST_FLOW_MAP["login_streak_28"], "2026-11-08")
    plugin.client.responses.extend([
        team_info(), full_quota(streak_7_remain=0), envelope({"ret": 0}),
        full_quota(streak_7_remain=0, streak_15_remain=0),
    ])
    asyncio.run(plugin._run_fallback_claims())
    assert [flow for flow in plugin.client.calls if flow not in (522109, 521971)] == [TEST_FLOW_MAP["login_streak_15"]]
    assert context.sent == []


def test_fallback_dedup_survives_reload_time_change_and_concurrent_runs(tmp_path, monkeypatch):
    module, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.client.responses.extend([team_info(), full_quota()])

    async def run_twice():
        await asyncio.gather(plugin._run_fallback_claims(), plugin._run_fallback_claims())

    asyncio.run(run_twice())
    assert plugin.client.calls == [522109, 521971]
    store_class = type(plugin.store)
    plugin.store = store_class(plugin.store.settings_path.parent, clock=lambda: module.timeutil.now())
    plugin.store.update_settings({"fallback_claim_time": "23:00"})
    plugin.activity.store = plugin.store
    plugin.client.calls.clear()
    asyncio.run(plugin._run_fallback_claims())
    assert plugin.client.calls == []
    assert context.sent == []
