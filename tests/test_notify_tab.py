"""#40 管理页「通知」页签接口：只读快照与提醒队列写入。"""

from __future__ import annotations

import asyncio

from test_server_team_flow import CAPTAIN, CROSS, OWNER, create, setup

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


def people_by_qq(payload, qq):
    return next(row for row in payload["people"] if row["qq"] == qq)


def test_panel_notifications_requires_dashboard_login(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    module.request.username = None
    module.request.body = {"team_id": "x", "qq": "1001", "action": "join"}

    async def scenario():
        res = await plugin.panel_notifications()
        assert res[0] == "error" and res[2] == 401
        res = await plugin.panel_notification_queue()
        assert res[0] == "error" and res[2] == 401

    asyncio.run(scenario())


def test_panel_notifications_reports_schedule_switches_and_kinds(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"

    async def scenario():
        await create(plugin)
        payload = (await plugin.panel_notifications())[1]

        # 定时：与 overview 同一套派生值，通知页只读展示。
        schedule = payload["schedule"]
        assert schedule["reminder_times"] == ["10:00", "17:00", "21:00"]
        assert schedule["claim_times"] == ["09:50", "16:50", "20:50"]
        assert schedule["next_reminder"] and schedule["next_claim"]
        assert "monthly_summary_time" not in schedule
        assert schedule["month_end_reset_time"] == "23:59"
        assert schedule["activity_link_check_times"] == ["12:00", "18:00"]
        assert schedule["card_theme"] == "light"
        assert schedule["activity_url_set"] is True

        assert payload["switches"] == {"notify_link_missing": True}
        groups = [item["id"] for item in payload["person_groups"]]
        assert groups == ["queue", "delivery", "quiet", "failure", "kinds"]
        assert all(item["label"] and item["note"] for item in payload["person_groups"])
        assert any(item["id"] == "checkin_success" for item in payload["kinds"])
        assert all(item["id"] != "monthly_summary" for item in payload["kinds"])

        plugin.store.update_settings({"notify_link_missing": False})
        payload = (await plugin.panel_notifications())[1]
        assert payload["switches"]["notify_link_missing"] is False

    asyncio.run(scenario())


def test_panel_notifications_lists_groups_people_and_commands(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"

    async def scenario():
        team = await create(plugin)
        payload = (await plugin.panel_notifications())[1]

        groups = {row["group_id"]: row for row in payload["groups"]}
        assert set(groups) == {GROUP_A, GROUP_B}
        # 小队登记在群 A：只有群 A 发完整提醒。
        assert groups[GROUP_A]["full_delivery"] is True
        assert groups[GROUP_A]["team_count"] == 1
        assert groups[GROUP_B]["full_delivery"] is False
        assert groups[GROUP_B]["team_count"] == 0

        # 队员默认只订阅登记群，副群订阅者为 0。
        assert groups[GROUP_A]["subscriber_count"] >= 1
        assert groups[GROUP_B]["subscriber_count"] == 0

        owner = people_by_qq(payload, OWNER)
        assert owner["source"] == "team"
        assert owner["notify_groups"] is None
        # 未显式设置时按默认值回显：仍在队列里 → 订阅登记群。
        assert owner["effective_groups"] == [
            {"platform_id": PLATFORM, "group_id": GROUP_A}
        ]
        assert owner["teams"][0]["in_queue"] is True
        assert owner["teams"][0]["opted_out"] is False
        assert owner["teams"][0]["team_id"] == team["team_id"]

        # 显式订阅副群后，副群订阅者计数随之变化；另一名队员仍按默认订阅登记群。
        plugin.store.update_user_settings(
            PLATFORM,
            OWNER,
            notify_groups=[{"platform_id": PLATFORM, "group_id": GROUP_B}],
            notify_card=True,
        )
        payload = (await plugin.panel_notifications())[1]
        groups = {row["group_id"]: row for row in payload["groups"]}
        assert groups[GROUP_A]["subscriber_count"] == 1
        assert groups[GROUP_B]["subscriber_count"] == 1
        assert groups[GROUP_B]["card_count"] == 1
        owner = people_by_qq(payload, OWNER)
        assert owner["notify_groups"] == [
            {"platform_id": PLATFORM, "group_id": GROUP_B}
        ]
        assert owner["notify_card"] is True

        # 命令对照表已移除，接口不再下发 commands。
        assert "commands" not in payload

    asyncio.run(scenario())


def test_panel_notifications_group_view_lists_member_subscription_state(
    tmp_path, monkeypatch
):
    """群视图要能一眼看出「这个群会 @ 谁」，并直接勾选。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"

    async def scenario():
        await create(plugin)
        payload = (await plugin.panel_notifications())[1]
        groups = {row["group_id"]: row for row in payload["groups"]}

        # 登记群里两名队员默认都已订阅、都在队列中。
        members = {row["qq"]: row for row in groups[GROUP_A]["members"]}
        assert set(members) == {OWNER, CAPTAIN}
        assert all(row["subscribed"] for row in members.values())
        assert all(row["in_queue"] for row in members.values())

        # 副群没有任何人订阅本群，但成员仍列出，便于直接勾选。
        members_b = {row["qq"]: row for row in groups[GROUP_B]["members"]}
        assert set(members_b) == {OWNER, CAPTAIN}
        assert not any(row["subscribed"] for row in members_b.values())
        # 队列状态是按人的，与当前群无关。
        assert all(row["in_queue"] for row in members_b.values())

        # 退出提醒队列后，群视图里 in_queue 变 false，但订阅关系不变。
        team = plugin.store.teams()[0]
        plugin.store.leave_team(team["team_id"], CAPTAIN)
        payload = (await plugin.panel_notifications())[1]
        groups = {row["group_id"]: row for row in payload["groups"]}
        members = {row["qq"]: row for row in groups[GROUP_A]["members"]}
        assert members[CAPTAIN]["in_queue"] is False

    asyncio.run(scenario())


def test_panel_notifications_labels_people_with_group_card_for_search(
    tmp_path, monkeypatch
):
    """管理页要能按昵称搜人，所以每个人都要带上可读的显示名。

    显示名优先用群名片（setup 里给的「示例群松果」），读不到群名片时回落到
    凭证里的昵称，最后才回落到 QQ 本身。
    """
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"

    async def scenario():
        await create(plugin)
        payload = (await plugin.panel_notifications())[1]

        owner = people_by_qq(payload, OWNER)
        assert owner["label"] == "示例群松果"

        # 只有个人凭证、不在任何绑定群里的成员：用凭证昵称，不再只有一串 QQ。
        plugin.credentials.save(
            "990000707",
            {
                "T-OPENID": "fictional-openid-personal",
                "T-ACCESS-TOKEN": "fictional-token-personal",
                "T-APPID": "101813972",
                "T-ACCOUNT-TYPE": "qc",
            },
            verified=True,
            consent_at="2026-11-01T00:00:00+08:00",
            team_id=9999,
            team_name="独立小队",
            initiator_qq="990000707",
            origin_platform_id=PLATFORM,
            origin_group_id=GROUP_A,
            nickname="个人昵称",
        )
        payload = (await plugin.panel_notifications())[1]
        personal = people_by_qq(payload, "990000707")
        assert personal["source"] == "personal"
        assert personal["label"] == "个人昵称"

    asyncio.run(scenario())


def test_panel_notification_queue_toggles_group_subscription(tmp_path, monkeypatch):
    """群视图的勾选走 target=group，与「在此通知 / 此处不通知」同一份存储。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"

    async def scenario():
        await create(plugin)
        # OWNER 从未设置过 notify_groups：勾选副群时应保留默认的登记群订阅。
        module.request.body = {
            "target": "group",
            "platform_id": PLATFORM,
            "group_id": GROUP_B,
            "qq": OWNER,
            "action": "join",
        }
        res = await plugin.panel_notification_queue()
        assert res[0] == "json"
        assert res[1]["subscribed"] is True
        assert plugin.store.notify_groups(PLATFORM, OWNER) == [
            {"platform_id": PLATFORM, "group_id": GROUP_A},
            {"platform_id": PLATFORM, "group_id": GROUP_B},
        ]

        module.request.body = {
            "target": "group",
            "platform_id": PLATFORM,
            "group_id": GROUP_B,
            "qq": OWNER,
            "action": "leave",
        }
        res = await plugin.panel_notification_queue()
        assert res[1]["subscribed"] is False
        assert plugin.store.notify_groups(PLATFORM, OWNER) == [
            {"platform_id": PLATFORM, "group_id": GROUP_A}
        ]

        # 未绑定的群仍然拒绝。
        module.request.body = {
            "target": "group",
            "platform_id": PLATFORM,
            "group_id": "999999",
            "qq": OWNER,
            "action": "join",
        }
        res = await plugin.panel_notification_queue()
        assert res[0] == "error" and res[2] == 400
        assert "已绑定的群" in res[1]

        # target 只接受 team / group。
        module.request.body = {
            "target": "everything",
            "qq": OWNER,
            "action": "join",
        }
        res = await plugin.panel_notification_queue()
        assert res[0] == "error" and res[2] == 400

    asyncio.run(scenario())


def test_panel_notifications_marks_opted_out_members(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    module.request.username = "admin"

    async def scenario():
        team = await create(plugin)
        plugin.store.join_team(team["team_id"], CAPTAIN)
        plugin.store.leave_team(team["team_id"], CAPTAIN)

        payload = (await plugin.panel_notifications())[1]
        row = people_by_qq(payload, CAPTAIN)
        assert row["teams"][0]["in_queue"] is False
        assert row["teams"][0]["opted_out"] is True
        # 退出队列后默认值变成「一个都不订阅」。
        assert row["effective_groups"] == []

    asyncio.run(scenario())


def test_panel_notification_queue_joins_and_leaves(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    module.request.username = "admin"

    async def scenario():
        team = await create(plugin)
        module.request.body = {
            "team_id": team["team_id"],
            "qq": CAPTAIN,
            "action": "join",
        }
        res = await plugin.panel_notification_queue()
        assert res[0] == "json"
        assert res[1]["in_queue"] is True
        assert res[1]["opted_out"] is False
        assert CAPTAIN in plugin.store.get_team(team["team_id"])["members"]

        module.request.body = {
            "team_id": team["team_id"],
            "qq": CAPTAIN,
            "action": "leave",
        }
        res = await plugin.panel_notification_queue()
        assert res[1]["in_queue"] is False
        assert res[1]["opted_out"] is True
        updated = plugin.store.get_team(team["team_id"])
        assert CAPTAIN not in updated["members"]
        assert CAPTAIN in updated["opted_out"]

    asyncio.run(scenario())


def test_panel_notification_queue_rejects_bad_input(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    module.request.username = "admin"

    async def scenario():
        team = await create(plugin)

        module.request.body = {"qq": CAPTAIN, "action": "join"}
        res = await plugin.panel_notification_queue()
        assert res[0] == "error" and res[2] == 400

        module.request.body = {"team_id": team["team_id"], "qq": "abc", "action": "join"}
        res = await plugin.panel_notification_queue()
        assert res[0] == "error" and res[2] == 400

        module.request.body = {
            "team_id": team["team_id"],
            "qq": CAPTAIN,
            "action": "kick",
        }
        res = await plugin.panel_notification_queue()
        assert res[0] == "error" and res[2] == 400

        module.request.body = {"team_id": "nope", "qq": CAPTAIN, "action": "join"}
        res = await plugin.panel_notification_queue()
        assert res[0] == "error" and res[2] == 404

        # 最后一名队员退出要走「解散」，与群命令同一条约束。
        solo = plugin.store.create_team(
            umo=f"{PLATFORM}:GroupMessage:{GROUP_A}",
            platform_id=PLATFORM,
            group_id=GROUP_A,
            registrant=CROSS,
            name="单人小队",
        )
        module.request.body = {
            "team_id": solo["team_id"],
            "qq": CROSS,
            "action": "leave",
        }
        res = await plugin.panel_notification_queue()
        assert res[0] == "error" and res[2] == 400
        assert "解散" in res[1]

    asyncio.run(scenario())


def test_panel_notification_queue_rejects_duplicate_team_membership(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"

    async def scenario():
        # 手动小队不走「先对应活动队员」的门禁，能直接命中跨队占用检查。
        occupied = plugin.store.create_team(
            umo=f"{PLATFORM}:GroupMessage:{GROUP_B}",
            platform_id=PLATFORM,
            group_id=GROUP_B,
            registrant=CROSS,
            name="另一支小队",
        )
        target = plugin.store.create_team(
            umo=f"{PLATFORM}:GroupMessage:{GROUP_B}",
            platform_id=PLATFORM,
            group_id=GROUP_B,
            registrant=OWNER,
            name="目标小队",
        )
        module.request.body = {
            "team_id": target["team_id"],
            "qq": CROSS,
            "action": "join",
        }
        res = await plugin.panel_notification_queue()
        assert res[0] == "error" and res[2] == 400
        assert "其他小队" in res[1]
        assert CROSS in plugin.store.get_team(occupied["team_id"])["members"]
        assert CROSS not in plugin.store.get_team(target["team_id"])["members"]

    asyncio.run(scenario())


def test_panel_notifications_deduplicates_alt_and_wechat_credentials(
    tmp_path, monkeypatch
):
    """M3 回归：小号扫码（initiator_qq != owner_qq）与微信凭证（28 位 uid）：
    - 已在登记小队中的凭证不重复产生 personal 幽灵行；
    - 个人路径凭证按 initiator_qq（群内 QQ）归入 people，且可在面板保存设置。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    module.request.username = "admin"
    wx_team_uid = "wxRegisteredTeamMember000001"
    wx_personal_uid = "wxPersonalPathMember00000002"
    personal_initiator = "990000707"

    async def scenario():
        await create(plugin)
        # 1) 已登记小队（team_id=8123）的微信凭证：owner 是 28 位 uid，不应出现在 personal_owners。
        plugin.credentials.save(
            wx_team_uid,
            {
                "T-OPENID": wx_team_uid,
                "T-ACCESS-TOKEN": "tok-wx-team",
                "T-APPID": "wxfa0c35392d06b82f",
                "T-ACCOUNT-TYPE": "wx",
            },
            verified=True,
            consent_at="2026-11-01T00:00:00+08:00",
            team_id=8123,
            team_name="虚构观测小队",
            initiator_qq=OWNER,
            origin_platform_id=PLATFORM,
            origin_group_id=GROUP_A,
        )
        # 2) 未登记小队（team_id=9999）的微信凭证：按 initiator_qq 归入 personal。
        plugin.credentials.save(
            wx_personal_uid,
            {
                "T-OPENID": wx_personal_uid,
                "T-ACCESS-TOKEN": "tok-wx-personal",
                "T-APPID": "wxfa0c35392d06b82f",
                "T-ACCOUNT-TYPE": "wx",
            },
            verified=True,
            consent_at="2026-11-01T00:00:00+08:00",
            team_id=9999,
            team_name="独立小队",
            initiator_qq=personal_initiator,
            origin_platform_id=PLATFORM,
            origin_group_id=GROUP_A,
        )
        payload = (await plugin.panel_notifications())[1]
        qqs = {row["qq"] for row in payload["people"]}
        assert wx_team_uid not in qqs
        assert wx_personal_uid not in qqs
        assert personal_initiator in qqs
        personal_row = people_by_qq(payload, personal_initiator)
        assert personal_row["source"] == "personal"

    asyncio.run(scenario())
