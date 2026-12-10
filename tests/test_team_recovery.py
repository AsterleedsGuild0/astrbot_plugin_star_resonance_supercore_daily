"""Cross-period official-team discovery must not grant notification permissions."""

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from conftest import TEST_FLOW_MAP, ready_team
from test_plugin_smoke import FakeEvent, consume, panel_call
from test_server_team_flow import ActivityHTTP, Response, TZ, save, setup

A, B, C, D, E, F, G, H, I, J, K, L, M, N, O = (
    str(990000001 + index) for index in range(15)
)
ALIAS = "990000090"
GROUP = "123456"
OTHER_GROUP = "222222"


class TeamWorld(ActivityHTTP):
    def __init__(self):
        super().__init__()
        self.teams = {}
        self.points = {}
        self.errors = {}
        self.on_response = None
        self.actual_owners = {}
        self.formation = {}
        self.quotas = {}

    def post(self, url, **kwargs):
        if url.endswith("/GetRecentRoleList"):
            return super().post(url, **kwargs)
        flow = int(kwargs["json"]["flow_id"])
        owner = kwargs["headers"]["T-OPENID"].removeprefix("fictional-openid-")
        actual_owner = self.actual_owners.get(owner, owner)
        if flow not in {522109, 522121, 521971, 522114}:
            return super().post(url, **kwargs)
        self.calls.append((flow, owner))
        error = self.errors.get((flow, owner))
        if isinstance(error, Exception):
            raise error
        if error is not None:
            return Response(error)
        found = next(((team_id, uids) for team_id, uids in self.teams.items()
                      if actual_owner in uids), None)
        if flow == 522109:
            if found is None:
                business = {"ret": 0, "status": 0, "data": {"exist": 0}}
            else:
                team_id, uids = found
                mates = []
                for index, uid in enumerate(uids):
                    mates.append({
                        "Member_id": index + 1,
                        "uid": uid, "name": "虚构队员", "avatar": "",
                        "leader": int(index == 0), "self": int(uid == actual_owner),
                        "created_at": "2026-11-01T08:00:00+08:00",
                        "partitionName": "RmljdGlvbmFsQXJlYQ==", "partitionId": 1001,
                        "roleName": "RmljdGlvbmFsUm9sZQ==", "roleId": "317823",
                        "gameOpenid": "fictional-game-openid-" + uid,
                        "gameGopenid": "1112123139", "areaId": 1001,
                        "platId": 1, "device": "android", "flag": 0,
                    })
                business = {"ret": 0, "status": 0, "data": ready_team({"exist": 1, "team_id": team_id, "team_name": "虚构小队", "team_mates": mates})}
                business["data"].update(self.formation.get(team_id, {}))
        elif flow == 522121:
            team_id, uids = found
            points = self.points.get(team_id, 0)
            business = {"ret": 0, "status": 0, "errCode": 0,
                        "points": ",".join([str(points)] + ["0"] * (len(uids) - 1)),
                        "totalPoint": points}
        elif flow == 521971:
            business = {"ret": 0, "holdList": {
                str(value): {"remain": 0, "giftQualified": 1}
                for value in TEST_FLOW_MAP.values()
            }}
            business["holdList"]["522114"]["remain"] = int(owner not in self.daily_done)
            for reward_flow, remaining in self.quotas.items():
                business["holdList"][str(reward_flow)] = {
                    "remain": 0 if reward_flow in self.reward_written else remaining,
                    "giftQualified": 1,
                }
        else:
            self.daily_done.add(owner)
            business = {"ret": 0}
        if self.on_response is not None:
            callback, self.on_response = self.on_response, None
            callback()
        return Response({"ret": 0, "data": json.dumps(business)})


@pytest.fixture
def env(tmp_path, monkeypatch):
    module, plugin, context, _, now = setup(tmp_path, monkeypatch)
    moment = [now]
    monkeypatch.setattr(module.timeutil, "now", lambda: moment[0])
    plugin.store._clock = lambda: moment[0]
    plugin.activity.clock = lambda: moment[0]
    world = TeamWorld()
    plugin.activity.client = world
    plugin.store.update_settings({"auto_team_rewards": False, "supercore_rewards_enabled": False})
    people = [{"user_id": qq, "card": "虚构群成员"} for qq in ["42", A, B, C, D, E, F,
                                                                   G, H, I, J, K, L, M, N, O, ALIAS]]
    groups = {GROUP: people, OTHER_GROUP: list(people)}

    async def members(platform_id, group_id):
        return groups.get(group_id)

    async def render(card):
        return "https://example.invalid/card.png"

    monkeypatch.setattr(plugin, "_cached_group_members", members)
    monkeypatch.setattr(plugin, "_render_card", render)
    context.get_platform_inst("aiocqhttp").bot.members = people
    return SimpleNamespace(module=module, plugin=plugin, context=context,
                           world=world, moment=moment, groups=groups, people=people)


