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
from core.claims import (
    CHANNEL_APPID_REJECTED_REWARD_MESSAGES,
    claim_outcome,
    is_appid_rejection_payload,
)
from core.credentials import (
    GAME_CHANNEL_APP_IDS,
    CredentialError,
    CredentialStore,
    channel_fallback_role,
    infer_game_channel,
    resolve_claim_role,
)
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
    - 已存 game_app_id 与 522109 gameGopenid 及 1488 均不同 -> 优先使用该已核验值并补打 role_app_id_verified=True；
    - 已存 game_app_id 等于 522109 gameGopenid -> 不认作核验值，改走对应游戏渠道常量回退，且不打标记、不覆盖已存角色。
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

    # 1) 已存 CANONICAL_APP_ID != gameGopenid("1488")：优先采用已存核验值（而非 QQ 渠道常量），并补标 True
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
    assert reloaded.get(owner_proven)["role_app_id_verified"] is True

    # 2) 已存 game_app_id 与 522109 gameGopenid 相同：不认作核验值，改按 QQ 渠道常量回退，不写回不打标记
    client.calls.clear()
    client.role_responses.append({"ret": 300015, "msg": "get bind role list or recent role list failed"})
    client.responses.extend(
        [
            team_info_with_role(owner_unproven, game_gopenid="unverified-gopenid"),
            quota(remain=1, qualified=1),
            envelope({"ret": 0, "msg": "领取成功"}),
            quota(remain=0, qualified=1),
        ]
    )
    res_const = asyncio.run(
        plugin.activity.claim_one_owner(owner_unproven, tasks=["daily_checkin"])
    )
    assert res_const["status"] == "claimed"
    assert res_const["tasks"][0]["status"] == "claimed"
    assert client.request_bodies[-2]["role"]["game_app_id"] == GAME_CHANNEL_APP_IDS["qq"]
    stored_unproven = CredentialStore(plugin.credentials.data_path.parent).get(owner_unproven)
    assert "role_app_id_verified" not in stored_unproven
    assert stored_unproven["role"]["game_app_id"] == "unverified-gopenid"
    assert not stored_unproven["invalid"]


