"""#25 提醒按队员自选通知群投递的验收测试。"""

from __future__ import annotations

import asyncio

from test_server_team_flow import (
    CAPTAIN,
    OWNER,
    create,
    mentions,
    setup,
    texts,
)
GROUP_A = "123456"
GROUP_B = "654321"
GROUP_C = "777777"


def bind(plugin, *group_ids, platform="aiocqhttp"):
    plugin.store.update_settings(
        {
            "bindings": [
                {"platform_id": platform, "group_id": group_id}
                for group_id in group_ids
            ]
        }
    )


def set_bot_members(module, plugin, members_by_group):
    """给每个群一份独立成员名单；缺省沿用群 A 的名单。"""
    bot = plugin.context.get_platform_inst("aiocqhttp").bot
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
    return base


def members(*qqs):
    return [{"user_id": qq, "card": f"示例{qq}"} for qq in ("42", *qqs)]


def subscribe(plugin, qq, *group_ids, card=False, platform="aiocqhttp"):
    plugin.store.update_user_settings(
        platform,
        qq,
        notify_groups=[
            {"platform_id": platform, "group_id": group_id}
            for group_id in group_ids
        ],
        notify_card=card,
    )


def unsubscribe_all(plugin, qq, *, platform="aiocqhttp"):
    """显式写入空订阅（区别于「从未设置」的默认值）。"""
    plugin.store.update_user_settings(platform, qq, notify_groups=[])


def sent_to(context, group_id, platform="aiocqhttp"):
    umo = f"{platform}:GroupMessage:{group_id}"
    return [chain for origin, chain in context.sent if origin == umo]


def test_member_who_moved_to_another_group_is_mentioned_only_there(
    tmp_path, monkeypatch
):
    """验收 4 的自动化版本：在群 B 订阅、在群 A 退订后，只在该群被 @。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_bot_members(
        module,
        plugin,
        {
            GROUP_A: members(OWNER),
            # OWNER 已不在群 A，只在群 B。
            GROUP_B: members(OWNER),
        },
    )

    async def scenario():
        await create(plugin)
        subscribe(plugin, OWNER, GROUP_B)
        context.sent.clear()
        await plugin._run_reminders()

        group_a = sent_to(context, GROUP_A)
        group_b = sent_to(context, GROUP_B)
        assert len(group_a) == 1 and len(group_b) == 1
        # 群 A 仍是完整提醒（含卡片），但不再 @ 未订阅者。
        assert mentions(module, group_a[0]) == []
        assert any(isinstance(seg, module.Comp.Image) for seg in group_a[0].chain)
        # 群 B 只发订阅者文字提醒并 @ 他（同一时刻可能有多条提示，只断言去重后的人）。
        assert set(mentions(module, group_b[0])) == {OWNER}
        assert "今天尚未签到" in texts(module, group_b[0])
        # 副群默认不附卡片。
        assert not any(isinstance(seg, module.Comp.Image) for seg in group_b[0].chain)

    asyncio.run(scenario())


def test_member_subscribed_to_two_groups_is_notified_in_both(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B, GROUP_C)
    set_bot_members(
        module,
        plugin,
        {
            GROUP_A: members(OWNER, CAPTAIN),
            GROUP_B: members(OWNER, CAPTAIN),
            GROUP_C: members(OWNER, CAPTAIN),
        },
    )

    async def scenario():
        await create(plugin)
        subscribe(plugin, OWNER, GROUP_A, GROUP_B)
        context.sent.clear()
        await plugin._run_reminders()

        assert set(mentions(module, sent_to(context, GROUP_A)[0])) == {OWNER}
        assert set(mentions(module, sent_to(context, GROUP_B)[0])) == {OWNER}
        # 群 C 没有任何订阅者，一条都不发。
        assert sent_to(context, GROUP_C) == []
    asyncio.run(scenario())


def test_zero_subscriptions_means_never_mentioned_but_still_on_card(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)

    async def scenario():
        await create(plugin)
        unsubscribe_all(plugin, OWNER)
        context.sent.clear()
        await plugin._run_reminders()

        chain = sent_to(context, GROUP_A)[0]
        assert mentions(module, chain) == []
        # 卡片照常发送，名单里仍有他。
        assert any(isinstance(seg, module.Comp.Image) for seg in chain.chain)
        assert "已改为在其他通知群提醒" in texts(module, chain)

    asyncio.run(scenario())


def test_reward_notice_is_mentioned_once_even_with_two_subscriptions(
    tmp_path, monkeypatch
):
    """同一条领奖提示对同一个人一天只 @ 一次：群 A 先发，副群不重复。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    http.only_owner = True
    http.scores = "13"

    async def scenario():
        await create(plugin)
        subscribe(plugin, OWNER, GROUP_A, GROUP_B)
        await plugin._run_claims()
        context.sent.clear()
        await plugin._run_reminders()

        group_a_text = texts(module, sent_to(context, GROUP_A)[0])
        assert "已代为领取" in group_a_text
        # 群 A 已经 @ 过，群 B 不再重复同一条提示。
        group_b = sent_to(context, GROUP_B)
        if group_b:
            assert "已代为领取" not in texts(module, group_b[0])
            assert "请前往活动页领取" not in texts(module, group_b[0])

    asyncio.run(scenario())