def discover(env):
    asyncio.run(env.plugin._run_team_discovery())


def explicit_team(env, uids, *, team_id=8123, registrant=None, group=GROUP):
    env.world.teams[team_id] = list(uids)
    registrant = registrant or uids[0]
    return asyncio.run(env.plugin.activity.create_team(
        umo=f"aiocqhttp:GroupMessage:{group}", platform_id="aiocqhttp", group_id=group,
        registrant=registrant, group_members=env.groups[group],
    ))


def december(env):
    env.moment[0] = datetime(2026, 12, 1, 10, tzinfo=TZ)
    env.plugin.store.update_settings({
        "activity_url": "https://act.supercore.qq.com/supercore/act/fictional-next/index.html",
        "act_id": 32000, "activity_start": "2026-12-01 00:00",
        "activity_end": "2026-12-31 23:59", "activity_flow_map": dict(TEST_FLOW_MAP),
    })


def restart_store(env):
    plugin = env.plugin
    plugin.store = type(plugin.store)(plugin.store.data_dir, clock=lambda: env.moment[0])
    plugin.activity.store = plugin.store
    plugin.credentials._on_verified_save = plugin.store.clear_invalid_owner


def by_uid(team):
    return {mate["uid"]: mate for mate in team["activity_members"].values()}


def mentions(env):
    return [part.qq for _, message in env.context.sent for part in message.chain
            if isinstance(part, env.module.Comp.At)]


def text(env):
    return "\n".join(getattr(part, "text", "") for _, message in env.context.sent
                     for part in message.chain)


@pytest.mark.parametrize("cleanup", ["month_end", "restart"])
def test_abcdf_and_late_e_team_restore_only_original_notification_relationships(env, cleanup):
    plugin = env.plugin
    for owner in (B, C, D, E):
        save(plugin, owner)
    old = explicit_team(env, [A, B, C, D, E], registrant=B)
    plugin.store.unmap_member(old["team_id"], by_uid(old)[A]["member_id"])
    plugin.store.map_member(old["team_id"], by_uid(old)[D]["member_id"], ALIAS, env.people)
    plugin.store.leave_team(old["team_id"], C)
    plugin.store.update_user_settings("aiocqhttp", C, notify_groups=[], reminder_windows=["18:00-24:00"])
    plugin.store.update_user_settings("aiocqhttp", ALIAS, workday_dnd=True)
    prefs = plugin.store.user_settings("aiocqhttp", C)
    plugin.store.finish_owner_claim(B, "09:50", "claimed")
    if cleanup == "month_end":
        env.moment[0] = datetime(2026, 11, 30, 23, 59, tzinfo=TZ)
        asyncio.run(plugin._run_month_end_reset())
    else:
        env.moment[0] = datetime(2026, 12, 1, 9, tzinfo=TZ)
        restart_store(env)
    december(env)
    env.world.teams = {8124: [A, B, C, D, F]}
    discover(env)
    first = plugin.store.teams()[0]
    mates = by_uid(first)
    assert first["server_team_id"] == "8124"
    assert mates[A]["reminder_qq"] is None
    assert mates[B]["reminder_qq"] == B
    assert mates[C]["reminder_qq"] == C
    assert mates[D]["reminder_qq"] == ALIAS
    assert mates[F]["notification_mode"] == "personal"
    assert plugin._reminder_queue(first) == {B, ALIAS}
    assert plugin.store.user_settings("aiocqhttp", C) == prefs
    assert plugin.store.user_settings("aiocqhttp", ALIAS)["workday_dnd"] is True
    assert plugin.store.owner_claim(B, "09:50", day="2026-11-08") is None
    assert plugin.credentials.usable(E)["team_id"] is None
    assert plugin.credentials.usable(B)["team_id"] == 8124
    assert env.context.sent == []
    asyncio.run(plugin._run_reminders())
    assert B in mentions(env)
    assert not {A, C, F, E} & set(mentions(env))
    env.context.sent.clear()
    env.moment[0] += timedelta(days=1)
    env.world.teams[8125] = [E, G, H, I, J]
    discover(env)
    teams = plugin.store.teams()
    assert {team["server_team_id"] for team in teams} == {"8124", "8125"}
    second = next(team for team in teams if team["server_team_id"] == "8125")
    assert plugin._reminder_queue(second) == {E}
    assert all(by_uid(second)[uid]["notification_mode"] == "personal" for uid in (G, H, I, J))
    assert plugin.credentials.usable(E)["team_id"] == 8125
    assert env.context.sent == []


