"""Review regressions: cached point positions and detached-roster notifications."""

import asyncio

import pytest

from test_activity import CAPTAIN, OWNER, SPARE, harness, info, mates, points
from test_team_recovery import A, B, C, D, E, F, G, H, I, J, by_uid, discover, env, explicit_team
from test_server_team_flow import save


@pytest.mark.parametrize("change", ["order", "member"])
def test_discovery_points_cache_cannot_reassign_another_members_score(harness, change):
    async def scenario():
        harness.save(OWNER)
        harness.save(CAPTAIN)
        changed = mates(CAPTAIN)
        if change == "order":
            changed.reverse()
            new_points = "3,5,8,2"
        else:
            changed[0]["uid"] = SPARE
            new_points = "7,8,5,3"
        expected = {str(mate["uid"]): int(value) for mate, value in zip(changed, new_points.split(","))}
        cache = {}
        harness.client.responses.extend([info(), points()])
        await harness.service.discover_team(OWNER, points_cache=cache)
        harness.client.responses.extend([info(CAPTAIN, members=changed), points(new_points)])
        snapshot = await harness.service.discover_team(CAPTAIN, points_cache=cache)
        actual = {mate["uid"]: mate["points"] for mate in snapshot["activity_members"].values()}
        assert actual == expected
        harness.client.responses.append(info(CAPTAIN, members=changed))
        again = await harness.service.discover_team(CAPTAIN, points_cache=cache)
        assert {mate["uid"]: mate["points"] for mate in again["activity_members"].values()} == expected
        assert len(harness.client.calls) == 5

    asyncio.run(scenario())


@pytest.mark.parametrize("destination", ["no_team", "other_team"])
def test_detaching_last_credential_owner_suspends_unverified_old_team_reminders(env, destination):
    plugin = env.plugin
    save(plugin, A)
    old = explicit_team(env, [A, B, C, D, E])
    assert old["formation_state"] == "ready"
    env.world.teams = {} if destination == "no_team" else {8124: [A, F, G, H, I]}
    discover(env)
    remaining = plugin.store.get_team(old["team_id"])
    assert set(by_uid(remaining)) == {B, C, D, E}
    assert remaining["formation_state"] == "unknown"
    assert remaining["confirmed"] is False
    assert remaining["current_mate"] == 4
    assert plugin.store.day_record(old["team_id"])["all_done_sent"] is False
    asyncio.run(plugin._remind_team(
        remaining, env.people, "42", env.moment[0], plugin.store.settings_snapshot(),
    ))
    assert env.context.sent == []
    # A fresh authoritative roster, not a guessed refill, restores the old team.
    save(plugin, B)
    env.world.teams[8123] = [B, C, D, E, J]
    restored = asyncio.run(plugin.activity.refresh(old["team_id"], env.people, owner_qq=B))
    assert restored["formation_state"] == "ready"
    assert set(by_uid(restored)) == {B, C, D, E, J}
    assert plugin._reminder_queue(restored) == {B, C, D, E}
    assert env.context.sent == []


@pytest.mark.parametrize("formation_state", ["ready", "collecting"])
def test_discovery_preserves_verified_role_for_upstream_unbound_snapshot(harness, formation_state):
    async def scenario():
        harness.save(OWNER)
        record = harness.credentials.usable(OWNER)
        harness.credentials.save(
            OWNER, record["headers"], verified=True, consent_at=record["consent_at"],
            team_id=record["team_id"], role=record["role"], role_app_id_verified=True,
        )
        members = mates()
        next(member for member in members if member["uid"] == OWNER).update(
            roleId="", roleName="", partitionName="", partitionId=0, areaId=0, platId=0,
        )
        payload = info(members=members, encoded=False)
        if formation_state == "collecting":
            payload["data"]["data"].update(confirm=0, limit_mate=5)
        harness.client.responses.append(payload)
        if formation_state == "ready":
            harness.client.responses.append(points())
        snapshot = await harness.service.discover_team(OWNER)
        current = harness.credentials.usable(OWNER)
        assert snapshot["formation_state"] == formation_state
        assert current["role"] == record["role"]
        assert current["role_app_id_verified"] is True

    asyncio.run(scenario())
