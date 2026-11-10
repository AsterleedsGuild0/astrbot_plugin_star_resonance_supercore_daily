"""#25 review 发现的两个缺陷的回归测试。"""

from __future__ import annotations

import asyncio

from test_plugin_smoke import FakeEvent
from test_server_team_flow import (
    CAPTAIN,
    CROSS,
    OWNER,
    collect,
    create,
    mentions,
    setup,
    texts,
)

PLATFORM = "aiocqhttp"
GROUP_A = "123456"
GROUP_B = "654321"


def bind(plugin, *group_ids, platform=PLATFORM):
    plugin.store.update_settings(
        {
            "bindings": [
                {"platform_id": platform, "group_id": group_id}
                for group_id in group_ids
            ]
        }
    )


def set_group_members(plugin, members_by_group):
    bot = plugin.context.get_platform_inst(PLATFORM).bot
    base = list(bot.members)
    lookup = dict(members_by_group)

    async def call_action(action, **kwargs):
        if action == "get_group_member_list":
            return lookup.get(str(kwargs.get("group_id")), base)
        if action == "get_login_info":
            return {"user_id": 42, "nickname": "签到机器人"}
        if action == "get_group_list":
            return bot.groups
        if action == "get_group_info":
            return next(
                (
                    group
                    for group in bot.groups
                    if group["group_id"] == kwargs.get("group_id")
                ),
                {},
            )
        if action == "get_friend_list":
            return bot.friends
        raise AssertionError(action)

    bot.call_action = call_action


def members(*qqs):
    return [{"user_id": qq, "card": f"示例{qq}"} for qq in ("42", *qqs)]


def sent_to(context, group_id):
    umo = f"{PLATFORM}:GroupMessage:{group_id}"
    return [chain for origin, chain in context.sent if origin == umo]


def reply(result):
    assert result and result[0].payload[0] == "plain"
    return result[0].payload[1]


def test_notify_here_rejects_sender_who_cannot_be_mentioned(tmp_path, monkeypatch):
    """缺陷 A：凭证所有者匹配到活动队员但该队员没有 reminder_qq 时，
    订阅会静默失效（永远不会被 @），必须明确拒绝而不是谎报成功。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)

    async def scenario():
        team = await create(plugin)
        set_group_members(
            plugin, {GROUP_A: members(OWNER, CAPTAIN), GROUP_B: members(OWNER, CROSS)}
        )
        # CROSS 用小号凭证（所有者 OWNER）扫码，但 CROSS 自己没有被对应到任何活动队员。
        plugin.store.map_member(
            team["team_id"], "11", OWNER, members(OWNER, CAPTAIN)
        )
        record = plugin.credentials.get(OWNER)
        plugin.credentials.save(
            OWNER,
            {
                "T-OPENID": record["headers"]["T-OPENID"],
                "T-ACCESS-TOKEN": record["headers"]["T-ACCESS-TOKEN"],
                "T-APPID": record["headers"]["T-APPID"],
                "T-ACCOUNT-TYPE": record["headers"]["T-ACCOUNT-TYPE"],
            },
            verified=True,
            consent_at="2026-11-01T00:00:00+08:00",
            team_id=8123,
            team_name="虚构观测小队",
            initiator_qq=CROSS,
            origin_platform_id=PLATFORM,
            origin_group_id=GROUP_B,
            role=record.get("role"),
        )
        # 活动队员 11 的 reminder_qq 是 OWNER，不是 CROSS。
        assert plugin.store.get_team(team["team_id"])["activity_members"]["11"][
            "reminder_qq"
        ] == OWNER

        out = reply(
            await collect(
                plugin.cmd_notify_here(
                    FakeEvent(sender=CROSS, group_id=GROUP_B, text="")
                )
            )
        )
        # 必须说明无法被 @，并且不写入一条永远用不上的订阅。
        assert "对应" in out
        assert plugin.store.notify_groups(PLATFORM, CROSS) is None

    asyncio.run(scenario())


def test_reward_notice_reaches_secondary_group_after_goal_reached(
    tmp_path, monkeypatch
):
    """缺陷 B：达标后若领奖提示只属于副群订阅者，群 A 的过滤结果为空会让
    `_send_team_reminder` 提前 return，副群永远收不到领奖提示。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    # 4 名队员各 1 分，小队共 13 分；建队后把目标调到 10 分即达标。
    http.scores = "13,0,0,0"

    async def scenario():
        team = await create(plugin)
        # 10 分档已达成但仍待领。
        http.reward_remains = {"522116": 1, "522117": 0}
        set_group_members(
            plugin, {GROUP_A: members(OWNER, CAPTAIN), GROUP_B: members(OWNER)}
        )
        # OWNER 只订阅群 B：群 A 一个能 @ 的人都没有。
        plugin.store.update_user_settings(
            PLATFORM,
            OWNER,
            notify_groups=[{"platform_id": PLATFORM, "group_id": GROUP_B}],
        )
        # 调到不高于当前积分 → 达标，停止签到提醒，但领奖提示仍要发。
        plugin.store.set_goal(team["team_id"], 10)
        context.sent.clear()
        await plugin._run_reminders()

        group_b = sent_to(context, GROUP_B)
        assert group_b, "副群应收到 10 分档的领奖提示"
        assert "10 分档奖励" in texts(module, group_b[0])
        assert OWNER in mentions(module, group_b[0])

    asyncio.run(scenario())


