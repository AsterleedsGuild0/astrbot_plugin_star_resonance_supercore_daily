"""原账号 WebUI 重新登录：确认、身份、竞态与临时资源清理。"""

import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from test_credentials import HEADERS, OWNER, OTHER, ROLE, save
from test_plugin_smoke import FakeEvent, load_plugin

WX_OWNER = "oOldAct" + "X" * 21
WX_NEW = "oNewAct" + "Y" * 21
WX_AUTH = "oAuthId" + "Z" * 21
WX_HEADERS = {**HEADERS, "T-ACCOUNT-TYPE": "wx", "T-APPID": "wxfa0c35392d06b82f", "T-OPENID": WX_AUTH}


@pytest.fixture
def env(tmp_path, monkeypatch):
    module, plugin, context = load_plugin(tmp_path)
    # load_plugin 在构造插件后替换 Store；会话管理器也必须使用测试 Store。
    plugin._panel_login.store = plugin.store
    control = SimpleNamespace(
        instances=[], headers=dict(HEADERS),
        metadata={"verified": True, "team_id": 123, "team_name": "虚构测试队", "role": ROLE},
        start_error=None, finish_error=None, ignore_cancel=False, refreshes=[],
    )

    class QR:
        def __init__(self):
            self.ready = asyncio.Event()
            self.gate = asyncio.Event()
            self.closed = False
            control.instances.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self.closed = True

        async def start(self):
            if control.start_error:
                raise control.start_error
            return b"\xff\xd8\xffFAKE_QR" if control.headers["T-ACCOUNT-TYPE"] == "wx" else b"\x89PNG\r\n\x1a\nFAKE_QR"

        async def finish(self, owner, *, scope):
            self.ready.set()
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                if not control.ignore_cancel:
                    raise
            if control.finish_error:
                raise control.finish_error
            return dict(control.headers), copy.deepcopy(control.metadata)

    monkeypatch.setattr(module, "QRLogin", QR)
    monkeypatch.setattr(module, "WeChatQRLogin", QR)

    async def refresh(*args, **kwargs):
        control.refreshes.append((args, kwargs))

    plugin._panel_login.refresh = refresh
    return SimpleNamespace(module=module, plugin=plugin, context=context, control=control)


def run(env, scenario):
    async def wrapped():
        try:
            await scenario()
        finally:
            await env.plugin._panel_login.close()

    asyncio.run(wrapped())


async def post(env, action, **payload):
    env.module.request.body = {"action": action, **payload}
    return await env.plugin.panel_credential_login()


async def prepare(env, owner=OWNER):
    result = await post(env, "prepare", owner_qq=owner)
    assert result[0] == "json", result
    return result[1]["session_id"]


async def start(env, session_id, channel="qq"):
    result = await post(env, "start", session_id=session_id, channel=channel, confirmed=True)
    assert result[0] == "json", result
    assert result[1]["status"] == "starting"
    await asyncio.sleep(0)
    instance = env.control.instances[-1]
    await asyncio.wait_for(instance.ready.wait(), 1)
    return instance


async def status(env, session_id):
    env.module.request.query = {"session_id": session_id}
    result = await env.plugin.panel_credential_login_status()
    assert result[0] == "json", result
    return result[1]


async def finish(env, session_id, instance):
    instance.gate.set()
    await env.plugin._panel_login.sessions[session_id]["task"]
    return await status(env, session_id)


@pytest.mark.parametrize("handler", ["panel_credential_login", "panel_credential_login_status"])
def test_relogin_routes_require_dashboard_login(env, handler):
    env.module.request.username = None

    async def scenario():
        assert await getattr(env.plugin, handler)() == ("error", "未登录 Dashboard", 401)

    run(env, scenario)


@pytest.mark.parametrize("confirmed", [None, False, "true", 1])
def test_prepare_is_read_only_and_start_requires_boolean_consent(env, confirmed):
    save(env.plugin.credentials)
    old = env.plugin.credentials.get(OWNER)

    async def scenario():
        sid = await prepare(env)
        public = await status(env, sid)
        assert public["status"] == "prepared" and public["cleared"] is False
        assert HEADERS["T-ACCESS-TOKEN"] not in str(env.plugin._panel_login.sessions)
        assert HEADERS["T-OPENID"] not in json.dumps(public)
        assert "revision" not in public
        result = await post(env, "start", session_id=sid, channel="qq", confirmed=confirmed)
        assert result[0] == "error" and result[2] == 400
        assert env.plugin.credentials.get(OWNER) == old
        assert not env.control.instances
        cancelled = await post(env, "cancel", session_id=sid)
        assert cancelled[1]["status"] == "cancelled"
        assert env.plugin.credentials.get(OWNER) == old

    run(env, scenario)


