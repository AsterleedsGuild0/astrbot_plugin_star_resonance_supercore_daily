"""超核全局双模式、个人继承/覆盖/关闭与多时刻重试。"""

import asyncio
import json
from datetime import datetime

import pytest

from core.store import SettingsError, Store
from test_fallback_claims import prepare
from test_issue30_supercore import freeze_clock, full_quota
from test_plugin_smoke import consume, panel_call
from test_silent_mode import PERSONAL_OWNER, envelope, group_event, team_info
from conftest import TEST_FLOW_MAP

PLATFORM = "aiocqhttp"
TASK = "daily_login_reward"


def test_new_install_defaults_and_independent_offsets(tmp_path):
    store = Store(tmp_path)
    store.record_supercore_identity(PLATFORM, PERSONAL_OWNER, "supercore")
    assert store.supercore_schedule_times() == ["09:51", "16:51", "20:51"]
    assert store.supercore_reward_times(PLATFORM, PERSONAL_OWNER)[TASK] == "global"
    store.update_settings({"claim_time_source": "custom", "claim_times": ["22:00"], "claim_before_minutes": 20})
    assert store.supercore_schedule_times() == ["09:51", "16:51", "20:51"]
    store.update_settings({"supercore_before_minutes": 8, "reminder_times": ["11:00", "19:00"]})
    assert store.supercore_schedule_times() == ["10:52", "18:52"]
    store.update_settings({"supercore_time_source": "custom", "supercore_times": ["22:00", "10:00"]})
    assert store.supercore_schedule_times() == ["10:00", "22:00"]
    store.update_settings({"reminder_times": ["12:00"]})
    assert store.supercore_schedule_times() == ["10:00", "22:00"]
    assert Store(tmp_path).supercore_schedule_times() == ["10:00", "22:00"]
    store.update_settings({"supercore_time_source": "derive"})
    assert store.settings_snapshot()["supercore_times"] == []
    assert store.supercore_schedule_times() == ["11:52"]


@pytest.mark.parametrize("legacy,expected", [("20:50", ["20:50"]), ("22:15", ["22:15"]), ("", [])])
def test_old_default_migrates_without_changing_schedule_or_personal_prefs(tmp_path, legacy, expected):
    (tmp_path / "settings.json").write_text(json.dumps({"supercore_reward_default_time": legacy}), encoding="utf-8")
    store = Store(tmp_path)
    assert store.settings_snapshot()["supercore_time_source"] == "custom"
    assert store.supercore_schedule_times() == expected
    assert "supercore_reward_default_time" not in json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    store.record_supercore_identity(PLATFORM, PERSONAL_OWNER, "supercore")
    store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {TASK: "21:00", "daily_task": ""})
    before = store.user_settings(PLATFORM, PERSONAL_OWNER)
    reloaded = Store(tmp_path)
    assert reloaded.user_settings(PLATFORM, PERSONAL_OWNER) == before
    assert reloaded.effective_supercore_reward_schedules(PLATFORM, PERSONAL_OWNER)[TASK] == ["21:00"]


@pytest.mark.parametrize("patch", [
    {"supercore_time_source": "bad"},
    *({"supercore_before_minutes": value} for value in [-1, 721, None, False, 9.5, "9.5"]),
    *({"supercore_times": value} for value in [None, "21:00", [1], ["bad"], ["00:10"], ["21:00", "21:0"]]),
    {"supercore_times": [f"01:{minute:02d}" for minute in range(25)]},
    {"reminder_times": ["00:15"], "supercore_before_minutes": 15},
])
def test_supercore_time_validation_is_atomic(tmp_path, patch):
    store = Store(tmp_path)
    before = store.settings_snapshot()
    with pytest.raises(SettingsError):
        store.update_settings(patch)
    assert store.settings_snapshot() == before


