"""Invented protocol fixtures only: no real QQ identities, cookies or responses."""

import asyncio
import copy
import json
import traceback
from http.cookies import SimpleCookie
from urllib.parse import urlencode, urlsplit

import aiohttp
import pytest
from yarl import URL

from core import qr_login as qr
from core.credentials import CredentialError

FAKE_QQ = "10000000001"
OTHER_FAKE_QQ = "10000000002"
FAKE_TOKEN = "FAKE_ACCESS_TOKEN_NOT_VALID"
FAKE_OPENID = "FAKE_OPENID_NOT_VALID"
FAKE_QRSIG = "FAKE_QRSIG_NOT_VALID"
FAKE_LOGIN_SIG = "FAKE_LOGIN_SIG_NOT_VALID"
FAKE_SKEY = "FAKE_P_SKEY_NOT_VALID"
FAKE_TICKET = "FAKE_PTSIGX_NOT_VALID"
FAKE_CODE = "FAKE_AUTH_CODE_NOT_VALID"
PNG = b"\x89PNG\r\n\x1a\nFAKE_PNG_FOR_MOCK_TRANSPORT_ONLY"


def oauth_page():
    # Same construction style as Q.ptlogin2; every value is invented test data.
    return """<html><script>
Q.clientId = "101813972";
Q.loginJumpUrl = "https://graph.qq.com/oauth2.0/login_jump";
Q.ptlogin2 = function () {
    var loginUrl = "https://xui.ptlogin2.qq.com/cgi-bin/xlogin?appid=716027609&daid=383&style=33&target=self&s_url="
        + encodeURIComponent(Q.loginJumpUrl) + "&pt_3rd_aid=" + Q.clientId
        + "&theme=2&verify_theme=&hide_border=1";
    return loginUrl;
};
</script></html>"""


def login_page(version="99112233", build="fakebuild01", signature=""):
    return """<html><script>
var pt = {
    appid: encodeURIComponent("716027609"),
    daid: encodeURIComponent("383"),
    pt_3rd_aid: encodeURIComponent("101813972"),
    lang: encodeURIComponent("2052"),
    style: encodeURIComponent("40"),
    s_url: "https://graph.qq.com/oauth2.0/login_jump",
    login_sig: "%s",
    ptui_version: encodeURIComponent("%s")
};
</script><script src="https://qq-web.cdn-go.cn/monorepo/%s/ptlogin/js/c_login_2.js"></script></html>""" % (
        signature,
        version,
        build,
    )


def callback(status="0", scanned=FAKE_QQ):
    success = (
        qr.CHECK_SIG
        + "?"
        + urlencode({"uin": scanned, "ptsigx": FAKE_TICKET, "s_url": qr.LOGIN_JUMP})
        if status == "0"
        else ""
    )
    return (
        "ptuiCB("
        + ",".join(
            json.dumps(value)
            for value in [status, "0", success, "0", "FAKE_STATUS", "FAKE_NICKNAME"]
        )
        + ");"
    )


def team_payload():
    team = {
        "exist": 1,
        "team_id": "990000001",
        "team_name": "Fake team",
        "team_mates": [{
            "self": 1,
            "uid": FAKE_QQ,
            "partitionName": "RmljdGlvbmFsQXJlYQ==",
            "partitionId": 1001,
            "roleName": "RmljdGlvbmFsUm9sZQ==",
            "roleId": "317823",
            "gameOpenid": "FAKE_GAME_OPEN_ID",
            "gameGopenid": "1112123139",
            "areaId": 1001,
            "platId": 1,
            "name": "虚构昵称",
            "avatar": "https://example.invalid/avatar.jpg",
        }],
    }
    return {"ret": 0, "data": json.dumps({"ret": 0, "status": 0, "data": team})}


class Response:
    def __init__(self, body=b"", status=200, location="", cookies=()):
        self.status = status
        self.headers = {"Location": location} if location else {}
        self.body = body.encode() if isinstance(body, str) else body
        self.cookies = cookies
        self.content = self
        self.session = None

    async def __aenter__(self):
        for name, value, domain, path, secure in self.cookies:
            cookie = SimpleCookie()
            cookie[name] = value
            cookie[name]["domain"] = domain
            cookie[name]["path"] = path
            cookie[name]["secure"] = secure
            self.session.cookie_jar.update_cookies(
                cookie, URL("https://" + domain.lstrip(".") + path)
            )
        return self

    async def __aexit__(self, *args):
        pass

    async def iter_chunked(self, size):
        for offset in range(0, len(self.body), size):
            yield self.body[offset : offset + size]

    async def json(self, **kwargs):
        return json.loads(self.body)


