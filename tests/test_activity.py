"""Synthetic HTTP acceptance cases; no live accounts, requests or credentials."""

import asyncio
import json
from datetime import datetime, timezone

import pytest

from conftest import apply_test_activity, ready_team
from core.activity import ActivityError, ActivityService, reward_targets
from core.claims import claim_outcome
from core.credentials import CredentialError, CredentialStore
from core.store import Store, TeamError
from core.reminder import member_rows
from core.timeutil import TZ

OWNER = "990111001"
CAPTAIN = "990111002"
ALT_ACCOUNT = "990111003"
REMINDER_ALT = "990111004"
REMINDER_WX = "990111005"
SPARE = "990111006"
WX_ACCOUNT = "wxSyntheticMember000000000001"
SERVER_ID = "71001"
CONSENT_AT = "2026-11-03T08:00:00+08:00"
TOKEN = "SYNTHETIC_ACCESS_TOKEN_NEVER_VALID"
OPENID = "SYNTHETIC_OPENID_NEVER_VALID"
HEADERS = {
    "T-OPENID": OPENID,
    "T-APPID": "101813972",
    "T-ACCESS-TOKEN": TOKEN,
    "T-ACCOUNT-TYPE": "qc",
}
ROLE = {
    "partition_name": "RmljdGlvbmFsQXJlYQ==",
    "partition_id": 1001,
    "role_name": "SYNTHETIC_ROLE_NOT_FOR_PERSISTENCE",
    "role_id": "317823",
    "game_open_id": "SYNTHETIC_GAME_OPENID_NOT_FOR_PERSISTENCE",
    "game_app_id": "1112123139",
    "device": "android",
    "area_id": 1001,
    "plat_id": 1,
    "flag": 0,
}
GROUP = [
    {"user_id": int(qq), "card": "虚构群成员"}
    for qq in (OWNER, CAPTAIN, REMINDER_ALT, REMINDER_WX, SPARE)
]


def mates(owner=OWNER):
    items = [
        {
            "Member_id": 401,
            "uid": ALT_ACCOUNT,
            "name": "虚构远星",
            "leader": 0,
            "created_at": "2026-11-03T07:00:00+08:00",
        },
        {
            "Member_id": 402,
            "uid": CAPTAIN,
            "name": "虚构晨光",
            "leader": 1,
            "created_at": "2026-11-01T23:00:00+08:00",
        },
        {
            "Member_id": 403,
            "uid": OWNER,
            "name": "虚构霜叶",
            "leader": 0,
            "created_at": "2026-11-02T09:00:00+08:00",
        },
        {
            "Member_id": 404,
            "uid": WX_ACCOUNT,
            "name": "虚构海风",
            "leader": 0,
            "created_at": "2026-11-02T10:00:00+08:00",
        },
    ]
    for item in items:
        item["self"] = int(item["uid"] == owner)
        item["avatar"] = (
            f"https://thirdqq.qlogo.cn/sample/{item['Member_id']}?discard=synthetic#fragment"
        )
        item["gameOpenid"] = ROLE["game_open_id"]
        item["gameGopenid"] = ROLE["game_app_id"]
        item["roleName"] = ROLE["role_name"]
        item["roleId"] = ROLE["role_id"]
        item["partitionName"] = ROLE["partition_name"]
        item["partitionId"] = ROLE["partition_id"]
        item["areaId"] = ROLE["area_id"]
        item["platId"] = ROLE["plat_id"]
        item["device"] = ROLE["device"]
    return items


def envelope(business, encoded=True):
    return {"ret": 0, "msg": "", "data": json.dumps(business) if encoded else business}


def info(owner=OWNER, *, server_id=SERVER_ID, members=None, encoded=True):
    return envelope(
        {
            "ret": 0,
            "status": 0,
            "data": ready_team({"exist": 1, "team_id": int(server_id), "team_name": "虚构服务器小队", "team_mates": mates(owner) if members is None else members}),
        },
        encoded,
    )


def points(values="2,8,5,3", total=18, *, encoded=True):
    return envelope(
        {"ret": 0, "status": 0, "errCode": 0, "points": values, "totalPoint": total},
        encoded,
    )


def aggregate_points(total):
    return envelope({"ret": 0, "status": 0, "no_total": total, "total": 999, "min": 0})


def quota(remain=1, *, rewards=None):
    holds = {"522113": {"remain": remain, "total": 1}, "522114": {"remain": 1}}
    holds.update(rewards or {})
    return envelope({"ret": 0, "holdList": holds})


class Clock:
    def __init__(self, day=3):
        self.value = datetime(2026, 11, day, 10, 0, tzinfo=TZ)

    def __call__(self):
        return self.value


class Response:
    def __init__(self, payload, status=200):
        self.payload, self.status = payload, status

    async def __aenter__(self):
        await asyncio.sleep(0)
        if isinstance(self.payload, OSError):
            raise self.payload
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self, **kwargs):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class Client:
    def __init__(self):
        self.responses = []
        self.calls = []
        self.role_calls = []
        self.role_response = {"ret": 0, "roles": [ROLE]}

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("Unexpected synthetic HTTP GET request")
        result = self.responses.pop(0)
        if isinstance(result, tuple):
            return Response(*result)
        return Response(result)

    def post(self, url, **kwargs):
        if url.endswith("/GetRecentRoleList"):
            self.role_calls.append((url, kwargs))
            return Response(self.role_response)
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("Unexpected synthetic HTTP request")
        result = self.responses.pop(0)
        if isinstance(result, tuple):
            return Response(*result)
        return Response(result)


class Harness:
    def __init__(self, path, day=3):
        self.clock = Clock(day)
        self.store = Store(path, clock=self.clock)
        # 生产默认是「未配置」：这里显式写入一期编号，用例才有多数请求逻辑可测。
        apply_test_activity(self.store)
        self.credentials = CredentialStore(path)
        self.client = Client()
        self.service = ActivityService(
            self.store, self.credentials, client=self.client, clock=self.clock
        )

    def save(self, owner=OWNER, *, server_id=SERVER_ID, verified=True, headers=None):
        self.credentials.save(
            owner,
            headers or {**HEADERS, "T-OPENID": OPENID + owner},
            verified=verified,
            consent_at=CONSENT_AT,
            team_id=server_id,
            team_name="虚构服务器小队",
            role=ROLE,
            nickname="虚构昵称",
            avatar="https://example.invalid/avatar.jpg",
        )

    async def create(self, *, owner=OWNER, members=None, group=None):
        self.save(owner)
        self.client.responses.extend([info(owner, members=members), points()])
        return await self.service.create_team(
            umo="adapter:GroupMessage:991",
            platform_id="adapter",
            group_id="991",
            registrant=owner,
            group_members=GROUP if group is None else group,
        )

    def manual(self, owner=OWNER, group="991"):
        return self.store.create_team(
            umo=f"adapter:GroupMessage:{group}",
            platform_id="adapter",
            group_id=group,
            registrant=owner,
            name="虚构旧小队",
            points=23,
        )


@pytest.fixture
def harness(tmp_path):
    return Harness(tmp_path)


def test_create_requires_usable_credentials_without_http_or_partial_team(harness):
    async def run():
        for state in ("missing", "unverified", "invalid"):
            if state != "missing":
                harness.save(verified=state != "unverified")
            if state == "invalid":
                harness.credentials.mark_invalid(OWNER)
            with pytest.raises(ActivityError) as error:
                await harness.service.create_team(
                    umo="adapter:GroupMessage:991",
                    platform_id="adapter",
                    group_id="991",
                    registrant=OWNER,
                    group_members=GROUP,
                )
            assert error.value.code == "no_credential"
            assert "登录" in str(error.value)
            assert harness.store.teams() == []
            assert harness.client.calls == []

    asyncio.run(run())


def test_create_decodes_nested_string_and_maps_points_before_display_sort(harness):
    team = asyncio.run(harness.create())
    assert team["server_team_id"] == SERVER_ID
    assert team["team_id"] != SERVER_ID
    assert team["name"] == "虚构晨光 的小队"
    assert team["formed_on"] == harness.clock().date().isoformat()
    assert team["formed_on_source"] == "observed"
    assert team["captain_qq"] == CAPTAIN
    assert team["members"] == [CAPTAIN, OWNER]
    assert team["activity_order"] == ["401", "402", "403", "404"]
    members = team["activity_members"]
    assert [members[key]["points"] for key in team["activity_order"]] == [2, 8, 5, 3]
    displayed = sorted(members.values(), key=lambda member: not member["leader"])
    assert displayed[0]["member_id"] == "402" and displayed[0]["points"] == 8
    assert members["401"]["reminder_qq"] is None
    assert members["404"]["reminder_qq"] is None
    assert members["403"]["mapping_source"] == "auto"
    assert harness.store.points(team) == 18
    assert team["synced_at"] == "2026-11-03T10:00:00+08:00"
    assert all(
        "?" not in member["avatar"] and "#" not in member["avatar"]
        for member in members.values()
    )
    persisted = harness.store.state_path.read_text(encoding="utf-8")
    assert (
        "SYNTHETIC_GAME_OPENID" not in persisted and "SYNTHETIC_ROLE" not in persisted
    )
    assert TOKEN not in persisted and OPENID not in persisted
    for _, request in harness.client.calls:
        assert request["allow_redirects"] is False
        assert request["json"]["role"] == {}
        assert json.loads(request["json"]["data"])["cExtData"] == {}
    assert [request["params"]["flowId"] for _, request in harness.client.calls] == [
        "522109",
        "522121",
    ]


@pytest.mark.parametrize("total", [0, 23, "23"])
def test_create_accepts_aggregate_points_without_inventing_member_scores(harness, total):
    async def run():
        harness.save()
        harness.client.responses.extend([info(), aggregate_points(total)])
        team = await harness.service.create_team(
            umo="adapter:GroupMessage:991", platform_id="adapter", group_id="991",
            registrant=OWNER, group_members=GROUP,
        )
        assert harness.store.points(team) == int(total)
        assert team["points_updated"] is True
        assert team["points_error"] is None
        assert team["synced_at"] == harness.clock().isoformat(timespec="seconds")
        assert all(member.get("points") is None for member in team["activity_members"].values())
        assert harness.store.day_record(team["team_id"])["last_points"] == {}
        assert harness.store.member_checkin_days(team["team_id"]) == {}

    asyncio.run(run())


def test_aggregate_refresh_clears_stale_member_scores_and_legacy_scores_can_recover(harness):
    async def run():
        team = await harness.create()
        team_id = team["team_id"]
        baseline = {"401": 2, "402": 8, "403": 5, "404": 3}
        harness.store.record_daily_baseline(
            team_id, baseline, at=harness.clock().replace(hour=0),
        )
        harness.client.responses.extend([info(), aggregate_points(23)])
        refreshed = await harness.service.refresh(team_id, GROUP)
        assert harness.store.points(refreshed) == 23
        assert refreshed["members"] == team["members"]
        assert all(member.get("points") is None for member in refreshed["activity_members"].values())
        rows = member_rows(refreshed, {}, today="2026-11-03", baseline=baseline)
        assert all(row["points"] is None and row["checkin_status"] == "unknown" for row in rows)
        assert all(row["source"] != "delta" for row in rows)
        assert harness.store.day_record(team_id)["last_points"] == {}
        assert harness.store.member_checkin_days(team_id) == {}
        restored = Store(harness.store.data_dir, clock=harness.clock).get_team(team_id)
        assert restored["server_points"] == 23
        assert all(member.get("points") is None for member in restored["activity_members"].values())

        harness.client.responses.extend([info(), points("4,10,7,5", total=26)])
        recovered = await harness.service.refresh(team_id, GROUP)
        assert recovered["server_points"] == 26
        assert {key: member["points"] for key, member in recovered["activity_members"].items()} == {
            "401": 4, "402": 10, "403": 7, "404": 5,
        }

    asyncio.run(run())


@pytest.mark.parametrize("hour,minute", [(0, 0), (23, 59)])
def test_aggregate_midnight_read_updates_total_without_creating_member_baseline(
    harness, hour, minute,
):
    async def run():
        team = await harness.create()
        team_id = team["team_id"]
        harness.clock.value = datetime(2026, 11, 4, hour, minute, tzinfo=TZ)
        harness.store.update_team(team_id, points_updated=False, points_error="network")
        harness.client.responses.append(aggregate_points(23))
        refreshed = await harness.service.refresh_baseline(team_id)
        assert refreshed["server_points"] == 23
        assert refreshed["points_updated"] is True and refreshed["points_error"] is None
        assert refreshed["synced_at"] == harness.clock().isoformat(timespec="seconds")
        assert all(member.get("points") is None for member in refreshed["activity_members"].values())
        day = harness.store.day_record(team_id, "2026-11-04")
        assert "baseline" not in day and "baseline_at" not in day
        assert day["last_points"] == {}
        assert harness.store.member_checkin_days(team_id) == {}

    asyncio.run(run())


@pytest.mark.parametrize("invalid_total", [None, -1, True, 1.5, "bad", ""])
def test_invalid_aggregate_total_does_not_fall_back_to_other_score_fields(harness, invalid_total):
    async def run():
        team = await harness.create()
        payload = json.loads(points()["data"])
        payload["no_total"] = invalid_total
        harness.client.responses.extend([info(), envelope(payload)])
        refreshed = await harness.service.refresh(team["team_id"], GROUP)
        assert refreshed["points_updated"] is False and refreshed["points_error"] == "format"
        assert refreshed["server_points"] == team["server_points"]
        assert {key: member.get("points") for key, member in refreshed["activity_members"].items()} == {
            key: member.get("points") for key, member in team["activity_members"].items()
        }

    asyncio.run(run())


def test_claim_daily_success_refreshes_identity_and_confirms_quota(harness):
    async def run():
        team = await harness.create()
        harness.credentials.save(
            OWNER,
            {**HEADERS, "T-OPENID": OPENID + OWNER},
            verified=True,
            consent_at=CONSENT_AT,
            team_id=SERVER_ID,
            team_name="虚构服务器小队",
        )
        harness.client.responses.extend([
            info(),
            quota(rewards={"522114": {"remain": 1, "giftQualified": 1}}),
            envelope({"ret": 0}),
            quota(rewards={"522114": {"remain": 0}}),
        ])
        results = await harness.service.claim_daily(team["team_id"])
        assert [row["status"] for row in results] == [
            "no_credential", "no_credential", "claimed", "no_credential"
        ]
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls[2:]]
        assert flows == [522109, 521971, 522114, 521971]
        claim = harness.client.calls[4][1]["json"]
        assert claim["role"] == ROLE
        data = json.loads(claim["data"])
        assert json.loads(data["user_attach"]) == {
            "nickName": "虚构霜叶",
            "avatar": mates()[2]["avatar"],
            "avatarUrl": mates()[2]["avatar"],
        }
        assert json.loads(data["c_frontend_context"])["via_source"] == ""
        assert harness.store.get_team(team["team_id"])["gift_states"]["403"]["checkin"] == "done"
        claims = harness.store.day_record(team["team_id"])["claims"]
        assert claims["403"]["status"] == "claimed"
        assert {row["member_id"] for row in results} == set(claims)
        assert all(claims[member]["status"] == "no_credential" for member in ("401", "402", "404"))
        persisted = harness.store.state_path.read_text(encoding="utf-8")
        assert ROLE["game_open_id"] not in persisted and ROLE["role_name"] not in persisted

    asyncio.run(run())