def test_kl_personal_accounts_merge_silently_and_keep_personal_success_receipts(env):
    plugin = env.plugin
    save(plugin, K)
    save(plugin, L)
    env.world.teams = {8126: [K, L, M, N, O]}
    plugin.store.update_user_settings("aiocqhttp", K, notify_kinds={"checkin_success": True})
    discover(env)
    discover(env)
    team = plugin.store.teams()[0]
    assert len(plugin.store.teams()) == 1
    assert set(by_uid(team)) == {K, L, M, N, O}
    assert plugin._reminder_queue(team) == set()
    assert team["notifications_enabled"] is False
    asyncio.run(plugin._run_reminders())
    assert env.context.sent == []
    asyncio.run(plugin._run_claims())
    asyncio.run(plugin._run_claims())
    assert [(flow, owner) for flow, owner in env.world.calls if flow == 522114] == [
        (522114, K), (522114, L),
    ]
    assert mentions(env) == [K]
    assert text(env).strip() == "今日签到积分已自动领取。"
    env.context.sent.clear()
    asyncio.run(plugin._run_reminders())
    assert env.context.sent == []
    _, data = panel_call(env.module, plugin, "panel_notifications")
    person = next(row for row in data["people"] if row["qq"] == K)
    assert person["effective_groups"] == [{"platform_id": "aiocqhttp", "group_id": GROUP}]
    assert all(not team["in_queue"] for team in person["teams"])
    # Runtime delivery remains personal even though the official roster is registered.
    routes = asyncio.run(plugin._resolve_credential_routing(plugin.credentials.rows()))
    assert routes[K]["claim_mode"] == routes[L]["claim_mode"] == "personal"
    assert routes[K]["group_id"] == GROUP


def test_personal_failure_and_reward_notifications_survive_auto_grouping(env):
    plugin = env.plugin
    save(plugin, K)
    env.world.teams = {8126: [K, L, M, N, O]}
    discover(env)
    env.world.errors[(521971, K)] = OSError("synthetic network failure")
    asyncio.run(plugin._run_personal_claims("09:50", "2026-11-08"))
    asyncio.run(plugin._run_personal_claims("16:50", "2026-11-08"))
    assert mentions(env) == [K]
    assert "自动领取未完成" in text(env)
    env.context.sent.clear()
    plugin.store.finish_owner_claim(K, "20:50", "claimed", rewards={"gift": "claimed"})
    asyncio.run(plugin._notify_personal_rewards(K, K, "aiocqhttp", GROUP, "2026-11-08", env.moment[0]))
    asyncio.run(plugin._notify_personal_rewards(K, K, "aiocqhttp", GROUP, "2026-11-08", env.moment[0]))
    assert mentions(env) == [K]
    assert "已代为领取：小队成行礼" in text(env)


def test_personal_invalid_credential_notice_keeps_original_recipient_and_deduplicates(env):
    plugin = env.plugin
    save(plugin, K)
    env.world.teams = {8126: [K, L, M, N, O]}
    discover(env)
    env.world.errors[(522109, K)] = {"ret": 7001}
    discover(env)
    discover(env)
    assert env.context.sent == []
    asyncio.run(plugin._notify_pending_invalid_personal_credentials(env.moment[0]))
    assert mentions(env) == [K]
    assert "活动凭证已失效" in text(env)


def test_existing_explicit_team_does_not_auto_opt_in_a_new_personal_member(env):
    plugin = env.plugin
    for owner in (B, K):
        save(plugin, owner)
    old = explicit_team(env, [B, C])
    env.world.teams = {8123: [B, C, K]}
    discover(env)
    team = plugin.store.get_team(old["team_id"])
    assert plugin._reminder_queue(team) == {B, C}
    assert by_uid(team)[K]["notification_mode"] == "personal"
    asyncio.run(plugin._run_reminders())
    assert K not in mentions(env)


@pytest.mark.parametrize("action", ["join", "create"])
def test_explicit_join_or_registration_enables_only_the_requesting_person(env, action):
    plugin = env.plugin
    save(plugin, K)
    env.world.teams = {8126: [K, L, M, N, O]}
    discover(env)
    team = plugin.store.teams()[0]
    event = FakeEvent(sender=K)
    result = consume(plugin.cmd_join(event) if action == "join" else plugin.cmd_create_team(event))
    assert "已加入" in str(result[0].payload) or "已登记" in str(result[0].payload)
    current = plugin.store.get_team(team["team_id"])
    assert current["notifications_enabled"] is True
    assert plugin._reminder_queue(current) == {K}
    discover(env)
    assert plugin._reminder_queue(plugin.store.get_team(team["team_id"])) == {K}


def test_manual_delete_is_not_undone_by_discovery_but_next_cycle_is_independent(env):
    plugin = env.plugin
    save(plugin, K)
    env.world.teams = {8126: [K, L, M, N, O]}
    discover(env)
    plugin.store.delete_team(plugin.store.teams()[0]["team_id"])
    discover(env)
    restart_store(env)
    discover(env)
    assert plugin.store.teams() == []
    december(env)
    discover(env)
    assert {team["server_team_id"] for team in plugin.store.teams()} == {"8126"}
    assert env.context.sent == []


