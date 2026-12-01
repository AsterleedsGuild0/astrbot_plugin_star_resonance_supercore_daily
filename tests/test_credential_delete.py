"""Issue #47: scoped, confirmed credential deletion in group and private chats."""

from __future__ import annotations

import asyncio
import re
import types
from pathlib import Path

import pytest

from test_credentials import HEADERS, save
from test_plugin_smoke import FakeEvent, load_plugin

OWNER = "990000001"
OTHER = "990000002"
ADMIN = "990000003"
ALT = "990000099"
WX = "FAKE_WX_" + "X" * 20
GROUP = "123456"


async def collect(generator):
    return [result async for result in generator]


def event(sender=OWNER, group=GROUP, *, text="超核凭证 删除", target=None, admin=False):
    from test_plugin_smoke import At

    message = [At(qq=target)] if target else []
    result = FakeEvent(sender=sender, group_id=group, message=message, text=text, admin=admin)
    if not group:
        result.unified_msg_origin = f"aiocqhttp:FriendMessage:{sender}"
    return result


def response_text(results):
    return "\n".join(str(item.payload[1]) for item in results if item.payload[0] == "plain")


async def begin(plugin, ev):
    text = response_text(await collect(plugin.cmd_delete_credential(ev)))
    match = re.search(r"确认删除\s+([0-9a-f]{8})", text)
    assert match, text
    return f"确认删除 {match.group(1)}", text


async def reply(plugin, ev, text):
    ev._text = text
    return response_text(await collect(plugin.credential_message(ev)))


@pytest.mark.parametrize("group", [GROUP, ""])
def test_delete_requires_confirmation_and_is_single_use(tmp_path, group):
    module, plugin, _ = load_plugin(tmp_path)
    save(plugin.credentials, owner=OWNER)

    async def scenario():
        actor = event(group=group)
        confirm, text = await begin(plugin, actor)
        assert plugin.credentials.get(OWNER) is not None
        assert "确认" in text and "取消" in text and "授权" in text
        assert "FAKE_ACCESS_TOKEN" not in text and "FAKE_OPENID" not in text
        assert module.CredentialMessageFilter().filter(event(group=group, text=confirm), {})
        result = await reply(plugin, event(group=group), confirm)
        assert "已删除" in result and "授权" in result
        assert plugin.credentials.get(OWNER) is None
        assert not await reply(plugin, event(group=group), confirm)

    asyncio.run(scenario())


def test_group_permissions_admin_target_and_unbound_group(tmp_path):
    _, plugin, _ = load_plugin(tmp_path)
    save(plugin.credentials, owner=OWNER)
    save(plugin.credentials, owner=OTHER)

    async def scenario():
        outsider = event(sender=OTHER, target=OWNER)
        assert "管理员" in response_text(await collect(plugin.cmd_delete_credential(outsider)))
        group_admin = event(sender=OTHER, target=OWNER)
        group_admin._group = types.SimpleNamespace(group_owner=OTHER, group_admins=[])
        assert "管理员" in response_text(await collect(plugin.cmd_delete_credential(group_admin)))
        assert not await collect(plugin.cmd_delete_credential(event(sender=ADMIN, group="999999", target=OWNER, admin=True)))
        assert plugin.credentials.get(OWNER) is not None
        confirm, text = await begin(plugin, event(sender=ADMIN, target=OWNER, admin=True))
        assert OWNER in text and "管理员" in text
        result = await reply(plugin, event(sender=ADMIN, admin=True), confirm)
        assert "已删除" in result
        assert plugin.credentials.get(OWNER) is None
        assert plugin.credentials.get(OTHER) is not None

    asyncio.run(scenario())