@pytest.mark.parametrize(
    "payload,status,requery",
    [
        (envelope({"ret": 40006}), "already", True),
        (envelope({"ret": 42001}), "ineligible", False),
        (envelope({"ret": 300011}), "no_role", False),
        (envelope({"ret": 0}), "unconfirmed", True),
        ({"ret": 7001, "data": {}}, "invalid_credential", False),
        (OSError("synthetic network"), "failed", False),
        (envelope({"ret": 999999, "msg": TOKEN}), "failed", False),
    ],
)
def test_claim_daily_result_handling(harness, payload, status, requery):
    async def run():
        team = await harness.create()
        responses = [info(), quota(rewards={"522114": {"remain": 1}}), payload]
        if requery:
            responses.append(
                quota(rewards={"522114": {"remain": 0 if status == "already" else 1}})
            )
        harness.client.responses.extend(responses)
        result = (await harness.service.claim_daily(team["team_id"]))[2]
        assert result["status"] == status
        assert TOKEN not in str(result)
        assert [request["json"]["flow_id"] for _, request in harness.client.calls[2:]] == [
            522109, 521971, 522114, *([521971] if requery else [])
        ]
        if status == "invalid_credential":
            assert harness.credentials.usable(OWNER) is None

    asyncio.run(run())


def test_claim_daily_success_but_confirmation_fails_is_not_reported_as_claimed(harness):
    async def run():
        team = await harness.create()
        harness.client.responses.extend([
            info(), quota(rewards={"522114": {"remain": 1}}), envelope({"ret": 0}),
            OSError("synthetic confirmation timeout"),
        ])
        result = (await harness.service.claim_daily(team["team_id"]))[2]
        assert result["status"] == "failed"

    asyncio.run(run())


@pytest.mark.parametrize("daily", [{}, {"remain": "invalid"}, {"remain": -1}, {"remain": True}])
def test_claim_daily_unknown_quota_does_not_call_mutating_flow(harness, daily):
    async def run():
        team = await harness.create()
        harness.client.responses.extend([
            info(), quota(rewards={"522114": daily})
        ])
        result = (await harness.service.claim_daily(team["team_id"]))[2]
        assert result["status"] == "failed"
        assert result["checkin"] == "unknown"
        assert [request["json"]["flow_id"] for _, request in harness.client.calls[2:]] == [
            522109, 521971
        ]

    asyncio.run(run())


@pytest.mark.parametrize("qualified", [0, "0", False])
def test_claim_daily_explicitly_unqualified_does_not_call_mutating_flow(harness, qualified):
    async def run():
        team = await harness.create()
        harness.client.responses.extend([
            info(), quota(rewards={"522114": {"remain": 1, "giftQualified": qualified}})
        ])
        result = (await harness.service.claim_daily(team["team_id"]))[2]
        assert result["status"] == "not_logged_in"
        assert [request["json"]["flow_id"] for _, request in harness.client.calls[2:]] == [
            522109, 521971
        ]

    asyncio.run(run())


def test_claim_daily_missing_role_and_existing_claim_do_not_call_522114(harness):
    async def run():
        team = await harness.create()
        missing_role = mates()
        for field in ("gameOpenid", "roleId", "partitionId"):
            missing_role[2].pop(field)
        harness.client.responses.append(info(members=missing_role))
        result = (await harness.service.claim_daily(team["team_id"]))[2]
        assert result["status"] == "no_role"
        harness.client.responses.extend([
            info(), quota(rewards={"522114": {"remain": 0}})
        ])
        result = (await harness.service.claim_daily(team["team_id"]))[2]
        assert result["status"] == "already"
        assert all(request["json"]["flow_id"] != 522114 for _, request in harness.client.calls)

    asyncio.run(run())


def test_claim_daily_corrects_team_game_app_id_from_pinned_recent_role(harness):
    async def run():
        team = await harness.create()
        members = mates()
        members[2]["gameGopenid"] = "1488"
        harness.client.responses.extend([
            info(members=members), quota(rewards={"522114": {"remain": 1}}),
            envelope({"ret": 0}), quota(rewards={"522114": {"remain": 0}}),
        ])
        result = (await harness.service.claim_daily(team["team_id"]))[2]
        assert result["status"] == "claimed"
        claim = next(request for _, request in harness.client.calls
                     if request["json"]["flow_id"] == 522114)
        assert claim["json"]["role"]["game_app_id"] == ROLE["game_app_id"]
        assert harness.credentials.usable(OWNER)["role"] == ROLE
        assert len(harness.client.role_calls) == 1
        assert harness.client.role_calls[0][1]["headers"]["T-OPENID"] == OPENID + OWNER

    asyncio.run(run())


def test_reward_flows_recorrect_game_app_id_overwritten_by_team_refresh(harness):
    async def run():
        team = await harness.create()
        stale = {**ROLE, "game_app_id": "1488"}
        harness.credentials.save(
            OWNER, {**HEADERS, "T-OPENID": OPENID + OWNER}, verified=True,
            consent_at=CONSENT_AT, team_id=SERVER_ID, team_name="虚构服务器小队",
            role=stale, nickname="虚构昵称", avatar="https://example.invalid/avatar.jpg",
        )
        members = mates()
        members[2]["gameGopenid"] = "1488"
        harness.client.responses.extend([info(members=members), envelope({"ret": 0})])
        await harness.service.run_reward_flows(team["team_id"], [522115])
        reward = next(request for _, request in harness.client.calls
                      if request["json"]["flow_id"] == 522115)
        assert reward["json"]["role"]["game_app_id"] == ROLE["game_app_id"]

    asyncio.run(run())


def test_claim_daily_and_refresh_handle_unbound_team_role_via_unique_recent_role(harness):
    async def run():
        team = await harness.create()
        unbound_members = mates()
        unbound_members[2].update(
            {
                "partitionName": "",
                "partitionId": 0,
                "roleName": "",
                "roleId": "",
                "areaId": 0,
                "platId": 0,
            }
        )
        ios_dup = {**ROLE, "plat_id": 0, "device": "ios"}
        harness.client.role_response = {"ret": 0, "roles": [ios_dup, dict(ROLE)]}
        harness.client.responses.extend([
            info(members=unbound_members),
            quota(rewards={"522114": {"remain": 1}}),
            envelope({"ret": 0}),
            quota(rewards={"522114": {"remain": 0}}),
        ])
        result = (await harness.service.claim_daily(team["team_id"]))[2]
        assert result["status"] == "claimed"
        assert harness.credentials.usable(OWNER)["role"] == ios_dup

        # Team refresh seeing the same unbound snapshot preserves the verified role.
        harness.client.responses.extend([
            info(members=unbound_members),
            points("0,0,1,0"),
        ])
        await harness.service.refresh(team["team_id"], set())
        assert harness.credentials.usable(OWNER)["role"] == ios_dup

        # Distinct role_ids on an unbound team snapshot must not guess and returns no_role.
        second_role = {**ROLE, "role_id": "SYNTH_ROLE_1", "role_name": "U1lOVEhfUk9MRV8x"}
        harness.client.role_response = {"ret": 0, "roles": [dict(ROLE), second_role]}
        harness.client.responses.append(info(members=unbound_members))
        multi_result = (await harness.service.claim_daily(team["team_id"]))[2]
        assert multi_result["status"] == "no_role"

    asyncio.run(run())


@pytest.mark.parametrize("payload,status", [
    ({"ret": 0, "roles": []}, "no_role"),
    ({"ret": 0, "roles": [ROLE, ROLE]}, "no_role"),
    ({"ret": 50003}, "failed"),
    ({"ret": 7001}, "invalid_credential"),
])
def test_claim_daily_stops_when_canonical_role_cannot_be_verified(harness, payload, status):
    async def run():
        team = await harness.create()
        harness.client.role_response = payload
        harness.client.responses.append(info())
        result = (await harness.service.claim_daily(team["team_id"]))[2]
        assert result["status"] == status
        assert all(request["json"]["flow_id"] != 522114
                   for _, request in harness.client.calls)
        if status == "invalid_credential":
            assert harness.credentials.usable(OWNER) is None
            assert harness.store.get_team(team["team_id"])["pending_invalid_owners"] == [OWNER]

    asyncio.run(run())


def test_claim_daily_two_accounts_never_share_role_or_profile(harness):
    async def run():
        team = await harness.create()
        harness.save(CAPTAIN)
        for owner in (CAPTAIN, OWNER):
            harness.client.responses.extend([
                info(owner),
                quota(rewards={"522114": {"remain": 1}}),
                envelope({"ret": 0}),
                quota(rewards={"522114": {"remain": 0}}),
            ])
        results = await harness.service.claim_daily(team["team_id"])
        assert [row["status"] for row in results] == [
            "no_credential", "claimed", "claimed", "no_credential"
        ]
        for owner, name in ((CAPTAIN, "虚构晨光"), (OWNER, "虚构霜叶")):
            calls = [request for _, request in harness.client.calls
                     if request["json"]["flow_id"] == 522114
                     and request["headers"]["T-OPENID"] == OPENID + owner]
            assert len(calls) == 1
            assert calls[0]["json"]["role"] == ROLE
            assert json.loads(json.loads(calls[0]["json"]["data"])["user_attach"])["nickName"] == name

    asyncio.run(run())


def test_duplicate_server_team_rejected_and_existing_team_unchanged(harness):
    async def run():
        team = await harness.create()
        before = harness.store.snapshot()
        harness.save(CAPTAIN)
        harness.client.responses.extend([info(CAPTAIN), points()])
        with pytest.raises(ActivityError) as error:
            await harness.service.create_team(
                umo="adapter:GroupMessage:992",
                platform_id="adapter",
                group_id="992",
                registrant=CAPTAIN,
                group_members=GROUP,
            )
        assert error.value.code == "duplicate_team"
        assert "群管理员" in str(error.value)
        assert harness.store.snapshot() == before
        assert harness.store.teams()[0]["team_id"] == team["team_id"]

    asyncio.run(run())


@pytest.mark.parametrize(
    "failure",
    [
        points("1,2,3"),
        points("1,2,no,4"),
        points([1, 2, 3, 4]),
        points("1,2,-1,4"),
        points("1,2,3,4", total=True),
        {"ret": 0, "data": "broken-json"},
        OSError("SYNTHETIC_FAILURE_" + TOKEN),
        (None, 503),
    ],
)
def test_create_keeps_valid_roster_with_unknown_score_when_points_fail(harness, failure):
    async def run():
        harness.save()
        harness.client.responses.extend([info(), failure])
        team = await harness.service.create_team(
            umo="adapter:GroupMessage:991",
            platform_id="adapter",
            group_id="991",
            registrant=OWNER,
            group_members=GROUP,
        )
        assert harness.store.get_team(team["team_id"])["server_points"] is None
        assert harness.store.points(team) is None
        assert len(team["activity_members"]) == 4
        assert len(harness.client.calls) == 2

    asyncio.run(run())


def test_flat_sdk_team_shape_is_not_mistaken_for_raw_nested_shape(harness):
    async def run():
        harness.save()
        payload = {"ret": 0, "status": 0, **json.loads(info()["data"])["data"]}
        harness.client.responses.append(envelope(payload))
        with pytest.raises(ActivityError) as error:
            await harness.service.create_team(
                umo="adapter:GroupMessage:991",
                platform_id="adapter",
                group_id="991",
                registrant=OWNER,
                group_members=GROUP,
            )
        assert error.value.code == "format"
        assert len(harness.client.calls) == 1
        assert harness.store.teams() == []

    asyncio.run(run())


@pytest.mark.parametrize(
    "change",
    [
        "duplicate_member",
        "duplicate_uid",
        "two_captains",
        "no_captain",
        "bad_time",
        "missing_self",
        "other_self",
        "secret_name",
        "secret_avatar",
    ],
)
def test_malformed_identity_never_creates_a_team(harness, change):
    async def run():
        members = mates()
        if change == "duplicate_member":
            members[0]["Member_id"] = members[1]["Member_id"]
        elif change == "duplicate_uid":
            members[0]["uid"] = members[1]["uid"]
        elif change == "two_captains":
            members[0]["leader"] = 1
        elif change == "no_captain":
            members[1]["leader"] = 0
        elif change == "bad_time":
            members[0]["created_at"] = "2026-11-01"
        elif change == "missing_self":
            members[2]["self"] = 0
        elif change == "other_self":
            members[2]["self"], members[0]["self"] = 0, 1
        elif change == "secret_name":
            members[0]["name"] = TOKEN
        else:
            members[0]["avatar"] += "&access_token=" + TOKEN
        with pytest.raises(ActivityError) as error:
            await harness.create(members=members)
        assert error.value.code in {"format", "team_mismatch"}
        assert TOKEN not in str(error.value)
        assert harness.store.teams() == []
        assert len(harness.client.calls) == 1

    asyncio.run(run())


def test_refresh_preserves_local_identity_and_maps_reordered_points_by_member_id(
    harness,
):
    async def run():
        team = await harness.create()
        team_id = team["team_id"]
        harness.store.map_member(team_id, "401", REMINDER_ALT, GROUP)
        reordered = [mates()[index] for index in (2, 3, 1, 0)]
        harness.client.responses.extend(
            [info(members=reordered), points("6,4,9,3", 22)]
        )
        harness.clock.value = datetime(2026, 11, 3, 11, 0, tzinfo=TZ)
        refreshed = await harness.service.refresh(team_id, GROUP, owner_qq=OWNER)
        assert refreshed["team_id"] == team_id
        assert refreshed["registrant"] == OWNER
        assert refreshed["activity_order"] == ["403", "404", "402", "401"]
        assert {
            key: member["points"]
            for key, member in refreshed["activity_members"].items()
        } == {"401": 3, "402": 9, "403": 6, "404": 4}
        assert refreshed["activity_members"]["401"]["reminder_qq"] == REMINDER_ALT
        assert refreshed["synced_at"] == "2026-11-03T11:00:00+08:00"

    asyncio.run(run())


def test_manual_mapping_works_for_alt_account_and_wechat_without_transferring_credentials(
    harness,
):
    team = asyncio.run(harness.create())
    before = harness.credentials.get(OWNER)
    team = harness.store.map_member(team["team_id"], "401", REMINDER_ALT, GROUP)
    team = harness.store.map_member(team["team_id"], "404", REMINDER_WX, GROUP)
    assert team["activity_members"]["401"]["mapping_source"] == "manual"
    assert team["activity_members"]["404"]["reminder_qq"] == REMINDER_WX
    assert REMINDER_ALT in team["members"] and REMINDER_WX in team["members"]
    assert harness.credentials.get(OWNER) == before
    assert harness.credentials.get(REMINDER_ALT) is None
    assert harness.credentials.get(REMINDER_WX) is None
    restored = Store(harness.store.data_dir, clock=harness.clock).get_team(
        team["team_id"]
    )
    assert restored["activity_members"] == team["activity_members"]


def test_mapping_rejects_duplicate_nonmember_and_other_team_occupation(harness):
    team = asyncio.run(harness.create())
    team_id = team["team_id"]
    harness.manual(SPARE, group="992")
    for member_id, qq, message in (
        ("401", CAPTAIN, "已经对应"),
        ("401", "990111099", "已绑定群"),
        ("401", SPARE, "其他小队"),
        ("missing", REMINDER_ALT, "不存在"),
    ):
        before = harness.store.snapshot()
        with pytest.raises(TeamError, match=message):
            harness.store.map_member(team_id, member_id, qq, GROUP)
        assert harness.store.snapshot() == before

def test_remapping_removes_old_queue_target_and_explicitly_rejoins_new_target(harness):
    team = asyncio.run(harness.create())
    team_id = team["team_id"]
    harness.store.map_member(team_id, "401", REMINDER_ALT, GROUP)
    harness.store.leave_team(team_id, REMINDER_ALT)
    team = harness.store.map_member(team_id, "401", REMINDER_ALT, GROUP)
    assert REMINDER_ALT in team["members"] and REMINDER_ALT not in team["opted_out"]
    team = harness.store.map_member(team_id, "401", SPARE, GROUP)
    assert REMINDER_ALT not in team["members"] and SPARE in team["members"]
    assert harness.store.team_with_member(REMINDER_ALT) is None


