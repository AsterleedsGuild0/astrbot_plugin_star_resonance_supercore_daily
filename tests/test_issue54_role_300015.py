"""Issue #54: RoleSrv 300015 有条件回退、recent_role_unavailable 独立分类与同轮超核失败合并通知。"""

from __future__ import annotations

import asyncio
import copy
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from conftest import TEST_FLOW_MAP
from core.credentials import CredentialError, CredentialStore, resolve_claim_role
from test_credentials import HEADERS as RAW_HEADERS, ROLE as RAW_ROLE, Client as DirectClient, scope as direct_scope
from test_issue30_supercore import freeze_clock, full_quota
from test_plugin_smoke import consume, panel_call
from test_silent_mode import (
    GROUP,
    HEADERS,
    MEMBER_IN_GROUP,
    PERSONAL_OWNER,
    ROLE,
    _Response,
    envelope,
    group_event,
    quota,
    setup,
    team_points_payload,
)

CANONICAL_APP_ID = "wx5f5e2ad064dcdefc"
TEAM_GOPENID = "1488"
WX_UID = "oActH5Uid0000000000000000054"


def team_info_with_role(
    owner: str = PERSONAL_OWNER,
    *,
    team_id: int = 71054,
    game_gopenid: str = TEAM_GOPENID,
    role_overrides: dict | None = None,
    self_flags: tuple[int, ...] = (1,),
) -> dict:
    merged_role = {**ROLE, **(role_overrides or {})}
    mates = []
    for index, self_flag in enumerate(self_flags, start=1):
        mates.append(
            {
                "Member_id": 500 + index,
                "uid": owner if index == 1 else f"{owner}{index}",
                "name": "虚构超核队员",
                "leader": 1 if index == 1 else 0,
                "self": self_flag,
                "created_at": "2026-11-01T23:00:00+08:00",
                "avatar": "https://example.invalid/avatar.jpg",
                "roleName": merged_role["role_name"],
                "roleId": merged_role["role_id"],
                "partitionName": merged_role["partition_name"],
                "partitionId": merged_role["partition_id"],
                "areaId": merged_role["area_id"],
                "platId": merged_role["plat_id"],
                "device": merged_role["device"],
                "gameOpenid": merged_role["game_open_id"],
                "gameGopenid": game_gopenid,
            }
        )
    return envelope(
        {
            "ret": 0,
            "status": 0,
            "data": {
                "exist": 1,
                "team_id": team_id,
                "team_name": "虚构服务器小队",
                "team_mates": mates,
            },
        }
    )


class RoleAwareFakeClient:
    """捕获每次活动请求携带的 role，并支持逐次控制 GetRecentRoleList 响应。"""

    def __init__(self) -> None:
        self.role_responses: list = []
        self.responses: list = []
        self.calls: list[int] = []
        self.request_bodies: list[dict] = []
        self.role_calls = 0

    def post(self, url: str, **kwargs):
        if url.endswith("/GetRecentRoleList"):
            self.role_calls += 1
            if self.role_responses:
                item = self.role_responses.pop(0)
                if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], int):
                    resp = _Response(item[1])
                    resp.status = item[0]
                    return resp
                return _Response(item)
            return _Response({"ret": 0, "roles": [{**ROLE, "game_app_id": CANONICAL_APP_ID}]})
        body = copy.deepcopy(kwargs["json"])
        self.calls.append(body["flow_id"])
        self.request_bodies.append(body)
        if not self.responses:
            raise AssertionError(f"unexpected synthetic request: {body}")
        return _Response(self.responses.pop(0))


def attach_client(plugin) -> RoleAwareFakeClient:
    client = RoleAwareFakeClient()
    plugin.client = client
    plugin.activity.client = client
    async def fast_sleep(_):
        return None
    plugin.activity._sleep = fast_sleep
    return client


def plain_text(sent_item) -> str:
    return "".join(getattr(seg, "text", "") for seg in sent_item[1].chain)


def at_targets(sent_item) -> list[str]:
    return [str(seg.qq) for seg in sent_item[1].chain if getattr(seg, "qq", None)]


