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
    module, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.store.update_settings({"auto_team_rewards": True})
    plugin.store.set_paid_checkin("aiocqhttp", PERSONAL_OWNER, True)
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
    note_claimed = plugin._fallback_claim_note(PERSONAL_OWNER)
    assert "消费签到：已领取" in note_claimed
    assert "小队成行礼：已领取" in note_claimed
    assert "小队积分档位奖励：已领取" in note_claimed
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 9, 23, 30, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([
        team_info(), quota_state(paid=0, gift=0, tier=0), team_points_payload(12),
    ])
    asyncio.run(plugin._run_fallback_claims())
    note_already = plugin._fallback_claim_note(PERSONAL_OWNER)
    assert "每日签到：今日签到积分已领取" in note_already
    assert "消费签到：今日已领取" in note_already
    assert "小队成行礼：此前已领" in note_already
    assert "小队积分档位奖励：此前已领" in note_already
    assert "小队成行礼：今日" not in note_already
    assert "小队积分档位奖励：今日" not in note_already


def test_fallback_invalid_credential_notifies_once_and_stays_quiet_afterwards(tmp_path, monkeypatch):
    module, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.client.responses.extend([{"ret": 7001, "data": {}}])
    asyncio.run(plugin._run_fallback_claims())
    assert plugin.credentials.get(PERSONAL_OWNER)["invalid"] is True
    # 失效在接口返回时立即通知（含夜间），不等到下一个领取时刻。
    assert len(context.sent) == 1
    assert plugin.store.notice_sent_ever(PERSONAL_OWNER, "invalid_credential")
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 9, 9, 50, tzinfo=module.timeutil.TZ))
    asyncio.run(plugin._run_claims())
    assert len(context.sent) == 1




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


@pytest.mark.parametrize("status", ["claimed", "already", "not_supercore"])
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
    assert len(cards) == 7
    for number, (card, title) in enumerate(zip(cards, (
        "签到提醒", "普通自动签到", "超核专属奖励", "兜底领取", "月末总结", "凭证巡检", "活动地址巡检",
    )), 1):
        legend = card.split("</legend>", 1)[0]
        assert f'<span class="schedule-index">{number:02d}</span>{title}' in legend
    automatic, supercore, fallback = cards[1:4]
    assert 'id="supercore-time-source"' not in automatic
    assert 'id="supercore-time-source"' in supercore
    assert 'id="supercore-time-input"' in supercore
    assert 'id="daily-claim-enabled"' in automatic
    assert 'id="supercore-rewards-enabled"' in supercore
    assert 'id="fallback-daily-enabled"' in fallback
    assert 'id="fallback-supercore-enabled"' in fallback
    assert 'id="fallback-claim-time"' not in automatic
    assert 'id="claim-time-source"' in automatic
    assert 'id="fallback-claim-time"' in fallback
    assert 'id="claim-time-source"' not in fallback
    for text in (
        "独立于常规自动签到时刻运行", "全程不发送群消息", "每日签到、本人开启的消费签到",
        "按「自动领取范围」包含成行礼与档位礼包",
        "已确认超核成员", "本人已开启、已到点的项目",
        "默认 23:30，留空关闭", "不得晚于 23:45", "必须早于月末失效解散时刻",
    ):
        assert text in fallback
    assert html.count('id="fallback-claim-time"') == 1


