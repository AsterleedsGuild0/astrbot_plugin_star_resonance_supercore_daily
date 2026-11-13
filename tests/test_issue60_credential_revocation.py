"""#60: revocation and reauthorization stop old in-flight claim batches."""

import asyncio
import importlib
from types import SimpleNamespace

import pytest

from conftest import TEST_FLOW_MAP
from test_credential_delete import begin, event, reply
from test_server_team_flow import OWNER, create, setup

READ_FLOWS = {TEST_FLOW_MAP[key] for key in ("team_info", "team_points", "quota")}


@pytest.fixture
def env(tmp_path, monkeypatch):
    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day=20)
    plugin._panel_login.store = plugin.store
    return SimpleNamespace(module=module, plugin=plugin, context=context, http=http, now=now)


def resave_same_credentials(credentials, owner=OWNER):
    record = credentials.get(owner)
    fields = (
        "verified", "consent_at", "team_id", "team_name", "initiator_qq", "role",
        "nickname", "avatar", "origin_platform_id", "origin_group_id", "refresh_token",
        "pending_identity", "role_app_id_verified",
    )
    credentials.save(owner, dict(record["headers"]), **{
        key: record[key] for key in fields if key in record
    })


class ResponseGate:
    def __init__(self, http, kind="quota", invalid_response=False):
        self.http = http
        self.kind = kind
        self.invalid_response = invalid_response
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.used = False

    def post(self, url, **kwargs):
        response = self.http.post(url, **kwargs)
        kind = "role" if url.endswith("/GetRecentRoleList") else (
            "quota" if kwargs["json"]["flow_id"] == TEST_FLOW_MAP["quota"] else "other"
        )
        if kind != self.kind or self.used:
            return response
        self.used = True
        gate = self

        class PausedResponse:
            status = response.status

            async def __aenter__(self):
                await response.__aenter__()
                return self

            async def __aexit__(self, *args):
                return await response.__aexit__(*args)

            async def json(self, **kwargs):
                payload = await response.json(**kwargs)
                gate.entered.set()
                await gate.release.wait()
                return {"ret": 7001, "data": {}} if gate.invalid_response else payload

        return PausedResponse()


async def run_claim(env, team, kind, *, sleep=None):
    service = env.plugin.activity
    if kind == "daily":
        return await service.claim_daily(team["team_id"], target_qq=OWNER)
    if kind == "panel":
        return await service.run_panel_tasks(
            team["team_id"], target_qq=OWNER,
            tasks=["daily_checkin", "daily_login_reward"], sleep=sleep,
        )
    if kind == "team_rewards":
        return await service.claim_team_rewards(team["team_id"], sleep=sleep)
    if kind == "legacy":
        return await service.run_reward_flows(team["team_id"], [TEST_FLOW_MAP["daily_login_reward"], TEST_FLOW_MAP["daily_spend_reward"]])
    if kind == "supercore":
        return await service.claim_one_owner(OWNER, tasks=["login_streak_reward"], sleep=sleep)
    return await service.claim_one_owner(
        OWNER, tasks=["daily_checkin", "daily_login_reward"], sleep=sleep,
        fallback=kind == "fallback", team_id=team["team_id"] if kind == "fallback" else None,
    )


def statuses(result):
    rows = result["tasks"] if isinstance(result, dict) else result
    return [row["status"] for row in rows]


async def delete_credentials(env, mode):
    if mode == "command":
        confirm, _ = await begin(env.plugin, event())
        result = await reply(env.plugin, event(), confirm)
        assert "已删除" in result
    else:
        env.module.request.body = {"owner_qq": OWNER}
        result = await env.plugin.panel_delete_credential()
        assert result == ("json", {"deleted": True})


@pytest.mark.parametrize("kind", ["daily", "personal", "panel", "supercore", "fallback", "team_rewards", "legacy"])
@pytest.mark.parametrize("mode", ["command", "dashboard"])
def test_deletion_during_preparation_stops_all_later_claim_requests(env, kind, mode):
    async def scenario():
        team = await create(env.plugin)
        env.http.calls.clear()
        gate = ResponseGate(env.http, "role" if kind == "legacy" else "quota")
        env.plugin.activity.client = gate
        task = asyncio.create_task(run_claim(env, team, kind))
        try:
            await asyncio.wait_for(gate.entered.wait(), 2)
            await delete_credentials(env, mode)
            assert env.plugin.credentials.get(OWNER) is None
            gate.release.set()
            result = await asyncio.wait_for(task, 2)
            assert "no_credential" in statuses(result)
            assert all(flow in READ_FLOWS for flow, _ in env.http.calls)
            assert env.plugin.credentials.get(OWNER) is None
        finally:
            gate.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("kind,point", [
    (kind, point)
    for kind in ("daily", "personal", "panel", "supercore", "team_rewards", "legacy")
    for point in ("role", "quota")
    if kind != "legacy" or point == "role"
])
def test_same_token_relogin_cannot_be_adopted_by_old_preparation(env, kind, point):
    async def scenario():
        team = await create(env.plugin)
        old_authorization = env.plugin.credentials.authorization_id(OWNER)
        env.http.calls.clear()
        gate = ResponseGate(env.http, point)
        env.plugin.activity.client = gate
        task = asyncio.create_task(run_claim(env, team, kind))
        try:
            await asyncio.wait_for(gate.entered.wait(), 2)
            resave_same_credentials(env.plugin.credentials)
            replacement = env.plugin.credentials.get(OWNER)
            assert replacement["authorization_id"] != old_authorization
            gate.release.set()
            result = await asyncio.wait_for(task, 2)
            assert "no_credential" in statuses(result)
            assert all(flow in READ_FLOWS for flow, _ in env.http.calls)
            assert env.plugin.credentials.get(OWNER) == replacement
            assert env.plugin.credentials.usable(OWNER) is not None
        finally:
            gate.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["daily", "personal", "panel", "supercore"])