def test_resolve_claim_role_300015_requires_verified_matching_fallback():
    live = {**RAW_ROLE, "game_app_id": TEAM_GOPENID}
    verified = {**RAW_ROLE, "game_app_id": CANONICAL_APP_ID}
    payload_300015 = {"ret": 300015, "msg": "get bind role list or recent role list failed"}

    resolved = asyncio.run(
        resolve_claim_role(
            RAW_HEADERS,
            live,
            client=DirectClient(payload_300015),
            scope=direct_scope(),
            fallback_role=verified,
        )
    )
    assert resolved == {**live, "game_app_id": CANONICAL_APP_ID}

    # 无 fallback_role 或无 live 角色时均归类为 recent_role_unavailable
    for candidate_role, fb in ((live, None), (None, verified)):
        with pytest.raises(CredentialError) as err:
            asyncio.run(
                resolve_claim_role(
                    RAW_HEADERS,
                    candidate_role,
                    client=DirectClient(payload_300015),
                    scope=direct_scope(),
                    fallback_role=fb,
                )
            )
        assert err.value.reason == "recent_role_unavailable"

    # 六项身份字段要求类型和值完全一致（如 partition_id 类型不同在校验层直接拒绝）
    for diff in (
        {"role_id": "other-role"},
        {"game_open_id": "other-openid"},
        {"partition_id": 2002},
        {"area_id": 2002},
        {"plat_id": 0},
        {"device": "ios"},
    ):
        with pytest.raises(CredentialError) as err:
            asyncio.run(
                resolve_claim_role(
                    RAW_HEADERS,
                    {**live, **diff},
                    client=DirectClient(payload_300015),
                    scope=direct_scope(),
                    fallback_role=verified,
                )
            )
        assert err.value.reason == "recent_role_unavailable"


def test_300015_fallback_preserves_verified_app_id_across_snapshot_and_handles_login_gate(
    tmp_path, monkeypatch
):
    """满足全部回退条件时：即使期间经过 522109 快照同步，300015 仍使用已核对规范 game_app_id 继续领取；
    登录礼返回 40006 登录游戏记为 not_logged_in 不发失败 @，分享礼不要求登录游戏照常领取。
    """
    module, plugin, context = setup(tmp_path)
    client = attach_client(plugin)
    bot = context.get_platform_inst("aiocqhttp").bot
    bot.members.append({"user_id": int(PERSONAL_OWNER), "nickname": "队员乙", "card": "队员乙"})

    day_dt = datetime(2026, 11, 11, 9, 50, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, day_dt)

    # 初始保存仅来自 522109（gameGopenid=1488，尚未经 GetRecentRoleList 核对）
    plugin.credentials.save(
        PERSONAL_OWNER,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + PERSONAL_OWNER},
        verified=True,
        consent_at="2026-11-02T08:00:00+08:00",
        team_id=71054,
        team_name="虚构服务器小队",
        role={**ROLE, "game_app_id": TEAM_GOPENID},
        nickname="虚构超核队员",
        avatar="https://example.invalid/avatar.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
    )
    assert plugin.credentials.get(PERSONAL_OWNER)["role_app_id_verified"] is False
    plugin.store.record_supercore_identity("aiocqhttp", PERSONAL_OWNER, "supercore", flow_id=521976)

    # 1) 首次建队/早间签到：GetRecentRoleList 正常返回 0，核对并写入规范 game_app_id
    client.responses.extend([team_info_with_role(), team_points_payload(20)])
    consume(plugin.cmd_create_team(group_event(sender=PERSONAL_OWNER, text="超核小队 建队")))
    # 建队仅读 522109/522121，此时仍未核对 GetRecentRoleList
    assert plugin.credentials.get(PERSONAL_OWNER)["role_app_id_verified"] is False

    client.role_responses.append({"ret": 0, "roles": [{**ROLE, "game_app_id": CANONICAL_APP_ID}]})
    client.responses.extend(
        [
            team_info_with_role(),
            quota(remain=1, qualified=0),  # 早上尚未登录游戏
        ]
    )
    asyncio.run(plugin._run_claims())
    stored_after_verify = plugin.credentials.get(PERSONAL_OWNER)
    assert stored_after_verify["role_app_id_verified"] is True
    assert stored_after_verify["role"]["game_app_id"] == CANONICAL_APP_ID

    # 2) 中间触发小队同步（仅读 522109/522121，522109 返回 gameGopenid=1488）：
    #    不得用 gameGopenid 覆盖同身份已核对的规范 game_app_id！
    client.responses.extend([team_info_with_role(game_gopenid=TEAM_GOPENID), team_points_payload(21)])
    consume(plugin.cmd_sync(group_event(sender=PERSONAL_OWNER, text="超核小队 同步")))
    stored_after_sync = plugin.credentials.get(PERSONAL_OWNER)
    assert stored_after_sync["role_app_id_verified"] is True
    assert stored_after_sync["role"]["game_app_id"] == CANONICAL_APP_ID

    # 3) 20:51 超核专属奖励到点：三次 GetRecentRoleList 全部返回 300015
    evening_dt = datetime(2026, 11, 11, 20, 51, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, evening_dt)
    context.sent.clear()
    client.calls.clear()
    client.request_bodies.clear()
    client.role_responses.extend(
        [{"ret": 300015, "msg": "get bind role list or recent role list failed"}] * 3
    )
    client.responses.extend(
        [
            # daily_login_reward: 40006 请登录游戏后再来 -> not_logged_in
            team_info_with_role(game_gopenid=TEAM_GOPENID),
            full_quota(login_reward_remain=1),
            envelope({"ret": 40006, "msg": "请登录游戏后再来"}),
            # daily_task: 不要求当天登录游戏 -> 正常分享并领取
            team_info_with_role(game_gopenid=TEAM_GOPENID),
            full_quota(share_remain=1, claim_task_remain=0),
            envelope({"ret": 0, "msg": ""}),
            envelope({"ret": 0, "msg": "恭喜您获得了礼包： 分享礼"}),
            full_quota(share_remain=0, claim_task_remain=0),
            # login_streak_reward: 签到天数不足 -> ineligible
            team_info_with_role(game_gopenid=TEAM_GOPENID),
            full_quota(streak_7_remain=0, streak_15_remain=1, streak_28_remain=0),
            envelope({"ret": 40006, "msg": "签到天数不足"}),
        ]
    )
    asyncio.run(plugin._run_supercore_rewards())

    # 写请求均已按回退角色发出，且携带的是规范 game_app_id 而非 522109 的 gameGopenid
    write_bodies = [
        b for b in client.request_bodies if b["flow_id"] in {521975, 521989, 521972, 521979}
    ]
    assert [b["flow_id"] for b in write_bodies] == [521975, 521989, 521972, 521979]
    assert all(b["role"]["game_app_id"] == CANONICAL_APP_ID for b in write_bodies)

    today_rewards = plugin.store.supercore_rewards_today("2026-11-11")[PERSONAL_OWNER]
    assert today_rewards["daily_login_reward"]["status"] == "not_logged_in"
    assert today_rewards["daily_task"]["status"] == "claimed"
    assert today_rewards["login_streak_reward"]["status"] == "ineligible"
    assert context.sent == []