def test_manual_and_auto_opt_out_survive_refresh_without_losing_mapping(harness):
    async def run():
        team = await harness.create()
        team_id = team["team_id"]
        harness.store.map_member(team_id, "401", REMINDER_ALT, GROUP)
        harness.store.leave_team(team_id, OWNER)
        harness.store.leave_team(team_id, REMINDER_ALT)
        harness.client.responses.extend([info(), points()])
        team = await harness.service.refresh(team_id, GROUP, owner_qq=OWNER)
        assert team["members"] == [CAPTAIN]
        assert team["activity_members"]["403"]["reminder_qq"] == OWNER
        assert team["activity_members"]["401"]["reminder_qq"] == REMINDER_ALT
        harness.store.leave_team(team_id, CAPTAIN)
        assert harness.store.get_team(team_id)["members"] == []
        assert harness.store.team_with_member(OWNER)["team_id"] == team_id
        harness.store.join_team(team_id, OWNER)
        assert OWNER not in harness.store.get_team(team_id)["opted_out"]

    asyncio.run(run())


def test_auto_mapping_never_steals_qq_from_another_team(harness):
    occupied = harness.manual(CAPTAIN, group="992")
    team = asyncio.run(harness.create())
    assert team["captain_qq"] is None
    assert team["activity_members"]["402"]["reminder_qq"] is None
    assert team["members"] == [OWNER]
    assert harness.store.team_with_member(CAPTAIN)["team_id"] == occupied["team_id"]


def test_legacy_join_does_not_imply_server_mapping_and_binding_retains_local_history(
    harness,
):
    async def run():
        old = harness.manual()
        team_id = old["team_id"]
        harness.store.join_team(team_id, REMINDER_ALT)
        harness.store.mark_done(team_id, OWNER)
        harness.save()
        harness.client.responses.extend([info(), points()])
        team = await harness.service.refresh(team_id, GROUP, owner_qq=OWNER)
        assert team["team_id"] == team_id and team["created_at"] == old["created_at"]
        assert team["calibrate"] == old["calibrate"]
        assert REMINDER_ALT not in team["members"]
        assert team["activity_members"]["401"]["reminder_qq"] is None
        assert OWNER in harness.store.day_record(team_id)["done"]
        with pytest.raises(TeamError, match="对应"):
            harness.store.join_team(team_id, REMINDER_ALT)
        harness.store.map_member(team_id, "401", REMINDER_ALT, GROUP)
        harness.store.join_team(team_id, REMINDER_ALT)

    asyncio.run(run())


def test_server_points_do_not_increase_from_manual_checkins_and_cannot_calibrate(
    harness,
):
    team = asyncio.run(harness.create())
    with pytest.raises(TeamError):
        harness.store.mark_done(team["team_id"], OWNER)
    assert harness.store.member_checkin_days(team["team_id"]) == {}
    assert harness.store.points(harness.store.get_team(team["team_id"])) == 18
    with pytest.raises(TeamError, match="服务器"):
        harness.store.calibrate(team["team_id"], 999)
    manual = harness.manual(SPARE, group="992")
    assert harness.store.points(manual) == 23
    harness.store.mark_done(manual["team_id"], SPARE)
    assert harness.store.points(harness.store.get_team(manual["team_id"])) == 24


@pytest.mark.parametrize(
    "failure",
    [points("1,2,3"), OSError("synthetic timeout"), (None, 500)],
)
def test_points_failure_preserves_known_score_without_discarding_roster(harness, failure):
    async def run():
        team = await harness.create()
        before = harness.store.get_team(team["team_id"])
        harness.clock.value = datetime(2026, 11, 4, 10, 0, tzinfo=TZ)
        harness.client.responses.extend([info(), failure])
        await harness.service.refresh(team["team_id"], GROUP, owner_qq=OWNER)
        after = harness.store.get_team(team["team_id"])
        assert after["server_points"] == before["server_points"]
        assert after["synced_at"] == before["synced_at"]
        assert after["activity_members"] == before["activity_members"]
        assert after["formation_state"] == "ready"

    asyncio.run(run())


def test_captain_credentials_selected_by_activity_identity_not_mapped_captain(harness):
    async def run():
        team = await harness.create()
        harness.save(CAPTAIN)
        harness.client.responses.extend([info(CAPTAIN), points()])
        await harness.service.refresh(team["team_id"], GROUP)
        assert harness.client.calls[-2][1]["headers"]["T-OPENID"] == OPENID + CAPTAIN
        assert harness.client.calls[-1][1]["headers"]["T-OPENID"] == OPENID + CAPTAIN

    asyncio.run(run())


def test_explicit_owner_never_falls_back_to_captain_credential(harness):
    async def run():
        team = await harness.create()
        harness.save(CAPTAIN)
        harness.credentials.delete(OWNER)
        before_calls = len(harness.client.calls)
        with pytest.raises(ActivityError) as error:
            await harness.service.refresh(team["team_id"], GROUP, owner_qq=OWNER)
        assert error.value.code == "no_credential"
        assert len(harness.client.calls) == before_calls

    asyncio.run(run())


def test_mapping_does_not_authorize_other_account_to_refresh_or_query_gifts(harness):
    async def run():
        team = await harness.create()
        team_id = team["team_id"]
        harness.store.map_member(team_id, "401", REMINDER_ALT, GROUP)
        harness.save(REMINDER_ALT)
        before_calls = len(harness.client.calls)
        with pytest.raises(ActivityError) as error:
            await harness.service.refresh(team_id, GROUP, owner_qq=REMINDER_ALT)
        assert error.value.code == "team_mismatch"
        assert len(harness.client.calls) == before_calls
        harness.clock.value = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        harness.client.responses.append(quota(0))
        gifts = await harness.service.refresh_gifts(team_id)
        assert gifts["gift_states"]["401"]["status"] == "unknown"
        assert gifts["gift_states"]["403"]["status"] == "claimed"
        assert len(harness.client.calls) == before_calls + 1

    asyncio.run(run())


def test_credentials_with_another_server_team_are_not_selected(harness):
    async def run():
        team = await harness.create()
        harness.save(server_id="71002")
        before = len(harness.client.calls)
        for owner in (None, OWNER):
            with pytest.raises(ActivityError) as error:
                await harness.service.refresh(team["team_id"], GROUP, owner_qq=owner)
            assert error.value.code == (
                "no_credential" if owner is None else "team_mismatch"
            )
        assert len(harness.client.calls) == before

    asyncio.run(run())


def test_two_local_teams_do_not_share_credentials(harness):
    async def run():
        first = await harness.create()
        second = harness.manual(SPARE, group="992")
        harness.save(SPARE, server_id="71002")
        other_members = [
            {**mates()[0], "Member_id": 501, "uid": SPARE, "leader": 1, "self": 1}
        ]
        harness.client.responses.extend(
            [info(SPARE, server_id="71002", members=other_members), points("7", 7)]
        )
        second = await harness.service.refresh(second["team_id"], GROUP)
        assert second["server_team_id"] == "71002"
        assert harness.client.calls[-2][1]["headers"]["T-OPENID"] == OPENID + SPARE
        harness.credentials.delete(OWNER)
        before = len(harness.client.calls)
        with pytest.raises(ActivityError) as error:
            await harness.service.refresh(first["team_id"], GROUP)
        assert error.value.code == "no_credential"
        assert len(harness.client.calls) == before

    asyncio.run(run())


@pytest.mark.parametrize(
    "failure",
    [
        {"ret": 7001, "msg": TOKEN, "data": {}},
        envelope({"ret": 7001, "msg": TOKEN}),
        envelope({"ret": 0, "status": 7001}),
    ],
)
def test_invalid_credentials_persist_notice_and_never_retry_another_owner(
    harness, failure
):
    async def run():
        team = await harness.create()
        harness.save(CAPTAIN)
        before = harness.store.get_team(team["team_id"])
        count = len(harness.client.calls)
        harness.client.responses.append(failure)
        with pytest.raises(ActivityError) as error:
            await harness.service.refresh(team["team_id"], GROUP, slot="10:00")
        assert error.value.code == "invalid_credential" and TOKEN not in str(
            error.value
        )
        after = harness.store.get_team(team["team_id"])
        assert after["activity_members"] == before["activity_members"]
        assert after["pending_invalid_owners"] == [CAPTAIN]
        assert after["gift_states"]["402"]["checkin"] == "unknown"
        assert harness.credentials.get(CAPTAIN)["invalid"] is True
        assert CredentialStore(harness.store.data_dir).usable(CAPTAIN) is None
        assert len(harness.client.calls) == count + 1
        with pytest.raises(ActivityError):
            await harness.service.refresh(team["team_id"], GROUP, slot="10:00")
        assert len(harness.client.calls) == count + 1
        harness.client.responses.extend([info(), points()])
        await harness.service.refresh(team["team_id"], GROUP, slot="17:00")
        assert harness.client.calls[-1][1]["headers"]["T-OPENID"] == OPENID + OWNER

    asyncio.run(run())


def test_invalid_on_points_response_preserves_snapshot_and_respects_two_call_budget(
    harness,
):
    async def run():
        team = await harness.create()
        before = harness.store.get_team(team["team_id"])
        harness.client.responses.extend([info(), {"ret": 7001, "data": {}}])
        with pytest.raises(ActivityError):
            await harness.service.refresh(team["team_id"], GROUP, slot="10:00")
        assert len(harness.client.calls) == 4
        after = harness.store.get_team(team["team_id"])
        assert after["activity_members"] == before["activity_members"]
        assert after["pending_invalid_owners"] == [OWNER]
        assert after["gift_states"]["403"]["checkin"] == "unknown"

    asyncio.run(run())


def test_refresh_slot_deduplicates_concurrent_success_and_failure(harness):
    async def run():
        team = await harness.create()
        harness.client.responses.extend([info(), points()])
        results = await asyncio.gather(
            *[
                harness.service.refresh(team["team_id"], GROUP, slot="10:00")
                for _ in range(5)
            ]
        )
        assert len(harness.client.calls) == 4
        assert all(result == results[0] for result in results)
        harness.client.responses.extend([info(), points("bad")])
        failures = await asyncio.gather(
            *[
                harness.service.refresh(team["team_id"], GROUP, slot="17:00")
                for _ in range(5)
            ],
            return_exceptions=True,
        )
        assert all(result["points_error"] == "format" for result in failures)
        assert all(result["server_points"] == 18 for result in failures)
        assert len(harness.client.calls) == 6
        harness.clock.value = datetime(2026, 11, 4, 10, 0, tzinfo=TZ)
        harness.client.responses.extend([info(), points()])
        await harness.service.refresh(team["team_id"], GROUP, slot="10:00")
        assert len(harness.client.calls) == 8

    asyncio.run(run())


def test_gifts_remain_unopened_before_eighth_while_personal_rewards_can_be_claimed(
    harness,
):
    async def run():
        team = await harness.create()
        assert {state["status"] for state in team["gift_states"].values()} == {
            "unopened"
        }
        before = len(harness.client.calls)
        harness.client.responses.append(quota(0, rewards={"522116": {"remain": 0}}))
        result = await harness.service.refresh_gifts(team["team_id"])
        assert {state["status"] for state in result["gift_states"].values()} == {
            "unopened"
        }
        assert result["gift_states"]["403"]["rewards"]["10"] == "claimed"
        assert result["gift_states"]["402"]["rewards"]["10"] == "unknown"
        assert len(harness.client.calls) == before + 1
        harness.client.responses.append(quota(1))
        await harness.service.refresh_gifts(team["team_id"])
        assert len(harness.client.calls) == before + 2

    asyncio.run(run())


def test_gifts_are_personal_and_reward_eligibility_is_not_claim(harness):
    async def run():
        team = await harness.create()
        harness.save(CAPTAIN)
        harness.clock.value = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        harness.client.responses.extend(
            [
                quota(0, rewards={"522116": {"remain": 0}, "522117": {"remain": 1}}),
                quota(1, rewards={"522116": {"remain": 1}, "522117": {"remain": "0"}}),
            ]
        )
        result = await harness.service.refresh_gifts(team["team_id"])
        states = result["gift_states"]
        assert states["402"]["status"] == "claimed"
        assert states["403"]["status"] == "pending"
        assert states["401"]["status"] == states["404"]["status"] == "unknown"
        assert states["402"]["rewards"]["10"] == "claimed"
        assert states["402"]["rewards"]["50"] == "unclaimed"
        assert states["403"]["rewards"]["50"] == "claimed"
        assert states["403"]["rewards"]["300"] == "unknown"
        assert all(state["month"] == "2026-11" for state in states.values())
        assert [
            request["params"]["flowId"] for _, request in harness.client.calls[2:]
        ] == ["521971", "521971"]
        assert [
            request["headers"]["T-OPENID"] for _, request in harness.client.calls[2:]
        ] == [OPENID + CAPTAIN, OPENID + OWNER]

    asyncio.run(run())


def test_personal_gift_uses_actual_activity_uid_even_without_a_reminder_mapping(
    harness,
):
    async def run():
        team = await harness.create()
        harness.save(ALT_ACCOUNT)
        harness.clock.value = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        harness.client.responses.extend([quota(0), quota(1)])
        team = await harness.service.refresh_gifts(team["team_id"])
        assert team["activity_members"]["401"]["reminder_qq"] is None
        assert team["gift_states"]["401"]["status"] == "claimed"
        assert harness.client.calls[2][1]["headers"]["T-OPENID"] == OPENID + ALT_ACCOUNT

    asyncio.run(run())


@pytest.mark.parametrize(
    "payload",
    [
        envelope({"ret": 0, "holdList": {}}),
        envelope({"ret": 0, "holdList": {"522113": {"remain": -1}}}),
        envelope({"ret": 0, "holdList": {"522113": {"remain": True}}}),
        envelope({"ret": 0, "holdList": []}),
        {"ret": 7001, "msg": TOKEN, "data": {}},
        (None, 503),
    ],
)
def test_failed_or_missing_personal_quota_is_unknown_not_inferred(
    harness, payload, caplog
):
    async def run():
        team = await harness.create()
        harness.clock.value = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        harness.client.responses.append(payload)
        result = await harness.service.refresh_gifts(team["team_id"])
        assert result["gift_states"]["403"]["status"] == "unknown"
        assert result["gift_states"]["402"]["status"] == "unknown"
        assert TOKEN not in harness.store.state_path.read_text(encoding="utf-8")
        assert TOKEN not in caplog.text
        assert result["gift_states"]["403"]["checkin"] == "unknown"

    asyncio.run(run())


def test_gifts_renew_next_day_and_preserve_invalid_notice(harness):
    async def run():
        team = await harness.create()
        harness.clock.value = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        harness.client.responses.append(
            quota(1, rewards={"522116": {"remain": 0}})
        )
        first = await harness.service.refresh_gifts(team["team_id"])
        assert first["gift_states"]["403"]["status"] == "pending"
        assert first["gift_states"]["403"]["rewards"]["10"] == "claimed"
        harness.clock.value = datetime(2026, 11, 9, 10, 0, tzinfo=TZ)
        harness.client.responses.append({"ret": 7001, "data": {}})
        result = await harness.service.refresh_gifts(team["team_id"])
        assert result["gift_states"]["403"]["status"] == "pending"
        assert result["gift_states"]["403"]["rewards"]["10"] == "claimed"
        assert result["gift_states"]["403"]["checkin"] == "unknown"
        assert result["pending_invalid_owners"] == [OWNER]
        assert harness.credentials.get(OWNER)["invalid"] is True

    asyncio.run(run())


def test_atomic_disk_failure_keeps_previous_snapshot(harness, monkeypatch):
    async def run():
        team = await harness.create()
        before = harness.store.snapshot()
        harness.client.responses.extend([info(), points("3,9,6,4", 22)])

        def fail():
            raise OSError("synthetic storage failure")

        monkeypatch.setattr(harness.store, "_save_state", fail)
        with pytest.raises(ActivityError) as error:
            await harness.service.refresh(team["team_id"], GROUP)
        assert error.value.code == "storage"
        assert harness.store.snapshot() == before

    asyncio.run(run())