class Scenario:
    def __init__(self):
        self.overrides = {}
        self.statuses = ["66", "67", "0"]
        self.exchange_wrapper = True
        self.requests = []
        self.sessions = []
        self.sleeps = []
        self.state = None
        self.qr_instance = None

    def factory(self, **kwargs):
        session = Session(self, kwargs["cookie_jar"])
        assert kwargs["trust_env"] is False
        self.sessions.append(session)
        return session

    async def sleep(self, seconds):
        assert seconds == 3
        self.sleeps.append(seconds)

    def install(self, monkeypatch):
        monkeypatch.setattr(qr.aiohttp, "ClientSession", self.factory)
        monkeypatch.setattr(qr.asyncio, "sleep", self.sleep)

    def response(self, session, method, url, kwargs):
        endpoint = urlsplit(url).path
        if endpoint == "/oauth2.0/authorize":
            stage = "oauth_get" if method == "GET" else "authorize_post"
        else:
            stage = {
                "/oauth2.0/show": "oauth_show",
                "/cgi-bin/xlogin": "xlogin",
                "/ssl/ptqrshow": "qr",
                "/ssl/ptqrlogin": "poll",
                "/check_sig": "check_sig",
                "/oauth2.0/login_jump": "login_jump",
                "/ams/userLoginSvr": "exchange",
                "/oauth2.0/me": "me",
                "/amp2.WPESrv/WPEIndex": "activity",
            }[endpoint]
        assert kwargs.get("allow_redirects") is False
        self.requests.append((stage, method, url, copy.deepcopy(kwargs)))
        if stage == "oauth_get":
            self.state = qr._query(url)["state"]
        if stage in ("me", "activity"):
            assert not list(session.cookie_jar)
            if self.qr_instance:
                assert self.qr_instance._config == {}
                assert self.qr_instance._state == self.qr_instance._ui == ""
                assert self.qr_instance._oauth_url == self.qr_instance._xlogin_url == ""
        if stage in self.overrides:
            override = self.overrides[stage]
            if isinstance(override, Exception):
                raise override
            return override(kwargs) if callable(override) else override
        if stage == "oauth_get":
            return Response(
                status=302, location=qr.SHOW + "?client_id=" + qr.ACTIVITY_APP_ID
            )
        if stage == "oauth_show":
            return Response(oauth_page())
        if stage == "xlogin":
            return Response(
                login_page(),
                cookies=[
                    ("pt_login_sig", FAKE_LOGIN_SIG, "xui.ptlogin2.qq.com", "/", True)
                ],
            )
        if stage == "qr":
            return Response(
                PNG,
                cookies=[("qrsig", FAKE_QRSIG, "xui.ptlogin2.qq.com", "/ssl", True)],
            )
        if stage == "poll":
            return Response(callback(self.statuses.pop(0)))
        if stage == "check_sig":
            cookies = [
                ("p_skey", "FAKE_WRONG_DOMAIN_SKEY", "xui.ptlogin2.qq.com", "/", True),
                ("p_skey", FAKE_SKEY, "graph.qq.com", "/", True),
                ("p_uin", "o00" + FAKE_QQ, "graph.qq.com", "/", True),
                ("ptnick_" + FAKE_QQ, "FAKE_PRIVATE_COOKIE", "graph.qq.com", "/", True),
            ]
            return Response(status=302, location=qr.LOGIN_JUMP, cookies=cookies)
        if stage == "login_jump":
            return Response("<html>FAKE login-jump page</html>")
        if stage == "authorize_post":
            return Response(
                status=302,
                location=qr.BASE_CALLBACK
                + "?"
                + urlencode(dict(qr.CALLBACK_PARAMS, code=FAKE_CODE, state=self.state)),
            )
        if stage == "exchange":
            payload = {
                "iRet": "0",
                "openid": FAKE_OPENID,
                "access_token": FAKE_TOKEN,
                "expires_in": "5184000",
            }
            response = kwargs["params"]["callback"] + "(" + json.dumps(payload) + ");"
            if self.exchange_wrapper:
                response = "try{" + response + "}catch(e){}"
            return Response(response)
        if stage == "me":
            return Response(
                json.dumps({"client_id": qr.ACTIVITY_APP_ID, "openid": FAKE_OPENID})
            )
        return Response(json.dumps(team_payload()))


class Session:
    def __init__(self, scenario, jar):
        self.scenario = scenario
        self.cookie_jar = jar
        self.closed = False

    def request(self, method, url, **kwargs):
        assert not self.closed
        response = self.scenario.response(self, method, url, kwargs)
        response.session = self
        return response

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)

    async def close(self):
        self.closed = True


# 登录流程需要本期请求作用域（Referer / team_info 编号）。生产环境由
# 设置解析得到，这里给一份固定值，单元测试不依赖活动页。
def scope():
    return {
        "act_id": 31015,
        "via_source": "C31015",
        "referer": (
            "https://act.supercore.qq.com/supercore/act/"
            "ab0922188bc984de4a956f78c6bcd7ce4/"
        ),
        "origin": "https://act.supercore.qq.com",
        "allowed": {
            "team_info": 522109,
            "team_points": 522121,
            "quota": 521971,
            "daily_checkin": 522114,
        },
        "allowed_ids": frozenset({522109, 522121, 521971, 522114}),
        "team_ids": frozenset({522109, 522121}),
        "exempt_ids": frozenset({522114}),
    }


