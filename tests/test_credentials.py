import asyncio
import copy
import json
import stat
import sys
from datetime import datetime

import pytest
from cryptography.fernet import Fernet

from core.credentials import (
    CredentialError,
    CredentialStore,
    parse_headers,
    verify_owner,
)


OWNER = "990000001"
OTHER = "990000002"
TOKEN = "FAKE_ACCESS_TOKEN_NEVER_VALID"
OPENID = "FAKE_OPENID_NEVER_VALID"
COOKIE = "FAKE_LOGIN_COOKIE_NEVER_VALID"
HEADERS = {
    "T-OPENID": OPENID,
    "T-APPID": "101813972",
    "T-ACCESS-TOKEN": TOKEN,
    "T-ACCOUNT-TYPE": "qc",
}
CONSENT_AT = "2026-11-03T00:00:00+00:00"


# 请求作用域在生产环境由设置解析得到，这里给一份固定值：
# 团队级流程不带角色，每日签到积分不带 via_source。
def scope(flows=None):
    allowed = dict(FLOWS if flows is None else flows)
    return {
        "act_id": 31015,
        "via_source": "C31015",
        "referer": (
            "https://act.supercore.qq.com/supercore/act/"
            "ab0922188bc984de4a956f78c6bcd7ce4/"
        ),
        "origin": "https://act.supercore.qq.com",
        "allowed": allowed,
        "allowed_ids": frozenset(allowed.values()),
        "team_ids": frozenset(
            allowed[key] for key in ("team_info", "team_points") if key in allowed
        ),
        "exempt_ids": frozenset(
            allowed[key] for key in ("daily_checkin",) if key in allowed
        ),
    }


FLOWS = {
    "quota": 521971,
    "team_info": 522109,
    "team_points": 522121,
    "daily_checkin": 522114,
    "paid_checkin": 522115,
    "share_daily_task": 521989,
    "claim_daily_task": 521972,
    "daily_login_reward": 521975,
    "login_streak_7": 521976,
    "login_streak_15": 521979,
    "login_streak_28": 521980,
    "daily_spend_reward": 521973,
    "team_gift": 522113,
    "team_points_10": 522116,
    "team_points_50": 522117,
    "team_points_100": 522118,
    "team_points_200": 522119,
    "team_points_300": 522120,
    "spend_198": 521990,
    "spend_328": 521991,
    "spend_648": 521974,
    "spend_1280": 521981,
    "spend_1980": 521982,
    "spend_3280": 521983,
}
ROLE = {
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
}


def member(**changes):
    result = {
        "partitionName": ROLE["partition_name"],
        "partitionId": ROLE["partition_id"],
        "roleName": ROLE["role_name"],
        "roleId": ROLE["role_id"],
        "gameOpenid": ROLE["game_open_id"],
        "gameGopenid": ROLE["game_app_id"],
        "areaId": ROLE["area_id"],
        "platId": ROLE["plat_id"],
        "name": "虚构昵称",
        "avatar": "https://example.invalid/avatar.jpg",
    }
    result.update(changes)
    return result


def save(store, owner=OWNER, headers=None, **kwargs):
    store.save(
        owner,
        headers or HEADERS,
        verified=True,
        consent_at=CONSENT_AT,
        team_id=123,
        team_name="虚构测试队",
        role=ROLE,
        nickname="虚构昵称",
        avatar="https://example.invalid/avatar.jpg",
        **kwargs,
    )


def team_payload(*, uid=OWNER, encoded=False):
    business = {
        "ret": 0,
        "status": 0,
        "data": {
            "exist": 1,
            "team_id": 123,
            "team_name": "虚构测试队",
            "team_mates": [
                {"self": 0, "uid": OTHER},
                {"self": 1, "uid": uid, **member()},
            ],
        },
    }
    return {"ret": 0, "data": json.dumps(business) if encoded else business}


class Response:
    def __init__(self, payload, status=200):
        self.payload, self.status = payload, status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self, **kwargs):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class Client:
    def __init__(self, payload, status=200):
        self.payload, self.status, self.calls = payload, status, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return Response(self.payload, self.status)


def verify(payload, *, headers=None, owner=OWNER, scanned=None, status=200):
    client = Client(payload, status)
    result = asyncio.run(
        verify_owner(
            headers or HEADERS, owner, scanned_qq=scanned, client=client, scope=scope()
        )
    )
    return result, client