@pytest.mark.parametrize(
    "case,diff_or_mode",
    [
        ("appid_rejected_today", "appid_rejected_today"),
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
    """任一回退条件不满足（无 522109 本人项、多条本人项、本人项缺角色、当天常量已被拒且无核验值、六项身份任一不一致、无小队凭证）时，
    绝不发送任何资格/领取请求，不标记凭证失效；到达 GetRecentRoleList 300015 的路径一律归类为 recent_role_unavailable。
    """
    module, plugin, _ = setup(tmp_path)
    client = attach_client(plugin)
    freeze_clock(
        module, plugin, monkeypatch, datetime(2026, 11, 11, 20, 50, tzinfo=module.timeutil.TZ)
    )

    is_no_team = diff_or_mode == "no_team"
    verified_flag = case != "appid_rejected_today"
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
    if case == "appid_rejected_today":
        plugin.store.record_channel_appid_rejected(PERSONAL_OWNER, "2026-11-11")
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

    # 1) 09:50 常规自动签到：两人均遇到 300015 且 522109 本人角色身份与已存不一致 -> 拒绝回退
    context.sent.clear()
    client.calls.clear()
    client.role_responses.extend(
        [{"ret": 300015, "msg": "get bind role list or recent role list failed"}] * 2
    )
    client.responses.extend(
        [
            team_info_with_role(
                MEMBER_IN_GROUP, team_id=71054, role_overrides={"role_id": "999999"}
            ),
            team_info_with_role(
                PERSONAL_OWNER, team_id=71055, role_overrides={"role_id": "999999"}
            ),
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
    client.responses.append(
        team_info_with_role(
            MEMBER_IN_GROUP, team_id=71054, role_overrides={"role_id": "999999"}
        )
    )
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
    client.responses.append(
        team_info_with_role(
            PERSONAL_OWNER, team_id=71055, role_overrides={"role_id": "999999"}
        )
    )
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


def test_infer_game_channel_prefers_role_openid_then_falls_back_to_account_type_and_rejects_others():
    """渠道判定：
    - 优先识别游戏角色自身 game_open_id 的 SDK OpenID 形态（QQ 32 位大写十六进制 / 微信 o 前缀 28 位）；
    - 不命中时退回凭证登录头 T-ACCOUNT-TYPE（qc -> qq，wx -> wx）；
    - 仅支持 QQ 与微信两种渠道，其他渠道一律拒绝回退；常量集中定义在 GAME_CHANNEL_APP_IDS。
    """
    assert GAME_CHANNEL_APP_IDS == {
        "qq": "1112123139",
        "wx": "wx5f5e2ad064dcdefc",
    }

    # 本文件的渠道 OpenID、长数字 gameGopenid 及编码角色资料均为保留格式的虚构样本。
    qq_openid_role = {**RAW_ROLE, "game_open_id": "ABCDEF00000000000000000000000001"}
    wx_openid_role = {**RAW_ROLE, "game_open_id": "oFICTITIOUS00000000000000001"}
    synthetic_role = {**RAW_ROLE, "game_open_id": "SYNTHETIC_ROLE_OPENID"}

    wx_headers = {
        "T-OPENID": "oLoginOpenid0000000000000001",
        "T-APPID": "wxfa0c35392d06b82f",
        "T-ACCESS-TOKEN": "SYNTHETIC_WX_TOKEN_0001",
        "T-ACCOUNT-TYPE": "wx",
    }

    # 1) game_open_id 直接说明游戏账号渠道时优先于登录头 T-ACCOUNT-TYPE
    assert infer_game_channel(wx_openid_role, RAW_HEADERS) == "wx"
    assert infer_game_channel(qq_openid_role, wx_headers) == "qq"

    # 2) game_open_id 非标准 SDK OpenID 形态时退回 T-ACCOUNT-TYPE
    assert infer_game_channel(synthetic_role, RAW_HEADERS) == "qq"
    assert infer_game_channel(synthetic_role, wx_headers) == "wx"
    assert infer_game_channel(synthetic_role, None) is None

    # 3) 非 QQ/微信登录类型一律拒绝回退（即使角色带有识别形态也不越界）
    for bad_type in ("other", "steam", "wxmini", "", None):
        bad_headers = {**RAW_HEADERS, "T-ACCOUNT-TYPE": bad_type}
        assert infer_game_channel(qq_openid_role, bad_headers) is None
        assert infer_game_channel(wx_openid_role, bad_headers) is None
        assert infer_game_channel(synthetic_role, bad_headers) is None
        rec = {"headers": bad_headers, "role": {**qq_openid_role, "game_app_id": "1488"}}
        assert channel_fallback_role(rec, qq_openid_role) is None


def test_channel_constant_fallback_wx_and_qq_assembles_live_role_logs_info_without_writeback(
    tmp_path, monkeypatch
):
    """微信与 QQ 两种渠道在「无核验值 + 六字段一致 + 300015」时：
    - 使用对应渠道规范常量组包，role 其余字段取 522109 本人项最新值；
    - 记录 INFO 日志（含 owner、channel 与常量回退标识，不含任何凭证秘密）；
    - 不打 role_app_id_verified=True 标记，也不写回覆盖凭证里的已存角色；
    - 后续 GetRecentRoleList 恢复返回 ret=0 时，照常写回核验值并标记 True。
    """
    module, plugin, context = setup(tmp_path)
    client = attach_client(plugin)
    bot = context.get_platform_inst("aiocqhttp").bot
    freeze_clock(
        module, plugin, monkeypatch, datetime(2026, 11, 12, 20, 50, tzinfo=module.timeutil.TZ)
    )

    wx_game_openid = "oFICTITIOUS00000000000000001"
    wx_gopenid = "99000000000000000001"
    wx_secret = "SYNTHETIC_WX_SECRET_TOKEN_5401"
    wx_headers = {
        "T-OPENID": "oLoginOpenid0000000000000054",
        "T-APPID": "wxfa0c35392d06b82f",
        "T-ACCESS-TOKEN": wx_secret,
        "T-ACCOUNT-TYPE": "wx",
    }
    wx_saved_role = {
        **ROLE,
        "game_open_id": wx_game_openid,
        "game_app_id": wx_gopenid,
        "role_name": "stale_role_name_b64",
        "partition_name": "stale_partition_b64",
    }
    plugin.credentials.save(
        WX_UID,
        wx_headers,
        verified=True,
        consent_at="2026-11-11T21:14:24+08:00",
        initiator_qq=MEMBER_IN_GROUP,
        team_id=71054,
        team_name="虚构服务器小队",
        role=wx_saved_role,
        nickname="虚构甲旧昵称",
        avatar="https://example.invalid/wx.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=False,
    )

    qq_owner = "990540088"
    qq_game_openid = "ABCDEF00000000000000000000000001"
    qq_gopenid = "9900000000000000001"
    qq_secret = "SYNTHETIC_QQ_SECRET_TOKEN_5402"
    qq_headers = {
        **HEADERS,
        "T-OPENID": HEADERS["T-OPENID"] + qq_owner,
        "T-ACCESS-TOKEN": qq_secret,
    }
    qq_saved_role = {
        **ROLE,
        "game_open_id": qq_game_openid,
        "game_app_id": qq_gopenid,
        "role_name": "old_qq_role_b64",
        "partition_name": "old_qq_part_b64",
    }
    bot.members.append({"user_id": int(qq_owner), "nickname": "QQ队员", "card": "QQ队员"})
    plugin.credentials.save(
        qq_owner,
        qq_headers,
        verified=True,
        consent_at="2026-11-11T21:15:00+08:00",
        team_id=71055,
        team_name="QQ小队",
        role=qq_saved_role,
        nickname="QQ旧昵称",
        avatar="https://example.invalid/qq.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=False,
    )

    info_messages: list[str] = []
    monkeypatch.setattr(
        module.logger,
        "info",
        lambda msg, *args: info_messages.append(msg % args if args else str(msg)),
    )

    # 1) 微信渠道：300015 -> 使用 wx5f5e2ad064dcdefc，其余字段取 522109 本人项最新值
    live_wx_overrides = {
        "game_open_id": wx_game_openid,
        "role_name": "6Jma5p6E5LmZIzk5MDAwMDE=",
        "partition_name": "6buY6K6k5aSn5Yy6",
    }
    client.role_responses.append({"ret": 300015, "msg": "get bind role list or recent role list failed"})
    client.responses.extend(
        [
            team_info_with_role(
                WX_UID, game_gopenid=wx_gopenid, role_overrides=live_wx_overrides
            ),
            quota(remain=1, qualified=1),
            envelope({"ret": 0, "msg": "领取成功"}),
            quota(remain=0, qualified=1),
        ]
    )
    wx_res = asyncio.run(plugin.activity.claim_one_owner(WX_UID, tasks=["daily_checkin"]))
    assert wx_res["status"] == "claimed"
    wx_write_role = client.request_bodies[-2]["role"]
    assert wx_write_role["game_app_id"] == GAME_CHANNEL_APP_IDS["wx"]
    assert wx_write_role["role_name"] == "6Jma5p6E5LmZIzk5MDAwMDE="
    assert wx_write_role["partition_name"] == "6buY6K6k5aSn5Yy6"
    assert wx_write_role["game_open_id"] == wx_game_openid

    # 2) QQ 渠道：300015 -> 使用 1112123139，其余字段取 522109 本人项最新值
    live_qq_overrides = {
        "game_open_id": qq_game_openid,
        "role_name": "bmV3X3FxX3JvbGVfYjY0",
        "partition_name": "bmV3X3FxX3BhcnRfYjY0",
    }
    client.role_responses.append({"ret": 300015, "msg": "get bind role list or recent role list failed"})
    client.responses.extend(
        [
            team_info_with_role(
                qq_owner,
                team_id=71055,
                game_gopenid=qq_gopenid,
                role_overrides=live_qq_overrides,
            ),
            quota(remain=1, qualified=1),
            envelope({"ret": 0, "msg": "领取成功"}),
            quota(remain=0, qualified=1),
        ]
    )
    qq_res = asyncio.run(plugin.activity.claim_one_owner(qq_owner, tasks=["daily_checkin"]))
    assert qq_res["status"] == "claimed"
    qq_write_role = client.request_bodies[-2]["role"]
    assert qq_write_role["game_app_id"] == GAME_CHANNEL_APP_IDS["qq"]
    assert qq_write_role["role_name"] == "bmV3X3FxX3JvbGVfYjY0"
    assert qq_write_role["partition_name"] == "bmV3X3FxX3BhcnRfYjY0"
    assert qq_write_role["game_open_id"] == qq_game_openid

    # 3) INFO 日志核验：含 owner、channel 与常量回退标识，不含 token 等秘密
    assert any(
        f"owner={WX_UID}" in msg and "channel=wx" in msg and "fallback=channel_constant" in msg
        for msg in info_messages
    )
    assert any(
        f"owner={qq_owner}" in msg and "channel=qq" in msg and "fallback=channel_constant" in msg
        for msg in info_messages
    )
    assert all(wx_secret not in msg and qq_secret not in msg for msg in info_messages)

    # 4) 内存与重新解密磁盘记录均不得标记 role_app_id_verified=True，也不得覆盖已存 role
    reloaded = CredentialStore(plugin.credentials.data_path.parent)
    for owner_id, orig_role in ((WX_UID, wx_saved_role), (qq_owner, qq_saved_role)):
        for store_inst in (plugin.credentials, reloaded):
            rec = store_inst.get(owner_id)
            assert rec["role_app_id_verified"] is False
            assert rec["role"] == orig_role

    # 5) 之后 GetRecentRoleList 恢复返回 ret=0 时，照常写回核验值并打标记（不打常量回退日志）
    info_messages.clear()
    next_day = datetime(2026, 11, 13, 9, 50, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, next_day)
    verified_wx_role = {
        **ROLE,
        **live_wx_overrides,
        "game_app_id": GAME_CHANNEL_APP_IDS["wx"],
    }
    client.role_responses.append({"ret": 0, "roles": [verified_wx_role]})
    client.responses.extend(
        [
            team_info_with_role(
                WX_UID, game_gopenid=wx_gopenid, role_overrides=live_wx_overrides
            ),
            quota(remain=1, qualified=1),
            envelope({"ret": 0, "msg": "领取成功"}),
            quota(remain=0, qualified=1),
        ]
    )
    recovered = asyncio.run(plugin.activity.claim_one_owner(WX_UID, tasks=["daily_checkin"]))
    assert recovered["status"] == "claimed"
    assert not any("fallback=channel_constant" in msg for msg in info_messages)
    after_recover = CredentialStore(plugin.credentials.data_path.parent).get(WX_UID)
    assert after_recover["role_app_id_verified"] is True
    assert after_recover["role"]["game_app_id"] == GAME_CHANNEL_APP_IDS["wx"]
    assert after_recover["role"]["role_name"] == "6Jma5p6E5LmZIzk5MDAwMDE="


def test_verified_app_id_takes_priority_over_channel_constant(
    tmp_path, monkeypatch
):
    """已有经核验的 game_app_id 时，300015 仍优先采用该核验值而非渠道常量，且不记常量回退日志。"""
    module, plugin, _ = setup(tmp_path)
    client = attach_client(plugin)
    freeze_clock(
        module, plugin, monkeypatch, datetime(2026, 11, 12, 20, 50, tzinfo=module.timeutil.TZ)
    )
    verified_custom_app_id = "verified-qq-appid-custom"
    qq_openid = "ABCDEF00000000000000000000000002"
    plugin.credentials.save(
        PERSONAL_OWNER,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + PERSONAL_OWNER},
        verified=True,
        consent_at="2026-11-02T08:00:00+08:00",
        team_id=71054,
        team_name="虚构服务器小队",
        role={**ROLE, "game_open_id": qq_openid, "game_app_id": verified_custom_app_id},
        nickname="已核验队员",
        avatar="https://example.invalid/avatar.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=True,
    )
    info_messages: list[str] = []
    monkeypatch.setattr(
        module.logger,
        "info",
        lambda msg, *args: info_messages.append(msg % args if args else str(msg)),
    )

    client.role_responses.append({"ret": 300015, "msg": "get bind role list or recent role list failed"})
    client.responses.extend(
        [
            team_info_with_role(
                PERSONAL_OWNER,
                game_gopenid="99000000000000000002",
                role_overrides={"game_open_id": qq_openid},
            ),
            quota(remain=1, qualified=1),
            envelope({"ret": 0, "msg": "领取成功"}),
            quota(remain=0, qualified=1),
        ]
    )
    res = asyncio.run(plugin.activity.claim_one_owner(PERSONAL_OWNER, tasks=["daily_checkin"]))
    assert res["status"] == "claimed"
    assert client.request_bodies[-2]["role"]["game_app_id"] == verified_custom_app_id
    assert plugin.credentials.get(PERSONAL_OWNER)["role_app_id_verified"] is True
    assert not any("fallback=channel_constant" in msg for msg in info_messages)


def test_constant_fallback_appid_rejection_stops_same_day_constant_retries_notifies_reason_and_preserves_verified_path(
    tmp_path, monkeypatch
):
    """常量回退下若领取写接口因 app ID / 角色被明确拒绝（如 50003 或 300011）：
    - 当天该 owner 不再用常量重试（本轮后续任务与同日后续时刻均直接归 recent_role_unavailable，不再发写请求）；
    - 归入现有失败分类，且群失败通知写明拒绝原因；
    - 不影响同日后续核验值路径（GetRecentRoleList 恢复返回 0 后当天即可正常领取）；
    - 次日自动恢复常量回退资格并清理过期日期桶。
    """
    module, plugin, context = setup(tmp_path)
    client = attach_client(plugin)
    plugin.store.update_settings({"reminder_times": ["10:00", "17:00", "21:00"]})

    wx_openid = "oFICTITIOUS00000000000000001"
    wx_gopenid = "99000000000000000001"
    wx_headers = {
        "T-OPENID": "oLoginOpenid0000000000000054",
        "T-APPID": "wxfa0c35392d06b82f",
        "T-ACCESS-TOKEN": "SYNTHETIC_WX_TOKEN_REJECT",
        "T-ACCOUNT-TYPE": "wx",
    }
    plugin.credentials.save(
        WX_UID,
        wx_headers,
        verified=True,
        consent_at="2026-11-11T21:14:24+08:00",
        initiator_qq=PERSONAL_OWNER,
        team_id=71055,
        team_name="独立微信小队",
        role={**ROLE, "game_open_id": wx_openid, "game_app_id": wx_gopenid},
        nickname="虚构甲",
        avatar="https://example.invalid/wx.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=False,
    )
    plugin.store.record_supercore_identity("aiocqhttp", WX_UID, "supercore", flow_id=521976)

    # 1) 09:51 超核专属奖励：第一项 daily_login_reward 用常量组包收到 50003 -> 记录当天拒绝，后续两项不再用常量重试
    slot1 = datetime(2026, 11, 12, 9, 51, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, slot1)
    context.sent.clear()
    client.role_responses.extend(
        [{"ret": 300015, "msg": "get bind role list or recent role list failed"}] * 3
    )
    client.responses.extend(
        [
            # daily_login_reward: 522109 -> 521971 -> 521975 返回外层 50003
            team_info_with_role(
                WX_UID,
                team_id=71055,
                game_gopenid=wx_gopenid,
                role_overrides={"game_open_id": wx_openid},
            ),
            full_quota(login_reward_remain=1),
            {"ret": 50003, "msg": "missing or invalid role appid", "data": {"ret": -1}},
            # daily_task 与 login_streak_reward：仅读 522109，GetRecentRoleList 300015 时不再用常量回退
            team_info_with_role(
                WX_UID,
                team_id=71055,
                game_gopenid=wx_gopenid,
                role_overrides={"game_open_id": wx_openid},
            ),
            team_info_with_role(
                WX_UID,
                team_id=71055,
                game_gopenid=wx_gopenid,
                role_overrides={"game_open_id": wx_openid},
            ),
        ]
    )
    asyncio.run(plugin._run_supercore_rewards())

    assert plugin.store.channel_appid_rejected(WX_UID, "2026-11-12") is True
    assert client.calls == [
        TEST_FLOW_MAP["team_info"],
        TEST_FLOW_MAP["quota"],
        TEST_FLOW_MAP["daily_login_reward"],
        TEST_FLOW_MAP["team_info"],
        TEST_FLOW_MAP["team_info"],
    ]
    rewards_slot1 = plugin.store.supercore_rewards_today("2026-11-12")[WX_UID]
    assert rewards_slot1["daily_login_reward"]["status"] == "failed"
    assert rewards_slot1["daily_task"]["status"] == "recent_role_unavailable"
    assert rewards_slot1["login_streak_reward"]["status"] == "recent_role_unavailable"
    # 被拒不记入 ineligible_flows，确保后续核验值路径不受阻断
    assert (
        plugin.store.flow_conclusion(
            WX_UID, TEST_FLOW_MAP["daily_login_reward"], "2026-11-12"
        )
        is None
    )
    assert len(context.sent) == 1
    notice_slot1 = plain_text(context.sent[0])
    assert at_targets(context.sent[0]) == [PERSONAL_OWNER]
    assert "按游戏渠道默认应用 ID 领取未被活动接口接受，今日不再用默认 ID 重试" in notice_slot1
    assert "今日渠道默认应用 ID 已被活动接口拒绝、不再用默认 ID 重试" in notice_slot1

    # 2) 同日 16:50 个人每日签到 & 16:51 超核重试：仍返回 300015 时完全不再用常量请求 521971 或写接口
    slot2_claim = datetime(2026, 11, 12, 16, 50, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, slot2_claim)
    context.sent.clear()
    client.calls.clear()
    client.role_responses.append({"ret": 300015, "msg": "get bind role list or recent role list failed"})
    client.responses.append(
        team_info_with_role(
            WX_UID,
            team_id=71055,
            game_gopenid=wx_gopenid,
            role_overrides={"game_open_id": wx_openid},
        )
    )
    asyncio.run(plugin._run_claims())
    assert client.calls == [TEST_FLOW_MAP["team_info"]]
    assert (
        plugin.store.owner_claims_today("2026-11-12")[WX_UID]["status"]
        == "recent_role_unavailable"
    )
    assert len(context.sent) == 1
    assert "今日渠道默认应用 ID 已被活动接口拒绝、不再用默认 ID 重试" in plain_text(context.sent[0])

    # 3) 同日 20:51 GetRecentRoleList 恢复返回 ret=0（核验值路径）-> 不受当天常量拒绝影响，正常领取并写回 True
    slot3_sc = datetime(2026, 11, 12, 20, 51, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, slot3_sc)
    context.sent.clear()
    client.calls.clear()
    verified_wx = {
        **ROLE,
        "game_open_id": wx_openid,
        "game_app_id": GAME_CHANNEL_APP_IDS["wx"],
    }
    client.role_responses.extend([{"ret": 0, "roles": [verified_wx]}] * 3)
    client.responses.extend(
        [
            team_info_with_role(
                WX_UID,
                team_id=71055,
                game_gopenid=wx_gopenid,
                role_overrides={"game_open_id": wx_openid},
            ),
            full_quota(login_reward_remain=1),
            envelope({"ret": 0, "msg": "恭喜获得登录礼"}),
            full_quota(login_reward_remain=0),
            team_info_with_role(
                WX_UID,
                team_id=71055,
                game_gopenid=wx_gopenid,
                role_overrides={"game_open_id": wx_openid},
            ),
            full_quota(share_remain=0, claim_task_remain=0),
            team_info_with_role(
                WX_UID,
                team_id=71055,
                game_gopenid=wx_gopenid,
                role_overrides={"game_open_id": wx_openid},
            ),
            full_quota(streak_7_remain=0, streak_15_remain=0, streak_28_remain=0),
        ]
    )
    asyncio.run(plugin._run_supercore_rewards())
    rewards_slot3 = plugin.store.supercore_rewards_today("2026-11-12")[WX_UID]
    assert rewards_slot3["daily_login_reward"]["status"] == "claimed"
    assert rewards_slot3["daily_task"]["status"] == "already"
    assert rewards_slot3["login_streak_reward"]["status"] == "already"
    assert plugin.credentials.get(WX_UID)["role_app_id_verified"] is True

    # 4) 另一未核验 QQ 成员第一天遇业务层 300011 被拒，同轮第二任务立即停止，次日自动恢复常量回退并清理旧桶
    qq_owner = "990540099"
    qq_openid = "ABCDEF00000000000000000000000003"
    plugin.credentials.save(
        qq_owner,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + qq_owner},
        verified=True,
        consent_at="2026-11-11T21:20:00+08:00",
        team_id=71056,
        team_name="QQ独立小队",
        role={**ROLE, "game_open_id": qq_openid, "game_app_id": "99000000000000000003"},
        nickname="QQ成员",
        avatar="https://example.invalid/qq2.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=False,
    )
    client.calls.clear()
    client.role_responses.append({"ret": 300015, "msg": "get bind role list or recent role list failed"})
    client.responses.extend(
        [
            team_info_with_role(
                qq_owner,
                team_id=71056,
                game_gopenid="99000000000000000003",
                role_overrides={"game_open_id": qq_openid},
            ),
            full_quota(daily_remain=1),
            envelope({"ret": 300011, "msg": "no role"}),
        ]
    )
    multi_res = asyncio.run(
        plugin.activity.claim_one_owner(qq_owner, tasks=["daily_checkin", "paid_checkin"])
    )
    assert [row["status"] for row in multi_res["tasks"]] == [
        "no_role",
        "recent_role_unavailable",
    ]
    assert client.calls == [
        TEST_FLOW_MAP["team_info"],
        TEST_FLOW_MAP["quota"],
        TEST_FLOW_MAP["daily_checkin"],
    ]
    assert plugin.store.channel_appid_rejected(qq_owner, "2026-11-12") is True

    # 次日（2026-11-13）跨天后不再受前一日拒绝限制，且新记录自动清理旧日期桶
    day2 = datetime(2026, 11, 13, 9, 50, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, day2)
    assert plugin.store.channel_appid_rejected(qq_owner, "2026-11-13") is False
    client.calls.clear()
    client.role_responses.append({"ret": 300015, "msg": "get bind role list or recent role list failed"})
    client.responses.extend(
        [
            team_info_with_role(
                qq_owner,
                team_id=71056,
                game_gopenid="99000000000000000003",
                role_overrides={"game_open_id": qq_openid},
            ),
            quota(remain=1, qualified=1),
            envelope({"ret": 0, "msg": "领取成功"}),
            quota(remain=0, qualified=1),
        ]
    )
    day2_res = asyncio.run(
        plugin.activity.claim_one_owner(qq_owner, tasks=["daily_checkin"])
    )
    assert day2_res["status"] == "claimed"
    plugin.store.record_channel_appid_rejected("990540100", "2026-11-13")
    assert "2026-11-12" not in plugin.store.state["channel_appid_rejected"]


def test_registered_team_constant_fallback_50003_on_early_reward_populates_remaining_flows_and_continues_batch(
    tmp_path, monkeypatch
):
    """M1 回归：已登记小队、成员走渠道常量回退、成行礼（或低档）首次被 50003 拒绝且后续还有档位待领时：
    - 不抛 KeyError；被拒成员 outcomes / rewards 覆盖全部目标 flow（首项 failed，未发出的后续项均为 recent_role_unavailable）；
    - 同批其他队员的小队奖励与随后的个人路径领取照常执行，不被中断；
    - 管理页多档位代领与独立成员多档位领取遇到同类停试同样补齐未执行项结果且文案明确；
    - 同日后续时刻该成员不再用渠道常量重试。
    """
    module, plugin, context = setup(tmp_path)
    client = attach_client(plugin)
    bot = context.get_platform_inst("aiocqhttp").bot
    plugin.store.update_settings(
        {
            "auto_team_rewards": True,
            "reminder_times": ["10:00", "17:00", "21:00"],
        }
    )

    wx_openid = "oFICTITIOUS00000000000000001"
    wx_gopenid = "99000000000000000001"
    wx_role = {**ROLE, "role_id": "9900001", "game_open_id": wx_openid}
    qq_mate = "990540201"
    qq_mate_openid = "ABCDEF00000000000000000000000001"
    qq_mate_role = {**ROLE, "role_id": "8800201", "game_open_id": qq_mate_openid}
    personal_qq_openid = "ABCDEF00000000000000000000000002"
    personal_role = {**ROLE, "role_id": "8800202", "game_open_id": personal_qq_openid}

    bot.members.extend(
        [
            {"user_id": int(MEMBER_IN_GROUP), "nickname": "虚构甲QQ", "card": "虚构甲QQ"},
            {"user_id": int(qq_mate), "nickname": "队友乙", "card": "队友乙"},
            {"user_id": int(PERSONAL_OWNER), "nickname": "独立丙", "card": "独立丙"},
        ]
    )

    def two_member_team_info(self_uid: str) -> dict:
        mates = []
        for idx, (uid, name, r_info, gopenid) in enumerate(
            (
                (WX_UID, "虚构甲", wx_role, wx_gopenid),
                (qq_mate, "队友乙", qq_mate_role, "9900000000000000001"),
            ),
            start=1,
        ):
            mates.append(
                {
                    "Member_id": 600 + idx,
                    "uid": uid,
                    "name": name,
                    "leader": 1 if idx == 1 else 0,
                    "self": 1 if uid == self_uid else 0,
                    "created_at": "2026-11-01T23:00:00+08:00",
                    "avatar": "https://example.invalid/avatar.jpg",
                    "roleName": r_info["role_name"],
                    "roleId": r_info["role_id"],
                    "partitionName": r_info["partition_name"],
                    "partitionId": r_info["partition_id"],
                    "areaId": r_info["area_id"],
                    "platId": r_info["plat_id"],
                    "device": r_info["device"],
                    "gameOpenid": r_info["game_open_id"],
                    "gameGopenid": gopenid,
                }
            )
        return envelope(
            {
                "ret": 0,
                "status": 0,
                "data": {
                    "exist": 1,
                    "team_id": 71060,
                    "team_name": "已登记双人小队",
                    "team_mates": mates,
                },
            }
        )

    def team_reward_quota(
        *,
        daily_remain: int = 0,
        gift_remain: int = 1,
        tier10_remain: int = 1,
        tier50_remain: int = 1,
    ) -> dict:
        return envelope(
            {
                "ret": 0,
                "holdList": {
                    str(TEST_FLOW_MAP["daily_checkin"]): {
                        "remain": daily_remain,
                        "giftQualified": 1,
                    },
                    str(TEST_FLOW_MAP["team_gift"]): {
                        "remain": gift_remain,
                        "giftQualified": 1,
                    },
                    str(TEST_FLOW_MAP["team_points_10"]): {
                        "remain": tier10_remain,
                        "giftQualified": 1,
                    },
                    str(TEST_FLOW_MAP["team_points_50"]): {
                        "remain": tier50_remain,
                        "giftQualified": 1,
                    },
                },
            }
        )

    # 微信成员（未核验，走渠道常量回退）、已核验同队 QQ 成员、已核验独立成员
    plugin.credentials.save(
        WX_UID,
        {
            "T-OPENID": "oLoginOpenid0000000000000060",
            "T-APPID": "wxfa0c35392d06b82f",
            "T-ACCESS-TOKEN": "SYNTHETIC_WX_TOKEN_M1",
            "T-ACCOUNT-TYPE": "wx",
        },
        verified=True,
        consent_at="2026-11-11T21:00:00+08:00",
        initiator_qq=MEMBER_IN_GROUP,
        team_id=71060,
        team_name="已登记双人小队",
        role={**wx_role, "game_app_id": wx_gopenid},
        nickname="虚构甲",
        avatar="https://example.invalid/wx.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=False,
    )
    plugin.credentials.save(
        qq_mate,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + qq_mate},
        verified=True,
        consent_at="2026-11-11T21:01:00+08:00",
        team_id=71060,
        team_name="已登记双人小队",
        role={**qq_mate_role, "game_app_id": GAME_CHANNEL_APP_IDS["qq"]},
        nickname="队友乙",
        avatar="https://example.invalid/qq.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=True,
    )
    plugin.credentials.save(
        PERSONAL_OWNER,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + PERSONAL_OWNER},
        verified=True,
        consent_at="2026-11-11T21:02:00+08:00",
        team_id=71061,
        team_name="独立小队",
        role={**personal_role, "game_app_id": GAME_CHANNEL_APP_IDS["qq"]},
        nickname="独立丙",
        avatar="https://example.invalid/p.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=True,
    )

    # 13 日 09:50 建队（总分 60 -> 成行礼 522113、10 分档 522116、50 分档 522117 均已达标）
    slot1 = datetime(2026, 11, 13, 9, 50, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, slot1)
    client.responses.extend(
        [
            two_member_team_info(qq_mate),
            envelope(
                {
                    "ret": 0,
                    "status": 0,
                    "points": "30,30",
                    "totalPoint": 60,
                    "errCode": 0,
                }
            ),
        ]
    )
    consume(plugin.cmd_create_team(group_event(sender=qq_mate, text="超核小队 建队")))
    team_id = plugin.store.teams()[0]["team_id"]

    # 1) 直接核验 claim_team_rewards 返回合同：WX_UID 成行礼首次 50003 被拒 -> 10/50 档补 recent_role_unavailable，qq_mate 正常领完
    client.calls.clear()
    client.role_responses.extend(
        [
            {"ret": 300015, "msg": "get bind role list or recent role list failed"},
            {"ret": 0, "roles": [{**qq_mate_role, "game_app_id": GAME_CHANNEL_APP_IDS["qq"]}]},
        ]
    )
    client.responses.extend(
        [
            # WX_UID: 522109 -> 521971 -> 522113(50003) -> 立即 break，不再发 522116/522117
            two_member_team_info(WX_UID),
            team_reward_quota(gift_remain=1, tier10_remain=1, tier50_remain=1),
            {"ret": 50003, "msg": "missing or invalid role", "data": {"ret": -1}},
            # qq_mate: 522109 -> 521971 -> 522113(0) -> 522116(0) -> 522117(0) -> 复查 521971
            two_member_team_info(qq_mate),
            team_reward_quota(gift_remain=1, tier10_remain=1, tier50_remain=1),
            envelope({"ret": 0, "msg": "ok"}),
            envelope({"ret": 0, "msg": "ok"}),
            envelope({"ret": 0, "msg": "ok"}),
            team_reward_quota(gift_remain=0, tier10_remain=0, tier50_remain=0),
        ]
    )
    reward_rows = asyncio.run(plugin.activity.claim_team_rewards(team_id))
    by_owner = {row["owner_qq"]: row for row in reward_rows}
    assert by_owner[WX_UID]["rewards"] == {
        "gift": "failed",
        "10": "recent_role_unavailable",
        "50": "recent_role_unavailable",
    }
    assert by_owner[WX_UID]["status"] == "recent_role_unavailable"
    assert by_owner[qq_mate]["rewards"] == {
        "gift": "claimed",
        "10": "claimed",
        "50": "claimed",
    }
    assert by_owner[qq_mate]["status"] == "claimed"
    assert plugin.store.channel_appid_rejected(WX_UID, "2026-11-13") is True
    assert plugin.credentials.get(WX_UID)["role_app_id_verified"] is False
    assert plugin.credentials.get(WX_UID)["role"]["game_app_id"] == wx_gopenid

    # 2) 端到端验证整批调度 _run_claims：清除当天拒绝账以模拟 16:50 批次中首次在小队低档奖励被 50003 拒绝，
    # 验证同批第二名队员和随后的个人路径（PERSONAL_OWNER）完整执行，且 20:50 同日后续时刻不再用常量重试。
    plugin.store.state["channel_appid_rejected"].clear()
    slot2 = datetime(2026, 11, 13, 16, 50, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, slot2)
    client.calls.clear()
    context.sent.clear()
    client.role_responses.extend(
        [
            # _run_team_claims: WX_UID(300015->常量但今日已签 remain=0), qq_mate(ret=0, remain=0)
            {"ret": 300015, "msg": "get bind role list or recent role list failed"},
            {"ret": 0, "roles": [{**qq_mate_role, "game_app_id": GAME_CHANNEL_APP_IDS["qq"]}]},
            # _run_team_rewards: WX_UID(300015->常量，成行礼已领，10分档 50003 被拒，50分档跳过), qq_mate(ret=0)
            {"ret": 300015, "msg": "get bind role list or recent role list failed"},
            {"ret": 0, "roles": [{**qq_mate_role, "game_app_id": GAME_CHANNEL_APP_IDS["qq"]}]},
            # _run_personal_claims: PERSONAL_OWNER(ret=0 -> 正常签到成功)
            {"ret": 0, "roles": [{**personal_role, "game_app_id": GAME_CHANNEL_APP_IDS["qq"]}]},
        ]
    )
    client.responses.extend(
        [
            # _run_team_claims
            two_member_team_info(WX_UID),
            team_reward_quota(daily_remain=0, gift_remain=0, tier10_remain=1, tier50_remain=1),
            two_member_team_info(qq_mate),
            team_reward_quota(daily_remain=0, gift_remain=0, tier10_remain=0, tier50_remain=0),
            # _run_team_rewards: WX_UID 在 10 分档 522116 首次遇到 50003，后面还有 50 分档 522117 待领
            two_member_team_info(WX_UID),
            team_reward_quota(daily_remain=0, gift_remain=0, tier10_remain=1, tier50_remain=1),
            {"ret": 50003, "msg": "invalid role", "data": {"ret": -1}},
            # _run_team_rewards: qq_mate 紧接着执行不受中断
            two_member_team_info(qq_mate),
            team_reward_quota(daily_remain=0, gift_remain=0, tier10_remain=0, tier50_remain=0),
            # _run_personal_claims: PERSONAL_OWNER 每日签到 + 小队成行礼已领 + 档位查询(0分) 完整执行
            team_info_with_role(
                PERSONAL_OWNER,
                team_id=71061,
                role_overrides=personal_role,
            ),
            team_reward_quota(daily_remain=1, gift_remain=0, tier10_remain=1, tier50_remain=1),
            envelope({"ret": 0, "msg": "领取成功"}),
            team_reward_quota(daily_remain=0, gift_remain=0, tier10_remain=1, tier50_remain=1),
            team_points_payload(0),
        ]
    )
    asyncio.run(plugin._run_claims())

    # 522117 未被下发给 WX_UID；同批小队 reward_slots 已记账；个人领取已成功完成
    assert TEST_FLOW_MAP["team_points_50"] not in client.calls
    assert "16:50" in plugin.store.day_record(team_id, "2026-11-13")["reward_slots"]
    assert (
        plugin.store.owner_claims_today("2026-11-13")[PERSONAL_OWNER]["status"]
        == "claimed"
    )
    assert plugin.store.channel_appid_rejected(WX_UID, "2026-11-13") is True

    # 3) 同日后续时刻 20:50：WX_UID 再次遇到 300015 时，签到与小队奖励均不再启用常量回退（不发 521971 或任何写接口）
    slot3 = datetime(2026, 11, 13, 20, 50, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, slot3)
    client.calls.clear()
    client.request_bodies.clear()
    client.role_responses.extend(
        [
            {"ret": 300015, "msg": "get bind role list or recent role list failed"},
            {"ret": 0, "roles": [{**qq_mate_role, "game_app_id": GAME_CHANNEL_APP_IDS["qq"]}]},
            {"ret": 300015, "msg": "get bind role list or recent role list failed"},
            {"ret": 0, "roles": [{**qq_mate_role, "game_app_id": GAME_CHANNEL_APP_IDS["qq"]}]},
            {"ret": 0, "roles": [{**personal_role, "game_app_id": GAME_CHANNEL_APP_IDS["qq"]}]},
        ]
    )
    client.responses.extend(
        [
            # _run_team_claims: WX_UID 仅读 522109 后因当天已被拒停止；qq_mate 正常读 522109+521971
            two_member_team_info(WX_UID),
            two_member_team_info(qq_mate),
            team_reward_quota(daily_remain=0, gift_remain=0, tier10_remain=0, tier50_remain=0),
            # _run_team_rewards: WX_UID 仅读 522109 后停止；qq_mate 正常读 522109+521971
            two_member_team_info(WX_UID),
            two_member_team_info(qq_mate),
            team_reward_quota(daily_remain=0, gift_remain=0, tier10_remain=0, tier50_remain=0),
            # _run_personal_claims: PERSONAL_OWNER 今日已签
            team_info_with_role(
                PERSONAL_OWNER,
                team_id=71061,
                role_overrides=personal_role,
            ),
            team_reward_quota(daily_remain=0, gift_remain=0, tier10_remain=1, tier50_remain=1),
            team_points_payload(0),
        ]
    )
    asyncio.run(plugin._run_claims())
    wx_called_flows = [
        body["flow_id"]
        for body in client.request_bodies
        if body["role"].get("game_app_id") == GAME_CHANNEL_APP_IDS["wx"]
    ]
    assert wx_called_flows == []
    assert (
        plugin.store.day_record(team_id, "2026-11-13")["claims"]["601"]["status"]
        == "recent_role_unavailable"
    )

    # 4) 管理页对被拒成员手动勾选多档位任务（如先清除拒绝账、在 team_point_tiers 首档被 50003 拒绝）：
    # 未执行档位补记 recent_role_unavailable，且面板返回被拒原因文案
    plugin.store.state["channel_appid_rejected"].clear()
    client.role_responses.append(
        {"ret": 300015, "msg": "get bind role list or recent role list failed"}
    )
    client.responses.extend(
        [
            two_member_team_info(WX_UID),
            team_reward_quota(daily_remain=0, gift_remain=0, tier10_remain=1, tier50_remain=1),
            {"ret": 50003, "msg": "invalid role", "data": {"ret": -1}},
        ]
    )
    kind, panel_data = panel_call(
        module,
        plugin,
        "panel_claim_member",
        args=(team_id,),
        body={"member_id": "601", "tasks": ["team_point_tiers", "daily_checkin"]},
    )
    assert kind == "json"
    assert panel_data["results"] == [
        {
            "task": "team_point_tiers",
            "status": "failed",
            "message": CHANNEL_APPID_REJECTED_REWARD_MESSAGES["failed"],
        },
        {
            "task": "daily_checkin",
            "status": "recent_role_unavailable",
            "message": CHANNEL_APPID_REJECTED_REWARD_MESSAGES["recent_role_unavailable"],
        },
    ]

    # 5) 独立成员路径 claim_one_owner 在多档位奖励首档被 50003 拒绝时，result["rewards"] 也补齐后续档位为 recent_role_unavailable
    plugin.store.state["channel_appid_rejected"].clear()
    client.role_responses.append(
        {"ret": 300015, "msg": "get bind role list or recent role list failed"}
    )
    client.responses.extend(
        [
            two_member_team_info(WX_UID),
            team_reward_quota(daily_remain=0, gift_remain=0, tier10_remain=1, tier50_remain=1),
            envelope(
                {
                    "ret": 0,
                    "status": 0,
                    "points": "30,30",
                    "totalPoint": 60,
                    "errCode": 0,
                }
            ),
            {"ret": 50003, "msg": "invalid role", "data": {"ret": -1}},
        ]
    )
    personal_multi = asyncio.run(
        plugin.activity.claim_one_owner(WX_UID, tasks=["team_point_tiers"])
    )
    assert personal_multi["rewards"] == {
        "10": "failed",
        "50": "recent_role_unavailable",
    }
    assert personal_multi["tasks"][0]["status"] == "failed"