def test_notify_card_switch_attaches_card_in_secondary_group(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_bot_members(
        module,
        plugin,
        {GROUP_A: members(OWNER), GROUP_B: members(OWNER)},
    )

    async def scenario():
        await create(plugin)
        subscribe(plugin, OWNER, GROUP_B, card=True)
        context.sent.clear()
        await plugin._run_reminders()

        chain = sent_to(context, GROUP_B)[0]
        assert any(isinstance(seg, module.Comp.Image) for seg in chain.chain)

    asyncio.run(scenario())


def test_secondary_group_is_skipped_when_membership_check_fails(
    tmp_path, monkeypatch
):
    """Bot 不在群、或成员名单读不到时跳过该群，不改发到别的群。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B, GROUP_C)
    set_bot_members(
        module,
        plugin,
        {
            GROUP_A: members(OWNER),
            # Bot 不在群 B。
            GROUP_B: [{"user_id": 999, "card": "路人"}],
            # 群 C 成员名单读取失败。
            GROUP_C: None,
        },
    )
    bot = plugin.context.get_platform_inst("aiocqhttp").bot
    original = bot.call_action

    async def flaky(action, **kwargs):
        if (
            action == "get_group_member_list"
            and str(kwargs.get("group_id")) == GROUP_C
        ):
            raise RuntimeError("member list unavailable")
        return await original(action, **kwargs)

    bot.call_action = flaky

    async def scenario():
        await create(plugin)
        subscribe(plugin, OWNER, GROUP_B, GROUP_C)
        context.sent.clear()
        await plugin._run_reminders()

        assert sent_to(context, GROUP_B) == []
        assert sent_to(context, GROUP_C) == []
        # 群 A 照常发（OWNER 已退订群 A，所以只发卡片文字）。
        assert len(sent_to(context, GROUP_A)) == 1

    asyncio.run(scenario())


def test_unbound_group_subscription_is_ignored(tmp_path, monkeypatch):
    """订阅里残留的未绑定群不投递。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)

    async def scenario():
        await create(plugin)
        subscribe(plugin, OWNER, GROUP_B, GROUP_C)
        # 解绑群 B 与群 C，只剩群 A。
        bind(plugin, GROUP_A)
        context.sent.clear()
        await plugin._run_reminders()

        assert sent_to(context, GROUP_B) == []
        assert sent_to(context, GROUP_C) == []

    asyncio.run(scenario())


def test_opted_out_member_defaults_to_no_subscription(tmp_path, monkeypatch):
    """待签的人全部退出提醒队列时，这一轮不发签到提醒；领奖提示、代领回执、凭证失效提示照常发。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)

    async def scenario():
        team = await create(plugin)
        plugin.store.leave_team(team["team_id"], OWNER)
        context.sent.clear()
        await plugin._run_reminders()

        # 待签的人只有 OWNER 且已退出提醒队列：这一轮不发签到提醒（无消息、无卡片）。
        assert sent_to(context, GROUP_A) == []

        # 但若有领奖提示、代领回执或凭证失效提示，照常发送（不含签到提醒 @ 与状态卡片）。
        plugin._reward_notice_targets = lambda **kwargs: (
            [("10", "10 分档奖励", [CAPTAIN])],
            [("gift", "小队成行礼", [CAPTAIN])],
        )
        plugin.store.mark_credential_invalid(team["team_id"], CAPTAIN)
        context.sent.clear()
        await plugin._run_reminders()
        chains = sent_to(context, GROUP_A)
        assert len(chains) == 1
        text = texts(module, chains[0])
        assert "今天尚未签到" not in text
        assert "今天仍有队员尚未签到" not in text
        assert "小队成行礼已代为领取" in text
        assert "10 分档奖励已满足条件且尚未领取" in text
        assert "活动凭证已失效" in text
        assert CAPTAIN in mentions(module, chains[0])
        assert OWNER not in mentions(module, chains[0])
        assert not any(isinstance(seg, module.Comp.Image) for seg in chains[0].chain)
    asyncio.run(scenario())


def test_notify_all_done_off_skips_completion_message(tmp_path, monkeypatch):
    """#40：关闭「全员已签提示」后不发完成提示与卡片，也不记账。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    http.only_owner = True
    # 积分停在 3 分，避免跨档恭喜卡片混进断言。
    http.scores = "3"
    http.daily_done.add(OWNER)
    plugin.store.set_notify_muted("aiocqhttp", GROUP_A, "all_done", True)

    async def scenario():
        team = await create(plugin)
        await plugin._run_reminders()

        assert not plugin.store.day_record(team["team_id"])["all_done_sent"]
        # 其他种类（例如领奖提示）仍可独立投递，但不能包含完成提示。
        assert all("今日全员已签" not in texts(module, chain) for chain in sent_to(context, GROUP_A))
        context.sent.clear()

        # 凭证失效提示不受该开关影响，照常 @ 一次。
        plugin.credentials.mark_invalid(OWNER)
        plugin.store.mark_credential_invalid(team["team_id"], OWNER)
        await plugin._run_reminders()
        chains = sent_to(context, GROUP_A)
        assert len(chains) == 1
        text = texts(module, chains[0])
        assert "活动凭证已失效" in text
        assert mentions(module, chains[0]) == [OWNER]
        # 失效后状态未知，因此不算「全员已签」，完成提示仍不出现。
        assert "今日全员已签" not in text

    asyncio.run(scenario())


