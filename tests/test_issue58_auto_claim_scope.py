"""#58: automatic writes require a live bound-group scope."""

import asyncio
from datetime import datetime

import pytest

from conftest import TEST_FLOW_MAP
from test_issue60_credential_revocation import READ_FLOWS, ResponseGate
from test_plugin_smoke import FakeEvent
from test_server_team_flow import OWNER, create, save, setup

PLATFORM = "aiocqhttp"
GROUP = "123456"


def save_scoped(plugin, *, no_team=False, private=False):
    save(plugin)
    record = plugin.credentials.get(OWNER)
    plugin.credentials.save(
        OWNER, record["headers"], verified=True, consent_at=record["consent_at"],
        team_id=None if no_team else record["team_id"], role=record["role"],
        nickname=record["nickname"], avatar=record["avatar"],
        origin_platform_id=None if private else PLATFORM,
        origin_group_id=None if private else GROUP,
    )


def enable_login_reward(plugin):
    plugin.store.record_supercore_identity(PLATFORM, OWNER, "supercore")
    plugin.store.set_supercore_reward_times(PLATFORM, OWNER, {
        "daily_login_reward": "09:51", "daily_task": "", "login_streak_reward": "",
        "daily_spend_reward": "", "spend_streak_reward": "",
    })


async def unbind(module, plugin, mode):
    if mode == "command":
        result = [row async for row in plugin.cmd_disable(FakeEvent(admin=True))]
        assert "已关闭" in result[0].payload[1]
    else:
        module.request.body = {"bindings": []}
        assert (await plugin.panel_bindings())[0] == "json"
    assert not plugin.store.is_bound(PLATFORM, GROUP)


@pytest.mark.parametrize("no_team", [False, True])
@pytest.mark.parametrize("mode", ["command", "dashboard"])
def test_unbound_origin_cannot_run_supercore_or_fallback(tmp_path, monkeypatch, no_team, mode):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)
    save_scoped(plugin, no_team=no_team)
    enable_login_reward(plugin)
    late = now.replace(hour=23, minute=30)
    monkeypatch.setattr(module.timeutil, "now", lambda: late)
    plugin.store._clock = plugin.activity.clock = lambda: late

    async def scenario():
        await unbind(module, plugin, mode)
        route = (await plugin._resolve_credential_routing(plugin.credentials.rows()))[OWNER]
        assert route["claim_mode"] == "inactive"
        await plugin._run_supercore_rewards()
        await plugin._run_fallback_claims()
        await plugin._run_personal_claims("20:50", "2026-11-20")
        assert not [flow for flow, _ in http.calls if flow not in READ_FLOWS]
        assert plugin.credentials.usable(OWNER) is not None

    asyncio.run(scenario())


@pytest.mark.parametrize("no_team", [False, True])
@pytest.mark.parametrize("private", [False, True])
def test_valid_scope_survives_notification_mute_and_other_group_unbind(tmp_path, monkeypatch, no_team, private):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=20)
    save_scoped(plugin, no_team=no_team, private=private)
    enable_login_reward(plugin)
    plugin.store.bind_group(PLATFORM, "999")
    plugin.store.set_notify_muted(PLATFORM, GROUP, "supercore_failure", True)

    async def scenario():
        assert plugin._unbind_group(PLATFORM, "999")
        route = (await plugin._resolve_credential_routing(plugin.credentials.rows()))[OWNER]
        assert route["claim_mode"] == ("no_team" if no_team else "personal")
        assert route["group_id"] == GROUP
        await plugin._run_supercore_rewards()
        assert TEST_FLOW_MAP["daily_login_reward"] in [flow for flow, _ in http.calls]

    asyncio.run(scenario())


