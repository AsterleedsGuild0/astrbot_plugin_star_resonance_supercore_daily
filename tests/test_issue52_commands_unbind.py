"""Issue #52 grouped commands and genuine activity-member unbinding."""

import asyncio
import copy
import importlib
import types
from pathlib import Path

import pytest

from test_plugin_smoke import FakeEvent, consume, load_plugin, panel_call
from test_server_team_flow import CAPTAIN, CROSS, OWNER, collect, create, setup


GROUPS = {
    "超核凭证": ["登录", "删除"],
    "超核小队": ["建队", "加入", "对应", "同步", "目标", "解散", "解绑", "删除小队"],
    "超核": ["签到", "已签", "撤销", "状态", "消费签到", "设置链接", "帮助"],
    "超核通知": ["退出队列", "失败提醒", "领奖提醒", "代领回执", "超核失败提醒", "提醒时段", "工作免打扰", "本群开", "本群关", "小队卡片"],
    "超核专属": ["领取时间"],
    "超核功能": ["开启", "关闭"],
}


def test_grouped_registration_help_and_readme(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    expected = {f"{group} {name}" for group, names in GROUPS.items() for name in names}
    specs = module.SUPERCORE_COMMAND_SPECS
    assert len(specs) == len(expected) == 30
    assert {f"{s['group']} {s['name']}" for s in specs} == expected
    assert set(plugin.registered_subcommands()) == expected
    help_items = [item for group in plugin._help_groups("aiocqhttp:GroupMessage:123456", is_private=False) for item in group["commands"]]
    assert {item["usage"].removeprefix("/").split(" [")[0].split(" <")[0].split(" @")[0] for item in help_items} == expected
    readme = (Path(module.__file__).parent / "README.md").read_text(encoding="utf-8")
    rows = [line for line in readme.splitlines() if line.startswith("| ") and "`超核" in line]
    assert len(rows) == 30
    for command in expected:
        assert any(f"`{command}`" in row or f"`{command} " in row for row in rows), command


@pytest.mark.parametrize("text,allowed", [
    ("超核凭证 登录", True), ("超核凭证 登录 微信", True),
    ("超核凭证 删除", True), ("超核 设置链接 https://example.invalid", True),
    ("超核 帮助", True), ("超核小队 建队", False),
    ("超核通知 本群开", False), ("超核功能 开启", False),
    ("超核凭证登录", False), ("超核 凭证 登录", False),
    ("超核凭证 删除 @队员", False),
])
def test_private_group_gate(tmp_path, text, allowed):
    module, _, _ = load_plugin(tmp_path)
    binding = importlib.import_module(module.__package__ + ".core.binding")
    assert binding.BoundGroupFilter(False).filter(FakeEvent(group_id="", text=text), {}) is allowed


@pytest.mark.parametrize("admin", [False, True])
def test_enable_unbound_gate(tmp_path, admin):
    module, _, _ = load_plugin(tmp_path)
    binding = importlib.import_module(module.__package__ + ".core.binding")
    assert binding.BoundGroupFilter(False).filter(FakeEvent(group_id="654321", text="超核功能 开启", admin=admin), {}) is admin


@pytest.mark.parametrize("sender,bot_admin,targets", [
    (OWNER, False, []), (OWNER, False, [CAPTAIN]),
    (CAPTAIN, False, []), (CROSS, True, [CAPTAIN]),
])
def test_unbind_permission_and_captain(tmp_path, monkeypatch, sender, bot_admin, targets):
    module, plugin, _, _, _ = setup(tmp_path, monkeypatch)

    async def scenario():
        team = await create(plugin)
        before = plugin.store.snapshot()
        event = FakeEvent(sender=sender, admin=bot_admin, group=types.SimpleNamespace(group_owner=CAPTAIN, group_admins=[]), message=[module.Comp.At(qq=q) for q in targets])
        result = await collect(plugin.cmd_unbind_member(event))
        if sender == OWNER:
            assert "需要群主" in result[0].payload[1]
            assert plugin.store.snapshot() == before
        else:
            assert "已解除" in result[0].payload[1]
            current = plugin.store.get_team(team["team_id"])
            assert current["activity_members"]["22"]["reminder_qq"] is None
            assert current["activity_members"]["22"]["mapping_source"] is None
            assert current["captain_qq"] is None
            assert CAPTAIN not in current["members"]
    asyncio.run(scenario())


def test_unbind_preserves_history_credentials_and_sync_rules(tmp_path, monkeypatch):
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch)

    async def scenario():
        team = await create(plugin)
        team_id = team["team_id"]
        candidates = context.get_platform_inst("aiocqhttp").bot.members
        plugin.store.map_member(team_id, "33", CROSS, candidates)
        plugin.store.leave_team(team_id, CROSS)
        before = plugin.store.get_team(team_id)
        assert before["activity_members"]["33"]["reminder_qq"] == CROSS
        credentials = plugin.credentials.rows()
        days = copy.deepcopy(plugin.store.snapshot()["days"])
        plugin.store.unmap_member(team_id, "33")
        current = plugin.store.get_team(team_id)
        assert current["activity_members"]["33"]["reminder_qq"] is None
        assert CROSS not in current["members"] + current["opted_out"]
        assert current["gift_states"] == before["gift_states"]
        assert current["server_points"] == before["server_points"]
        assert plugin.store.snapshot()["days"] == days
        assert plugin.credentials.rows() == credentials
        current, error = await plugin._refresh_team(current, candidates)
        assert error is None
        assert current["activity_members"]["33"]["reminder_qq"] is None
        plugin.store.map_member(team_id, "33", CROSS, candidates)
        plugin.store.unmap_member(team_id, "22")
        current, error = await plugin._refresh_team(plugin.store.get_team(team_id), candidates)
        assert error is None
        assert current["activity_members"]["22"]["reminder_qq"] == CAPTAIN
        assert current["captain_qq"] == CAPTAIN
        assert current["activity_members"]["33"]["reminder_qq"] == CROSS
    asyncio.run(scenario())


