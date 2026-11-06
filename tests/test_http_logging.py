from __future__ import annotations

import asyncio
import json
import logging

import aiohttp

from core import avatars, qr_login as qr
from core.credentials import (
    CredentialStore,
    activity_scope,
    request_activity,
    resolve_claim_role,
)
from core.http_logging import log_request, log_response, request_url, sanitize
from core.log_buffer import PluginLogBuffer, attach_log_buffer, detach_log_buffer
from tests.test_activity import (
    CONSENT_AT,
    HEADERS,
    OPENID,
    OWNER,
    ROLE,
    SERVER_ID,
    Harness,
    envelope,
    info,
    quota,
)
from tests.test_qr_login import (
    FAKE_CODE,
    FAKE_LOGIN_SIG,
    FAKE_OPENID,
    FAKE_QQ,
    FAKE_QRSIG,
    FAKE_SKEY,
    FAKE_TICKET,
    FAKE_TOKEN,
    Scenario,
    login_page,
    run as run_qr_scenario,
)


def test_request_url_keeps_flow_parameters_and_redacts_auth_parameters():
    url = request_url(
        "https://bgw.xinyue.qq.com/amp2.WPESrv/WPEIndex",
        {"flowId": "522121", "actId": "31015", "access_token": "secret"},
    )

    assert "flowId=522121" in url
    assert "actId=31015" in url
    assert "access_token=%5BREDACTED%5D" in url
    assert "secret" not in url


def test_http_logs_expose_diagnostics_at_debug_without_auth_secrets(caplog):
    caplog.set_level(logging.DEBUG, logger="astrbot")
    url, started = log_request(
        "POST",
        "https://bgw.xinyue.qq.com/amp2.WPESrv/WPEIndex",
        params={"flowId": "522121", "actId": "31015"},
        headers={
            "T-ACCESS-TOKEN": "secret-token",
            "T-OPENID": "OPENID_VISIBLE_123",
            "T-APPID": "101813972",
            "T-ACCOUNT-TYPE": "qc",
        },
        body={"flow_id": 522121, "data": {"nickname": "测试"}},
    )
    log_response(
        "POST",
        url,
        200,
        started,
        body={"ret": 0, "access_token": "response-secret", "data": {"points": "1"}},
    )

    # Success should only emit DEBUG records, never INFO.
    info_records = [r for r in caplog.records if r.levelno == logging.INFO]
    assert info_records == []

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "http_request_debug method=POST" in text
    assert "flow_id=522121" in text
    assert "OPENID_VISIBLE_123" in text
    assert "points" in text
    assert "secret-token" not in text
    assert "response-secret" not in text
    assert "[REDACTED]" in text


def test_http_logs_emit_info_summary_on_http_or_business_failure(caplog):
    caplog.set_level(logging.INFO, logger="astrbot")
    url, started = log_request(
        "POST",
        "https://bgw.xinyue.qq.com/amp2.WPESrv/WPEIndex",
        params={"flowId": "522114", "actId": "31015"},
    )
    log_response(
        "POST",
        url,
        200,
        started,
        body={"ret": 0, "data": json.dumps({"ret": 40006, "status": 1, "errCode": 40006})},
    )
    info_messages = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert len(info_messages) == 1
    assert "http_response method=POST url=https://bgw.xinyue.qq.com/amp2.WPESrv/WPEIndex" in info_messages[0]
    assert "flow_id=522114" in info_messages[0]
    assert "status=200" in info_messages[0]
    assert "ret=0" in info_messages[0]
    assert "biz_ret=40006" in info_messages[0]
    assert "biz_status=1" in info_messages[0]
    assert "err_code=40006" in info_messages[0]