def run(scenario, monkeypatch):
    scenario.install(monkeypatch)

    async def main():
        async with qr.QRLogin() as login:
            scenario.qr_instance = login
            assert await login.start() == PNG
            return await login.finish(FAKE_QQ, scope=scope())

    return asyncio.run(main())


def assert_disposed(scenario):
    assert scenario.sessions
    for session in scenario.sessions:
        assert session.closed
        assert not list(session.cookie_jar)
    if scenario.qr_instance:
        assert scenario.qr_instance._session is None
        assert scenario.qr_instance._config == {}
        assert scenario.qr_instance._state == scenario.qr_instance._ui == ""


def assert_safe(error, caplog):
    visible = (
        str(error)
        + repr(error)
        + repr(vars(error))
        + "".join(traceback.format_exception(type(error), error, error.__traceback__))
        + caplog.text
    )
    for secret in (
        FAKE_QQ,
        FAKE_TOKEN,
        FAKE_OPENID,
        FAKE_QRSIG,
        FAKE_LOGIN_SIG,
        FAKE_SKEY,
        FAKE_TICKET,
        FAKE_CODE,
        "ptnick_" + FAKE_QQ,
    ):
        assert secret not in visible


@pytest.mark.parametrize("wrapped", [False, True], ids=["bare", "empty-try-catch"])
def test_complete_protocol_serial_polling_and_exact_requests(monkeypatch, wrapped):
    scenario = Scenario()
    scenario.exchange_wrapper = wrapped
    headers, metadata = run(scenario, monkeypatch)
    assert headers == {
        "T-APPID": qr.ACTIVITY_APP_ID,
        "T-ACCOUNT-TYPE": "qc",
        "T-OPENID": FAKE_OPENID,
        "T-ACCESS-TOKEN": FAKE_TOKEN,
    }
    assert metadata == {
        "verified": True,
        "team_id": "990000001",
        "team_name": "Fake team",
        "role": {
            "partition_name": "RmljdGlvbmFsQXJlYQ==",
            "partition_id": 1001,
            "role_name": "RmljdGlvbmFsUm9sZQ==",
            "role_id": "317823",
            "game_open_id": "FAKE_GAME_OPEN_ID",
            "game_app_id": "1112123139",
            "device": "android",
            "area_id": 1001,
            "plat_id": 1,
            "flag": 0,
        },
        "nickname": "虚构昵称",
        "avatar": "https://example.invalid/avatar.jpg",
        "self_name": "虚构昵称",
    }
    assert scenario.sleeps == [3, 3, 3]
    stages = [request[0] for request in scenario.requests]
    assert stages == [
        "oauth_get",
        "oauth_show",
        "xlogin",
        "qr",
        "poll",
        "poll",
        "poll",
        "check_sig",
        "login_jump",
        "authorize_post",
        "exchange",
        "me",
        "activity",
    ]
    for stage, _, _, kwargs in scenario.requests:
        if stage == "poll":
            params = kwargs["params"]
            assert params["ptqrtoken"] == str(qr.hash33(FAKE_QRSIG))
            assert params["login_sig"] == FAKE_LOGIN_SIG
            assert params["pt_uistyle"] == "40"
            assert params["js_ver"] == "99112233"
            assert params["pt_js_version"] == "fakebuild01"
            assert params["aid"] != params["pt_3rd_aid"]
        if stage == "authorize_post":
            assert kwargs["data"]["g_tk"] == str(qr.hash33(FAKE_SKEY, 5381))
            assert kwargs["data"]["state"] == scenario.state
            assert kwargs["data"]["redirect_uri"] == qr.FULL_CALLBACK
        if stage == "exchange":
            assert kwargs["params"]["redirect_uri"] == qr.BASE_CALLBACK
            assert kwargs["params"]["qc_code"] == FAKE_CODE
        if stage == "activity":
            assert kwargs["params"]["flowId"] == "522109"
    assert_disposed(scenario)


def test_optional_callback_extension_preserves_verified_login(monkeypatch, caplog):
    scenario = Scenario()
    scenario.overrides["poll"] = Response(
        callback()[:-2] + ',"FAKE_CALLBACK_EXTENSION_NOT_VALID");'
    )
    headers, metadata = run(scenario, monkeypatch)
    assert metadata["verified"] is True
    assert headers["T-OPENID"] == FAKE_OPENID
    assert "FAKE_CALLBACK_EXTENSION_NOT_VALID" not in repr((headers, metadata))
    assert "FAKE_CALLBACK_EXTENSION_NOT_VALID" not in caplog.text
    assert_disposed(scenario)