def test_notify_all_done_on_still_sends_completion_message(tmp_path, monkeypatch):
    """默认开启时行为不变：发完成提示并记下当天已发。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    http.only_owner = True
    http.scores = "13"
    http.daily_done.add(OWNER)

    async def scenario():
        team = await create(plugin)
        await plugin._run_reminders()

        assert plugin.store.day_record(team["team_id"])["all_done_sent"]
        chain = sent_to(context, GROUP_A)[0]
        assert "今日全员已签，今天不再催签。" in texts(module, chain)

    asyncio.run(scenario())


def test_notify_rewards_off_skips_reward_notices_but_keeps_checkin(
    tmp_path, monkeypatch
):
    """#40：关闭领奖提示后不再催促领奖，签到提醒照常。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    plugin.store.set_notify_muted("aiocqhttp", GROUP_A, "rewards", True)
    plugin.store.set_notify_muted("aiocqhttp", GROUP_A, "auto_claimed", True)

    async def scenario():
        await create(plugin)
        context.sent.clear()
        await plugin._run_reminders()

        chain = sent_to(context, GROUP_A)[0]
        text = texts(module, chain)
        # 签到提醒仍在，且仍 @ 未签的人。
        assert "今天尚未签到" in text
        assert OWNER in mentions(module, chain)
        # 领奖提示被关掉。
        assert "请前往活动页领取" not in text
        assert "已代为领取" not in text

    asyncio.run(scenario())


def test_notify_rewards_on_still_sends_reward_notices(tmp_path, monkeypatch):
    """默认开启时领奖提示照旧。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)

    async def scenario():
        await create(plugin)
        context.sent.clear()
        await plugin._run_reminders()

        text = texts(module, sent_to(context, GROUP_A)[0])
        assert "请前往活动页领取" in text

    asyncio.run(scenario())


def test_issue48_reminder_card_and_mentions_share_skip_reason_across_groups(
    tmp_path, monkeypatch
):
    """#48：登记群与副群渲染卡片时，未 @ 原因标签与实际 @ 名单严格对应。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_bot_members(
        module,
        plugin,
        {
            GROUP_A: members(OWNER, CAPTAIN),
            GROUP_B: members(OWNER, CAPTAIN),
        },
    )
    captured_cards: list[dict] = []
    orig_compose = module.reminder.compose_status_card

    def spy_compose(**kwargs):
        tmpl, data = orig_compose(**kwargs)
        captured_cards.append({"group_id": kwargs.get("group_id"), "data": data})
        return tmpl, data

    monkeypatch.setattr(module.reminder, "compose_status_card", spy_compose)

    async def scenario():
        team = await create(plugin)
        await plugin.activity.refresh_baseline(team["team_id"])
        # OWNER 只订阅副群 GROUP_B 并开启副群卡片；CAPTAIN 留在登记群但开启工作日免打扰
        subscribe(plugin, OWNER, GROUP_B, card=True)
        plugin.store.set_workday_dnd("aiocqhttp", CAPTAIN, True)
        plugin.store.record_supercore_identity("aiocqhttp", OWNER, "supercore")
        context.sent.clear()
        await plugin._run_reminders()

        group_a_msgs = sent_to(context, GROUP_A)
        group_b_msgs = sent_to(context, GROUP_B)
        assert len(group_a_msgs) == 1 and len(group_b_msgs) == 1
        # 登记群：OWNER 因不在本群提醒不 @，CAPTAIN 因工作时间免打扰（周一 10:00）不 @
        assert mentions(module, group_a_msgs[0]) == []
        # 副群：OWNER 在副群被 @
        assert set(mentions(module, group_b_msgs[0])) == {OWNER}

        card_a = next(c["data"] for c in captured_cards if c["group_id"] == GROUP_A)
        card_b = next(c["data"] for c in captured_cards if c["group_id"] == GROUP_B)
        by_qq_a = {m["qq"]: m for m in card_a["members"] if m.get("qq")}
        by_qq_b = {m["qq"]: m for m in card_b["members"] if m.get("qq")}
        assert by_qq_a[OWNER]["skip_reason"] == "不在本群提醒"
        assert by_qq_a[CAPTAIN]["skip_reason"] == "工作时间免打扰"
        assert by_qq_a[OWNER]["supercore_status"] == "supercore"
        assert by_qq_a[CAPTAIN]["supercore_status"] == "unknown"
        assert by_qq_b[OWNER]["skip_reason"] == ""
        assert by_qq_b[CAPTAIN]["skip_reason"] == "不在本群提醒"

    asyncio.run(scenario())