def test_session_is_username_bound_and_confirmation_cannot_be_replayed(env):
    save(env.plugin.credentials)

    async def scenario():
        sid = await prepare(env)
        env.module.request.username = "another-dashboard-user"
        for action in ("start", "refresh", "cancel"):
            result = await post(env, action, session_id=sid, channel="qq", confirmed=True)
            assert result[2] == 404
        env.module.request.query = {"session_id": sid}
        assert (await env.plugin.panel_credential_login_status())[2] == 404
        env.module.request.username = "admin"
        await post(env, "cancel", session_id=sid)
        assert (await post(env, "start", session_id=sid, channel="qq", confirmed=True))[2] == 409
        assert not env.control.instances
        assert env.plugin.credentials.get(OWNER) is not None

    run(env, scenario)


@pytest.mark.parametrize("channel", ["wx", "invalid", [], None])
def test_wrong_channel_does_not_clear_old_credential(env, channel):
    save(env.plugin.credentials)

    async def scenario():
        sid = await prepare(env)
        result = await post(env, "start", session_id=sid, channel=channel, confirmed=True)
        assert result[0] == "error" and result[2] in (400, 409)
        assert env.plugin.credentials.get(OWNER) is not None
        assert not env.control.instances

    run(env, scenario)


@pytest.mark.parametrize("change", ["credential", "mapping", "activity", "expiry"])
def test_stale_confirmation_does_not_delete_new_data(env, change):
    save(env.plugin.credentials)

    async def scenario():
        sid = await prepare(env)
        if change == "credential":
            save(env.plugin.credentials, headers={**HEADERS, "T-ACCESS-TOKEN": "FAKE_NEW_TOKEN"})
        elif change == "mapping":
            env.plugin._panel_login.mapping = lambda *args: (OTHER,)
        elif change == "activity":
            env.plugin.store.update_settings({"act_id": 99999})
        else:
            env.plugin._panel_login.sessions[sid]["expires"] = 0
        old = env.plugin.credentials.get(OWNER)
        result = await post(env, "start", session_id=sid, channel="qq", confirmed=True)
        assert result[0] == "error" and result[2] == 409
        assert env.plugin.credentials.get(OWNER) == old
        assert not env.control.instances

    run(env, scenario)


def test_activity_preflight_fails_before_deletion(env):
    save(env.plugin.credentials)
    env.plugin.store.update_settings({"activity_url": "", "act_id": 0, "activity_flow_map": {}})

    async def scenario():
        result = await post(env, "prepare", owner_qq=OWNER)
        assert result[2] == 409
        assert env.plugin.credentials.get(OWNER) is not None
        assert not env.plugin._panel_login.sessions

    run(env, scenario)


@pytest.mark.parametrize("channel", ["qq", "wx"])
def test_success_preserves_context_settings_history_and_other_initiated_records(env, channel):
    owner = WX_OWNER if channel == "wx" else OWNER
    headers = WX_HEADERS if channel == "wx" else HEADERS
    save(env.plugin.credentials, owner=owner, headers=headers, initiator_qq=OTHER,
         origin_platform_id="aiocqhttp", origin_group_id="123456", replace_related=False)
    save(env.plugin.credentials, owner="990000099", initiator_qq=OTHER, replace_related=False)
    other_record = env.plugin.credentials.get("990000099")
    env.plugin.store.set_supercore_reward_times("aiocqhttp", owner, {"daily_login_reward": "22:30"})
    before_users = copy.deepcopy(env.plugin.store.users)
    env.control.headers = {**headers, "T-ACCESS-TOKEN": "FAKE_RENEWED_TOKEN"}
    if channel == "wx":
        env.control.metadata["refresh_token"] = "FAKE_NEW_REFRESH_TOKEN"

    async def scenario():
        sid = await prepare(env, owner)
        instance = await start(env, sid, channel)
        assert env.plugin.credentials.get(owner) is None
        public = await status(env, sid)
        assert public["cleared"] is True and public["status"] == "waiting"
        assert public["qr"].startswith("data:image/jpeg" if channel == "wx" else "data:image/png")
        assert HEADERS["T-OPENID"] not in json.dumps(public)
        public = await finish(env, sid, instance)
        assert public["status"] == "saved" and "qr" not in public
        record = env.plugin.credentials.get(owner)
        assert record["headers"]["T-ACCESS-TOKEN"] == "FAKE_RENEWED_TOKEN"
        assert record["initiator_qq"] == OTHER
        assert record["origin_platform_id"] == "aiocqhttp" and record["origin_group_id"] == "123456"
        assert env.plugin.store.users == before_users
        assert env.plugin.credentials.get("990000099") == other_record
        assert len(env.control.refreshes) == 1
        assert instance.closed
        assert "FAKE_RENEWED_TOKEN" not in json.dumps(public)
        if channel == "wx":
            assert record["refresh_token"] == "FAKE_NEW_REFRESH_TOKEN"
        assert (await post(env, "cancel", session_id=sid))[1]["status"] == "saved"

    run(env, scenario)