def test_personal_global_custom_off_priority_and_master_pause(tmp_path):
    store = Store(tmp_path)
    store.record_supercore_identity(PLATFORM, PERSONAL_OWNER, "supercore")
    store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {TASK: "22:00", "daily_task": "", "daily_spend_reward": "跟随全局"})
    store.update_user_settings(PLATFORM, PERSONAL_OWNER, notify_kinds={"supercore_failure": False})
    schedules = store.effective_supercore_reward_schedules(PLATFORM, PERSONAL_OWNER)
    assert schedules[TASK] == ["22:00"]
    assert schedules["daily_task"] == []
    assert schedules["daily_spend_reward"] == ["09:51", "16:51", "20:51"]
    store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {TASK: "global"})
    store.update_settings({"supercore_time_source": "custom", "supercore_times": ["13:00", "18:00"]})
    assert store.effective_supercore_reward_schedules(PLATFORM, PERSONAL_OWNER)[TASK] == ["13:00", "18:00"]
    before = store.user_settings(PLATFORM, PERSONAL_OWNER)
    store.update_settings({"supercore_rewards_enabled": False})
    assert not any(store.effective_supercore_reward_schedules(PLATFORM, PERSONAL_OWNER).values())
    assert store.user_settings(PLATFORM, PERSONAL_OWNER) == before
    store.update_settings({"supercore_rewards_enabled": True, "supercore_times": []})
    assert store.supercore_reward_times(PLATFORM, PERSONAL_OWNER)[TASK] == "global"
    assert store.effective_supercore_reward_schedules(PLATFORM, PERSONAL_OWNER)[TASK] == []
    store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {TASK: "22:00"})
    assert store.effective_supercore_reward_schedules(PLATFORM, PERSONAL_OWNER)[TASK] == ["22:00"]
    assert Store(tmp_path).user_settings(PLATFORM, PERSONAL_OWNER)["notify_kinds"]["supercore_failure"] is False


def test_unknown_global_waits_for_identity_and_non_supercore_cannot_enable(tmp_path):
    store = Store(tmp_path)
    store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {TASK: "global", "daily_task": "22:00"})
    schedules = store.effective_supercore_reward_schedules(PLATFORM, PERSONAL_OWNER)
    assert schedules[TASK] == []
    assert schedules["daily_task"] == ["22:00"]
    store.record_supercore_identity(PLATFORM, PERSONAL_OWNER, "non_supercore")
    with pytest.raises(SettingsError):
        store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {TASK: "跟随全局"})
    store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {TASK: ""})
    assert not any(store.effective_supercore_reward_schedules(PLATFORM, PERSONAL_OWNER).values())


def setup_only_login_reward(plugin):
    plugin.store.record_supercore_identity(PLATFORM, PERSONAL_OWNER, "supercore")
    plugin.store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {"daily_task": "", "login_streak_reward": ""})


def test_multiple_slots_retry_unfinished_but_never_repeat_same_slot_or_success(tmp_path, monkeypatch):
    module, plugin, _ = prepare(tmp_path, monkeypatch, hour=9, minute=50)
    setup_only_login_reward(plugin)
    calls = []

    async def claim(owner, **kwargs):
        calls.append((owner, kwargs["tasks"]))
        return {"tasks": [{"task": TASK, "status": "not_logged_in" if len(calls) == 1 else "claimed"}]}

    monkeypatch.setattr(plugin.activity, "claim_one_owner", claim)
    asyncio.run(plugin._run_supercore_rewards())
    assert calls == []
    for hhmm, count in [("09:51", 1), ("09:52", 1), ("16:51", 2), ("20:51", 2)]:
        hour, minute = map(int, hhmm.split(":"))
        freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 8, hour, minute, tzinfo=module.timeutil.TZ))
        asyncio.run(plugin._run_supercore_rewards())
        assert len(calls) == count
    assert plugin.store.supercore_rewards_today()[PERSONAL_OWNER][TASK]["schedule_slot"] == "16:51"
    assert plugin._next_supercore_reward_time(module.timeutil.now()) == datetime(
        2026, 11, 9, 9, 51, tzinfo=module.timeutil.TZ
    )
    reloaded = Store(plugin.store.data_dir, clock=plugin.store._clock)
    assert not reloaded.begin_supercore_reward(PERSONAL_OWNER, TASK, retry_unsettled=True, schedule_slot="20:51")