@pytest.mark.parametrize(
    ("case", "expected_stage", "expected_status"),
    [
        ("http", "poll_http", "302"),
        ("encoding", "poll_encoding", "unknown"),
        ("callback", "poll_callback", "unknown"),
        ("verification", "poll_state", "316"),
        ("redirect", "poll_redirect", "0"),
        ("sensitive_status", "poll_state", "unknown"),
    ],
)
def test_poll_diagnostics_never_echo_response_fields(
    case, expected_stage, expected_status, monkeypatch, caplog
):
    scenario = Scenario()
    responses = {
        "http": Response(status=302, location="https://invalid.example/"),
        "encoding": Response(b"\xff" + FAKE_TOKEN.encode()),
        "callback": Response("window.FAKE_SECRET()"),
        "verification": Response(callback(status="316")),
        "redirect": Response("ptuiCB('0','0','','0','FAKE','FAKE');"),
        "sensitive_status": Response(callback(status=FAKE_QQ)),
    }
    scenario.overrides["poll"] = responses[case]
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert (caught.value.stage, caught.value.status) == (
        expected_stage,
        expected_status,
    )
    assert FAKE_QQ not in repr(vars(caught.value))
    assert FAKE_TOKEN not in repr(vars(caught.value))
    assert not any(stage == "exchange" for stage, *_ in scenario.requests)
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


@pytest.mark.parametrize(
    "stage",
    [
        "oauth_get",
        "xlogin",
        "poll",
        "check_sig",
        "exchange",
        "me",
        "activity",
    ],
)
def test_http_failures_at_every_stage_are_safe(stage, monkeypatch, caplog):
    scenario = Scenario()
    scenario.overrides[stage] = Response(
        "FAKE sensitive body " + FAKE_TOKEN + FAKE_QQ, status=503
    )
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert caught.value.category == "network"
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


@pytest.mark.parametrize("stage", ["oauth_get", "poll", "exchange"])
def test_network_exceptions_never_surface_request_material(stage, monkeypatch, caplog):
    scenario = Scenario()
    scenario.overrides[stage] = aiohttp.ClientConnectionError(
        FAKE_TOKEN + FAKE_QQ + FAKE_SKEY
    )
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert caught.value.category == "network"
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


@pytest.mark.parametrize("status", ["65", "68", "999", "10000000001"])
def test_expiry_refusal_unknown_and_risk_stop_polling(status, monkeypatch, caplog):
    scenario = Scenario()
    scenario.statuses = [status]
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert caught.value.category == "scan"
    assert (
        "重新发送" in str(caught.value)
        if status == "65"
        else "管理页面" in str(caught.value)
    )
    assert len(scenario.sleeps) == 1
    assert not any(stage == "exchange" for stage, *_ in scenario.requests)
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


@pytest.mark.parametrize(
    "payload",
    [
        "ptuiCB('0','0','" + FAKE_TOKEN + "','0','x','x');alert('FAKE_JS');",
        "ptuiCB('0','0',window.FAKE_SECRET,'0','x','x')",
        "ptuiCB('0','0','','0','x','x')",
        "ptuiCB('0','0','x','0','\\q','x')",
        "<html>Device verification " + FAKE_QQ + "</html>",
        pytest.param("ptuiCB('0','0','x','0','x','x','x','x');", id="eight-arguments"),
    ],
)
def test_malformed_scan_callbacks_are_not_executed(payload, monkeypatch, caplog):
    scenario = Scenario()
    scenario.overrides["poll"] = Response(payload)
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert caught.value.category == "scan"
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


@pytest.mark.parametrize(
    "destination",
    [
        "https://evil.invalid/oauth2.0/show",
        "http://graph.qq.com/oauth2.0/show",
        "https://graph.qq.com/unknown",
        "https://graph.qq.com:443/oauth2.0/show",
        "https://user@graph.qq.com/oauth2.0/show",
        "https://graph.qq.com/oauth2.0/show#fragment",
        "https://graph.qq.com/oauth2.0/%73how",
    ],
)
def test_redirect_allowlist_is_exact(destination, monkeypatch):
    scenario = Scenario()
    scenario.overrides["oauth_get"] = Response(status=302, location=destination)
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert caught.value.category == "authorization"
    assert len(scenario.requests) == 1
    assert_disposed(scenario)


def test_redirect_loop_has_a_bound(monkeypatch):
    scenario = Scenario()
    scenario.overrides["oauth_show"] = Response(status=302, location=qr.SHOW)
    with pytest.raises(CredentialError):
        run(scenario, monkeypatch)
    assert len(scenario.requests) == qr.MAX_REDIRECTS + 1
    assert_disposed(scenario)