def test_legacy_credential_record_falls_back_only_when_proven_not_from_game_gopenid(
    tmp_path, monkeypatch
):
    """升级前无 role_app_id_verified 字段的历史加密记录：
    - 已存 game_app_id 与 522109 gameGopenid 及 1488 均不同 -> 确认来自 GetRecentRoleList，允许回退；
    - 已存 game_app_id 等于 522109 gameGopenid 或等于 1488 -> 无法确认已核对，拒绝回退。
    """
    module, plugin, _ = setup(tmp_path)
    client = attach_client(plugin)
    freeze_clock(
        module, plugin, monkeypatch, datetime(2026, 11, 11, 20, 50, tzinfo=module.timeutil.TZ)
    )

    owner_proven = "990540001"
    owner_unproven = "990540002"
    for uid, saved_app_id in (
        (owner_proven, CANONICAL_APP_ID),
        (owner_unproven, "unverified-gopenid"),
    ):
        plugin.credentials.save(
            uid,
            {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + uid},
            verified=True,
            consent_at="2026-11-02T08:00:00+08:00",
            team_id=71054,
            team_name="虚构服务器小队",
            role={**ROLE, "game_app_id": saved_app_id},
            nickname="旧版成员",
            avatar="https://example.invalid/avatar.jpg",
            origin_platform_id="aiocqhttp",
            origin_group_id=GROUP,
        )

    # 模拟升级前的磁盘加密记录（移除 role_app_id_verified 字段后重新加密落盘并重载）
    fernet = Fernet(plugin.credentials.key_path.read_bytes())
    raw_records = json.loads(fernet.decrypt(plugin.credentials.data_path.read_bytes()))
    for rec in raw_records.values():
        rec.pop("role_app_id_verified", None)
    plugin.credentials.data_path.write_bytes(
        fernet.encrypt(json.dumps(raw_records, ensure_ascii=False).encode("utf-8"))
    )
    reloaded = CredentialStore(plugin.credentials.data_path.parent)
    plugin.credentials = reloaded
    plugin.activity.credentials = reloaded
    assert "role_app_id_verified" not in reloaded.get(owner_proven)
    assert "role_app_id_verified" not in reloaded.get(owner_unproven)

    # 1) 已存 CANONICAL_APP_ID != gameGopenid("1488")：300015 允许回退并完成每日签到
    client.role_responses.append({"ret": 300015, "msg": "get bind role list or recent role list failed"})
    client.responses.extend(
        [
            team_info_with_role(owner_proven, game_gopenid=TEAM_GOPENID),
            quota(remain=1, qualified=1),
            envelope({"ret": 0, "msg": "领取成功"}),
            quota(remain=0, qualified=1),
        ]
    )
    res_ok = asyncio.run(plugin.activity.claim_one_owner(owner_proven, tasks=["daily_checkin"]))
    assert res_ok["tasks"][0]["status"] == "claimed"
    assert client.request_bodies[-2]["flow_id"] == TEST_FLOW_MAP["daily_checkin"]
    assert client.request_bodies[-2]["role"]["game_app_id"] == CANONICAL_APP_ID

    # 2) 已存 game_app_id 与 522109 gameGopenid 相同：无法确认曾由 GetRecentRoleList 核对，拒绝回退
    client.calls.clear()
    client.role_responses.append({"ret": 300015, "msg": "get bind role list or recent role list failed"})
    client.responses.append(
        team_info_with_role(owner_unproven, game_gopenid="unverified-gopenid")
    )
    res_refused = asyncio.run(
        plugin.activity.claim_one_owner(owner_unproven, tasks=["daily_checkin"])
    )
    assert res_refused["status"] == "recent_role_unavailable"
    assert res_refused["tasks"][0]["status"] == "recent_role_unavailable"
    assert client.calls == [TEST_FLOW_MAP["team_info"]]
    assert not reloaded.get(owner_unproven)["invalid"]