def test_entire_record_encrypted_reopen_modes_and_no_logs(tmp_path, caplog):
    store = CredentialStore(tmp_path)
    save(store)
    assert set(item.name for item in tmp_path.iterdir()) == {
        "credentials.key",
        "credentials.enc",
    }
    for path in tmp_path.iterdir():
        # Windows exposes only the read-only bit, not POSIX user/group ACLs.
        if sys.platform != "win32":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        content = path.read_bytes()
        for secret in (OWNER, TOKEN, OPENID, COOKIE, f"ptnick_{OWNER}", "虚构测试队"):
            assert secret.encode() not in content
    decrypted = json.loads(
        Fernet(store.key_path.read_bytes()).decrypt(store.data_path.read_bytes())
    )
    assert decrypted[OWNER]["headers"] == HEADERS
    reopened = CredentialStore(tmp_path)
    assert reopened.get(OWNER)["headers"] == HEADERS
    row = reopened.rows()[0]
    assert set(row) == {
        "owner_qq",
        "initiator_qq",
        "team_id",
        "team_name",
        "nickname",
        "avatar",
        "verified",
        "consent_at",
        "last_used_at",
        "invalid",
        "origin_platform_id",
        "origin_group_id",
        "account_type",
    }
    assert row["account_type"] == "qc"
    assert row["verified"] is True and row["invalid"] is False
    assert datetime.fromisoformat(row["last_used_at"]).tzinfo is not None
    assert row["consent_at"] == CONSENT_AT
    assert not caplog.records
    for secret in (TOKEN, OPENID, COOKIE):
        assert secret not in json.dumps(row)


def test_replacement_global_and_deletion(tmp_path):
    store = CredentialStore(tmp_path)
    save(store)
    updated = {**HEADERS, "T-ACCESS-TOKEN": "FAKE_REPLACEMENT_TOKEN"}
    save(store, headers=updated)
    assert len(store.rows()) == 1
    assert CredentialStore(tmp_path).get(OWNER)["headers"] == updated
    assert store.delete(OWNER) is True
    assert store.delete(OWNER) is False
    assert CredentialStore(tmp_path).rows() == []
    assert CredentialStore(tmp_path).get(OWNER) is None
    assert (
        json.loads(
            Fernet(store.key_path.read_bytes()).decrypt(store.data_path.read_bytes())
        )
        == {}
    )


def test_returned_records_cannot_mutate_store(tmp_path):
    store = CredentialStore(tmp_path)
    save(store)
    store.get(OWNER)["headers"]["T-ACCESS-TOKEN"] = "FAKE_MUTATION"
    store.rows()[0]["owner_qq"] = OTHER
    assert store.get(OWNER)["headers"] == HEADERS
    assert store.rows()[0]["owner_qq"] == OWNER


@pytest.mark.parametrize(
    "damage", ["missing_key", "bad_key", "wrong_key", "bad_data", "bad_structure"]
)
def test_corruption_fails_closed_without_overwriting(tmp_path, damage):
    store = CredentialStore(tmp_path)
    save(store)
    if damage == "missing_key":
        store.key_path.unlink()
    elif damage == "bad_key":
        store.key_path.write_bytes(b"FAKE_INVALID_KEY")
    elif damage == "wrong_key":
        store.key_path.write_bytes(Fernet.generate_key())
    elif damage == "bad_data":
        store.data_path.write_bytes(b"FAKE_BROKEN_CIPHERTEXT")
    else:
        store.data_path.write_bytes(
            Fernet(store.key_path.read_bytes()).encrypt(b'{"bad": {}}')
        )
    before = store.data_path.read_bytes()
    with pytest.raises(CredentialError) as error:
        CredentialStore(tmp_path)
    assert error.value.category == "activity"
    assert store.data_path.read_bytes() == before
    if damage == "missing_key":
        assert not store.key_path.exists()


def test_live_instance_missing_key_cannot_replace_data(tmp_path):
    store = CredentialStore(tmp_path)
    save(store)
    before = store.data_path.read_bytes()
    store.key_path.unlink()
    with pytest.raises(CredentialError):
        store.delete(OWNER)
    assert store.data_path.read_bytes() == before
    assert store.get(OWNER) is not None


def test_failed_atomic_write_preserves_records_and_only_encrypted_temporary(
    tmp_path, monkeypatch
):
    store = CredentialStore(tmp_path)
    save(store)
    before = store.data_path.read_bytes()

    def fail_replace(source, destination):
        content = (
            source.read_bytes()
            if hasattr(source, "read_bytes")
            else open(source, "rb").read()
        )
        for secret in (TOKEN, OPENID, OWNER):
            assert secret.encode() not in content
        raise OSError("FAKE_ERROR_WITH_" + TOKEN)

    monkeypatch.setattr("core.credentials.os.replace", fail_replace)
    with pytest.raises(CredentialError) as error:
        store.delete(OWNER)
    assert TOKEN not in str(error.value)
    assert store.data_path.read_bytes() == before
    assert store.get(OWNER) is not None
    assert len(list(tmp_path.iterdir())) == 2