@pytest.mark.parametrize(
    "change",
    [
        "state",
        "parent_domain",
        "isPc",
        "isMiloSDK",
        "path",
        "host",
        "duplicate",
        "extra",
        "fragment",
    ],
)
def test_complete_callback_identity_is_validated(change, monkeypatch):
    scenario = Scenario()

    def response(kwargs):
        params = dict(qr.CALLBACK_PARAMS, code=FAKE_CODE, state=scenario.state)
        base = qr.BASE_CALLBACK
        if change in params:
            params[change] = "FAKE_WRONG"
        if change == "path":
            base += "/extra"
        if change == "host":
            base = base.replace("supercore.qq.com", "evil.invalid")
        if change == "extra":
            params["unexpected"] = "FAKE_VALUE"
        location = base + "?" + urlencode(params)
        if change == "duplicate":
            location += "&state=" + scenario.state
        if change == "fragment":
            location += "#FAKE_FRAGMENT"
        return Response(status=302, location=location)

    scenario.overrides["authorize_post"] = response
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert caught.value.category == "authorization"
    assert not any(stage == "exchange" for stage, *_ in scenario.requests)
    assert_disposed(scenario)


@pytest.mark.parametrize(
    "payload",
    [
        {"iRet": 1, "openid": FAKE_OPENID, "access_token": FAKE_TOKEN},
        {"iRet": False, "openid": FAKE_OPENID, "access_token": FAKE_TOKEN},
        {"iRet": FAKE_QQ, "openid": FAKE_OPENID, "access_token": FAKE_TOKEN},
        {"iRet": "0", "openid": {FAKE_QQ: FAKE_TOKEN}, "access_token": FAKE_TOKEN},
        {"iRet": "0", "openid": FAKE_OPENID, "access_token": "FAKE\r\nTOKEN"},
        {"iRet": "0", "openid": FAKE_OPENID},
    ],
)
def test_exchange_business_and_schema_failure(payload, monkeypatch, caplog):
    scenario = Scenario()
    scenario.overrides["exchange"] = lambda kwargs: Response(
        kwargs["params"]["callback"] + "(" + json.dumps(payload) + ");"
    )
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert caught.value.category == "exchange"
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


@pytest.mark.parametrize(
    "kind",
    [
        "callback",
        "trailing",
        "duplicate",
        "malformed",
        "guarded_callback",
        "catch_statement",
        "missing_catch",
    ],
)
def test_jsonp_is_strict_and_secret_safe(kind, monkeypatch, caplog):
    scenario = Scenario()

    def response(kwargs):
        name = kwargs["params"]["callback"]
        body = json.dumps(
            {"iRet": 0, "openid": FAKE_OPENID, "access_token": FAKE_TOKEN}
        )
        if kind in {"callback", "guarded_callback"}:
            name = "FAKE_WRONG_CALLBACK"
        if kind == "duplicate":
            body = '{"iRet": 0,"iRet": 0,"access_token":"' + FAKE_TOKEN + '"}'
        if kind == "malformed":
            body = "{" + FAKE_TOKEN
        result = name + "(" + body + ");"
        if kind == "trailing":
            result += "alert('" + FAKE_QQ + "');"
        if kind in {"guarded_callback", "guarded_trailing"}:
            result = "try{" + result + "}catch(e){}"
        elif kind == "catch_statement":
            result = "try{" + result + "}catch(e){window.FAKE();}"
        elif kind == "try_statement":
            result = "try{window.FAKE();" + result + "}catch(e){}"
        elif kind == "missing_catch":
            result = "try{" + result + "}"
        if kind == "guarded_trailing":
            result += "window.FAKE();"
        return Response(result)

    scenario.overrides["exchange"] = response
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert caught.value.category == "exchange"
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


@pytest.mark.parametrize(
    "payload",
    [
        {"client_id": qr.LOGIN_COMPONENT_APP_ID, "openid": FAKE_OPENID},
        {"client_id": qr.ACTIVITY_APP_ID, "openid": "FAKE_DIFFERENT_OPENID"},
        {"client_id": [qr.ACTIVITY_APP_ID], "openid": FAKE_OPENID},
        {"error": 1, "error_description": FAKE_TOKEN + FAKE_QQ},
        {FAKE_QQ: FAKE_TOKEN},
    ],
)
def test_me_checks_application_and_openid_before_activity(payload, monkeypatch, caplog):
    scenario = Scenario()
    scenario.overrides["me"] = Response(json.dumps(payload))
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert caught.value.category == "authorization"
    assert not any(stage == "activity" for stage, *_ in scenario.requests)
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


def test_qr_login_succeeds_when_exist_is_zero(monkeypatch):
    scenario = Scenario()
    payload = team_payload()
    business = json.loads(payload["data"])
    business["data"]["exist"] = 0
    payload["data"] = json.dumps(business)
    scenario.overrides["activity"] = Response(json.dumps(payload))
    headers, metadata = run(scenario, monkeypatch)
    assert headers["T-ACCOUNT-TYPE"] == "qc"
    assert metadata["verified"] is True
    assert metadata["team_id"] is None
    assert metadata["role"] == {}
    assert_disposed(scenario)