def test_same_activity_team_moves_release_old_mapping_without_duplicate_receipts(env):
    plugin = env.plugin
    for owner in (B, E):
        save(plugin, owner)
    old = explicit_team(env, [B, E])
    env.world.teams = {8123: [B, C], 8125: [E, G, H, I, J]}
    plugin.store.finish_owner_claim(E, "09:50", "claimed")
    discover(env)
    assert {team["server_team_id"] for team in plugin.store.teams()} == {"8123", "8125"}
    assert E not in by_uid(plugin.store.get_team(old["team_id"]))
    new = next(team for team in plugin.store.teams() if team["server_team_id"] == "8125")
    assert plugin._reminder_queue(new) == {E}
    assert plugin.store.owner_claim(E, "09:50")["status"] == "claimed"
    assert env.context.sent == []


def test_unmapped_member_is_not_automatically_restored_next_cycle(env):
    plugin = env.plugin
    save(plugin, B)
    team = explicit_team(env, [B, C])
    plugin.store.unmap_member(team["team_id"], by_uid(team)[C]["member_id"])
    december(env)
    env.world.teams = {8124: [B, C]}
    discover(env)
    current = plugin.store.teams()[0]
    assert by_uid(current)[C]["reminder_qq"] is None
    assert C not in plugin._reminder_queue(current)


@pytest.mark.parametrize("failure", ["network", "format", "identity"])
def test_transient_or_untrusted_response_keeps_previous_identity_then_retries(env, failure):
    plugin = env.plugin
    save(plugin, K)
    env.world.teams = {8126: [K, L]}
    if failure == "network":
        payload = OSError("synthetic network failure")
    elif failure == "format":
        payload = {"ret": 0, "data": "not-json"}
    else:
        payload = {"ret": 0, "data": json.dumps({"ret": 0, "status": 0, "data": {
            "exist": 1, "team_id": 8126, "team_mates": [],
        }})}
    env.world.errors[(522109, K)] = payload
    discover(env)
    assert plugin.credentials.usable(K)["team_id"] == 8123
    assert plugin.store.teams() == []
    env.world.errors.clear()
    discover(env)
    assert plugin.credentials.usable(K)["team_id"] == 8126
    assert plugin.store.teams()[0]["notifications_enabled"] is False
    assert env.context.sent == []


@pytest.mark.parametrize("boundary", ["disabled_claims", "missing", "future", "expired", "unbound", "left", "no_bot", "group_failure"])
def test_discovery_respects_scope_and_membership_independently_of_claim_switch(env, boundary):
    plugin = env.plugin
    save(plugin, K)
    env.world.teams = {8126: [K, L]}
    if boundary == "disabled_claims":
        plugin.store.update_settings({"daily_claim_enabled": False})
    elif boundary == "missing":
        plugin.store.clear_activity_url()
    elif boundary == "future":
        plugin.store.update_settings({"activity_start": "2026-11-09 00:00"})
    elif boundary == "expired":
        env.moment[0] = datetime(2026, 12, 1, 10, tzinfo=TZ)
    elif boundary == "unbound":
        plugin.store.unbind_group("aiocqhttp", GROUP)
    elif boundary == "left":
        env.groups[GROUP] = [item for item in env.people if item["user_id"] != K]
    elif boundary == "no_bot":
        env.groups[GROUP] = [item for item in env.people if item["user_id"] != "42"]
    else:
        env.groups[GROUP] = None
    discover(env)
    assert bool(plugin.store.teams()) == (boundary == "disabled_claims")
    if boundary in {"missing", "future", "expired", "unbound"}:
        assert env.world.calls == []
    assert env.context.sent == []


def test_future_activity_is_discovered_when_it_starts_and_duplicate_save_is_idempotent(env, monkeypatch):
    plugin = env.plugin
    save(plugin, K)
    env.world.teams = {8126: [K, L]}

    async def parsed(_):
        return {"act_id": 32000, "activity_start": "2026-11-09 00:00",
                "activity_end": "2026-11-30 23:59", "flows": dict(TEST_FLOW_MAP),
                "route": "/amp2.WPESrv/WPEIndex", "route_verified": True}

    monkeypatch.setattr(env.module, "parse_activity_page", parsed)
    url = "https://act.supercore.qq.com/supercore/act/fictional-next/index.html"
    _, error = asyncio.run(plugin._parse_and_apply_activity_url(url))
    assert not error
    assert env.world.calls == []
    assert plugin._next_team_discovery(datetime(2026, 11, 8, 23, 50, tzinfo=TZ)) == datetime(2026, 11, 9, 0, 0, tzinfo=TZ)
    env.moment[0] = datetime(2026, 11, 9, 0, 1, tzinfo=TZ)
    discover(env)
    team_id = plugin.store.teams()[0]["team_id"]
    _, error = asyncio.run(plugin._parse_and_apply_activity_url(url))
    assert not error
    assert [team["team_id"] for team in plugin.store.teams()] == [team_id]
    assert env.context.sent == []