def test_issue29_review_receipt_samples_redact_all_secrets_and_keep_non_sensitive_fields(
    tmp_path, monkeypatch, caplog
):
    """Drive real request code paths with all 4 review-receipt samples + cookies at DEBUG."""
    astrbot_logger = logging.getLogger("astrbot")
    buffer = PluginLogBuffer(max_records=500)
    attach_log_buffer(astrbot_logger, buffer)
    caplog.set_level(logging.DEBUG, logger="astrbot")

    synth_token = "SYNTH_ACCESS_TOKEN_123456"
    synth_ptsigx = "SYNTH_PTSIGX_999"
    synth_pskey = "SYNTH_PSKEY_111"
    synth_skey = "SYNTH_SKEY_222"
    synth_pt4 = "SYNTH_PT4_333"
    synth_super = "SYNTH_SUPER_444"
    synth_qrsig = "SYNTH_QRSIG_555"
    synth_loginsig = "SYNTH_LOGIN_SIG_666"
    synth_code = "SYNTH_AUTH_CODE_777"

    store = CredentialStore(tmp_path)
    # 请求作用域在生产由设置解析得到；这里用测试期编号构造一份。
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo as _ZoneInfo

    from core.store import Store
    from conftest import apply_test_activity

    _FIXED_NOW = _dt(2026, 11, 2, 10, 0, tzinfo=_ZoneInfo("Asia/Shanghai"))
    scope_store = Store(tmp_path / "scope-data", clock=lambda: _FIXED_NOW)
    apply_test_activity(scope_store)
    scope = activity_scope(scope_store.settings_snapshot())
    store.save(
        "100001",
        {
            "T-OPENID": "SYNTH_OPENID_ABCDEF",
            "T-APPID": "101813972",
            "T-ACCESS-TOKEN": synth_token,
            "T-ACCOUNT-TYPE": "qc",
        },
        verified=True,
        consent_at=CONSENT_AT,
        team_id="88888",
        team_name="测试小队",
        role={
            **ROLE,
            "role_id": "SYNTH_ROLE_1",
            "game_open_id": "SYNTH_GAME_OPENID_123",
            "game_app_id": "SYNTH_APP_ID",
        },
        nickname="测试队员",
        avatar="https://thirdqq.qlogo.cn/g?b=oidb&k=SYNTH_K_TOKEN&s=100",
    )

    sample_522109_payload = {
        "ret": 0,
        "msg": "ok",
        "serialId": "AMS-12345",
        "data": json.dumps(
            {
                "ret": 0,
                "status": 0,
                "data": {
                    "exist": 1,
                    "team_id": "88888",
                    "team_name": "测试小队",
                    "team_mates": [
                        {
                            "Member_id": "1",
                            "uid": "100001",
                            "name": "测试队员",
                            "self": 1,
                            "leader": 1,
                            "gameOpenid": "SYNTH_GAME_OPENID_123",
                            "gameGopenid": "SYNTH_APP_ID",
                            "roleId": "SYNTH_ROLE_1",
                            "roleName": "RmljdGlvbmFsUm9sZQ==",
                            "partitionName": "RmljdGlvbmFsQXJlYQ==",
                            "partitionId": 1001,
                            "areaId": 1001,
                            "platId": 1,
                            "device": "android",
                            "avatar": "https://thirdqq.qlogo.cn/g?b=oidb&k=SYNTH_K_TOKEN&s=100",
                        }
                    ],
                },
            },
            ensure_ascii=False,
        ),
    }

    class MockActivityResponse:
        def __init__(self, payload):
            self.status = 200
            self._payload = payload

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def json(self, **kwargs):
            return self._payload

    class MockActivityClient:
        def __init__(self):
            self.items = [
                sample_522109_payload,
                {"ret": 0, "data": json.dumps({"ret": 0})},
            ]

        def post(self, url, **kwargs):
            return MockActivityResponse(self.items.pop(0))

    try:
        client = MockActivityClient()
        record = store.usable("100001")
        assert record is not None
        asyncio.run(
            request_activity(
                record["headers"], 522109, client=client, scope=scope
            )
        )
        asyncio.run(
            request_activity(
                record["headers"],
                522114,
                client=client,
                role=record["role"],
                scope=scope,
                nickname="测试队员",
                avatar="https://thirdqq.qlogo.cn/g?b=oidb&k=SYNTH_K_TOKEN&s=100",
            )
        )

        # Also drive real QRLogin flow with review receipt samples (OAuth JSONP, ptuiCB, cookies)
        from tests.test_qr_login import PNG, Response as QRResponse

        scenario = Scenario()
        scenario.statuses = ["66", "66", "67", "0"]
        scenario.overrides["xlogin"] = QRResponse(login_page(signature=synth_loginsig))

        scenario.overrides["qr"] = QRResponse(
            PNG,
            cookies=[("qrsig", synth_qrsig, "xui.ptlogin2.qq.com", "/ssl", True)],
        )
        ptui_cb_0 = (
            "ptuiCB('0','0','https://ssl.ptlogin2.graph.qq.com/check_sig?pttype=1&uin=100001"
            f"&service=ptqrlogin&nodirect=0&ptsigx={synth_ptsigx}"
            "&s_url=https%3A%2F%2Fgraph.qq.com%2Foauth2.0%2Flogin_jump','0','登录成功！', '测试昵称');"
        )
        poll_responses = [
            QRResponse("ptuiCB('66','0','','0','二维码未失效。', '');"),
            QRResponse("ptuiCB('66','0','','0','二维码未失效。', '');"),
            QRResponse("ptuiCB('67','0','','0','二维码认证中。', '');"),
            QRResponse(ptui_cb_0),
        ]
        scenario.overrides["poll"] = lambda _: poll_responses.pop(0)
        scenario.overrides["check_sig"] = QRResponse(
            status=302,
            location=qr.LOGIN_JUMP,
            cookies=[
                ("p_skey", synth_pskey, "graph.qq.com", "/", True),
                ("skey", synth_skey, "graph.qq.com", "/", True),
                ("pt4_token", synth_pt4, "graph.qq.com", "/", True),
                ("supertoken", synth_super, "graph.qq.com", "/", True),
                ("p_uin", "o100001", "graph.qq.com", "/", True),
            ],
        )
        scenario.overrides["authorize_post"] = lambda _: QRResponse(
            status=302,
            location=qr.BASE_CALLBACK
            + "?parent_domain=https%3A%2F%2Fact.supercore.qq.com&isMiloSDK=1&isPc=1"
            f"&code={synth_code}&state={scenario.state}",
        )
        scenario.overrides["exchange"] = lambda kwargs: QRResponse(
            f'try {{ {kwargs["params"]["callback"]}({{"iRet":"0","sMsg":"ok","openid":"SYNTH_OPENID_ABCDEF","access_token":"{synth_token}","expires_in":"5184000"}}); }} catch (e) {{}}'
        )
        scenario.overrides["me"] = QRResponse(
            json.dumps({"client_id": qr.ACTIVITY_APP_ID, "openid": "SYNTH_OPENID_ABCDEF"})
        )
        scenario.overrides["activity"] = QRResponse(json.dumps(sample_522109_payload))
        scenario.install(monkeypatch)

        async def run_qr():
            async with qr.QRLogin() as login:
                await login.start()
                return await login.finish("100001", scope=scope)

        asyncio.run(run_qr())

        # Log a raw cookie header string and raw value fallback through logger
        astrbot_logger.debug(
            "[超核签到] cookie_sample "
            f"p_skey={synth_pskey}; skey={synth_skey}; p_uin=o100001; "
            f"pt4_token={synth_pt4}; supertoken={synth_super}; qrsig={synth_qrsig}; "
            f"raw_token_echo={synth_token}"
        )

        combined = "\n".join(
            [r.getMessage() for r in caplog.records]
            + [row["message"] for row in buffer.snapshot(limit=500)]
        )

        for secret in (
            synth_token,
            synth_ptsigx,
            synth_pskey,
            synth_skey,
            synth_pt4,
            synth_super,
            synth_qrsig,
            synth_loginsig,
            synth_code,
            str(qr.hash33(synth_qrsig)),
            str(qr.hash33(synth_pskey, 5381)),
            scenario.state,
        ):
            assert secret and secret not in combined, f"Leaked secret: {secret}"

        # Non-sensitive fields must remain visible in DEBUG output
        for non_sensitive in (
            "100001",
            "SYNTH_OPENID_ABCDEF",
            "SYNTH_GAME_OPENID_123",
            "SYNTH_ROLE_1",
            "测试队员",
            "测试昵称",
            "o100001",
        ):
            assert non_sensitive in combined, f"Missing non-sensitive field: {non_sensitive}"
    finally:
        detach_log_buffer(astrbot_logger, buffer)
        buffer.close()


