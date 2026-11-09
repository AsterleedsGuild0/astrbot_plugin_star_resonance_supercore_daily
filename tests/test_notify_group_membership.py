"""#43：通知页「按群」必须核对成员真的在该群内，写入侧也要拦住跨群订阅。

回归的是一条会骗人的数据：面板把 A 群的人列进 B 群的成员表，还会说他
「会被 @」，并且允许把这个订阅真的存下来。投递侧本来就会按真实名单过滤，
所以问题不在乱 @ 人，而在于面板显示与存储都和事实不符。
"""

from __future__ import annotations

import asyncio
import types

from test_server_team_flow import CAPTAIN, OWNER, create, setup

PLATFORM = "aiocqhttp"
OTHER = "aiocqhttp_2"
GROUP_A = "123456"
GROUP_B = "654321"
GROUP_C = "777777"


def bind(plugin, *group_ids, platform=PLATFORM):
    plugin.store.update_settings(
        {
            "bindings": [
                {"platform_id": platform, "group_id": group_id}
                for group_id in group_ids
            ]
        }
    )


def members(*qqs):
    return [{"user_id": qq, "card": f"示例{qq}"} for qq in ("42", *qqs)]


def set_group_members(plugin, members_by_group, *, fail=()):
    """给每个群一份独立成员名单；`fail` 里的群模拟 OneBot 读取失败。"""
    bot = plugin.context.get_platform_inst(PLATFORM).bot
    base = list(bot.members)
    lookup = dict(members_by_group)
    failing = {str(group_id) for group_id in fail}

    async def call_action(action, **kwargs):
        if action == "get_group_member_list":
            group_id = str(kwargs.get("group_id"))
            if group_id in failing:
                raise RuntimeError("member list unavailable")
            return lookup.get(group_id, base)
        if action == "get_login_info":
            return {"user_id": 42, "nickname": "签到机器人"}
        if action == "get_group_list":
            return [
                {"group_id": int(group_id), "group_name": f"群{group_id}"}
                for group_id in (GROUP_A, GROUP_B, GROUP_C)
            ]
        if action == "get_group_info":
            return {"group_id": int(kwargs.get("group_id")), "group_name": "群"}
        if action == "get_friend_list":
            return bot.friends
        raise AssertionError(action)

    bot.call_action = call_action


def groups_by_id(payload):
    return {row["group_id"]: row for row in payload["groups"]}


def member_qqs(group):
    return {row["qq"] for row in group["members"]}


# ------------------------------------------------------------------ 按群视图


def test_group_view_hides_members_who_are_not_in_that_group(tmp_path, monkeypatch):
    """CAPTAIN 只在群 A：他不该出现在群 B 的成员列表里。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"
    set_group_members(
        plugin,
        {
            GROUP_A: members(OWNER, CAPTAIN),
            GROUP_B: members(OWNER),
        },
    )

    async def scenario():
        await create(plugin)
        payload = (await plugin.panel_notifications())[1]
        groups = groups_by_id(payload)

        assert member_qqs(groups[GROUP_A]) == {OWNER, CAPTAIN}
        # 群 B 里没有 CAPTAIN，所以他不能作为「可以在这里 @ 他」的候选人出现。
        assert member_qqs(groups[GROUP_B]) == {OWNER}
        assert groups[GROUP_B]["members_known"] is True

    asyncio.run(scenario())


def test_group_view_does_not_list_people_from_another_platform(tmp_path, monkeypatch):
    """两个 Bot 各自有群：Bot1 的队员不该出现在 Bot2 的群卡片里。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    # 两个 Bot 的群同时绑定：同一个人只可能在其中一个 Bot 的群里。
    plugin.store.update_settings(
        {
            "bindings": [
                {"platform_id": PLATFORM, "group_id": GROUP_A},
                {"platform_id": OTHER, "group_id": GROUP_C},
            ]
        }
    )
    module.request.username = "admin"
    context.platform_manager.platform_insts.append(
        types.SimpleNamespace(
            bot=context.get_platform_inst(PLATFORM).bot,
            meta=lambda: types.SimpleNamespace(name="aiocqhttp", id=OTHER),
            status=types.SimpleNamespace(value="connected"),
        )
    )

    async def scenario():
        await create(plugin)
        # 另一个 Bot 下的一份额外设置，群成员名单里没有他。
        plugin.store.update_user_settings(
            OTHER,
            "990000777",
            notify_groups=[{"platform_id": OTHER, "group_id": GROUP_C}],
        )
        payload = (await plugin.panel_notifications())[1]
        groups = groups_by_id(payload)
        assert member_qqs(groups[GROUP_A]) == {OWNER, CAPTAIN}
        # 跨平台的人不会串到另一个 Bot 的群卡片里。
        assert "990000777" not in member_qqs(groups[GROUP_C])
        assert groups[GROUP_C]["members_known"] is True

    asyncio.run(scenario())


