"""#56: temporary qualification and interrupted exclusive claims recover safely."""

import asyncio
import json

import pytest

from conftest import TEST_FLOW_MAP
from test_issue58_auto_claim_scope import PLATFORM, save_scoped
from test_issue60_credential_revocation import READ_FLOWS, ResponseGate
from test_server_team_flow import OWNER, setup

TASK = "daily_spend_reward"
FLOW = TEST_FLOW_MAP[TASK]


def configure(module, plugin, monkeypatch, now, *, task=TASK, hour=9, minute=51):
    clock = [now.replace(hour=hour, minute=minute)]
    monkeypatch.setattr(module.timeutil, "now", lambda: clock[0])
    plugin.store._clock = plugin.activity.clock = lambda: clock[0]
    plugin.store.record_supercore_identity(PLATFORM, OWNER, "supercore")
    plugin.store.set_supercore_reward_times(PLATFORM, OWNER, {
        "daily_login_reward": "", "daily_task": "", "login_streak_reward": "",
        "daily_spend_reward": "", "spend_streak_reward": "", task: "global",
    })

    async def no_sleep(_):
        pass

    plugin.activity._sleep = no_sleep
    return clock


def writes(http):
    return [flow for flow, _ in http.calls if flow not in READ_FLOWS]


class QuotaControl:
    def __init__(self, http):
        self.http = http
        self.qualified = True
        self.missing = False

    def post(self, url, **kwargs):
        response = self.http.post(url, **kwargs)
        if not url.endswith("/GetRecentRoleList") and kwargs["json"]["flow_id"] == TEST_FLOW_MAP["quota"]:
            payload = dict(response.payload)
            data = json.loads(payload["data"])
            if self.missing:
                data["holdList"].pop(str(FLOW), None)
            else:
                data["holdList"][str(FLOW)]["giftQualified"] = int(self.qualified)
            payload["data"] = json.dumps(data)
            response.payload = payload
        return response


class WriteGate:
    def __init__(self, http):
        self.http = http
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    def post(self, url, **kwargs):
        response = self.http.post(url, **kwargs)
        if url.endswith("/GetRecentRoleList") or kwargs["json"]["flow_id"] != FLOW:
            return response
        gate = self

        class Paused:
            status = response.status

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def json(self, **kwargs):
                gate.entered.set()
                await gate.release.wait()
                return await response.json(**kwargs)

        return Paused()


@pytest.mark.parametrize("reason", ["quota", "business", "legacy"])
def test_transient_insufficient_condition_retries_only_at_later_slot(tmp_path, monkeypatch, reason):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)
    save_scoped(plugin)
    clock = configure(module, plugin, monkeypatch, now)
    control = QuotaControl(http)
    plugin.activity.client = control
    if reason == "quota":
        control.qualified = False
    elif reason == "business":
        http.flow_responses[FLOW] = {"ret": 40006, "msg": "尚未满足条件"}
    else:
        plugin.store.record_flow_ineligible(OWNER, FLOW, "2026-11-20", "ineligible")

    async def scenario():
        await plugin._run_supercore_rewards()
        if reason != "legacy":
            assert plugin.store.supercore_rewards_today()[OWNER][TASK]["status"] == "ineligible"
            before = list(writes(http))
            await plugin._run_supercore_rewards()
            assert writes(http) == before
            assert plugin.store.flow_conclusion(OWNER, FLOW, "2026-11-20") is None
            control.qualified = True
            http.flow_responses.pop(FLOW, None)
            clock[0] = clock[0].replace(hour=16, minute=51)
            await plugin._run_supercore_rewards()
        assert writes(http)[-1:] == [FLOW]
        assert plugin.store.supercore_rewards_today()[OWNER][TASK]["status"] == "claimed"
        count = len(writes(http))
        clock[0] = clock[0].replace(hour=20, minute=51)
        await plugin._run_supercore_rewards()
        assert len(writes(http)) == count

    asyncio.run(scenario())


def test_same_day_unreachable_streak_remains_deduplicated(tmp_path, monkeypatch):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=8)
    save_scoped(plugin)
    clock = configure(module, plugin, monkeypatch, now, task="login_streak_reward")
    flow7, flow15, flow28 = (TEST_FLOW_MAP[f"login_streak_{days}"] for days in (7, 15, 28))
    http.reward_written.add(flow7)
    http.flow_responses.update({
        flow15: {"ret": 40006, "msg": "签到天数不足"},
        flow28: {"ret": 40006, "msg": "签到天数不足"},
    })

    async def scenario():
        await plugin._run_supercore_rewards()
        assert writes(http) == [flow15, flow28]
        assert plugin.store.flow_conclusion(OWNER, flow15, "2026-11-08") == "ineligible"
        clock[0] = clock[0].replace(hour=16, minute=51)
        await plugin._run_supercore_rewards()
        assert writes(http) == [flow15, flow28]

    asyncio.run(scenario())