@pytest.mark.parametrize("case", ["qq_other", "wx_other", "wx_uid", "unverified", "cross_type"])
def test_wrong_scanned_identity_never_saves_or_overwrites_other_accounts(env, case):
    is_wx = case.startswith("wx")
    owner = WX_OWNER if is_wx else OWNER
    headers = WX_HEADERS if is_wx else HEADERS
    save(env.plugin.credentials, owner=owner, headers=headers, initiator_qq=OWNER)
    save(env.plugin.credentials, owner=OTHER)
    other_record = env.plugin.credentials.get(OTHER)
    env.control.headers = dict(headers)
    if case == "qq_other":
        env.control.metadata["owner_qq"] = OTHER
    elif case == "wx_other":
        env.control.headers["T-OPENID"] = "FAKE_OTHER_WX_OPENID"
    elif case == "wx_uid":
        env.control.metadata["owner_qq"] = WX_NEW
    elif case == "cross_type":
        env.control.headers["T-ACCOUNT-TYPE"] = "wx"
    else:
        env.control.metadata["verified"] = False

    async def scenario():
        sid = await prepare(env, owner)
        instance = await start(env, sid, "wx" if is_wx else "qq")
        result = await finish(env, sid, instance)
        assert result["status"] == "failed" and result["cleared"] is True
        assert env.plugin.credentials.get(owner) is None
        assert env.plugin.credentials.get(OTHER) == other_record
        assert env.plugin.credentials.get(WX_NEW) is None
        assert not env.control.refreshes and instance.closed

    run(env, scenario)


def test_same_wechat_auth_migrates_pending_identity_without_changing_binding(env):
    env.plugin.credentials.save(WX_AUTH, WX_HEADERS, verified=True,
        consent_at="2026-11-03T00:00:00+00:00", initiator_qq=OTHER,
        origin_platform_id="aiocqhttp", origin_group_id="123456", pending_identity=True)
    env.plugin.store.set_supercore_reward_times("aiocqhttp", WX_AUTH, {"daily_login_reward": "22:30"})
    env.control.headers = dict(WX_HEADERS)
    env.control.metadata["owner_qq"] = WX_NEW

    async def scenario():
        sid = await prepare(env, WX_AUTH)
        instance = await start(env, sid, "wx")
        assert (await finish(env, sid, instance))["status"] == "saved"
        assert env.plugin.credentials.get(WX_AUTH) is None
        assert env.plugin.credentials.get(WX_NEW)["initiator_qq"] == OTHER
        assert env.plugin.store.supercore_reward_times("aiocqhttp", WX_NEW)["daily_login_reward"] == "22:30"

    run(env, scenario)


