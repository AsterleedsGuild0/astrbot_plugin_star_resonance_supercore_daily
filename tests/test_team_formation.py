"""Progressive assembly and manual formation must not create message outlets."""

import asyncio
from datetime import datetime, timedelta

import pytest

from core import formation
from test_plugin_smoke import FakeEvent, consume, panel_call
from test_server_team_flow import TZ, save
from test_team_recovery import (
    A, B, C, D, E, F, K, L, M, N, O, GROUP,
    by_uid, discover, env, explicit_team, mentions, restart_store,
)


def roster(env, people, *, confirm=0, team_id=8123, **overrides):
    env.world.teams = {team_id: list(people)}
    env.world.formation[team_id] = {
        "confirm": confirm, "current_mate": len(people), "limit_mate": 5, **overrides,
    }


def writes(env):
    return [(flow, owner) for flow, owner in env.world.calls
            if flow in {522114, 522115, 522113, 522116, 522117, 522118, 522119, 522120}]


def enable_success_notice(env, owner):
    env.plugin.store.update_user_settings(
        "aiocqhttp", owner, notify_kinds={"checkin_success": True},
    )


@pytest.mark.parametrize("count,confirm,expected", [
    (1, 0, "collecting"), (3, 0, "collecting"), (4, 1, "collecting"),
    (5, 0, "awaiting_confirmation"), (5, 1, "ready"),
    (5, None, "unknown"), (5, True, "unknown"), (5, "1", "unknown"),
])
def test_official_confirmation_and_capacity_are_required(count, confirm, expected):
    state = formation.snapshot({"confirm": confirm, "current_mate": count, "limit_mate": 5}, count, 5)
    assert state["formation_state"] == expected
    assert formation.ready({"server_team_id": "8123", **state}) == (expected == "ready")
    missing = formation.snapshot({"current_mate": 5, "limit_mate": 5}, 5, 5)
    assert missing["formation_state"] == "unknown"


@pytest.mark.parametrize("overrides", [
    {"current_mate": 4}, {"current_mate": "5"}, {"current_mate": True},
    {"limit_mate": 0}, {"limit_mate": 6}, {"limit_mate": "5"},
])
def test_inconsistent_metadata_is_unknown_and_never_enables_team_writes(env, overrides):
    save(env.plugin, K)
    roster(env, [K, L, M, N, O], confirm=1, **overrides)
    discover(env)
    team = env.plugin.store.teams()[0]
    assert team["formation_state"] == "unknown"
    asyncio.run(env.plugin._run_claims())
    asyncio.run(env.plugin._run_reminders())
    assert writes(env) == []
    assert env.context.sent == []


@pytest.mark.parametrize("delivery", ["personal", "team"])
def test_progressive_members_then_next_day_captain_confirmation_claims_silently(env, delivery):
    plugin = env.plugin
    save(plugin, A)
    enable_success_notice(env, A)
    roster(env, [A, B, C])
    if delivery == "team":
        explicit_team(env, [A, B, C])
    discover(env)
    first_id = plugin.store.teams()[0]["team_id"]
    assert plugin.store.teams()[0]["formation_state"] == "collecting"
    assert plugin.store.teams()[0]["formed_on"] == ""
    asyncio.run(plugin._run_claims())
    asyncio.run(plugin._run_reminders())
    assert writes(env) == []
    assert env.context.sent == []
    roster(env, [A, B, C, D])
    discover(env)
    assert set(by_uid(plugin.store.teams()[0])) == {A, B, C, D}
    assert (522121, A) not in env.world.calls
    roster(env, [A, B, C, D, E])
    discover(env)
    team = plugin.store.teams()[0]
    assert team["team_id"] == first_id
    assert team["formation_state"] == "awaiting_confirmation"
    asyncio.run(plugin._run_claims())
    asyncio.run(plugin._run_reminders())
    assert writes(env) == []
    assert env.context.sent == []
    env.moment[0] += timedelta(days=1)
    roster(env, [A, B, C, D, E], confirm=1)
    discover(env)
    team = plugin.store.teams()[0]
    assert team["formation_state"] == "ready"
    assert team["formed_on"] == "2026-11-09"
    assert team["formed_on_source"] == "observed"
    assert writes(env) == [(522114, A)]
    assert plugin.store.owner_claims_today()[A]["source"] == "formation"
    assert env.context.sent == []
    discover(env)
    restart_store(env)
    discover(env)
    assert writes(env) == [(522114, A)]
    assert env.context.sent == []
    if delivery == "team":
        assert plugin._reminder_queue(team) == {A, B, C}
        assert not {D, E} & plugin._reminder_queue(team)


