"""Issue #6: passive private interactions and protected management routes."""

from __future__ import annotations

import asyncio
import importlib
import json
import re

import pytest

from test_plugin_smoke import FakeEvent, load_plugin

OWNER = "990000001"  # Invented test-only QQ identity.
OTHER = "990000002"


async def collect(generator):
    return [result async for result in generator]


def private(text="超核凭证 登录", owner=OWNER, platform="aiocqhttp"):
    event = FakeEvent(sender=owner, group_id="", text=text)
    event.unified_msg_origin = f"{platform}:FriendMessage:{owner}"
    event.get_platform_id = lambda: platform
    return event


async def confirm_private_delete(plugin, owner=OWNER):
    prompt = await collect(plugin.cmd_delete_credential(private("超核凭证 删除", owner=owner)))
    match = re.search(r"确认删除\s+([0-9a-f]{8})", prompt[0].payload[1])
    assert match
    return await collect(plugin.credential_message(private(f"确认删除 {match.group(1)}", owner=owner)))


def setup(tmp_path):
    module, plugin, context = load_plugin(tmp_path)
    bot = context.get_platform_inst("aiocqhttp").bot
    bot.members = [{"user_id": OWNER}, {"user_id": "42"}]
    return module, plugin, context, bot


@pytest.mark.parametrize("case", ["unbound_bot", "outsider", "fetch_failure", "group"])
def test_login_gates_are_completely_silent(tmp_path, case):
    module, plugin, context, bot = setup(tmp_path)
    event = private()
    if case == "unbound_bot":
        plugin.store.update_settings({"bindings": []})
    elif case == "outsider":
        event = private(owner=OTHER)
    elif case == "group":
        event = FakeEvent(sender=OWNER, group_id="999999", text="超核凭证 登录")
    else:

        async def fail(*args, **kwargs):
            raise RuntimeError("FAKE_PRIVATE_ONEBOT_SECRET")

        bot.call_action = fail
    assert asyncio.run(collect(plugin.cmd_login(event))) == []
    assert not plugin._login_sessions
    assert not event.sent and not context.sent
    assert not plugin.credentials.rows()
    if case == "unbound_bot":
        assert not bot.calls


def test_membership_cache_refreshes_once_on_miss_expiry_and_failure(
    tmp_path, monkeypatch
):
    module, plugin, _, bot = setup(tmp_path)
    clock = [1000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])

    async def scenario():
        assert await plugin._login_allowed(private())
        assert await plugin._login_allowed(private())
        assert len(bot.calls) == 1
        assert not await plugin._login_allowed(private(owner=OTHER))
        assert len(bot.calls) == 2
        bot.members.append({"user_id": OTHER})
        assert await plugin._login_allowed(private(owner=OTHER))
        assert len(bot.calls) == 3
        clock[0] += 600
        assert await plugin._login_allowed(private())
        assert len(bot.calls) == 4

        async def fail(*args, **kwargs):
            raise RuntimeError("FAKE_PRIVATE_ONEBOT_SECRET")

        bot.call_action = fail
        assert not await plugin._login_allowed(private(owner="990000003"))
        assert not plugin._member_cache
        assert not await plugin._login_allowed(private())

    asyncio.run(scenario())


def test_consent_is_required_bound_to_bot_and_single_session(tmp_path, monkeypatch):
    module, plugin, context, bot = setup(tmp_path)
    started = []

    class ForbiddenLogin:
        def __init__(self):
            started.append(True)
            raise AssertionError("QR must not start without consent")

    monkeypatch.setattr(module, "QRLogin", ForbiddenLogin)

    async def scenario():
        replies = await collect(plugin.cmd_login(private()))
        assert len(replies) == 1
        assert replies[0].payload[0] == "chain"
        assert isinstance(replies[0].payload[1][0], module.Comp.Image)
        assert not started
        assert await collect(plugin.cmd_login(private()))
        assert len(plugin._login_sessions) == 1
        assert await collect(plugin.credential_message(private("不同意"))) == []
        assert (
            await collect(
                plugin.credential_message(private("同意", platform="another-bot"))
            )
            == []
        )
        assert not started
        await plugin._cancel_login(OWNER)
        assert not plugin._login_sessions

    asyncio.run(scenario())
    assert not context.sent


def test_consent_render_failure_falls_back_without_exception_details(tmp_path, caplog):
    module, plugin, context, _ = setup(tmp_path)

    async def fail(*args, **kwargs):
        raise RuntimeError("FAKE_RENDER_REQUEST_HEADER")

    plugin.html_render = fail

    async def scenario():
        handler = plugin.cmd_login(private())
        result = await anext(handler)
        await handler.aclose()
        assert result.payload[0] == "plain"
        assert "核对你的游戏角色" in result.payload[1]
        assert "可在已绑定群或私聊 Bot 发送「/超核凭证 删除」" in result.payload[1]
        assert "二次确认" in result.payload[1] and "撤销微信授权" in result.payload[1]
        assert plugin._consent_pending("aiocqhttp", OWNER)
        assert plugin._login_sessions[OWNER]["task"] is None
        assert not plugin.credentials.rows()
        await plugin._cancel_login(OWNER)

    asyncio.run(scenario())
    assert "FAKE_RENDER_REQUEST_HEADER" not in caplog.text
    assert not context.sent


@pytest.mark.parametrize("cancel", [False, True])
def test_consent_waits_for_notice_and_does_not_reply_after_cancel(tmp_path, cancel):
    _, plugin, _, _ = setup(tmp_path)

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        async def render(*args, **kwargs):
            entered.set()
            await release.wait()
            return "http://example.com/card.png"

        plugin.html_render = render
        reply = asyncio.create_task(collect(plugin.cmd_login(private())))
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert not plugin._consent_pending("aiocqhttp", OWNER)
        assert await collect(plugin.credential_message(private("同意"))) == []
        assert plugin._login_sessions[OWNER]["task"] is None
        if cancel:
            await confirm_private_delete(plugin)
        release.set()
        results = await reply
        if cancel:
            assert results == []
            assert not plugin._login_sessions
        else:
            assert plugin._consent_pending("aiocqhttp", OWNER)
            await plugin._cancel_login(OWNER)

    asyncio.run(scenario())


def test_second_bot_does_not_borrow_member_cache(tmp_path):
    _, plugin, _, bot = setup(tmp_path)

    async def scenario():
        assert await plugin._login_allowed(private())
        assert not await plugin._login_allowed(private(platform="another-bot"))
        assert len(bot.calls) == 1

    asyncio.run(scenario())


def test_consent_rechecks_membership_before_qr(tmp_path):
    _, plugin, _, _ = setup(tmp_path)

    async def scenario():
        await collect(plugin.cmd_login(private()))
        plugin.store.update_settings({"bindings": []})
        event = private("同意")
        assert await collect(plugin.credential_message(event)) == []
        assert not event.sent
        assert not plugin._login_sessions

    asyncio.run(scenario())


def test_delete_cancels_scan_preventing_late_save(tmp_path, monkeypatch):
    module, plugin, _, _ = setup(tmp_path)
    entered = asyncio.Event()
    disposed = []

    class WaitingLogin:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            disposed.append(True)

        async def start(self):
            return b"FAKE_QR_PNG"

        async def finish(self, owner, *, scope):
            entered.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, "QRLogin", WaitingLogin)

    async def scenario():
        await collect(plugin.cmd_login(private()))
        await collect(plugin.credential_message(private("同意")))
        await asyncio.wait_for(entered.wait(), timeout=2)
        plugin.store.update_settings({"bindings": []})
        assert await confirm_private_delete(plugin)
        assert disposed == [True]
        assert not plugin._login_sessions
        assert not plugin.credentials.rows()

    asyncio.run(scenario())


def test_group_credential_is_not_stored_or_echoed(tmp_path):
    module, plugin, _, _ = setup(tmp_path)
    content = "T-ACCESS-TOKEN: FAKE_GROUP_TOKEN\nT-OPENID: FAKE_GROUP_OPENID"
    event = FakeEvent(sender=OWNER, group_id="999999", text=content)
    result = asyncio.run(collect(plugin.credential_message(event)))
    assert len(result) == 1 and event.stopped
    assert "撤回" in result[0].payload[1]
    assert "FAKE_GROUP" not in result[0].payload[1]
    assert not plugin.credentials.rows()
    assert not plugin._login_sessions
    assert not module.binding.BoundGroupFilter(False).filter(event, {})