@pytest.mark.parametrize("curl", [False, True])
def test_parse_discards_cookies_and_other_fields(curl):
    lines = [f"{name.lower()}: {value}" for name, value in HEADERS.items()]
    lines += [f"Cookie: ptnick_{OWNER}={COOKIE}", "X-Fake-Extra: FAKE_DISCARDED"]
    content = (
        "curl 'https://example.invalid/' "
        + " ".join("-H '" + line + "'" for line in lines)
        if curl
        else "\n".join(lines)
    )
    assert parse_headers(content) == HEADERS
    assert COOKIE not in json.dumps(parse_headers(content))


def test_curl_parsing_never_executes_and_handles_options():
    text = (
        "curl https://example.invalid/ --header='T-OPENID: "
        + OPENID
        + "' -H'T-APPID: 101813972' -H 'T-ACCESS-TOKEN: "
        + TOKEN
        + "' --header 'T-ACCOUNT-TYPE: qc' --data '$(FAKE_NOT_A_COMMAND)'"
    )
    assert parse_headers(text) == HEADERS


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "curl -H 'unterminated",
        "T-OPENID: FAKE_ONLY",
        "\n".join(f"{k}: {v}" for k, v in HEADERS.items())
        + "\nT-OPENID: FAKE_DUPLICATE",
    ],
)
def test_invalid_header_input_safe(text):
    with pytest.raises(CredentialError) as error:
        parse_headers(text)
    assert error.value.category == "activity"
    assert TOKEN not in str(error.value)
    assert OPENID not in str(error.value)


@pytest.mark.parametrize("encoded", [False, True])
def test_verification_uses_nested_business_and_only_522109(encoded):
    result, client = verify(team_payload(encoded=encoded), scanned=OWNER)
    assert result == {
        "verified": True,
        "team_id": 123,
        "team_name": "虚构测试队",
        "role": ROLE,
        "nickname": "虚构昵称",
        "avatar": "https://example.invalid/avatar.jpg",
        "self_name": "虚构昵称",
    }
    assert len(client.calls) == 1
    url, kwargs = client.calls[0]
    assert url == "https://bgw.xinyue.qq.com/amp2.WPESrv/WPEIndex"
    assert kwargs["params"] == {"flowId": "522109", "actId": "31015"}
    assert kwargs["json"]["flow_id"] == 522109
    assert kwargs["allow_redirects"] is False
    assert "Cookie" not in kwargs["headers"]
    assert COOKIE not in json.dumps(
        {key: value for key, value in kwargs.items() if key != "timeout"}
    )


def test_no_team_verification_succeeds_for_qq_and_scanned_wx():
    payload = team_payload()
    payload["data"]["data"]["exist"] = 0
    result, _ = verify(payload, scanned=OWNER)
    assert result == {
        "verified": True,
        "team_id": None,
        "team_name": None,
        "role": {},
        "nickname": "",
        "avatar": "",
    }
    wx_openid = "oWebAuthOpenid00000000000005"
    wx_headers = {**HEADERS, "T-OPENID": wx_openid, "T-ACCOUNT-TYPE": "wx"}
    wx_res, _ = verify(payload, owner=None, scanned=wx_openid, headers=wx_headers)
    assert wx_res == {
        "verified": True,
        "team_id": None,
        "team_name": None,
        "role": {},
        "nickname": "",
        "avatar": "",
        "owner_qq": wx_openid,
        "pending_identity": True,
    }
    with pytest.raises(CredentialError) as error:
        verify(payload, headers=wx_headers)
    assert error.value.reason == "no_team"