def test_delayed_callback_uses_latest_slot_only_and_personal_time_replaces_global(tmp_path, monkeypatch):
    module, plugin, _ = prepare(tmp_path, monkeypatch, hour=17, minute=0)
    setup_only_login_reward(plugin)
    calls = []

    async def claim(owner, **kwargs):
        calls.append(kwargs["tasks"])
        return {"tasks": [{"task": TASK, "status": "failed"}]}

    monkeypatch.setattr(plugin.activity, "claim_one_owner", claim)
    asyncio.run(plugin._run_supercore_rewards())
    asyncio.run(plugin._run_supercore_rewards())
    assert calls == [[TASK]]
    assert plugin.store.supercore_rewards_today()[PERSONAL_OWNER][TASK]["schedule_slot"] == "16:51"
    plugin.store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {TASK: "22:00"})
    assert plugin._next_supercore_reward_time(module.timeutil.now()).strftime("%H:%M") == "22:00"
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 8, 20, 51, tzinfo=module.timeutil.TZ))
    asyncio.run(plugin._run_supercore_rewards())
    assert calls == [[TASK]]


@pytest.mark.parametrize("setting,should_claim", [("", False), ("23:40", False), ("22:00", True), ("global", True)])
def test_fallback_respects_personal_off_and_due_time(tmp_path, monkeypatch, setting, should_claim):
    _, plugin, context = prepare(tmp_path, monkeypatch)
    setup_only_login_reward(plugin)
    plugin.store.update_settings({"fallback_daily_enabled": False})
    plugin.store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {TASK: setting})
    calls = []

    async def claim(owner, **kwargs):
        calls.extend(kwargs["tasks"])
        return {"status": "already", "tasks": [{"task": TASK, "status": "already"}]}

    monkeypatch.setattr(plugin.activity, "claim_one_owner", claim)
    asyncio.run(plugin._run_fallback_claims())
    assert (TASK in calls) is should_claim
    assert context.sent == []


@pytest.mark.parametrize("source,reminders,global_times,personal,should_claim", [
    ("derive", [], [], "global", True),
    ("derive", [], [], "", False),
    ("derive", [], [], "23:40", False),
    ("derive", [], [], "22:00", True),
    ("custom", [], [], "global", False),
    ("custom", [], ["23:40"], "global", False),
    ("custom", [], ["22:00"], "global", True),
    ("derive", ["23:40"], [], "global", False),
    ("derive", ["20:00"], [], "global", True),
])
def test_fallback_without_reminders_respects_personal_and_global_schedules(
    tmp_path, monkeypatch, source, reminders, global_times, personal, should_claim
):
    _, plugin, context = prepare(tmp_path, monkeypatch)
    setup_only_login_reward(plugin)
    plugin.store.update_settings({
        "fallback_daily_enabled": False,
        "reminder_times": reminders,
        "supercore_time_source": source,
        "supercore_times": global_times,
    })
    plugin.store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {TASK: personal})
    calls = []

    async def claim(owner, **kwargs):
        calls.extend(kwargs["tasks"])
        return {"status": "already", "tasks": [{"task": TASK, "status": "already"}]}

    monkeypatch.setattr(plugin.activity, "claim_one_owner", claim)
    asyncio.run(plugin._run_fallback_claims())
    assert (TASK in calls) is should_claim
    assert context.sent == []