def test_waiting_owner_lock_does_not_switch_to_reauthorized_credentials(env, kind):
    async def scenario():
        team = await create(env.plugin)
        env.http.calls.clear()
        async with env.plugin.activity._lock(f"owner:{OWNER}"):
            task = asyncio.create_task(run_claim(env, team, kind))
            await asyncio.sleep(0)
            resave_same_credentials(env.plugin.credentials)
            replacement = env.plugin.credentials.get(OWNER)
        try:
            result = await asyncio.wait_for(task, 2)
            assert "no_credential" in statuses(result)
            assert env.http.calls == []
            assert env.plugin.credentials.get(OWNER) == replacement
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("kind,first_flow", [
    ("personal", "daily_checkin"), ("panel", "daily_checkin"),
    ("fallback", "daily_checkin"), ("team_rewards", "team_gift"),
    ("supercore", "login_streak_7"),
])
def test_deletion_between_writes_preserves_sent_request_but_stops_next_one(env, kind, first_flow):
    async def scenario():
        team = await create(env.plugin)
        env.http.calls.clear()
        entered, release = asyncio.Event(), asyncio.Event()

        async def gated_sleep(_):
            entered.set()
            await release.wait()

        task = asyncio.create_task(run_claim(env, team, kind, sleep=gated_sleep))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await delete_credentials(env, "dashboard")
            release.set()
            result = await asyncio.wait_for(task, 2)
            written = [flow for flow, _ in env.http.calls if flow not in READ_FLOWS]
            assert written == [TEST_FLOW_MAP[first_flow]]
            assert "no_credential" in statuses(result)
            assert env.plugin.credentials.get(OWNER) is None
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_old_invalid_response_does_not_disable_same_token_relogin(env):
    async def scenario():
        team = await create(env.plugin)
        env.http.calls.clear()
        gate = ResponseGate(env.http, invalid_response=True)
        env.plugin.activity.client = gate
        task = asyncio.create_task(run_claim(env, team, "personal"))
        try:
            await asyncio.wait_for(gate.entered.wait(), 2)
            resave_same_credentials(env.plugin.credentials)
            replacement = env.plugin.credentials.get(OWNER)
            gate.release.set()
            result = await asyncio.wait_for(task, 2)
            assert "no_credential" in statuses(result)
            assert env.plugin.credentials.get(OWNER) == replacement
            assert env.plugin.credentials.usable(OWNER) is not None
            assert not env.plugin.store.get_team(team["team_id"]).get("pending_invalid_owners")
        finally:
            gate.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("mutation", ["invalid", "used", "tokens", "identity"])
def test_old_authorization_cannot_mutate_relogin_even_when_headers_match(env, mutation):
    async def scenario():
        await create(env.plugin)
        old = env.plugin.credentials.usable(OWNER)
        resave_same_credentials(env.plugin.credentials)
        replacement = env.plugin.credentials.get(OWNER)
        kwargs = {"expected_headers": old["headers"], "expected_authorization_id": old["authorization_id"]}
        if mutation == "invalid":
            assert env.plugin.credentials.mark_invalid(OWNER, **kwargs) is False
        elif mutation == "used":
            env.plugin.credentials.mark_used(OWNER, **kwargs)
        elif mutation == "tokens":
            assert env.plugin.credentials.update_tokens(OWNER, access_token="issue60OldRenewal", **kwargs) is False
        else:
            assert env.plugin.credentials.update_identity(
                OWNER, team_id=old["team_id"], team_name="旧任务不能覆盖", role=old["role"],
                nickname=old["nickname"], avatar=old["avatar"], **kwargs,
            ) is False
        assert env.plugin.credentials.get(OWNER) == replacement
        assert not env.plugin.credentials.is_current(old)
        assert env.plugin.credentials.is_current(env.plugin.credentials.usable(OWNER))

    asyncio.run(scenario())