@pytest.mark.parametrize(
    "change",
    [
        "missing_self",
        "duplicate_self",
        "self_bool",
        "uid_int",
        "uid_empty",
        "mate_object",
        "mates_object",
        "wrong_uid",
        "wrong_level",
        "team_id_bool",
        "team_name_object",
    ],
)
def test_identity_failures(change):
    payload = team_payload()
    team = payload["data"]["data"]
    if False:
        pass
    elif change == "missing_self":
        team["team_mates"][1]["self"] = 0
    elif change == "duplicate_self":
        team["team_mates"].append(copy.deepcopy(team["team_mates"][1]))
    elif change == "self_bool":
        team["team_mates"][1]["self"] = True
    elif change == "self_string":
        team["team_mates"][1]["self"] = "1"
    elif change in {"uid_int", "uid_empty", "uid_object", "wrong_uid"}:
        team["team_mates"][1]["uid"] = {
            "uid_int": int(OWNER),
            "uid_empty": "",
            "uid_object": {},
            "wrong_uid": OTHER,
        }[change]
    elif change == "mate_object":
        team["team_mates"].append(None)
    elif change == "mates_object":
        team["team_mates"] = {}
    elif change == "wrong_level":
        payload["data"]["team_mates"] = team.pop("team_mates")
    elif change == "team_id_bool":
        team["team_id"] = True
    elif change == "team_name_object":
        team["team_name"] = {}
    with pytest.raises(CredentialError) as error:
        verify(payload, scanned=OWNER)
    expected_reason = {
        "no_team": "no_team",
        "missing_self": "missing_self",
        "duplicate_self": "multiple_self",
        "wrong_uid": "mismatch",
    }.get(change, "malformed_identity")
    assert error.value.reason == expected_reason
    assert error.value.category == "identity"
    assert OWNER not in str(error.value)


@pytest.mark.parametrize(
    "payload",
    [
        {"ret": 7001, "msg": TOKEN},
        {"ret": False, "data": {}},
        {"ret": 0, "data": TOKEN},
        {"ret": 0, "data": {"ret": 1, "status": 0}},
        {"ret": 0, "data": {"ret": 0, "status": 1}},
        {"ret": 0, "data": []},
        None,
    ],
)
def test_business_failures_are_safe(payload, caplog):
    with pytest.raises(CredentialError) as error:
        verify(payload)
    assert error.value.category == "activity"
    assert TOKEN not in str(error.value)
    assert not caplog.records


def test_management_wx_only_unchecked_and_qr_rejects():
    wx_headers = {**HEADERS, "T-ACCOUNT-TYPE": "wx"}
    payload = team_payload(uid="FAKE_WX_" + "x" * 20)
    assert verify(payload, headers=wx_headers)[0]["verified"] is False
    for headers, scanned in [(HEADERS, None), (wx_headers, OWNER)]:
        with pytest.raises(CredentialError) as error:
            verify(payload, headers=headers, scanned=scanned)
        assert error.value.category == "identity"
    for uid in ("FAKE_SHORT", "9" * 28, " " * 28):
        with pytest.raises(CredentialError):
            verify(team_payload(uid=uid), headers=wx_headers)


def test_scanned_owner_mismatch_fails_before_request():
    client = Client(team_payload())
    with pytest.raises(CredentialError) as error:
        asyncio.run(
            verify_owner(HEADERS, OWNER, scanned_qq=OTHER, client=client, scope=scope())
        )
    assert error.value.category == "identity"
    assert error.value.reason == "mismatch"
    assert client.calls == []


@pytest.mark.parametrize("status", [302, 403, 500])
def test_http_failures_never_echo_payload(status):
    with pytest.raises(CredentialError) as error:
        verify({"message": TOKEN}, status=status)
    assert error.value.category == "network"
    assert TOKEN not in str(error.value)


def test_network_and_decode_errors_do_not_echo_exception(caplog):
    for exception, category in [
        (RuntimeError(TOKEN + OPENID + COOKIE), "network"),
        (ValueError(TOKEN), "activity"),
    ]:
        with pytest.raises(CredentialError) as error:
            verify(exception)
        assert error.value.category == category
        assert error.value.__suppress_context__ is True
        assert all(secret not in str(error.value) for secret in (TOKEN, OPENID, COOKIE))
    assert not caplog.records


def test_metadata_cannot_echo_credentials():
    payload = team_payload()
    payload["data"]["data"]["team_name"] = TOKEN
    with pytest.raises(CredentialError):
        verify(payload)


def test_fixed_error_messages():
    assert TOKEN not in str(CredentialError(TOKEN, reason=TOKEN))
    assert CredentialError(TOKEN, reason=TOKEN).reason is None
    assert "过期" in str(CredentialError("scan", reason="expired"))
    assert "管理页面" in str(CredentialError("scan", reason="fallback"))
    identity_reasons = (
        "no_team",
        "missing_self",
        "multiple_self",
        "malformed_identity",
        "mismatch",
    )
    messages = {r: str(CredentialError("identity", reason=r)) for r in identity_reasons}
    assert len(set(messages.values())) == len(identity_reasons)
    assert "这个账号还没有加入活动小队" in messages["no_team"]
    assert "无法确认扫码账号的身份，请重新扫码" in messages["missing_self"]

