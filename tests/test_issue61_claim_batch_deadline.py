"""#61: a claim batch never sends writes or accepts new-day quotas after its boundary."""

import asyncio
import importlib
import json
from datetime import timedelta

import pytest

from conftest import TEST_FLOW_MAP
from test_issue58_auto_claim_scope import enable_login_reward, save_scoped
from test_issue60_credential_revocation import READ_FLOWS, ResponseGate
from test_server_team_flow import OWNER, Response, create, setup


def install_clock(module, plugin, monkeypatch, value):
    current = [value]
    monkeypatch.setattr(module.timeutil, "now", lambda: current[0])
    plugin.store._clock = plugin.activity.clock = lambda: current[0]
    return current


def writes(http):
    return [flow for flow, _ in http.calls if flow not in READ_FLOWS]


@pytest.mark.parametrize("kind", ["daily", "team_rewards", "personal", "supercore", "panel", "fallback", "scheduler"])
def test_quota_response_crossing_midnight_cannot_create_next_day_claim(tmp_path, monkeypatch, kind):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)

    async def scenario():
        if kind in {"daily", "team_rewards", "panel", "scheduler"}:
            team = await create(plugin)
        else:
            save_scoped(plugin)
            team = None
        enable_login_reward(plugin)
        http.only_owner = True
        clock = install_clock(module, plugin, monkeypatch, now.replace(hour=23, minute=58))
        http.calls.clear()
        gate = ResponseGate(http)
        plugin.activity.client = gate
        if kind == "daily":
            run = plugin._run_team_claims("20:50", "2026-11-20")
        elif kind == "team_rewards":
            run = plugin._run_team_rewards("20:50", "2026-11-20")
        elif kind == "personal":
            run = plugin._run_personal_claims("20:50", "2026-11-20")
        elif kind == "supercore":
            run = plugin._run_supercore_rewards()
        elif kind == "fallback":
            run = plugin._run_fallback_claims()
        elif kind == "scheduler":
            run = plugin._run_claims()
        else:
            run = plugin.activity.run_panel_tasks(
                team["team_id"], target_qq=OWNER,
                tasks=["daily_checkin", "daily_login_reward"],
            )
        task = asyncio.create_task(run)
        try:
            await asyncio.wait_for(gate.entered.wait(), 3)
            clock[0] = clock[0].replace(day=21, hour=0, minute=0)
            gate.release.set()
            await asyncio.wait_for(task, 3)
            assert writes(http) == []
            for day in ("2026-11-20", "2026-11-21"):
                assert plugin.store.flow_conclusion(OWNER, TEST_FLOW_MAP["daily_checkin"], day) is None
            plugin.activity.client = http
            result = await plugin.activity.claim_one_owner(OWNER, tasks=["daily_checkin"])
            assert result["status"] == "claimed"
            assert writes(http) == [TEST_FLOW_MAP["daily_checkin"]]
        finally:
            gate.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["daily", "personal", "panel"])