def test_automatic_token_and_identity_updates_keep_authorization_identity(env):
    async def scenario():
        await create(env.plugin)
        record = env.plugin.credentials.usable(OWNER)
        authorization = record["authorization_id"]
        assert env.plugin.credentials.update_identity(
            OWNER, expected_headers=record["headers"], expected_authorization_id=authorization,
            team_id=record["team_id"], team_name=record["team_name"], role=record["role"],
            nickname="更新缓存昵称", avatar=record["avatar"],
        )
        assert env.plugin.credentials.authorization_id(OWNER) == authorization
        assert env.plugin.credentials.is_current(record)
        assert env.plugin.credentials.update_tokens(
            OWNER, expected_headers=record["headers"], expected_authorization_id=authorization,
            access_token="issue60AutomaticRenewal",
        )
        assert env.plugin.credentials.authorization_id(OWNER) == authorization
        assert env.plugin.credentials.authorization_matches(record)
        assert not env.plugin.credentials.is_current(record)
        assert "authorization_id" not in env.plugin.credentials.rows()[0]

    asyncio.run(scenario())


def test_inflight_stale_response_reuses_same_authorization_renewal(env):
    async def scenario():
        team = await create(env.plugin)
        original = env.plugin.credentials.get(OWNER)
        env.plugin.credentials.save(
            OWNER, {**original["headers"], "T-ACCOUNT-TYPE": "wx", "T-APPID": "wxfa0c35392d06b82f"},
            verified=True, consent_at=original["consent_at"], team_id=original["team_id"],
            team_name=original["team_name"], role=original["role"], refresh_token="issue60RefreshToken",
        )
        old = env.plugin.credentials.usable(OWNER)
        env.http.calls.clear()
        gate = ResponseGate(env.http, invalid_response=True)
        env.plugin.activity.client = gate
        task = asyncio.create_task(env.plugin.activity._query(old, "quota", team["team_id"]))
        try:
            await asyncio.wait_for(gate.entered.wait(), 2)
            assert env.plugin.credentials.update_tokens(
                OWNER, expected_headers=old["headers"], expected_authorization_id=old["authorization_id"],
                access_token="issue60SameAuthorizationRenewal", refresh_token="issue60NewRefreshToken",
            )
            gate.release.set()
            quota = await asyncio.wait_for(task, 2)
            assert quota["holdList"][str(TEST_FLOW_MAP["daily_checkin"])]["remain"] == 1
            assert env.http.calls == [(TEST_FLOW_MAP["quota"], OWNER), (TEST_FLOW_MAP["quota"], OWNER)]
            assert old["headers"]["T-ACCESS-TOKEN"] == "issue60SameAuthorizationRenewal"
            assert env.plugin.credentials.is_current(old)
        finally:
            gate.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_late_wechat_renewal_cannot_overwrite_relogin(env, monkeypatch):
    async def scenario():
        await create(env.plugin)
        original = env.plugin.credentials.get(OWNER)
        env.plugin.credentials.save(
            OWNER, {**original["headers"], "T-ACCOUNT-TYPE": "wx", "T-APPID": "wxfa0c35392d06b82f"},
            verified=True, consent_at=original["consent_at"], team_id=original["team_id"],
            team_name=original["team_name"], role=original["role"], refresh_token="issue60RefreshToken",
        )
        old = env.plugin.credentials.usable(OWNER)
        entered, release = asyncio.Event(), asyncio.Event()

        async def renew(*args, **kwargs):
            entered.set()
            await release.wait()
            return "issue60LateAccess", "issue60LateRefresh"

        activity_module = importlib.import_module(type(env.plugin.activity).__module__)
        monkeypatch.setattr(activity_module, "refresh_wechat_token", renew)
        task = asyncio.create_task(env.plugin.activity._try_refresh_credential(old))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            resave_same_credentials(env.plugin.credentials)
            replacement = env.plugin.credentials.get(OWNER)
            release.set()
            with pytest.raises(env.module.ActivityError) as error:
                await asyncio.wait_for(task, 2)
            assert error.value.code == "no_credential"
            assert env.plugin.credentials.get(OWNER) == replacement
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_shutdown_revokes_old_instance_without_deleting_saved_credentials(env):
    async def scenario():
        await create(env.plugin)
        old = env.plugin.credentials.usable(OWNER)
        saved = env.plugin.credentials.data_path.read_bytes()
        env.http.calls.clear()
        await env.plugin.terminate()
        with pytest.raises(env.module.ActivityError) as error:
            await env.plugin.activity._write_outcome(old, TEST_FLOW_MAP["daily_checkin"])
        assert error.value.code == "no_credential"
        assert env.http.calls == []
        assert env.plugin.credentials.data_path.read_bytes() == saved
        credential_module = importlib.import_module(type(env.plugin.credentials).__module__)
        reopened = credential_module.CredentialStore(env.plugin.credentials.data_path.parent)
        assert reopened.usable(OWNER) is not None
        with pytest.raises(credential_module.CredentialError):
            env.plugin.credentials.save(
                OWNER, old["headers"], verified=True, consent_at=old["consent_at"], role=old["role"],
            )
        assert env.plugin.credentials.data_path.read_bytes() == saved

    asyncio.run(scenario())
