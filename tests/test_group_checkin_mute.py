"""#41 群级「签到提醒」开关：可分群关闭，且不影响自动领取。"""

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


def set_bot_members(module, plugin, members_by_group):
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
    return base


def members(*qqs):
    return [{"user_id": qq, "card": f"示例{qq}"} for qq in ("42", *qqs)]


def subscribe(plugin, qq, *group_ids, card=False, platform=PLATFORM):
    plugin.store.update_user_settings(
        platform,
        qq,
        notify_groups=[
            {"platform_id": platform, "group_id": group_id}
            for group_id in group_ids
        ],
        notify_card=card,
    )


def sent_to(context, group_id, platform=PLATFORM):
    umo = f"{platform}:GroupMessage:{group_id}"
    return [chain for origin, chain in context.sent if origin == umo]


def has_card(module, chain):
    return any(isinstance(seg, module.Comp.Image) for seg in chain.chain)


# ---------------------------------------------------------------- 存储与校验


def test_settings_default_to_all_groups_enabled(tmp_path, monkeypatch):
    _, plugin, _, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)

    assert plugin.store.settings["muted_checkin_groups"] == []
    assert plugin.store.checkin_muted(PLATFORM, GROUP_A) is False


def test_set_checkin_muted_toggles_single_group(tmp_path, monkeypatch):
    _, plugin, _, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)

    plugin.store.set_checkin_muted(PLATFORM, GROUP_A, True)
    assert plugin.store.checkin_muted(PLATFORM, GROUP_A) is True
    # 只影响这一个群。
    assert plugin.store.checkin_muted(PLATFORM, GROUP_B) is False

    plugin.store.set_checkin_muted(PLATFORM, GROUP_A, False)
    assert plugin.store.checkin_muted(PLATFORM, GROUP_A) is False
    assert plugin.store.settings["muted_checkin_groups"] == []


def test_set_checkin_muted_is_idempotent(tmp_path, monkeypatch):
    _, plugin, _, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)

    plugin.store.set_checkin_muted(PLATFORM, GROUP_A, True)
    plugin.store.set_checkin_muted(PLATFORM, GROUP_A, True)
    # 重复关闭不产生重复条目。
    assert plugin.store.settings["muted_checkin_groups"] == [
        {"platform_id": PLATFORM, "group_id": GROUP_A}
    ]


def test_unbound_group_cannot_be_muted(tmp_path, monkeypatch):
    _, plugin, _, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)

    try:
        plugin.store.set_checkin_muted(PLATFORM, GROUP_B, True)
    except Exception as exc:  # SettingsError
        assert "已绑定" in str(exc)
    else:
        raise AssertionError("未绑定的群不应允许设置")


def test_unbinding_group_drops_its_mute_state(tmp_path, monkeypatch):
    _, plugin, _, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    plugin.store.set_checkin_muted(PLATFORM, GROUP_B, True)

    plugin.store.unbind_group(PLATFORM, GROUP_B)
    # 解绑后静默丢弃，不留脏数据，也不报错。
    assert plugin.store.settings["muted_checkin_groups"] == []
    assert plugin.store.checkin_muted(PLATFORM, GROUP_B) is False


# ------------------------------------------------------------------ 投递行为


def test_muted_registered_group_skips_mentions_and_card(tmp_path, monkeypatch):
    """登记群关掉签到提醒后：不 @ 未签队员、不发状态卡片。"""
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER)})

    async def scenario():
        await create(plugin)
        # 关闭前先确认这类时刻本来会发提醒，避免「本来就不发」导致空断言。
        context.sent.clear()
        await plugin._run_reminders()
        before = sent_to(context, GROUP_A)
        assert len(before) == 1
        assert OWNER in mentions(module, before[0])
        assert has_card(module, before[0])

        plugin.store.set_checkin_muted(PLATFORM, GROUP_A, True)
        context.sent.clear()
        await plugin._run_reminders()
        assert sent_to(context, GROUP_A) == []

    asyncio.run(scenario())


def test_muting_one_group_keeps_other_group_notified(tmp_path, monkeypatch):
    """按群生效：关掉群 A 不影响群 B 的提醒。"""
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_bot_members(
        module,
        plugin,
        {GROUP_A: members(OWNER), GROUP_B: members(OWNER)},
    )

    async def scenario():
        await create(plugin)
        subscribe(plugin, OWNER, GROUP_B, card=True)
        plugin.store.set_checkin_muted(PLATFORM, GROUP_A, True)
        context.sent.clear()
        await plugin._run_reminders()

        assert sent_to(context, GROUP_A) == []
        group_b = sent_to(context, GROUP_B)
        assert len(group_b) == 1
        assert set(mentions(module, group_b[0])) == {OWNER}
        assert "今天尚未签到" in texts(module, group_b[0])

    asyncio.run(scenario())


def test_muted_sub_group_skips_mentions_and_card(tmp_path, monkeypatch):
    """副群同样受开关约束：不发 @ 与卡片。"""
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_bot_members(
        module,
        plugin,
        {GROUP_A: members(OWNER), GROUP_B: members(OWNER, CAPTAIN)},
    )

    async def scenario():
        await create(plugin)
        subscribe(plugin, CAPTAIN, GROUP_B, card=True)
        plugin.store.set_checkin_muted(PLATFORM, GROUP_B, True)
        context.sent.clear()
        await plugin._run_reminders()

        assert sent_to(context, GROUP_B) == []

    asyncio.run(scenario())


