"""#25 管理页接口：队员通知群字段读取与写入。"""

from __future__ import annotations

import asyncio

from test_server_team_flow import CAPTAIN, OWNER, create, setup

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


def member_rows(overview, member_id):
    return next(
        row
        for row in overview["teams"][0]["members"]
        if row["member_id"] == member_id
    )


def test_overview_exposes_notify_groups_and_card_switch(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"

    async def scenario():
        await create(plugin)
        # 未设置时按默认值回显：登记群内的队员默认只订阅登记群。
        overview = (await plugin.panel_overview())[1]
        row = member_rows(overview, "11")
        assert row["notify_groups"] == [
            {"platform_id": PLATFORM, "group_id": GROUP_A}
        ]
        assert row["notify_card"] is False

        plugin.store.update_user_settings(
            PLATFORM,
            OWNER,
            notify_groups=[{"platform_id": PLATFORM, "group_id": GROUP_B}],
            notify_card=True,
        )
        overview = (await plugin.panel_overview())[1]
        row = member_rows(overview, "11")
        assert row["notify_groups"] == [
            {"platform_id": PLATFORM, "group_id": GROUP_B}
        ]
        assert row["notify_card"] is True

    asyncio.run(scenario())


def test_panel_user_settings_writes_notify_groups(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"

    async def scenario():
        module.request.body = {
            "platform_id": PLATFORM,
            "qq": OWNER,
            "notify_groups": [{"platform_id": PLATFORM, "group_id": GROUP_B}],
            "notify_card": True,
        }
        res = await plugin.panel_user_settings()
        assert res[0] == "json"
        assert res[1]["notify_groups"] == [
            {"platform_id": PLATFORM, "group_id": GROUP_B}
        ]
        assert res[1]["notify_card"] is True
        assert plugin.store.notify_groups(PLATFORM, OWNER) == [
            {"platform_id": PLATFORM, "group_id": GROUP_B}
        ]

        # 清空订阅写成空列表（不是 None），投递时按「一个都不订阅」处理。
        module.request.body = {
            "platform_id": PLATFORM,
            "qq": OWNER,
            "notify_groups": [],
        }
        res = await plugin.panel_user_settings()
        assert res[1]["notify_groups"] == []
        assert plugin.store.notify_groups(PLATFORM, OWNER) == []

    asyncio.run(scenario())


def test_panel_user_settings_rejects_unbound_group(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    module.request.username = "admin"

    async def scenario():
        module.request.body = {
            "platform_id": PLATFORM,
            "qq": OWNER,
            "notify_groups": [{"platform_id": PLATFORM, "group_id": "999999"}],
        }
        res = await plugin.panel_user_settings()
        assert res[0] == "error" and res[2] == 400
        assert "已绑定的群" in res[1]
        assert plugin.store.notify_groups(PLATFORM, OWNER) is None

        module.request.body = {
            "platform_id": PLATFORM,
            "qq": OWNER,
            "notify_card": "yes",
        }
        res = await plugin.panel_user_settings()
        assert res[0] == "error" and res[2] == 400

    asyncio.run(scenario())


def test_panel_user_settings_accepts_notify_groups_for_personal_path(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"
    module.request.body = {
        "platform_id": PLATFORM,
        "qq": CAPTAIN,
        "notify_groups": [{"platform_id": PLATFORM, "group_id": GROUP_B}],
        "notify_card": True,
    }

    async def scenario():
        res = await plugin.panel_user_settings()
        assert res[0] == "json"
        assert plugin.store.notify_groups(PLATFORM, CAPTAIN) == [
            {"platform_id": PLATFORM, "group_id": GROUP_B}
        ]
        assert plugin.store.notify_card_enabled(PLATFORM, CAPTAIN) is True

    asyncio.run(scenario())