@pytest.mark.parametrize("daily_on,supercore_on,fallback_on,identity,settled,should_claim", [
    (False, True, True, "supercore", False, True),
    (True, False, True, "supercore", False, False),
    (True, True, False, "supercore", False, False),
    (False, True, True, "unknown", False, False),
    (False, True, True, "non_supercore", False, False),
    (False, True, True, "supercore", True, False),
])
def test_empty_reminder_fallback_respects_switches_identity_and_completed_tasks(
    tmp_path, monkeypatch, daily_on, supercore_on, fallback_on, identity, settled, should_claim
):
    _, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {
        TASK: "global", "daily_task": "", "login_streak_reward": "",
    })
    if identity != "unknown":
        plugin.store.record_supercore_identity(PLATFORM, PERSONAL_OWNER, identity)
    if settled:
        plugin.store.finish_supercore_reward(PERSONAL_OWNER, TASK, "claimed")
    plugin.store.update_settings({
        "reminder_times": [],
        "daily_claim_enabled": daily_on,
        "fallback_daily_enabled": daily_on,
        "supercore_rewards_enabled": supercore_on,
        "fallback_supercore_enabled": fallback_on,
    })
    calls = []

    async def claim(owner, **kwargs):
        calls.extend(kwargs["tasks"])
        return {
            "status": "already",
            "tasks": [{"task": task, "status": "already"} for task in kwargs["tasks"]],
        }

    monkeypatch.setattr(plugin.activity, "claim_one_owner", claim)
    asyncio.run(plugin._run_fallback_claims())
    assert (TASK in calls) is should_claim
    assert ("daily_checkin" in calls) is daily_on
    assert context.sent == []


@pytest.mark.parametrize("patch", [
    {"supercore_rewards_enabled": False},
    {"fallback_supercore_enabled": False},
    {"fallback_claim_time": ""},
    {"fallback_claim_time": "23:40"},
    {"reminder_times": ["23:40"]},
    {"supercore_time_source": "custom", "supercore_times": []},
])
def test_empty_reminder_fallback_rechecks_settings_after_routing(tmp_path, monkeypatch, patch):
    _, plugin, _ = prepare(tmp_path, monkeypatch)
    setup_only_login_reward(plugin)
    plugin.store.update_settings({"reminder_times": []})
    resolve = plugin._resolve_credential_routing
    calls = []

    async def change_settings(rows):
        routing = await resolve(rows)
        plugin.store.update_settings(patch)
        return routing

    async def claim(owner, **kwargs):
        calls.extend(kwargs["tasks"])
        return {
            "status": "already",
            "tasks": [{"task": task, "status": "already"} for task in kwargs["tasks"]],
        }

    monkeypatch.setattr(plugin, "_resolve_credential_routing", change_settings)
    monkeypatch.setattr(plugin.activity, "claim_one_owner", claim)
    asyncio.run(plugin._run_fallback_claims())
    assert "daily_checkin" in calls
    assert TASK not in calls


def test_empty_reminder_supercore_fallback_runs_at_fallback_time_only_once(tmp_path, monkeypatch):
    from core.notify import GROUP_NOTIFY_KINDS
    from test_silent_mode import GROUP

    module, plugin, context = prepare(tmp_path, monkeypatch, hour=23, minute=29)
    setup_only_login_reward(plugin)
    plugin.store.update_settings({"reminder_times": [], "fallback_daily_enabled": False})
    for kind in GROUP_NOTIFY_KINDS:
        plugin.store.set_notify_muted(PLATFORM, GROUP, kind, True)
    assert plugin._next_daily_claim(module.timeutil.now()) is None
    assert plugin._next_supercore_reward_time(module.timeutil.now()) is None
    assert plugin._next_fallback_claim(module.timeutil.now()).strftime("%H:%M") == "23:30"
    calls = []

    async def claim(owner, **kwargs):
        calls.append((owner, kwargs["tasks"]))
        return {"status": "claimed", "tasks": [{"task": TASK, "status": "claimed"}]}

    monkeypatch.setattr(plugin.activity, "claim_one_owner", claim)
    asyncio.run(plugin._run_fallback_claims())
    assert calls == []
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 8, 23, 30, tzinfo=module.timeutil.TZ))
    asyncio.run(plugin._run_fallback_claims())
    asyncio.run(plugin._run_fallback_claims())
    assert calls == [(PERSONAL_OWNER, [TASK])]
    assert plugin.store.supercore_rewards_today()[PERSONAL_OWNER][TASK]["status"] == "claimed"
    assert context.sent == []