def test_private_no_team_uses_another_bound_membership(tmp_path, monkeypatch):
    _, plugin, _, _, _ = setup(tmp_path, monkeypatch, day=20)
    save_scoped(plugin, no_team=True, private=True)
    plugin.store.bind_group(PLATFORM, "999")
    plugin._unbind_group(PLATFORM, GROUP)

    async def scenario():
        route = (await plugin._resolve_credential_routing(plugin.credentials.rows()))[OWNER]
        assert (route["claim_mode"], route["group_id"]) == ("no_team", "999")
        plugin._unbind_group(PLATFORM, "999")
        assert (await plugin._resolve_credential_routing(plugin.credentials.rows()))[OWNER]["claim_mode"] == "inactive"

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["daily", "team_rewards", "personal", "supercore", "no_team", "fallback"])
@pytest.mark.parametrize("mode", ["command", "dashboard"])
def test_unbinding_during_quota_query_stops_automatic_write(tmp_path, monkeypatch, kind, mode):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch, day=20)
    if kind == "fallback":
        late = now.replace(hour=23, minute=30)
        monkeypatch.setattr(module.timeutil, "now", lambda: late)
        plugin.store._clock = plugin.activity.clock = lambda: late

    async def scenario():
        if kind in {"daily", "team_rewards"}:
            await create(plugin)
        else:
            save_scoped(plugin, no_team=kind == "no_team")
        http.only_owner = True
        enable_login_reward(plugin)
        http.calls.clear()
        gate = ResponseGate(http)
        plugin.activity.client = gate
        if kind == "daily":
            run = plugin._run_team_claims("09:50", "2026-11-20")
        elif kind == "team_rewards":
            run = plugin._run_team_rewards("09:50", "2026-11-20")
        elif kind == "personal":
            run = plugin._run_personal_claims("09:50", "2026-11-20")
        elif kind == "fallback":
            run = plugin._run_fallback_claims()
        else:
            run = plugin._run_supercore_rewards()
        task = asyncio.create_task(run)
        try:
            await asyncio.wait_for(gate.entered.wait(), 3)
            await unbind(module, plugin, mode)
            gate.release.set()
            await asyncio.wait_for(task, 3)
            assert not [flow for flow, _ in http.calls if flow not in READ_FLOWS]
        finally:
            gate.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["team_rewards", "personal", "supercore"])
def test_unbinding_between_writes_preserves_first_but_stops_next(tmp_path, monkeypatch, kind):
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch, day=20)

    async def scenario():
        if kind == "team_rewards":
            await create(plugin)
        else:
            save_scoped(plugin)
        http.only_owner = True
        enable_login_reward(plugin)
        if kind == "supercore":
            plugin.store.set_supercore_reward_times(PLATFORM, OWNER, {
                "daily_login_reward": "", "login_streak_reward": "09:51",
            })
        entered, release = asyncio.Event(), asyncio.Event()

        async def wait(_):
            entered.set()
            await release.wait()

        plugin.activity._sleep = wait
        http.calls.clear()
        if kind == "team_rewards":
            run = plugin._run_team_rewards("09:50", "2026-11-20")
        elif kind == "personal":
            run = plugin._run_personal_claims("09:50", "2026-11-20")
        else:
            run = plugin._run_supercore_rewards()
        task = asyncio.create_task(run)
        try:
            await asyncio.wait_for(entered.wait(), 3)
            first = [flow for flow, _ in http.calls if flow not in READ_FLOWS]
            assert len(first) == 1
            await unbind(module, plugin, "dashboard")
            release.set()
            await asyncio.wait_for(task, 3)
            assert [flow for flow, _ in http.calls if flow not in READ_FLOWS] == first
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_automatic_identity_probe_rechecks_scope_after_role_query(tmp_path, monkeypatch):
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch, day=20)
    save_scoped(plugin, no_team=True)
    gate = ResponseGate(http, "role")
    plugin.activity.client = gate

    async def scenario():
        task = asyncio.create_task(plugin._probe_unknown_credentials_on_startup())
        try:
            await asyncio.wait_for(gate.entered.wait(), 3)
            await unbind(module, plugin, "command")
            gate.release.set()
            await asyncio.wait_for(task, 3)
            assert not [flow for flow, _ in http.calls if flow not in READ_FLOWS]
        finally:
            gate.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())