def test_private_command_group_does_not_leak_help(tmp_path):
    module, _, _, _ = setup(tmp_path)
    gate = module.binding.BoundGroupFilter(False)
    for text in ("超核", "超核功能 开启", "超核凭证 登录 T-OPENID: FAKE_OPENID"):
        assert not gate.filter(private(text), {})
    assert gate.filter(private(), {})
    assert gate.filter(private("超核凭证 删除"), {})


@pytest.mark.parametrize(
    "handler", ["panel_credentials", "panel_save_credential", "panel_delete_credential"]
)
def test_credential_routes_require_dashboard_login(tmp_path, handler):
    module, plugin, _, _ = setup(tmp_path)
    module.request.username = None
    assert asyncio.run(getattr(plugin, handler)()) == ("error", "未登录 Dashboard", 401)


@pytest.mark.parametrize("confirmed", [None, False, "true", 1])
def test_panel_requires_explicit_boolean_confirmation(tmp_path, confirmed):
    module, plugin, _, _ = setup(tmp_path)
    module.request.body = {
        "confirmed": confirmed,
        "owner_qq": OWNER,
        "content": "FAKE_INPUT",
    }
    result = asyncio.run(plugin.panel_save_credential())
    assert result[0] == "error"
    assert not plugin.credentials.rows()
    assert "FAKE_INPUT" not in str(result)


@pytest.mark.parametrize(
    "uid,account,accepted,verified",
    [
        (OWNER, "qc", True, True),
        (OTHER, "qc", False, None),
        ("FAKE_WX_" + "X" * 19, "wx", False, None),
        ("FAKE_WX_" + "X" * 20, "wx", True, False),
    ],
)
def test_panel_http_identity_and_metadata_only(
    tmp_path, monkeypatch, uid, account, accepted, verified
):
    from test_credentials import Client, HEADERS, TOKEN, OPENID, COOKIE, team_payload

    module, plugin, _, _ = setup(tmp_path)
    credentials_module = importlib.import_module(
        module.__package__ + ".core.credentials"
    )
    client = Client(team_payload(uid=uid, encoded=True))
    monkeypatch.setattr(
        credentials_module.aiohttp, "ClientSession", lambda **kwargs: client
    )
    headers = {**HEADERS, "T-ACCOUNT-TYPE": account}
    module.request.body = {
        "owner_qq": OWNER,
        "confirmed": True,
        "content": "\n".join(f"{key}: {value}" for key, value in headers.items())
        + f"\nCookie: ptnick_{OWNER}={COOKIE}",
    }
    result = asyncio.run(plugin.panel_save_credential())
    assert (result == ("json", {"saved": True})) is accepted
    for secret in (TOKEN, OPENID, COOKIE, OWNER):
        assert secret not in str(result)
    if accepted:
        listed = asyncio.run(plugin.panel_credentials())[1]["credentials"]
        assert (
            listed[0]["owner_qq"] == OWNER
        )  # Required authenticated metadata exception.
        assert listed[0]["verified"] is verified
        for secret in (TOKEN, OPENID, COOKIE, f"ptnick_{OWNER}"):
            assert secret not in json.dumps(listed)
    else:
        assert plugin.credentials.rows() == []
    assert len(client.calls) == (2 if (accepted and verified) else 1)


def test_panel_replaces_and_deletes_encrypted_record(tmp_path, monkeypatch):
    from test_credentials import Client, HEADERS, team_payload

    module, plugin, _, _ = setup(tmp_path)
    credentials_module = importlib.import_module(
        module.__package__ + ".core.credentials"
    )
    monkeypatch.setattr(
        credentials_module.aiohttp,
        "ClientSession",
        lambda **kwargs: Client(team_payload()),
    )
    for token in ("FAKE_FIRST_TOKEN", "FAKE_SECOND_TOKEN"):
        headers = {**HEADERS, "T-ACCESS-TOKEN": token}
        module.request.body = {
            "owner_qq": OWNER,
            "confirmed": True,
            "content": "\n".join(f"{key}: {value}" for key, value in headers.items()),
        }
        assert asyncio.run(plugin.panel_save_credential()) == ("json", {"saved": True})
    assert len(plugin.credentials.rows()) == 1
    assert (
        plugin.credentials.get(OWNER)["headers"]["T-ACCESS-TOKEN"]
        == "FAKE_SECOND_TOKEN"
    )
    module.request.body = {"owner_qq": OWNER}
    assert asyncio.run(plugin.panel_delete_credential()) == ("json", {"deleted": True})
    assert (
        module.CredentialStore(plugin.credentials.data_path.parent).get(OWNER) is None
    )


def test_successful_passive_scan_records_consent_without_proactive_send(
    tmp_path, monkeypatch
):
    from test_credentials import HEADERS

    module, plugin, context, _ = setup(tmp_path)

    class SuccessfulLogin:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def start(self):
            return b"FAKE_QR_PNG"

        async def finish(self, owner, *, scope):
            return dict(HEADERS), {
                "verified": True,
                "team_id": 123,
                "team_name": "虚构测试队",
            }

    monkeypatch.setattr(module, "QRLogin", SuccessfulLogin)

    async def probe_identity(*args, **kwargs):
        return "unknown"

    # 本测试只验登录回执；身份探测的真实请求与失效通知由超核专项测试覆盖。
    monkeypatch.setattr(plugin.activity, "probe_supercore_identity", probe_identity)

    async def scenario():
        await collect(plugin.cmd_login(private()))
        consent = private("同意")
        await collect(plugin.credential_message(consent))
        await plugin._login_sessions[OWNER]["task"]
        assert not plugin._login_sessions
        record = plugin.credentials.get(OWNER)
        assert record["consent_at"]
        assert record["verified"] is True
        assert len(consent.sent) == 2
        assert not context.sent
        for value in HEADERS.values():
            if value in {"qc", "101813972"}:
                continue
            assert value not in str(consent.sent[-1].payload)
        assert not list(tmp_path.rglob("*.png"))

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "authorization",
        "exchange",
        "identity",
        "expired",
    ],
)
def test_real_protocol_through_private_handler(tmp_path, monkeypatch, failure):
    from test_qr_login import (
        Scenario,
        Response,
        FAKE_QQ,
        FAKE_TOKEN,
        FAKE_OPENID,
        FAKE_QRSIG,
        FAKE_LOGIN_SIG,
        FAKE_SKEY,
    )

    module, plugin, context, bot = setup(tmp_path)
    bot.members = [{"user_id": FAKE_QQ}]
    scenario = Scenario()
    scenario.install(monkeypatch)
    captured = []
    monkeypatch.setattr(
        module.logger,
        "info",
        lambda message, *args: captured.append(message % args if args else message),
    )
    if failure == "authorization":
        scenario.overrides["authorize_post"] = Response(
            status=302, location="https://invalid.example/"
        )
    elif failure == "exchange":
        scenario.overrides["exchange"] = lambda kwargs: Response(
            kwargs["params"]["callback"] + '({"iRet":1});'
        )
    elif failure == "application":
        scenario.overrides["me"] = Response(
            json.dumps({"client_id": "0", "openid": FAKE_OPENID})
        )
    elif failure == "identity":
        from test_credentials import team_payload

        scenario.overrides["activity"] = Response(json.dumps(team_payload(uid=OTHER)))
    elif failure == "expired":
        scenario.statuses = ["65"]
    elif failure == "unknown":
        scenario.statuses = ["1234567"]

    async def scenario_run():
        login_event = private(owner=FAKE_QQ)
        handler = plugin.cmd_login(login_event)
        await anext(handler)
        await handler.aclose()
        assert not scenario.requests
        consent = private("同意", owner=FAKE_QQ)
        assert module.CredentialMessageFilter().filter(consent, None)
        await collect(plugin.credential_message(consent))
        assert consent.stopped
        await plugin._login_sessions[FAKE_QQ]["task"]
        assert not plugin._login_sessions
        assert all(
            session.closed and not list(session.cookie_jar)
            for session in scenario.sessions
        )
        rows = plugin.credentials.rows()
        if failure is None:
            assert rows[0]["owner_qq"] == FAKE_QQ and rows[0]["verified"] is True
        else:
            assert rows == []
        public = [
            str(item.payload) for item in consent.sent if item.payload[0] == "plain"
        ]
        listed = await plugin.panel_credentials()
        # Owner and initiator QQ are intentionally exposed only in authenticated credential metadata.
        listed[1]["credentials"] = [
            {
                key: value
                for key, value in row.items()
                if key not in {"owner_qq", "initiator_qq", "initiator_label", "initiator_avatar"}
            }
            for row in listed[1]["credentials"]
        ]
        public.extend([json.dumps(listed), *captured])
        secrets = (
            FAKE_QQ,
            FAKE_TOKEN,
            FAKE_OPENID,
            FAKE_QRSIG,
            FAKE_LOGIN_SIG,
            FAKE_SKEY,
            "ptnick_" + FAKE_QQ,
        )
        for text in public:
            assert all(secret not in text for secret in secrets)
        for path in plugin.credentials.data_path.parent.iterdir():
            assert all(secret.encode() not in path.read_bytes() for secret in secrets)
        assert not context.sent

    asyncio.run(scenario_run())


