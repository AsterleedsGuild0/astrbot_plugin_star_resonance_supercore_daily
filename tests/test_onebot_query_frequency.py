"""面板展示与实时任务的 OneBot 调用次数及成员校验边界。"""

import asyncio
from collections import Counter
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from test_plugin_smoke import FIXED, load_plugin

PLATFORM = "aiocqhttp"
GROUPS = ("123456", "654321", "777777")


def setup(tmp_path, monkeypatch):
    module, plugin, context = load_plugin(tmp_path)
    monkeypatch.setattr(module.timeutil, "now", lambda: FIXED)
    plugin.store.update_settings({"bindings": [
        {"platform_id": PLATFORM, "group_id": group} for group in GROUPS
    ]})
    bot = context.get_platform_inst(PLATFORM).bot
    bot.groups = [{"group_id": int(group), "group_name": f"示例群{group}"} for group in GROUPS]
    for qq in ("1001", "1002"):
        plugin.store.create_team(
            umo=f"{PLATFORM}:GroupMessage:{GROUPS[0]}", platform_id=PLATFORM,
            group_id=GROUPS[0], registrant=qq, name=f"示例小队{qq}",
        )
    module.request.query = {}
    return module, plugin, context, bot


def counts(bot):
    return Counter(action for action, _ in bot.calls)


def member_counts(bot):
    return Counter(str(kwargs["group_id"]) for action, kwargs in bot.calls
                   if action == "get_group_member_list")


def originless_row():
    return {"owner_qq": "990000001", "initiator_qq": "990000001",
            "verified": True, "team_id": "unregistered", "nickname": "示例成员"}


def test_panel_endpoints_share_concurrent_and_sequential_queries(tmp_path, monkeypatch):
    module, plugin, _, bot = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(plugin.credentials, "rows", lambda: [originless_row()])

    async def scenario():
        results = await asyncio.gather(
            plugin.panel_overview(), plugin.panel_notifications(),
            plugin.panel_credentials(), plugin.panel_bots(), plugin.panel_bots(),
        )
        assert all(result[0] == "json" for result in results)
        assert member_counts(bot) == Counter({group: 1 for group in GROUPS})
        assert counts(bot)["get_group_list"] == 1
        assert counts(bot)["get_login_info"] == 1
        await plugin.panel_overview()
        await plugin.panel_notifications()
        await plugin.panel_credentials()
        module.request.query = {"platform_id": PLATFORM}
        await plugin.panel_groups()
        assert member_counts(bot) == Counter({group: 1 for group in GROUPS})
        assert counts(bot)["get_group_list"] == 1

    asyncio.run(scenario())


def test_empty_credentials_page_does_not_query_onebot(tmp_path, monkeypatch):
    _, plugin, _, bot = setup(tmp_path, monkeypatch)
    result = asyncio.run(plugin.panel_credentials())
    assert result[0] == "json"
    assert result[1]["credentials"] == []
    assert not bot.calls


def test_overview_reuses_members_for_originless_routing_even_on_force_refresh(tmp_path, monkeypatch):
    module, plugin, _, bot = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(plugin.credentials, "rows", lambda: [originless_row()])
    module.request.query = {"refresh": "true"}
    asyncio.run(plugin.panel_overview())
    assert member_counts(bot) == Counter({group: 1 for group in GROUPS})
    assert counts(bot)["get_group_list"] == 1


def test_panel_member_ttl_and_longer_group_metadata_ttl(tmp_path, monkeypatch):
    module, plugin, _, bot = setup(tmp_path, monkeypatch)
    clock = [1000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])

    async def scenario():
        await plugin.panel_notifications()
        await plugin.panel_bots()
        clock[0] += 59
        await plugin.panel_notifications()
        assert counts(bot)["get_group_member_list"] == 3
        clock[0] += 1
        await plugin.panel_notifications()
        await plugin.panel_bots()
        assert counts(bot)["get_group_member_list"] == 6
        assert counts(bot)["get_group_list"] == 1
        assert counts(bot)["get_login_info"] == 1
        clock[0] += 240
        await plugin.panel_notifications()
        await plugin.panel_bots()
        assert counts(bot)["get_group_list"] == 2
        assert counts(bot)["get_login_info"] == 2

    asyncio.run(scenario())


def test_force_refresh_bypasses_display_cache(tmp_path, monkeypatch):
    module, plugin, _, bot = setup(tmp_path, monkeypatch)

    async def scenario():
        await plugin.panel_notifications()
        bot.members = [{"user_id": 42}]
        cached = (await plugin.panel_notifications())[1]
        assert cached["groups"][0]["members"]
        module.request.query = {"refresh": "true"}
        fresh = (await plugin.panel_notifications())[1]
        assert not fresh["groups"][0]["members"]
        assert member_counts(bot) == Counter({group: 2 for group in GROUPS})
        assert counts(bot)["get_group_list"] == 2

    asyncio.run(scenario())