def test_muted_group_still_sends_reward_reminders(tmp_path, monkeypatch):
    """关闭签到提醒只停 @ 与卡片，领奖催促照常。"""
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER)})

    async def scenario():
        await create(plugin)
        plugin.store.set_checkin_muted(PLATFORM, GROUP_A, True)
        # 造一个「已达标但未领」的奖励提示，确认它仍会被投递。
        plugin._reward_notice_targets = lambda **kwargs: ([("tier", "成行礼", [OWNER])], [])
        context.sent.clear()
        await plugin._run_reminders()

        sent = sent_to(context, GROUP_A)
        assert len(sent) == 1
        assert OWNER in mentions(module, sent[0])
        assert "尚未领取" in texts(module, sent[0])
        assert not has_card(module, sent[0])

    asyncio.run(scenario())


def test_muted_group_still_sends_invalid_credential_notice(tmp_path, monkeypatch):
    """关闭签到提醒只停 @ 与卡片，凭证失效提示照常。"""
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER)})

    async def scenario():
        team = await create(plugin)
        plugin.store.set_checkin_muted(PLATFORM, GROUP_A, True)
        plugin.credentials.mark_invalid(OWNER)
        plugin.store.mark_credential_invalid(team["team_id"], OWNER)
        context.sent.clear()
        await plugin._run_reminders()

        sent = sent_to(context, GROUP_A)
        assert len(sent) == 1
        assert "活动凭证已失效" in texts(module, sent[0])
        assert mentions(module, sent[0]) == [OWNER]
        # 只承载失效提示时不附状态卡片。
        assert not has_card(module, sent[0])
        assert plugin.store.get_team(team["team_id"])["pending_invalid_owners"] == []

    asyncio.run(scenario())


def test_mute_does_not_touch_auto_claim(tmp_path, monkeypatch):
    """自动领取完全不受影响：提醒时刻与领取时刻的推算都不变。"""
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER)})

    async def scenario():
        await create(plugin)
        settings_before = dict(plugin.store.settings)
        plugin.store.set_checkin_muted(PLATFORM, GROUP_A, True)
        settings_after = dict(plugin.store.settings)

        # 只多了一个开关字段，其余排程设置逐字段相同。
        before = {k: v for k, v in settings_before.items() if k != "muted_checkin_groups"}
        after = {k: v for k, v in settings_after.items() if k != "muted_checkin_groups"}
        assert before == after
        assert settings_after["reminder_times"] == settings_before["reminder_times"]
        assert settings_after["claim_times"] == settings_before["claim_times"]
        assert settings_after["claim_time_source"] == settings_before["claim_time_source"]

    asyncio.run(scenario())


# ------------------------------------------------------------------ 面板接口


def test_panel_exposes_checkin_muted_per_group(tmp_path, monkeypatch):
    module, plugin, _, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"

    async def scenario():
        await create(plugin)
        plugin.store.set_checkin_muted(PLATFORM, GROUP_A, True)
        data = (await plugin.panel_notifications())[1]

        rows = {row["group_id"]: row for row in data["groups"]}
        assert rows[GROUP_A]["checkin_muted"] is True
        assert rows[GROUP_B]["checkin_muted"] is False
        assert data["muted_checkin_groups"] == [
            {"platform_id": PLATFORM, "group_id": GROUP_A, "group_name": "测试群"}
        ]

    asyncio.run(scenario())


def test_panel_group_checkin_endpoint_toggles(tmp_path, monkeypatch):
    module, plugin, _, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    module.request.username = "admin"

    async def scenario():
        await create(plugin)
        module.request.body = {
            "platform_id": PLATFORM,
            "group_id": GROUP_A,
            "muted": True,
        }
        res = await plugin.panel_group_checkin()
        assert res[0] == "json"
        assert res[1]["checkin_muted"] is True
        assert plugin.store.checkin_muted(PLATFORM, GROUP_A) is True

        module.request.body = {
            "platform_id": PLATFORM,
            "group_id": GROUP_A,
            "muted": False,
        }
        res = await plugin.panel_group_checkin()
        assert res[0] == "json"
        assert res[1]["checkin_muted"] is False
        assert plugin.store.checkin_muted(PLATFORM, GROUP_A) is False

    asyncio.run(scenario())


def test_panel_group_checkin_endpoint_validates_payload(tmp_path, monkeypatch):
    module, plugin, _, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    module.request.username = "admin"

    async def scenario():
        await create(plugin)
        cases = [
            ({"platform_id": PLATFORM, "group_id": "", "muted": True}, "请指定群"),
            ({"platform_id": PLATFORM, "group_id": GROUP_A, "muted": "yes"}, "布尔"),
        ]
        for payload, hint in cases:
            module.request.body = payload
            res = await plugin.panel_group_checkin()
            assert res[0] == "error" and res[2] == 400
            assert hint in res[1]

        # 未绑定的群被拒绝。
        module.request.body = {
            "platform_id": PLATFORM,
            "group_id": GROUP_B,
            "muted": True,
        }
        res = await plugin.panel_group_checkin()
        assert res[0] == "error" and res[2] == 400
        assert "已绑定" in res[1]

    asyncio.run(scenario())