def set_origin(plugin, owner, group, *, team_id=None):
    record = plugin.credentials.usable(owner)
    plugin.credentials.save(
        owner,
        record["headers"],
        verified=True,
        consent_at=record["consent_at"],
        team_id=record["team_id"] if team_id is None else team_id,
        role=record["role"],
        origin_platform_id="aiocqhttp",
        origin_group_id=group,
    )


def test_multiple_origin_groups_require_explicit_group_selection(env):
    plugin = env.plugin
    plugin.store.bind_group("aiocqhttp", OTHER_GROUP)
    save(plugin, K)
    save(plugin, L)
    set_origin(plugin, K, GROUP)
    set_origin(plugin, L, OTHER_GROUP)
    env.world.teams = {8126: [K, L]}
    discover(env)
    assert plugin.store.teams() == []
    assert env.context.sent == []


@pytest.mark.parametrize("cutover", ["month_end", "missed_reset", "same_month"])
def test_matching_team_inherits_last_group_without_moving_personal_routes(env, cutover):
    plugin = env.plugin
    plugin.store.bind_group("aiocqhttp", OTHER_GROUP)
    for owner in (K, L):
        save(plugin, owner)
        set_origin(plugin, owner, GROUP)
    env.world.teams = {8123: [K, L, M]}
    discover(env)
    assert plugin.store.teams()[0]["group_id"] == GROUP

    if cutover == "month_end":
        env.moment[0] = datetime(2026, 11, 30, 23, 59, tzinfo=TZ)
        asyncio.run(plugin._run_month_end_reset())
        assert plugin.store.teams() == []
        restart_store(env)
    if cutover == "same_month":
        env.moment[0] = datetime(2026, 11, 9, 10, tzinfo=TZ)
        plugin.store.update_settings({"act_id": 32000, "activity_start": "2026-11-09 00:00"})
    else:
        if cutover == "missed_reset":
            env.moment[0] = datetime(2026, 12, 1, 9, tzinfo=TZ)
            restart_store(env)
        december(env)

    set_origin(plugin, L, OTHER_GROUP)
    env.world.teams = {8124: [K, L, N]}
    discover(env)
    teams = plugin.store.teams()
    assert [(team["server_team_id"], team["group_id"]) for team in teams] == [("8124", GROUP)]
    assert set(by_uid(teams[0])) == {K, L, N}
    assert plugin._reminder_queue(teams[0]) == set()
    routes = asyncio.run(plugin._resolve_credential_routing(plugin.credentials.rows()))
    assert [(routes[owner]["claim_mode"], routes[owner]["group_id"]) for owner in (K, L)] == [
        ("personal", GROUP), ("personal", OTHER_GROUP),
    ]
    assert env.context.sent == []


@pytest.mark.parametrize("roster", [[L, K, N], [K, M, N]])
def test_changed_leader_or_no_returning_teammate_does_not_inherit_group(env, roster):
    plugin = env.plugin
    plugin.store.bind_group("aiocqhttp", OTHER_GROUP)
    for owner in (K, L, M):
        save(plugin, owner)
    explicit_team(env, [K, L])
    december(env)
    set_origin(plugin, K, GROUP)
    set_origin(plugin, L, OTHER_GROUP)
    set_origin(plugin, M, OTHER_GROUP)
    env.world.teams = {8124: roster}
    discover(env)
    assert plugin.store.teams() == []
    assert env.context.sent == []


@pytest.mark.parametrize("original_group_bound", [True, False])
def test_current_manual_registration_wins_and_unbound_history_is_not_reassigned(
    env, original_group_bound,
):
    plugin = env.plugin
    plugin.store.bind_group("aiocqhttp", OTHER_GROUP)
    for owner in (K, L):
        save(plugin, owner)
        set_origin(plugin, owner, OTHER_GROUP)
    explicit_team(env, [K, L])
    december(env)
    env.world.teams = {8124: [K, L]}
    if not original_group_bound:
        plugin.store.unbind_group("aiocqhttp", GROUP)
        discover(env)
        assert plugin.store.teams() == []

    set_origin(plugin, K, OTHER_GROUP, team_id=8124)
    explicit_team(env, [K, L], team_id=8124, group=OTHER_GROUP)
    discover(env)
    assert [(team["server_team_id"], team["group_id"]) for team in plugin.store.teams()] == [
        ("8124", OTHER_GROUP),
    ]
    assert env.context.sent == []

    # The next period inherits this explicit choice, not the older group.
    current = plugin.store.settings_snapshot()
    env.moment[0] = datetime(2027, 1, 1, 10, tzinfo=TZ)
    plugin.store.update_settings({
        **{
            key: current[key]
            for key in ("activity_url", "act_id", "activity_flow_map")
        },
        "activity_start": "2027-01-01 00:00",
        "activity_end": "2027-01-31 23:59",
    })
    if not original_group_bound:
        plugin.store.bind_group("aiocqhttp", GROUP)
    set_origin(plugin, K, GROUP)
    env.world.teams = {8125: [K, L]}
    discover(env)
    assert [(team["server_team_id"], team["group_id"]) for team in plugin.store.teams()] == [
        ("8125", OTHER_GROUP),
    ]
    assert env.context.sent == []