@pytest.mark.parametrize(
    "case",
    [
        "scanned",
        "cookie",
        "owner",
        "no_self",
        "business",
    ],
)
def test_identity_and_activity_failures_never_return_credentials(
    case, monkeypatch, caplog
):
    scenario = Scenario()
    if case == "scanned":
        scenario.overrides["poll"] = Response(callback(scanned=OTHER_FAKE_QQ))
    elif case == "cookie":
        scenario.overrides["check_sig"] = Response(
            status=302,
            location=qr.LOGIN_JUMP,
            cookies=[("p_uin", "o" + OTHER_FAKE_QQ, "graph.qq.com", "/", True)],
        )
    else:
        payload = team_payload()
        business = json.loads(payload["data"])
        team = business["data"]
        if case == "owner":
            team["team_mates"][0]["uid"] = OTHER_FAKE_QQ
        elif case == "no_team":
            team["exist"] = 0
        elif case == "no_self":
            team["team_mates"][0]["self"] = 0
        elif case == "multi_self":
            team["team_mates"].append(dict(team["team_mates"][0]))
        elif case == "self_type":
            team["team_mates"][0]["self"] = "1"
        elif case == "uid_type":
            team["team_mates"][0]["uid"] = int(FAKE_QQ)
        elif case == "business":
            business["ret"] = 7001
        payload["data"] = json.dumps(business)
        scenario.overrides["activity"] = Response(json.dumps(payload))
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert caught.value.category == ("activity" if case == "business" else "identity")
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


def test_dynamic_login_values_are_fetched_each_session(monkeypatch):
    scenario = Scenario()
    scenario.overrides["xlogin"] = Response(
        login_page("99112244", "fakebuild02", "FAKE_PAGE_LOGIN_SIG")
    )
    run(scenario, monkeypatch)
    poll = next(kwargs for stage, _, _, kwargs in scenario.requests if stage == "poll")
    assert poll["params"]["js_ver"] == "99112244"
    assert poll["params"]["pt_js_version"] == "fakebuild02"
    assert poll["params"]["login_sig"] == "FAKE_PAGE_LOGIN_SIG"


@pytest.mark.parametrize("stage", ["oauth_show", "xlogin"])
def test_unrelated_script_bindings_do_not_block_login(stage, monkeypatch):
    scenario = Scenario()
    page = (
        oauth_page() if stage == "oauth_show" else login_page(signature=FAKE_LOGIN_SIG)
    )
    scenario.overrides[stage] = Response(
        page
        + """<script>
function firstWidget() { var unusedLabel = "FAKE_FIRST"; }
function secondWidget() { var unusedLabel = "FAKE_SECOND"; }
</script>"""
    )
    _, metadata = run(scenario, monkeypatch)
    assert metadata["verified"] is True
    assert_disposed(scenario)


def appended_application_page():
    return """<script>
var loginUrl = "FAKE_OUTSIDE_SCOPE";
Q.ptlogin2 = function () {
    var loginUrl = "https://graph.qq.com/oauth2.0/login_jump";
    loginUrl = "https://xui.ptlogin2.qq.com/cgi-bin/xlogin?appid=716027609&daid=383&style=33&s_url="
        + encodeURIComponent(loginUrl);
    var application = Q.getParameter("client_id") || "";
    application && (loginUrl += ("&pt_3rd_aid=" + application));
};
</script>"""


def test_component_reassignment_and_response_query_append(monkeypatch):
    scenario = Scenario()
    scenario.overrides["oauth_show"] = Response(appended_application_page())
    _, metadata = run(scenario, monkeypatch)
    assert metadata["verified"] is True
    url = next(url for stage, _, url, _ in scenario.requests if stage == "xlogin")
    assert qr._query(url)["pt_3rd_aid"] == qr.ACTIVITY_APP_ID
    assert qr._query(url)["s_url"] == qr.LOGIN_JUMP
    assert_disposed(scenario)


@pytest.mark.parametrize(
    "query", ["", "?client_id=990000000", "?client_id=101813972&client_id=101813972"]
)
def test_component_append_rejects_missing_wrong_or_duplicate_application(
    query, monkeypatch, caplog
):
    scenario = Scenario()
    scenario.overrides["oauth_get"] = Response(status=302, location=qr.SHOW + query)
    scenario.overrides["oauth_show"] = Response(appended_application_page())
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert not any(stage == "qr" for stage, _, _, _ in scenario.requests)
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