def test_manual_team_and_credentials_survive_reopen_without_destructive_schema_upgrade(
    harness,
):
    manual = harness.manual()
    harness.save()
    restored = Store(harness.store.data_dir, clock=harness.clock)
    assert restored.snapshot()["schema_version"] == 1
    assert restored.get_team(manual["team_id"]) == manual
    assert CredentialStore(harness.store.data_dir).usable(OWNER)["owner_qq"] == OWNER


def test_only_successful_reminder_acknowledges_day_and_explicit_invalid_owners(harness):
    team = asyncio.run(harness.create())
    team_id = team["team_id"]
    harness.store.mark_credential_invalid(team_id, OWNER)
    harness.store.mark_credential_invalid(team_id, OWNER)
    harness.store.mark_credential_invalid(team_id, CAPTAIN)
    assert harness.store.get_team(team_id)["pending_invalid_owners"] == sorted(
        [OWNER, CAPTAIN]
    )
    assert not harness.store.day_record(team_id).get("reminder_sent", False)
    harness.store.mark_reminder_sent(team_id)
    harness.store.acknowledge_invalid_owners(team_id, [OWNER])
    assert harness.store.day_record(team_id)["reminder_sent"] is True
    assert harness.store.get_team(team_id)["pending_invalid_owners"] == [CAPTAIN]
    restored = Store(harness.store.data_dir, clock=harness.clock)
    assert restored.day_record(team_id)["reminder_sent"] is True
    assert restored.get_team(team_id)["pending_invalid_owners"] == [CAPTAIN]


def test_gifts_track_credential_replacement_deletion_and_refresh(
    harness,
):
    async def run():
        team = await harness.create()
        harness.clock.value = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        harness.credentials.delete(OWNER)
        unknown = await harness.service.refresh_gifts(team["team_id"])
        assert unknown["gift_states"]["403"]["status"] == "unknown"
        assert len(harness.client.calls) == 2
        harness.save()
        harness.client.responses.append(quota(1))
        pending = await harness.service.refresh_gifts(team["team_id"])
        assert pending["gift_states"]["403"]["status"] == "pending"
        first_revision = pending["gift_states"]["403"]["credential_revision"]
        harness.save()
        harness.client.responses.append(quota(0))
        claimed = await harness.service.refresh_gifts(team["team_id"])
        assert claimed["gift_states"]["403"]["status"] == "claimed"
        assert claimed["gift_states"]["403"]["credential_revision"] != first_revision
        count = len(harness.client.calls)
        harness.client.responses.append(quota(1))
        refreshed = await harness.service.refresh_gifts(team["team_id"])
        assert refreshed["gift_states"]["403"]["status"] == "pending"
        harness.credentials.delete(OWNER)
        unknown = await harness.service.refresh_gifts(team["team_id"])
        assert unknown["gift_states"]["403"]["status"] == "unknown"
        assert all(
            value == "unknown"
            for value in unknown["gift_states"]["403"]["rewards"].values()
        )
        assert len(harness.client.calls) == count + 1

    asyncio.run(run())


def test_auto_mapping_survives_absence_and_can_be_rewritten(harness):
    async def run():
        team = await harness.create()
        team_id = team["team_id"]
        harness.store.leave_team(team_id, OWNER)
        absent = [member for member in GROUP if str(member["user_id"]) != OWNER]
        harness.client.responses.extend([info(), points()])
        team = await harness.service.refresh(team_id, absent)
        assert OWNER not in team["members"]
        assert team["activity_members"]["403"]["reminder_qq"] == OWNER
        assert team["activity_members"]["403"]["mapping_source"] == "auto"
        team = harness.store.map_member(team_id, "403", REMINDER_ALT, GROUP)
        assert team["activity_members"]["403"]["reminder_qq"] == REMINDER_ALT
        assert team["activity_members"]["403"]["mapping_source"] == "manual"
        harness.client.responses.extend([info(), points()])
        team = await harness.service.refresh(team_id, GROUP)
        assert REMINDER_ALT in team["members"] and OWNER not in team["members"]
        assert team["activity_members"]["403"]["reminder_qq"] == REMINDER_ALT

    asyncio.run(run())


def test_server_create_rejects_registrant_absent_from_group_without_persisting(harness):
    async def run():
        absent = [member for member in GROUP if str(member["user_id"]) != OWNER]
        with pytest.raises(TeamError, match="建队人"):
            await harness.create(group=absent)
        assert harness.store.teams() == []

    asyncio.run(run())


def test_server_identity_mismatch_rejects_before_points_and_preserves_legacy_team(
    harness,
):
    async def run():
        team = harness.manual()
        harness.save()
        harness.client.responses.append(info(server_id="71002"))
        with pytest.raises(ActivityError) as error:
            await harness.service.refresh(team["team_id"], GROUP, owner_qq=OWNER)
        assert error.value.code == "team_mismatch"
        assert len(harness.client.calls) == 1
        assert harness.store.get_team(team["team_id"]) == team

    asyncio.run(run())


def test_duplicate_server_binding_preserves_existing_manual_team(harness):
    async def run():
        first = await harness.create()
        old = harness.manual(REMINDER_ALT, group="992")
        harness.save(REMINDER_ALT)
        member_list = mates()
        member_list[0].update(uid=REMINDER_ALT, self=1)
        member_list[2]["self"] = 0
        harness.client.responses.extend(
            [info(REMINDER_ALT, members=member_list), points()]
        )
        with pytest.raises(ActivityError) as error:
            await harness.service.refresh(old["team_id"], GROUP, owner_qq=REMINDER_ALT)
        assert error.value.code == "duplicate_team"
        assert harness.store.get_team(old["team_id"]) == old
        assert harness.store.get_team(first["team_id"]) == first

    asyncio.run(run())


def test_daily_status_transitions_ignore_manual_history_and_stale_days(harness):
    from core.reminder import member_rows

    async def run():
        old = harness.manual()
        harness.store.mark_done(old["team_id"], OWNER)
        harness.save()
        harness.client.responses.extend([info(), points()])
        team = await harness.service.refresh(old["team_id"], GROUP)
        team_id = team["team_id"]
        assert harness.store.member_checkin_days(team_id) == {}
        for remain, expected in [(1, "pending"), (0, "done"), (1, "pending")]:
            harness.client.responses.append(
                quota(rewards={"522114": {"remain": remain}})
            )
            team = await harness.service.refresh_gifts(team_id)
            rows = member_rows(
                team, harness.store.day_record(team_id)["done"], today="2026-11-03"
            )
            assert (
                next(row for row in rows if row["member_id"] == "403")["checkin_status"]
                == expected
            )
            assert harness.store.member_checkin_days(team_id) == (
                {"403": 1} if remain == 0 else {}
            )
        harness.client.responses.append(quota(rewards={"522114": {"remain": 0}}))
        team = await harness.service.refresh_gifts(team_id)
        harness.clock.value = datetime(2026, 11, 4, 10, tzinfo=TZ)
        assert all(not row["done"] for row in member_rows(team, {}, today="2026-11-04"))
        harness.client.responses.append((None, 503))
        team = await harness.service.refresh_gifts(team_id)
        assert team["gift_states"]["403"]["checkin"] == "unknown"
        assert harness.store.member_checkin_days(team_id) == {"403": 1}
        assert not harness.store.day_record(team_id).get("verified")
        harness.store.clear_owner_observations(team_id, OWNER)
        assert "403" not in harness.store.get_team(team_id)["gift_states"]
        assert harness.store.member_checkin_days(team_id) == {"403": 1}

    asyncio.run(run())


def test_activity_observations_keep_newer_signin_and_use_beijing_day(harness):
    async def run():
        harness.clock.value = datetime(2026, 11, 30, 0, 0, tzinfo=TZ)
        team = await harness.create()
        team_id = team["team_id"]
        pending = {
            "401": {"checkin": "pending", "checked_at": "2026-11-30T00:05:00+08:00"}
        }
        harness.store.record_activity_observations(
            team_id, pending, at=datetime(2026, 11, 29, 16, 5, tzinfo=timezone.utc)
        )
        assert harness.store.day_record(team_id, "2026-11-30")["verified"]["401"]["status"] == "pending"

        harness.store.record_activity_observations(
            team_id,
            {},
            at=datetime(2026, 11, 30, 0, 30, tzinfo=TZ),
            inferred_checkins={"401": "done"},
        )
        assert harness.store.member_checkin_days(team_id) == {"401": 1}

        # Replaying an older personal observation must not erase a later sign-in.
        harness.store.record_activity_observations(
            team_id, pending, at=datetime(2026, 11, 30, 1, 0, tzinfo=TZ)
        )
        assert harness.store.member_checkin_days(team_id) == {"401": 1}

        # A newer personal observation still takes priority over inference.
        pending["401"]["checked_at"] = "2026-11-30T02:00:00+08:00"
        harness.store.record_activity_observations(
            team_id,
            pending,
            at=datetime(2026, 11, 30, 2, 0, tzinfo=TZ),
            inferred_checkins={"401": "done"},
        )
        assert harness.store.member_checkin_days(team_id) == {}

    asyncio.run(run())


@pytest.mark.parametrize(
    ("points_for_402", "expected"),
    [(12, {"401": 1}), (13, {"401": 1, "402": 1})],
)
def test_recover_missed_signins_from_later_daily_snapshots(
    harness, tmp_path, points_for_402, expected
):
    team = asyncio.run(harness.create())
    team_id = team["team_id"]
    harness.store.record_daily_baseline(
        team_id,
        {"401": 10, "402": 10, "403": 10, "404": 10},
        at=datetime(2026, 11, 3, 0, 0, tzinfo=TZ),
    )
    harness.store.record_activity_observations(
        team_id,
        {},
        at=datetime(2026, 11, 3, 10, 0, tzinfo=TZ),
        inferred_checkins={"401": "pending", "404": "pending"},
    )
    harness.store.record_points_only(
        team_id, {"404": 14}, at=datetime(2026, 11, 3, 15, 0, tzinfo=TZ)
    )
    harness.store.record_points_only(
        team_id,
        {"401": 11, "402": points_for_402, "403": 11, "404": 13},
        at=datetime(2026, 11, 3, 20, 0, tzinfo=TZ),
    )
    harness.store.record_activity_observations(
        team_id,
        {"403": {"checkin": "pending", "checked_at": "2026-11-03T21:00:00+08:00"}},
        at=datetime(2026, 11, 3, 21, 0, tzinfo=TZ),
    )
    harness.clock.value = datetime(2026, 11, 3, 22, 0, tzinfo=TZ)

    restored = Store(tmp_path, clock=harness.clock)
    assert restored.member_checkin_days(team_id) == expected
    assert Store(tmp_path, clock=harness.clock).member_checkin_days(team_id) == expected


@pytest.mark.parametrize("remain", [None, -1, True, "invalid"])
def test_invalid_daily_quota_is_unknown_not_cumulative_points(harness, remain):
    async def run():
        team = await harness.create()
        harness.client.responses.append(quota(rewards={"522114": {"remain": remain}}))
        team = await harness.service.refresh_gifts(team["team_id"])
        assert team["gift_states"]["403"]["checkin"] == "unknown"
        assert harness.store.member_checkin_days(team["team_id"]) == {}

    asyncio.run(run())


def test_server_team_name_follows_leader_across_refresh_and_reload(harness, tmp_path):
    async def run():
        team = await harness.create()
        assert team["name"] == "虚构晨光 的小队"
        updated = mates()
        updated[1]["name"] = "虚构新队长"
        harness.client.responses.extend([info(members=updated), points()])
        refreshed = await harness.service.refresh(team["team_id"], GROUP)
        assert refreshed["name"] == "虚构新队长 的小队"
        raw = json.loads(harness.store.state_path.read_text(encoding="utf-8"))
        raw["teams"][team["team_id"]]["name"] = "旧登记人 的小队"
        harness.store.state_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        reloaded = Store(tmp_path, clock=harness.clock)
        assert reloaded.get_team(team["team_id"])["name"] == "虚构新队长 的小队"

    asyncio.run(run())


class SleepRecorder:
    """Records requested waits so task spacing is asserted without real delays."""

    def __init__(self):
        self.waits = []

    async def __call__(self, seconds):
        self.waits.append(seconds)


def test_panel_tasks_run_in_selected_order_with_one_second_spacing(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        sleeps = SleepRecorder()
        harness.client.responses.extend([
            info(),
            quota(rewards={"522114": {"remain": 1}, "521975": {"remain": 1}}),
            envelope({"ret": 0}),
            quota(rewards={"522114": {"remain": 1}, "521975": {"remain": 0}}),
            envelope({"ret": 0}),
            quota(rewards={"522114": {"remain": 0}, "521975": {"remain": 0}}),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["daily_login_reward", "daily_checkin"],
            sleep=sleeps,
        )
        assert [row["task"] for row in results] == [
            "daily_login_reward", "daily_checkin"
        ]
        assert [row["status"] for row in results] == ["claimed", "claimed"]
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert flows.index(521975) < flows.index(522114)
        # Exactly one gap between the two tasks; task internals never wait.
        assert sleeps.waits == [1.0]
        assert len(harness.client.role_calls) == 1

    asyncio.run(run())


def test_panel_tasks_skip_claimed_quota_and_keep_later_tasks_running(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        sleeps = SleepRecorder()
        harness.client.responses.extend([
            info(),
            quota(rewards={"522114": {"remain": 0}, "521975": {"remain": 1}}),
            ({"ret": 50003}, 200),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["daily_checkin", "daily_login_reward"],
            sleep=sleeps,
        )
        # Skipped pre-check neither sends 522114 nor sleeps before the first real write;
        # failed write does not trigger a redundant 521971 re-read.
        assert [row["status"] for row in results] == ["already", "failed"]
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert flows == [522109, 521971, 521975]
        assert sleeps.waits == []

    asyncio.run(run())


def test_panel_tasks_abort_remaining_tasks_and_preserve_unknown_checkin_after_7001(harness):
    async def run():
        harness.clock.value = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        team = await harness.create()
        harness.client.responses.append(
            quota(
                0,
                rewards={
                    "522114": {"remain": 1},
                    "522116": {"remain": 0},
                },
            )
        )
        await harness.service.refresh_gifts(team["team_id"])
        before_gift = harness.store.get_team(team["team_id"])["gift_states"]["403"]
        assert before_gift["checkin"] == "pending"
        assert before_gift["credential_revision"] is not None

        harness.client.calls.clear()
        sleeps = SleepRecorder()
        harness.clock.value = datetime(2026, 11, 9, 10, 0, tzinfo=TZ)
        harness.client.responses.extend([
            info(),
            quota(rewards={"522114": {"remain": 1}, "521975": {"remain": 1}}),
            ({"ret": 7001, "data": {}}, 200),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["daily_checkin", "daily_login_reward"],
            sleep=sleeps,
        )
        assert [row["status"] for row in results] == [
            "invalid_credential", "invalid_credential"
        ]
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert flows.count(522114) == 1 and 521975 not in flows
        assert harness.credentials.usable(OWNER) is None
        updated_team = harness.store.get_team(team["team_id"])
        assert updated_team["pending_invalid_owners"] == [OWNER]
        after_gift = updated_team["gift_states"]["403"]
        assert after_gift["checkin"] == "unknown"
        assert after_gift["credential_revision"] is None
        assert after_gift["status"] == "claimed"
        assert after_gift["rewards"]["10"] == "claimed"
        assert "403" not in harness.store.day_record(team["team_id"], "2026-11-09").get(
            "verified", {}
        )

    asyncio.run(run())


def _share_quota(share, gift):
    return quota(rewards={
        "522114": {"remain": 0},
        "521989": {"remain": share},
        "521972": {"remain": gift},
    })


# ------------------------------------- 面板可勾选：成行礼与档位礼包


def test_panel_team_gift_claims_only_after_day_eight(harness):
    """面板手动执行成行礼：8 日前不发请求，只回报不可领。"""
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([info(), quota(rewards={"522113": {"remain": 1}})])
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["team_gift"],
            sleep=SleepRecorder(),
        )
        assert results[0]["task"] == "team_gift"
        assert results[0]["status"] == "ineligible"
        # 未开放：不出现 522113 写请求。
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert 522113 not in flows

    asyncio.run(run())


def test_panel_team_gift_claims_and_writes_receipt_on_day_nine(harness):
    """9 日面板执行成行礼：写一次、复查归零、并记代领回执。"""
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(),
            quota(rewards={"522113": {"remain": 1}}),
            envelope({"ret": 0, "msg": "恭喜您获得了礼包"}),
            quota(rewards={"522113": {"remain": 0}}),
        ])
        harness.service.clock = lambda: datetime(2026, 11, 9, 10, 0, tzinfo=TZ)
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["team_gift"],
            sleep=SleepRecorder(),
        )
        assert results[0]["status"] == "claimed"
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert flows == [522109, 521971, 522113, 521971]

    asyncio.run(run())


def test_panel_team_gift_receipt_requires_reminder_mapping(harness):
    """代领回执只发给已对应提醒 QQ 的成员；没有对应就不写台账。"""
    async def run():
        team = await harness.create()
        # OWNER 在 create 里自动对应到 403，先解除对应再验证。
        harness.store.update_team(
            team["team_id"],
            activity_members={
                **team["activity_members"],
                "403": {**team["activity_members"]["403"], "reminder_qq": None},
            },
        )
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(),
            quota(rewards={"522113": {"remain": 1}}),
            envelope({"ret": 0, "msg": "恭喜您获得了礼包"}),
            quota(rewards={"522113": {"remain": 0}}),
        ])
        harness.service.clock = lambda: datetime(2026, 11, 9, 10, 0, tzinfo=TZ)
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["team_gift"],
            sleep=SleepRecorder(),
        )
        assert results[0]["status"] == "claimed"
        assert "auto_claimed" not in harness.store.day_record(team["team_id"])

    asyncio.run(run())