# ---------------------------------------------------------------- Issue #9 验收测试


@pytest.mark.parametrize(
    "private_on,group_on",
    [(True, True), (True, False), (False, True), (False, False)],
)
def test_issue9_ac1_login_mode_switches_and_defaults(tmp_path, private_on, group_on):
    module, plugin, _, bot = setup(tmp_path)
    bot.members = [
        {"user_id": OWNER, "card": "虚构大号"},
        {"user_id": OTHER, "card": "虚构群友"},
        {"user_id": "42", "card": "虚构机器人"},
    ]
    defaults = plugin.store.settings_snapshot()
    assert defaults["private_login_enabled"] is True
    assert defaults["group_login_enabled"] is True
    assert plugin.store.is_bound("aiocqhttp", "123456")
    plugin.store.update_settings(
        {"private_login_enabled": private_on, "group_login_enabled": group_on}
    )

    async def scenario():
        # 1) 私聊超核登录
        priv_event = private("超核凭证 登录", owner=OWNER)
        priv_res = await collect(plugin.cmd_login(priv_event))
        assert len(priv_res) == 1
        if private_on:
            assert OWNER in plugin._login_sessions
            await plugin._cancel_login(OWNER)
        else:
            assert OWNER not in plugin._login_sessions
            text = priv_res[0].payload[1]
            assert "私聊" in text and "未开启" in text
            assert ("在已绑定的群里发送" in text) is group_on
            assert "管理页面" in text

        # 2) 群聊超核登录
        grp_event = FakeEvent(sender=OWNER, group_id="123456", text="超核凭证 登录")
        grp_res = await collect(plugin.cmd_login(grp_event))
        if group_on:
            assert OWNER in plugin._login_sessions
            assert len(grp_event.sent) == 1
            await plugin._cancel_login(OWNER)
        else:
            assert OWNER not in plugin._login_sessions
            assert len(grp_res) == 1
            text = grp_res[0].payload[1]
            assert "群聊" in text and "未开启" in text
            assert ("请私聊 Bot 发送" in text) is private_on
            assert "管理页面" in text

    asyncio.run(scenario())


def test_issue9_ac2_group_quote_reply_refresh_cancel_timeout_and_single_session(
    tmp_path, monkeypatch
):
    module, plugin, _, bot = setup(tmp_path)
    assert plugin.store.is_bound("aiocqhttp", "123456")
    bot.members = [
        {"user_id": OWNER, "card": "虚构大号"},
        {"user_id": OTHER, "card": "虚构群友"},
        {"user_id": "42", "card": "虚构机器人"},
    ]
    sent_group_msgs = []
    original_call = bot.call_action

    async def call_action(action, **kwargs):
        if action == "send_group_msg":
            msg_id = str(7000 + len(sent_group_msgs) + 1)
            sent_group_msgs.append((msg_id, kwargs))
            return {"message_id": int(msg_id)}
        return await original_call(action, **kwargs)

    bot.call_action = call_action

    qr_instances = []

    class ControllableQR:
        def __init__(self):
            self.started = asyncio.Event()
            self.gate = asyncio.Event()
            self.closed = False
            self.idx = len(qr_instances) + 1
            qr_instances.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self.closed = True
            return False

        async def start(self):
            self.started.set()
            return f"FAKE_QR_PNG_{self.idx}".encode()

        async def finish(self, owner, *, scope):
            await self.gate.wait()
            return {
                "T-OPENID": "FAKE_OPENID",
                "T-ACCESS-TOKEN": "FAKE_TOKEN",
                "T-APPID": "101813972",
                "T-ACCOUNT-TYPE": "qc",
            }, {"verified": True, "team_id": 123, "team_name": "虚构测试队"}

    monkeypatch.setattr(module, "QRLogin", ControllableQR)

    def group_reply(sender, text, reply_id=None):
        msg = []
        if reply_id is not None:
            rp = module.Comp.Reply(sender_id="42", message_str="")
            rp.id = reply_id
            msg.append(rp)
        return FakeEvent(sender=sender, group_id="123456", text=text, message=msg)

    async def scenario():
        # 发起群聊登录
        start_ev = FakeEvent(sender=OWNER, group_id="123456", text="超核凭证 登录")
        await collect(plugin.cmd_login(start_ev))
        assert OWNER in plugin._login_sessions
        assert len(sent_group_msgs) == 1
        notice_msg_id, notice_payload = sent_group_msgs[0]
        assert notice_payload["message"][0] == {"type": "at", "data": {"qq": OWNER}}

        # 同一 QQ 不能同时再开群聊或私聊会话
        dup_priv = await collect(plugin.cmd_login(private("超核凭证 登录", owner=OWNER)))
        assert "已有进行中的登录" in dup_priv[0].payload[1]
        dup_grp = await collect(
            plugin.cmd_login(FakeEvent(sender=OWNER, group_id="123456", text="超核凭证 登录"))
        )
        assert "已有进行中的登录" in dup_grp[0].payload[1]

        # 未引用 Bot 消息的“同意”不处理
        unquoted = group_reply(OWNER, "同意", reply_id=None)
        await collect(plugin.credential_message(unquoted))
        assert not unquoted.stopped
        assert not qr_instances

        # 引用非本次会话消息 ID 的“同意”不处理
        wrong_quote = group_reply(OWNER, "同意", reply_id="999999")
        await collect(plugin.credential_message(wrong_quote))
        assert not wrong_quote.stopped
        assert not qr_instances

        # 其他群友引用本次会话消息回复“同意”不处理
        other_quote = group_reply(OTHER, "同意", reply_id=notice_msg_id)
        await collect(plugin.credential_message(other_quote))
        assert not other_quote.stopped
        assert not qr_instances

        # 发起人引用本次会话说明消息回复“同意” -> 发出二维码并提示“请用加入活动时使用的 QQ 扫码”
        valid_agree = group_reply(OWNER, "同意", reply_id=notice_msg_id)
        assert module.CredentialMessageFilter().filter(valid_agree, None)
        await collect(plugin.credential_message(valid_agree))
        assert valid_agree.stopped
        while not qr_instances:
            await asyncio.sleep(0.01)
        await qr_instances[0].started.wait()
        qr1_msg_id, qr1_payload = sent_group_msgs[1]
        assert qr1_payload["message"][0] == {"type": "at", "data": {"qq": OWNER}}
        qr1_texts = "".join(
            seg["data"]["text"]
            for seg in qr1_payload["message"]
            if seg["type"] == "text"
        )
        assert "请用加入活动时使用的 QQ 扫码" in qr1_texts

        # 发起人引用二维码消息回复“刷新二维码” -> 作废旧二维码并生成新二维码
        refresh_ev = group_reply(OWNER, "刷新二维码", reply_id=qr1_msg_id)
        assert module.CredentialMessageFilter().filter(refresh_ev, None)
        await collect(plugin.credential_message(refresh_ev))
        assert refresh_ev.stopped
        while len(qr_instances) < 2:
            await asyncio.sleep(0.01)
        await qr_instances[1].started.wait()
        assert qr_instances[0].closed is True
        assert len(sent_group_msgs) == 3
        qr2_msg_id, _ = sent_group_msgs[2]

        # 发起人引用新二维码回复“放弃登录” -> 结束会话
        cancel_ev = group_reply(OWNER, "放弃登录", reply_id=qr2_msg_id)
        assert module.CredentialMessageFilter().filter(cancel_ev, None)
        await collect(plugin.credential_message(cancel_ev))
        assert cancel_ev.stopped
        assert OWNER not in plugin._login_sessions
        assert qr_instances[1].closed is True
        assert len(sent_group_msgs) == 4
        assert "放弃" in "".join(
            seg["data"]["text"]
            for seg in sent_group_msgs[3][1]["message"]
            if seg["type"] == "text"
        )

        # 10 分钟超时结束会话并提示
        await collect(
            plugin.cmd_login(FakeEvent(sender=OWNER, group_id="123456", text="超核凭证 登录"))
        )
        session = plugin._login_sessions[OWNER]
        session["expiry"]._callback(*session["expiry"]._args)
        await asyncio.sleep(0.01)
        assert OWNER not in plugin._login_sessions
        assert "超时" in "".join(
            seg["data"]["text"]
            for seg in sent_group_msgs[-1][1]["message"]
            if seg["type"] == "text"
        )

    asyncio.run(scenario())


