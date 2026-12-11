import asyncio
import json
from datetime import datetime

import pytest

from test_server_team_flow import TZ
from test_team_recovery import (
    A, B, C, D, E, F, G, H, GROUP, OTHER_GROUP, by_uid, december, discover, restart_store,
)
from test_team_recovery import env as recovery_env  # noqa: F401

PLATFORM = "aiocqhttp"
THIRD_GROUP = "333333"
SERVER_ID = "8123"


def credential(
    env, owner, group=GROUP, *, team_id=8123, platform=PLATFORM,
    verified=True, pending=False, nickname="",
):
    account = {"T-APPID": "101813972", "T-ACCOUNT-TYPE": "qc"}
    if pending:
        account = {"T-APPID": "wx1234567890abcdef", "T-ACCOUNT-TYPE": "wx"}
    env.plugin.credentials.save(
        owner,
        {**account, "T-OPENID": "fictional-openid-" + owner, "T-ACCESS-TOKEN": "fictional-token-" + owner},
        verified=verified, pending_identity=pending, consent_at="2026-11-01T00:00:00+08:00",
        team_id=team_id, team_name="虚构观测小队", origin_platform_id=platform, origin_group_id=group,
        nickname=nickname,
    )


@pytest.fixture
def cross_group(recovery_env, monkeypatch):  # noqa: F811
    env = recovery_env
    env.plugin.store.bind_group(PLATFORM, OTHER_GROUP)
    for owner in (A, B, C):
        credential(env, owner, nickname="示例松林" if owner == A else "")
    credential(env, D, OTHER_GROUP, nickname="示例远帆")
    env.world.teams = {8123: [A, B, C, D]}
    env.groups[GROUP] = [{"user_id": qq} for qq in ("42", A, B, C)]
    env.groups[OTHER_GROUP] = [{"user_id": qq} for qq in ("42", D)]
    bot = env.context.get_platform_inst(PLATFORM).bot
    call_action = bot.call_action

    async def lookup(action, **kwargs):
        value = await call_action(action, **kwargs)
        if action == "get_group_member_list":
            return env.groups.get(str(kwargs["group_id"]))
        return value

    monkeypatch.setattr(bot, "call_action", lookup)
    return env


async def panel(env, route, *, username="admin", body=None, method="POST"):
    env.module.request.username = username
    env.module.request.query = {}
    env.module.request.body = body
    handler, methods = env.context.routes[f"/{env.module.PLUGIN_NAME}/panel/{route}"]
    assert methods == [method]
    return await handler()


def overview(env):
    kind, data = asyncio.run(panel(env, "overview", method="GET"))
    assert kind == "json"
    return data


def register(env, *, server_id=SERVER_ID, platform=PLATFORM, group=OTHER_GROUP, username="admin"):
    return asyncio.run(panel(env, "teams/register", username=username, body={
        "server_team_id": server_id, "platform_id": platform, "group_id": group, "owner_qq": G,
    }))


def assert_rejected(env, result, status):
    assert (result[0], result[2]) == ("error", status)
    assert env.plugin.store.teams() == []
    assert env.context.sent == []


def test_registers_an_existing_cross_group_team_and_keeps_personal_routes(cross_group):
    env = cross_group
    store = env.plugin.store
    credential(env, E, pending=True)
    credential(env, F)
    env.plugin.credentials.mark_invalid(F)
    credential(env, G, verified=False)
    credential(env, H, "987654")
    store.update_user_settings(PLATFORM, A, notify_kinds={"checkin_success": True}, reminder_windows=["18:00-24:00"])
    prefs = store.user_settings(PLATFORM, A)

    assert overview(env)["unregistered_teams"] == [{
        "server_team_id": SERVER_ID, "name": "虚构观测小队", "credential_count": 4,
        "platform_ids": [PLATFORM], "member_labels": ["示例松林", "示例远帆"],
    }]
    env.world.calls.clear()
    kind, data = register(env)
    assert kind == "json" and data["registered"] is True
    assert env.world.calls == [(522109, A), (522121, A)]
    assert env.context.sent == []
    team = store.get_team(data["team_id"])
    assert (team["server_team_id"], team["platform_id"], team["group_id"]) == (SERVER_ID, PLATFORM, OTHER_GROUP)
    assert team["registrant"] == A
    assert {uid: mate["reminder_qq"] for uid, mate in by_uid(team).items()} == {uid: uid for uid in (A, B, C, D)}
    assert {mate["notification_mode"] for mate in by_uid(team).values()} == {"personal"}
    assert not team["notifications_enabled"] and env.plugin._reminder_queue(team) == set()
    assert store.user_settings(PLATFORM, A) == prefs
    data = overview(env)
    assert data["unregistered_teams"] == []
    personal = {
        item["owner_qq"]: binding["group_id"]
        for binding in data["bindings"] for item in binding["personal_members"]
        if item["claim_mode"] == "personal" and item["owner_qq"] in {A, B, C, D}
    }
    assert personal == {A: GROUP, B: GROUP, C: GROUP, D: OTHER_GROUP}

    store.unbind_group(PLATFORM, OTHER_GROUP)
    assert overview(env)["unregistered_teams"] == []
    result = register(env, group=GROUP)
    assert (result[0], result[2]) == ("error", 409)
    assert store.get_team(team["team_id"])["group_id"] == OTHER_GROUP