@pytest.mark.parametrize("state", ["collecting", "awaiting_confirmation", "unknown"])
def test_unready_registered_team_suppresses_all_team_notifications_and_manual_done(env, state):
    plugin = env.plugin
    save(plugin, A)
    members = [A, B, C] if state == "collecting" else [A, B, C, D, E]
    roster(env, members, confirm=None if state == "unknown" else 0)
    team = explicit_team(env, members)
    plugin.store.update_team(team["team_id"], server_points=300, tier_congrats_sent=[])
    plugin.store.mark_auto_claimed(team["team_id"], {"gift": [A]}, "2026-11-08")
    asyncio.run(plugin._run_reminders())
    assert env.context.sent == []
    assert writes(env) == []
    with pytest.raises(env.module.TeamError, match="集结中|等待队长|待确认"):
        plugin.store.mark_done(team["team_id"], A, "self")
    current = plugin.store.get_team(team["team_id"])
    rows = env.module.reminder.member_rows(current, {}, today="2026-11-08")
    assert all(row["checkin_status"] == "unknown" and not row["done"] for row in rows)
    assert all(row["source_label"] == formation.label(current) for row in rows)


def test_roster_survives_unavailable_points_and_unknown_points_are_not_zero(env):
    plugin = env.plugin
    save(plugin, K)
    roster(env, [K, L, M, N, O], confirm=1)
    env.world.errors[(522121, K)] = OSError("synthetic points outage")
    discover(env)
    team = plugin.store.teams()[0]
    assert set(by_uid(team)) == {K, L, M, N, O}
    assert team["formation_state"] == "ready"
    assert team["server_points"] is None
    assert team["synced_at"] is None
    kind, data = panel_call(env.module, plugin, "panel_overview")
    assert kind == "json"
    assert data["teams"][0]["points_known"] is False
    assert data["teams"][0]["points"] is None
    kind, goal = panel_call(
        env.module, plugin, "panel_set_goal", args=(team["team_id"],),
        body={"goal_points": 50},
    )
    assert kind == "json" and goal["goal_reached"] is False
    plugin.store.map_member(team["team_id"], by_uid(team)[K]["member_id"], K, env.people)
    reply = consume(plugin.cmd_goal(FakeEvent(sender=K), goal=100))
    assert "积分待同步" in reply[0].payload[1]
    assert "当前 0" not in reply[0].payload[1]
    env.world.errors.clear()
    env.world.points[8123] = 12
    discover(env)
    assert plugin.store.teams()[0]["server_points"] == 12
    assert env.context.sent == []


def test_new_roster_is_saved_without_erasing_last_known_points_on_outage(env):
    plugin = env.plugin
    save(plugin, K)
    roster(env, [K, L, M, N, O], confirm=1)
    env.world.points[8123] = 12
    discover(env)
    before = plugin.store.teams()[0]
    roster(env, [K, L, M, N, F], confirm=1)
    env.world.errors[(522121, K)] = OSError("synthetic points outage")
    discover(env)
    after = plugin.store.teams()[0]
    assert set(by_uid(after)) == {K, L, M, N, F}
    assert after["server_points"] == 12
    assert after["synced_at"] == before["synced_at"]
    assert by_uid(after)[F].get("points") is None
    assert env.context.sent == []