def test_possible_streak_day_shortfall_is_rechecked_later(tmp_path, monkeypatch):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=15)
    save_scoped(plugin)
    clock = configure(module, plugin, monkeypatch, now, task="login_streak_reward")
    flow7, flow15, flow28 = (TEST_FLOW_MAP[f"login_streak_{days}"] for days in (7, 15, 28))
    http.reward_written.add(flow7)
    http.flow_responses.update({
        flow15: {"ret": 40006, "msg": "签到天数不足"},
        flow28: {"ret": 40006, "msg": "签到天数不足"},
    })

    async def scenario():
        await plugin._run_supercore_rewards()
        assert plugin.store.flow_conclusion(OWNER, flow15, "2026-11-15") is None
        assert plugin.store.flow_conclusion(OWNER, flow28, "2026-11-15") == "ineligible"
        http.flow_responses.pop(flow15)
        clock[0] = clock[0].replace(hour=16, minute=51)
        await plugin._run_supercore_rewards()
        assert writes(http).count(flow15) == 2
        assert writes(http).count(flow28) == 1
        assert flow15 in http.reward_written

    asyncio.run(scenario())


def test_cancel_after_write_reconciles_quota_without_duplicate_and_blocks_concurrency(tmp_path, monkeypatch):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)
    save_scoped(plugin)
    configure(module, plugin, monkeypatch, now, hour=23, minute=30)
    plugin.store.update_settings({"fallback_daily_enabled": False})
    gate = WriteGate(http)
    plugin.activity.client = gate

    async def scenario():
        task = asyncio.create_task(plugin._run_supercore_rewards())
        try:
            await asyncio.wait_for(gate.entered.wait(), 3)
            assert writes(http) == [FLOW]
            await plugin._run_supercore_rewards()
            await plugin._run_fallback_claims()
            assert writes(http) == [FLOW]
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert plugin.store.supercore_rewards_today()[OWNER][TASK]["status"] == "pending"
            plugin.activity.client = http
            before = len(http.calls)
            await plugin._run_supercore_rewards()
            assert writes(http) == [FLOW]
            assert TEST_FLOW_MAP["quota"] in [flow for flow, _ in http.calls[before:]]
            assert plugin.store.supercore_rewards_today()[OWNER][TASK]["status"] == "already"
        finally:
            gate.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())

def test_cancel_before_write_retries_after_read_only_check_and_bad_quota_does_not_write(tmp_path, monkeypatch):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)
    save_scoped(plugin)
    clock = configure(module, plugin, monkeypatch, now)
    gate = ResponseGate(http)
    plugin.activity.client = gate

    async def scenario():
        task = asyncio.create_task(plugin._run_supercore_rewards())
        try:
            await asyncio.wait_for(gate.entered.wait(), 3)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert plugin.store.supercore_rewards_today()[OWNER][TASK]["status"] == "pending"
            assert writes(http) == []
            control = QuotaControl(http)
            control.missing = True
            plugin.activity.client = control
            assert plugin._next_supercore_reward_time(clock[0]) == clock[0]
            await plugin._run_supercore_rewards()
            assert writes(http) == []
            assert plugin._next_supercore_reward_time(clock[0]) > clock[0]
            control.missing = False
            clock[0] = clock[0].replace(hour=16, minute=51)
            await plugin._run_supercore_rewards()
            assert writes(http) == [FLOW]
            assert plugin.store.supercore_rewards_today()[OWNER][TASK]["status"] == "claimed"
        finally:
            gate.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())




def test_recovery_does_not_spin_when_scope_is_inactive_or_task_disabled(tmp_path, monkeypatch):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)
    save_scoped(plugin)
    clock = configure(module, plugin, monkeypatch, now)
    assert plugin.store.begin_supercore_reward(OWNER, TASK, day="2026-11-20", schedule_slot="09:51")
    plugin._unbind_group(PLATFORM, "123456")

    async def scenario():
        assert plugin._next_supercore_reward_time(clock[0]) == clock[0]
        await plugin._run_supercore_rewards()
        assert writes(http) == []
        assert plugin.store.supercore_rewards_today()[OWNER][TASK]["status"] == "pending"
        next_time = plugin._next_supercore_reward_time(clock[0])
        assert next_time is None or next_time > clock[0]
        plugin.store.set_supercore_reward_times(PLATFORM, OWNER, {TASK: ""})
        plugin._supercore_recovery_attempted.clear()
        next_time = plugin._next_supercore_reward_time(clock[0])
        assert next_time is None or next_time > clock[0]

    asyncio.run(scenario())


def test_fallback_reconciles_legacy_pending_before_recovery(tmp_path, monkeypatch):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)
    save_scoped(plugin)
    configure(module, plugin, monkeypatch, now, hour=23, minute=30)
    plugin.store.update_settings({"fallback_daily_enabled": False})
    assert plugin.store.begin_supercore_reward(OWNER, TASK, day="2026-11-20", schedule_slot="20:51")
    http.reward_written.add(FLOW)

    async def scenario():
        await plugin._run_fallback_claims()
        assert writes(http) == []
        assert TEST_FLOW_MAP["quota"] in [flow for flow, _ in http.calls]
        assert plugin.store.supercore_rewards_today()[OWNER][TASK]["status"] == "already"

    asyncio.run(scenario())