@pytest.mark.parametrize(
    "replacement",
    [
        "var application = window.FAKE_UNKNOWN;",
        'var application = Q.FAKE_UNKNOWN("client_id");',
        'var application = Q.getParameter("client_id"); application = window.FAKE_UNKNOWN;',
    ],
)
def test_component_does_not_guess_unknown_application_expressions(
    replacement, monkeypatch, caplog
):
    scenario = Scenario()
    scenario.overrides["oauth_show"] = Response(
        appended_application_page().replace(
            'var application = Q.getParameter("client_id") || "";', replacement
        )
    )
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert not any(stage == "qr" for stage, _, _, _ in scenario.requests)
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


@pytest.mark.parametrize(
    "source",
    [
        """<script>var base = "https://qq-web.cdn-go.cn/monorepo/fakebuild03/ptlogin/js/";
var script = base + "c_login_2.js";</script>""",
        r"""<script>document.write('<script src="https://qq-web.cdn-go.cn/monorepo/fakebuild03/ptlogin/js/c_login_2.js"><\/script>');</script>""",
    ],
)
def test_dynamic_build_from_inline_loader(source, monkeypatch):
    scenario = Scenario()
    old = '<script src="https://qq-web.cdn-go.cn/monorepo/fakebuild01/ptlogin/js/c_login_2.js"></script>'
    scenario.overrides["xlogin"] = Response(
        login_page(signature=FAKE_LOGIN_SIG).replace(old, source)
    )
    run(scenario, monkeypatch)
    poll = next(kwargs for stage, _, _, kwargs in scenario.requests if stage == "poll")
    assert poll["params"]["pt_js_version"] == "fakebuild03"
    assert_disposed(scenario)


def test_conflicting_loader_builds_are_rejected(monkeypatch, caplog):
    scenario = Scenario()
    scenario.overrides["xlogin"] = Response(
        login_page()
        + '<script>var base = "https://qq-web.cdn-go.cn/monorepo/fakebuild99/ptlogin/js/";</script>'
    )
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert not any(stage == "qr" for stage, _, _, _ in scenario.requests)
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


@pytest.mark.parametrize(
    "stage,body",
    [
        ("oauth_show", "redirect uri is illegal " + FAKE_QQ),
        ("oauth_show", oauth_page().replace("716027609", "999999999")),
        (
            "oauth_show",
            oauth_page().replace(
                'Q.clientId = "101813972"', "Q.clientId = window.FAKE_SECRET"
            ),
        ),
        (
            "xlogin",
            login_page().replace(
                'encodeURIComponent("99112233")', 'execute("' + FAKE_TOKEN + '")'
            ),
        ),
        ("xlogin", login_page().replace("fakebuild01", "")),
        ("xlogin", login_page().replace("101813972", "999999999")),
        ("qr", "<html>FAKE device lock " + FAKE_QQ + "</html>"),
    ],
)
def test_missing_dynamic_configuration_and_risk_controls_stop(
    stage, body, monkeypatch, caplog
):
    scenario = Scenario()
    scenario.overrides[stage] = Response(body)
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert "管理页面" in str(caught.value)
    assert_safe(caught.value, caplog)
    assert_disposed(scenario)


def test_literal_parsing_and_hash_seeds():
    assert qr.hash33("abc") == 108966
    assert qr.hash33("abc", 5381) == 193485963
    assert qr._literal(r"'FAKE\x5f\u4e2d\'\\'") == "FAKE_中'\\"
    assert (
        qr._scan_callback("ptuiCB('66','0','','0','等待扫码','FAKE_NICK');")[0] == "66"
    )
    with pytest.raises(ValueError):
        qr._scan_callback("ptuiCB('66','0','','0','FAKE','FAKE');window.FAKE();")


def test_cookie_domain_path_secure_constraints():
    async def main():
        jar = aiohttp.CookieJar()
        cookie = SimpleCookie()
        cookie["qrsig"] = FAKE_QRSIG
        cookie["qrsig"]["path"] = "/ssl"
        cookie["qrsig"]["secure"] = True
        jar.update_cookies(cookie, URL(qr.QR_SHOW))
        assert jar.filter_cookies(URL(qr.QR_POLL))["qrsig"].value == FAKE_QRSIG
        assert not jar.filter_cookies(URL(qr.XLOGIN))
        assert not jar.filter_cookies(URL(qr.AUTHORIZE))
        assert not jar.filter_cookies(URL(qr.QR_POLL.replace("https:", "http:")))
        jar.clear()

    asyncio.run(main())


def test_sessions_are_isolated_and_close_is_idempotent(monkeypatch):
    scenario = Scenario()
    scenario.install(monkeypatch)

    async def main():
        first, second = qr.QRLogin(), qr.QRLogin()
        await first.start()
        first_state = first._state
        await second.start()
        assert first._state != second._state
        assert first._session is not second._session
        assert first._session.cookie_jar is not second._session.cookie_jar
        await first.close()
        await first.close()
        assert second._state != first_state
        assert list(second._session.cookie_jar)
        await second.close()
        with pytest.raises(CredentialError):
            await first.start()

    asyncio.run(main())
    assert_disposed(scenario)