@pytest.mark.parametrize("total", [0, 23])
def test_total_only_points_reach_panel_without_member_scores_or_notifications(
    env, monkeypatch, total,
):
    plugin = env.plugin
    save(plugin, K)
    enable_success_notice(env, K)
    roster(env, [K, L, M, N, O], confirm=1)
    original_query = plugin.activity._query
    totals = iter([total, total + 7])

    async def query(record, key, team_id=None):
        if key == "team_points":
            return {"ret": 0, "status": 0, "no_total": next(totals), "total": 999, "min": 0}
        return await original_query(record, key, team_id)

    monkeypatch.setattr(plugin.activity, "_query", query)
    discover(env)
    team = plugin.store.teams()[0]
    kind, overview = panel_call(env.module, plugin, "panel_overview")
    assert kind == "json"
    assert overview["teams"][0]["points_known"] is True
    assert overview["teams"][0]["points"] == total
    assert all(row["points"] is None for row in overview["teams"][0]["members"])
    kind, synced = panel_call(
        env.module, plugin, "panel_sync_points", args=(team["team_id"],), body={},
    )
    assert kind == "json" and synced["points"] == total + 7
    current = plugin.store.get_team(team["team_id"])
    assert all(member.get("points") is None for member in current["activity_members"].values())
    assert writes(env) == []
    assert env.context.sent == []


def test_last_trusted_roster_and_readiness_survive_a_team_info_network_failure(env):
    save(env.plugin, K)
    roster(env, [K, L, M, N, O], confirm=1)
    discover(env)
    before = env.plugin.store.teams()[0]
    env.world.errors[(522109, K)] = OSError("synthetic team info outage")
    env.moment[0] += timedelta(minutes=30)
    discover(env)
    assert env.plugin.store.teams()[0] == before
    assert env.context.sent == []


def test_ready_team_that_loses_a_member_is_rechecked_before_any_write(env):
    plugin = env.plugin
    save(plugin, K)
    roster(env, [K, L, M, N, O], confirm=1)
    discover(env)
    roster(env, [K, L, M, N], confirm=1)
    result = asyncio.run(plugin.activity.claim_one_owner(K))
    assert result["status"] == "team_not_ready"
    assert plugin.store.teams()[0]["formation_state"] == "collecting"
    assert writes(env) == []
    asyncio.run(plugin._run_claims())
    asyncio.run(plugin._run_reminders())
    assert env.context.sent == []


def test_member_id_reuse_does_not_inherit_another_accounts_claims_or_mapping(env):
    plugin = env.plugin
    save(plugin, A)
    roster(env, [A, B, C, D, E], confirm=1)
    old = explicit_team(env, [A, B, C, D, E])
    old_member = by_uid(old)[B]
    plugin.store.update_team(old["team_id"], gift_states={old_member["member_id"]: {
        "month": "2026-11", "checkin": "done", "checked_at": env.moment[0].isoformat(),
        "rewards": {"10": "claimed"},
    }})
    roster(env, [A, F, C, D, E], confirm=1)
    discover(env)
    current = plugin.store.get_team(old["team_id"])
    new_member = by_uid(current)[F]
    assert new_member["member_id"] == old_member["member_id"]
    assert new_member["reminder_qq"] == F
    assert F not in plugin._reminder_queue(current)
    assert current["gift_states"][new_member["member_id"]]["checkin"] == "unknown"
    assert current["gift_states"][new_member["member_id"]]["rewards"]["10"] == "unknown"
    assert env.context.sent == []


def test_personal_supercore_reward_is_still_claimed_while_team_awaits_confirmation(env):
    plugin = env.plugin
    save(plugin, K)
    roster(env, [K, L, M, N, O], confirm=0)
    discover(env)
    env.world.quotas[521975] = 1
    plugin.store.update_settings({"supercore_rewards_enabled": True})
    plugin.store.record_supercore_identity(
        "aiocqhttp", K, "supercore", flow_id=521976, flow_key="login_streak_7", at=env.moment[0],
    )
    plugin.store.set_supercore_reward_times("aiocqhttp", K, {
        "daily_login_reward": "09:51", "daily_task": "", "login_streak_reward": "",
        "daily_spend_reward": "", "spend_streak_reward": "",
    })
    asyncio.run(plugin._run_supercore_rewards())
    assert (521975, K) in env.world.calls
    assert writes(env) == []
    assert env.context.sent == []