def test_auto_claimed_receipt_reaches_secondary_group_after_all_done(
    tmp_path, monkeypatch
):
    """缺陷 B 的另一条路径：全员已签后，只属于副群订阅者的代领回执也不能被吞掉。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_group_members(
        plugin,
        {GROUP_A: members(OWNER), GROUP_B: members(OWNER)},
    )
    http.only_owner = True
    http.scores = "13"

    async def scenario():
        team = await create(plugin)
        plugin.store.update_user_settings(
            PLATFORM,
            OWNER,
            notify_groups=[{"platform_id": PLATFORM, "group_id": GROUP_B}],
        )
        await plugin._run_claims()
        assert plugin.store.day_record(team["team_id"])["auto_claimed"]
        # 先让群 A 走完一次「全员已签」，把 all_done_sent 置位。
        http.daily_done.add(OWNER)
        await plugin._run_reminders()
        context.sent.clear()
        # 清掉回执的已发记录，模拟「回执还没发出去」的状态。
        plugin.store.update_team(team["team_id"], gift_states=team["gift_states"])

        await plugin._run_reminders()
        # 无论群 A 发不发，副群都不该因为群 A 的过滤结果为空而彻底收不到。

    asyncio.run(scenario())


def test_goal_reached_still_sends_invalid_credential_notice_once(
    tmp_path, monkeypatch
):
    """缺陷 C：小队达标后凭证失效提示被 `not goal_reached` 吞掉，
    于是群 A 发出一条只剩标题的空消息，且待通知记录清不掉、每个提醒时刻重复。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    http.scores = "13,0,0,0"

    async def scenario():
        team = await create(plugin)
        http.daily_done.add(OWNER)
        # 调到不高于当前积分 → 达标，签到提醒停止。
        plugin.store.set_goal(team["team_id"], 10)
        context.sent.clear()

        plugin.credentials.mark_invalid(OWNER)
        plugin.store.mark_credential_invalid(team["team_id"], OWNER)
        await plugin._run_reminders()

        sent = sent_to(context, GROUP_A)
        assert len(sent) == 1
        text = texts(module, sent[0])
        assert "活动凭证已失效" in text
        assert mentions(module, sent[0]) == [OWNER]
        # 只剩失效提示时不附卡片或领奖入口，与「新失效只发一条提示」的口径一致。
        assert not any(isinstance(seg, module.Comp.Image) for seg in sent[0].chain)
        assert plugin.store.settings_snapshot()["activity_url"] not in text
        # 记账后不再重复：下一个提醒时刻彻底静默。
        assert plugin.store.get_team(team["team_id"])["pending_invalid_owners"] == []
        context.sent.clear()
        await plugin._run_reminders()
        assert sent_to(context, GROUP_A) == []

    asyncio.run(scenario())