def test_cancellation_discards_login_material(monkeypatch):
    scenario = Scenario()
    scenario.install(monkeypatch)

    async def cancel(_):
        raise asyncio.CancelledError

    monkeypatch.setattr(qr.asyncio, "sleep", cancel)

    async def main():
        login = qr.QRLogin()
        await login.start()
        with pytest.raises(asyncio.CancelledError):
            await login.finish(FAKE_QQ, scope=scope())
        assert login._closed
        assert login._config == {}
        assert login._state == ""

    asyncio.run(main())
    assert_disposed(scenario)


def test_poll_wait_limit_cleans_up(monkeypatch):
    scenario = Scenario()
    scenario.statuses = ["66", "67"]
    monkeypatch.setattr(qr, "MAX_POLLS", 2)
    with pytest.raises(CredentialError) as caught:
        run(scenario, monkeypatch)
    assert caught.value.category == "scan"
    assert len(scenario.sleeps) == 2
    assert_disposed(scenario)


def test_wechat_qr_login_start_poll_exchange_and_verify(monkeypatch):
    wx_openid = "oWebAuthOpenid00000000000005"
    wx_activity_uid = "oActH5Uid0000000000000000005"
    wx_uuid = "041FakeWxUuid123"
    jpeg_bytes = b"\xff\xd8\xff\xe0FAKE_JPEG_QR"
    calls = []

    class WxSession:
        def __init__(self, **kwargs):
            self.closed = False

        def request(self, method, url, **kwargs):
            calls.append((method, url, kwargs))
            if url == qr.WX_QRCONNECT:
                return Response(
                    f'<html><img class="qrcode" src="/connect/qrcode/{wx_uuid}" /></html>'
                )
            if url == qr.WX_QRCODE_PREFIX + wx_uuid:
                return Response(jpeg_bytes)
            if url == qr.WX_POLL:
                poll_count = sum(1 for _, u, _ in calls if u == qr.WX_POLL)
                if poll_count == 1:
                    return Response("window.wx_errcode=408;window.wx_code='';")
                return Response(f"window.wx_errcode=405;window.wx_code='{FAKE_CODE}';")
            if url == qr.WX_CODE_EXCHANGE:
                inner = json.dumps({
                    "access_token": FAKE_TOKEN,
                    "refresh_token": "FAKE_WX_REFRESH_TOKEN",
                    "openid": wx_openid,
                    "expires_in": 7200,
                })
                return Response(json.dumps({"iRet": 0, "sMsg": inner}))
            raise AssertionError(f"Unexpected URL: {url}")

        def post(self, url, **kwargs):
            calls.append(("POST", url, kwargs))
            team = {
                "exist": 1,
                "team_id": "990000001",
                "team_name": "Fake team",
                "team_mates": [
                    {"self": 0, "uid": "100001", "Member_id": "1"},
                    {"self": 0, "uid": "100002", "Member_id": "2"},
                    {"self": 0, "uid": "100003", "Member_id": "3"},
                    {"self": 0, "uid": "100004", "Member_id": "4"},
                    {
                        "self": 1,
                        "uid": wx_activity_uid,
                        "Member_id": "5",
                        "partitionName": "RmljdGlvbmFsQXJlYQ==",
                        "partitionId": 1001,
                        "roleName": "RmljdGlvbmFsUm9sZQ==",
                        "roleId": "317823",
                        "gameOpenid": "FAKE_GAME_OPEN_ID",
                        "gameGopenid": "wx5f5e2ad064dcdefc",
                        "areaId": 1001,
                        "platId": 1,
                        "name": "虚构微信队员",
                        "avatar": "https://example.invalid/wx.jpg",
                    },
                ],
            }
            return Response(json.dumps({"ret": 0, "data": json.dumps({"ret": 0, "status": 0, "data": team})}))

        async def close(self):
            self.closed = True

    async def fast_sleep(_):
        return None

    monkeypatch.setattr(qr.aiohttp, "ClientSession", WxSession)
    monkeypatch.setattr(qr.asyncio, "sleep", fast_sleep)

    async def main():
        async with qr.WeChatQRLogin() as login:
            img = await login.start()
            assert img == jpeg_bytes
            headers, meta = await login.finish(FAKE_QQ, scope=scope())
            assert headers == {
                "T-OPENID": wx_openid,
                "T-ACCESS-TOKEN": FAKE_TOKEN,
                "T-APPID": qr.WX_APP_ID,
                "T-ACCOUNT-TYPE": "wx",
            }
            assert meta["verified"] is True
            assert meta["owner_qq"] == wx_activity_uid
            assert meta["self_member_id"] == "5"
            assert meta["refresh_token"] == "FAKE_WX_REFRESH_TOKEN"
    asyncio.run(main())