def test_overlapping_prior_registrations_require_an_explicit_group(env):
    plugin = env.plugin
    plugin.store.bind_group("aiocqhttp", OTHER_GROUP)
    for owner in (K, N):
        save(plugin, owner)
    explicit_team(env, [K, L, M])
    # The official team changed before the previous registration was refreshed.
    env.world.teams.clear()
    set_origin(plugin, N, OTHER_GROUP, team_id=8124)
    explicit_team(env, [K, L, N], team_id=8124, registrant=N, group=OTHER_GROUP)
    december(env)
    env.world.teams = {8125: [K, L, N]}
    discover(env)
    assert plugin.store.teams() == []
    assert env.context.sent == []


def test_concurrent_discovery_registers_each_official_team_once(env):
    save(env.plugin, K)
    save(env.plugin, L)
    env.world.teams = {8126: [K, L]}

    async def concurrent():
        await asyncio.gather(env.plugin._run_team_discovery(), env.plugin._run_team_discovery())

    asyncio.run(concurrent())
    assert len(env.plugin.store.teams()) == 1
    assert env.context.sent == []


def test_inflight_response_from_replaced_activity_cannot_restore_old_roster(env):
    plugin = env.plugin
    save(plugin, K)
    env.world.teams = {8126: [K, L]}
    env.world.on_response = lambda: plugin.store.update_settings({"act_id": 32000})
    discover(env)
    assert plugin.store.teams() == []
    assert plugin.credentials.usable(K)["team_id"] == 8123
    assert env.context.sent == []


def test_active_cross_month_activity_keeps_same_team_and_queue_when_reset_disabled(env):
    plugin = env.plugin
    plugin.store.update_settings({"activity_end": "2026-12-10 23:59", "month_end_reset_time": ""})
    save(plugin, B)
    team = explicit_team(env, [B, C])
    plugin.store.leave_team(team["team_id"], C)
    env.moment[0] = datetime(2026, 12, 1, 10, tzinfo=TZ)
    restart_store(env)
    discover(env)
    assert [current["team_id"] for current in plugin.store.teams()] == [team["team_id"]]
    assert plugin._reminder_queue(plugin.store.teams()[0]) == {B}
    assert env.context.sent == []


def test_personal_supercore_failure_keeps_origin_group_in_a_mixed_team(env):
    plugin = env.plugin
    plugin.store.bind_group("aiocqhttp", OTHER_GROUP)
    save(plugin, B)
    save(plugin, K)
    explicit_team(env, [B, C])
    record = plugin.credentials.usable(K)
    plugin.credentials.save(
        K, record["headers"], verified=True, consent_at=record["consent_at"],
        role=record["role"], team_id=8123, origin_platform_id="aiocqhttp",
        origin_group_id=OTHER_GROUP,
    )
    env.world.teams = {8123: [B, K]}
    discover(env)
    rows = plugin.credentials.rows()
    routes = asyncio.run(plugin._resolve_credential_routing(rows))
    row = next(row for row in rows if row["owner_qq"] == K)
    platform, group, recipient = plugin._owner_delivery_context(K, row, routes)
    asyncio.run(plugin._notify_supercore_slot_failures(
        K, recipient, "09:51", [("daily_login_reward", "failed")],
        platform, group, "2026-11-08", env.moment[0],
    ))
    assert mentions(env) == [K]
    assert {origin for origin, _ in env.context.sent} == {
        f"aiocqhttp:GroupMessage:{OTHER_GROUP}"
    }


def test_pending_wechat_identity_is_verified_before_restoring_its_qq_association(env):
    plugin = env.plugin
    save(plugin, K)
    record = plugin.credentials.usable(K)
    plugin.credentials.save(
        K, {**record["headers"], "T-ACCOUNT-TYPE": "wx", "T-APPID": "wx1234567890abcdef"},
        verified=True, consent_at=record["consent_at"], team_id=None,
        initiator_qq=K, pending_identity=True,
    )
    actual_owner = "wxSyntheticOpenid00000000001"
    env.world.actual_owners[K] = actual_owner
    env.world.teams = {8126: [actual_owner, L]}
    discover(env)
    assert plugin.credentials.get(K) is None
    assert plugin.credentials.usable(actual_owner)["team_id"] == 8126
    mate = by_uid(plugin.store.teams()[0])[actual_owner]
    assert mate["reminder_qq"] == K
    assert mate["notification_mode"] == "personal"
    assert plugin._reminder_queue(plugin.store.teams()[0]) == set()
    assert env.context.sent == []


