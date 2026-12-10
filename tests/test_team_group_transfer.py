import asyncio
from datetime import timedelta

import pytest

from test_server_team_flow import save
from test_team_recovery import A, B, C, GROUP, OTHER_GROUP, december, discover, explicit_team, restart_store, set_origin
from test_team_recovery import env as recovery_env

PLATFORM = "aiocqhttp"
OLD_UMO = f"{PLATFORM}:GroupMessage:{GROUP}"
NEW_UMO = f"{PLATFORM}:GroupMessage:{OTHER_GROUP}"


@pytest.fixture
def registered(recovery_env, monkeypatch):
    env = recovery_env
    plugin = env.plugin
    save(plugin, A)
    save(plugin, B)
    set_origin(plugin, A, GROUP)
    team = explicit_team(env, [A, B, C])
    env.groups[OTHER_GROUP] = [{"user_id": 42}]
    bot = env.context.get_platform_inst(PLATFORM).bot
    call_action = bot.call_action

    async def lookup(action, **kwargs):
        result = await call_action(action, **kwargs)
        if action == "get_group_member_list":
            return env.groups.get(str(kwargs["group_id"]))
        return result

    monkeypatch.setattr(bot, "call_action", lookup)
    return env, team["team_id"], bot


async def transfer(env, team_id, *, body=None, username="admin"):
    env.module.request.username = username
    env.module.request.query = {}
    env.module.request.body = {"from_group_id": GROUP, "group_id": OTHER_GROUP} if body is None else body
    handler, methods = env.context.routes[f"/{env.module.PLUGIN_NAME}/panel/teams/<team_id>/group"]
    assert methods == ["POST"]
    return await handler(team_id)


def test_transfer_preserves_history_preferences_and_default_route_after_reload(registered):
    env, team_id, bot = registered
    plugin = env.plugin
    store = plugin.store
    store.bind_group(PLATFORM, OTHER_GROUP)
    store.set_goal(team_id, 50)
    store.leave_team(team_id, C)
    store.update_user_settings(PLATFORM, A, reminder_windows=["08:00-12:00"], notify_card=True)
    store.update_user_settings(PLATFORM, B, notify_groups=[{"platform_id": PLATFORM, "group_id": GROUP}])
    today = env.moment[0].date().isoformat()
    yesterday = (env.moment[0].date() - timedelta(days=1)).isoformat()
    store.mark_reward_notices_sent(team_id, {"10": [A]}, today)
    store.mark_reminder_sent(team_id, yesterday)
    store.mark_done(team_id, B, source="admin")
    before = store.get_team(team_id)
    history = {day: store.day_record(team_id, day) for day in (today, yesterday)}
    prefs = {qq: store.user_settings(PLATFORM, qq) for qq in (A, B)}
    credential = plugin.credentials.get(A)
    assert credential["origin_group_id"] == GROUP
    bot.calls.clear()

    # Bot membership alone suffices, even with no mapped QQ in the destination.
    assert asyncio.run(transfer(env, team_id)) == ("json", {"moved": True})
    assert sorted(bot.calls) == [("get_group_member_list", {"group_id": int(OTHER_GROUP)}), ("get_login_info", {})]
    assert env.context.sent == []

    restart_store(env)
    store = plugin.store
    moved = {**before, "group_id": OTHER_GROUP, "umo": NEW_UMO}
    assert store.teams(OLD_UMO) == []
    assert store.teams(NEW_UMO) == [moved]
    assert {day: store.day_record(team_id, day) for day in history} == history
    assert {qq: store.user_settings(PLATFORM, qq) for qq in prefs} == prefs
    assert plugin.credentials.get(A) == credential
    assert store.member_links()[A]["group_id"] == OTHER_GROUP

    # On the next scheduled tick, A's default follows the registration while B's explicit route stays put.
    env.moment[0] += timedelta(days=1)
    env.groups[OTHER_GROUP].append({"user_id": A})
    asyncio.run(plugin._run_reminders())
    mentions_by_umo = {
        umo: [part.qq for part in message.chain if isinstance(part, env.module.Comp.At)]
        for umo, message in env.context.sent
    }
    assert mentions_by_umo == {NEW_UMO: [A], OLD_UMO: [B]}

    december(env)
    env.world.teams = {8124: [A, B, C]}
    discover(env)
    recovered, = store.teams()
    assert (recovered["server_team_id"], recovered["umo"]) == ("8124", NEW_UMO)
    assert plugin.credentials.get(A)["origin_group_id"] == GROUP


def test_transfer_rescues_team_from_unbound_source(registered):
    env, team_id, _ = registered
    store = env.plugin.store
    store.bind_group(PLATFORM, OTHER_GROUP)
    assert store.unbind_group(PLATFORM, GROUP)

    assert asyncio.run(transfer(env, team_id)) == ("json", {"moved": True})
    assert store.get_team(team_id)["umo"] == NEW_UMO
    assert not store.is_bound(PLATFORM, GROUP)