def test_issue9_ac3_identity_verification_and_alt_account_mapping(
    tmp_path, monkeypatch
):
    from test_server_team_flow import ActivityHTTP

    module, plugin, context, bot = setup(tmp_path)
    ALT_QQ = "990000099"
    CAPTAIN = "990000002"
    CROSS = "990000003"
    assert plugin.store.is_bound("aiocqhttp", "123456")
    bot.members = [
        {"user_id": "42", "card": "虚构机器人"},
        {"user_id": OWNER, "card": "虚构大号"},
        {"user_id": CAPTAIN, "card": "虚构队长"},
        {"user_id": CROSS, "card": "虚构群友"},
    ]
    http = ActivityHTTP()
    plugin.activity = module.ActivityService(
        plugin.store, plugin.credentials, client=http, clock=module.timeutil.now
    )

    def run_scan_with_metadata(initiator, metadata_or_exc):
        class StubQR:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def start(self):
                return b"FAKE_QR_BYTES"

            async def finish(self, owner, *, scope):
                if isinstance(metadata_or_exc, Exception):
                    raise metadata_or_exc
                return {
                    "T-OPENID": "fictional-openid-"
                    + metadata_or_exc.get("owner_qq", initiator),
                    "T-ACCESS-TOKEN": "fictional-token-"
                    + metadata_or_exc.get("owner_qq", initiator),
                    "T-APPID": "101813972",
                    "T-ACCOUNT-TYPE": "qc",
                }, dict(metadata_or_exc)

        monkeypatch.setattr(module, "QRLogin", StubQR)

        async def _exec():
            await collect(plugin.cmd_login(private("超核凭证 登录", owner=initiator)))
            ev = private("同意", owner=initiator)
            await collect(plugin.credential_message(ev))
            await plugin._login_sessions[initiator]["task"]
            return ev

        return asyncio.run(_exec())

    # 1) 扫码账号无活动小队或无唯一本人项 -> 丢弃并分别回复不同的固定提示
    seen_replies = {}
    for reason in ("no_team", "missing_self", "multiple_self"):
        ev = run_scan_with_metadata(
            OWNER, module.CredentialError("identity", reason)
        )
        assert not plugin.credentials.rows()
        seen_replies[reason] = ev.sent[-1].payload[1]
    assert len(set(seen_replies.values())) == 3
    assert "这个账号还没有加入活动小队" in seen_replies["no_team"]
    assert "无法确认扫码账号的身份" in seen_replies["missing_self"]
    assert "多条本人记录" in seen_replies["multiple_self"]

    # 2) 未登记队伍时小号扫码 -> 接受并记录 initiator_qq，随后发起人可用其建队并完成对应
    ev = run_scan_with_metadata(
        OWNER,
        {
            "verified": True,
            "team_id": 8123,
            "team_name": "虚构观测小队",
            "owner_qq": ALT_QQ,
            "self_name": "示例云雀",
            "self_member_id": "33",
        },
    )
    saved = plugin.credentials.get(ALT_QQ)
    assert saved is not None
    assert saved["owner_qq"] == ALT_QQ
    assert saved["initiator_qq"] == OWNER
    # OWNER 在群里发送 建队（OWNER 自身不在 522109 的 uid 中，由 ALT_QQ 对应到 OWNER）
    bot.members = [
        {"user_id": "42", "card": "虚构机器人"},
        {"user_id": CAPTAIN, "card": "虚构队长"},
        {"user_id": CROSS, "card": "虚构群友"},
    ]
    # 先让 ActivityHTTP 返回不含 OWNER 自身 uid、但含 ALT_QQ 的小队列表
    OUTSIDER_GAME = "990000088"
    original_post = http.post

    def alt_only_post(url, **kwargs):
        resp = original_post(url, **kwargs)
        if int(kwargs["json"]["flow_id"]) == 522109:
            data = json.loads(resp.payload["data"])
            for mate in data["data"]["team_mates"]:
                if mate["uid"] == OWNER:
                    mate["uid"] = OUTSIDER_GAME
            resp.payload["data"] = json.dumps(data)
        return resp

    http.post = alt_only_post
    bot.members.append({"user_id": OWNER, "card": "虚构大号"})
    create_res = asyncio.run(
        collect(plugin.cmd_create_team(FakeEvent(sender=OWNER)))
    )
    assert "已登记活动小队" in create_res[0].payload[1]
    team = plugin.store.teams()[0]
    assert team["activity_members"]["33"]["uid"] == ALT_QQ
    assert team["activity_members"]["33"]["reminder_qq"] == OWNER
    assert OWNER in team["members"]

    # 3) 队伍已登记且已对应发起人 -> 接受
    ev_same = run_scan_with_metadata(
        OWNER,
        {
            "verified": True,
            "team_id": 8123,
            "team_name": "虚构观测小队",
            "owner_qq": ALT_QQ,
            "self_name": "示例云雀",
            "self_member_id": "33",
        },
    )
    assert "凭证已加密保存" in ev_same.sent[-1].payload[1]
    assert "其他设备或浏览器登录活动页后" in ev_same.sent[-1].payload[1]

    # 4) 队伍已登记但发起人冲突（已对应另一位活动队员、已在其他小队、不在本群） -> 拒绝并丢弃凭证，分别回复具体原因
    plugin.credentials.delete(ALT_QQ)
    ev_conflict = run_scan_with_metadata(
        CAPTAIN,
        {
            "verified": True,
            "team_id": 8123,
            "team_name": "虚构观测小队",
            "owner_qq": ALT_QQ,
            "self_name": "示例云雀",
            "self_member_id": "33",
        },
    )
    assert plugin.credentials.get(ALT_QQ) is None
    assert "这个群成员已经对应另一位活动队员" in ev_conflict.sent[-1].payload[1]

    # 发起人已在其他小队中
    OTHER_TEAM_MEMBER = "990000077"
    bot.members.append({"user_id": OTHER_TEAM_MEMBER, "card": "别队群友"})
    other_team = plugin.store.create_team(
        umo="aiocqhttp:GroupMessage:123456",
        platform_id="aiocqhttp",
        group_id="123456",
        registrant=OTHER_TEAM_MEMBER,
        name="另一支小队",
    )
    ev_other_team = run_scan_with_metadata(
        OTHER_TEAM_MEMBER,
        {
            "verified": True,
            "team_id": 8123,
            "team_name": "虚构观测小队",
            "owner_qq": ALT_QQ,
            "self_name": "示例云雀",
            "self_member_id": "33",
        },
    )
    assert plugin.credentials.get(ALT_QQ) is None
    assert "这个 QQ 已在其他小队中" in ev_other_team.sent[-1].payload[1]
    plugin.store.delete_team(other_team["team_id"])

    # 发起人不在该已登记小队所在的群（在另一个已绑定群里通过私聊门禁，但不在本小队所在群）
    OTHER_GROUP_MEMBER = "990000066"
    plugin.store.update_settings(
        {
            "bindings": [
                {"platform_id": "aiocqhttp", "group_id": "123456"},
                {"platform_id": "aiocqhttp", "group_id": "654321"},
            ]
        }
    )
    plugin._member_cache[("aiocqhttp", "654321")] = (
        module.time.monotonic() + 600,
        {OTHER_GROUP_MEMBER},
    )
    ev_absent = run_scan_with_metadata(
        OTHER_GROUP_MEMBER,
        {
            "verified": True,
            "team_id": 8123,
            "team_name": "虚构观测小队",
            "owner_qq": ALT_QQ,
            "self_name": "示例云雀",
            "self_member_id": "33",
        },
    )
    assert plugin.credentials.get(ALT_QQ) is None
    assert "只能对应已绑定群的成员" in ev_absent.sent[-1].payload[1]
    plugin.store.update_settings(
        {"bindings": [{"platform_id": "aiocqhttp", "group_id": "123456"}]}
    )
    # 5) 队伍已登记：无论是尚未对应任何群成员（11），还是已对应他人（33 原本对应 OWNER）但新的未占用群成员 CROSS 发起登录并由该活动号扫码 -> 均可对应/改绑到发起人 CROSS
    ev_rebind = run_scan_with_metadata(
        CROSS,
        {
            "verified": True,
            "team_id": 8123,
            "team_name": "虚构观测小队",
            "owner_qq": ALT_QQ,
            "self_name": "示例云雀",
            "self_member_id": "33",
        },
    )
    assert "已将游戏账号 示例云雀 对应到你" in ev_rebind.sent[-1].payload[1]
    updated = plugin.store.get_team(team["team_id"])
    assert updated["activity_members"]["33"]["reminder_qq"] == CROSS
    assert CROSS in updated["members"] and OWNER not in updated["members"]
    assert plugin.credentials.get(ALT_QQ)["initiator_qq"] == CROSS

    ev_map = run_scan_with_metadata(
        OWNER,
        {
            "verified": True,
            "team_id": 8123,
            "team_name": "虚构观测小队",
            "owner_qq": OUTSIDER_GAME,
            "self_name": "示例松果",
            "self_member_id": "11",
        },
    )
    assert "已将游戏账号 示例松果 对应到你" in ev_map.sent[-1].payload[1]
    updated = plugin.store.get_team(team["team_id"])
    assert updated["activity_members"]["11"]["reminder_qq"] == OWNER
    assert OWNER in updated["members"]
    assert plugin.credentials.get(OUTSIDER_GAME)["initiator_qq"] == OWNER