@pytest.mark.parametrize(
    "field,value",
    [
        ("owner_qq", True),
        ("owner_qq", "FAKE_NOT_QQ"),
        ("verified", 1),
        ("consent_at", "2026-11-03T00:00:00"),
        ("team_id", True),
        ("team_id", -1),
        ("team_id", "FAKE_NOT_ID"),
        ("team_name", TOKEN),
        ("headers", {**HEADERS, "Cookie": COOKIE}),
        ("headers", {**HEADERS, "T-ACCESS-TOKEN": 123}),
    ],
)
def test_store_rejects_malformed_inputs_without_data_write(tmp_path, field, value):
    store = CredentialStore(tmp_path)
    fields = dict(
        owner_qq=OWNER,
        headers=HEADERS,
        verified=True,
        consent_at=CONSENT_AT,
        team_id=123,
        team_name="虚构测试队",
    )
    fields[field] = value
    with pytest.raises(CredentialError) as error:
        store.save(**fields)
    assert store.rows() == []
    assert not store.data_path.exists()
    assert all(
        secret not in str(error.value) for secret in (TOKEN, OPENID, COOKIE, OWNER)
    )


def test_store_rejects_symlink_files(tmp_path):
    external = tmp_path / "outside"
    external.write_bytes(Fernet.generate_key())
    directory = tmp_path / "store"
    directory.mkdir()
    try:
        (directory / "credentials.key").symlink_to(external)
    except OSError as error:
        pytest.skip(f"当前 Windows 会话没有创建符号链接的权限：{error}")
    with pytest.raises(CredentialError):
        CredentialStore(directory)


def test_invalid_credentials_are_persistent_unusable_and_relogin_replaces_revision(
    tmp_path,
):
    store = CredentialStore(tmp_path)
    save(store)
    original = store.usable(OWNER)
    revision = original["revision"]
    assert len(revision) == 32
    store.mark_used(OWNER)
    assert store.get(OWNER)["revision"] == revision
    assert store.mark_invalid(OWNER, expected_headers=HEADERS) is True
    assert store.usable(OWNER) is None
    restored = CredentialStore(tmp_path)
    assert restored.get(OWNER)["invalid"] is True
    assert restored.usable(OWNER) is None
    save(restored)
    assert restored.usable(OWNER)["revision"] != revision
    assert restored.usable(OWNER)["owner_qq"] == OWNER
    assert "revision" not in restored.rows()[0]


def test_old_inflight_error_cannot_invalidate_newly_saved_credentials(tmp_path):
    store = CredentialStore(tmp_path)
    save(store)
    replacement = {**HEADERS, "T-ACCESS-TOKEN": "FAKE_NEW_ACCESS_TOKEN"}
    save(store, headers=replacement)
    current = store.get(OWNER)
    assert store.mark_invalid(OWNER, expected_headers=HEADERS) is False
    store.mark_used(OWNER, expected_headers=HEADERS)
    assert store.get(OWNER) == current
    assert store.usable(OWNER)["headers"] == replacement


def test_unverified_record_never_becomes_usable_via_mapping_or_mark_used(tmp_path):
    store = CredentialStore(tmp_path)
    store.save(
        OWNER,
        {**HEADERS, "T-ACCOUNT-TYPE": "wx"},
        verified=False,
        consent_at=CONSENT_AT,
        team_id=123,
        team_name="虚构微信队",
    )
    assert store.usable(OWNER) is None
    store.mark_used(OWNER)
    assert store.usable(OWNER) is None
    assert store.get(OWNER)["owner_qq"] == OWNER


def test_legacy_encrypted_record_remains_usable_after_authorization_migration(tmp_path):
    store = CredentialStore(tmp_path)
    save(store)
    before_row = store.rows()[0]
    legacy = store.get(OWNER)
    legacy.pop("revision")
    legacy.pop("authorization_id")
    cipher = Fernet(store.key_path.read_bytes())
    store.data_path.write_bytes(cipher.encrypt(json.dumps({OWNER: legacy}).encode()))
    restored = CredentialStore(tmp_path)
    current = restored.usable(OWNER)
    assert current["headers"] == legacy["headers"]
    assert current["role"] == legacy["role"]
    assert restored.rows()[0] == before_row
    assert restored.is_current(current)
    reopened = CredentialStore(tmp_path)
    assert reopened.authorization_id(OWNER) == restored.authorization_id(OWNER)
    for secret in (OWNER, TOKEN, OPENID):
        assert secret.encode() not in restored.data_path.read_bytes()