def test_team_fallback_persists_official_checkin_and_next_day_history(tmp_path, monkeypatch):
    from test_plugin_smoke import consume
    from test_silent_mode import GROUP, group_event, team_points_payload

    module, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.store.update_settings({"auto_team_rewards": True})
    plugin.client.responses.extend([team_info(), team_points_payload(5)])
    consume(plugin.cmd_create_team(group_event(sender=PERSONAL_OWNER)))
    team = plugin.store.teams()[0]
    context.sent.clear()
    plugin.client.calls.clear()
    plugin.client.responses.extend([
        team_info(), full_quota(daily_remain=1), envelope({"ret": 0}), full_quota(), team_points_payload(5),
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
    assert "2026-11-08" in note and "今日签到积分领取成功" in note
    assert "小队成行礼：此前已领" in note
    assert "小队成行礼：今日" not in note
    assert plugin.store.owner_claims_today() == {}
    plugin.store.delete_team(team["team_id"])
    text = asyncio.run(plugin._personal_status(f"aiocqhttp:GroupMessage:{GROUP}", PERSONAL_OWNER))
    assert "最近兜底（2026-11-08）" in text
    assert "小队成行礼：此前已领" in text
    assert "小队成行礼：今日" not in text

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
state.overview.claim_tasks = [
  {id: "daily_checkin", label: "每日签到"},
  {id: "paid_checkin", label: "消费签到"},
  {id: "team_gift", label: "小队成行礼"},
  {id: "team_point_tiers", label: "小队积分档位奖励"},
];
state.overview.fallback_claims = {
  synthetic: {
    day: "2026-11-08",
    tasks: [
      {task: "daily_checkin", status: "already"},
      {task: "paid_checkin", status: "already"},
      {task: "team_gift", status: "already"},
      {task: "team_point_tiers", status: "claimed"},
    ],
  },
  priorTier: {
    day: "2026-11-09",
    tasks: [
      {task: "daily_checkin", status: "claimed"},
      {task: "team_gift", status: "claimed"},
      {task: "team_point_tiers", status: "already"},
    ],
  },
};
this.historyHTML = fallbackClaimDetails("synthetic");
this.priorTierHTML = fallbackClaimDetails("priorTier");
this.patchKey = SCHEDULE_TIME_FIELDS["fallback-claim-time"];
`, context);
assert.equal(context.defaultTime, "23:30");
assert.equal(context.disabledTime, "");
assert.equal(context.patchKey, "fallback_claim_time");
assert(context.historyHTML.includes("2026-11-08"));
assert(context.historyHTML.includes("每日签到：今日已领"));
assert(context.historyHTML.includes("消费签到：今日已领"));
assert(context.historyHTML.includes("小队成行礼：此前已领"));
assert(!context.historyHTML.includes("小队成行礼：今日"));
assert(context.historyHTML.includes("小队积分档位奖励：已领取"));
assert(context.priorTierHTML.includes("每日签到：已领取"));
assert(context.priorTierHTML.includes("小队成行礼：已领取"));
assert(context.priorTierHTML.includes("小队积分档位奖励：此前已领"));
assert(!context.priorTierHTML.includes("小队积分档位奖励：今日"));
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
    plugin.store.set_paid_checkin("aiocqhttp", PERSONAL_OWNER, True)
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
    plugin.store.record_flow_ineligible(PERSONAL_OWNER, TEST_FLOW_MAP["login_streak_28"], "2026-11-08", "unreachable")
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


def test_issue49_ac1_day_conclusion_deduplicates_across_all_auto_entries_and_resets_next_day(
    tmp_path, monkeypatch
):
    """#49 验收 1：累登礼返回「签到天数不足」后，同一天的后续领取时刻、超核奖励时刻、兜底都不再请求该档；第二天会再请求一次；面板代领不受影响并更新当天结论。"""
    module, plugin, context = prepare(tmp_path, monkeypatch, hour=9, minute=50, day=8)
    owner = PERSONAL_OWNER
    plugin.store.update_settings({"auto_team_rewards": False})
    plugin.store.record_supercore_identity("aiocqhttp", owner, "supercore")
    plugin.store.set_supercore_reward_times(
        "aiocqhttp",
        owner,
        {
            "daily_login_reward": "",
            "daily_task": "",
            "login_streak_reward": "20:50",
        },
    )

    # 09:50 普通签到不领累登礼；20:50 超核任务再独立尝试 15/28 天档。
    plugin.client.responses.extend([
        team_info(owner),
        full_quota(daily_remain=1, streak_7_remain=0, streak_15_remain=1, streak_28_remain=1),
        envelope({"ret": 0}),
        full_quota(daily_remain=0, streak_7_remain=0, streak_15_remain=1, streak_28_remain=1),
    ])
    asyncio.run(plugin._run_claims())
    assert TEST_FLOW_MAP["login_streak_15"] not in plugin.client.calls
    assert TEST_FLOW_MAP["login_streak_28"] not in plugin.client.calls

    # 同一天 16:50（后续领取时刻）、20:50（超核奖励时刻）、23:30（晚间兜底）：均不再请求 15/28 天档
    plugin.client.calls.clear()
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 8, 16, 50, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([
        team_info(owner),
        full_quota(daily_remain=0, streak_7_remain=0, streak_15_remain=1, streak_28_remain=1),
    ])
    asyncio.run(plugin._run_claims())
    assert TEST_FLOW_MAP["login_streak_15"] not in plugin.client.calls
    assert TEST_FLOW_MAP["login_streak_28"] not in plugin.client.calls

    plugin.client.calls.clear()
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 8, 20, 50, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([
        team_info(owner),
        full_quota(daily_remain=0, streak_7_remain=0, streak_15_remain=1, streak_28_remain=1),
        envelope({"ret": 40006, "msg": "签到天数不足"}),
        envelope({"ret": 40006, "msg": "签到天数不足"}),
    ])
    asyncio.run(plugin._run_supercore_rewards())
    assert plugin.client.calls.count(TEST_FLOW_MAP["login_streak_15"]) == 1
    assert plugin.client.calls.count(TEST_FLOW_MAP["login_streak_28"]) == 1
    plugin.client.calls.clear()
    asyncio.run(plugin._run_supercore_rewards())
    assert plugin.client.calls == []

    plugin.client.calls.clear()
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 8, 23, 30, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([
        team_info(owner),
        full_quota(daily_remain=0, streak_7_remain=0, streak_15_remain=1, streak_28_remain=1),
    ])
    asyncio.run(plugin._run_fallback_claims())
    assert TEST_FLOW_MAP["login_streak_15"] not in plugin.client.calls
    assert TEST_FLOW_MAP["login_streak_28"] not in plugin.client.calls

    # 面板手动代领不受当天结论限制，照常执行
    plugin.client.calls.clear()
    plugin.client.responses.extend([
        team_info(owner),
        full_quota(daily_remain=0, streak_7_remain=0, streak_15_remain=1, streak_28_remain=1),
        envelope({"ret": 40006, "msg": "签到天数不足"}),
        envelope({"ret": 40006, "msg": "签到天数不足"}),
    ])
    kind, res = panel_call(
        module,
        plugin,
        "panel_claim_personal",
        args=(owner,),
        body={"tasks": ["login_streak_reward"]},
    )
    assert kind == "json"
    assert TEST_FLOW_MAP["login_streak_15"] in plugin.client.calls
    assert TEST_FLOW_MAP["login_streak_28"] in plugin.client.calls

    # 第二天（2026-11-09）：跨天结论失效（且旧桶随日期清理），会再次请求一次
    plugin.client.calls.clear()
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 9, 20, 50, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([
        team_info(owner),
        full_quota(daily_remain=0, streak_7_remain=0, streak_15_remain=1, streak_28_remain=1),
        envelope({"ret": 0}),
        envelope({"ret": 40006, "msg": "签到天数不足"}),
        full_quota(daily_remain=0, streak_7_remain=0, streak_15_remain=0, streak_28_remain=1),
    ])
    asyncio.run(plugin._run_supercore_rewards())
    assert TEST_FLOW_MAP["login_streak_15"] in plugin.client.calls
    assert TEST_FLOW_MAP["login_streak_28"] in plugin.client.calls
    assert "2026-11-08" not in plugin.store.state.get("ineligible_flows", {})


def test_issue49_ac2_paid_checkin_default_off_fallback_only_and_last_slot_when_fallback_cleared(
    tmp_path, monkeypatch
):
    """#49 验收 2：消费签到默认关闭时任何自动入口都不请求；开启后只在兜底时刻请求一次；兜底被清空时在当天最后一个领取时刻请求一次；面板代领不受开关影响。"""
    from test_plugin_smoke import consume
    from test_silent_mode import GROUP, group_event

    module, plugin, _ = prepare(tmp_path, monkeypatch, hour=9, minute=50, day=8)
    owner = PERSONAL_OWNER
    plugin.store.update_settings({"auto_team_rewards": False})

    # 1) 默认关闭：白天领取时刻与晚间兜底均不请求 522115，状态显示「未开启」
    assert plugin.store.paid_checkin_enabled("aiocqhttp", owner) is False
    plugin.client.responses.extend([team_info(owner), full_quota(daily_remain=0, paid_remain=1)])
    asyncio.run(plugin._run_claims())
    assert TEST_FLOW_MAP["paid_checkin"] not in plugin.client.calls

    status_off = consume(plugin.cmd_status(group_event(sender=owner)))[0].payload[1]
    assert "消费签到：未开启" in status_off

    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 8, 23, 30, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([team_info(owner), full_quota(daily_remain=0, paid_remain=1)])
    asyncio.run(plugin._run_fallback_claims())
    assert TEST_FLOW_MAP["paid_checkin"] not in plugin.client.calls

    # 面板代领不受开关影响
    plugin.client.calls.clear()
    plugin.client.responses.extend([
        team_info(owner),
        full_quota(daily_remain=0, paid_remain=1),
        envelope({"ret": 40006, "msg": "抱歉，你当前尚未满足条件，无法领取奖励"}),
    ])
    kind, _ = panel_call(
        module, plugin, "panel_claim_personal", args=(owner,), body={"tasks": ["paid_checkin"]}
    )
    assert kind == "json"
    assert TEST_FLOW_MAP["paid_checkin"] in plugin.client.calls

    # 2) 群命令开启消费签到：次日白天领取时刻不请求，状态显示「兜底时领取」，23:30 兜底时刻请求一次
    reply_on = consume(plugin.cmd_paid_checkin(group_event(sender=owner), "开"))[0].payload[1]
    assert "已开启自动领取消费签到" in reply_on
    assert plugin.store.paid_checkin_enabled("aiocqhttp", owner) is True

    plugin.client.calls.clear()
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 9, 9, 50, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([team_info(owner), full_quota(daily_remain=0, paid_remain=1)])
    asyncio.run(plugin._run_claims())
    assert TEST_FLOW_MAP["paid_checkin"] not in plugin.client.calls
    status_on = consume(plugin.cmd_status(group_event(sender=owner)))[0].payload[1]
    assert "消费签到：兜底时领取" in status_on

    plugin.client.calls.clear()
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 9, 23, 30, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([
        team_info(owner),
        full_quota(daily_remain=0, paid_remain=1),
        envelope({"ret": 40006, "msg": "抱歉，你当前尚未满足条件，无法领取奖励"}),
    ])
    asyncio.run(plugin._run_fallback_claims())
    assert plugin.client.calls.count(TEST_FLOW_MAP["paid_checkin"]) == 1

    # 3) 兜底时刻被清空时：早间/午间领取时刻不请求，当天最后一个领取时刻（20:50）请求一次
    plugin.store.update_settings({"fallback_claim_time": ""})
    plugin.client.calls.clear()
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 10, 9, 50, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([team_info(owner), full_quota(daily_remain=0, paid_remain=1)])
    asyncio.run(plugin._run_claims())
    assert TEST_FLOW_MAP["paid_checkin"] not in plugin.client.calls

    plugin.client.calls.clear()
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 10, 20, 50, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([
        team_info(owner),
        full_quota(daily_remain=0, paid_remain=1),
        envelope({"ret": 0}),
        full_quota(daily_remain=0, paid_remain=0),
    ])
    asyncio.run(plugin._run_claims())
    assert plugin.client.calls.count(TEST_FLOW_MAP["paid_checkin"]) == 1


def test_paid_checkin_account_override_preserves_legacy_and_controls_fallback(tmp_path, monkeypatch):
    from test_plugin_smoke import consume
    from test_silent_mode import MEMBER_IN_GROUP, group_event

    module, plugin, _ = setup(tmp_path)
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 8, 23, 30, tzinfo=module.timeutil.TZ))
    save_credential(plugin, owner=MEMBER_IN_GROUP, team_id=82002)
    save_credential(plugin, owner=PERSONAL_OWNER, initiator_qq=MEMBER_IN_GROUP)
    # 旧版只在关联 QQ 上开启：升级后两个账号仍保持原来的生效状态。
    plugin.store.update_user_settings("aiocqhttp", MEMBER_IN_GROUP, paid_checkin=True)

    def credential_states():
        kind, data = panel_call(module, plugin, "panel_credentials")
        assert kind == "json"
        return {row["owner_qq"]: row["paid_checkin"] for row in data["credentials"]}

    assert credential_states() == {PERSONAL_OWNER: True, MEMBER_IN_GROUP: True}
    kind, result = panel_call(module, plugin, "panel_user_settings", body={
        "platform_id": "aiocqhttp", "qq": MEMBER_IN_GROUP, "paid_checkin": False,
    })
    assert kind == "json" and result["paid_checkin"] is False
    assert credential_states() == {PERSONAL_OWNER: True, MEMBER_IN_GROUP: False}
    kind, result = panel_call(module, plugin, "panel_user_settings", body={
        "platform_id": "aiocqhttp", "qq": PERSONAL_OWNER, "paid_checkin": False,
    })
    assert kind == "json" and result["paid_checkin"] is False
    assert credential_states() == {PERSONAL_OWNER: False, MEMBER_IN_GROUP: False}

    # 群命令仍控制所解析的账号，不会把另一个账号重新打开。
    assert "已开启" in consume(plugin.cmd_paid_checkin(group_event(sender=MEMBER_IN_GROUP), "开"))[0].payload[1]
    assert credential_states() == {PERSONAL_OWNER: False, MEMBER_IN_GROUP: True}
    assert "已关闭" in consume(plugin.cmd_paid_checkin(group_event(sender=MEMBER_IN_GROUP), "关"))[0].payload[1]
    assert credential_states() == {PERSONAL_OWNER: False, MEMBER_IN_GROUP: False}
    assert "已开启" in consume(plugin.cmd_paid_checkin(group_event(sender=MEMBER_IN_GROUP), "开"))[0].payload[1]
    assert credential_states() == {PERSONAL_OWNER: False, MEMBER_IN_GROUP: True}
    reloaded = plugin.store.__class__(plugin.store.users_path.parent, clock=plugin.store._clock)
    assert reloaded.user_settings("aiocqhttp", PERSONAL_OWNER)["paid_checkin_account"] is False

    plugin.client.responses.extend([
        team_info(MEMBER_IN_GROUP, team_id=82002), full_quota(daily_remain=0, paid_remain=1),
        envelope({"ret": 0}), full_quota(daily_remain=0, paid_remain=0),
        team_info(PERSONAL_OWNER), full_quota(daily_remain=0, paid_remain=1),
    ])
    asyncio.run(plugin._run_fallback_claims())
    assert plugin.client.calls.count(TEST_FLOW_MAP["paid_checkin"]) == 1
    assert "paid_checkin" not in {row["task"] for row in plugin.store.owner_claim(PERSONAL_OWNER, "fallback")["tasks"]}
    assert "paid_checkin" in {row["task"] for row in plugin.store.owner_claim(MEMBER_IN_GROUP, "fallback")["tasks"]}

    # 微信授权身份迁移时，显式关闭不能被历史成员开关覆盖。
    reloaded.update_user_settings("aiocqhttp", "990111003", paid_checkin=True)
    reloaded.migrate_owner_state(PERSONAL_OWNER, "990111003")
    assert reloaded.user_settings("aiocqhttp", "990111003")["paid_checkin_account"] is False


def test_independent_supercore_schedule_card_badges_and_upgrade_migrations(
    tmp_path, monkeypatch
):
    """普通签到不触发专属奖励，独立到点领取后显示 ✓；旧迁移仅一次且保留通知设置。"""
    from jinja2.sandbox import SandboxedEnvironment
    from core.store import Store
    from test_plugin_smoke import consume
    from test_silent_mode import group_event, team_points_payload

    # #50 保留旧失败提醒关闭状态，#49 的 21:00 奖励时刻迁移仍只执行一次。
    users_file = tmp_path / "users.json"
    users_file.write_text(
        json.dumps({
            "schema_version": 1,
            "users": {
                "aiocqhttp": {
                    PERSONAL_OWNER: {
                        "failure_notify": False,
                        "supercore_status": "supercore",
                        "supercore_reward_times": {
                            "daily_login_reward": "21:00",
                            "daily_task": "21:00",
                            "login_streak_reward": "21:30",
                        },
                    }
                }
            },
        }),
        encoding="utf-8",
    )
    migrated_store = Store(tmp_path)
    assert migrated_store.failure_notify_enabled("aiocqhttp", PERSONAL_OWNER) is False
    assert migrated_store.user_settings("aiocqhttp", PERSONAL_OWNER)["notify_kinds"]["supercore_failure"] is False
    assert migrated_store.effective_supercore_reward_times("aiocqhttp", PERSONAL_OWNER) == {
        "daily_login_reward": "09:51",
        "daily_task": "09:51",
        "login_streak_reward": "21:30",
        "daily_spend_reward": "",
        "spend_streak_reward": "",
    }
    # 本人随后关闭失败提醒并把登录礼改回 21:00，重载后不会被二次迁移改回
    migrated_store.set_failure_notify("aiocqhttp", PERSONAL_OWNER, False)
    migrated_store.set_supercore_reward_times("aiocqhttp", PERSONAL_OWNER, {"daily_login_reward": "21:00"})
    reloaded_store = Store(tmp_path)
    assert reloaded_store.failure_notify_enabled("aiocqhttp", PERSONAL_OWNER) is False
    assert reloaded_store.effective_supercore_reward_times("aiocqhttp", PERSONAL_OWNER)["daily_login_reward"] == "21:00"

    # 2) 普通签到完成后不领取专属奖励；超核任务独立到点才领取。
    sub_dir = tmp_path / "live"
    sub_dir.mkdir()
    module, plugin, _ = prepare(sub_dir, monkeypatch, hour=9, minute=50, day=9)
    plugin.store.update_settings({"auto_team_rewards": False})
    plugin.store.record_supercore_identity("aiocqhttp", PERSONAL_OWNER, "supercore")
    plugin.store.set_supercore_reward_times("aiocqhttp", PERSONAL_OWNER, {"login_streak_reward": ""})

    plugin.client.responses.extend([team_info(PERSONAL_OWNER), team_points_payload(25)])
    consume(plugin.cmd_create_team(group_event(sender=PERSONAL_OWNER)))
    team = plugin.store.teams()[0]

    plugin.client.calls.clear()
    plugin.client.responses.extend([
        team_info(PERSONAL_OWNER),
        full_quota(daily_remain=1, login_reward_remain=1, share_remain=1, claim_task_remain=0),
        envelope({"ret": 0}),
        full_quota(daily_remain=0, login_reward_remain=1, share_remain=1, claim_task_remain=0),
        # 签到成功后刷新小队
        team_info(PERSONAL_OWNER),
        team_points_payload(26),
    ])
    asyncio.run(plugin._run_claims())
    writes = [f for f in plugin.client.calls if f not in (522109, 521971, 522121)]
    assert writes == [TEST_FLOW_MAP["daily_checkin"]]
    assert plugin.store.supercore_rewards_today() == {}
    assert plugin.client.responses == []
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 9, 20, 50, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([
        team_info(PERSONAL_OWNER),
        full_quota(daily_remain=0, login_reward_remain=1, share_remain=1),
        envelope({"ret": 0}),
        full_quota(daily_remain=0, login_reward_remain=0, share_remain=1),
        team_info(PERSONAL_OWNER),
        full_quota(daily_remain=0, login_reward_remain=0, share_remain=1),
        envelope({"ret": 0}), envelope({"ret": 0}),
        full_quota(daily_remain=0, login_reward_remain=0, share_remain=0),
    ])
    plugin.client.calls.clear()
    asyncio.run(plugin._run_supercore_rewards())
    writes = [f for f in plugin.client.calls if f not in (522109, 521971, 522121)]
    assert writes == [TEST_FLOW_MAP["daily_login_reward"], TEST_FLOW_MAP["share_daily_task"], TEST_FLOW_MAP["claim_daily_task"]]
    assert plugin.client.responses == []

    team_now = plugin.store.get_team(team["team_id"])
    rows = module.reminder.member_rows(
        team_now,
        plugin.store.day_record(team["team_id"], "2026-11-09")["done"],
        today="2026-11-09",
        credential_owners={PERSONAL_OWNER},
        usable_credential_owners={PERSONAL_OWNER},
    )
    tmpl, card_data = module.reminder.compose_status_card(
        team=team_now,
        now=datetime(2026, 11, 9, 10, 0, tzinfo=module.timeutil.TZ),
        rows=rows,
        member_labels={PERSONAL_OWNER: "超核队长"},
        points=26,
        settings=plugin.store.settings_snapshot(),
        notes=[],
        group_id=str(team_now["group_id"]),
        user_prefs=lambda key: plugin.store.user_settings("aiocqhttp", key),
        supercore_rewards_today=plugin._supercore_rewards_summary_today("2026-11-09"),
    )
    assert card_data["members"][0]["supercore_rewards_text"] == "每日登录礼✓ 每日分享礼✓"
    rendered_html = SandboxedEnvironment(autoescape=False).from_string(tmpl).render(**card_data)
    assert '<span class="supercore-claimed">每日登录礼✓</span> <span class="supercore-claimed">每日分享礼✓</span>' in rendered_html

    # 到 20:50 默认时刻时，已领项目不再请求
    plugin.client.calls.clear()
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 9, 20, 50, tzinfo=module.timeutil.TZ))
    asyncio.run(plugin._run_supercore_rewards())
    assert plugin.client.calls == []