def test_group_view_reports_unknown_membership_instead_of_listing_everyone(
    tmp_path, monkeypatch
):
    """名单读不到时不能说「谁都在」，也不能说「群里没人」。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"
    set_group_members(
        plugin,
        {
            GROUP_A: members(OWNER, CAPTAIN),
            GROUP_B: members(OWNER, CAPTAIN),
        },
        fail=(GROUP_B,),
    )

    async def scenario():
        await create(plugin)
        payload = (await plugin.panel_notifications())[1]
        groups = groups_by_id(payload)

        assert groups[GROUP_A]["members_known"] is True
        assert member_qqs(groups[GROUP_A]) == {OWNER, CAPTAIN}
        # 未知：标记出来，且不猜成员是谁。
        assert groups[GROUP_B]["members_known"] is False
        assert groups[GROUP_B]["members"] == []

    asyncio.run(scenario())


def test_subscriber_count_ignores_stale_subscriptions(tmp_path, monkeypatch):
    """人已退群时旧订阅仍然存在：计数与成员表都不能把它算成「会收到」。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"
    set_group_members(
        plugin,
        {
            GROUP_A: members(OWNER, CAPTAIN),
            GROUP_B: members(OWNER),
        },
    )

    async def scenario():
        await create(plugin)
        # 模拟老数据：CAPTAIN 有一条群 B 订阅，但他已经不在群 B。
        plugin.store.update_user_settings(
            PLATFORM,
            CAPTAIN,
            notify_groups=[
                {"platform_id": PLATFORM, "group_id": GROUP_A},
                {"platform_id": PLATFORM, "group_id": GROUP_B},
            ],
        )
        payload = (await plugin.panel_notifications())[1]
        groups = groups_by_id(payload)

        assert groups[GROUP_B]["subscriber_count"] == 0
        assert groups[GROUP_B]["stale_subscribers"] == [CAPTAIN]
        assert CAPTAIN not in member_qqs(groups[GROUP_B])
        # 群 A 里的订阅是有效的，不受影响。
        assert groups[GROUP_A]["stale_subscribers"] == []
        assert CAPTAIN in member_qqs(groups[GROUP_A])

    asyncio.run(scenario())