def test_legacy_record_without_role_migrates_and_refreshes_same_token(tmp_path):
    store = CredentialStore(tmp_path)
    save(store)
    legacy = store.get(OWNER)
    for field in ("role", "nickname", "avatar"):
        legacy.pop(field)
    cipher = Fernet(store.key_path.read_bytes())
    store.data_path.write_bytes(cipher.encrypt(json.dumps({OWNER: legacy}).encode()))
    restored = CredentialStore(tmp_path)
    current = restored.get(OWNER)
    assert current["role"] == {}
    assert current["headers"] == legacy["headers"]
    assert current["revision"] == legacy["revision"]
    assert set(restored.rows()[0]).isdisjoint({"role", "headers", "revision"})
    assert restored.update_identity(
        OWNER, expected_headers=legacy["headers"], team_id=123,
        team_name="虚构测试队", role=ROLE,
        nickname="虚构昵称", avatar="https://example.invalid/avatar.jpg",
    )
    updated = restored.get(OWNER)
    assert updated["role"] == ROLE and updated["headers"] == legacy["headers"]
    assert updated["revision"] != legacy["revision"]


def test_shared_activity_request_rejects_any_mutating_flow_before_http():
    from core.credentials import request_activity

    # 白名单来自本期解析结果；不在名单里的编号一律在发请求前拒绝。
    read_only = scope({"quota": 521971, "team_info": 522109})
    for flow in (522113, 522115, 522116, 522106, 522108, 522112, 521972):
        client = Client({})
        with pytest.raises(CredentialError):
            asyncio.run(request_activity(HEADERS, flow, client=client, scope=read_only))
        assert client.calls == []


@pytest.mark.parametrize(
    "changes,device,flag",
    [({}, "android", 0), ({"platId": 0}, "ios", 0),
     ({"device": "ios", "flag": 1}, "ios", 1)],
)
def test_role_fallbacks_are_canonical(changes, device, flag):
    from core.credentials import role_from_member

    role = role_from_member(member(**changes))
    assert role == {**ROLE, "plat_id": changes.get("platId", 1),
                    "device": device, "flag": flag}


def test_role_conflict_and_missing_role_are_rejected():
    from core.credentials import role_from_member

    for changes in ({"role_id": ROLE["role_id"], "roleId": "different"},
                    {"plat_id": 1, "platId": 0}, {"device": "windows"}):
        with pytest.raises(CredentialError):
            role_from_member(member(**changes))
    incomplete = member()
    incomplete.pop("gameOpenid")
    with pytest.raises(CredentialError) as error:
        role_from_member(incomplete)
    assert error.value.reason == "missing_role"


@pytest.mark.parametrize("flow", [521971, 522114])
def test_personal_requests_use_full_role_and_profile(flow):
    from core.credentials import request_activity

    client = Client({"ret": 0, "data": {"ret": 0}})
    asyncio.run(request_activity(
        HEADERS, flow, client=client, role=ROLE, scope=scope(),
        nickname="虚构昵称", avatar="https://example.invalid/avatar.jpg",
    ))
    body = client.calls[0][1]["json"]
    assert body["role"] == ROLE
    data = json.loads(body["data"])
    assert json.loads(data["user_attach"]) == {
        "nickName": "虚构昵称",
        "avatar": "https://example.invalid/avatar.jpg",
        "avatarUrl": "https://example.invalid/avatar.jpg",
    }
    assert json.loads(data["c_frontend_context"]) == {
        "via": "", "via_source": "" if flow == 522114 else "C31015"
    }
    assert data["ceiba_plat_id"] == "ios"


def test_team_requests_keep_empty_role_and_attach():
    from core.credentials import request_activity

    for flow in (522109, 522121):
        client = Client({"ret": 0, "data": {"ret": 0}})
        asyncio.run(request_activity(HEADERS, flow, client=client, scope=scope()))
        body = client.calls[0][1]["json"]
        data = json.loads(body["data"])
        assert body["role"] == {}
        assert data["user_attach"] == "{}"
        assert json.loads(data["c_frontend_context"])["via_source"] == "C31015"


def test_personal_flow_without_role_fails_before_http():
    from core.credentials import request_activity

    for flow in (521971, 522114):
        client = Client({})
        with pytest.raises(CredentialError) as error:
            asyncio.run(request_activity(HEADERS, flow, client=client, scope=scope()))
        assert error.value.reason == "missing_role"
        assert client.calls == []