@pytest.mark.parametrize(
    "case,diff_or_mode",
    [
        ("unverified_app_id", None),
        ("diff_role_id", {"role_id": "999999"}),
        ("diff_game_open_id", {"game_open_id": "DIFFERENT_GAME_OPENID"}),
        ("diff_partition_id", {"partition_id": 2002}),
        ("diff_area_id", {"area_id": 2002}),
        ("diff_plat_id", {"plat_id": 0}),
        ("diff_device", {"device": "ios"}),
        ("no_team", "no_team"),
        ("missing_self", "missing_self"),
        ("multiple_self", "multiple_self"),
        ("empty_self_role", {"role_id": ""}),
    ],
)
def test_300015_refuses_fallback_when_any_condition_not_met(
    tmp_path, monkeypatch, case, diff_or_mode
):
    """任一回退条件不满足（无 522109 本人项、多条本人项、本人项缺角色、无已核对规范 game_app_id、六项身份任一不一致、无小队凭证）时，
    绝不发送任何资格/领取请求，不标记凭证失效；到达 GetRecentRoleList 300015 的路径一律归类为 recent_role_unavailable。
    """
    module, plugin, _ = setup(tmp_path)
    client = attach_client(plugin)
    freeze_clock(
        module, plugin, monkeypatch, datetime(2026, 11, 11, 20, 50, tzinfo=module.timeutil.TZ)
    )

    is_no_team = diff_or_mode == "no_team"
    verified_flag = case != "unverified_app_id"
    plugin.credentials.save(
        PERSONAL_OWNER,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + PERSONAL_OWNER},
        verified=True,
        consent_at="2026-11-02T08:00:00+08:00",
        team_id=None if is_no_team else 71054,
        team_name=None if is_no_team else "虚构服务器小队",
        role={**ROLE, "game_app_id": CANONICAL_APP_ID},
        nickname="虚构超核队员",
        avatar="https://example.invalid/avatar.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=verified_flag,
    )
    plugin.store.record_supercore_identity("aiocqhttp", PERSONAL_OWNER, "supercore", flow_id=521976)

    client.role_responses.append({"ret": 300015, "msg": "get bind role list or recent role list failed"})
    if diff_or_mode == "missing_self":
        client.responses.append(team_info_with_role(self_flags=(0,)))
    elif diff_or_mode == "multiple_self":
        client.responses.append(team_info_with_role(self_flags=(1, 1)))
    elif not is_no_team:
        overrides = diff_or_mode if isinstance(diff_or_mode, dict) else None
        client.responses.append(team_info_with_role(role_overrides=overrides))

    outcome = asyncio.run(
        plugin.activity.claim_one_owner(PERSONAL_OWNER, tasks=["daily_login_reward"])
    )
    if case in {"missing_self", "multiple_self", "empty_self_role"}:
        # 522109 本人项缺失/不唯一或无有效角色在进入 GetRecentRoleList 前即被拦截
        assert client.role_calls == 0
        assert outcome["status"] in {"failed", "no_role"}
    else:
        assert client.role_calls == 1
        assert outcome["status"] == "recent_role_unavailable"
        assert outcome["tasks"][0]["status"] == "recent_role_unavailable"
    # 严禁发出 521971 资格读取或任何写流程请求
    assert set(client.calls) <= {TEST_FLOW_MAP["team_info"]}
    assert plugin.credentials.get(PERSONAL_OWNER)["invalid"] is False
    assert (
        plugin.store.flow_conclusion(
            PERSONAL_OWNER, TEST_FLOW_MAP["daily_login_reward"], "2026-11-11"
        )
        is None
    )


