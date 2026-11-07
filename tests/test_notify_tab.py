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
        assert schedule["monthly_summary_time"] == "12:00"
        assert schedule["month_end_reset_time"] == "23:59"
        assert schedule["activity_link_check_times"] == ["12:00", "18:00"]
        assert schedule["card_theme"] == "light"
        assert schedule["activity_url_set"] is True

        # 两个全局开关默认开，升级后行为不变。
        assert payload["switches"] == {
            "notify_all_done": True,
            "notify_rewards": True,
        }

        # 投递清单覆盖全部通知类型，默认都启用。
        kinds = {kind["id"]: kind for kind in payload["kinds"]}
        assert set(kinds) == {
            "checkin",
            "all_done",
            "goal_reached",
            "reward_notice",
            "auto_claimed",
            "tier_congrats",
            "invalid_credential",
            "personal_failure",
            "monthly_summary",
            "link_missing",
            "subscription",
        }
        assert all(kind["enabled"] for kind in payload["kinds"])
        assert kinds["invalid_credential"]["window_limited"] is False
        assert kinds["all_done"]["switch"] == "notify_all_done"
        assert kinds["reward_notice"]["switch"] == "notify_rewards"

        # 关闭开关后清单同步显示为停用，但开关本身仍是布尔。
        plugin.store.update_settings({"notify_rewards": False})
        payload = (await plugin.panel_notifications())[1]
        kinds = {kind["id"]: kind for kind in payload["kinds"]}
        assert payload["switches"]["notify_rewards"] is False
        assert kinds["reward_notice"]["enabled"] is False
        assert kinds["checkin"]["enabled"] is True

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

        # 命令表按当前唤醒词生成，只含通知相关命令。
        names = [row["name"] for row in payload["commands"]]
        assert names == [
            "加入",
            "退出提醒队列",
            "失败提醒",
            "提醒时段",
            "工作日免打扰",
            "在此通知",
            "此处不通知",
            "通知卡片",
        ]
        for row in payload["commands"]:
            assert row["usage"].endswith(row["name"]) or row["name"] in row["usage"]
        assert all(row["category"] for row in payload["commands"])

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