def test_wechat_verified_credential_store_and_refresh_token(tmp_path):
    from core.credentials import refresh_wechat_token

    wx_auth_openid = "oWebAuthOpenid00000000000005"
    wx_activity_uid = "oActH5Uid0000000000000000005"
    wx_headers = {
        "T-OPENID": wx_auth_openid,
        "T-APPID": "wxfa0c35392d06b82f",
        "T-ACCESS-TOKEN": "FAKE_WX_ACCESS_TOKEN_1",
        "T-ACCOUNT-TYPE": "wx",
    }
    five_mates_payload = {
        "ret": 0,
        "data": {
            "ret": 0,
            "status": 0,
            "data": {
                "exist": 1,
                "team_id": 123,
                "team_name": "虚构测试队",
                "team_mates": [
                    {"self": 0, "uid": "100001", "Member_id": "1"},
                    {"self": 0, "uid": "100002", "Member_id": "2"},
                    {"self": 0, "uid": "100003", "Member_id": "3"},
                    {"self": 0, "uid": "100004", "Member_id": "4"},
                    {
                        "self": 1,
                        "uid": wx_activity_uid,
                        "Member_id": "5",
                        **member(name="微信五号队员"),
                    },
                ],
            },
        },
    }
    res, _ = verify(
        five_mates_payload, headers=wx_headers, owner=None, scanned=wx_auth_openid
    )
    assert res["verified"] is True
    assert res["owner_qq"] == wx_activity_uid
    assert res["self_member_id"] == "5"
    assert res["self_name"] == "微信五号队员"

    store = CredentialStore(tmp_path)
    store.save(
        wx_activity_uid,
        wx_headers,
        verified=True,
        consent_at=CONSENT_AT,
        initiator_qq=OWNER,
        team_id=123,
        team_name="虚构测试队",
        role=ROLE,
        nickname="微信五号队员",
        avatar="https://example.invalid/wx.jpg",
        refresh_token="FAKE_WX_REFRESH_TOKEN_1",
    )
    assert store.usable(wx_activity_uid)["refresh_token"] == "FAKE_WX_REFRESH_TOKEN_1"
    assert store.usable(wx_activity_uid)["headers"]["T-OPENID"] == wx_auth_openid
    assert store.usable_for_initiator(OWNER)["owner_qq"] == wx_activity_uid
    assert "refresh_token" not in store.rows()[0]

    class RefreshClient:
        def __init__(self, payload):
            self.payload = payload
            self.calls = []

        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return Response(self.payload)

    # 续期返回授权 openid（T-OPENID）时通过
    r_client = RefreshClient({
        "access_token": "FAKE_WX_ACCESS_TOKEN_2",
        "refresh_token": "FAKE_WX_REFRESH_TOKEN_2",
        "openid": wx_auth_openid,
        "expires_in": 7200,
    })
    new_at, new_rt = asyncio.run(
        refresh_wechat_token(wx_headers, "FAKE_WX_REFRESH_TOKEN_1", client=r_client)
    )
    assert new_at == "FAKE_WX_ACCESS_TOKEN_2"
    assert new_rt == "FAKE_WX_REFRESH_TOKEN_2"

    # 续期如果返回活动 uid（而非授权 openid T-OPENID）或其他 openid，必须拒绝
    for wrong_openid in (wx_activity_uid, "oOtherWxOpenid00000000000009"):
        bad_client = RefreshClient({
            "access_token": "FAKE_WX_ACCESS_TOKEN_3",
            "refresh_token": "FAKE_WX_REFRESH_TOKEN_3",
            "openid": wrong_openid,
            "expires_in": 7200,
        })
        with pytest.raises(CredentialError) as exc_info:
            asyncio.run(
                refresh_wechat_token(
                    wx_headers, "FAKE_WX_REFRESH_TOKEN_1", client=bad_client
                )
            )
        assert exc_info.value.reason == "invalid_credential"

    assert store.update_tokens(
        wx_activity_uid,
        expected_headers=wx_headers,
        access_token=new_at,
        refresh_token=new_rt,
    )
    updated = store.usable(wx_activity_uid)
    assert updated["headers"]["T-ACCESS-TOKEN"] == "FAKE_WX_ACCESS_TOKEN_2"
    assert updated["headers"]["T-OPENID"] == wx_auth_openid
    assert updated["refresh_token"] == "FAKE_WX_REFRESH_TOKEN_2"
    assert store.delete(OWNER) is True
    assert store.usable(wx_activity_uid) is None