def test_recent_role_unavailable_propagates_to_team_ledger_panel_and_personal_notice_and_retries(
    tmp_path, monkeypatch
):
    """小队签到、小队奖励、管理页手动代领与个人每日领取均传播 recent_role_unavailable，
    且当天后续时刻与次日均可重试恢复。
    """
    module, plugin, context = setup(tmp_path)
    client = attach_client(plugin)
    bot = context.get_platform_inst("aiocqhttp").bot
    bot.members.append({"user_id": int(MEMBER_IN_GROUP), "nickname": "队长甲", "card": "队长甲"})

    # MEMBER_IN_GROUP 建队；PERSONAL_OWNER 属于另一服务器小队走独立成员路径
    for uid, tid in ((MEMBER_IN_GROUP, 71054), (PERSONAL_OWNER, 71055)):
        plugin.credentials.save(
            uid,
            {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + uid},
            verified=True,
            consent_at="2026-11-02T08:00:00+08:00",
            team_id=tid,
            team_name=f"小队{tid}",
            role={**ROLE, "game_app_id": TEAM_GOPENID},
            nickname=f"成员{uid[-3:]}",
            avatar="https://example.invalid/avatar.jpg",
            origin_platform_id="aiocqhttp",
            origin_group_id=GROUP,
            role_app_id_verified=False,
        )

    morning = datetime(2026, 11, 11, 9, 50, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, morning)
    client.responses.extend([team_info_with_role(MEMBER_IN_GROUP, team_id=71054), team_points_payload(50)])
    consume(plugin.cmd_create_team(group_event(sender=MEMBER_IN_GROUP, text="超核小队 建队")))
    team_id = plugin.store.teams()[0]["team_id"]

    # 1) 09:50 常规自动签到：两人均遇到 300015 且尚未核对规范 game_app_id
    context.sent.clear()
    client.calls.clear()
    client.role_responses.extend(
        [{"ret": 300015, "msg": "get bind role list or recent role list failed"}] * 2
    )
    client.responses.extend(
        [
            team_info_with_role(MEMBER_IN_GROUP, team_id=71054),
            team_info_with_role(PERSONAL_OWNER, team_id=71055),
        ]
    )
    asyncio.run(plugin._run_claims())

    # 均未发任何 521971 或写请求；台账记为 recent_role_unavailable；独立成员收到明确原因 @
    assert client.calls == [TEST_FLOW_MAP["team_info"], TEST_FLOW_MAP["team_info"]]
    assert (
        plugin.store.owner_claims_today("2026-11-11")[MEMBER_IN_GROUP]["status"]
        == "recent_role_unavailable"
    )
    assert (
        plugin.store.owner_claims_today("2026-11-11")[PERSONAL_OWNER]["status"]
        == "recent_role_unavailable"
    )
    assert len(context.sent) == 1
    assert at_targets(context.sent[0]) == [PERSONAL_OWNER]
    assert "角色服务未返回绑定或最近登录的游戏角色，本次未发出领取请求" in plain_text(context.sent[0])

    # 2) 管理页手动代领（小队成员与独立成员）也返回 recent_role_unavailable 与明确文案
    member_id = next(iter(plugin.store.teams()[0]["activity_members"]))
    client.role_responses.append({"ret": 300015, "msg": "get bind role list or recent role list failed"})
    client.responses.append(team_info_with_role(MEMBER_IN_GROUP, team_id=71054))
    kind, payload = panel_call(
        module,
        plugin,
        "panel_claim_member",
        args=(team_id,),
        body={"member_id": member_id, "tasks": ["daily_checkin", "daily_task"]},
    )
    assert kind == "json"
    assert [row["status"] for row in payload["results"]] == [
        "recent_role_unavailable",
        "recent_role_unavailable",
    ]
    assert all(
        "角色服务未返回绑定或最近登录的游戏角色" in row["message"]
        for row in payload["results"]
    )

    panel_dt = datetime(2026, 11, 11, 10, 5, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, panel_dt)
    client.role_responses.append({"ret": 300015, "msg": "get bind role list or recent role list failed"})
    client.responses.append(team_info_with_role(PERSONAL_OWNER, team_id=71055))
    personal_kind, personal_payload = panel_call(
        module,
        plugin,
        "panel_claim_personal",
        args=(PERSONAL_OWNER,),
        body={"tasks": ["daily_checkin", "daily_login_reward"]},
    )
    assert personal_kind == "json"
    assert [row["status"] for row in personal_payload["results"]] == [
        "recent_role_unavailable",
        "recent_role_unavailable",
    ]

    # 3) 当天后续时刻（20:50）GetRecentRoleList 恢复为 0 -> 自动重试成功并保存已核对标记
    evening_slot = datetime(2026, 11, 11, 20, 50, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, evening_slot)
    client.role_responses.extend(
        [
            {"ret": 0, "roles": [{**ROLE, "game_app_id": CANONICAL_APP_ID}]},
            {"ret": 0, "roles": [{**ROLE, "game_app_id": CANONICAL_APP_ID}]},
        ]
    )
    client.responses.extend(
        [
            team_info_with_role(MEMBER_IN_GROUP, team_id=71054),
            quota(remain=1, qualified=1),
            envelope({"ret": 0, "msg": "领取成功"}),
            quota(remain=0, qualified=1),
            team_info_with_role(MEMBER_IN_GROUP, team_id=71054),
            team_points_payload(51),
            team_info_with_role(PERSONAL_OWNER, team_id=71055),
            quota(remain=1, qualified=1),
            envelope({"ret": 0, "msg": "领取成功"}),
            quota(remain=0, qualified=1),
        ]
    )
    asyncio.run(plugin._run_claims())
    assert plugin.store.owner_claims_today("2026-11-11")[MEMBER_IN_GROUP]["status"] == "claimed"
    assert plugin.store.owner_claims_today("2026-11-11")[PERSONAL_OWNER]["status"] == "claimed"
    assert plugin.credentials.get(MEMBER_IN_GROUP)["role_app_id_verified"] is True
    assert plugin.credentials.get(PERSONAL_OWNER)["role_app_id_verified"] is True