def test_appid_rejection_identifier_tightened_excludes_unconfirmed_300015_300020_and_vague_keywords(
    tmp_path, monkeypatch
):
    """O1 回归：
    - 领取接口返回业务码 300015 / 300020 附空文案或普通业务文案时，不判为 app ID 拒绝，沿用原有 ineligible 业务分类，不触发当天常量停试；
    - 单独宽泛词（如 appid、角色信息）不误判为拒绝；
    - 已有角色拒绝证据的 50003、300011 及明确指向角色/应用 ID 无效的文案仍判为拒绝；
    - 40006 未登录/已领/不满足条件及 7001 凭证失效保持原有分支不变。
    """
    # 1) 纯函数边界核对
    for biz_code in (300015, 300020):
        for msg in ("", "抱歉，当前暂不满足活动条件", "系统繁忙，请稍后再试", "角色信息已同步", "appid=1488 活动未开启"):
            payload = envelope({"ret": biz_code, "msg": msg})
            assert claim_outcome(payload, flow_id=522116, daily_flow_id=522114) == "ineligible"
            assert is_appid_rejection_payload(payload) is False

    # 外层 300015 / 300020 带普通文案同样不凭数字判为 app ID 拒绝
    for outer_code in (300015, 300020):
        outer_payload = {"ret": outer_code, "msg": "activity busy", "data": {}}
        assert claim_outcome(outer_payload, flow_id=522114, daily_flow_id=522114) == "failed"
        assert is_appid_rejection_payload(outer_payload) is False

    # 40006 与 7001 现有门禁分支保持不变
    for msg, expected_status in (
        ("请登录游戏后再来", "not_logged_in"),
        ("很抱歉，领取次数已用完", "already"),
        ("尚未满足条件", "ineligible"),
        ("抱歉，仅限超核玩家才可参与", "not_supercore"),
    ):
        p_40006 = envelope({"ret": 40006, "msg": msg})
        assert claim_outcome(p_40006, flow_id=521976, daily_flow_id=522114) == expected_status
        assert is_appid_rejection_payload(p_40006) is False
    p_7001 = {"ret": 7001, "msg": "invalid appid token", "data": {}}
    assert claim_outcome(p_7001, flow_id=522114, daily_flow_id=522114) == "invalid_credential"
    assert is_appid_rejection_payload(p_7001) is False

    # 宽泛词（单独包含 appid / 角色信息）不误判
    for non_reject_msg in (
        "查询角色信息超时，请稍后重试",
        "获取角色信息失败，网络波动",
        "current appid activity limit reached",
        "check game_app_id quota timeout",
    ):
        p_vague = envelope({"ret": -3001, "msg": non_reject_msg})
        assert is_appid_rejection_payload(p_vague) is False

    # 明确角色/应用 ID 拒绝码与明确拒绝文案仍返回 True
    for reject_payload in (
        {"ret": 50003, "msg": "", "data": {"ret": -1}},
        envelope({"ret": 300011, "msg": ""}),
        envelope({"ret": -1, "msg": "角色不存在"}),
        envelope({"ret": -1, "msg": "角色信息无效"}),
        envelope({"ret": -1, "msg": "应用ID无效"}),
        envelope({"ret": -1, "msg": "invalid role"}),
        envelope({"ret": -1, "msg": "invalid appid"}),
        envelope({"ret": -1, "msg": "game_app_id invalid"}),
    ):
        assert is_appid_rejection_payload(reject_payload) is True

    # 2) 真实领取链路核对：常量回退下收到业务码 300015 / 300020 附普通文案时，保持 ineligible 分类且不记当天常量拒绝
    module, plugin, _ = setup(tmp_path)
    client = attach_client(plugin)
    freeze_clock(
        module, plugin, monkeypatch, datetime(2026, 11, 13, 10, 0, tzinfo=module.timeutil.TZ)
    )
    wx_openid = "oFICTITIOUS00000000000000001"
    wx_gopenid = "99000000000000000001"
    plugin.credentials.save(
        WX_UID,
        {
            "T-OPENID": "oLoginOpenid0000000000000061",
            "T-APPID": "wxfa0c35392d06b82f",
            "T-ACCESS-TOKEN": "SYNTHETIC_WX_TOKEN_O1",
            "T-ACCOUNT-TYPE": "wx",
        },
        verified=True,
        consent_at="2026-11-11T21:00:00+08:00",
        initiator_qq=PERSONAL_OWNER,
        team_id=71062,
        team_name="独立微信小队",
        role={**ROLE, "game_open_id": wx_openid, "game_app_id": wx_gopenid},
        nickname="虚构甲",
        avatar="https://example.invalid/wx.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
        role_app_id_verified=False,
    )

    client.role_responses.append(
        {"ret": 300015, "msg": "get bind role list or recent role list failed"}
    )
    client.responses.extend(
        [
            team_info_with_role(
                WX_UID,
                team_id=71062,
                game_gopenid=wx_gopenid,
                role_overrides={"game_open_id": wx_openid},
            ),
            full_quota(daily_remain=1, login_reward_remain=1),
            envelope({"ret": 300015, "msg": "暂未满足领取条件"}),
            envelope({"ret": 300020, "msg": "当前不可领取"}),
        ]
    )
    res = asyncio.run(
        plugin.activity.claim_one_owner(
            WX_UID, tasks=["daily_login_reward", "paid_checkin"]
        )
    )
    assert [row["status"] for row in res["tasks"]] == ["ineligible", "ineligible"]
    assert plugin.store.channel_appid_rejected(WX_UID, "2026-11-13") is False
    # 普通资格不足是暂态：同日后续时刻资格改善后应重新核对并领取。
    freeze_clock(
        module, plugin, monkeypatch, datetime(2026, 11, 13, 16, 51, tzinfo=module.timeutil.TZ)
    )
    paid_done = json.loads(full_quota(daily_remain=1, login_reward_remain=0)["data"])
    paid_done["holdList"][str(TEST_FLOW_MAP["paid_checkin"])]["remain"] = 0
    client.role_responses.append(
        {"ret": 300015, "msg": "get bind role list or recent role list failed"}
    )
    client.responses.extend([
        team_info_with_role(
            WX_UID, team_id=71062, game_gopenid=wx_gopenid,
            role_overrides={"game_open_id": wx_openid},
        ),
        full_quota(daily_remain=1, login_reward_remain=1),
        envelope({"ret": 0}), full_quota(daily_remain=1, login_reward_remain=0),
        envelope({"ret": 0}), envelope(paid_done),
    ])
    retried = asyncio.run(
        plugin.activity.claim_one_owner(WX_UID, tasks=["daily_login_reward", "paid_checkin"])
    )
    assert [row["status"] for row in retried["tasks"]] == ["claimed", "claimed"]
    assert client.calls.count(TEST_FLOW_MAP["daily_login_reward"]) == 2
    assert client.calls.count(TEST_FLOW_MAP["paid_checkin"]) == 2
    assert plugin.store.channel_appid_rejected(WX_UID, "2026-11-13") is False