def test_person_preview_reports_only_confirmed_memberships_for_each_platform(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    plugin.store.update_settings(
        {
            "bindings": [
                {"platform_id": PLATFORM, "group_id": GROUP_A},
                {"platform_id": PLATFORM, "group_id": GROUP_B},
                {"platform_id": PLATFORM, "group_id": GROUP_C},
                {"platform_id": OTHER, "group_id": GROUP_A},
            ]
        }
    )
    module.request.username = "admin"
    settings_only = "990000999"
    personal = "990000707"
    set_group_members(
        plugin,
        {
            GROUP_A: members(OWNER, CAPTAIN),
            GROUP_B: members(OWNER, settings_only, personal),
            GROUP_C: members(OWNER, CAPTAIN),
        },
        fail=(GROUP_C,),
    )
    context.platform_manager.platform_insts.append(
        types.SimpleNamespace(
            bot=context.get_platform_inst(PLATFORM).bot,
            meta=lambda: types.SimpleNamespace(name="aiocqhttp", id=OTHER),
            status=types.SimpleNamespace(value="connected"),
        )
    )

    async def scenario():
        await create(plugin)
        plugin.store.update_user_settings(
            PLATFORM,
            CAPTAIN,
            notify_groups=[{"platform_id": PLATFORM, "group_id": GROUP_B}],
        )
        plugin.store.update_user_settings(PLATFORM, settings_only, workday_dnd=True)
        plugin.store.update_user_settings(OTHER, settings_only, workday_dnd=True)
        plugin.credentials.save(
            personal,
            {
                "T-OPENID": "fictional-openid-" + personal,
                "T-ACCESS-TOKEN": "fictional-token-" + personal,
                "T-APPID": "101813972",
                "T-ACCOUNT-TYPE": "qc",
            },
            verified=True,
            consent_at="2026-11-01T00:00:00+08:00",
            team_id=9999,
            initiator_qq=personal,
            origin_platform_id=PLATFORM,
            origin_group_id=GROUP_B,
        )
        payload = (await plugin.panel_notifications())[1]
        people = {(row["platform_id"], row["qq"]): row for row in payload["people"]}
        captain = people[(PLATFORM, CAPTAIN)]
        # 旧订阅不能作为成员资格；名单未知也不能猜测成员关系。
        assert captain["member_group_ids"] == [GROUP_A]
        assert captain["notify_groups"] == [{"platform_id": PLATFORM, "group_id": GROUP_B}]
        # 只有个人设置、未列入群视图的成员也要按真实名单判断。
        settings_person = people[(PLATFORM, settings_only)]
        assert settings_person["source"] == "settings-only"
        assert settings_person["member_group_ids"] == [GROUP_B]
        assert people[(PLATFORM, personal)]["source"] == "personal"
        assert people[(PLATFORM, personal)]["member_group_ids"] == [GROUP_B]
        groups = {(row["platform_id"], row["group_id"]): row for row in payload["groups"]}
        assert settings_only not in member_qqs(groups[(PLATFORM, GROUP_B)])
        assert groups[(PLATFORM, GROUP_C)]["members_known"] is False
        # 同一个 QQ 在另一个平台下只绑定了群 A，不能借用本平台群 B 的成员资格。
        assert people[(OTHER, settings_only)]["member_group_ids"] == []

    asyncio.run(scenario())


# ------------------------------------------------------------------ 写入侧


def test_toggle_group_subscription_rejects_member_outside_group(
    tmp_path, monkeypatch
):
    """给不在群里的人勾选「在本群 @ 他」必须被拒绝，且不落盘。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"
    set_group_members(
        plugin,
        {
            GROUP_A: members(OWNER, CAPTAIN),
            GROUP_B: members(OWNER),
        },
    )

    async def scenario():
        await create(plugin)
        module.request.body = {
            "target": "group",
            "platform_id": PLATFORM,
            "group_id": GROUP_B,
            "qq": CAPTAIN,
            "action": "join",
        }
        res = await plugin.panel_notification_queue()
        assert res[0] == "error" and res[2] == 400
        assert "不在群" in res[1]
        assert plugin.store.notify_groups(PLATFORM, CAPTAIN) is None

        # 同一份请求换成真的在群 B 里的人则成功。
        module.request.body["qq"] = OWNER
        res = await plugin.panel_notification_queue()
        assert res[0] == "json"
        assert res[1]["subscribed"] is True

    asyncio.run(scenario())


def test_toggle_group_subscription_allows_leaving_a_group_you_left(
    tmp_path, monkeypatch
):
    """人已经退群时仍要能取消订阅，否则那条无效订阅永远清不掉。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"
    set_group_members(
        plugin,
        {
            GROUP_A: members(OWNER, CAPTAIN),
            GROUP_B: members(OWNER),
        },
    )

    async def scenario():
        await create(plugin)
        plugin.store.update_user_settings(
            PLATFORM,
            CAPTAIN,
            notify_groups=[
                {"platform_id": PLATFORM, "group_id": GROUP_A},
                {"platform_id": PLATFORM, "group_id": GROUP_B},
            ],
        )
        module.request.body = {
            "target": "group",
            "platform_id": PLATFORM,
            "group_id": GROUP_B,
            "qq": CAPTAIN,
            "action": "leave",
        }
        res = await plugin.panel_notification_queue()
        assert res[0] == "json"
        assert res[1]["subscribed"] is False
        assert plugin.store.notify_groups(PLATFORM, CAPTAIN) == [
            {"platform_id": PLATFORM, "group_id": GROUP_A}
        ]

    asyncio.run(scenario())


def test_user_settings_rejects_new_group_where_member_is_absent(
    tmp_path, monkeypatch
):
    """按成员视图保存通知群时，新加进来的群也要校验成员身份。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"
    set_group_members(
        plugin,
        {
            GROUP_A: members(OWNER, CAPTAIN),
            GROUP_B: members(OWNER),
        },
    )

    async def scenario():
        await create(plugin)
        module.request.body = {
            "platform_id": PLATFORM,
            "qq": CAPTAIN,
            "notify_groups": [
                {"platform_id": PLATFORM, "group_id": GROUP_A},
                {"platform_id": PLATFORM, "group_id": GROUP_B},
            ],
        }
        res = await plugin.panel_user_settings()
        assert res[0] == "error" and res[2] == 400
        assert "不在群" in res[1]
        assert plugin.store.notify_groups(PLATFORM, CAPTAIN) is None

        # 只订阅自己所在的群则成功。
        module.request.body["notify_groups"] = [
            {"platform_id": PLATFORM, "group_id": GROUP_A}
        ]
        res = await plugin.panel_user_settings()
        assert res[0] == "json"
        assert plugin.store.notify_groups(PLATFORM, CAPTAIN) == [
            {"platform_id": PLATFORM, "group_id": GROUP_A}
        ]

    asyncio.run(scenario())


def test_user_settings_allows_resaving_a_stale_subscription(tmp_path, monkeypatch):
    """老数据里的无效订阅不能把人锁死：重存同一份设置要能通过。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"
    set_group_members(
        plugin,
        {
            GROUP_A: members(OWNER, CAPTAIN),
            GROUP_B: members(OWNER),
        },
    )

    async def scenario():
        await create(plugin)
        # CAPTAIN 已不在群 B，但历史上存过这条订阅。
        plugin.store.update_user_settings(
            PLATFORM,
            CAPTAIN,
            notify_groups=[{"platform_id": PLATFORM, "group_id": GROUP_B}],
        )
        # 只改时段、原样带回那份旧订阅：不该被成员校验挡住。
        module.request.body = {
            "platform_id": PLATFORM,
            "qq": CAPTAIN,
            "reminder_windows": "18:00-24:00",
            "notify_groups": [{"platform_id": PLATFORM, "group_id": GROUP_B}],
        }
        res = await plugin.panel_user_settings()
        assert res[0] == "json"
        assert res[1]["reminder_windows"] == ["18:00-24:00"]

        # 也可以顺手把这条无效订阅去掉。
        module.request.body = {
            "platform_id": PLATFORM,
            "qq": CAPTAIN,
            "notify_groups": [],
        }
        res = await plugin.panel_user_settings()
        assert res[0] == "json"
        assert plugin.store.notify_groups(PLATFORM, CAPTAIN) == []

    asyncio.run(scenario())


def test_writes_are_allowed_when_member_list_is_unavailable(tmp_path, monkeypatch):
    """OneBot 临时读不到名单时不拦写入：否则故障期间完全没法调整设置。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"
    set_group_members(
        plugin,
        {
            GROUP_A: members(OWNER, CAPTAIN),
            GROUP_B: members(OWNER, CAPTAIN),
        },
        fail=(GROUP_B,),
    )

    async def scenario():
        await create(plugin)
        module.request.body = {
            "target": "group",
            "platform_id": PLATFORM,
            "group_id": GROUP_B,
            "qq": CAPTAIN,
            "action": "join",
        }
        res = await plugin.panel_notification_queue()
        assert res[0] == "json"
        assert res[1]["subscribed"] is True

    asyncio.run(scenario())