@pytest.mark.parametrize("explicit", [False, True])
def test_same_period_legacy_state_allows_team_registration(cross_group, explicit):
    env = cross_group
    legacy = env.plugin.store.snapshot()
    assert legacy["activity_key"]
    legacy.pop("suppressed_teams")
    env.plugin.store.state_path.write_text(json.dumps(legacy), encoding="utf-8")
    restart_store(env)
    if explicit:
        assert register(env)[0] == "json"
    else:
        for owner in (A, B, C, D):
            credential(env, owner)
        discover(env)
    assert [(team["server_team_id"], team["group_id"]) for team in env.plugin.store.teams()] == [
        (SERVER_ID, OTHER_GROUP if explicit else GROUP),
    ]
    assert env.context.sent == []


@pytest.mark.parametrize("case", ["anonymous", "unbound", "other_bot", "bot_absent", "no_local_identity", "inactive"])
def test_rejects_registration_outside_authorized_current_scope(cross_group, case):
    env = cross_group
    store = env.plugin.store
    kwargs = {}
    expected = {"anonymous": 401, "unbound": 400, "other_bot": 409, "bot_absent": 400,
                "no_local_identity": 409, "inactive": 409}[case]
    if case == "anonymous":
        kwargs["username"] = ""
    elif case == "unbound":
        store.unbind_group(PLATFORM, OTHER_GROUP)
    elif case == "other_bot":
        store.bind_group("other-onebot", OTHER_GROUP)
        kwargs["platform"] = "other-onebot"
    elif case == "bot_absent":
        env.module.request.query = {}
        assert asyncio.run(env.plugin._panel_group_members(PLATFORM, OTHER_GROUP)) == env.groups[OTHER_GROUP]
        env.groups[OTHER_GROUP] = [{"user_id": D}]
    elif case == "no_local_identity":
        env.groups[GROUP] = [{"user_id": "42"}]
        env.groups[OTHER_GROUP] = [{"user_id": "42"}]
    else:
        env.moment[0] = datetime(2026, 11, 1, tzinfo=TZ)
        store.update_settings({"activity_start": "2026-11-02 00:00"})
    assert_rejected(env, register(env, **kwargs), expected)
    assert all(flow in {522109, 522121} for flow, _ in env.world.calls)
    if case in {"anonymous", "unbound", "other_bot", "inactive"}:
        assert not env.world.calls


def test_unavailable_unrelated_group_does_not_veto_verified_target(cross_group):
    env = cross_group
    env.plugin.store.bind_group(PLATFORM, THIRD_GROUP)
    kind, data = register(env)
    assert kind == "json"
    assert set(by_uid(env.plugin.store.get_team(data["team_id"]))) == {A, B, C, D}


@pytest.mark.parametrize("other_id", [8124, None])
def test_stale_cached_team_does_not_register_a_different_roster(cross_group, other_id):
    env = cross_group
    env.world.teams = {other_id: [A, B, C, D]} if other_id else {}
    assert_rejected(env, register(env), 409)
    assert env.world.calls == [(522109, A)]
    assert env.plugin.credentials.usable(A)["team_id"] == other_id


def test_rejected_official_credential_is_invalidated_without_a_notice(cross_group):
    env = cross_group
    env.world.errors[(522109, A)] = {"ret": 7001}
    assert_rejected(env, register(env), 409)
    assert env.world.calls == [(522109, A)]
    assert env.plugin.credentials.get(A)["invalid"] is True


@pytest.mark.parametrize("change", ["credential", "source_unbound", "target_unbound", "activity"])
def test_registration_does_not_commit_after_scope_changes_during_lookup(cross_group, change):
    env = cross_group

    def race():
        if change == "credential":
            credential(env, A, OTHER_GROUP)
        elif change == "source_unbound":
            env.plugin.store.unbind_group(PLATFORM, GROUP)
        elif change == "target_unbound":
            env.plugin.store.unbind_group(PLATFORM, OTHER_GROUP)
        else:
            december(env)

    env.world.on_response = race
    assert_rejected(env, register(env), 400 if change == "target_unbound" else 409)


def test_competing_registration_and_move_cannot_be_overwritten(cross_group, monkeypatch):
    env = cross_group
    store = env.plugin.store
    store.bind_group(PLATFORM, THIRD_GROUP)
    commit = store.register_discovered_team

    def race(snapshot, **kwargs):
        assert kwargs["group_id"] == OTHER_GROUP
        winner = commit(snapshot, platform_id=PLATFORM, group_id=GROUP, registrant=B, group_members=env.groups[GROUP])
        assert store.move_team_group(winner["team_id"], platform_id=PLATFORM, from_group_id=GROUP, group_id=THIRD_GROUP)
        return commit(snapshot, **kwargs)

    monkeypatch.setattr(store, "register_discovered_team", race)
    result = register(env)
    assert (result[0], result[2]) == ("error", 409)
    [team] = store.teams()
    assert (team["registrant"], team["group_id"]) == (B, THIRD_GROUP)
    assert env.context.sent == []


def test_manual_registration_overrides_suppression_and_inherits_group_next_period(cross_group):
    env = cross_group
    store = env.plugin.store
    kind, original = register(env, group=GROUP)
    assert kind == "json" and store.delete_team(original["team_id"])
    store.unbind_group(PLATFORM, OTHER_GROUP)
    discover(env)
    assert store.teams() == []
    store.bind_group(PLATFORM, OTHER_GROUP)
    kind, restored = register(env)
    assert kind == "json" and restored["team_id"] != original["team_id"]
    assert store.get_team(restored["team_id"])["group_id"] == OTHER_GROUP

    december(env)
    env.world.teams = {8124: [A, B, C, D]}
    discover(env)
    [team] = store.teams()
    assert (team["server_team_id"], team["group_id"]) == ("8124", OTHER_GROUP)
    assert {mate["notification_mode"] for mate in by_uid(team).values()} == {"personal"}
    assert env.context.sent == []