def test_mixed_manual_tasks_skip_team_tasks_but_claim_independent_personal_reward(env):
    plugin = env.plugin
    save(plugin, K)
    roster(env, [K, L, M, N, O], confirm=0)
    discover(env)
    env.world.quotas[521975] = 1
    result = asyncio.run(plugin.activity.claim_one_owner(
        K, tasks=["daily_checkin", "daily_login_reward"],
    ))
    outcomes = {row["task"]: row["status"] for row in result["tasks"]}
    assert outcomes == {"daily_checkin": "team_not_ready", "daily_login_reward": "claimed"}
    assert writes(env) == []
    assert (521975, K) in env.world.calls
    assert env.context.sent == []


@pytest.mark.parametrize("gate", ["disabled", "before_slot", "unbound", "expired"])
def test_formation_catchup_respects_auto_claim_configuration_and_scope(env, gate):
    plugin = env.plugin
    save(plugin, K)
    roster(env, [K, L, M, N], confirm=0)
    discover(env)
    if gate == "disabled":
        plugin.store.update_settings({"daily_claim_enabled": False})
    elif gate == "before_slot":
        env.moment[0] = env.moment[0].replace(hour=9, minute=20)
    elif gate == "unbound":
        plugin.store.unbind_group("aiocqhttp", GROUP)
    else:
        env.moment[0] = datetime(2026, 12, 1, 10, tzinfo=TZ)
    roster(env, [K, L, M, N, O], confirm=1)
    discover(env)
    assert writes(env) == []
    assert env.context.sent == []


def test_formation_before_first_slot_keeps_existing_regular_success_notice(env):
    plugin = env.plugin
    env.moment[0] = env.moment[0].replace(hour=9, minute=0)
    save(plugin, K)
    enable_success_notice(env, K)
    roster(env, [K, L, M, N])
    discover(env)
    env.moment[0] = env.moment[0].replace(minute=20)
    roster(env, [K, L, M, N, O], confirm=1)
    discover(env)
    assert writes(env) == []
    env.moment[0] = env.moment[0].replace(minute=50)
    asyncio.run(plugin._run_claims())
    assert writes(env) == [(522114, K)]
    assert mentions(env) == [K]
    env.moment[0] += timedelta(minutes=20)
    discover(env)
    assert writes(env) == [(522114, K)]
    assert mentions(env) == [K]


def test_catchup_rewards_never_generate_delayed_personal_receipts(env):
    plugin = env.plugin
    save(plugin, K)
    enable_success_notice(env, K)
    plugin.store.update_settings({"auto_team_rewards": True})
    plugin.activity._sleep = lambda _: asyncio.sleep(0)
    env.world.quotas[522113] = 1
    env.world.quotas[522116] = 1
    env.world.points[8123] = 10
    roster(env, [K, L, M, N])
    discover(env)
    roster(env, [K, L, M, N, O], confirm=1)
    discover(env)
    assert (522114, K) in writes(env)
    assert (522113, K) in writes(env)
    assert (522116, K) in writes(env)
    assert env.context.sent == []
    asyncio.run(plugin._run_reminders())
    asyncio.run(plugin._notify_personal_rewards(K, K, "aiocqhttp", GROUP, "2026-11-08", env.moment[0]))
    assert env.context.sent == []
    env.moment[0] = env.moment[0].replace(hour=16, minute=50)
    asyncio.run(plugin._run_claims())
    asyncio.run(plugin._run_reminders())
    assert env.context.sent == []


def test_failed_catchup_retries_after_thirty_minutes_without_failure_notices(env):
    plugin = env.plugin
    save(plugin, K)
    roster(env, [K, L, M, N])
    discover(env)
    env.moment[0] = env.moment[0].replace(hour=10, minute=29)
    env.world.errors[(521971, K)] = OSError("synthetic quota outage")
    roster(env, [K, L, M, N, O], confirm=1)
    discover(env)
    first_count = env.world.calls.count((521971, K))
    assert first_count > 0
    asyncio.run(plugin._run_reminders())
    assert env.context.sent == []
    env.world.errors.clear()
    env.moment[0] += timedelta(minutes=1)
    discover(env)
    assert env.world.calls.count((521971, K)) == first_count
    env.moment[0] += timedelta(minutes=30)
    discover(env)
    assert writes(env) == [(522114, K)]
    assert env.context.sent == []