def test_failed_panel_list_is_unknown_and_retried_after_short_cooldown(tmp_path, monkeypatch):
    module, plugin, _, bot = setup(tmp_path, monkeypatch)
    clock = [1000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    original = bot.call_action
    failing = [True]

    async def call_action(action, **kwargs):
        result = await original(action, **kwargs)
        if action == "get_group_member_list" and failing[0]:
            raise RuntimeError("fake unavailable")
        return result

    monkeypatch.setattr(bot, "call_action", call_action)

    async def scenario():
        failed = (await plugin.panel_notifications())[1]
        assert all(not group["members_known"] for group in failed["groups"])
        failing[0] = False
        clock[0] += 4
        cached = (await plugin.panel_notifications())[1]
        assert all(not group["members_known"] for group in cached["groups"])
        assert counts(bot)["get_group_member_list"] == 3
        clock[0] += 1
        recovered = (await plugin.panel_notifications())[1]
        assert all(group["members_known"] for group in recovered["groups"])
        assert counts(bot)["get_group_member_list"] == 6

    asyncio.run(scenario())


def test_platform_and_replaced_bot_do_not_borrow_panel_cache(tmp_path, monkeypatch):
    _, plugin, context, bot = setup(tmp_path, monkeypatch)
    other_bot = type(bot)()
    other_bot.members = [{"user_id": 99}]
    other = SimpleNamespace(bot=other_bot, meta=lambda: SimpleNamespace(name="aiocqhttp", id="other"))
    context.platform_manager.platform_insts.append(other)

    async def scenario():
        assert await plugin._panel_group_members(PLATFORM, GROUPS[0]) == bot.members
        assert await plugin._panel_group_members("other", GROUPS[0]) == [{"user_id": 99}]
        assert counts(bot)["get_group_member_list"] == 1
        assert counts(other_bot)["get_group_member_list"] == 1
        replacement = type(bot)()
        replacement.members = [{"user_id": 88}]
        context.get_platform_inst(PLATFORM).bot = replacement
        assert await plugin._panel_group_members(PLATFORM, GROUPS[0]) == [{"user_id": 88}]
        assert counts(replacement)["get_group_member_list"] == 1

    asyncio.run(scenario())


def test_binding_changes_invalidate_display_cache(tmp_path, monkeypatch):
    _, plugin, _, bot = setup(tmp_path, monkeypatch)

    async def scenario():
        await plugin.panel_notifications()
        assert plugin._unbind_group(PLATFORM, GROUPS[2])
        await plugin.panel_notifications()
        assert member_counts(bot) == Counter({GROUPS[0]: 2, GROUPS[1]: 2, GROUPS[2]: 1})
        assert plugin._bind_group(PLATFORM, GROUPS[2])
        await plugin.panel_notifications()
        assert member_counts(bot) == Counter({GROUPS[0]: 3, GROUPS[1]: 3, GROUPS[2]: 2})

    asyncio.run(scenario())


def test_reminders_subscriptions_and_flushes_share_one_batch(tmp_path, monkeypatch):
    _, plugin, _, bot = setup(tmp_path, monkeypatch)
    for qq in ("1001", "1002"):
        plugin.store.update_user_settings(PLATFORM, qq, notify_groups=[
            {"platform_id": PLATFORM, "group_id": GROUPS[1]}
        ])

    async def flush(_now):
        await plugin._resolve_credential_routing([{
            **originless_row(), "owner_qq": "1001", "initiator_qq": "1001"
        }])
        await plugin._cached_group_members(PLATFORM, GROUPS[1])
        await plugin._cached_self_id(PLATFORM)

    monkeypatch.setattr(plugin, "_flush_pending_personal_failure_notices", flush)
    monkeypatch.setattr(plugin, "_flush_pending_supercore_failure_notices", flush)

    async def scenario():
        await plugin._run_reminders()
        assert member_counts(bot) == Counter({GROUPS[0]: 1, GROUPS[1]: 1})
        assert counts(bot)["get_login_info"] == 1
        assert plugin._onebot_batch_cache.get() is None
        await plugin._run_reminders()
        assert member_counts(bot) == Counter({GROUPS[0]: 2, GROUPS[1]: 2})
        assert counts(bot)["get_login_info"] == 2

    asyncio.run(scenario())


@pytest.mark.parametrize("roster", [[], [{"user_id": 1001}], None])
def test_reminder_preflight_does_not_trust_warm_panel_members(tmp_path, monkeypatch, roster):
    _, plugin, context, bot = setup(tmp_path, monkeypatch)

    async def scenario():
        await plugin.panel_notifications()
        bot.members = roster
        context.sent.clear()
        await plugin._run_reminders()
        assert not context.sent
        assert member_counts(bot) == Counter({GROUPS[0]: 2, GROUPS[1]: 1, GROUPS[2]: 1})
        assert counts(bot)["get_login_info"] == 1

    asyncio.run(scenario())


def test_next_reminder_filters_departed_members_even_with_warm_panel_cache(tmp_path, monkeypatch):
    module, plugin, context, bot = setup(tmp_path, monkeypatch)

    async def scenario():
        await plugin.panel_notifications()
        await plugin._run_reminders()
        assert any(isinstance(seg, module.Comp.At) and seg.qq == "1001"
                   for _, chain in context.sent for seg in chain.chain)
        bot.members = [{"user_id": 42}]
        context.sent.clear()
        await plugin._run_reminders()
        assert context.sent
        assert not any(isinstance(seg, module.Comp.At)
                       for _, chain in context.sent for seg in chain.chain)
        assert member_counts(bot)[GROUPS[0]] == 3

    asyncio.run(scenario())


def stub_successful_claims(plugin, monkeypatch):
    for team in plugin.store.state["teams"].values():
        team["server_team_id"] = team["registrant"]
    monkeypatch.setattr(plugin.activity, "claim_daily", AsyncMock(return_value=[{"status": "claimed"}]))
    monkeypatch.setattr(plugin.activity, "claim_team_rewards", AsyncMock(return_value=[{"status": "claimed"}]))
    monkeypatch.setattr(plugin, "_refresh_team", AsyncMock(side_effect=lambda team, members: (team, None)))
    monkeypatch.setattr(plugin, "_refresh_gifts", AsyncMock(side_effect=lambda team, **kwargs: team))
    monkeypatch.setattr(plugin, "_run_personal_claims", AsyncMock())


def test_daily_and_team_reward_refreshes_share_one_query_per_group(tmp_path, monkeypatch):
    module, plugin, _, bot = setup(tmp_path, monkeypatch)
    stub_successful_claims(plugin, monkeypatch)

    async def scenario():
        await plugin._run_claims()
        assert counts(bot)["get_group_member_list"] == 1
        assert plugin._refresh_team.await_count == 4
        monkeypatch.setattr(module.timeutil, "now", lambda: FIXED + timedelta(hours=7))
        await plugin._run_claims()
        assert counts(bot)["get_group_member_list"] == 2
        assert plugin._refresh_team.await_count == 8
        assert plugin._onebot_batch_cache.get() is None

    asyncio.run(scenario())


def test_monthly_summary_reuses_group_and_bot_checks(tmp_path, monkeypatch):
    _, plugin, context, bot = setup(tmp_path, monkeypatch)
    stub_successful_claims(plugin, monkeypatch)

    async def scenario():
        await plugin._run_monthly_summary()
        assert counts(bot)["get_group_member_list"] == 1
        assert counts(bot)["get_login_info"] == 1
        assert len(context.sent) == 2
        await plugin._run_monthly_summary()
        assert counts(bot)["get_group_member_list"] == 1
        assert len(context.sent) == 2

    asyncio.run(scenario())


def test_subscription_write_still_checks_fresh_members(tmp_path, monkeypatch):
    _, plugin, _, bot = setup(tmp_path, monkeypatch)

    async def scenario():
        await plugin.panel_notifications()
        bot.members = [{"user_id": 42}]
        denied = await plugin._group_membership_error(PLATFORM, GROUPS[0], "1001")
        assert denied is not None
        assert member_counts(bot)[GROUPS[0]] == 2

    asyncio.run(scenario())


def test_parallel_jobs_have_separate_batches(tmp_path, monkeypatch):
    _, plugin, _, bot = setup(tmp_path, monkeypatch)
    stub_successful_claims(plugin, monkeypatch)
    original = bot.call_action

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def call_action(action, **kwargs):
            if action == "get_group_member_list":
                calls.append(1)
                if len(calls) == 2:
                    started.set()
                await release.wait()
            return await original(action, **kwargs)

        monkeypatch.setattr(bot, "call_action", call_action)
        jobs = asyncio.gather(
            plugin._run_team_claims("09:50", "2026-11-02"),
            plugin._run_team_rewards("09:50", "2026-11-02"),
        )
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
        finally:
            release.set()
            await jobs
        assert counts(bot)["get_group_member_list"] == 2
        assert plugin._onebot_batch_cache.get() is None

    asyncio.run(scenario())


def test_batch_cleanup_on_exception_and_cancellation(tmp_path, monkeypatch):
    _, plugin, _, bot = setup(tmp_path, monkeypatch)
    original = bot.call_action
    monkeypatch.setattr(plugin, "_remind_team", AsyncMock(side_effect=RuntimeError("fake failure")))

    async def scenario():
        with pytest.raises(RuntimeError):
            await plugin._run_reminders()
        assert plugin._onebot_batch_cache.get() is None
        monkeypatch.setattr(plugin, "_remind_team", AsyncMock())
        await plugin._run_reminders()
        assert counts(bot)["get_group_member_list"] == 2
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def blocked(action, **kwargs):
            if action == "get_group_member_list":
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return await original(action, **kwargs)

        monkeypatch.setattr(bot, "call_action", blocked)
        job = asyncio.create_task(plugin._run_reminders())
        await started.wait()
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert cancelled.is_set()
        assert plugin._onebot_batch_cache.get() is None

    asyncio.run(scenario())