@pytest.mark.parametrize(
    ("username", "unknown_team", "body", "status"),
    [
        (None, False, None, 401),
        ("admin", True, None, 404),
        ("admin", False, [], 400),
        ("admin", False, {"group_id": OTHER_GROUP}, 400),
        ("admin", False, {"from_group_id": GROUP, "group_id": int(OTHER_GROUP)}, 400),
        ("admin", False, {"from_group_id": GROUP, "group_id": "1" * 20}, 400),
        ("admin", False, {"from_group_id": GROUP, "group_id": "１２３"}, 400),
        ("admin", False, {"from_group_id": "123457", "group_id": OTHER_GROUP}, 409),
        ("admin", False, {"from_group_id": GROUP, "group_id": GROUP}, 400),
    ],
)
def test_transfer_rejects_invalid_requests_before_looking_up_bot(registered, username, unknown_team, body, status):
    env, team_id, bot = registered
    env.plugin.store.bind_group(PLATFORM, OTHER_GROUP)
    bot.calls.clear()

    result = asyncio.run(transfer(env, "missing" if unknown_team else team_id, body=body, username=username))
    assert (result[0], result[2]) == ("error", status)
    assert env.plugin.store.get_team(team_id)["umo"] == OLD_UMO
    assert bot.calls == []


@pytest.mark.parametrize("bound_elsewhere", [False, True])
def test_transfer_requires_binding_on_same_bot(registered, bound_elsewhere):
    env, team_id, bot = registered
    if bound_elsewhere:
        env.plugin.store.bind_group("other-onebot", OTHER_GROUP)
    bot.calls.clear()

    result = asyncio.run(transfer(env, team_id))
    assert (result[0], result[2]) == ("error", 400)
    assert env.plugin.store.get_team(team_id)["umo"] == OLD_UMO
    assert bot.calls == []


@pytest.mark.parametrize("failure", ["bot_absent", "member_list", "login_info"])
def test_transfer_rechecks_bot_membership_and_fails_closed(registered, monkeypatch, failure):
    env, team_id, bot = registered
    env.plugin.store.bind_group(PLATFORM, OTHER_GROUP)
    lookup = bot.call_action

    async def fail_lookup(action, **kwargs):
        result = await lookup(action, **kwargs)
        if action == "get_login_info" and failure == "login_info":
            raise RuntimeError("synthetic login lookup failure")
        if action == "get_group_member_list" and failure == "member_list":
            raise RuntimeError("synthetic member lookup failure")
        return result

    async def check():
        env.module.request.query = {}
        assert await env.plugin._panel_group_members(PLATFORM, OTHER_GROUP) == [{"user_id": 42}]
        env.groups[OTHER_GROUP] = [{"user_id": A}]
        monkeypatch.setattr(bot, "call_action", fail_lookup)
        return await transfer(env, team_id)

    result = asyncio.run(check())
    assert (result[0], result[2]) == ("error", 400 if failure == "bot_absent" else 502)
    assert env.plugin.store.get_team(team_id)["umo"] == OLD_UMO


@pytest.mark.parametrize("change", ["move", "unbind", "delete"])
def test_transfer_checks_current_team_and_binding_after_lookup(registered, monkeypatch, change):
    env, team_id, bot = registered
    store = env.plugin.store
    store.bind_group(PLATFORM, OTHER_GROUP)
    lookup = bot.call_action
    third_group = "333333"

    async def concurrent_change(action, **kwargs):
        result = await lookup(action, **kwargs)
        if action == "get_group_member_list":
            if change == "move":
                store.bind_group(PLATFORM, third_group)
                store.move_team_group(team_id, platform_id=PLATFORM, from_group_id=GROUP, group_id=third_group)
            elif change == "unbind":
                store.unbind_group(PLATFORM, OTHER_GROUP)
            else:
                store.delete_team(team_id)
        return result

    monkeypatch.setattr(bot, "call_action", concurrent_change)
    result = asyncio.run(transfer(env, team_id))
    assert (result[0], result[2]) == ("error", {"move": 409, "unbind": 400, "delete": 404}[change])
    remaining = store.get_team(team_id)
    assert (remaining and remaining["group_id"]) == {"move": third_group, "unbind": GROUP, "delete": None}[change]


@pytest.mark.parametrize("stage", ["refresh", "registered_card", "tier_card", "subscription_card"])
def test_transfer_drops_in_flight_reminders_calculated_for_previous_group(registered, monkeypatch, stage):
    env, team_id, _ = registered
    plugin = env.plugin
    store = plugin.store
    team = store.get_team(team_id)
    store.bind_group(PLATFORM, OTHER_GROUP)
    env.groups[OTHER_GROUP].append({"user_id": B})
    subscription = stage == "subscription_card"
    if subscription:
        store.update_user_settings(PLATFORM, B, notify_groups=[{"platform_id": PLATFORM, "group_id": OTHER_GROUP}], notify_card=True)
    if stage == "tier_card":
        env.world.points[8123] = 10
    render_count = 0

    async def render(_card):
        nonlocal render_count
        render_count += 1
        if render_count == (2 if subscription else 1) and stage != "refresh":
            assert await transfer(env, team_id) == ("json", {"moved": True})
        return "https://example.invalid/card.png"

    monkeypatch.setattr(plugin, "_render_card", render)
    if stage == "refresh":
        refresh = plugin._refresh_team

        async def refresh_after_move(*args, **kwargs):
            refreshed, error = await refresh(*args, **kwargs)
            assert await transfer(env, team_id) == ("json", {"moved": True})
            return store.get_team(refreshed["team_id"]), error

        monkeypatch.setattr(plugin, "_refresh_team", refresh_after_move)

    asyncio.run(plugin._remind_team(team, env.groups[GROUP], "42", env.moment[0], plugin._activity_settings()))

    assert store.get_team(team_id)["umo"] == NEW_UMO
    assert render_count == (0 if stage == "refresh" else 2 if subscription else 1)
    assert [umo for umo, _ in env.context.sent] == ([OLD_UMO] if subscription else [])
    assert not store.get_team(team_id)["tier_congrats_sent"]
    assert store.day_record(team_id).get("reminder_sent", False) is subscription