def test_failed_registration_write_keeps_notification_links_and_can_retry(env, monkeypatch):
    plugin = env.plugin
    save(plugin, K)
    env.world.teams = {8126: [K, L]}
    before = plugin.store.snapshot()

    def fail_write(*args):
        raise OSError("synthetic disk full")

    with monkeypatch.context() as patch:
        patch.setattr(env.module.store_module, "_write_json", fail_write)
        discover(env)
        assert plugin.store.snapshot() == before
    discover(env)
    assert set(by_uid(plugin.store.teams()[0])) == {K, L}
    assert plugin._reminder_queue(plugin.store.teams()[0]) == set()
    assert env.context.sent == []


def test_setting_an_active_link_discovers_immediately_without_historical_announcements(env, monkeypatch):
    plugin = env.plugin
    save(plugin, B)
    explicit_team(env, [B, C])
    plugin.store.set_goal(plugin.store.teams()[0]["team_id"], 300)
    env.world.teams = {8124: [B, C, F]}
    env.world.points[8124] = 50

    async def parsed(_):
        return {"act_id": 32000, "activity_start": "2026-11-08 00:00",
                "activity_end": "2026-11-30 23:59", "flows": dict(TEST_FLOW_MAP),
                "route": "/amp2.WPESrv/WPEIndex", "route_verified": True}

    monkeypatch.setattr(env.module, "parse_activity_page", parsed)
    _, error = asyncio.run(plugin._parse_and_apply_activity_url(
        "https://act.supercore.qq.com/supercore/act/fictional-next/index.html"
    ))
    assert not error
    team = plugin.store.teams()[0]
    assert team["server_team_id"] == "8124"
    assert team["tier_congrats_sent"] == [10, 50]
    assert team["goal_points"] == 300
    assert plugin._reminder_queue(team) == {B, C}
    assert env.context.sent == []
    asyncio.run(plugin._run_reminders())
    assert B in mentions(env)
    assert F not in mentions(env)
    assert "恭喜" not in text(env)


@pytest.mark.parametrize("gate", ["group_muted", "unsubscribed", "window", "workday"])
def test_personal_notification_gates_are_unchanged_after_auto_grouping(env, gate):
    plugin = env.plugin
    env.moment[0] = datetime(2026, 11, 9, 10, tzinfo=TZ)
    save(plugin, K)
    env.world.teams = {8126: [K, L]}
    plugin.store.update_user_settings("aiocqhttp", K, notify_kinds={"checkin_success": True})
    if gate == "group_muted":
        plugin.store.set_notify_muted("aiocqhttp", GROUP, "checkin_success", True)
    elif gate == "unsubscribed":
        plugin.store.update_user_settings("aiocqhttp", K, notify_groups=[])
    elif gate == "window":
        plugin.store.update_user_settings("aiocqhttp", K, reminder_windows=["18:00-24:00"])
    else:
        plugin.store.update_user_settings("aiocqhttp", K, workday_dnd=True)
    discover(env)
    asyncio.run(plugin._run_claims())
    asyncio.run(plugin._run_reminders())
    assert env.world.calls.count((522114, K)) == 1
    assert env.context.sent == []


def test_response_for_another_self_account_never_overwrites_saved_identity(env):
    save(env.plugin, K)
    env.world.teams = {8126: [K, L]}
    env.world.actual_owners[K] = L
    discover(env)
    assert env.plugin.credentials.usable(K)["team_id"] == 8123
    assert env.plugin.store.teams() == []
    assert env.context.sent == []


def test_pre_upgrade_state_migrates_notification_relationships_before_missed_rollover(env):
    plugin = env.plugin
    save(plugin, B)
    explicit_team(env, [B, E])
    plugin.store.leave_team(plugin.store.teams()[0]["team_id"], E)
    legacy = plugin.store.snapshot()
    for key in ("member_links", "activity_key", "suppressed_teams"):
        legacy.pop(key, None)
    plugin.store.state_path.write_text(json.dumps(legacy), encoding="utf-8")
    env.moment[0] = datetime(2026, 12, 1, 9, tzinfo=TZ)
    restart_store(env)
    december(env)
    env.world.teams = {8124: [B, E, F]}
    discover(env)
    team = plugin.store.teams()[0]
    assert plugin._reminder_queue(team) == {B}
    assert by_uid(team)[E]["reminder_qq"] == E
    assert by_uid(team)[E]["notification_mode"] == "team"
    assert by_uid(team)[F]["notification_mode"] == "personal"
    assert env.context.sent == []


