"""普通签到与超核奖励独立执行、启停和兜底范围。"""

import asyncio
import itertools
import pytest

from conftest import TEST_FLOW_MAP
from core.store import SettingsError, Store
from test_fallback_claims import full_quota, prepare
from test_plugin_smoke import panel_call
from test_silent_mode import PERSONAL_OWNER, envelope, team_info

SWITCHES = (
    "daily_claim_enabled", "supercore_rewards_enabled",
    "fallback_daily_enabled", "fallback_supercore_enabled",
)


def test_personal_daily_success_does_not_claim_supercore_early(tmp_path, monkeypatch):
    module, plugin, context = prepare(tmp_path, monkeypatch, hour=9, minute=50)
    plugin.store.update_settings({"auto_team_rewards": False})
    plugin.store.record_supercore_identity("aiocqhttp", PERSONAL_OWNER, "supercore")
    plugin.client.responses.extend([
        team_info(), full_quota(daily_remain=1), envelope({"ret": 0}),
        full_quota(daily_remain=0),
    ])
    asyncio.run(plugin._run_personal_claims("09:50", "2026-11-08"))
    assert plugin.client.responses == []
    assert TEST_FLOW_MAP["daily_checkin"] in plugin.client.calls
    assert TEST_FLOW_MAP["daily_login_reward"] not in plugin.client.calls
    assert plugin.store.supercore_rewards_today() == {}
    assert context.sent == []
    plugin.client.calls.clear()
    asyncio.run(plugin._run_supercore_rewards())
    assert plugin.client.calls == []
    assert plugin._next_supercore_reward_time(module.timeutil.now()).strftime("%H:%M") == "09:51"


@pytest.mark.parametrize("key", SWITCHES)
@pytest.mark.parametrize("value", ["false", 0, 1, None])
def test_schedule_switches_are_strict_booleans(tmp_path, key, value):
    store = Store(tmp_path)
    with pytest.raises(SettingsError):
        store.update_settings({key: value})
    assert store.settings_snapshot()[key] is True


def test_disabling_schedules_preserves_personal_settings_and_notifications(tmp_path, monkeypatch):
    _, plugin, _ = prepare(tmp_path, monkeypatch)
    plugin.store.record_supercore_identity("aiocqhttp", PERSONAL_OWNER, "supercore")
    plugin.store.set_supercore_reward_times("aiocqhttp", PERSONAL_OWNER, {
        "daily_login_reward": "21:30", "daily_task": "",
    })
    plugin.store.update_user_settings("aiocqhttp", PERSONAL_OWNER, notify_kinds={
        "failure": False, "supercore_failure": True, "auto_claimed": False,
    })
    before = plugin.store.user_settings("aiocqhttp", PERSONAL_OWNER)
    group_before = plugin.store.settings_snapshot()["group_notify"]
    plugin.store.update_settings({key: False for key in SWITCHES})
    assert plugin._next_supercore_reward_time(plugin.store._clock()) is None
    assert plugin._next_fallback_claim(plugin.store._clock()) is None
    assert plugin.store.user_settings("aiocqhttp", PERSONAL_OWNER) == before
    assert plugin.store.settings_snapshot()["group_notify"] == group_before
    reloaded = Store(plugin.store.data_dir)
    assert reloaded.user_settings("aiocqhttp", PERSONAL_OWNER) == before
    assert reloaded.effective_supercore_reward_times("aiocqhttp", PERSONAL_OWNER)["daily_login_reward"] == ""
    reloaded.update_settings({"supercore_rewards_enabled": True})
    assert reloaded.effective_supercore_reward_times("aiocqhttp", PERSONAL_OWNER)["daily_login_reward"] == "21:30"
    assert reloaded.effective_supercore_reward_times("aiocqhttp", PERSONAL_OWNER)["daily_task"] == ""


@pytest.mark.parametrize("daily_on,supercore_on", list(itertools.product([False, True], repeat=2)))
def test_regular_jobs_are_independently_enabled(tmp_path, monkeypatch, daily_on, supercore_on):
    module, plugin, _ = prepare(tmp_path, monkeypatch, hour=20, minute=50)
    plugin.store.record_supercore_identity("aiocqhttp", PERSONAL_OWNER, "supercore")
    plugin.store.update_settings({"daily_claim_enabled": daily_on, "supercore_rewards_enabled": supercore_on})
    called = []

    async def daily(*args):
        called.append("daily")

    async def probe(*args):
        pass

    async def claim(owner, **kwargs):
        called.append("supercore")
        return {"status": "already", "tasks": [{"task": kwargs["tasks"][0], "status": "already"}]}

    monkeypatch.setattr(plugin, "_run_team_claims", daily)
    for name in ("_check_no_team_credentials_for_today", "_run_team_rewards", "_run_personal_claims", "_probe_unknown_credentials_for_today"):
        monkeypatch.setattr(plugin, name, probe)
    monkeypatch.setattr(plugin.activity, "claim_one_owner", claim)
    asyncio.run(plugin._run_claims())
    asyncio.run(plugin._run_supercore_rewards())
    assert ("daily" in called) is daily_on
    assert ("supercore" in called) is supercore_on
    now = module.timeutil.now()
    assert (plugin._next_daily_claim(now) is not None) is daily_on