def test_panel_team_point_tiers_only_sends_reached_tiers(harness):
    """面板执行档位礼包：只发已达成的档位，未达成的不下发。"""
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        # 小队总积分 18 分：只有 10 分档达成。
        harness.client.responses.extend([
            info(),
            quota(rewards={"522116": {"remain": 1}, "522117": {"remain": 1}}),
            envelope({"ret": 0, "msg": "恭喜您获得了礼包"}),
            quota(rewards={"522116": {"remain": 0}, "522117": {"remain": 1}}),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["team_point_tiers"],
            sleep=SleepRecorder(),
        )
        assert results[0]["status"] == "claimed"
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert 522116 in flows
        assert 522117 not in flows
        assert 522118 not in flows
        receipts = harness.store.day_record(team["team_id"])["auto_claimed"]
        assert receipts["10"] == [OWNER]

    asyncio.run(run())


def test_panel_abort_still_reports_skipped_conditional_task(harness):
    """凭证缺失导致中止时，被跳过的附加任务也要有结果，不能只回报一半。"""
    async def run():
        team = await harness.create()
        # 摘掉 OWNER 的凭证，让 _panel_record 返回 None 走 abort 路径。
        harness.credentials.delete(OWNER)
        harness.client.calls.clear()
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["daily_checkin", "team_gift"],
            sleep=SleepRecorder(),
        )
        by_task = {row["task"]: row["status"] for row in results}
        # 每日签到因为没凭证而 no_credential；成行礼在 8 日前本就不可领。
        assert by_task["daily_checkin"] == "no_credential"
        assert by_task["team_gift"] == "ineligible"
        assert harness.client.calls == []

    asyncio.run(run())


def test_panel_team_point_tiers_does_not_record_historical_claimed_tier(harness):
    """M7 回归：10 分档往日已领（初始 remain=0），本次面板只新领 50 分档时，只为 50 分档写今日代领回执。"""
    async def run():
        team = await harness.create()
        harness.client.responses.extend([
            info(),
            points(values="20,20,10,10", total=60),
        ])
        await harness.service.refresh(team["team_id"], GROUP)
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(),
            quota(rewards={
                "522116": {"remain": 0},
                "522117": {"remain": 1},
                "522118": {"remain": 1},
            }),
            envelope({"ret": 0, "msg": "恭喜您获得了礼包"}),
            quota(rewards={
                "522116": {"remain": 0},
                "522117": {"remain": 0},
                "522118": {"remain": 1},
            }),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["team_point_tiers"],
            sleep=SleepRecorder(),
        )
        assert results[0]["status"] == "claimed"
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert flows == [522109, 521971, 522117, 521971]
        receipts = harness.store.day_record(team["team_id"])["auto_claimed"]
        assert receipts == {"50": [OWNER]}

    asyncio.run(run())


def test_activity_scope_ignores_unknown_flow_keys(harness):
    """S6 回归：activity_scope 只把 FLOW_KEYS 内的已知语义键纳入白名单。"""
    harness.store.update_settings(
        {
            "activity_flow_map": {
                **harness.store.settings_snapshot()["activity_flow_map"],
                "unexpected_lottery_flow": 999999,
            }
        }
    )
    scope = harness.service.scope()
    assert "unexpected_lottery_flow" not in scope["allowed"]
    assert 999999 not in scope["allowed_ids"]


def test_panel_mixed_tasks_reports_skipped_alongside_claimed(harness):
    """混合勾选时，能领的照领，不可领的附加任务也要如实回报。"""
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        # 8 日之前：成行礼不可领，但每日签到可以照常执行。
        harness.client.responses.extend([
            info(),
            quota(rewards={"522114": {"remain": 1}, "522113": {"remain": 1}}),
            envelope({"ret": 0}),
            quota(rewards={"522114": {"remain": 0}, "522113": {"remain": 1}}),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["daily_checkin", "team_gift"],
            sleep=SleepRecorder(),
        )
        by_task = {row["task"]: row["status"] for row in results}
        assert by_task["daily_checkin"] == "claimed"
        assert by_task["team_gift"] == "ineligible"
        # 成行礼未开放，全程不应出现 522113 写请求。
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert 522113 not in flows

    asyncio.run(run())


def test_panel_team_point_tiers_reports_ineligible_when_no_tier_reached(harness):
    """小队积分不足任何档位时，面板执行档位礼包不发请求。"""
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        # 刷新成 4 分：低于 10 分档，条件任务应当直接跳过。
        harness.client.responses.extend([
            info(),
            points(values="1,1,1,1", total=4),
        ])
        await harness.service.refresh(team["team_id"], GROUP)
        harness.client.calls.clear()
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["team_point_tiers"],
            sleep=SleepRecorder(),
        )
        assert results[0]["status"] == "ineligible"
        assert harness.client.calls == []

    asyncio.run(run())