@pytest.mark.parametrize("failure", ["start", "network", "expired", "storage"])
def test_failures_report_cleared_state_and_do_not_restore_old_tokens(env, failure):
    save(env.plugin.credentials)
    if failure == "start":
        env.control.start_error = RuntimeError("FAKE_SECRET_MUST_NOT_LEAK")
    elif failure == "network":
        env.control.finish_error = env.module.CredentialError("network")
    elif failure == "expired":
        env.control.finish_error = env.module.CredentialError("scan", "expired")

    async def scenario():
        sid = await prepare(env)
        if failure == "start":
            assert (await post(env, "start", session_id=sid, channel="qq", confirmed=True))[0] == "json"
            await env.plugin._panel_login.sessions[sid]["task"]
            result = await status(env, sid)
        else:
            instance = await start(env, sid)
            if failure == "storage":
                def fail_save(*args, **kwargs):
                    raise env.module.CredentialError("activity", "storage")
                env.plugin.credentials.save = fail_save
            result = await finish(env, sid, instance)
        assert result["status"] == ("expired" if failure == "expired" else "failed")
        assert result["cleared"] is True and "qr" not in result
        assert "FAKE_SECRET_MUST_NOT_LEAK" not in str(result)
        assert env.plugin.credentials.get(OWNER) is None
        assert env.control.instances[-1].closed

    run(env, scenario)


@pytest.mark.parametrize("action", ["cancel", "expire", "delete", "close"])
def test_cancel_expiry_deletion_and_reload_prevent_even_late_results(env, action):
    save(env.plugin.credentials)
    env.control.ignore_cancel = True

    async def scenario():
        sid = await prepare(env)
        instance = await start(env, sid)
        if action == "cancel":
            result = await post(env, "cancel", session_id=sid)
            assert result[1]["status"] == "cancelled"
        elif action == "expire":
            env.plugin._panel_login._expire(sid)
            await asyncio.sleep(0)
            assert (await status(env, sid))["status"] == "expired"
        elif action == "delete":
            env.module.request.body = {"owner_qq": OWNER}
            assert await env.plugin.panel_delete_credential() == ("json", {"deleted": False})
        else:
            await env.plugin._panel_login.close()
        assert env.plugin.credentials.get(OWNER) is None
        assert instance.closed and not env.control.refreshes

    run(env, scenario)


def test_refresh_disposes_old_qr_and_cannot_save_its_late_result(env):
    save(env.plugin.credentials)
    env.control.ignore_cancel = True

    async def scenario():
        sid = await prepare(env)
        first = await start(env, sid)
        result = await post(env, "refresh", session_id=sid)
        assert result[1]["status"] == "starting"
        assert first.closed and env.plugin.credentials.get(OWNER) is None
        await asyncio.sleep(0)
        second = env.control.instances[-1]
        assert second is not first
        await asyncio.wait_for(second.ready.wait(), timeout=1)
        env.control.headers["T-ACCESS-TOKEN"] = "FAKE_FRESH_QR_TOKEN"
        assert (await finish(env, sid, second))["status"] == "saved"
        assert env.plugin.credentials.get(OWNER)["headers"]["T-ACCESS-TOKEN"] == "FAKE_FRESH_QR_TOKEN"

    run(env, scenario)


@pytest.mark.parametrize("change", ["credential", "mapping", "activity"])
def test_changes_during_scan_do_not_get_overwritten(env, change):
    save(env.plugin.credentials)

    async def scenario():
        sid = await prepare(env)
        instance = await start(env, sid)
        if change == "credential":
            save(env.plugin.credentials, headers={**HEADERS, "T-ACCESS-TOKEN": "FAKE_CONCURRENT_TOKEN"})
        elif change == "mapping":
            env.plugin._panel_login.mapping = lambda *args: (OTHER,)
        else:
            env.plugin.store.update_settings({"act_id": 99999})
        current = env.plugin.credentials.get(OWNER)
        assert (await finish(env, sid, instance))["status"] == "failed"
        assert env.plugin.credentials.get(OWNER) == current
        assert not env.control.refreshes

    run(env, scenario)


def test_multiple_confirmations_and_chat_login_do_not_create_parallel_scans(env):
    save(env.plugin.credentials)
    env.context.get_platform_inst("aiocqhttp").bot.members = [{"user_id": OWNER}]

    async def scenario():
        first = await prepare(env)
        second = await prepare(env)
        await start(env, first)
        for sid in (first, second):
            assert (await post(env, "start", session_id=sid, channel="qq", confirmed=True))[2] == 409
        replies = [reply async for reply in env.plugin.cmd_login(FakeEvent(sender=OWNER, text="超核凭证 登录"))]
        assert "管理页面" in str(replies[0].payload)
        assert OWNER not in env.plugin._login_sessions
        assert len(env.control.instances) == 1

    run(env, scenario)