@pytest.mark.parametrize("reminder_times", [[], ["10:00", "17:00", "21:00"]])
@pytest.mark.parametrize("daily_on,supercore_on,daily_fallback,supercore_fallback", list(itertools.product([False, True], repeat=4)))
def test_fallback_range_and_master_switch_matrix(tmp_path, monkeypatch, daily_on, supercore_on, daily_fallback, supercore_fallback, reminder_times):
    _, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.store.record_supercore_identity("aiocqhttp", PERSONAL_OWNER, "supercore")
    plugin.store.update_settings({"auto_team_rewards": True, "reminder_times": reminder_times, **dict(zip(SWITCHES, [daily_on, supercore_on, daily_fallback, supercore_fallback]))})
    called = []

    async def claim(owner, **kwargs):
        called.extend(kwargs["tasks"])
        return {"status": "already", "tasks": [{"task": task, "status": "already"} for task in kwargs["tasks"]]}

    monkeypatch.setattr(plugin.activity, "claim_one_owner", claim)
    asyncio.run(plugin._run_fallback_claims())
    assert ("daily_checkin" in called) is (daily_on and daily_fallback)
    assert ("team_gift" in called) is (daily_on and daily_fallback)
    assert ("daily_login_reward" in called) is (supercore_on and supercore_fallback)
    assert context.sent == []
    asyncio.run(plugin._run_fallback_claims())
    assert len(called) == len(set(called))


@pytest.mark.parametrize("empty_reminders", [False, True])
def test_supercore_only_fallback_does_not_request_daily_flow(tmp_path, monkeypatch, empty_reminders):
    _, plugin, context = prepare(tmp_path, monkeypatch)
    plugin.store.record_supercore_identity("aiocqhttp", PERSONAL_OWNER, "supercore")
    plugin.store.set_supercore_reward_times("aiocqhttp", PERSONAL_OWNER, {"daily_task": "", "login_streak_reward": ""})
    patch = {"fallback_daily_enabled": False}
    if empty_reminders:
        patch["reminder_times"] = []
    plugin.store.update_settings(patch)
    plugin.client.responses.extend([
        team_info(), full_quota(login_reward_remain=1), envelope({"ret": 0}),
        full_quota(login_reward_remain=0),
    ])
    asyncio.run(plugin._run_fallback_claims())
    assert TEST_FLOW_MAP["daily_checkin"] not in plugin.client.calls
    assert TEST_FLOW_MAP["daily_login_reward"] in plugin.client.calls
    assert context.sent == []
    assert plugin.client.responses == []


def test_manual_reward_claim_is_not_disabled_by_schedule_switches(tmp_path, monkeypatch):
    _, plugin, _ = prepare(tmp_path, monkeypatch)
    plugin.store.update_settings({key: False for key in SWITCHES})
    plugin.client.responses.extend([
        team_info(), full_quota(login_reward_remain=1), envelope({"ret": 0}),
        full_quota(login_reward_remain=0),
    ])
    result = asyncio.run(plugin.activity.claim_one_owner(PERSONAL_OWNER, tasks=["daily_login_reward"], manual=True))
    assert result["status"] == "claimed"
    assert TEST_FLOW_MAP["daily_checkin"] not in plugin.client.calls
    assert plugin.client.responses == []


@pytest.mark.parametrize("patch,expected", [
    ({"supercore_reward_default_time": "21:30"}, {"supercore_rewards"}),
    ({"daily_claim_enabled": False}, {"daily_claim", "paid_checkin", "fallback_claim"}),
    ({"supercore_rewards_enabled": False}, {"supercore_rewards", "fallback_claim"}),
    ({"fallback_supercore_enabled": False}, {"fallback_claim"}),
    ({"card_theme": "dark"}, set()),
])
def test_settings_reschedule_only_affected_jobs(tmp_path, monkeypatch, patch, expected):
    module, plugin, _ = prepare(tmp_path, monkeypatch)
    called = []
    monkeypatch.setattr(plugin._scheduler, "reschedule", lambda names: called.append(names))
    assert panel_call(module, plugin, "panel_save_settings", body=patch)[0] == "json"
    assert called == [expected]