@pytest.mark.parametrize("hour", [1, 10, 23])
@pytest.mark.parametrize("delivery", ["personal", "team"])
def test_background_discovery_defers_invalid_notices_to_existing_outlets(env, hour, delivery):
    plugin = env.plugin
    save(plugin, K)
    team_id = 8123 if delivery == "team" else 8126
    env.world.teams = {team_id: [K, L, M, N, O]}
    if delivery == "team":
        explicit_team(env, [K, L, M, N, O], team_id=team_id)
    else:
        discover(env)
    env.moment[0] = env.moment[0].replace(hour=hour)
    env.world.errors[(522109, K)] = {"ret": 7001}
    discover(env)
    assert plugin.credentials.get(K)["invalid"] is True
    assert env.context.sent == []
    env.moment[0] = env.moment[0].replace(hour=10)
    if delivery == "team":
        asyncio.run(plugin._run_reminders())
    else:
        asyncio.run(plugin._notify_pending_invalid_personal_credentials(env.moment[0]))
    assert mentions(env) == [K]
    assert "活动凭证已失效" in text(env)


@pytest.mark.parametrize("auto_registered", [True, False])
def test_automatic_identity_mapping_never_joins_or_rejoins_reminder_queue(env, auto_registered):
    plugin = env.plugin
    save(plugin, B)
    uid = "wxSyntheticOpenid00000000001"
    env.world.teams = {8123: [B, uid]}
    if auto_registered:
        discover(env)
    else:
        explicit_team(env, [B, uid])
    team = plugin.store.teams()[0]
    before = plugin._reminder_queue(team)
    plugin._apply_scanned_team_check(
        K, {"owner_qq": uid, "team_id": 8123}, env.people, join_reminder=False,
    )
    team = plugin.store.get_team(team["team_id"])
    assert by_uid(team)[uid]["reminder_qq"] == K
    assert by_uid(team)[uid]["notification_mode"] == "personal"
    assert plugin._reminder_queue(team) == before
    plugin.store.map_member(team["team_id"], by_uid(team)[uid]["member_id"], K, env.people)
    plugin.store.leave_team(team["team_id"], K)
    plugin.store.update_user_settings("aiocqhttp", K, notify_groups=[])
    plugin._apply_scanned_team_check(
        K, {"owner_qq": uid, "team_id": 8123}, env.people, join_reminder=False,
    )
    discover(env)
    current = plugin.store.get_team(team["team_id"])
    assert K not in plugin._reminder_queue(current)
    assert plugin.store.notify_groups("aiocqhttp", K) == []
    assert env.context.sent == []


def test_automatic_mapping_does_not_override_manual_alias_or_explicit_unbinding(env):
    plugin = env.plugin
    save(plugin, B)
    env.world.teams = {8123: [B, C]}
    discover(env)
    team = plugin.store.teams()[0]
    member_id = by_uid(team)[C]["member_id"]
    plugin.store.map_member(team["team_id"], member_id, ALIAS, env.people)
    plugin._apply_scanned_team_check(
        K, {"owner_qq": C, "team_id": 8123}, env.people, join_reminder=False,
    )
    assert by_uid(plugin.store.get_team(team["team_id"]))[C]["reminder_qq"] == ALIAS
    plugin.store.unmap_member(team["team_id"], member_id)
    plugin._apply_scanned_team_check(
        ALIAS, {"owner_qq": C, "team_id": 8123}, env.people, join_reminder=False,
    )
    assert by_uid(plugin.store.get_team(team["team_id"]))[C]["reminder_qq"] is None
    assert env.context.sent == []


def test_daily_no_team_probe_only_maps_pending_wechat_identity_without_enabling_reminders(env):
    plugin = env.plugin
    save(plugin, B)
    save(plugin, K)
    record = plugin.credentials.usable(K)
    plugin.credentials.save(
        K, {**record["headers"], "T-ACCOUNT-TYPE": "wx", "T-APPID": "wx1234567890abcdef"},
        verified=True, consent_at=record["consent_at"], team_id=None,
        initiator_qq=K, pending_identity=True,
    )
    actual_owner = "wxSyntheticOpenid00000000001"
    env.world.actual_owners[K] = actual_owner
    env.world.teams = {8123: [B, actual_owner]}
    env.world.errors[(522109, K)] = OSError("synthetic temporary failure")
    discover(env)
    assert by_uid(plugin.store.teams()[0])[actual_owner]["reminder_qq"] is None
    env.world.errors.clear()
    asyncio.run(plugin._check_no_team_credentials_for_today("2026-11-08"))
    team = plugin.store.teams()[0]
    assert by_uid(team)[actual_owner]["reminder_qq"] == K
    assert by_uid(team)[actual_owner]["notification_mode"] == "personal"
    assert K not in plugin._reminder_queue(team)
    assert env.context.sent == []