def test_supercore_slot_failures_merge_per_owner_slot_and_mark_sent_only_on_delivery(
    tmp_path, monkeypatch
):
    """同一 owner 同一 schedule_slot 三项超核奖励未完成时只发 1 条合并消息（相同原因合并、不同原因分列）；
    发送失败不标记已通知；同日后续时刻与次日分别独立计算。
    """
    module, plugin, context = setup(tmp_path)
    client = attach_client(plugin)
    plugin.store.update_settings({"reminder_times": ["10:00", "21:00"]})

    plugin.credentials.save(
        PERSONAL_OWNER,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + PERSONAL_OWNER},
        verified=True,
        consent_at="2026-11-02T08:00:00+08:00",
        team_id=None,
        team_name=None,
        role={**ROLE, "game_app_id": CANONICAL_APP_ID},
        nickname="无队超核成员",
        avatar="https://example.invalid/avatar.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=True,
    )
    plugin.store.record_supercore_identity("aiocqhttp", PERSONAL_OWNER, "supercore", flow_id=521976)

    # 1) 09:51：无小队凭证三项均遇 300015 -> 先模拟第一次发送失败，验证不记已通知
    slot1_dt = datetime(2026, 11, 11, 9, 51, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, slot1_dt)
    client.role_responses.extend(
        [{"ret": 300015, "msg": "get bind role list or recent role list failed"}] * 3
    )

    send_ok = False
    real_send_message = context.send_message

    async def flaky_send(umo, chain):
        if not send_ok:
            raise RuntimeError("synthetic send failure")
        return await real_send_message(umo, chain)

    monkeypatch.setattr(context, "send_message", flaky_send)
    context.sent.clear()
    asyncio.run(plugin._run_supercore_rewards())
    assert context.sent == []
    assert not plugin.store.notice_sent(PERSONAL_OWNER, "supercore:slot:09:51", day="2026-11-11")

    # 恢复发送后由提醒补发：三项相同原因合成 1 条消息，且同一时刻再次补发不重复
    send_ok = True
    asyncio.run(plugin._flush_pending_supercore_failure_notices(slot1_dt))
    assert len(context.sent) == 1
    msg1 = plain_text(context.sent[0])
    assert at_targets(context.sent[0]) == [PERSONAL_OWNER]
    assert "「每日登录礼」「每日分享礼」「累登礼」" in msg1
    assert "角色服务未返回绑定或最近登录的游戏角色，本次未发出领取请求" in msg1
    assert plugin.store.notice_sent(PERSONAL_OWNER, "supercore:slot:09:51", day="2026-11-11")

    asyncio.run(plugin._flush_pending_supercore_failure_notices(slot1_dt))
    assert len(context.sent) == 1

    # 2) 同日后续时刻 20:51：三项出现不同失败原因（unconfirmed + failed + unconfirmed）-> 仍只发 1 条且分列原因
    slot2_dt = datetime(2026, 11, 11, 20, 51, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, slot2_dt)
    context.sent.clear()
    client.role_responses.extend(
        [
            {"ret": 0, "roles": [{**ROLE, "game_app_id": CANONICAL_APP_ID}]},
            {"ret": 50003},  # GetRecentRoleList 非 0 非 300015 -> failed
            {"ret": 0, "roles": [{**ROLE, "game_app_id": CANONICAL_APP_ID}]},
        ]
    )
    client.responses.extend(
        [
            # daily_login_reward: 写返回 0 但复查 remain 仍为 1 -> unconfirmed
            full_quota(login_reward_remain=1),
            envelope({"ret": 0, "msg": "ok"}),
            full_quota(login_reward_remain=1),
            # daily_task: 在 GetRecentRoleList 50003 处直接 failed，不读 quota
            # login_streak_reward: 15 天档写返回 0 但复查仍为 1 -> unconfirmed
            full_quota(streak_7_remain=0, streak_15_remain=1, streak_28_remain=0),
            envelope({"ret": 0, "msg": "ok"}),
            full_quota(streak_7_remain=0, streak_15_remain=1, streak_28_remain=0),
        ]
    )
    asyncio.run(plugin._run_supercore_rewards())
    assert len(context.sent) == 1
    msg2 = plain_text(context.sent[0])
    assert "「每日登录礼」「累登礼」（未确认）" in msg2
    assert "「每日分享礼」（失败）" in msg2
    assert plugin.store.notice_sent(PERSONAL_OWNER, "supercore:slot:20:51", day="2026-11-11")

    # 3) 次日 09:51：全新自然日重新计算，再次遇到 300015 时正常发当日首条合并提醒
    next_day_dt = datetime(2026, 11, 12, 9, 51, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, next_day_dt)
    context.sent.clear()
    client.role_responses.extend(
        [{"ret": 300015, "msg": "get bind role list or recent role list failed"}] * 3
    )
    asyncio.run(plugin._run_supercore_rewards())
    assert len(context.sent) == 1
    assert plugin.store.notice_sent(PERSONAL_OWNER, "supercore:slot:09:51", day="2026-11-12")