def test_panel_share_runs_share_before_claim_and_reports_claimed(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        # 521972 reads remain=0 before the share; only a spent 521989 means "already".
        harness.client.responses.extend([
            info(), _share_quota(1, 0),
            envelope({"ret": 0}), envelope({"ret": 0}),
            _share_quota(0, 0),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"], target_qq=OWNER, tasks=["daily_task"]
        )
        assert results[0]["status"] == "claimed"
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert flows == [522109, 521971, 521989, 521972, 521971]

    asyncio.run(run())


def test_panel_share_skips_when_share_and_gift_are_spent(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([info(), _share_quota(0, 0)])
        results = await harness.service.run_panel_tasks(
            team["team_id"], target_qq=OWNER, tasks=["daily_task"]
        )
        assert results[0]["status"] == "already"
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert 521989 not in flows and 521972 not in flows

    asyncio.run(run())


def test_panel_share_rejected_for_non_supercore_does_not_request_gift(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(), _share_quota(1, 0),
            envelope({"ret": 40006, "msg": "抱歉，仅限超核玩家才可参与"}),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"], target_qq=OWNER, tasks=["daily_task"]
        )
        assert results[0]["status"] == "not_supercore"
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert 521972 not in flows

    asyncio.run(run())


def test_panel_share_aborts_on_invalid_credential_at_share(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(), _share_quota(1, 0), envelope({"ret": 7001}),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"], target_qq=OWNER, tasks=["daily_task", "daily_login_reward"]
        )
        assert [row["status"] for row in results] == [
            "invalid_credential", "invalid_credential"
        ]
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert 521972 not in flows and 521975 not in flows

    asyncio.run(run())


def test_panel_tasks_reject_unknown_task_without_any_request(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        for tasks in (
            [],
            ["share_daily_task"],
            ["521989"],
            ["522113"],
            ["daily_checkin", "x"],
        ):
            with pytest.raises(ActivityError) as error:
                await harness.service.run_panel_tasks(
                    team["team_id"], target_qq=OWNER, tasks=tasks
                )
            assert error.value.code == "invalid_task"
        assert harness.client.calls == []

    asyncio.run(run())


def test_panel_rewards_never_send_unknown_quota_and_report_ineligible(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        # 521975 has no `remain` at all; 521973 is explicitly disqualified.
        harness.client.responses.extend([
            info(),
            quota(
                rewards={
                    "522114": {"remain": 0},
                    "521973": {"remain": 1, "giftQualified": 0},
                }
            ),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["daily_login_reward", "daily_spend_reward"],
            sleep=SleepRecorder(),
        )
        assert [row["status"] for row in results] == ["failed", "ineligible"]
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert 521975 not in flows and 521973 not in flows

    asyncio.run(run())


def test_panel_rewards_confirm_partial_success_as_unconfirmed(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(),
            quota(
                rewards={
                    "522114": {"remain": 0},
                    "521976": {"remain": 1},
                    "521979": {"remain": 1},
                }
            ),
            envelope({"ret": 0}),
            envelope({"ret": 0}),
            # Only 521976 actually flipped; 521979 did not.
            quota(
                rewards={
                    "522114": {"remain": 0},
                    "521976": {"remain": 0},
                    "521979": {"remain": 1},
                }
            ),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["login_streak_reward"],
            sleep=SleepRecorder(),
        )
        assert results[0]["status"] == "unconfirmed"

    asyncio.run(run())


def test_panel_reward_only_run_keeps_the_signin_ledger_untouched(harness):
    async def run():
        team = await harness.create()
        harness.client.responses.extend([
            info(),
            quota(rewards={"522114": {"remain": 1}, "521975": {"remain": 1}}),
            envelope({"ret": 0}),
            quota(rewards={"522114": {"remain": 1}, "521975": {"remain": 0}}),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"], target_qq=OWNER, tasks=["daily_login_reward"]
        )
        assert results[0]["status"] == "claimed"
        # `claims` is the sign-in ledger; a reward-only run must not write to it.
        assert harness.store.day_record(team["team_id"]).get("claims", {}) == {}

    asyncio.run(run())


@pytest.mark.parametrize(
    "flow_id,payload,expected",
    [
        # 20:00 non-supercore spend_streak_reward & daily_spend_reward
        *(
            (
                flow,
                envelope({"ret": 40006, "msg": "很抱歉，活动仅限超核玩家参与。"}),
                "not_supercore",
            )
            for flow in (521990, 521973)
        ),
        # 20:00 supercore spend_streak_reward & daily_spend_reward unmet condition
        *(
            (
                flow,
                envelope({"ret": 40006, "msg": "抱歉，你当前尚未满足条件，无法领取奖励"}),
                "ineligible",
            )
            for flow in (521990, 521973)
        ),
        # 20:00 non-supercore login_streak_reward & daily_login_reward
        *(
            (
                flow,
                envelope({"ret": 40006, "msg": "抱歉，仅限超核玩家才可参与"}),
                "not_supercore",
            )
            for flow in (521976, 521975)
        ),
        # 20:00 supercore login_streak_reward insufficient days
        (521976, envelope({"ret": 40006, "msg": "签到天数不足"}), "ineligible"),
        # 20:00 supercore daily_login_reward claimed
        (
            521975,
            envelope({"ret": 0, "msg": "恭喜您获得了礼包： 每日登录礼 "}),
            "claimed",
        ),
        # 20:50 paid_checkin unmet spend (both supercore and non-supercore)
        (
            522115,
            envelope({"ret": 40006, "msg": "抱歉，你当前尚未满足条件，无法领取奖励"}),
            "ineligible",
        ),
        # 522114 repeat claim and explicit already-claimed messages
        (522114, envelope({"ret": 40006, "msg": "很抱歉，领取次数已用完"}), "already"),
        (522114, envelope({"ret": 40006, "msg": ""}), "already"),
        (521975, envelope({"ret": 40006, "msg": "今日已领取"}), "already"),
        (522115, envelope({"ret": 40006, "msg": "领取次数已用完"}), "already"),
        # Unknown 40006 on non-522114 must fall back to ineligible, never already
        (521975, envelope({"ret": 40006, "msg": "活动条件校验未通过"}), "ineligible"),
        (522115, envelope({"ret": 40006, "msg": ""}), "ineligible"),
        # Invalid credential and outer failure boundaries
        (521975, {"ret": 7001, "data": {}}, "invalid_credential"),
        (521975, envelope({"ret": 7001, "msg": "登录态失效"}), "invalid_credential"),
        (521975, {"ret": 50003, "data": {"ret": 0}}, "failed"),
    ],
)
def test_claim_outcome_classifies_real_sample_shapes(flow_id, payload, expected):
    # 日报到编号由本期解析给出，这里按同一期的编号传入。
    assert claim_outcome(payload, flow_id=flow_id, daily_flow_id=522114) == expected


def test_reward_flows_use_claim_outcome_without_echoing_server_msg(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(),
            envelope({"ret": 40006, "msg": "抱歉，仅限超核玩家才可参与"}),
            envelope({"ret": 40006, "msg": "抱歉，你当前尚未满足条件，无法领取奖励"}),
            envelope({"ret": 0, "msg": "恭喜您获得了礼包： 每日登录礼 "}),
        ])
        results = await harness.service.run_reward_flows(
            team["team_id"], [521975, 522115, 521973]
        )
        owner_rows = [row for row in results if row["owner_qq"] == OWNER]
        assert [row["status"] for row in owner_rows] == [
            "not_supercore", "ineligible", "claimed"
        ]
        assert all(row["msg"] == "" for row in owner_rows)

    asyncio.run(run())


def test_panel_rewards_multi_tier_partial_claim_succeeds_when_claimed_tier_flips(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        sleeps = SleepRecorder()
        harness.client.responses.extend([
            info(),
            quota(
                rewards={
                    "522114": {"remain": 0},
                    "521976": {"remain": 1},
                    "521979": {"remain": 1},
                    "521980": {"remain": 1},
                    "521990": {"remain": 1},
                    "521991": {"remain": 1},
                    "521974": {"remain": 1},
                    "521981": {"remain": 1},
                    "521982": {"remain": 1},
                    "521983": {"remain": 1},
                }
            ),
            # login_streak_reward: 7-day claimed, 15/28-day insufficient days
            envelope({"ret": 0, "msg": "恭喜您获得了礼包"}),
            envelope({"ret": 40006, "msg": "签到天数不足"}),
            envelope({"ret": 40006, "msg": "签到天数不足"}),
            quota(
                rewards={
                    "522114": {"remain": 0},
                    "521976": {"remain": 0},
                    "521979": {"remain": 1},
                    "521980": {"remain": 1},
                    "521990": {"remain": 1},
                    "521991": {"remain": 1},
                    "521974": {"remain": 1},
                    "521981": {"remain": 1},
                    "521982": {"remain": 1},
                    "521983": {"remain": 1},
                }
            ),
            # spend_streak_reward: 198 claimed, higher 5 tiers unmet condition
            envelope({"ret": 0, "msg": "恭喜您获得了礼包"}),
            *(
                envelope({"ret": 40006, "msg": "抱歉，你当前尚未满足条件，无法领取奖励"})
                for _ in range(5)
            ),
            quota(
                rewards={
                    "522114": {"remain": 0},
                    "521976": {"remain": 0},
                    "521979": {"remain": 1},
                    "521980": {"remain": 1},
                    "521990": {"remain": 0},
                    "521991": {"remain": 1},
                    "521974": {"remain": 1},
                    "521981": {"remain": 1},
                    "521982": {"remain": 1},
                    "521983": {"remain": 1},
                }
            ),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["login_streak_reward", "spend_streak_reward"],
            sleep=sleeps,
        )
        assert [row["status"] for row in results] == ["claimed", "claimed"]
        assert sleeps.waits == [1.0]

    asyncio.run(run())


def test_panel_tasks_continue_and_persist_when_middle_task_raises_credential_error(
    harness, monkeypatch
):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        sleeps = SleepRecorder()
        harness.client.responses.extend([
            info(),
            quota(
                rewards={
                    "522114": {"remain": 1},
                    "521975": {"remain": 1},
                    "522115": {"remain": 1},
                }
            ),
            # Task 1 (522114) succeeds and confirms
            envelope({"ret": 0}),
            quota(
                rewards={
                    "522114": {"remain": 0},
                    "521975": {"remain": 1},
                    "522115": {"remain": 1},
                }
            ),
            # Task 2 (521975) raises CredentialError("network") via OSError
            OSError("synthetic gateway timeout"),
            # Task 3 (522115) still runs and returns real 40006 ineligible
            envelope({"ret": 40006, "msg": "抱歉，你当前尚未满足条件，无法领取奖励"}),
        ])
        results = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["daily_checkin", "daily_login_reward", "paid_checkin"],
            sleep=sleeps,
        )
        assert [row["status"] for row in results] == [
            "claimed", "failed", "ineligible"
        ]
        assert sleeps.waits == [1.0, 1.0]
        claims = harness.store.day_record(team["team_id"])["claims"]
        assert claims["403"]["status"] == "claimed"
        assert harness.store.get_team(team["team_id"])["gift_states"]["403"]["checkin"] == "done"

        # Storage CredentialError converts to ActivityError("storage")
        monkeypatch.setattr(
            harness.credentials,
            "update_identity",
            lambda *a, **kw: (_ for _ in ()).throw(
                CredentialError("scan", reason="storage")
            ),
        )
        harness.client.responses.append(info())
        with pytest.raises(ActivityError) as err:
            await harness.service.run_panel_tasks(
                team["team_id"], target_qq=OWNER, tasks=["daily_checkin"]
            )
        assert err.value.code == "storage"


# ------------------------------------- 小队成行礼与积分档位奖励自动领取


def test_reward_targets_include_gift_only_from_day_eight():
    """成行礼 8 日开放；档位只取小队积分已达成的那些。"""
    tiers = {10: 522116, 50: 522117, 100: 522118}
    assert reward_targets(points=0, day=7, gift_flow=522113, tier_flows=tiers) == []
    assert reward_targets(points=0, day=8, gift_flow=522113, tier_flows=tiers) == [
        ("gift", 0, 522113)
    ]
    # 成行礼排在最前，档位从低到高；未达成的 50/100 不下发。
    assert reward_targets(points=12, day=9, gift_flow=522113, tier_flows=tiers) == [
        ("gift", 0, 522113),
        ("tier", 10, 522116),
    ]
    # 未解析到成行礼编号时只领档位，不影响档位这条路径。
    assert reward_targets(points=120, day=9, gift_flow=None, tier_flows=tiers) == [
        ("tier", 10, 522116),
        ("tier", 50, 522117),
        ("tier", 100, 522118),
    ]
    # 积分不够任何档位、也没有成行礼可领时什么都不发。
    assert reward_targets(points=3, day=9, gift_flow=None, tier_flows=tiers) == []


def test_claim_team_rewards_claims_gift_and_reached_tiers_then_confirms(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        sleeps = SleepRecorder()
        harness.client.responses.extend([
            # 403 (OWNER) 的 522109 + 521971
            info(),
            quota(rewards={
                "522113": {"remain": 1},
                "522114": {"remain": 1},
                "522116": {"remain": 1},
                "522117": {"remain": 1},
            }),
            # 成行礼 → 10 分档：两次写请求
            envelope({"ret": 0, "msg": "恭喜您获得了礼包"}),
            envelope({"ret": 0, "msg": "恭喜您获得了礼包"}),
            # 复查 521971：两个 remain 都归零
            quota(rewards={
                "522113": {"remain": 0},
                "522114": {"remain": 1},
                "522116": {"remain": 0},
                "522117": {"remain": 1},
            }),
        ])
        results = await harness.service.claim_team_rewards(
            team["team_id"], at=datetime(2026, 11, 9, 10, 0, tzinfo=TZ), sleep=sleeps
        )
        # 只有 OWNER 有凭证；其余三人 no_credential。
        by_member = {row["member_id"]: row for row in results}
        assert by_member["403"]["status"] == "claimed"
        assert by_member["403"]["rewards"] == {"gift": "claimed", "10": "claimed"}
        for member_id in ("401", "402", "404"):
            assert by_member[member_id]["status"] == "no_credential"
            assert by_member[member_id]["rewards"] == {}
        # 两次写请求之间有一次间隔，读请求不额外等待。
        assert sleeps.waits == [1.0]
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        # 小队总积分 18 分：只下发成行礼与 10 分档，50/100/200/300 一个都不发。
        assert flows == [522109, 521971, 522113, 522116, 521971]
        # 写请求都带上了本人角色，且不改动每日签到积分。
        for _, request in harness.client.calls:
            assert request["json"]["flow_id"] != 522114

    asyncio.run(run())


def test_claim_daily_then_team_rewards_persists_gift_state_for_reuse_today_claim(harness):
    """同一时刻先领每日签到（此时成行礼 remain=1）、再领成行礼与档位礼包后，reuse_today_claim=True 刷新仍保持成行礼与档位已领。"""
    async def run():
        at = datetime(2026, 11, 9, 9, 50, tzinfo=TZ)
        harness.clock.value = at
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([
            # 1) claim_daily: 此时 522114 刚领完，但 522113 与 522116 的 remain 仍为 1
            info(),
            quota(rewards={
                "522113": {"remain": 1},
                "522114": {"remain": 1},
                "522116": {"remain": 1},
                "522117": {"remain": 1},
            }),
            envelope({"ret": 0, "msg": "ok"}),
            quota(rewards={
                "522113": {"remain": 1},
                "522114": {"remain": 0},
                "522116": {"remain": 1},
                "522117": {"remain": 1},
            }),
            # 2) claim_team_rewards: 领取 522113 与 522116，复查 521971 均变为 remain=0
            info(),
            quota(rewards={
                "522113": {"remain": 1},
                "522114": {"remain": 0},
                "522116": {"remain": 1},
                "522117": {"remain": 1},
            }),
            envelope({"ret": 0, "msg": "恭喜您获得了礼包：冒险者集结礼"}),
            envelope({"ret": 0, "msg": "恭喜您获得了礼包"}),
            quota(rewards={
                "522113": {"remain": 0},
                "522114": {"remain": 0},
                "522116": {"remain": 0},
                "522117": {"remain": 1},
            }),
        ])
        daily_res = await harness.service.claim_daily(
            team["team_id"], slot="09:50", day="2026-11-09"
        )
        assert daily_res[2]["status"] == "claimed"
        assert harness.store.get_team(team["team_id"])["gift_states"]["403"]["status"] == "pending"
        assert harness.store.get_team(team["team_id"])["gift_states"]["403"]["rewards"]["10"] == "unclaimed"

        reward_res = await harness.service.claim_team_rewards(
            team["team_id"], at=at, sleep=SleepRecorder()
        )
        assert reward_res[2]["status"] == "claimed"
        assert reward_res[2]["rewards"] == {"gift": "claimed", "10": "claimed"}

        calls_before_refresh = len(harness.client.calls)
        refreshed = await harness.service.refresh_gifts(
            team["team_id"], reuse_today_claim=True
        )
        assert len(harness.client.calls) == calls_before_refresh
        state = refreshed["gift_states"]["403"]
        assert state["checkin"] == "done"
        assert state["claim_status"] == "claimed"
        assert state["claim_at"] == "2026-11-09T09:50:00+08:00"
        assert state["status"] == "claimed"
        assert state["rewards"]["10"] == "claimed"
        assert state["rewards"]["50"] == "unclaimed"

    asyncio.run(run())


def test_claim_team_rewards_skips_write_when_everything_already_claimed(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(),
            quota(rewards={
                "522113": {"remain": 0},
                "522116": {"remain": 0},
            }),
        ])
        results = await harness.service.claim_team_rewards(
            team["team_id"], at=datetime(2026, 11, 9, 10, 0, tzinfo=TZ),
            sleep=SleepRecorder(),
        )
        owner_row = next(row for row in results if row["member_id"] == "403")
        assert owner_row["status"] == "already"
        assert owner_row["rewards"] == {"gift": "already", "10": "already"}
        # 没有写请求，也没有为了复查多读一次 521971。
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert flows == [522109, 521971]

    asyncio.run(run())


def test_claim_team_rewards_reports_unconfirmed_when_remain_does_not_flip(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(),
            quota(rewards={"522113": {"remain": 1}, "522116": {"remain": 0}}),
            # 服务端返回成功，但复查时成行礼仍待领
            envelope({"ret": 0, "msg": "恭喜您获得了礼包"}),
            quota(rewards={"522113": {"remain": 1}, "522116": {"remain": 0}}),
        ])
        results = await harness.service.claim_team_rewards(
            team["team_id"], at=datetime(2026, 11, 9, 10, 0, tzinfo=TZ),
            sleep=SleepRecorder(),
        )
        owner_row = next(row for row in results if row["member_id"] == "403")
        assert owner_row["rewards"] == {"gift": "unconfirmed", "10": "already"}
        assert owner_row["status"] == "unconfirmed"

    asyncio.run(run())


def test_claim_team_rewards_reports_ineligible_without_writing(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(),
            quota(rewards={
                "522113": {"remain": 1, "giftQualified": 0},
                "522116": {"remain": 1},
            }),
            envelope({"ret": 0, "msg": "恭喜您获得了礼包"}),
            quota(rewards={
                "522113": {"remain": 1, "giftQualified": 0},
                "522116": {"remain": 0},
            }),
        ])
        results = await harness.service.claim_team_rewards(
            team["team_id"], at=datetime(2026, 11, 9, 10, 0, tzinfo=TZ),
            sleep=SleepRecorder(),
        )
        owner_row = next(row for row in results if row["member_id"] == "403")
        assert owner_row["rewards"] == {"gift": "ineligible", "10": "claimed"}
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        # giftQualified 为假时不发成行礼写请求。
        assert flows.count(522113) == 0

    asyncio.run(run())


def test_claim_team_rewards_invalidates_credential_and_stops_member(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(),
            quota(rewards={"522113": {"remain": 1}, "522116": {"remain": 1}}),
            {"ret": 7001, "data": {}},
        ])
        results = await harness.service.claim_team_rewards(
            team["team_id"], at=datetime(2026, 11, 9, 10, 0, tzinfo=TZ),
            sleep=SleepRecorder(),
        )
        owner_row = next(row for row in results if row["member_id"] == "403")
        assert owner_row["status"] == "invalid_credential"
        assert harness.credentials.usable(OWNER) is None
        assert harness.store.get_team(team["team_id"])["pending_invalid_owners"] == [OWNER]
        # 凭证失效后不再发后续档位请求。
        flows = [request["json"]["flow_id"] for _, request in harness.client.calls]
        assert flows.count(522116) == 0

    asyncio.run(run())


def test_claim_team_rewards_reports_no_credential_when_role_verification_is_unusable(harness):
    """角色校正阶段发现凭证不可用时，该队员记 no_credential 而不是 failed。"""
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        # 522109 能读，但本人资格流程报 7001 → 凭证失效路径。
        harness.client.responses.extend([info(), {"ret": 7001, "data": {}}])
        results = await harness.service.claim_team_rewards(
            team["team_id"], at=datetime(2026, 11, 9, 10, 0, tzinfo=TZ),
            sleep=SleepRecorder(),
        )
        owner_row = next(row for row in results if row["member_id"] == "403")
        assert owner_row["status"] == "invalid_credential"

    asyncio.run(run())


def test_claim_team_rewards_returns_empty_for_manual_team(harness):
    async def run():
        # 手动小队没有 server_team_id，任何请求都不该发出。
        team = harness.manual(owner="990111999")
        harness.client.calls.clear()
        assert await harness.service.claim_team_rewards(team["team_id"]) == []
        assert harness.client.calls == []

    asyncio.run(run())


# ------------------------------------- Issue #38：每日签到 40006 未登录游戏与复查仍可领


def test_daily_checkin_40006_not_logged_in_across_paths_and_retries_next_slot(harness):
    """每日签到返回 40006「请登录游戏后再来」时，小队、个人、面板手动领取均记 not_logged_in，下一时刻重试 522114。"""
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        not_logged_in_payload = envelope({"ret": 40006, "msg": "请登录游戏后再来"})
        unclaimed_quota = quota(
            rewards={"522114": {"giftQualified": 1, "remain": 1, "total": 1}}
        )
        claimed_quota = quota(
            rewards={"522114": {"giftQualified": 1, "remain": 0, "total": 1}}
        )

        # 1) 小队路径：09:50 返回 40006 请登录游戏后再来 -> not_logged_in（不额外复查 521971）
        harness.client.responses.extend([info(), unclaimed_quota, not_logged_in_payload])
        first_run = await harness.service.claim_daily(
            team["team_id"], slot="09:50", day="2026-11-07"
        )
        assert first_run[2]["status"] == "not_logged_in"
        assert first_run[2]["checkin"] == "pending"
        assert (
            harness.store.owner_claim(OWNER, "09:50", day="2026-11-07")["status"]
            == "not_logged_in"
        )
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109,
            521971,
            522114,
        ]

        # 同一天下一领取时刻（16:50）再次请求 522114 并领取成功
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(),
            unclaimed_quota,
            envelope({"ret": 0}),
            claimed_quota,
        ])
        second_run = await harness.service.claim_daily(
            team["team_id"], slot="16:50", day="2026-11-07"
        )
        assert second_run[2]["status"] == "claimed"
        assert second_run[2]["checkin"] == "done"
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109,
            521971,
            522114,
            521971,
        ]

        # 2) 个人路径 claim_one_owner：同样记为 not_logged_in
        harness.client.calls.clear()
        harness.client.responses.extend([info(), unclaimed_quota, not_logged_in_payload])
        personal_res = await harness.service.claim_one_owner(OWNER)
        assert personal_res["status"] == "not_logged_in"
        assert personal_res["checkin"] == "pending"
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109,
            521971,
            522114,
        ]

        # 3) 管理页手动领取 run_panel_tasks：同样记为 not_logged_in，并写入小队当日台账
        harness.client.calls.clear()
        harness.client.responses.extend([info(), unclaimed_quota, not_logged_in_payload])
        panel_res = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["daily_checkin"],
            sleep=SleepRecorder(),
        )
        assert panel_res[0]["status"] == "not_logged_in"
        assert (
            harness.store.day_record(team["team_id"])["claims"]["403"]["status"]
            == "not_logged_in"
        )
        assert (
            harness.store.get_team(team["team_id"])["gift_states"]["403"]["checkin"]
            == "pending"
        )

    asyncio.run(run())