def test_v0142_encrypted_credentials_upgrade_compatibility(tmp_path):
    """v0.14.2 加密的 credentials.enc（无 refresh_token 字段）在升级后照常加载与使用。"""
    from cryptography.fernet import Fernet

    key = Fernet.generate_key()
    (tmp_path / "credentials.key").write_bytes(key)
    fernet = Fernet(key)
    v0142_records = {
        OWNER: {
            "owner_qq": OWNER,
            "initiator_qq": OWNER,
            "headers": dict(HEADERS),
            "verified": True,
            "consent_at": CONSENT_AT,
            "team_id": 990039,
            "team_name": "虚构测试队",
            "role": dict(ROLE),
            "nickname": "旧版队员甲",
            "avatar": "https://thirdqq.qlogo.cn/g?b=oidb&k=1&s=100",
            "origin_platform_id": "aiocqhttp",
            "origin_group_id": "990100001",
            "last_used_at": CONSENT_AT,
            "invalid": False,
            "revision": "a" * 32,
        },
        OTHER: {
            "owner_qq": OTHER,
            "initiator_qq": OWNER,
            "headers": {**HEADERS, "T-OPENID": "OPENID_OTHER_99"},
            "verified": True,
            "consent_at": CONSENT_AT,
            "team_id": 888888,
            "team_name": "独立队伍",
            "role": {},
            "nickname": "独立成员乙",
            "avatar": "",
            "origin_platform_id": None,
            "origin_group_id": None,
            "last_used_at": CONSENT_AT,
            "invalid": False,
            "revision": "b" * 32,
        },
    }
    (tmp_path / "credentials.enc").write_bytes(
        fernet.encrypt(json.dumps(v0142_records, ensure_ascii=False).encode("utf-8"))
    )
    store = CredentialStore(tmp_path)
    assert store.usable(OWNER) is not None
    assert "refresh_token" not in store.usable(OWNER)
    assert store.usable(OTHER) is not None
    assert {row["owner_qq"] for row in store.rows()} == {OWNER, OTHER}


def test_verify_owner_resolves_unique_role_when_team_snapshot_is_unbound():
    class SequentialClient:
        def __init__(self, payloads):
            self.payloads = list(payloads)
            self.calls = []

        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            payload = self.payloads.pop(0)

            class Resp:
                status = 200

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

                async def json(self, content_type=None):
                    return payload

            return Resp()

    unbound_member = member(
        partitionName="",
        partitionId=0,
        roleName="",
        roleId="",
        areaId=0,
        platId=0,
    )
    team_res = {
        "ret": 0,
        "data": {
            "ret": 0,
            "status": 0,
            "data": {
                "exist": 1,
                "team_id": 123,
                "team_name": "虚构测试队",
                "team_mates": [
                    {"self": 0, "uid": OTHER},
                    {"self": 1, "uid": OWNER, **unbound_member},
                ],
            },
        },
    }
    # Same role_id appearing twice (e.g. iOS + Android) deduplicates to one unique role.
    ios_dup = {**ROLE, "plat_id": 0, "device": "ios"}
    client = SequentialClient([team_res, {"ret": 0, "roles": [ios_dup, dict(ROLE)]}])
    result = asyncio.run(
        verify_owner(HEADERS, OWNER, scanned_qq=OWNER, client=client, scope=scope())
    )
    assert result["verified"] is True
    assert result["team_id"] == 123
    assert result["role"] == ios_dup
    assert len(client.calls) == 2
    assert "GetRecentRoleList" in client.calls[1][0]

    # Distinct role_ids remain rejected so multi-role accounts are never guessed.
    second_role = {**ROLE, "role_id": "SYNTH_ROLE_1", "role_name": "U1lOVEhfUk9MRV8x"}
    multi_client = SequentialClient(
        [team_res, {"ret": 0, "roles": [dict(ROLE), second_role]}]
    )
    with pytest.raises(CredentialError) as error:
        asyncio.run(
            verify_owner(
                HEADERS, OWNER, scanned_qq=OWNER, client=multi_client, scope=scope()
            )
        )
    assert error.value.reason == "missing_role"

    # Empty role list also raises missing_role.
    empty_client = SequentialClient([team_res, {"ret": 0, "roles": []}])
    with pytest.raises(CredentialError) as error:
        asyncio.run(
            verify_owner(
                HEADERS, OWNER, scanned_qq=OWNER, client=empty_client, scope=scope()
            )
        )
    assert error.value.reason == "missing_role"
