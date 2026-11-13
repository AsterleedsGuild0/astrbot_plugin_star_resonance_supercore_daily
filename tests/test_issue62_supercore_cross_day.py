"""#62: 当天去重不能过滤掉次日的超核奖励时刻。"""

from datetime import datetime

import pytest

from test_fallback_claims import prepare
from test_issue30_supercore import freeze_clock
from test_silent_mode import PERSONAL_OWNER

PLATFORM = "aiocqhttp"
TASK = "daily_login_reward"
DAY = "2026-11-13"


def setup_schedule(tmp_path, monkeypatch, *, hour=21, minute=0):
    module, plugin, _ = prepare(tmp_path, monkeypatch, hour=hour, minute=minute, day=13)
    plugin.store.update_settings({
        "reminder_times": ["10:00", "20:00", "21:00"],
        "supercore_before_minutes": 9,
        "supercore_time_source": "derive",
    })
    plugin.store.record_supercore_identity(PLATFORM, PERSONAL_OWNER, "supercore")
    plugin.store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {
        task_id: "global" if task_id == TASK else ""
        for task_id in module.SUPERCORE_REWARD_TASK_IDS
    })
    return module, plugin


def finish_slot(plugin, status, slot="19:51"):
    assert plugin.store.begin_supercore_reward(PERSONAL_OWNER, TASK, day=DAY, schedule_slot=slot)
    plugin.store.finish_supercore_reward(PERSONAL_OWNER, TASK, status, day=DAY)


@pytest.mark.parametrize("status", ["claimed", "already"])
def test_settled_today_schedules_first_slot_tomorrow(tmp_path, monkeypatch, status):
    module, plugin = setup_schedule(tmp_path, monkeypatch)
    finish_slot(plugin, status)
    assert plugin._next_supercore_reward_time(module.timeutil.now()) == datetime(
        2026, 11, 14, 9, 51, tzinfo=module.timeutil.TZ
    )


def test_today_remaining_slot_and_tomorrow_first_slot(tmp_path, monkeypatch):
    module, plugin = setup_schedule(tmp_path, monkeypatch, hour=19, minute=51)
    finish_slot(plugin, "failed")
    before_late = datetime(2026, 11, 13, 19, 52, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, before_late)
    assert plugin._next_supercore_reward_time(before_late) == before_late.replace(hour=20, minute=51)

    after_late = before_late.replace(hour=21, minute=0)
    freeze_clock(module, plugin, monkeypatch, after_late)
    assert plugin._next_supercore_reward_time(after_late) == datetime(
        2026, 11, 14, 9, 51, tzinfo=module.timeutil.TZ
    )
    assert not plugin.store.begin_supercore_reward(
        PERSONAL_OWNER, TASK, day=DAY, retry_unsettled=True, schedule_slot="19:51"
    )


def test_passed_clock_date_controls_cross_midnight_ledger(tmp_path, monkeypatch):
    module, plugin = setup_schedule(tmp_path, monkeypatch, hour=23, minute=59)
    finish_slot(plugin, "claimed")
    after_midnight = datetime(2026, 11, 14, 0, 1, tzinfo=module.timeutil.TZ)
    assert plugin._next_supercore_reward_time(after_midnight) == after_midnight.replace(hour=9, minute=51)


def test_tomorrow_uses_personal_time_even_when_all_tasks_settled(tmp_path, monkeypatch):
    module, plugin = setup_schedule(tmp_path, monkeypatch)
    plugin.store.set_supercore_reward_times(PLATFORM, PERSONAL_OWNER, {"daily_task": "08:00"})
    finish_slot(plugin, "claimed")
    plugin.store.finish_supercore_reward(PERSONAL_OWNER, "daily_task", "already", day=DAY)
    assert plugin._next_supercore_reward_time(module.timeutil.now()) == datetime(
        2026, 11, 14, 8, 0, tzinfo=module.timeutil.TZ
    )


def test_unknown_identity_probes_again_tomorrow(tmp_path, monkeypatch):
    module, plugin, _ = prepare(tmp_path, monkeypatch, hour=21, minute=0, day=13)
    plugin.store.update_settings({
        "reminder_times": ["10:00", "20:00", "21:00"],
        "supercore_before_minutes": 9,
        "supercore_time_source": "derive",
    })
    plugin.store.mark_probe_attempted(PERSONAL_OWNER, DAY)
    assert plugin._next_supercore_reward_time(module.timeutil.now()) == datetime(
        2026, 11, 14, 9, 51, tzinfo=module.timeutil.TZ
    )
