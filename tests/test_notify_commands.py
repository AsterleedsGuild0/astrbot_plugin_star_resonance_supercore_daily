"""#25 群内命令「在此通知 / 此处不通知 / 通知卡片」与对应候选扩大。"""

from __future__ import annotations

import asyncio

from test_plugin_smoke import FakeEvent
from test_server_team_flow import (
    CAPTAIN,
    CROSS,
    OWNER,
    collect,
    create,
    setup,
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
    """按群返回不同成员名单；未列出的群沿用原名单。"""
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


def event(sender=OWNER, group_id=GROUP_A, text=""):
    return FakeEvent(sender=sender, group_id=group_id, text=text)


def reply(result):
    assert result and result[0].payload[0] == "plain"
    return result[0].payload[1]


def subscribed(plugin, qq, platform=PLATFORM):
    return plugin.store.notify_groups(platform, qq)


def test_notify_here_adds_current_group(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_group_members(plugin, {GROUP_A: members(OWNER), GROUP_B: members(OWNER)})

    async def scenario():
        await create(plugin)
        out = reply(await collect(plugin.cmd_notify_here(event(group_id=GROUP_B))))
        assert "已把本群加入你的通知群" in out
        assert subscribed(plugin, OWNER) == [
            {"platform_id": PLATFORM, "group_id": GROUP_A},
            {"platform_id": PLATFORM, "group_id": GROUP_B},
        ]

    asyncio.run(scenario())


def test_notify_here_is_idempotent(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)

    async def scenario():
        await create(plugin)
        out = reply(await collect(plugin.cmd_notify_here(event())))
        assert "本群已在你的通知群里" in out
        # 默认值只在投递时计算，不落盘；重复订阅不会写入冗余数据。
        assert subscribed(plugin, OWNER) is None

    asyncio.run(scenario())


def test_notify_here_off_removes_registration_group(tmp_path, monkeypatch):
    """在登记群发送也有效：移出后默认订阅随之失效。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)

    async def scenario():
        await create(plugin)
        out = reply(await collect(plugin.cmd_notify_here_off(event())))
        assert "一个通知群都没有订阅" in out
        assert subscribed(plugin, OWNER) == []

    asyncio.run(scenario())


def test_notify_here_off_keeps_other_groups(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_group_members(plugin, {GROUP_A: members(OWNER), GROUP_B: members(OWNER)})

    async def scenario():
        await create(plugin)
        await collect(plugin.cmd_notify_here(event(group_id=GROUP_B)))
        out = reply(
            await collect(plugin.cmd_notify_here_off(event(group_id=GROUP_A)))
        )
        assert "已把本群移出你的通知群" in out
        assert subscribed(plugin, OWNER) == [
            {"platform_id": PLATFORM, "group_id": GROUP_B}
        ]

    asyncio.run(scenario())


def test_notify_card_switch_defaults_off_and_toggles(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)

    async def scenario():
        await create(plugin)
        out = reply(await collect(plugin.cmd_notify_card(event())))
        assert "已关闭" in out
        assert "不改变登记群设置" in out
        assert "始终附卡片" not in out
        out = reply(await collect(plugin.cmd_notify_card(event(), action="开")))
        assert "已开启通知卡片" in out
        assert plugin.store.notify_card_enabled(PLATFORM, OWNER) is True
        out = reply(await collect(plugin.cmd_notify_card(event(), action="关")))
        assert "已关闭通知卡片" in out
        assert plugin.store.notify_card_enabled(PLATFORM, OWNER) is False
        out = reply(await collect(plugin.cmd_notify_card(event(), action="乱写")))
        assert "用法" in out

    asyncio.run(scenario())


def test_unbound_group_is_silent(tmp_path, monkeypatch):
    """未绑定群：命令不响应（过滤器已挡住，处理器自己也再校验一次）。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)

    async def scenario():
        await create(plugin)
        assert await collect(plugin.cmd_notify_here(event(group_id="999999"))) == []
        assert subscribed(plugin, OWNER) is None

    asyncio.run(scenario())


def test_other_bot_group_is_rejected(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    # 绑定到另一个平台实例，当前 Bot 实例无法识别。
    plugin.store.update_settings(
        {
            "bindings": [
                {"platform_id": PLATFORM, "group_id": GROUP_A},
                {"platform_id": "other-bot", "group_id": GROUP_B},
            ]
        }
    )

    async def scenario():
        await create(plugin)
        ev = FakeEvent(sender=OWNER, group_id=GROUP_B, text="")
        ev.get_platform_id = lambda: "other-bot"
        out = reply(await collect(plugin.cmd_notify_here(ev)))
        assert "不属于已绑定的 Bot" in out

    asyncio.run(scenario())


def test_stranger_without_credential_is_asked_to_log_in(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)

    async def scenario():
        await create(plugin)
        out = reply(
            await collect(plugin.cmd_notify_here(event(sender="990000404")))
        )
        assert "登录" in out

    asyncio.run(scenario())


def test_credential_owner_mapping_requires_member_mapped_to_sender(
    tmp_path, monkeypatch
):
    """小号场景：凭证所有者是活动队员，但该队员对应的是别人时不能谎报成功。

    订阅按 `reminder_qq` 投递，若此人没被对应到发送者本人，写进去的订阅
    永远不会生效，所以要明确拒绝（review 缺陷 A 的回归）。
    """
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    set_group_members(plugin, {GROUP_A: members(OWNER, CROSS)})

    async def scenario():
        team = await create(plugin)
        # OWNER 的凭证由 CROSS 发起扫码（凭证所有者仍是 OWNER）。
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
            origin_group_id=GROUP_A,
            role=record.get("role"),
        )
        out = reply(await collect(plugin.cmd_notify_here(event(sender=CROSS))))
        assert "已对应到别的群成员" in out
        assert subscribed(plugin, CROSS) is None

        # 管理员把该活动队员对应到 CROSS 之后，同一命令才生效（群 A 是默认值）。
        plugin.store.map_member(
            team["team_id"], "11", CROSS, members(OWNER, CROSS)
        )
        out = reply(await collect(plugin.cmd_notify_here(event(sender=CROSS))))
        assert "本群已在你的通知群里" in out
        # 默认值不落盘，所以这里仍是 None（投递时按默认值算出「订阅群 A」）。
        assert subscribed(plugin, CROSS) is None

    asyncio.run(scenario())


def test_mapping_candidates_include_other_bound_groups(tmp_path, monkeypatch):
    """对应候选扩大到同一 Bot 所有已绑定群的成员。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    outsider = "990000505"
    set_group_members(
        plugin,
        {GROUP_A: members(OWNER, CAPTAIN), GROUP_B: members(OWNER, outsider)},
    )

    async def scenario():
        team = await create(plugin)
        ev = FakeEvent(
            sender=OWNER,
            group_id=GROUP_A,
            message=[module.Comp.At(qq=outsider)],
        )
        # 序号 2 是「示例远帆」（uid=CAPTAIN 在群 A，未对应）；改用序号 3（wx 队员）以避开占用。
        out = reply(await collect(plugin.cmd_map_member(ev, 3)))
        assert "已对应并加入提醒队列" in out
        mapped = plugin.store.get_team(team["team_id"])["activity_members"]["33"]
        assert mapped["reminder_qq"] == outsider

    asyncio.run(scenario())


def test_mapping_rejects_qq_outside_all_bound_groups(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_group_members(
        plugin,
        {GROUP_A: members(OWNER), GROUP_B: members(OWNER)},
    )

    async def scenario():
        await create(plugin)
        ev = FakeEvent(
            sender=OWNER,
            group_id=GROUP_A,
            message=[module.Comp.At(qq="990000606")],
        )
        out = reply(await collect(plugin.cmd_map_member(ev, 3)))
        assert "只能对应已绑定群的成员" in out

    asyncio.run(scenario())