@pytest.mark.parametrize("account", [ALT, WX])
def test_alt_and_wechat_initiator_can_delete_bound_record(tmp_path, account):
    _, plugin, _ = load_plugin(tmp_path)
    headers = {**HEADERS, "T-ACCOUNT-TYPE": "wx"} if account == WX else HEADERS
    save(plugin.credentials, owner=account, headers=headers, initiator_qq=OWNER)

    async def scenario():
        confirm, text = await begin(plugin, event())
        assert account not in text
        result = await reply(plugin, event(), confirm)
        assert "已删除" in result
        assert plugin.credentials.get(account) is None

    asyncio.run(scenario())


def test_current_team_mapping_overrides_stale_initiator(tmp_path, monkeypatch):
    _, plugin, _ = load_plugin(tmp_path)
    save(plugin.credentials, owner=ALT, initiator_qq=OWNER)
    teams = [{
        "team_id": "fixture", "platform_id": "aiocqhttp", "group_id": GROUP,
        "activity_members": {"1": {"uid": ALT, "reminder_qq": OTHER}},
    }]
    monkeypatch.setattr(plugin.store, "teams", lambda: teams)

    async def scenario():
        denied = response_text(await collect(plugin.cmd_delete_credential(event(sender=OWNER))))
        assert "没有" in denied or "不存在" in denied
        confirm, _ = await begin(plugin, event(sender=OTHER))
        teams[0]["activity_members"]["1"]["reminder_qq"] = OWNER
        changed = await reply(plugin, event(sender=OTHER), confirm)
        assert "变" in changed or "重新" in changed
        assert plugin.credentials.get(ALT) is not None
        confirm, _ = await begin(plugin, event(sender=OWNER))
        assert "已删除" in await reply(plugin, event(sender=OWNER), confirm)
        assert plugin.credentials.get(ALT) is None

    asyncio.run(scenario())


def test_ambiguous_matches_never_delete_unconfirmed_records(tmp_path):
    _, plugin, _ = load_plugin(tmp_path)
    save(plugin.credentials, owner=OWNER)
    save(plugin.credentials, owner=ALT, initiator_qq=OWNER)

    async def scenario():
        result = response_text(await collect(plugin.cmd_delete_credential(event())))
        assert "多个" in result
        assert "确认删除" not in result
        assert plugin.credentials.get(OWNER) is not None
        assert plugin.credentials.get(ALT) is not None

    asyncio.run(scenario())


