"""Recent-role reads must pin identity, not trust the team's gameGopenid."""

import asyncio
import copy

import pytest

from core.credentials import CredentialError, resolve_claim_role
from test_credentials import HEADERS, ROLE, Client, scope


def test_resolve_claim_role_uses_canonical_app_id_without_mutating_team_role():
    candidate = {**ROLE, "game_app_id": "1488"}
    before = copy.deepcopy(candidate)
    client = Client({"ret": 0, "roles": [ROLE]})
    result = asyncio.run(resolve_claim_role(HEADERS, candidate, client=client, scope=scope()))
    assert result == ROLE
    assert candidate == before
    url, request = client.calls[0]
    assert url == "https://bgw.xinyue.qq.com/amp2.RoleSrv/GetRecentRoleList"
    assert request["json"] == {"game_code": "bpm", "device": "both", "num": 5, "scene": "ceiba"}
    assert request["allow_redirects"] is False
    assert request["headers"]["T-ACCESS-TOKEN"] == HEADERS["T-ACCESS-TOKEN"]


@pytest.mark.parametrize("changes", [
    {"role_id": "another-role"}, {"game_open_id": "another-account"},
    {"partition_id": 2002}, {"area_id": 2002}, {"plat_id": 0}, {"device": "ios"},
])
def test_resolve_claim_role_never_switches_identity(changes):
    client = Client({"ret": 0, "roles": [{**ROLE, **changes}]})
    with pytest.raises(CredentialError) as error:
        asyncio.run(resolve_claim_role(HEADERS, ROLE, client=client, scope=scope()))
    assert error.value.reason == "missing_role"


@pytest.mark.parametrize("payload", [
    {"ret": 0, "roles": []}, {"ret": 0, "roles": [ROLE, ROLE]},
    {"ret": 0, "roles": {}}, {"ret": 50003, "roles": [ROLE]},
    {"ret": 0, "roles": [{**ROLE, "game_app_id": ""}]},
    {"ret": 0, "roles": [{**{k: v for k, v in ROLE.items() if k != "game_app_id"},
                            "gameGopenid": "1488"}]}, None,
])
def test_resolve_claim_role_rejects_missing_ambiguous_and_failed_reads(payload):
    with pytest.raises(CredentialError):
        asyncio.run(resolve_claim_role(HEADERS, ROLE, client=Client(payload), scope=scope()))


def test_resolve_claim_role_reports_expired_credentials():
    with pytest.raises(CredentialError) as error:
        asyncio.run(resolve_claim_role(HEADERS, ROLE, client=Client({"ret": 7001}), scope=scope()))
    assert error.value.reason == "invalid_credential"


def test_resolve_claim_role_reports_http_failure_without_remote_text():
    with pytest.raises(CredentialError) as error:
        asyncio.run(resolve_claim_role(HEADERS, ROLE, client=Client({}, status=503), scope=scope()))
    assert error.value.category == "network"