@pytest.mark.parametrize("remain_after,expected_status,expected_checkin", [
    (1, "unconfirmed", "pending"),
    (0, "already", "done"),
])
def test_daily_checkin_40006_unknown_msg_rechecks_quota_across_paths(
    harness, remain_after, expected_status, expected_checkin
):
    """每日签到 40006 为未知文案时，复查仍可领记 unconfirmed，复查已领记 already。"""
    async def run():
        team = await harness.create()
        unknown_40006 = envelope({"ret": 40006, "msg": "未知的服务端提示文案"})
        before_quota = quota(
            rewards={"522114": {"giftQualified": 1, "remain": 1, "total": 1}}
        )
        after_quota = quota(
            rewards={"522114": {"giftQualified": 1, "remain": remain_after, "total": 1}}
        )

        # 小队路径
        harness.client.calls.clear()
        harness.client.responses.extend([info(), before_quota, unknown_40006, after_quota])
        team_res = (await harness.service.claim_daily(team["team_id"]))[2]
        assert team_res["status"] == expected_status
        assert team_res["checkin"] == expected_checkin

        # 个人路径
        harness.client.calls.clear()
        harness.client.responses.extend([info(), before_quota, unknown_40006, after_quota])
        personal_res = await harness.service.claim_one_owner(OWNER)
        assert personal_res["status"] == expected_status
        assert personal_res["checkin"] == expected_checkin

        # 管理页手动领取
        harness.client.calls.clear()
        harness.client.responses.extend([info(), before_quota, unknown_40006, after_quota])
        panel_res = await harness.service.run_panel_tasks(
            team["team_id"],
            target_qq=OWNER,
            tasks=["daily_checkin"],
            sleep=SleepRecorder(),
        )
        assert panel_res[0]["status"] == expected_status
        assert (
            harness.store.get_team(team["team_id"])["gift_states"]["403"]["checkin"]
            == expected_checkin
        )

    asyncio.run(run())


def test_wechat_credential_auto_refreshes_on_7001_and_completes_claim(harness):
    """微信凭证在查询返回 7001 时自动调用 refresh_token 续期一次并重试成功。"""
    async def run():
        wx_uid = "wxSyntheticMember00000000001"
        team_mates = mates(wx_uid)
        team_mates[3]["uid"] = wx_uid
        team_mates[3]["self"] = 0
        team_mates[2]["self"] = 1
        team = await harness.create(members=team_mates)
        wx_headers = {
            "T-OPENID": wx_uid,
            "T-APPID": "wxfa0c35392d06b82f",
            "T-ACCESS-TOKEN": "SYNTHETIC_WX_OLD_TOKEN",
            "T-ACCOUNT-TYPE": "wx",
        }
        harness.credentials.save(
            wx_uid,
            wx_headers,
            verified=True,
            consent_at=CONSENT_AT,
            initiator_qq=REMINDER_WX,
            team_id=SERVER_ID,
            team_name="虚构服务器小队",
            role=ROLE,
            nickname="虚构海风",
            avatar="https://example.invalid/wx.jpg",
            refresh_token="SYNTHETIC_WX_OLD_REFRESH",
        )
        harness.store.map_member(team["team_id"], "404", REMINDER_WX, GROUP)
        wx_self_mates = mates(wx_uid)
        wx_self_mates[3]["uid"] = wx_uid
        wx_self_mates[3]["self"] = 1
        harness.client.calls.clear()
        harness.client.responses.extend([
            # 1) First 522109 returns 7001
            ({"ret": 7001, "msg": "access token is illegal", "data": {}}, 200),
            # 2) GET sns/oauth2/refresh_token returns new tokens
            ({
                "access_token": "SYNTHETIC_WX_NEW_TOKEN",
                "refresh_token": "SYNTHETIC_WX_NEW_REFRESH",
                "openid": wx_uid,
                "expires_in": 7200,
            }, 200),
            # 3) Retried 522109 succeeds
            info(wx_uid, members=wx_self_mates),
            # 4) 521971 pre-check
            quota(rewards={"522114": {"giftQualified": 1, "remain": 1, "total": 1}}),
            # 5) 522114 claim succeeds
            envelope({"ret": 0, "msg": "ok"}),
            # 6) 521971 post-check
            quota(rewards={"522114": {"giftQualified": 1, "remain": 0, "total": 1}}),
        ])
        results = await harness.service.claim_daily(
            team["team_id"], target_qq=REMINDER_WX
        )
        assert len(results) == 1
        assert results[0]["status"] == "claimed"
        saved = harness.credentials.usable(wx_uid)
        assert saved is not None
        assert saved["headers"]["T-ACCESS-TOKEN"] == "SYNTHETIC_WX_NEW_TOKEN"
        assert saved["refresh_token"] == "SYNTHETIC_WX_NEW_REFRESH"

    asyncio.run(run())


def test_wechat_write_7001_refreshes_once_and_failed_refresh_marks_invalid(harness):
    """写接口（如 522114）返回 7001 时同样触发单次续期并重试；续期失败或重试仍 7001 时标记失效且不循环。"""
    async def run():
        wx_uid = "wxSyntheticMember00000000002"
        team_mates = mates(wx_uid)
        team_mates[3]["uid"] = wx_uid
        team_mates[3]["self"] = 0
        team_mates[2]["self"] = 1
        team = await harness.create(members=team_mates)
        wx_headers = {
            "T-OPENID": wx_uid,
            "T-APPID": "wxfa0c35392d06b82f",
            "T-ACCESS-TOKEN": "SYNTHETIC_WX_WRITE_OLD_TOKEN",
            "T-ACCOUNT-TYPE": "wx",
        }
        harness.credentials.save(
            wx_uid,
            wx_headers,
            verified=True,
            consent_at=CONSENT_AT,
            initiator_qq=REMINDER_WX,
            team_id=SERVER_ID,
            team_name="虚构服务器小队",
            role=ROLE,
            nickname="虚构海风",
            avatar="https://example.invalid/wx.jpg",
            refresh_token="SYNTHETIC_WX_WRITE_OLD_REFRESH",
        )
        old_rev = harness.credentials.usable(wx_uid)["revision"]
        harness.store.map_member(team["team_id"], "404", REMINDER_WX, GROUP)
        wx_self_mates = mates(wx_uid)
        wx_self_mates[3]["uid"] = wx_uid
        wx_self_mates[3]["self"] = 1

        # Part A: 522109 and 521971 succeed, 522114 returns 7001 -> refreshes once -> retries 522114 -> succeeds
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(wx_uid, members=wx_self_mates),
            quota(rewards={"522114": {"giftQualified": 1, "remain": 1, "total": 1}}),
            ({"ret": 7001, "msg": "access token is illegal", "data": {}}, 200),
            ({
                "access_token": "SYNTHETIC_WX_WRITE_NEW_TOKEN",
                "refresh_token": "SYNTHETIC_WX_WRITE_NEW_REFRESH",
                "openid": wx_uid,
                "expires_in": 7200,
            }, 200),
            envelope({"ret": 0, "msg": "ok"}),
            quota(rewards={"522114": {"giftQualified": 1, "remain": 0, "total": 1}}),
        ])
        results = await harness.service.claim_daily(
            team["team_id"], target_qq=REMINDER_WX
        )
        assert results[0]["status"] == "claimed"
        saved = harness.credentials.usable(wx_uid)
        assert saved["headers"]["T-ACCESS-TOKEN"] == "SYNTHETIC_WX_WRITE_NEW_TOKEN"
        assert saved["revision"] != old_rev

        # Part B: When 7001 occurs and refresh_wechat_token fails (e.g. errcode=40030),
        # it does not loop, marks credential invalid, and records pending_invalid_owners.
        harness.client.calls.clear()
        harness.client.responses.extend([
            ({"ret": 7001, "msg": "access token is illegal", "data": {}}, 200),
            ({"errcode": 40030, "errmsg": "invalid refresh_token"}, 200),
        ])
        results_fail = await harness.service.claim_daily(
            team["team_id"], target_qq=REMINDER_WX
        )
        assert results_fail[0]["status"] == "invalid_credential"
        assert harness.credentials.usable(wx_uid) is None
        assert harness.credentials.get(wx_uid)["invalid"] is True
        assert wx_uid in harness.store.get_team(team["team_id"])["pending_invalid_owners"]
        refresh_gets = [
            url for url, _ in harness.client.calls if "sns/oauth2/refresh_token" in url
        ]
        assert len(refresh_gets) == 1

    asyncio.run(run())



def _setup_wx_refresh_team(harness, wx_uid: str):
    team_mates = mates(wx_uid)
    team_mates[3]["uid"] = wx_uid
    team_mates[3]["self"] = 0
    team_mates[2]["self"] = 1

    async def create():
        team = await harness.create(members=team_mates)
        wx_headers = {
            "T-OPENID": wx_uid,
            "T-APPID": "wxfa0c35392d06b82f",
            "T-ACCESS-TOKEN": f"SYNTHETIC_WX_TOKEN_{wx_uid[-4:]}",
            "T-ACCOUNT-TYPE": "wx",
        }
        harness.credentials.save(
            wx_uid,
            wx_headers,
            verified=True,
            consent_at=CONSENT_AT,
            initiator_qq=REMINDER_WX,
            team_id=SERVER_ID,
            team_name="虚构服务器小队",
            role=ROLE,
            nickname="虚构海风",
            avatar="https://example.invalid/wx.jpg",
            refresh_token=f"SYNTHETIC_WX_REFRESH_{wx_uid[-4:]}",
        )
        harness.store.map_member(team["team_id"], "404", REMINDER_WX, GROUP)
        wx_self_mates = mates(wx_uid)
        wx_self_mates[3]["uid"] = wx_uid
        wx_self_mates[3]["self"] = 1
        harness.client.calls.clear()
        return team, wx_self_mates

    return create()


def test_wechat_refresh_network_error_preserves_credential(harness):
    """微信续期遇到网络错误/超时时，按网络错误处理，保留凭证不标失效。"""
    async def run():
        wx_uid = "wxSyntheticMember00000000011"
        team, _ = await _setup_wx_refresh_team(harness, wx_uid)
        harness.client.responses.extend([
            ({"ret": 7001, "msg": "access token is illegal", "data": {}}, 200),
            OSError("synthetic refresh timeout"),
        ])
        results = await harness.service.claim_daily(
            team["team_id"], target_qq=REMINDER_WX
        )
        assert results[0]["status"] == "failed"
        assert harness.credentials.usable(wx_uid) is not None
        assert harness.credentials.get(wx_uid)["invalid"] is False
        assert wx_uid not in harness.store.get_team(team["team_id"]).get("pending_invalid_owners", [])

    asyncio.run(run())


def test_wechat_refresh_5xx_preserves_credential(harness):
    """微信续期返回 5xx 时，按网络错误处理，保留凭证不标失效。"""
    async def run():
        wx_uid = "wxSyntheticMember00000000012"
        team, wx_self_mates = await _setup_wx_refresh_team(harness, wx_uid)
        # Query path 5xx
        harness.client.responses.extend([
            ({"ret": 7001, "msg": "access token is illegal", "data": {}}, 200),
            ({"msg": "bad gateway"}, 502),
        ])
        results = await harness.service.claim_daily(
            team["team_id"], target_qq=REMINDER_WX
        )
        assert results[0]["status"] == "failed"
        assert harness.credentials.usable(wx_uid) is not None
        assert harness.credentials.get(wx_uid)["invalid"] is False
        assert wx_uid not in harness.store.get_team(team["team_id"]).get("pending_invalid_owners", [])

        # Write path 5xx
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(wx_uid, members=wx_self_mates),
            quota(rewards={"522114": {"giftQualified": 1, "remain": 1, "total": 1}}),
            ({"ret": 7001, "msg": "access token is illegal", "data": {}}, 200),
            ({"msg": "service unavailable"}, 503),
        ])
        results_write = await harness.service.claim_daily(
            team["team_id"], target_qq=REMINDER_WX
        )
        assert results_write[0]["status"] == "failed"
        assert harness.credentials.usable(wx_uid) is not None
        assert harness.credentials.get(wx_uid)["invalid"] is False
        assert wx_uid not in harness.store.get_team(team["team_id"]).get("pending_invalid_owners", [])

    asyncio.run(run())


def test_wechat_refresh_explicit_errcode_marks_invalid(harness):
    """微信续期返回明确的 errcode（如 refresh_token 过期/无效）时，标记凭证失效。"""
    async def run():
        wx_uid = "wxSyntheticMember00000000013"
        team, _ = await _setup_wx_refresh_team(harness, wx_uid)
        harness.client.responses.extend([
            ({"ret": 7001, "msg": "access token is illegal", "data": {}}, 200),
            ({"errcode": 42002, "errmsg": "refresh_token expired"}, 200),
        ])
        results = await harness.service.claim_daily(
            team["team_id"], target_qq=REMINDER_WX
        )
        assert results[0]["status"] == "invalid_credential"
        assert harness.credentials.usable(wx_uid) is None
        assert harness.credentials.get(wx_uid)["invalid"] is True
        assert wx_uid in harness.store.get_team(team["team_id"])["pending_invalid_owners"]

    asyncio.run(run())


def test_wechat_refresh_succeeds_but_retry_still_7001_marks_invalid(harness):
    """微信续期成功后重试请求仍然返回 7001 时，标记凭证失效且不再循环续期。"""
    async def run():
        wx_uid = "wxSyntheticMember00000000014"
        team, _ = await _setup_wx_refresh_team(harness, wx_uid)
        harness.client.responses.extend([
            ({"ret": 7001, "msg": "access token is illegal", "data": {}}, 200),
            ({
                "access_token": "SYNTHETIC_WX_STILL_7001_TOKEN",
                "refresh_token": "SYNTHETIC_WX_STILL_7001_REFRESH",
                "openid": wx_uid,
                "expires_in": 7200,
            }, 200),
            ({"ret": 7001, "msg": "still illegal after refresh", "data": {}}, 200),
        ])
        results = await harness.service.claim_daily(
            team["team_id"], target_qq=REMINDER_WX
        )
        assert results[0]["status"] == "invalid_credential"
        assert harness.credentials.usable(wx_uid) is None
        assert harness.credentials.get(wx_uid)["invalid"] is True
        assert wx_uid in harness.store.get_team(team["team_id"])["pending_invalid_owners"]
        refresh_gets = [
            url for url, _ in harness.client.calls if "sns/oauth2/refresh_token" in url
        ]
        assert len(refresh_gets) == 1

    asyncio.run(run())


def test_wechat_query_uses_known_renewal_without_sending_stale_token(harness):
    """同一授权已续期时直接使用新 token，不发送旧 token，也不重复请求续期。"""
    async def run():
        wx_uid = "wxSyntheticMember00000000015"
        team, wx_self_mates = await _setup_wx_refresh_team(harness, wx_uid)
        stale_record = harness.credentials.usable(wx_uid)
        # 模拟并发请求已先一步完成续期，更新了 credentials 中的 token 与 revision
        assert harness.credentials.update_tokens(
            wx_uid,
            expected_headers=stale_record["headers"],
            access_token="SYNTHETIC_CONCURRENT_NEW_TOKEN",
            refresh_token="SYNTHETIC_CONCURRENT_NEW_REFRESH",
        )
        fresh_record = harness.credentials.usable(wx_uid)
        assert fresh_record["revision"] != stale_record["revision"]

        harness.client.responses.append(info(wx_uid, members=wx_self_mates))
        business = await harness.service._query(stale_record, "team_info", team["team_id"])
        assert business["data"]["team_id"] == int(SERVER_ID)
        assert stale_record["headers"]["T-ACCESS-TOKEN"] == "SYNTHETIC_CONCURRENT_NEW_TOKEN"
        assert stale_record["revision"] == fresh_record["revision"]
        refresh_gets = [
            url for url, _ in harness.client.calls if "sns/oauth2/refresh_token" in url
        ]
        assert refresh_gets == []
        assert harness.client.calls[-1][1]["headers"]["T-ACCESS-TOKEN"] == "SYNTHETIC_CONCURRENT_NEW_TOKEN"

    asyncio.run(run())