def test_partial_streak_success_retries_only_unfinished_flows_at_later_slot(tmp_path, monkeypatch):
    module, plugin, _ = prepare(tmp_path, monkeypatch, hour=9, minute=51)
    plugin.store.record_supercore_identity(PLATFORM, PERSONAL_OWNER, "supercore")
    plugin.store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {TASK: "", "daily_task": ""})
    plugin.client.responses.extend([
        team_info(), full_quota(),
        envelope({"ret": 0}), envelope({"ret": -3001}),
        envelope({"ret": 40006, "msg": "签到天数不足"}),
        full_quota(streak_7_remain=0),
    ])
    asyncio.run(plugin._run_supercore_rewards())
    assert plugin.client.responses == []
    assert plugin.store.supercore_rewards_today()[PERSONAL_OWNER]["login_streak_reward"]["status"] == "claimed"
    assert not plugin._is_supercore_task_settled(PERSONAL_OWNER, "login_streak_reward", "2026-11-08")
    freeze_clock(module, plugin, monkeypatch, datetime(2026, 11, 8, 16, 51, tzinfo=module.timeutil.TZ))
    plugin.client.responses.extend([
        team_info(), full_quota(streak_7_remain=0), envelope({"ret": 0}),
        full_quota(streak_7_remain=0, streak_15_remain=0),
    ])
    asyncio.run(plugin._run_supercore_rewards())
    assert plugin.client.calls.count(TEST_FLOW_MAP["login_streak_7"]) == 1
    assert plugin.client.calls.count(TEST_FLOW_MAP["login_streak_15"]) == 2
    assert plugin.client.calls.count(TEST_FLOW_MAP["login_streak_28"]) == 1
    assert plugin.client.responses == []


def test_command_and_panel_can_restore_global_without_touching_other_settings(tmp_path, monkeypatch):
    module, plugin, _ = prepare(tmp_path, monkeypatch)
    setup_only_login_reward(plugin)
    plugin.store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {TASK: "22:00"})
    before = plugin.store.user_settings(PLATFORM, PERSONAL_OWNER)
    event = group_event(sender=PERSONAL_OWNER, text="超核专属 领取时间 每日登录礼 跟随全局")
    reply = consume(plugin.cmd_supercore_reward_times(event, "每日登录礼", "跟随全局"))[0].payload[1]
    assert "跟随全局" in reply and "09:51 / 16:51 / 20:51" in reply
    assert plugin.store.supercore_reward_times(PLATFORM, PERSONAL_OWNER)[TASK] == "global"
    for setting in ["", "22:15", "global"]:
        result = panel_call(module, plugin, "panel_user_settings", body={"platform_id": PLATFORM, "qq": PERSONAL_OWNER, "supercore_reward_times": {TASK: setting}})
        assert result[0] == "json"
        assert result[1]["supercore_reward_times"][TASK] == setting
    after = plugin.store.user_settings(PLATFORM, PERSONAL_OWNER)
    assert after["notify_kinds"] == before["notify_kinds"]
    assert after["supercore_reward_times"]["daily_task"] == ""
    credentials = panel_call(module, plugin, "panel_credentials")[1]
    assert credentials["supercore_reward_tasks"][0]["default_time"] == "global"
    assert credentials["supercore_reward_tasks"][0]["default_times"] == ["09:51", "16:51", "20:51"]


@pytest.mark.parametrize("patch,expected", [
    ({"supercore_before_minutes": 8}, {"supercore_rewards"}),
    ({"supercore_time_source": "custom", "supercore_times": ["22:00"]}, {"supercore_rewards"}),
    ({"reminder_times": ["11:00"]}, {"supercore_rewards", "reminder", "daily_claim", "paid_checkin"}),
    ({"credential_check_enabled": False}, {"credential_check"}),
    ({"credential_check_interval_minutes": 45}, {"credential_check"}),
])
def test_supercore_mode_changes_wake_only_affected_jobs(tmp_path, monkeypatch, patch, expected):
    module, plugin, _ = prepare(tmp_path, monkeypatch)
    called = []
    monkeypatch.setattr(plugin._scheduler, "reschedule", lambda names: called.append(names))
    assert panel_call(module, plugin, "panel_save_settings", body=patch)[0] == "json"
    assert called == [expected]