def test_7001_network_no_role_and_not_supercore_behaviors_unchanged(
    tmp_path, monkeypatch
):
    """7001 仍走独立凭证失效实时通知（不混入超核合并失败通知）；网络失败、空角色列表与 not_supercore 保持原语义。"""
    module, plugin, context = setup(tmp_path)
    client = attach_client(plugin)
    plugin.store.update_settings({"reminder_times": ["21:00"]})

    # 1) 7001：真实挂接 on_credential_invalid=plugin._notify_invalid_credential，只发 1 条凭证失效提醒
    plugin.credentials.save(
        PERSONAL_OWNER,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + PERSONAL_OWNER},
        verified=True,
        consent_at="2026-11-02T08:00:00+08:00",
        team_id=None,
        team_name=None,
        role={**ROLE, "game_app_id": CANONICAL_APP_ID},
        nickname="无队超核成员",
        avatar="https://example.invalid/avatar.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=True,
    )
    plugin.store.record_supercore_identity("aiocqhttp", PERSONAL_OWNER, "supercore", flow_id=521976)

    now_dt = datetime(2026, 11, 11, 20, 51, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, now_dt)
    context.sent.clear()
    client.role_responses.append({"ret": 7001, "msg": "access token is illegal"})
    asyncio.run(plugin._run_supercore_rewards())

    assert plugin.credentials.get(PERSONAL_OWNER)["invalid"] is True
    assert len(context.sent) == 1
    assert "活动凭证已失效" in plain_text(context.sent[0])
    assert "自动领取未完成" not in plain_text(context.sent[0])
    assert not plugin.store.notice_sent(PERSONAL_OWNER, "supercore:slot:20:51", day="2026-11-11")

    # 2) 网络错误 (HTTP 503) 与 roles=[] (no_role)
    owner_net = "990540011"
    owner_norole = "990540012"
    bot = context.get_platform_inst("aiocqhttp").bot
    for uid in (owner_net, owner_norole):
        bot.members.append({"user_id": int(uid), "nickname": uid, "card": uid})
        plugin.credentials.save(
            uid,
            {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + uid},
            verified=True,
            consent_at="2026-11-02T08:00:00+08:00",
            team_id=None,
            team_name=None,
            role={**ROLE, "game_app_id": CANONICAL_APP_ID},
            nickname=uid,
            avatar="https://example.invalid/avatar.jpg",
            origin_platform_id="aiocqhttp",
            origin_group_id=GROUP,
            role_app_id_verified=True,
        )
    client.role_responses.append((503, {}))
    res_net = asyncio.run(
        plugin.activity.claim_one_owner(owner_net, tasks=["daily_login_reward"])
    )
    assert res_net["status"] == "failed"

    client.role_responses.append({"ret": 0, "roles": []})
    res_norole = asyncio.run(
        plugin.activity.claim_one_owner(owner_norole, tasks=["daily_login_reward"])
    )
    assert res_norole["status"] == "no_role"

    # 3) not_supercore：第一项遇 40006 非超核后立即暂停后续项目并发送专属消息（不混入 slot 合并提醒）
    owner_non_sc = "990540013"
    bot.members.append({"user_id": int(owner_non_sc), "nickname": owner_non_sc, "card": owner_non_sc})
    plugin.credentials.save(
        owner_non_sc,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + owner_non_sc},
        verified=True,
        consent_at="2026-11-02T08:00:00+08:00",
        team_id=None,
        team_name=None,
        role={**ROLE, "game_app_id": CANONICAL_APP_ID},
        nickname=owner_non_sc,
        avatar="https://example.invalid/avatar.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=True,
    )
    plugin.store.record_supercore_identity("aiocqhttp", owner_non_sc, "supercore", flow_id=521976)
    # 先移除前两位测试账号以免本轮重跑它们
    plugin.credentials.mark_invalid(owner_net)
    plugin.credentials.mark_invalid(owner_norole)
    context.sent.clear()
    client.calls.clear()
    client.role_responses.append({"ret": 0, "roles": [{**ROLE, "game_app_id": CANONICAL_APP_ID}]})
    client.responses.extend(
        [
            full_quota(login_reward_remain=1),
            envelope({"ret": 40006, "msg": "抱歉，仅限超核玩家才可参与"}),
        ]
    )
    asyncio.run(plugin._run_supercore_rewards())
    assert [c for c in client.calls if c != TEST_FLOW_MAP["quota"]] == [521975]
    assert len(context.sent) == 1
    assert "不是超核玩家" in plain_text(context.sent[0])
    assert plugin.store.notice_sent(owner_non_sc, "supercore:not_supercore", day="2026-11-11")
    assert not plugin.store.notice_sent(owner_non_sc, "supercore:slot:20:51", day="2026-11-11")


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_manage_ui_renders_recent_role_unavailable_distinct_from_generic_failed():
    """在真实 Node VM 中执行 pages/manage/app.js，验证 recent_role_unavailable 在凭证列表、个人卡片与代领菜单中展示专属文案。"""
    app = Path(__file__).resolve().parents[1] / "pages/manage/app.js"
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert/strict");
const full = fs.readFileSync(process.argv[1], "utf8");
const prefix = full.split("/* ------------------------------------------------------------------ 绑定 */")[0];
const credPart = full.split("/* ------------------------------------------------------------------ 凭证 */")[1].split("async function loadCredentials(")[0];
const elements = {
  "teams-content": {innerHTML: "", hidden: false},
  "teams-loading": {hidden: true},
  "credentials-list": {innerHTML: "", setAttribute() {}},
};
const context = vm.createContext({
  window: {AstrBotPluginPage: {}, matchMedia: () => ({matches: false})},
  document: {
    documentElement: {dataset: {scheme: "light"}},
    addEventListener() {},
    getElementById: (id) => elements[id] || {value: "", innerHTML: "", textContent: "", hidden: false, disabled: false, setAttribute() {}},
  },
  Intl, Date, Set, Map, URL, console, assert,
});
vm.runInContext(prefix + "\n" + credPart, context);
vm.runInContext(`
  const row = {
    owner_qq: "990111002",
    today_claim: { status: "recent_role_unavailable", task: "daily_checkin", at: "2026-11-11T20:50:00+08:00" },
  };
  assert.equal(claimStatusText(row), "角色服务未返回角色");
  const credBadge = credentialClaimStatus(row);
  assert(credBadge.includes("is-warn"));
  assert(credBadge.includes("角色服务未返回角色"));

  const progress = {
    current: null,
    done: new Map([["daily_login_reward", {
      task: "daily_login_reward",
      status: "recent_role_unavailable",
      message: "角色服务未返回绑定或最近登录的游戏角色，本次未发出领取请求",
    }]]),
  };
  const item = claimRowStatus(progress, "daily_login_reward");
  assert.equal(item.tone, "bad");
  assert(item.title.includes("角色服务未返回绑定或最近登录的游戏角色"));
`, context);
"""
    proc = subprocess.run(
        ["node", "-e", script, str(app)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