@pytest.mark.parametrize("day,total,expected_rewards", [
    (7, 9, {}),
    (7, 50, {"10": "claimed", "50": "unconfirmed"}),
    (8, 50, {"gift": "claimed", "10": "claimed", "50": "unconfirmed"}),
])
def test_personal_automatic_tasks_use_own_points_and_date_gate(
    harness, day, total, expected_rewards
):
    from core.claims import AUTOMATIC_CLAIM_TASKS

    async def run():
        harness.save()
        harness.clock.value = datetime(2026, 11, day, 10, tzinfo=TZ)
        sleeps = SleepRecorder()
        progress = []
        holds = {str(flow): {"remain": 1, "giftQualified": 1}
                 for flow in range(522113, 522121)}
        harness.client.responses.extend([info(), quota(rewards=holds)])
        harness.client.responses.append(envelope({"ret": 0}))
        holds["522114"] = {"remain": 0}
        harness.client.responses.append(quota(rewards=dict(holds)))
        harness.client.responses.append(envelope({
            "ret": 40006, "msg": "抱歉，你当前尚未满足条件，无法领取奖励",
        }))
        if day >= 8:
            harness.client.responses.append(envelope({"ret": 0}))
            holds["522113"] = {"remain": 0}
            harness.client.responses.append(quota(rewards=dict(holds)))
        harness.client.responses.append(points(total=total))
        if total >= 50:
            harness.client.responses.extend([envelope({"ret": 0}), envelope({"ret": 0})])
            holds["522116"] = {"remain": 0}
            # The 50-point write said success but its receipt is still pending.
            harness.client.responses.append(quota(rewards=dict(holds)))
        cache = {}
        result = await harness.service.claim_one_owner(
            OWNER, tasks=AUTOMATIC_CLAIM_TASKS, points_cache=cache, sleep=sleeps,
            on_progress=lambda task, status: progress.append((task, status)),
        )
        assert result["status"] == "claimed"
        assert result["checkin"] == "done"
        assert result["owner_qq"] == OWNER
        assert result["rewards"] == expected_rewards
        assert result["at"] == f"2026-11-{day:02d}T10:00:00+08:00"
        assert [row["task"] for row in result["tasks"]] == list(AUTOMATIC_CLAIM_TASKS)
        assert [row["status"] for row in result["tasks"]] == [
            "claimed", "ineligible", "claimed" if day >= 8 else "ineligible",
            "unconfirmed" if total >= 50 else "ineligible",
        ]
        assert progress == [
            event for row in result["tasks"]
            for event in ((row["task"], None), (row["task"], row["status"]))
        ]
        expected = [522109, 521971, 522114, 521971, 522115]
        if day >= 8:
            expected += [522113, 521971]
        expected += [522121]
        if total >= 50:
            expected += [522116, 522117, 521971]
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == expected
        assert sleeps.waits == [1.0] * (1 + int(day >= 8) + (2 if total >= 50 else 0))
        assert cache == {SERVER_ID: total}
        assert not harness.client.responses
        assert "尚未满足条件" not in json.dumps(result, ensure_ascii=False)

    asyncio.run(run())


def test_personal_points_cache_is_per_real_team_and_scheduling_invocation(harness):
    async def run():
        harness.save()
        harness.save(CAPTAIN)
        harness.save(ALT_ACCOUNT, server_id="72002")
        cache = {}
        # A registered local team's points are unrelated to the owner's own team.
        harness.manual()
        for owner, server, total, read_points in [
            (OWNER, SERVER_ID, 3, True),
            (CAPTAIN, SERVER_ID, 3, False),
            (ALT_ACCOUNT, "72002", 10, True),
        ]:
            harness.client.responses.extend([
                info(owner, server_id=server),
                quota(rewards={"522116": {"remain": 0}}),
            ])
            if read_points:
                harness.client.responses.append(points(total=total))
            result = await harness.service.claim_one_owner(
                owner, tasks=["team_point_tiers"], points_cache=cache,
            )
            assert result["rewards"] == ({"10": "already"} if total == 10 else {})
        reads = [request for _, request in harness.client.calls
                 if request["json"]["flow_id"] == 522121]
        assert len(reads) == 2
        assert reads[0]["headers"]["T-OPENID"] == OPENID + OWNER
        assert reads[1]["headers"]["T-OPENID"] == OPENID + ALT_ACCOUNT
        assert cache == {SERVER_ID: 3, "72002": 10}
        # A new invocation must refresh even for the same server team.
        harness.client.responses.extend([
            info(), quota(rewards={"522116": {"remain": 0}}), points(total=10),
        ])
        result = await harness.service.claim_one_owner(
            OWNER, tasks=["team_point_tiers"], points_cache={},
        )
        assert result["rewards"] == {"10": "already"}
        assert not harness.client.responses

    asyncio.run(run())


@pytest.mark.parametrize("task,flows", [
    ("paid_checkin", [522115]),
    ("daily_login_reward", [521975]),
    ("daily_task", [521989]),
    ("login_streak_reward", [521976, 521979, 521980]),
    ("daily_spend_reward", [521973]),
    ("spend_streak_reward", [521990, 521991, 521974, 521981, 521982, 521983]),
])
def test_personal_manual_tasks_use_panel_classification(harness, task, flows):
    async def run():
        harness.save()
        holds = {str(flow): {"remain": 1} for flow in flows}
        if task == "daily_task":
            holds["521972"] = {"remain": 0}
        harness.client.responses.extend([
            info(), quota(rewards=holds),
            *[envelope({"ret": 40006, "msg": "很抱歉，活动仅限超核玩家参与。"})
              for _ in flows],
        ])
        result = await harness.service.claim_one_owner(
            OWNER, tasks=[task], sleep=SleepRecorder(),
        )
        assert result["tasks"][0]["status"] == "not_supercore"
        assert result["status"] == "not_supercore"
        assert result["rewards"] == {}
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109, 521971, *flows,
        ]
        assert "活动仅限" not in json.dumps(result, ensure_ascii=False)
        assert not harness.client.responses

    asyncio.run(run())


def test_personal_manual_share_executes_precondition_then_confirms(harness):
    async def run():
        harness.save()
        harness.client.responses.extend([
            info(), _share_quota(1, 0),
            envelope({"ret": 0}), envelope({"ret": 0}), _share_quota(0, 0),
        ])
        sleeps = SleepRecorder()
        result = await harness.service.claim_one_owner(
            OWNER, tasks=["daily_task"], sleep=sleeps,
        )
        assert result["tasks"][0]["status"] == "claimed"
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109, 521971, 521989, 521972, 521971,
        ]
        assert sleeps.waits == [1.0]
        assert not harness.client.responses

    asyncio.run(run())


def test_personal_reward_quota_skips_unknown_spent_and_disqualified(harness):
    async def run():
        harness.save()
        harness.client.responses.extend([
            info(), quota(rewards={
                "522116": {"remain": 0},
                "522117": {"remain": 1, "giftQualified": 0},
                "522118": {},
                "522119": {"remain": "bad"},
                "522120": {"remain": 1},
            }), points(total=300),
            envelope({"ret": 40006, "msg": "抱歉，你当前尚未满足条件，无法领取奖励"}),
        ])
        result = await harness.service.claim_one_owner(OWNER, tasks=["team_point_tiers"])
        assert result["rewards"] == {
            "10": "already", "50": "ineligible", "100": "failed",
            "200": "failed", "300": "ineligible",
        }
        assert result["tasks"][0]["status"] == "ineligible"
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109, 521971, 522121, 522120,
        ]

    asyncio.run(run())


def test_personal_owner_lock_covers_daily_and_later_tasks(harness):
    async def run():
        harness.save()
        harness.client.responses.extend([
            info(), quota(rewards={"522115": {"remain": 1}}),
            envelope({"ret": 0}), quota(rewards={
                "522114": {"remain": 0}, "522115": {"remain": 1},
            }),
            envelope({"ret": 40006, "msg": "抱歉，你当前尚未满足条件，无法领取奖励"}),
            info(), quota(rewards={"522114": {"remain": 0}}),
        ])
        first, second = await asyncio.gather(
            harness.service.claim_one_owner(
                OWNER, tasks=["daily_checkin", "paid_checkin"], sleep=SleepRecorder(),
            ),
            harness.service.claim_one_owner(OWNER),
        )
        assert first["status"] == "claimed"
        assert second["status"] == "already"
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109, 521971, 522114, 521971, 522115, 522109, 521971,
        ]
        assert not harness.client.responses

    asyncio.run(run())


def test_personal_invalid_credential_stops_remaining_tasks(harness):
    async def run():
        harness.save()
        harness.client.responses.extend([
            info(), quota(rewards={"522115": {"remain": 1}}),
            {"ret": 7001, "data": {}},
        ])
        result = await harness.service.claim_one_owner(
            OWNER, tasks=["paid_checkin", "daily_checkin"],
        )
        assert result["status"] == "invalid_credential"
        assert result["checkin"] == "unknown"
        assert [row["status"] for row in result["tasks"]] == [
            "invalid_credential", "invalid_credential",
        ]
        assert harness.credentials.usable(OWNER) is None
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109, 521971, 522115,
        ]

    asyncio.run(run())


def test_personal_claim_accepts_wechat_28_digit_owner_and_initiator(harness):
    async def run():
        wx_owner = "wxSyntheticOpenid00000000001"
        harness.credentials.save(
            wx_owner, {**HEADERS, "T-ACCOUNT-TYPE": "wx", "T-OPENID": wx_owner, "T-APPID": "wxfa0c35392d06b82f"},
            verified=True, consent_at=CONSENT_AT, team_id=SERVER_ID, role=ROLE,
            initiator_qq=REMINDER_WX,
        )
        members = mates()
        for member in members:
            member["self"] = 0
        members[3].update(uid=wx_owner, self=1)
        for target in (wx_owner, REMINDER_WX):
            harness.client.responses.extend([
                info(wx_owner, members=members),
                quota(rewards={"522114": {"remain": 0}}),
            ])
            result = await harness.service.claim_one_owner(target)
            assert result["owner_qq"] == wx_owner
            assert result["status"] == "already"
            assert result["tasks"][0]["owner_qq"] == wx_owner
        assert not harness.client.responses

    asyncio.run(run())


@pytest.mark.parametrize("message,remain_after,status", [
    ("请登录游戏后再来", None, "not_logged_in"),
    ("未知的服务端提示文案", 1, "unconfirmed"),
    ("未知的服务端提示文案", 0, "already"),
])
def test_personal_daily_40006_keeps_selected_paid_task_running(
    harness, message, remain_after, status
):
    async def run():
        harness.save()
        holds = {"522114": {"remain": 1}, "522115": {"remain": 1}}
        harness.client.responses.extend([
            info(), quota(rewards=holds), envelope({"ret": 40006, "msg": message}),
        ])
        if remain_after is not None:
            holds["522114"] = {"remain": remain_after}
            harness.client.responses.append(quota(rewards=holds))
        harness.client.responses.append(envelope({
            "ret": 40006, "msg": "抱歉，你当前尚未满足条件，无法领取奖励",
        }))
        result = await harness.service.claim_one_owner(
            OWNER, tasks=["daily_checkin", "paid_checkin"], sleep=SleepRecorder(),
        )
        assert result["status"] == status
        assert result["checkin"] == ("done" if remain_after == 0 else "pending")
        assert [row["status"] for row in result["tasks"]] == [status, "ineligible"]
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109, 521971, 522114, *([521971] if remain_after is not None else []), 522115,
        ]
        assert message not in json.dumps(result, ensure_ascii=False)

    asyncio.run(run())


def test_personal_gift_gate_uses_activity_timezone(harness):
    async def run():
        harness.save()
        harness.clock.value = datetime.fromisoformat("2026-11-07T16:00:00+00:00")
        harness.client.responses.extend([
            info(), quota(), envelope({"ret": 0}), quota(remain=0),
        ])
        result = await harness.service.claim_one_owner(OWNER, tasks=["team_gift"])
        assert result["rewards"] == {"gift": "claimed"}
        assert result["at"] == "2026-11-08T00:00:00+08:00"
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109, 521971, 522113, 521971,
        ]

    asyncio.run(run())


def test_personal_points_failure_does_not_guess_from_local_team(harness):
    async def run():
        harness.save()
        harness.manual()
        harness.client.responses.extend([info(), quota(), points(total="invalid")])
        cache = {}
        result = await harness.service.claim_one_owner(
            OWNER, tasks=["team_point_tiers"], points_cache=cache,
        )
        assert result["tasks"][0]["status"] == "failed"
        assert result["rewards"] == {}
        assert cache == {}
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109, 521971, 522121,
        ]

    asyncio.run(run())


def test_personal_and_team_panel_share_owner_lock(harness):
    async def run():
        team = await harness.create()
        harness.client.calls.clear()
        harness.client.responses.extend([
            info(), quota(), envelope({"ret": 0}),
            quota(rewards={"522114": {"remain": 0}}),
            info(), quota(rewards={"522114": {"remain": 0}}),
        ])
        personal, panel = await asyncio.gather(
            harness.service.claim_one_owner(OWNER),
            harness.service.run_panel_tasks(
                team["team_id"], target_qq=OWNER, tasks=["daily_checkin"],
            ),
        )
        assert personal["status"] == "claimed"
        assert panel[0]["status"] == "already"
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109, 521971, 522114, 521971, 522109, 521971,
        ]
        assert not harness.client.responses

    asyncio.run(run())


def test_personal_interrupted_tiers_do_not_report_unconfirmed_writes_as_claimed(harness):
    async def run():
        harness.save()
        harness.client.responses.extend([
            info(), quota(rewards={
                "522116": {"remain": 1}, "522117": {"remain": 1},
            }), points(total=50), envelope({"ret": 0}), OSError("synthetic offline"),
        ])
        result = await harness.service.claim_one_owner(
            OWNER, tasks=["team_point_tiers"], sleep=SleepRecorder(),
        )
        assert result["tasks"][0]["status"] == "failed"
        assert result["rewards"] == {"10": "unconfirmed", "50": "failed"}
        assert not harness.client.responses

    asyncio.run(run())


def test_personal_malformed_quota_reports_fixed_failure_without_writes(harness):
    async def run():
        harness.save()
        harness.client.responses.extend([info(), envelope({"ret": 0, "holdList": []})])
        result = await harness.service.claim_one_owner(
            OWNER, tasks=["daily_checkin", "paid_checkin"],
        )
        assert result["status"] == "failed"
        assert result["checkin"] == "unknown"
        assert [row["status"] for row in result["tasks"]] == ["failed", "failed"]
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109, 521971,
        ]

    asyncio.run(run())


@pytest.mark.parametrize("remain_after,expected", [(0, "already"), (1, "unconfirmed")])
@pytest.mark.parametrize("task,flow", [
    ("paid_checkin", 522115), ("team_gift", 522113), ("team_point_tiers", 522116),
])
def test_personal_reward_40006_already_requires_receipt(harness, remain_after, expected, task, flow):
    async def run():
        harness.save()
        harness.clock.value = datetime(2026, 11, 8, 10, tzinfo=TZ)
        harness.client.responses.extend([info(), quota(rewards={str(flow): {"remain": 1}})])
        if task == "team_point_tiers":
            harness.client.responses.append(points(total=10))
        harness.client.responses.extend([
            envelope({"ret": 40006, "msg": "领取次数已用完"}),
            quota(rewards={str(flow): {"remain": remain_after}}),
        ])
        result = await harness.service.claim_one_owner(OWNER, tasks=[task])
        assert result["status"] == expected
        assert result["tasks"][0]["status"] == expected
        if task != "paid_checkin":
            assert result["rewards"] == {"gift" if task == "team_gift" else "10": expected}
        assert [request["json"]["flow_id"] for _, request in harness.client.calls] == [
            522109, 521971, *([522121] if task == "team_point_tiers" else []), flow, 521971,
        ]
        assert not harness.client.responses

    asyncio.run(run())


def test_personal_write_invalidation_does_not_mark_credential_used(harness):
    async def run():
        harness.save()
        before = harness.credentials.get(OWNER)["last_used_at"]
        harness.client.responses.extend([info(), quota(), {"ret": 7001, "data": {}}])
        result = await harness.service.claim_one_owner(OWNER)
        assert result["status"] == "invalid_credential"
        assert harness.credentials.get(OWNER)["last_used_at"] == before

    asyncio.run(run())