def test_issue9_ac4_private_refresh_and_cancel_without_quote(tmp_path, monkeypatch):
    module, plugin, _, _ = setup(tmp_path)
    instances = []

    class PrivateControllableQR:
        def __init__(self):
            self.started = asyncio.Event()
            self.gate = asyncio.Event()
            self.closed = False
            instances.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self.closed = True
            return False

        async def start(self):
            self.started.set()
            return b"FAKE_PRIVATE_QR"

        async def finish(self, owner, *, scope):
            await self.gate.wait()
            return {}, {}

    monkeypatch.setattr(module, "QRLogin", PrivateControllableQR)

    async def scenario():
        await collect(plugin.cmd_login(private("超核凭证 登录", owner=OWNER)))
        agree = private("同意", owner=OWNER)
        await collect(plugin.credential_message(agree))
        while not instances:
            await asyncio.sleep(0.01)
        await instances[0].started.wait()
        qr_text = "".join(
            comp.text
            for comp in agree.sent[0].payload[1]
            if isinstance(comp, module.Comp.Plain)
        )
        assert "请用加入活动时使用的 QQ 扫码" in qr_text

        # 私聊不需要引用消息即可“刷新二维码”
        refresh = private("刷新二维码", owner=OWNER)
        assert module.CredentialMessageFilter().filter(refresh, None)
        await collect(plugin.credential_message(refresh))
        while len(instances) < 2:
            await asyncio.sleep(0.01)
        await instances[1].started.wait()
        assert instances[0].closed is True
        assert len(refresh.sent) == 1

        # 私聊不需要引用消息即可“放弃登录”
        cancel = private("放弃登录", owner=OWNER)
        assert module.CredentialMessageFilter().filter(cancel, None)
        await collect(plugin.credential_message(cancel))
        assert OWNER not in plugin._login_sessions
        assert instances[1].closed is True
        assert "放弃" in cancel.sent[-1].payload[1]

    asyncio.run(scenario())


def test_disable_group_cancels_active_group_login_session(tmp_path, monkeypatch):
    module, plugin, _, bot = setup(tmp_path)
    bot.members = [
        {"user_id": OWNER, "card": "虚构大号"},
        {"user_id": "42", "card": "虚构机器人"},
    ]
    sent_group_msgs = []
    original_call = bot.call_action

    async def call_action(action, **kwargs):
        if action == "send_group_msg":
            msg_id = str(8000 + len(sent_group_msgs) + 1)
            sent_group_msgs.append((msg_id, kwargs))
            return {"message_id": int(msg_id)}
        return await original_call(action, **kwargs)

    bot.call_action = call_action
    qr_instances = []

    class ControllableQR:
        def __init__(self):
            self.started = asyncio.Event()
            self.gate = asyncio.Event()
            self.closed = False
            qr_instances.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self.closed = True
            return False

        async def start(self):
            self.started.set()
            return b"FAKE_QR_PNG"

        async def finish(self, owner, *, scope):
            await self.gate.wait()
            return {}, {}

    monkeypatch.setattr(module, "QRLogin", ControllableQR)

    async def scenario():
        start_ev = FakeEvent(sender=OWNER, group_id="123456", text="超核凭证 登录")
        await collect(plugin.cmd_login(start_ev))
        notice_msg_id, _ = sent_group_msgs[0]
        rp = module.Comp.Reply(sender_id="42", message_str="")
        rp.id = notice_msg_id
        agree_ev = FakeEvent(sender=OWNER, group_id="123456", text="同意", message=[rp])
        await collect(plugin.credential_message(agree_ev))
        while not qr_instances:
            await asyncio.sleep(0.01)
        await qr_instances[0].started.wait()

        await collect(plugin.cmd_disable(FakeEvent(admin=True, group_id="123456")))
        assert OWNER not in plugin._login_sessions
        assert qr_instances[0].closed is True

    asyncio.run(scenario())


