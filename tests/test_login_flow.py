"""Issue #6: passive private interactions and protected management routes."""

from __future__ import annotations

import asyncio
import importlib
import json

import pytest

from test_plugin_smoke import FakeEvent, load_plugin

OWNER = "990000001"  # Invented test-only QQ identity.
OTHER = "990000002"


async def collect(generator):
    return [result async for result in generator]


def private(text="超核 登录", owner=OWNER, platform="aiocqhttp"):
    event = FakeEvent(sender=owner, group_id="", text=text)
    event.unified_msg_origin = f"{platform}:FriendMessage:{owner}"
    event.get_platform_id = lambda: platform
    return event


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
        event = FakeEvent(sender=OWNER, text="超核 登录")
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
        assert module.CONSENT_TEXT in result.payload[1]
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
        await entered.wait()
        assert not plugin._consent_pending("aiocqhttp", OWNER)
        assert await collect(plugin.credential_message(private("同意"))) == []
        assert plugin._login_sessions[OWNER]["task"] is None
        if cancel:
            await collect(plugin.cmd_delete_credential(private("超核 删除凭证")))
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


@pytest.mark.parametrize(
    "category,reason",
    [
        ("authorization", None),
        ("exchange", None),
        ("identity", None),
        ("scan", "expired"),
        ("network", None),
        ("activity", None),
    ],
)
def test_failed_scan_discards_session_and_never_saves(
    tmp_path, monkeypatch, category, reason
):
    module, plugin, context, _ = setup(tmp_path)
    closed = []

    class FailedLogin:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            closed.append(True)

        async def start(self):
            return b"FAKE_QR_PNG"

        async def finish(self, owner):
            raise module.CredentialError(category, reason)

    monkeypatch.setattr(module, "QRLogin", FailedLogin)

    async def scenario():
        await collect(plugin.cmd_login(private()))
        event = private("同意")
        await collect(plugin.credential_message(event))
        task = plugin._login_sessions[OWNER]["task"]
        await task
        assert len(event.sent) == 2  # QR and safe terminal explanation.
        assert event.sent[0].payload[0] == "chain"
        assert OWNER not in event.sent[1].payload[1]
        assert not plugin._login_sessions
        assert not plugin.credentials.rows()
        assert closed == [True]

    asyncio.run(scenario())
    assert not context.sent
    assert not list(tmp_path.rglob("*.png"))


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

        async def finish(self, owner):
            entered.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(module, "QRLogin", WaitingLogin)

    async def scenario():
        await collect(plugin.cmd_login(private()))
        await collect(plugin.credential_message(private("同意")))
        await entered.wait()
        plugin.store.update_settings({"bindings": []})
        assert await collect(plugin.cmd_delete_credential(private("超核 删除凭证")))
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
    for text in ("超核", "超核 开启", "超核 登录 T-OPENID: FAKE_OPENID"):
        assert not gate.filter(private(text), {})
    assert gate.filter(private(), {})
    assert gate.filter(private("超核 删除凭证"), {})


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
    assert len(client.calls) == 1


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

        async def finish(self, owner):
            return dict(HEADERS), {
                "verified": True,
                "team_id": 123,
                "team_name": "虚构测试队",
            }

    monkeypatch.setattr(module, "QRLogin", SuccessfulLogin)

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
        "application",
        "identity",
        "expired",
        "unknown",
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
        # Owner QQ is intentionally exposed only in authenticated credential metadata.
        listed[1]["credentials"] = [
            {key: value for key, value in row.items() if key != "owner_qq"}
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
