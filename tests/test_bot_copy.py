"""聊天文案调整不改变通知、登记和领取行为。"""

import asyncio

import pytest

from test_plugin_smoke import FakeEvent, load_plugin

GROUP_UMO = "aiocqhttp:GroupMessage:123456"
PRIVATE_UMO = "aiocqhttp:FriendMessage:1001"


async def collect(generator):
    return [result async for result in generator]


@pytest.mark.parametrize("prefix", ["/", "!", ""])
@pytest.mark.parametrize("umo", [GROUP_UMO, PRIVATE_UMO])
@pytest.mark.parametrize("private_on,group_on", [(True, True), (True, False), (False, True), (False, False)])
@pytest.mark.parametrize("relogin", [False, True])
def test_login_prompt_is_a_complete_sentence(tmp_path, prefix, umo, private_on, group_on, relogin):
    _, plugin, context = load_plugin(tmp_path)
    context.config["wake_prefix"] = [prefix] if prefix else []
    plugin.store.update_settings({
        "private_login_enabled": private_on,
        "group_login_enabled": group_on,
    })
    text = plugin._login_prompt(umo, relogin=relogin)
    assert text.startswith("请") and text.endswith("。")
    assert "请先先" not in text and "请请" not in text
    assert "Bot发送" not in text
    if private_on or group_on:
        assert f"「{prefix}超核 登录」" in text
        assert ("私聊 Bot" in text) is private_on
        assert (("本群" in text or "已绑定的群里" in text)) is group_on
        if umo == PRIVATE_UMO:
            assert "本群" not in text
        assert ("重新登录" in text) is relogin
    else:
        assert "管理员在管理页面" in text
        assert "超核 登录" not in text


@pytest.mark.parametrize("private_on,group_on", [(True, True), (True, False), (False, True), (False, False)])
def test_missing_credentials_do_not_duplicate_login_instructions(tmp_path, private_on, group_on):
    module, plugin, context = load_plugin(tmp_path)
    context.config["wake_prefix"] = ["!"]
    plugin.store.update_settings({
        "private_login_enabled": private_on,
        "group_login_enabled": group_on,
    })

    async def scenario():
        personal = await plugin._personal_status(GROUP_UMO, "1001")
        unresolved = plugin._notify_unresolved_reply(GROUP_UMO, "not_logged_in")
        reward = (await collect(plugin.cmd_supercore_reward_times(FakeEvent())))[0].payload[1]
        for text in (personal, unresolved, reward):
            assert "请先先" not in text and "请请" not in text
            assert ("!超核 登录" in text) is (private_on or group_on)
        for code in ("no_credential", "invalid_credential"):
            text = plugin._activity_error_reply(module.ActivityError(code), GROUP_UMO)
            assert ("私聊 Bot" in text) is private_on
            assert ("本群" in text) is group_on

    asyncio.run(scenario())


@pytest.mark.parametrize("render_fails", [False, True])
@pytest.mark.parametrize("is_group", [False, True])
def test_consent_image_and_fallback_use_configured_commands(tmp_path, render_fails, is_group):
    module, plugin, context = load_plugin(tmp_path)
    context.config["wake_prefix"] = ["!"]
    captured = {}

    async def render(template, data, **kwargs):
        captured.update(data)
        if render_fails:
            raise RuntimeError("test render failure")
        return "http://example.com/card.png"

    plugin.html_render = render
    event = FakeEvent(group_id="123456" if is_group else "")
    event.unified_msg_origin = GROUP_UMO if is_group else PRIVATE_UMO

    async def scenario():
        try:
            results = await collect(plugin.cmd_login(event))
            sections = "\n\n".join(f"{title}\n{text}" for title, text in captured["sections"])
            assert "「!超核 奖励时刻」" in sections
            assert "「!超核 删除凭证」" in sections
            assert "泄露会有什么风险" in sections
            assert "收货地址及手机号" in sections
            assert "撤销微信授权" in sections
            expected = module.CONSENT_TEXT.replace(
                "超核 奖励时刻", "!超核 奖励时刻"
            ).replace(
                "在设置允许的私聊或已绑定群聊中发送「超核 删除凭证」，二次确认后可删除 Bot 保存的副本；也可联系管理员在管理页面删除。",
                "可在已绑定群或私聊 Bot 发送「!超核 删除凭证」，二次确认后删除保存的凭证。",
            )
            assert sections == expected
            result = event.sent[0] if is_group else results[0]
            if render_fails:
                payload = result.payload[1]
                text = "".join(item.text for item in payload if isinstance(item, module.Comp.Plain)) if is_group else payload
                assert expected in text
            assert plugin.credentials.rows() == []
        finally:
            await plugin._cancel_login("1001")

    asyncio.run(scenario())


def test_failure_notify_copy_describes_success_receipts_and_exceptions(tmp_path):
    _, plugin, _ = load_plugin(tmp_path)

    async def scenario():
        event = FakeEvent()
        for action in ("查看", "开", "查看"):
            text = (await collect(plugin.cmd_failure_notify(event, action)))[0].payload[1]
            assert "每日签到成功或已领不主动通知" in text
            assert "小队成行礼和积分档位奖励的领取成功回执" in text
            assert "超核专属奖励异常" in text
            assert "凭证失效和小队通知不受此开关影响" in text
        text = (await collect(plugin.cmd_failure_notify(event, "关")))[0].payload[1]
        assert "小队成行礼、档位奖励领取回执" in text
        assert "凭证失效和小队通知不受此开关影响" in text
        assert plugin.store.failure_notify_enabled("aiocqhttp", "1001") is False

    asyncio.run(scenario())


@pytest.mark.parametrize("admin_delete", [False, True])
def test_team_deletion_copy_only_refers_to_registration(tmp_path, admin_delete):
    module, plugin, context = load_plugin(tmp_path)
    team = plugin.store.create_team(
        umo=GROUP_UMO, platform_id="aiocqhttp", group_id="123456",
        registrant="1001", name="测试小队",
    )

    async def scenario():
        if admin_delete:
            event = FakeEvent(sender="1002", admin=True, message=[module.Comp.At(qq="1001")])
            results = await collect(plugin.cmd_delete_team(event))
        else:
            results = await collect(plugin.cmd_dissolve(FakeEvent()))
        assert "小队登记" in results[0].payload[1]
        assert "不影响游戏内队伍" in results[0].payload[1]
        assert plugin.store.get_team(team["team_id"]) is None
        assert context.sent == []

    asyncio.run(scenario())


def test_help_and_missing_link_copy_keep_commands_and_permissions(tmp_path):
    module, plugin, context = load_plugin(tmp_path)
    context.config["wake_prefix"] = ["!"]
    groups = plugin._help_groups(PRIVATE_UMO, is_private=True)
    assert {item["name"] for group in groups for item in group["commands"]} == {
        "登录", "删除凭证", "设置链接", "帮助",
    }
    _, data = module.reminder.compose_help_card(groups=groups, settings={}, is_private=True)
    assert "设置链接需 Bot 管理员权限" in data["foot_note"]
    assert "仅支持" not in data["foot_note"]
    text = plugin._link_missing_text({"month_end_reset_time": "23:59"})
    assert "「!超核 设置链接 <活动链接>」" in text
    assert "删除小队登记" in text and "不影响游戏内队伍" in text
    assert len(module.SUPERCORE_COMMAND_SPECS) == 26