def test_issue44_wechat_login_maps_5th_member_with_distinct_activity_uid_and_auth_openid(
    tmp_path, monkeypatch
):
    """#44：522109 第 5 项 self=1 的活动 uid 与授权 T-OPENID 不同时，微信扫码成功保存凭证并对应到发起人 QQ。"""
    import copy
    import json
    from core import qr_login as qr

    module, plugin, _, bot = setup(tmp_path)
    wx_member_qq = "990000055"
    wx_auth_openid = "oWebAuthOpenid00000000000005"
    wx_activity_uid = "oActH5Uid0000000000000000005"
    bot.members = [
        {"user_id": "42", "card": "虚构机器人"},
        {"user_id": OWNER, "card": "虚构队长"},
        {"user_id": wx_member_qq, "card": "微信队员小五"},
    ]

    base_mates = [
        {
            "Member_id": "11",
            "uid": OWNER,
            "name": "队长甲",
            "avatar": "https://example.invalid/1.jpg",
            "leader": 1,
            "self": 0,
            "partitionName": "RmljdGlvbmFsQXJlYQ==",
            "partitionId": 1001,
            "roleName": "RmljdGlvbmFsUm9sZQ==",
            "roleId": "317801",
            "gameOpenid": "FAKE_GAME_OPEN_ID_1",
            "gameGopenid": "1112123139",
            "areaId": 1001,
            "platId": 1,
            "created_at": "2026-11-01T10:00:00+08:00",
        },
        {
            "Member_id": "22",
            "uid": "990000022",
            "name": "队员乙",
            "avatar": "https://example.invalid/2.jpg",
            "leader": 0,
            "self": 0,
            "partitionName": "RmljdGlvbmFsQXJlYQ==",
            "partitionId": 1001,
            "roleName": "RmljdGlvbmFsUm9sZQ==",
            "roleId": "317802",
            "gameOpenid": "FAKE_GAME_OPEN_ID_2",
            "gameGopenid": "1112123139",
            "areaId": 1001,
            "platId": 1,
            "created_at": "2026-11-01T10:01:00+08:00",
        },
        {
            "Member_id": "33",
            "uid": "990000033",
            "name": "队员丙",
            "avatar": "https://example.invalid/3.jpg",
            "leader": 0,
            "self": 0,
            "partitionName": "RmljdGlvbmFsQXJlYQ==",
            "partitionId": 1001,
            "roleName": "RmljdGlvbmFsUm9sZQ==",
            "roleId": "317803",
            "gameOpenid": "FAKE_GAME_OPEN_ID_3",
            "gameGopenid": "1112123139",
            "areaId": 1001,
            "platId": 1,
            "created_at": "2026-11-01T10:02:00+08:00",
        },
        {
            "Member_id": "44",
            "uid": "990000044",
            "name": "队员丁",
            "avatar": "https://example.invalid/4.jpg",
            "leader": 0,
            "self": 0,
            "partitionName": "RmljdGlvbmFsQXJlYQ==",
            "partitionId": 1001,
            "roleName": "RmljdGlvbmFsUm9sZQ==",
            "roleId": "317804",
            "gameOpenid": "FAKE_GAME_OPEN_ID_4",
            "gameGopenid": "1112123139",
            "areaId": 1001,
            "platId": 1,
            "created_at": "2026-11-01T10:03:00+08:00",
        },
        {
            "Member_id": "55",
            "uid": wx_activity_uid,
            "name": "微信队员小五",
            "avatar": "https://example.invalid/5.jpg",
            "leader": 0,
            "self": 1,
            "partitionName": "RmljdGlvbmFsQXJlYQ==",
            "partitionId": 1001,
            "roleName": "RmljdGlvbmFsUm9sZQ==",
            "roleId": "317805",
            "gameOpenid": "FAKE_GAME_OPEN_ID_5",
            "gameGopenid": "wx5f5e2ad064dcdefc",
            "areaId": 1001,
            "platId": 1,
            "created_at": "2026-11-01T10:04:00+08:00",
        },
    ]

    # 先登记一支包含这 5 名队员的服务器小队（第 5 名微信队员尚未对应群内 QQ）
    created = plugin.store.create_team(
        umo="aiocqhttp:GroupMessage:123456",
        platform_id="aiocqhttp",
        group_id="123456",
        registrant=OWNER,
        name="虚构五人小队",
        activity={
            "server_team_id": "880055",
            "activity_members": {
                m["Member_id"]: {
                    "member_id": m["Member_id"],
                    "uid": m["uid"],
                    "name": m["name"],
                    "avatar": m["avatar"],
                    "leader": m["leader"] == 1,
                    "created_at": m["created_at"],
                    "reminder_qq": None,
                    "mapping_source": None,
                    "points": 10,
                }
                for m in base_mates
            },
            "activity_order": [m["Member_id"] for m in base_mates],
            "formed_on": "2026-11-01",
            "server_points": 50,
            "synced_at": "2026-11-08T10:00:00+08:00",
        },
        group_members=bot.members,
    )

    current_team_data = {
        "exist": 1,
        "team_id": "880055",
        "team_name": "虚构五人小队",
        "team_mates": copy.deepcopy(base_mates),
    }

    class WxHTTPResp:
        def __init__(self, body, status=200):
            self._raw = body if isinstance(body, bytes) else body.encode("utf-8")
            self.status = status
            self.headers = {}
            self.content = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def iter_chunked(self, _):
            yield self._raw

        async def json(self, **kwargs):
            return json.loads(self._raw.decode("utf-8"))

    class WxHTTPSession:
        def __init__(self, **kwargs):
            pass

        def request(self, method, url, **kwargs):
            if url == qr.WX_QRCONNECT:
                return WxHTTPResp('<img src="/connect/qrcode/wxUuidIssue44Test" />')
            if url.startswith(qr.WX_QRCODE_PREFIX):
                return WxHTTPResp(b"\xff\xd8\xff\xe0FAKE_JPEG")
            if url == qr.WX_POLL:
                return WxHTTPResp("window.wx_errcode=405;window.wx_code='FAKE_WX_CODE_44';")
            if url == qr.WX_CODE_EXCHANGE:
                inner = json.dumps({
                    "access_token": "FAKE_WX_ACCESS_TOKEN_44",
                    "refresh_token": "FAKE_WX_REFRESH_TOKEN_44",
                    "openid": wx_auth_openid,
                    "expires_in": 7200,
                })
                return WxHTTPResp(json.dumps({"iRet": 0, "sMsg": inner}))
            raise AssertionError(f"Unexpected URL: {url}")

        def post(self, url, **kwargs):
            flow_id = int(kwargs["json"]["flow_id"])
            if flow_id == 522109:
                return WxHTTPResp(
                    json.dumps({
                        "ret": 0,
                        "data": json.dumps({"ret": 0, "status": 0, "data": current_team_data}),
                    })
                )
            if flow_id == 522121:
                return WxHTTPResp(
                    json.dumps({
                        "ret": 0,
                        "data": json.dumps({
                            "ret": 0,
                            "status": 0,
                            "points": "10,10,10,10,10",
                            "totalPoint": 50,
                        }),
                    })
                )
            raise AssertionError(f"Unexpected flow_id: {flow_id}")

        async def close(self):
            pass

    async def fast_sleep(_):
        return None

    monkeypatch.setattr(qr.aiohttp, "ClientSession", WxHTTPSession)
    monkeypatch.setattr(qr.asyncio, "sleep", fast_sleep)
    plugin.activity.client = WxHTTPSession()

    def run_wx_login():
        async def _exec():
            await collect(plugin.cmd_login(private("超核凭证 登录 微信", owner=wx_member_qq)))
            ev = private("同意", owner=wx_member_qq)
            await collect(plugin.credential_message(ev))
            await plugin._login_sessions[wx_member_qq]["task"]
            return ev

        return asyncio.run(_exec())

    # 验收 2：没有 self=1、多个 self=1 时分别给出不同的固定提示，不保存凭证且不回显 openid；exist=0（#45）照常保存并标记活动身份待确认
    failure_replies = {}
    for case in ("missing_self", "multiple_self"):
        current_team_data = {
            "exist": 1,
            "team_id": "880055",
            "team_name": "虚构五人小队",
            "team_mates": copy.deepcopy(base_mates),
        }
        if case == "missing_self":
            current_team_data["team_mates"][4]["self"] = 0
        elif case == "multiple_self":
            current_team_data["team_mates"][0]["self"] = 1
        ev_fail = run_wx_login()
        assert not plugin.credentials.rows()
        reply = ev_fail.sent[-1].payload[1]
        assert wx_auth_openid not in reply
        assert wx_activity_uid not in reply
        failure_replies[case] = reply
    assert len(set(failure_replies.values())) == 2
    # 验收 1：真实响应形状（第 5 项 self=1，uid 与 T-OPENID 不同）完成微信登录并对应到发起人 QQ
    current_team_data = {
        "exist": 1,
        "team_id": "880055",
        "team_name": "虚构五人小队",
        "team_mates": copy.deepcopy(base_mates),
    }
    ev_ok = run_wx_login()
    assert "微信凭证已加密保存" in ev_ok.sent[-1].payload[1]
    assert "已将游戏账号 微信队员小五 对应到你" in ev_ok.sent[-1].payload[1]

    saved = plugin.credentials.get(wx_activity_uid)
    assert saved is not None
    assert saved["owner_qq"] == wx_activity_uid
    assert saved["initiator_qq"] == wx_member_qq
    assert saved["headers"]["T-OPENID"] == wx_auth_openid
    assert saved["verified"] is True

    updated_team = plugin.store.get_team(created["team_id"])
    assert updated_team["activity_members"]["55"]["uid"] == wx_activity_uid
    assert updated_team["activity_members"]["55"]["reminder_qq"] == wx_member_qq
    assert wx_member_qq in updated_team["members"]

    module.request.username = "admin"
    panel_res = asyncio.run(plugin.panel_credentials())
    assert panel_res[0] == "json"
    cred_rows = panel_res[1]["credentials"]
    assert len(cred_rows) == 1
    assert cred_rows[0]["owner_qq"] == wx_activity_uid
    assert cred_rows[0]["initiator_qq"] == wx_member_qq
    assert cred_rows[0]["claim_mode"] == "team"


