"""二维码撤回只清理扫码图片，不清理同意说明和登录回执。"""

import asyncio

import pytest

from test_login_flow import OWNER, collect, private, setup
from test_plugin_smoke import FakeEvent


@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("channel", ["qq", "wx"])
@pytest.mark.parametrize("outcome", ["success", "failure", "expired", "refresh", "cancel", "timeout"])
def test_qr_is_recalled_at_login_transition(tmp_path, monkeypatch, group, channel, outcome):
    module, plugin, _, bot = setup(tmp_path)
    calls, scans = [], []
    original_call = bot.call_action

    async def action(name, **kwargs):
        if name in {"send_group_msg", "send_private_msg", "delete_msg"}:
            calls.append((name, kwargs))
            return {"data": {"message_id": 9000 + len(calls)}}
        return await original_call(name, **kwargs)

    bot.call_action = action

    class Login:
        async def __aenter__(self):
            self.ready = asyncio.Event()
            self.release = asyncio.Event()
            scans.append(self)
            return self

        async def __aexit__(self, *args):
            return False

        async def start(self):
            return b"SYNTHETIC_QR"

        async def finish(self, owner, *, scope):
            self.ready.set()
            await self.release.wait()
            if outcome in {"failure", "expired"}:
                raise module.CredentialError("scan", "expired" if outcome == "expired" else "fallback")
            return {
                "T-OPENID": "synthetic-openid",
                "T-ACCESS-TOKEN": "synthetic-token",
                "T-APPID": "101813972",
                "T-ACCOUNT-TYPE": "qc",
            }, {"verified": True, "team_id": 123}

    monkeypatch.setattr(module, "QRLogin" if channel == "qq" else "WeChatQRLogin", Login)

    async def no_refresh(*args, **kwargs):
        pass

    monkeypatch.setattr(plugin, "_refresh_after_login", no_refresh)

    def event(text):
        if not group:
            return private(text)
        components = []
        session = plugin._login_sessions.get(OWNER)
        if session and session.get("message_ids"):
            reply = module.Comp.Reply(sender_id="42", message_str="")
            reply.id = max(session["message_ids"], key=int)
            components.append(reply)
        return FakeEvent(sender=OWNER, group_id="123456", text=text, message=components)

    async def wait_for_scan(count):
        async def wait():
            while len(scans) < count:
                await asyncio.sleep(0)
            await scans[count - 1].ready.wait()
        await asyncio.wait_for(wait(), timeout=2)

    async def scenario():
        await collect(plugin.cmd_login(event("超核凭证 登录"), channel=channel))
        session = plugin._login_sessions[OWNER]
        await collect(plugin.credential_message(event("同意")))
        await wait_for_scan(1)
        qr_id = next(iter(session["qr_message_ids"]))
        if outcome == "refresh":
            await collect(plugin.credential_message(event("刷新二维码")))
            await wait_for_scan(2)
            assert [kw["message_id"] for name, kw in calls if name == "delete_msg"] == [int(qr_id)]
            new_id = next(iter(session["qr_message_ids"]))
            assert new_id != qr_id
            await collect(plugin.credential_message(event("放弃登录")))
            expected = [int(qr_id), int(new_id)]
        elif outcome == "cancel":
            await collect(plugin.credential_message(event("放弃登录")))
            expected = [int(qr_id)]
        elif outcome == "timeout":
            task = session["task"]
            session["expiry"]._callback(*session["expiry"]._args)
            await asyncio.gather(task, return_exceptions=True)
            expected = [int(qr_id)]
        else:
            scans[0].release.set()
            await session["task"]
            expected = [int(qr_id)]
        assert [kw["message_id"] for name, kw in calls if name == "delete_msg"] == expected
        assert not session.get("qr_message_ids")
        if outcome == "expired" and group:
            assert plugin._login_sessions[OWNER] is session
            await plugin._cancel_login(OWNER)
        assert OWNER not in plugin._login_sessions
        assert bool(plugin.credentials.rows()) is (outcome == "success")

    asyncio.run(scenario())


def test_recall_failure_is_best_effort_and_does_not_leak_errors(tmp_path, caplog):
    _, plugin, _, bot = setup(tmp_path)
    called = []

    async def action(name, **kwargs):
        called.append((name, kwargs))
        raise RuntimeError("SYNTHETIC_SECRET_ERROR")

    bot.call_action = action
    session = {"platform_id": "aiocqhttp", "qr_message_ids": {"100", "101"}, "message_ids": {"99", "100", "101"}}

    async def scenario():
        await plugin._recall_login_qr(session)
        await plugin._recall_login_qr(session)

    asyncio.run(scenario())
    assert len(called) == 2
    assert session["message_ids"] == {"99", "100", "101"}
    assert "SYNTHETIC_SECRET_ERROR" not in caplog.text


def test_successful_send_without_message_id_is_not_sent_twice(tmp_path):
    module, plugin, _, bot = setup(tmp_path)
    calls = []

    async def action(name, **kwargs):
        calls.append(name)
        return {"data": {}}

    bot.call_action = action
    ev = private()
    session = {"platform_id": "aiocqhttp", "initiator_qq": OWNER, "group_id": ""}
    asyncio.run(plugin._send_login_chain(ev, session, [module.Comp.Image.fromBytes(b"QR")], qr_image=True))
    assert calls == ["send_private_msg"]
    assert not ev.sent and not session.get("qr_message_ids")