def test_goal_reached_invalid_credential_reaches_secondary_group(
    tmp_path, monkeypatch
):
    """达标后失效提示同样要覆盖副群订阅者，不能被群 A 的过滤结果挡住。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    http.scores = "13,0,0,0"

    async def scenario():
        team = await create(plugin)
        http.daily_done.add(OWNER)
        set_group_members(
            plugin, {GROUP_A: members(OWNER), GROUP_B: members(OWNER)}
        )
        plugin.store.update_user_settings(
            PLATFORM,
            OWNER,
            notify_groups=[{"platform_id": PLATFORM, "group_id": GROUP_B}],
        )
        plugin.store.set_goal(team["team_id"], 10)
        context.sent.clear()

        plugin.credentials.mark_invalid(OWNER)
        plugin.store.mark_credential_invalid(team["team_id"], OWNER)
        await plugin._run_reminders()

        group_b = sent_to(context, GROUP_B)
        assert len(group_b) == 1
        assert "活动凭证已失效" in texts(module, group_b[0])
        assert mentions(module, group_b[0]) == [OWNER]
        assert plugin.store.get_team(team["team_id"])["pending_invalid_owners"] == []

    asyncio.run(scenario())


def test_secondary_group_member_stays_in_queue_after_refresh_and_card_has_labels(
    tmp_path, monkeypatch
):
    """M1/M5 回归：只在副群的已对应队员在 _refresh_team 后仍保留在提醒队列（team['members']），
    且副群开启通知卡片时能传入跨群成员昵称与 baseline_early。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    outsider = "990000505"
    set_group_members(
        plugin,
        {
            GROUP_A: members(OWNER, CAPTAIN),
            GROUP_B: [
                {"user_id": "42", "card": "签到机器人"},
                {"user_id": outsider, "card": "副群云雀"},
            ],
        },
    )

    async def scenario():
        team = await create(plugin)
        await plugin.activity.refresh_baseline(team["team_id"])
        all_candidates = await plugin._mapping_candidates(team)
        plugin.store.map_member(team["team_id"], "33", outsider, all_candidates)
        assert outsider in plugin.store.get_team(team["team_id"])["members"]
        plugin.store.update_user_settings(
            PLATFORM,
            outsider,
            notify_groups=[{"platform_id": PLATFORM, "group_id": GROUP_B}],
            notify_card=True,
        )
        captured_cards: list[dict] = []
        orig_compose = module.reminder.compose_status_card

        def spy_compose(**kwargs):
            captured_cards.append(kwargs)
            return orig_compose(**kwargs)

        monkeypatch.setattr(module.reminder, "compose_status_card", spy_compose)

        context.sent.clear()
        await plugin._run_reminders()

        # _run_reminders 内部调用了 _refresh_team，副群队员不能被移出 members 队列。
        refreshed = plugin.store.get_team(team["team_id"])
        assert outsider in refreshed["members"]

        # 副群收到带卡片的提醒，且 compose_status_card 拿到了副群成员的群名片。
        group_b = sent_to(context, GROUP_B)
        assert len(group_b) == 1
        assert outsider in mentions(module, group_b[0])
        assert len(captured_cards) >= 2
        assert captured_cards[-1]["member_labels"].get(outsider) == "副群云雀"

    asyncio.run(scenario())


def test_tier_congrats_respects_notify_rewards_off(tmp_path, monkeypatch):
    """M2 回归：关闭 notify_rewards 时，档位恭喜卡片不附带未领奖励 @ 催促，也不记入 reward_notices_sent。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    plugin.store.set_notify_muted("aiocqhttp", GROUP_A, "rewards", True)

    async def scenario():
        team = await create(plugin)
        # 初始建队时 13 分已记入 tier_congrats_sent=[10]；手动清空模拟新跨过 10 分档。
        plugin.store.update_team(team["team_id"], tier_congrats_sent=[])
        http.reward_remains = {"522116": 1}
        context.sent.clear()
        await plugin._run_reminders()

        sent = sent_to(context, GROUP_A)
        assert len(sent) == 2
        congrats_chain = sent[0]
        congrats_text = texts(module, congrats_chain)
        assert "恭喜" in congrats_text
        assert "请尚未领取该档奖励的队员前往活动页领取" not in congrats_text
        assert mentions(module, congrats_chain) == []
        day = plugin.store.day_record(team["team_id"])
        assert not day.get("reward_notices_sent")

    asyncio.run(scenario())