def test_issue45_qq_no_team_login_probing_rewards_status_and_daily_switch(
    tmp_path, monkeypatch
):
    """Issue #45 验收 1 & 3：QQ 扫码 exist=0 保存为无小队；小队流程不发请求；超核身份探测与专属奖励正常执行；次日第一个领取时刻自动读 522109 一次并切换路径。"""
    from datetime import datetime
    from conftest import TEST_FLOW_MAP
    from test_activity import Client

    module, plugin, context, bot = setup(tmp_path)
    now_dt = datetime(2026, 11, 8, 10, 0, tzinfo=module.timeutil.TZ)
    monkeypatch.setattr(module.timeutil, "now", lambda: now_dt)
    plugin.store._clock = lambda: now_dt
    plugin.activity.clock = lambda: now_dt
    plugin.activity._sleep = lambda _: asyncio.sleep(0)
    plugin.activity.client = Client()
    class NoTeamStubQR:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def start(self):
            return b"FAKE_QR_PNG"

        async def finish(self, owner_qq, *, scope):
            return (
                {
                    "T-OPENID": "FAKE_NO_TEAM_OPENID",
                    "T-APPID": "101813972",
                    "T-ACCESS-TOKEN": "FAKE_NO_TEAM_ACCESS_TOKEN",
                    "T-ACCOUNT-TYPE": "qc",
                },
                {
                    "verified": True,
                    "team_id": None,
                    "team_name": None,
                    "role": {},
                    "nickname": "",
                    "avatar": "",
                    "owner_qq": OWNER,
                },
            )

    monkeypatch.setattr(module, "QRLogin", NoTeamStubQR)
    # 登录后的立即超核身份探测：通过 GetRecentRoleList 拿到角色，再发 521976 判定为超核玩家
    plugin.activity.client.responses.extend([
        {"ret": 0, "data": json.dumps({"ret": 0, "msg": "恭喜您获得了礼包"})},
    ])

    async def scenario():
        nonlocal now_dt
        # 群聊扫码（记录登录来源群 123456）
        group_ev = FakeEvent(sender=OWNER, group_id="123456", text="超核凭证 登录")
        await collect(plugin.cmd_login(group_ev))
        session = plugin._login_sessions[OWNER]
        reply_ev = FakeEvent(
            sender=OWNER,
            group_id="123456",
            text="同意",
            message=[
                module.Comp.Reply(
                    sender_id="42",
                    message_str="请阅读上方说明，愿意提交的话引用本条消息回复「同意」",
                ),
                module.Comp.Plain("同意"),
            ],
        )
        await collect(plugin.credential_message(reply_ev))
        await session["task"]

        saved = plugin.credentials.usable(OWNER)
        assert saved is not None
        assert saved["owner_qq"] == OWNER
        assert saved["team_id"] is None
        assert saved["role"]["role_id"] == "317823"
        assert saved["origin_platform_id"] == "aiocqhttp"
        assert saved["origin_group_id"] == "123456"
        assert plugin.store.supercore_identity("aiocqhttp", OWNER)["status"] == "supercore"

        # 管理页凭证列表：claim_mode 为 no_team
        module.request.username = "admin"
        _, cred_data = await plugin.panel_credentials()
        assert cred_data["credentials"][0]["claim_mode"] == "no_team"
        assert cred_data["credentials"][0]["delivery_group_id"] == "123456"

        # 本人发送 超核 状态：说明凭证已保存，尚未加入活动小队
        status_res = await collect(
            plugin.cmd_status(FakeEvent(sender=OWNER, group_id="123456", text="超核 状态"))
        )
        assert "凭证已保存，尚未加入活动小队" in status_res[0].payload[1]

        # 当天常规领取时刻（16:50）：首次对无小队凭证读一次 522109，仍为 exist=0 时不发每日签到等小队流程请求；同一天 20:50 不重复读 522109
        plugin.activity.client.calls.clear()
        plugin.activity.client.responses.extend([
            {"ret": 0, "data": json.dumps({"ret": 0, "status": 0, "data": {"exist": 0}})},
        ])
        now_dt = datetime(2026, 11, 8, 16, 50, tzinfo=module.timeutil.TZ)
        await plugin._run_claims()
        flows_1650 = [req["json"]["flow_id"] for _, req in plugin.activity.client.calls]
        assert flows_1650 == [522109]
        assert TEST_FLOW_MAP["daily_checkin"] not in flows_1650

        plugin.activity.client.calls.clear()
        now_dt = datetime(2026, 11, 8, 20, 50, tzinfo=module.timeutil.TZ)
        await plugin._run_claims()
        assert plugin.activity.client.calls == []

        # 21:00 超核专属奖励照常对无小队超核凭证执行（不读 522109）
        now_dt = datetime(2026, 11, 8, 21, 0, tzinfo=module.timeutil.TZ)
        plugin.store.set_supercore_reward_times(
            "aiocqhttp", OWNER, {"daily_task": "", "login_streak_reward": ""}
        )
        plugin.activity.client.calls.clear()
        plugin.activity.client.responses.extend([
            # 521971 quota before
            {
                "ret": 0,
                "data": json.dumps({
                    "ret": 0,
                    "holdList": {
                        str(TEST_FLOW_MAP["daily_login_reward"]): {"remain": 1, "giftQualified": 1}
                    },
                }),
            },
            # 521975 write
            {"ret": 0, "data": json.dumps({"ret": 0, "msg": "恭喜您获得了礼包"})},
            # 521971 quota after
            {
                "ret": 0,
                "data": json.dumps({
                    "ret": 0,
                    "holdList": {
                        str(TEST_FLOW_MAP["daily_login_reward"]): {"remain": 0, "giftQualified": 1}
                    },
                }),
            },
        ])
        await plugin._run_supercore_rewards()
        sc_flows = [req["json"]["flow_id"] for _, req in plugin.activity.client.calls]
        assert 522109 not in sc_flows
        assert TEST_FLOW_MAP["daily_login_reward"] in sc_flows
        assert plugin.store.supercore_rewards_today("2026-11-08")[OWNER]["daily_login_reward"]["status"] == "claimed"

        # 次日（11-09 09:50）第一个领取时刻：读一次 522109 发现已加入小队（exist=1），自动切换为 personal 路径并执行当日签到
        now_dt = datetime(2026, 11, 9, 9, 50, tzinfo=module.timeutil.TZ)
        joined_team = {
            "ret": 0,
            "status": 0,
            "data": {
                "exist": 1,
                "team_id": 99100,
                "team_name": "新加入小队",
                "team_mates": [
                    {
                        "Member_id": 1,
                        "uid": OWNER,
                        "name": "测试玩家",
                        "avatar": "https://example.invalid/a.jpg",
                        "leader": 1,
                        "self": 1,
                        "created_at": "2026-11-09T08:00:00+08:00",
                        "partitionName": "RmljdGlvbmFsQXJlYQ==",
                        "partitionId": 1001,
                        "roleName": "RmljdGlvbmFsUm9sZQ==",
                        "roleId": "317823",
                        "gameOpenid": "SYNTHETIC_GAME_OPENID_NOT_FOR_PERSISTENCE",
                        "gameGopenid": "1112123139",
                        "areaId": 1001,
                        "platId": 1,
                        "device": "android",
                    }
                ],
            },
        }
        plugin.store.update_settings({"auto_team_rewards": False})
        plugin.activity.client.calls.clear()
        plugin.activity.client.responses.extend([
            # check_no_team_credential -> 522109
            {"ret": 0, "data": json.dumps(joined_team)},
            # _run_personal_claims -> claim_one_owner -> 522109, 521971, 522114, 521971
            {"ret": 0, "data": json.dumps(joined_team)},
            {
                "ret": 0,
                "data": json.dumps({
                    "ret": 0,
                    "holdList": {"522114": {"remain": 1, "giftQualified": 1}},
                }),
            },
            {"ret": 0, "data": json.dumps({"ret": 0})},
            {
                "ret": 0,
                "data": json.dumps({
                    "ret": 0,
                    "holdList": {"522114": {"remain": 0, "giftQualified": 1}},
                }),
            },
        ])
        await plugin._run_claims()
        after_join = plugin.credentials.usable(OWNER)
        assert after_join["team_id"] == 99100
        assert plugin.store.owner_claim(OWNER, "09:50", day="2026-11-09")["status"] == "claimed"

    asyncio.run(scenario())