def test_confirmation_cannot_be_stolen_or_replayed_in_another_session(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    plugin.store.update_settings({"bindings": [
        {"platform_id": "aiocqhttp", "group_id": GROUP},
        {"platform_id": "aiocqhttp", "group_id": "654321"},
    ]})
    save(plugin.credentials, owner=OWNER)

    async def scenario():
        confirm, _ = await begin(plugin, event())
        assert not await reply(plugin, event(sender=OTHER), confirm)
        assert not await reply(plugin, event(group="654321"), confirm)
        assert not await reply(plugin, event(group=""), confirm)
        another_bot = event()
        another_bot.get_platform_id = lambda: "another-bot"
        assert not await reply(plugin, another_bot, confirm)
        assert plugin.credentials.get(OWNER) is not None
        assert "取消" in await reply(plugin, event(), "取消删除")
        assert not await reply(plugin, event(), confirm)
        assert plugin.credentials.get(OWNER) is not None
        assert not module.CredentialMessageFilter().filter(event(text=confirm), {})

    asyncio.run(scenario())


def test_replaced_credential_and_revoked_admin_are_not_deleted(tmp_path):
    _, plugin, _ = load_plugin(tmp_path)
    save(plugin.credentials, owner=OWNER)

    async def scenario():
        confirm, _ = await begin(plugin, event(sender=ADMIN, target=OWNER, admin=True))
        save(plugin.credentials, owner=OWNER, headers={**HEADERS, "T-ACCESS-TOKEN": "FAKE_NEW_TOKEN"})
        result = await reply(plugin, event(sender=ADMIN, admin=True), confirm)
        assert "变" in result or "重新" in result
        assert plugin.credentials.get(OWNER)["headers"]["T-ACCESS-TOKEN"] == "FAKE_NEW_TOKEN"
        confirm, _ = await begin(plugin, event(sender=ADMIN, target=OWNER, admin=True))
        result = await reply(plugin, event(sender=ADMIN, admin=False), confirm)
        assert "权限" in result or "管理员" in result
        assert plugin.credentials.get(OWNER) is not None

    asyncio.run(scenario())


@pytest.mark.parametrize("private_on,group_on", [(True, True), (True, False), (False, True), (False, False)])
@pytest.mark.parametrize("group", [GROUP, ""])
def test_switches_gate_login_and_delete_for_every_combination(tmp_path, private_on, group_on, group):
    _, plugin, context = load_plugin(tmp_path)
    context.get_platform_inst("aiocqhttp").bot.members = [{"user_id": OWNER}]
    plugin.store.update_settings({"private_login_enabled": private_on, "group_login_enabled": group_on})
    save(plugin.credentials, owner=OWNER)
    enabled = group_on if group else private_on

    async def scenario():
        actor = event(group=group)
        result = response_text(await collect(plugin.cmd_delete_credential(actor)))
        assert ("确认删除" in result) is enabled
        assert plugin.credentials.get(OWNER) is not None
        login = event(group=group, text="超核凭证 登录")
        await collect(plugin.cmd_login(login))
        assert (OWNER in plugin._login_sessions) is enabled
        if enabled:
            await plugin._cancel_login(OWNER)

    asyncio.run(scenario())


def test_disabling_mode_invalidates_pending_delete_and_login(tmp_path, monkeypatch):
    module, plugin, context = load_plugin(tmp_path)
    context.get_platform_inst("aiocqhttp").bot.members = [{"user_id": OWNER}]
    save(plugin.credentials, owner=OWNER)

    async def no_restart():
        pass

    monkeypatch.setattr(plugin._scheduler, "restart", no_restart)

    async def scenario():
        confirm, _ = await begin(plugin, event())
        await collect(plugin.cmd_login(event(text="超核凭证 登录")))
        assert OWNER in plugin._login_sessions
        module.request.body = {"group_login_enabled": False}
        assert (await plugin.panel_save_settings())[0] == "json"
        assert OWNER not in plugin._login_sessions
        assert not await reply(plugin, event(), confirm)
        assert plugin.credentials.get(OWNER) is not None

    asyncio.run(scenario())


def test_deleting_pending_login_only_after_confirmation(tmp_path):
    _, plugin, context = load_plugin(tmp_path)
    context.get_platform_inst("aiocqhttp").bot.members = [{"user_id": OWNER}]

    async def scenario():
        await collect(plugin.cmd_login(event(group="", text="超核凭证 登录")))
        assert OWNER in plugin._login_sessions
        confirm, _ = await begin(plugin, event(group=""))
        assert OWNER in plugin._login_sessions
        result = await reply(plugin, event(group=""), confirm)
        assert "登录" in result and OWNER not in plugin._login_sessions

    asyncio.run(scenario())


def test_setting_help_and_consent_describe_enabled_modes(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    html = (Path(module.__file__).parent / "pages/manage/index.html").read_text(encoding="utf-8")
    assert "用户凭证操作范围" in html and "允许私聊" in html and "允许群聊" in html
    assert "登录" in html and "删除凭证" in html
    for private_on, group_on in [(True, True), (True, False), (False, True), (False, False)]:
        plugin.store.update_settings({"private_login_enabled": private_on, "group_login_enabled": group_on})
        group_names = {x["name"] for g in plugin._help_groups("aiocqhttp:GroupMessage:123456", is_private=False) for x in g["commands"]}
        private_names = {x["name"] for g in plugin._help_groups("aiocqhttp:FriendMessage:990000001", is_private=True) for x in g["commands"]}
        assert ("删除" in group_names) is group_on
        assert ("登录" in group_names) is group_on
        assert ("删除" in private_names) is private_on
        assert ("登录" in private_names) is private_on


def test_expired_and_superseded_confirmations_are_not_accepted(tmp_path):
    _, plugin, _ = load_plugin(tmp_path)
    save(plugin.credentials, owner=OWNER)

    async def scenario():
        first, _ = await begin(plugin, event())
        second, _ = await begin(plugin, event())
        assert first != second
        assert not await reply(plugin, event(), first)
        key = ("aiocqhttp", GROUP, OWNER)
        plugin._delete_sessions[key]["expires"] = 0
        assert not await reply(plugin, event(), second)
        assert plugin.credentials.get(OWNER) is not None

    asyncio.run(scenario())


def test_conflicting_current_mappings_are_rejected(tmp_path, monkeypatch):
    _, plugin, _ = load_plugin(tmp_path)
    save(plugin.credentials, owner=ALT, initiator_qq=OWNER)
    teams = [{
        "team_id": "fixture", "platform_id": "aiocqhttp", "group_id": GROUP,
        "activity_members": {
            "1": {"uid": ALT, "reminder_qq": OWNER},
            "2": {"uid": ALT, "reminder_qq": OTHER},
        },
    }]
    monkeypatch.setattr(plugin.store, "teams", lambda: teams)
    result = asyncio.run(collect(plugin.cmd_delete_credential(event())))
    assert "不明确" in response_text(result)
    assert plugin.credentials.get(ALT) is not None


def test_stale_initiator_login_is_not_cancelled_for_mapped_user(tmp_path, monkeypatch):
    _, plugin, context = load_plugin(tmp_path)
    context.get_platform_inst("aiocqhttp").bot.members = [{"user_id": OWNER}]
    save(plugin.credentials, owner=ALT, initiator_qq=OWNER)
    teams = [{
        "team_id": "fixture", "platform_id": "aiocqhttp", "group_id": GROUP,
        "activity_members": {"1": {"uid": ALT, "reminder_qq": OTHER}},
    }]
    monkeypatch.setattr(plugin.store, "teams", lambda: teams)

    async def scenario():
        await collect(plugin.cmd_login(event(sender=OWNER, group="", text="超核凭证 登录")))
        result = response_text(await collect(plugin.cmd_delete_credential(event(sender=OTHER))))
        assert "不明确" in result and "确认删除" not in result
        assert OWNER in plugin._login_sessions
        assert plugin.credentials.get(ALT) is not None
        await plugin._cancel_login(OWNER)

    asyncio.run(scenario())


def test_mapping_change_invalidates_even_owner_confirmation(tmp_path, monkeypatch):
    _, plugin, _ = load_plugin(tmp_path)
    save(plugin.credentials, owner=OWNER)
    teams = [{
        "team_id": "fixture", "platform_id": "aiocqhttp", "group_id": GROUP,
        "activity_members": {"1": {"uid": OWNER, "reminder_qq": OTHER}},
    }]
    monkeypatch.setattr(plugin.store, "teams", lambda: teams)

    async def scenario():
        confirm, _ = await begin(plugin, event())
        teams[0]["activity_members"]["1"]["reminder_qq"] = OWNER
        result = await reply(plugin, event(), confirm)
        assert "变" in result or "重新" in result
        assert plugin.credentials.get(OWNER) is not None

    asyncio.run(scenario())


def test_exact_deletion_does_not_follow_another_initiator(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    save(plugin.credentials, owner=OWNER)
    save(plugin.credentials, owner=ALT, initiator_qq=OWNER)

    async def scenario():
        # The panel selects the owner record, not all records initiated by that owner.
        module.request.body = {"owner_qq": OWNER}
        assert await plugin.panel_delete_credential() == ("json", {"deleted": True})
        assert plugin.credentials.get(OWNER) is None
        assert plugin.credentials.get(ALT) is not None

    asyncio.run(scenario())


def test_group_switch_blocks_bot_administrator_too(tmp_path):
    _, plugin, _ = load_plugin(tmp_path)
    save(plugin.credentials, owner=OWNER)
    plugin.store.update_settings({"group_login_enabled": False})
    result = asyncio.run(collect(plugin.cmd_delete_credential(event(sender=ADMIN, target=OWNER, admin=True))))
    assert "未开启" in response_text(result)
    assert "确认删除" not in response_text(result)
    assert plugin.credentials.get(OWNER) is not None


def test_concurrent_confirmations_delete_once(tmp_path):
    _, plugin, _ = load_plugin(tmp_path)
    save(plugin.credentials, owner=OWNER)

    async def scenario():
        confirm, _ = await begin(plugin, event())
        results = await asyncio.gather(
            reply(plugin, event(), confirm), reply(plugin, event(), confirm)
        )
        assert sum("已删除" in result for result in results) == 1
        assert plugin.credentials.get(OWNER) is None

    asyncio.run(scenario())


def test_closing_then_reopening_mode_still_invalidates_old_sessions(tmp_path, monkeypatch):
    module, plugin, context = load_plugin(tmp_path)
    context.get_platform_inst("aiocqhttp").bot.members = [{"user_id": OWNER}]
    save(plugin.credentials, owner=OWNER)

    async def no_restart():
        pass

    monkeypatch.setattr(plugin._scheduler, "restart", no_restart)

    async def scenario():
        confirm, _ = await begin(plugin, event())
        await collect(plugin.cmd_login(event(text="超核凭证 登录")))
        entered, release = asyncio.Event(), asyncio.Event()
        original = plugin._cancel_login

        async def delayed_cancel(owner):
            entered.set()
            await release.wait()
            await original(owner)

        monkeypatch.setattr(plugin, "_cancel_login", delayed_cancel)
        module.request.body = {"group_login_enabled": False}
        closing = asyncio.create_task(plugin.panel_save_settings())
        await asyncio.wait_for(entered.wait(), timeout=2)
        plugin.store.update_settings({"group_login_enabled": True})
        assert not await reply(plugin, event(), confirm)
        assert plugin.credentials.get(OWNER) is not None
        release.set()
        await closing
        assert OWNER not in plugin._login_sessions
        assert not await reply(plugin, event(), confirm)
        assert plugin.credentials.get(OWNER) is not None

    asyncio.run(scenario())


@pytest.mark.parametrize("action", ["delete", "disable"])
def test_confirmation_or_switch_closure_cancels_qr_poll(tmp_path, monkeypatch, action):
    module, plugin, context = load_plugin(tmp_path)
    context.get_platform_inst("aiocqhttp").bot.members = [{"user_id": OWNER}]
    save(plugin.credentials, owner=OWNER)
    started, cancelled = asyncio.Event(), asyncio.Event()

    class WaitingLogin:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def start(self):
            return b"FAKE_QR"

        async def finish(self, owner, *, scope):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    async def no_restart():
        pass

    monkeypatch.setattr(module, "QRLogin", WaitingLogin)
    monkeypatch.setattr(plugin._scheduler, "restart", no_restart)

    async def scenario():
        await collect(plugin.cmd_login(event(group="", text="超核凭证 登录")))
        await reply(plugin, event(group=""), "同意")
        await asyncio.wait_for(started.wait(), timeout=2)
        if action == "delete":
            confirm, _ = await begin(plugin, event(group=""))
            assert plugin.credentials.get(OWNER) is not None and not cancelled.is_set()
            result = await reply(plugin, event(group=""), confirm)
            assert "已删除" in result and "取消" in result
            assert plugin.credentials.get(OWNER) is None
        else:
            module.request.body = {"private_login_enabled": False}
            assert (await plugin.panel_save_settings())[0] == "json"
            assert plugin.credentials.get(OWNER) is not None
        assert cancelled.is_set()
        assert OWNER not in plugin._login_sessions

    asyncio.run(scenario())


def test_replacement_during_login_cancellation_never_deletes_new_credential(tmp_path, monkeypatch):
    _, plugin, context = load_plugin(tmp_path)
    context.get_platform_inst("aiocqhttp").bot.members = [{"user_id": OWNER}]
    save(plugin.credentials, owner=OWNER)

    async def scenario():
        await collect(plugin.cmd_login(event(group="", text="超核凭证 登录")))
        confirm, _ = await begin(plugin, event(group=""))
        original = plugin._cancel_login

        async def replace_while_cancelling(owner):
            await original(owner)
            save(plugin.credentials, owner=OWNER, headers={**HEADERS, "T-ACCESS-TOKEN": "FAKE_REPLACED_TOKEN"})

        monkeypatch.setattr(plugin, "_cancel_login", replace_while_cancelling)
        result = await reply(plugin, event(group=""), confirm)
        assert "变" in result or "重新" in result
        assert plugin.credentials.get(OWNER)["headers"]["T-ACCESS-TOKEN"] == "FAKE_REPLACED_TOKEN"

    asyncio.run(scenario())


def test_private_deletion_after_unbinding_remains_available_when_enabled(tmp_path):
    _, plugin, _ = load_plugin(tmp_path)
    save(plugin.credentials, owner=ALT, initiator_qq=OWNER)
    plugin.store.update_settings({"bindings": []})

    async def scenario():
        confirm, _ = await begin(plugin, event(group=""))
        assert "已删除" in await reply(plugin, event(group=""), confirm)
        assert plugin.credentials.get(ALT) is None

    asyncio.run(scenario())


def test_pending_wechat_identity_does_not_leak_openid_in_prompt(tmp_path):
    _, plugin, _ = load_plugin(tmp_path)
    headers = {**HEADERS, "T-ACCOUNT-TYPE": "wx", "T-OPENID": WX}
    plugin.credentials.save(
        WX, headers, verified=False, consent_at="2026-11-03T00:00:00+00:00",
        initiator_qq=OWNER, pending_identity=True, nickname=WX,
    )

    async def scenario():
        _, text = await begin(plugin, event())
        assert WX not in text and "微信" in text

    asyncio.run(scenario())


@pytest.mark.parametrize("private_on,group_on", [(True, True), (True, False), (False, True), (False, False)])
def test_delete_guidance_only_mentions_enabled_chat_modes(tmp_path, private_on, group_on):
    _, plugin, _ = load_plugin(tmp_path)
    plugin.store.update_settings({"private_login_enabled": private_on, "group_login_enabled": group_on})
    text = plugin._delete_guidance("aiocqhttp:FriendMessage:990000001")
    assert ("私聊 Bot" in text) is private_on
    assert ("已绑定群" in text) is group_on
    if private_on or group_on:
        assert "/超核凭证 删除" in text and "二次确认" in text
    else:
        assert "管理员" in text and "管理页面" in text


def test_terminating_old_instance_does_not_disable_reloaded_filters(tmp_path, monkeypatch):
    module, old, context = load_plugin(tmp_path)
    replacement = module.SupercoreCheckin(context)

    async def no_stop():
        pass

    monkeypatch.setattr(old._scheduler, "stop", no_stop)

    async def scenario():
        await old.terminate()
        assert module.binding.delete_pending.__self__ is replacement
        assert module.binding.session_active.__self__ is replacement
        assert module.binding.consent_pending.__self__ is replacement

    asyncio.run(scenario())


def test_new_login_after_prompt_prevents_old_confirmation(tmp_path):
    _, plugin, context = load_plugin(tmp_path)
    context.get_platform_inst("aiocqhttp").bot.members = [{"user_id": OWNER}]
    save(plugin.credentials, owner=OWNER)

    async def scenario():
        confirm, _ = await begin(plugin, event(group=""))
        await collect(plugin.cmd_login(event(group="", text="超核凭证 登录")))
        result = await reply(plugin, event(group=""), confirm)
        assert "登录状态已变化" in result
        assert plugin.credentials.get(OWNER) is not None
        assert OWNER in plugin._login_sessions
        await plugin._cancel_login(OWNER)

    asyncio.run(scenario())