def test_waiting_for_lock_past_midnight_does_not_rebase_batch(tmp_path, monkeypatch, kind):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)

    async def scenario():
        team = await create(plugin)
        http.only_owner = True
        clock = install_clock(module, plugin, monkeypatch, now.replace(hour=23, minute=58))
        http.calls.clear()
        if kind == "daily":
            lock = plugin.activity._lock(team["team_id"])
            run = lambda: plugin.activity.claim_daily(team["team_id"], target_qq=OWNER)
        elif kind == "panel":
            lock = plugin.activity._lock(team["team_id"])
            run = lambda: plugin.activity.run_panel_tasks(team["team_id"], target_qq=OWNER, tasks=["daily_checkin"])
        else:
            lock = plugin.activity._lock(f"owner:{OWNER}")
            run = lambda: plugin.activity.claim_one_owner(OWNER, tasks=["daily_checkin"])
        async with lock:
            task = asyncio.create_task(run())
            await asyncio.sleep(0)
            clock[0] = clock[0].replace(day=21, hour=0, minute=0)
        await asyncio.wait_for(task, 3)
        assert writes(http) == []
        assert plugin.store.flow_conclusion(OWNER, TEST_FLOW_MAP["daily_checkin"], "2026-11-21") is None

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["personal", "panel", "team_rewards"])
def test_midnight_during_write_interval_keeps_only_first_request(tmp_path, monkeypatch, kind):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)

    async def scenario():
        team = await create(plugin)
        http.only_owner = True
        clock = install_clock(module, plugin, monkeypatch, now.replace(hour=23, minute=58))
        entered, release = asyncio.Event(), asyncio.Event()

        async def wait(_):
            entered.set()
            await release.wait()

        http.calls.clear()
        if kind == "personal":
            run = plugin.activity.claim_one_owner(OWNER, tasks=["daily_checkin", "daily_login_reward"], sleep=wait)
        elif kind == "panel":
            run = plugin.activity.run_panel_tasks(team["team_id"], target_qq=OWNER, tasks=["daily_checkin", "daily_login_reward"], sleep=wait)
        else:
            run = plugin.activity.claim_team_rewards(team["team_id"], sleep=wait)
        task = asyncio.create_task(run)
        try:
            await asyncio.wait_for(entered.wait(), 3)
            first = writes(http)
            assert len(first) == 1
            clock[0] = clock[0].replace(day=21, hour=0, minute=0)
            release.set()
            await asyncio.wait_for(task, 3)
            assert writes(http) == first
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("boundary", ["reset", "expired", "replacement"])
def test_activity_boundary_during_quota_stops_old_scope(tmp_path, monkeypatch, boundary):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)
    save_scoped(plugin)
    clock = install_clock(module, plugin, monkeypatch, now.replace(hour=20, minute=30))
    if boundary == "reset":
        clock[0] = clock[0].replace(day=30, hour=23, minute=58)
    elif boundary == "expired":
        plugin.store.update_settings({"activity_end": "2026-11-20 20:30"})
    gate = ResponseGate(http)
    plugin.activity.client = gate

    async def scenario():
        task = asyncio.create_task(plugin.activity.claim_one_owner(OWNER, tasks=["daily_checkin"]))
        try:
            await asyncio.wait_for(gate.entered.wait(), 3)
            if boundary == "reset":
                clock[0] += timedelta(minutes=1)
            elif boundary == "expired":
                clock[0] += timedelta(minutes=1)
            else:
                plugin.store.update_settings({"activity_end": "2026-11-25 23:59"})
            gate.release.set()
            await asyncio.wait_for(task, 3)
            assert writes(http) == []
        finally:
            gate.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_wechat_renewal_crossing_midnight_does_not_retry_write(tmp_path, monkeypatch):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)
    save_scoped(plugin)
    record = plugin.credentials.get(OWNER)
    plugin.credentials.save(
        OWNER, {**record["headers"], "T-ACCOUNT-TYPE": "wx", "T-APPID": "wxfa0c35392d06b82f"},
        verified=True, consent_at=record["consent_at"], team_id=record["team_id"],
        role=record["role"], refresh_token="synthetic-refresh", origin_platform_id="aiocqhttp",
        origin_group_id="123456",
    )
    clock = install_clock(module, plugin, monkeypatch, now.replace(hour=23, minute=58))
    original_post = http.post

    def post(url, **kwargs):
        response = original_post(url, **kwargs)
        if not url.endswith("/GetRecentRoleList") and kwargs["json"]["flow_id"] == TEST_FLOW_MAP["daily_login_reward"]:
            return Response({"ret": 7001, "data": {}})
        return response

    http.post = post
    entered, release = asyncio.Event(), asyncio.Event()

    async def renew(*args, **kwargs):
        entered.set()
        await release.wait()
        return "synthetic-access", "synthetic-new-refresh"

    activity_module = importlib.import_module(type(plugin.activity).__module__)
    monkeypatch.setattr(activity_module, "refresh_wechat_token", renew)

    async def scenario():
        task = asyncio.create_task(plugin.activity.claim_one_owner(OWNER, tasks=["daily_login_reward"]))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            assert writes(http) == [TEST_FLOW_MAP["daily_login_reward"]]
            clock[0] = clock[0].replace(day=21, hour=0, minute=0)
            release.set()
            await asyncio.wait_for(task, 3)
            assert writes(http) == [TEST_FLOW_MAP["daily_login_reward"]]
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["daily", "personal", "panel", "team_rewards", "supercore"])
def test_write_response_crossing_midnight_remains_unconfirmed(tmp_path, monkeypatch, kind):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)

    async def scenario():
        team = await create(plugin)
        http.only_owner = True
        clock = install_clock(module, plugin, monkeypatch, now.replace(hour=23, minute=58))
        first_flow = TEST_FLOW_MAP[
            "team_gift" if kind == "team_rewards"
            else "login_streak_7" if kind == "supercore"
            else "daily_checkin"
        ]
        entered, release = asyncio.Event(), asyncio.Event()

        class WriteResponseGate:
            def post(self, url, **kwargs):
                response = http.post(url, **kwargs)
                if not url.endswith("/GetRecentRoleList") and kwargs["json"]["flow_id"] == TEST_FLOW_MAP["quota"]:
                    payload = json.loads(response.payload["data"])
                    for key in ("share_daily_task", "claim_daily_task"):
                        payload["holdList"][str(TEST_FLOW_MAP[key])] = {"remain": 0}
                    response.payload["data"] = json.dumps(payload)
                if url.endswith("/GetRecentRoleList") or kwargs["json"]["flow_id"] != first_flow:
                    return response

                class Paused:
                    status = response.status

                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *args):
                        return False

                    async def json(self, **kwargs):
                        entered.set()
                        await release.wait()
                        return await response.json(**kwargs)

                return Paused()

        plugin.activity.client = WriteResponseGate()
        http.calls.clear()
        if kind == "daily":
            run = plugin.activity.claim_daily(team["team_id"], target_qq=OWNER)
        elif kind == "personal":
            run = plugin.activity.claim_one_owner(OWNER, tasks=["daily_checkin", "daily_task"])
        elif kind == "panel":
            run = plugin.activity.run_panel_tasks(team["team_id"], target_qq=OWNER, tasks=["daily_checkin", "daily_task"])
        elif kind == "team_rewards":
            run = plugin.activity.claim_team_rewards(team["team_id"])
        else:
            run = plugin.activity.claim_one_owner(OWNER, tasks=["login_streak_reward"])
        task = asyncio.create_task(run)
        try:
            await asyncio.wait_for(entered.wait(), 3)
            clock[0] = clock[0].replace(day=21, hour=0, minute=0)
            release.set()
            result = await asyncio.wait_for(task, 3)
            rows = result["tasks"] if isinstance(result, dict) else result
            owner_rows = [row for row in rows if row.get("owner_qq", OWNER) == OWNER]
            assert owner_rows[0]["status"] == "unconfirmed"
            assert plugin.store.flow_conclusion(OWNER, TEST_FLOW_MAP["share_daily_task"], "2026-11-21") is None
            assert plugin.store.flow_conclusion(OWNER, TEST_FLOW_MAP["claim_daily_task"], "2026-11-21") is None
            assert writes(http) == [first_flow]
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["daily", "personal", "panel", "team_rewards", "supercore"])
def test_confirmation_timeout_after_midnight_preserves_unconfirmed_result(tmp_path, monkeypatch, kind):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)

    async def scenario():
        team = await create(plugin)
        http.only_owner = True
        clock = install_clock(module, plugin, monkeypatch, now.replace(hour=23, minute=58))
        entered, release = asyncio.Event(), asyncio.Event()

        class ConfirmationGate:
            quota_reads = 0

            def post(self, url, **kwargs):
                response = http.post(url, **kwargs)
                if url.endswith("/GetRecentRoleList") or kwargs["json"]["flow_id"] != TEST_FLOW_MAP["quota"]:
                    return response
                self.quota_reads += 1
                if self.quota_reads != 2:
                    return response

                class TimedOut:
                    status = 200

                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *args):
                        return False

                    async def json(self, **kwargs):
                        entered.set()
                        await release.wait()
                        raise asyncio.TimeoutError

                return TimedOut()

        async def no_sleep(_):
            pass

        plugin.activity._sleep = no_sleep
        plugin.activity.client = ConfirmationGate()
        http.calls.clear()
        if kind == "daily":
            run = plugin.activity.claim_daily(team["team_id"], target_qq=OWNER)
        elif kind == "personal":
            run = plugin.activity.claim_one_owner(OWNER, tasks=["daily_checkin"])
        elif kind == "panel":
            run = plugin.activity.run_panel_tasks(team["team_id"], target_qq=OWNER, tasks=["daily_checkin"])
        elif kind == "team_rewards":
            run = plugin.activity.claim_team_rewards(team["team_id"])
        else:
            run = plugin.activity.claim_one_owner(OWNER, tasks=["login_streak_reward"])
        task = asyncio.create_task(run)
        try:
            await asyncio.wait_for(entered.wait(), 3)
            sent = list(writes(http))
            assert sent
            clock[0] = clock[0].replace(day=21, hour=0, minute=0)
            release.set()
            result = await asyncio.wait_for(task, 3)
            rows = result["tasks"] if isinstance(result, dict) else result
            owner_rows = [row for row in rows if row.get("owner_qq", OWNER) == OWNER]
            assert owner_rows[0]["status"] == "unconfirmed"
            assert writes(http) == sent
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())