def test_issue45_wechat_no_team_pending_identity_migrates_owner_state_and_origin_notifications(
    tmp_path, monkeypatch
):
    """Issue #45 验收 2 & 简报第三节 2-3：微信无小队保存为待确认身份；来源群通知与私聊静默；加入小队后迁移 users.json 与台账，只保留一份凭证且写 INFO 日志。"""
    from datetime import datetime
    from conftest import TEST_FLOW_MAP
    from test_activity import Client

    module, plugin, context, bot = setup(tmp_path)
    now_dt = datetime(2026, 11, 8, 10, 0, tzinfo=module.timeutil.TZ)
    monkeypatch.setattr(module.timeutil, "now", lambda: now_dt)
    plugin.store._clock = lambda: now_dt
    plugin.activity.clock = lambda: now_dt
    plugin.activity._sleep = lambda _: asyncio.sleep(0)
    plugin.activity.client = Client()
    wx_auth_openid = "oWebAuthOpenidNoTeam00000001"
    wx_act_uid = "oActH5UidConfirmed0000000001"
    wx_secret_token = "FAKE_WX_NO_TEAM_SECRET_TOKEN"

    info_logs: list[str] = []
    orig_info = plugin.activity.__class__.__init__.__globals__["logger"].info

    def capture_info(msg, *args, **kwargs):
        info_logs.append(msg % args if args else str(msg))
        return orig_info(msg, *args, **kwargs)

    monkeypatch.setattr(
        plugin.activity.__class__.__init__.__globals__["logger"], "info", capture_info
    )

    async def scenario():
        # 1) 保存微信无小队凭证（群聊来源 123456，pending_identity=True）
        plugin.credentials.save(
            wx_auth_openid,
            {
                "T-OPENID": wx_auth_openid,
                "T-APPID": "wxfa0c35392d06b82f",
                "T-ACCESS-TOKEN": wx_secret_token,
                "T-ACCOUNT-TYPE": "wx",
            },
            verified=True,
            consent_at="2026-11-08T10:00:00+08:00",
            initiator_qq=OWNER,
            team_id=None,
            team_name=None,
            origin_platform_id="aiocqhttp",
            origin_group_id="123456",
            refresh_token="FAKE_WX_NO_TEAM_REFRESH",
            pending_identity=True,
        )
        # 设置个人设置、超核身份、自定义奖励时刻、当日超核奖励记录
        plugin.store.set_failure_notify("aiocqhttp", wx_auth_openid, True)
        plugin.store.set_reminder_windows("aiocqhttp", wx_auth_openid, "18:00-24:00")
        plugin.store.record_supercore_identity(
            "aiocqhttp", wx_auth_openid, "supercore", flow_id=521976, flow_key="login_streak_7"
        )
        plugin.store.set_supercore_reward_times(
            "aiocqhttp", wx_auth_openid, {"daily_login_reward": "21:30"}
        )
        plugin.store.finish_supercore_reward(
            wx_auth_openid, "daily_login_reward", "claimed", day="2026-11-08"
        )

        # 2) 无小队凭证的通知去向：有已绑定来源群时，超核奖励失败/凭证失效发到来源群；私聊无来源群时不 @ 人
        # 测试私聊无来源群的无小队凭证失效时不发群消息
        private_no_team = "990000099"
        plugin.credentials.save(
            private_no_team,
            {
                "T-OPENID": "FAKE_PRIV_OPENID",
                "T-APPID": "101813972",
                "T-ACCESS-TOKEN": "FAKE_PRIV_TOKEN",
                "T-ACCOUNT-TYPE": "qc",
            },
            verified=True,
            consent_at="2026-11-08T10:00:00+08:00",
            team_id=None,
            team_name=None,
        )
        plugin.credentials.mark_invalid(private_no_team)
        context.sent.clear()
        await plugin._notify_pending_invalid_personal_credentials(now_dt, daytime_only=False)
        assert context.sent == []
        plugin.credentials.delete(private_no_team)

        # 3) 522109 返回加入小队（self=1 的活动 uid 为 wx_act_uid）：所有者从 wx_auth_openid 切换为 wx_act_uid
        joined_wx_team = {
            "ret": 0,
            "status": 0,
            "data": {
                "exist": 1,
                "team_id": 99200,
                "team_name": "微信测试小队",
                "team_mates": [
                    {
                        "Member_id": 1,
                        "uid": wx_act_uid,
                        "name": "微信小队成员",
                        "avatar": "https://example.invalid/wx.jpg",
                        "leader": 1,
                        "self": 1,
                        "created_at": "2026-11-08T09:00:00+08:00",
                        "partitionName": "RmljdGlvbmFsQXJlYQ==",
                        "partitionId": 1001,
                        "roleName": "RmljdGlvbmFsUm9sZQ==",
                        "roleId": "317823",
                        "gameOpenid": "SYNTHETIC_GAME_OPENID_NOT_FOR_PERSISTENCE",
                        "gameGopenid": "1112123139",
                        "areaId": 1001,
                        "platId": 1,
                        "device": "android",
                    }
                ],
            },
        }
        plugin.activity.client.responses.extend([
            {"ret": 0, "data": json.dumps(joined_wx_team)},
        ])
        await plugin._check_no_team_credentials_for_today("2026-11-08")

        # 只保留一份凭证，所有者为 wx_act_uid，pending_identity 已清除
        rows = plugin.credentials.rows()
        assert len(rows) == 1
        assert rows[0]["owner_qq"] == wx_act_uid
        assert not rows[0].get("pending_identity")
        assert plugin.credentials.get(wx_auth_openid) is None
        assert plugin.credentials.usable(wx_act_uid) is not None

        # users.json 个人设置、超核身份、超核奖励时刻、今日领取台账均已迁移且旧 key 不残留
        assert wx_auth_openid not in plugin.store.users.get("users", {}).get("aiocqhttp", {})
        migrated_prefs = plugin.store.user_settings("aiocqhttp", wx_act_uid)
        assert migrated_prefs["failure_notify"] is True
        assert migrated_prefs["reminder_windows"] == ["18:00-24:00"]
        assert plugin.store.supercore_identity("aiocqhttp", wx_act_uid)["status"] == "supercore"
        assert plugin.store.supercore_reward_times("aiocqhttp", wx_act_uid)["daily_login_reward"] == "21:30"
        assert (
            plugin.store.supercore_rewards_today("2026-11-08")[wx_act_uid]["daily_login_reward"]["status"]
            == "claimed"
        )
        assert wx_auth_openid not in plugin.store.supercore_rewards_today("2026-11-08")

        # 迁移写了 INFO 日志且不含 token
        migration_logs = [line for line in info_logs if "微信凭证已确认活动身份并迁移" in line]
        assert len(migration_logs) == 1
        assert f"old_owner={wx_auth_openid}" in migration_logs[0]
        assert f"new_owner={wx_act_uid}" in migration_logs[0]
        assert wx_secret_token not in migration_logs[0]

    asyncio.run(scenario())