def test_issue29_info_log_volume_upper_bounds_for_qr_poll_and_daily_claim(
    tmp_path, monkeypatch, caplog
):
    """Verify INFO log line counts for successful QR poll, avatar download and daily claim."""
    caplog.set_level(logging.INFO, logger="astrbot")
    real_sleep = asyncio.sleep

    # 1. Successful QR login with repeated polling states ("66", "66", "66", "67", "67", "0")
    scenario = Scenario()
    scenario.statuses = ["66", "66", "66", "67", "67", "0"]
    run_qr_scenario(scenario, monkeypatch)
    qr_info_lines = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.INFO and r.getMessage().startswith("[超核签到]")
    ]
    # Upper bound at INFO for a successful QR login: 0 HTTP lines
    assert len(qr_info_lines) == 0

    # Verify at DEBUG that repeated "66" / "67" states are logged only on state transitions (3 transitions: 66 -> 67 -> 0)
    caplog.clear()
    caplog.set_level(logging.DEBUG, logger="astrbot")
    scenario2 = Scenario()
    scenario2.statuses = ["66", "66", "66", "67", "67", "0"]
    run_qr_scenario(scenario2, monkeypatch)
    poll_state_logs = [
        r.getMessage()
        for r in caplog.records
        if "qr_poll status=" in r.getMessage()
    ]
    assert poll_state_logs == [
        "[超核签到] qr_poll status=66",
        "[超核签到] qr_poll status=67",
        "[超核签到] qr_poll status=0",
    ]
    # 2. Successful daily claim at INFO level
    monkeypatch.setattr(qr.asyncio, "sleep", real_sleep)
    caplog.clear()
    caplog.set_level(logging.INFO, logger="astrbot")
    harness = Harness(tmp_path)

    async def run_claim():
        team = await harness.create()
        harness.save(OWNER)
        harness.client.responses.extend(
            [
                info(),
                quota(rewards={"522114": {"remain": 1, "giftQualified": 1}}),
                envelope({"ret": 0}),
                quota(rewards={"522114": {"remain": 0}}),
            ]
        )
        results = await harness.service.claim_daily(team["team_id"])
        assert [row["status"] for row in results] == [
            "no_credential",
            "no_credential",
            "claimed",
            "no_credential",
        ]

    asyncio.run(run_claim())
    claim_info_lines = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.INFO and r.getMessage().startswith("[超核签到]")
    ]
    # Upper bound at INFO for a successful scheduled claim: 0 lines
    assert len(claim_info_lines) == 0

    # 3. Successful avatar download at INFO level emits 0 INFO lines
    caplog.clear()

    class AvatarResp:
        status = 200
        headers = {"Content-Type": "image/png"}
        content_length = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        @property
        def content(self):
            return self

        async def iter_chunked(self, size):
            from io import BytesIO
            from PIL import Image

            buf = BytesIO()
            Image.new("RGB", (8, 8), (10, 20, 30)).save(buf, format="PNG")
            yield buf.getvalue()

    class AvatarSession:
        def get(self, url, **kwargs):
            return AvatarResp()

    data_uri = asyncio.run(
        avatars._download(AvatarSession(), "https://q1.qlogo.cn/g?b=qq&nk=100001&s=100")
    )
    assert data_uri and data_uri.startswith("data:image/")
    avatar_info_lines = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.INFO and r.getMessage().startswith("[超核签到]")
    ]
    assert len(avatar_info_lines) == 0