def test_concurrent_catchup_and_regular_claim_never_repeat_daily_write(env):
    plugin = env.plugin
    save(plugin, K)
    roster(env, [K, L, M, N])
    discover(env)
    roster(env, [K, L, M, N, O], confirm=1)

    async def run():
        await asyncio.gather(plugin._run_team_discovery(), plugin._run_claims())

    asyncio.run(run())
    assert writes(env) == [(522114, K)]
    assert env.context.sent == []


@pytest.mark.parametrize("boundary", ["midnight", "replacement", "reset"])
def test_inflight_catchup_never_writes_after_day_or_activity_boundary(env, boundary):
    plugin = env.plugin
    save(plugin, K)
    env.moment[0] = datetime(2026, 11, 30, 20, 5, tzinfo=TZ)
    roster(env, [K, L, M, N])
    discover(env)
    roster(env, [K, L, M, N, O], confirm=1)
    snapshot = asyncio.run(plugin.activity.discover_team(K))
    plugin.store.register_discovered_team(
        snapshot, platform_id="aiocqhttp", group_id=GROUP, registrant=K,
        group_members=env.people,
    )

    def cross():
        if boundary == "midnight":
            env.moment[0] = datetime(2026, 12, 1, 0, 0, tzinfo=TZ)
        elif boundary == "replacement":
            plugin.store.update_settings({"act_id": 32000})
        else:
            env.moment[0] = datetime(2026, 11, 30, 23, 59, tzinfo=TZ)

    env.world.on_response = cross
    asyncio.run(plugin._run_formation_catchups())
    assert writes(env) == []
    assert env.context.sent == []


@pytest.mark.parametrize("hour", [10, 23])
def test_invalid_credential_during_catchup_is_queued_without_immediate_at(env, hour):
    plugin = env.plugin
    env.moment[0] = env.moment[0].replace(hour=hour)
    save(plugin, K)
    roster(env, [K, L, M, N])
    discover(env)
    roster(env, [K, L, M, N, O], confirm=1)
    env.world.on_response = lambda: env.world.errors.update({(521971, K): {"ret": 7001}})
    discover(env)
    assert plugin.credentials.usable(K) is None
    assert writes(env) == []
    assert env.context.sent == []


def test_ready_refill_still_requires_captain_confirmation(env):
    plugin = env.plugin
    save(plugin, K)
    roster(env, [K, L, M, N, O], confirm=1)
    discover(env)
    roster(env, [K, L, M, N], confirm=1)
    discover(env)
    roster(env, [K, L, M, N, F], confirm=0)
    discover(env)
    assert plugin.store.teams()[0]["formation_state"] == "awaiting_confirmation"
    assert writes(env) == []
    roster(env, [K, L, M, N, F], confirm=1)
    discover(env)
    assert writes(env) == [(522114, K)]
    assert env.context.sent == []


def test_no_configured_claim_slots_does_not_trigger_catchup(env):
    plugin = env.plugin
    save(plugin, K)
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": []})
    roster(env, [K, L, M, N])
    discover(env)
    roster(env, [K, L, M, N, O], confirm=1)
    discover(env)
    assert writes(env) == []
    assert env.context.sent == []


def test_formation_exactly_at_first_regular_slot_keeps_original_success_notice(env):
    plugin = env.plugin
    env.moment[0] = env.moment[0].replace(hour=9, minute=20)
    save(plugin, K)
    enable_success_notice(env, K)
    roster(env, [K, L, M, N])
    discover(env)
    env.moment[0] = env.moment[0].replace(minute=50)
    roster(env, [K, L, M, N, O], confirm=1)
    discover(env)
    assert writes(env) == []
    asyncio.run(plugin._run_claims())
    assert writes(env) == [(522114, K)]
    assert mentions(env) == [K]