def test_unbind_endpoint_validation_and_group_scope(tmp_path, monkeypatch):
    module, plugin, _, _, _ = setup(tmp_path, monkeypatch)
    team = asyncio.run(create(plugin))
    team_id = team["team_id"]
    before = plugin.store.snapshot()
    assert panel_call(module, plugin, "panel_unmap_member", args=(team_id,), username=None)[2] == 401
    for body in ([], {}, {"member_id": 22}, {"member_id": "missing"}, {"member_id": "33"}, {"member_id": "22", "qq": OWNER}):
        assert panel_call(module, plugin, "panel_unmap_member", args=(team_id,), body=body)[2] == 400
        assert plugin.store.snapshot() == before
    assert panel_call(module, plugin, "panel_unmap_member", args=("missing",), body={"member_id": "22", "qq": CAPTAIN})[2] == 404
    event = FakeEvent(group_id="654321", sender=CAPTAIN, admin=True)
    plugin.store.update_settings({"bindings": [{"platform_id": "aiocqhttp", "group_id": "123456"}, {"platform_id": "aiocqhttp", "group_id": "654321"}]})
    assert "没有活动成员对应关系" in consume(plugin.cmd_unbind_member(event))[0].payload[1]
    assert plugin.store.get_team(team_id)["captain_qq"] == CAPTAIN
    assert panel_call(module, plugin, "panel_unmap_member", args=(team_id,), body={"member_id": "22", "qq": CAPTAIN}) == ("json", {"unmapped": True})
    assert panel_call(module, plugin, "panel_unmap_member", args=(team_id,), body={"member_id": "22", "qq": CAPTAIN})[2] == 400


def test_unbind_rejects_multiple_targets_absent_mapping_and_other_bot(tmp_path, monkeypatch):
    module, plugin, _, _, _ = setup(tmp_path, monkeypatch)
    team = asyncio.run(create(plugin))
    event = FakeEvent(admin=True, message=[module.Comp.At(qq=OWNER), module.Comp.At(qq=CAPTAIN)])
    before = plugin.store.snapshot()
    assert "一次只能" in consume(plugin.cmd_unbind_member(event))[0].payload[1]
    assert plugin.store.snapshot() == before
    assert "没有活动成员对应关系" in consume(plugin.cmd_unbind_member(FakeEvent(sender=CROSS, admin=True)))[0].payload[1]
    plugin.store.update_settings({"bindings": [{"platform_id": "aiocqhttp", "group_id": "123456"}, {"platform_id": "spare", "group_id": "123456"}]})
    other_bot = FakeEvent(sender=CAPTAIN, admin=True)
    other_bot.get_platform_id = lambda: "spare"
    assert "没有活动成员对应关系" in consume(plugin.cmd_unbind_member(other_bot))[0].payload[1]
    assert plugin.store.get_team(team["team_id"])["captain_qq"] == CAPTAIN


def test_group_admin_can_unbind_opted_out_member_and_unbound_panel_rejects(tmp_path, monkeypatch):
    module, plugin, _, _, _ = setup(tmp_path, monkeypatch)
    team = asyncio.run(create(plugin))
    plugin.store.leave_team(team["team_id"], CAPTAIN)
    group = types.SimpleNamespace(group_owner="other", group_admins=[CROSS])
    event = FakeEvent(sender=CROSS, group=group, message=[module.Comp.At(qq=CAPTAIN)])
    assert "已解除" in consume(plugin.cmd_unbind_member(event))[0].payload[1]
    current = plugin.store.get_team(team["team_id"])
    assert CAPTAIN not in current["opted_out"]
    assert current["captain_qq"] is None
    plugin.store.update_settings({"bindings": []})
    before = plugin.store.snapshot()
    assert panel_call(module, plugin, "panel_unmap_member", args=(team["team_id"],), body={"member_id": "11", "qq": OWNER})[2] == 400
    assert plugin.store.snapshot() == before
