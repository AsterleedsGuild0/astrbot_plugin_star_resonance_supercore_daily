"""Issue #14（修订：按人区分）：未在已绑定群登记小队的凭证所有者按个人路径自动领取。

覆盖 #14 修订版全部验收标准及审查发现的 M1/M2/M3 回归用例。
全部使用合成数据与合成 HTTP 响应，不触达真实账号、真实凭证或线上接口。
"""

from __future__ import annotations

import asyncio
import importlib
import json
from datetime import datetime

import pytest

from conftest import TEST_FLOW_MAP
from test_plugin_smoke import (
    FAKE_PLATFORM,
    FakeEvent,
    consume,
    load_plugin,
    panel_call,
)

GROUP = "123456"
OTHER_GROUP = "222222"
UNBOUND_GROUP = "654321"
MEMBER_IN_GROUP = "990111001"
PERSONAL_OWNER = "990111002"
STRANGER_QQ = "990111999"

HEADERS = {
    "T-OPENID": "SYNTHETIC_OPENID_NEVER_VALID",
    "T-APPID": "101813972",
    "T-ACCESS-TOKEN": "SYNTHETIC_ACCESS_TOKEN_NEVER_VALID",
    "T-ACCOUNT-TYPE": "qc",
}
ROLE = {
    "partition_name": "RmljdGlvbmFsQXJlYQ==",
    "partition_id": 1001,
    "role_name": "SYNTHETIC_ROLE_NOT_FOR_PERSISTENCE",
    "role_id": "317823",
    "game_open_id": "SYNTHETIC_GAME_OPEN_ID",
    "game_app_id": "1112123139",
    "device": "android",
    "area_id": 1001,
    "plat_id": 1,
    "flag": 0,
}


def envelope(business: dict) -> dict:
    return {"ret": 0, "msg": "", "data": json.dumps(business)}


def team_info(owner: str = PERSONAL_OWNER, *, team_id: int = 71001) -> dict:
    """522109：本人所在的服务器小队，含一条 self=1 的本人记录。"""
    return envelope(
        {
            "ret": 0,
            "status": 0,
            "data": {
                "exist": 1,
                "team_id": team_id,
                "team_name": "虚构服务器小队",
                "team_mates": [
                    {
                        "Member_id": 401,
                        "uid": owner,
                        "name": "虚构昵称",
                        "leader": 1,
                        "self": 1,
                        "created_at": "2026-11-01T23:00:00+08:00",
                        "avatar": "https://example.invalid/avatar.jpg",
                        "roleName": ROLE["role_name"],
                        "roleId": ROLE["role_id"],
                        "partitionName": ROLE["partition_name"],
                        "partitionId": ROLE["partition_id"],
                        "areaId": ROLE["area_id"],
                        "platId": ROLE["plat_id"],
                        "device": ROLE["device"],
                        "gameOpenid": ROLE["game_open_id"],
                        "gameGopenid": ROLE["game_app_id"],
                    }
                ],
            },
        }
    )


def team_points_payload(points: int = 12) -> dict:
    return envelope(
        {
            "ret": 0,
            "status": 0,
            "points": str(points),
            "totalPoint": points,
        }
    )


def quota(remain: int = 1, *, qualified: int = 1) -> dict:
    return envelope(
        {
            "ret": 0,
            "holdList": {
                str(TEST_FLOW_MAP["daily_checkin"]): {
                    "remain": remain,
                    "giftQualified": qualified,
                },
                str(TEST_FLOW_MAP["team_gift"]): {
                    "remain": 0,
                    "giftQualified": 1,
                },
                str(TEST_FLOW_MAP["team_points_10"]): {
                    "remain": 0,
                    "giftQualified": 1,
                },
            },
        }
    )


class FakeClient:
    """按调用顺序返回预设响应；GetRecentRoleList 角色核对单独计数。"""

    def __init__(self) -> None:
        self.responses: list = []
        self.calls: list[int] = []
        self.role_calls = 0

    def post(self, url, **kwargs):
        if url.endswith("/GetRecentRoleList"):
            self.role_calls += 1
            return _Response({"ret": 0, "roles": [ROLE]})
        self.calls.append(kwargs["json"]["flow_id"])
        if not self.responses:
            raise AssertionError(f"unexpected synthetic request: {kwargs['json']}")
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            return _Response(item)
        return _Response(item)


class _Response:
    def __init__(self, payload):
        self.payload = payload
        self.status = 200

    async def __aenter__(self):
        await asyncio.sleep(0)
        if isinstance(self.payload, BaseException):
            raise self.payload
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self, **kwargs):
        if isinstance(self.payload, BaseException):
            raise self.payload
        return self.payload


def setup(tmp_path, *, bindings: list | None = None):
    module, plugin, context = load_plugin(tmp_path)
    context.get_platform_inst("aiocqhttp").bot.members.extend(
        [
            {"user_id": int(MEMBER_IN_GROUP), "nickname": "成员甲", "card": "成员甲"},
            {"user_id": int(PERSONAL_OWNER), "nickname": "成员乙", "card": "成员乙"},
        ]
    )
    plugin.client = FakeClient()
    plugin.activity.client = plugin.client
    rows = (
        bindings
        if bindings is not None
        else [{"platform_id": "aiocqhttp", "group_id": GROUP}]
    )
    # #14 fixtures isolate routing/daily failures; #42 covers the expanded scope.
    plugin.store.update_settings({"bindings": rows, "auto_team_rewards": False})
    return module, plugin, context


def store_module(module):
    return importlib.import_module(module.__package__ + ".core.store")


def save_credential(
    plugin,
    owner: str = PERSONAL_OWNER,
    *,
    origin: str | None = GROUP,
    origin_platform: str | None = "aiocqhttp",
    team_id=71001,
    initiator_qq: str | None = None,
):
    plugin.credentials.save(
        owner,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + owner},
        verified=True,
        consent_at="2026-11-02T08:00:00+08:00",
        team_id=team_id,
        team_name="虚构服务器小队",
        initiator_qq=initiator_qq,
        role=ROLE,
        nickname="虚构昵称",
        avatar="https://example.invalid/avatar.jpg",
        origin_platform_id=origin_platform if origin else None,
        origin_group_id=origin,
    )


def group_event(
    sender: str = PERSONAL_OWNER,
    text: str = "",
    group_id: str = GROUP,
    admin: bool = False,
):
    return FakeEvent(sender=sender, group_id=group_id, text=text, admin=admin)


def run_claims(plugin, *, day: int = 2, hhmm: str = "09:50"):
    module = __import__(plugin.__class__.__module__, fromlist=["x"])
    fixed = datetime(2026, 11, day, int(hhmm[:2]), int(hhmm[3:]), tzinfo=module.timeutil.TZ)
    original_now = module.timeutil.now
    original_store_clock = plugin.store._clock
    original_activity_clock = plugin.activity.clock
    module.timeutil.now = lambda: fixed
    plugin.store._clock = lambda: fixed
    plugin.activity.clock = lambda: fixed
    try:
        asyncio.run(plugin._run_claims())
    finally:
        module.timeutil.now = original_now
        plugin.store._clock = original_store_clock
        plugin.activity.clock = original_activity_clock


# ---------------- 验收 1：同群小队成员照常提醒，未登记小队所有者静默领取 ----------------


@pytest.mark.parametrize("signed_before_reminder", [False, True])
def test_same_group_team_members_get_reminders_while_unregistered_owner_is_claimed_silently(
    tmp_path, monkeypatch, signed_before_reminder,
):
    module, plugin, context = setup(tmp_path)
    plugin.store.update_settings(
        {
            "reminder_times": ["10:00"],
            "auto_team_rewards": False,
        }
    )
    # 1001 在本群已登记小队（server_team_id=71001）；1002 在另一支未登记小队（team_id=82002）。
    save_credential(plugin, owner=MEMBER_IN_GROUP, origin=GROUP, team_id=71001)
    save_credential(plugin, owner=PERSONAL_OWNER, origin=GROUP, team_id=82002)

    plugin.client.responses.extend(
        [
            team_info(MEMBER_IN_GROUP, team_id=71001),
            team_points_payload(5),
        ]
    )
    consume(plugin.cmd_create_team(group_event(sender=MEMBER_IN_GROUP)))
    plugin.client.calls.clear()

    # 09:50 自动领取：
    # - 小队成员 1001 今天未登录游戏（pending，留给 10:00 提醒 @）；
    # - 个人路径所有者 1002 正常静默领取成功。
    plugin.client.responses.extend(
        [
            # 小队成员 1001：522109 + 521971（未登录游戏）
            team_info(MEMBER_IN_GROUP, team_id=71001),
            quota(1, qualified=0),
            # 个人所有者 1002：522109 + 521971 + 522114 + 521971
            team_info(PERSONAL_OWNER, team_id=82002),
            quota(1, qualified=1),
            envelope({"ret": 0}),
            quota(0, qualified=1),
        ]
    )
    run_claims(plugin, day=2, hhmm="09:50")

    assert context.sent == []
    assert (
        plugin.store.owner_claim(MEMBER_IN_GROUP, "09:50", day="2026-11-02")["status"]
        == "not_logged_in"
    )
    assert (
        plugin.store.owner_claim(PERSONAL_OWNER, "09:50", day="2026-11-02")["status"]
        == "claimed"
    )

    # 10:00 重新查询小队成员资格：未签时提醒本人，期间已签则不再提醒。
    fixed = datetime(2026, 11, 2, 10, 0, tzinfo=module.timeutil.TZ)
    monkeypatch.setattr(module.timeutil, "now", lambda: fixed)
    plugin.store._clock = lambda: fixed
    plugin.activity.clock = lambda: fixed
    plugin.client.responses.extend(
        [
            team_info(MEMBER_IN_GROUP, team_id=71001),
            team_points_payload(5),
            quota(0 if signed_before_reminder else 1, qualified=int(signed_before_reminder)),
        ]
    )
    asyncio.run(plugin._run_reminders())

    assert len(context.sent) == 1
    chain = context.sent[0][1].chain
    mentioned = [seg.qq for seg in chain if hasattr(seg, "qq")]
    assert mentioned == ([] if signed_before_reminder else [MEMBER_IN_GROUP])
    assert PERSONAL_OWNER not in mentioned


# ---------------- 验收 2：小队登记前后切换路径，同一时刻不重复请求 522114 ----------------


def test_switching_between_personal_and_team_paths_never_duplicates_522114(tmp_path):
    module, plugin, _ = setup(
        tmp_path,
        bindings=[
            {"platform_id": "aiocqhttp", "group_id": GROUP},
            {"platform_id": "aiocqhttp", "group_id": OTHER_GROUP},
        ],
    )
    plugin.store.update_settings(
        {
            "claim_time_source": "custom",
            "claim_times": ["09:50", "20:50"],
            "auto_team_rewards": False,
        }
    )
    # 私聊登录凭证（无 origin_group_id），所有者 1002 在已绑定群名单内。
    save_credential(plugin, owner=PERSONAL_OWNER, origin=None, team_id=71001)

    # 1) 09:50 尚未建队：走个人路径领取一次 522114。
    plugin.client.responses.extend(
        [
            team_info(PERSONAL_OWNER, team_id=71001),
            quota(1),
            envelope({"ret": 0}),
            quota(0),
        ]
    )
    run_claims(plugin, day=2, hhmm="09:50")
    assert plugin.client.calls.count(TEST_FLOW_MAP["daily_checkin"]) == 1

    # 2) 仍在 09:50 同一时刻：小队在群 GROUP 被登记，再次触发 _run_claims。
    #    小队路径与个人路径共用 claims[day][owner][slot]，不得再发第二次 522114（M2）。
    plugin.client.responses.extend(
        [
            team_info(PERSONAL_OWNER, team_id=71001),
            team_points_payload(10),
        ]
    )
    consume(plugin.cmd_create_team(group_event(sender=PERSONAL_OWNER, group_id=GROUP)))
    before_calls = list(plugin.client.calls)
    run_claims(plugin, day=2, hhmm="09:50")
    assert plugin.client.calls == before_calls
    assert plugin.client.calls.count(TEST_FLOW_MAP["daily_checkin"]) == 1

    # 3) 20:50 下一领取时刻：此时小队已登记，走小队路径；随后解绑 GROUP，同在 20:50 再跑一次，
    #    切换回个人路径（通过 OTHER_GROUP 成员身份），同样不得重复请求。
    plugin.client.responses.extend(
        [
            team_info(PERSONAL_OWNER, team_id=71001),
            quota(1),
            envelope({"ret": 0}),
            quota(0),
            # claim_daily 领成后触发 _refresh_team
            team_info(PERSONAL_OWNER, team_id=71001),
            team_points_payload(11),
        ]
    )
    run_claims(plugin, day=2, hhmm="20:50")
    assert plugin.client.calls.count(TEST_FLOW_MAP["daily_checkin"]) == 2

    # 解绑小队所在的 GROUP，使 71001 不再属于任何已绑定群的登记小队 → 切回个人路径。
    plugin.store.unbind_group("aiocqhttp", GROUP)
    calls_after_team = list(plugin.client.calls)
    run_claims(plugin, day=2, hhmm="20:50")
    assert plugin.client.calls == calls_after_team
    assert plugin.client.calls.count(TEST_FLOW_MAP["daily_checkin"]) == 2


# ---------------- 验收 3：领取时刻独立配置、5.1 时序与分类 ----------------


def test_claim_times_are_independent_and_validated(tmp_path):
    _, plugin, _ = setup(tmp_path)

    plugin.store.update_settings({"reminder_times": ["10:00"], "claim_before_minutes": 10})
    assert plugin._claim_times() == ["09:50"]

    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})
    plugin.store.update_settings({"reminder_times": []})
    assert plugin._claim_times() == ["09:50"]

    plugin.store.update_settings({"claim_times": []})
    assert plugin._claim_times() == []


def test_personal_claim_follows_5_1_sequence(tmp_path):
    _, plugin, _ = setup(tmp_path)
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})
    save_credential(plugin)
    plugin.client.responses.extend([team_info(), quota(1), envelope({"ret": 0}), quota(0)])

    run_claims(plugin)

    assert plugin.client.calls == [
        TEST_FLOW_MAP["team_info"],
        TEST_FLOW_MAP["quota"],
        TEST_FLOW_MAP["daily_checkin"],
        TEST_FLOW_MAP["quota"],
    ]
    assert plugin.client.role_calls == 1


@pytest.mark.parametrize(
    "payloads,expected,extra",
    [
        ([team_info(), quota(1), envelope({"ret": 40006}), quota(0)], "already", 4),
        ([team_info(), quota(0)], "already", 2),
        ([team_info(), quota(1, qualified=0)], "not_logged_in", 2),
        ([team_info(), quota(1), envelope({"ret": 0}), quota(1)], "unconfirmed", 4),
        ([team_info(), quota(1), envelope({"ret": 999999})], "failed", 3),
        ([team_info(), quota(1), OSError("synthetic network")], "failed", 3),
    ],
)
def test_personal_claim_result_classification(tmp_path, payloads, expected, extra):
    _, plugin, context = setup(tmp_path)
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})
    save_credential(plugin)
    plugin.client.responses.extend(payloads)

    run_claims(plugin)

    entry = plugin.store.owner_claim(PERSONAL_OWNER, "09:50", day="2026-11-02")
    assert entry["status"] == expected
    assert len(plugin.client.calls) == extra
    # 默认开启个人失败提醒：unconfirmed 与 failed 会 @ 本人一次，already 与 not_logged_in 保持静默。
    if expected in {"unconfirmed", "failed"}:
        assert len(context.sent) == 1
    else:
        assert context.sent == []


# ---------------- 验收 4：凭证失效默认 @ 一次（含 522114 写阶段 M1），其他失败按个人开关 ----------------


def test_invalid_credential_on_read_or_write_disables_and_mentions_once_by_default(
    tmp_path,
):
    _, plugin, context = setup(tmp_path)
    plugin.store.update_settings(
        {"claim_time_source": "custom", "claim_times": ["09:50", "16:50", "20:50"]}
    )

    # 1) 读阶段（522109）返回 7001：即使未开启失败提醒，默认也在投递群 @ 本人一次并停用凭证。
    save_credential(plugin, owner=PERSONAL_OWNER)
    plugin.client.responses.extend([{"ret": 7001, "data": {}}])
    run_claims(plugin, hhmm="09:50")

    entry = plugin.store.owner_claim(PERSONAL_OWNER, "09:50", day="2026-11-02")
    assert entry["status"] == "invalid_credential"
    assert plugin.credentials.usable(PERSONAL_OWNER) is None
    assert len(context.sent) == 1
    umo, msg = context.sent[0]
    assert umo == f"aiocqhttp:GroupMessage:{GROUP}"
    assert any(getattr(seg, "qq", None) == PERSONAL_OWNER for seg in msg.chain)
    assert any("活动凭证已失效" in getattr(seg, "text", "") for seg in msg.chain)

    # 凭证已停用，下一时刻 16:50 不再请求也不再重复 @。
    run_claims(plugin, hhmm="16:50")
    assert len(plugin.client.calls) == 1
    assert len(context.sent) == 1

    # 2) M1 回归：重新保存另一人 1001 的凭证，522109 与 521971 预检均通过，
    #    但 522114 写请求返回 7001 → 同样必须调用 mark_invalid 停用凭证并 @ 一次。
    context.sent.clear()
    save_credential(plugin, owner=MEMBER_IN_GROUP)
    before_used = plugin.credentials.get(MEMBER_IN_GROUP)["last_used_at"]
    plugin.client.responses.extend(
        [
            team_info(MEMBER_IN_GROUP),
            quota(1),
            {"ret": 7001, "data": {}},
        ]
    )
    run_claims(plugin, hhmm="20:50")

    entry2 = plugin.store.owner_claim(MEMBER_IN_GROUP, "20:50", day="2026-11-02")
    assert entry2["status"] == "invalid_credential"
    assert plugin.credentials.usable(MEMBER_IN_GROUP) is None
    assert plugin.credentials.get(MEMBER_IN_GROUP)["invalid"] is True
    assert plugin.credentials.get(MEMBER_IN_GROUP)["last_used_at"] == before_used
    assert len(context.sent) == 1
    assert any(getattr(seg, "qq", None) == MEMBER_IN_GROUP for seg in context.sent[0][1].chain)


def test_other_failures_only_mention_after_user_enables_command_and_deduplicate_per_kind(
    tmp_path,
):
    _, plugin, context = setup(tmp_path)
    plugin.store.update_settings(
        {
            "claim_time_source": "custom",
            "claim_times": ["09:50", "16:50", "20:50"],
        }
    )
    save_credential(plugin, owner=PERSONAL_OWNER)

    # 1) 默认开启：查看命令显示已开启；遇到「未登录游戏」不算失败、不 @ 人。
    view_on = consume(plugin.cmd_failure_notify(group_event(sender=PERSONAL_OWNER)))
    assert "已开启" in view_on[0].payload[1]

    plugin.client.responses.extend([team_info(), quota(1, qualified=0)])
    run_claims(plugin, day=2, hhmm="09:50")
    assert context.sent == []

    # 2) 非法参数返回用法提示；16:50 遇到请求失败（如 unconfirmed / failed）时 @ 本人一次。
    bad_arg = consume(
        plugin.cmd_failure_notify(group_event(sender=PERSONAL_OWNER), "随便")
    )
    assert "用法：" in bad_arg[0].payload[1]

    plugin.client.responses.extend([team_info(), quota(1), envelope({"ret": 0}), quota(1)])
    run_claims(plugin, day=2, hhmm="16:50")
    assert len(context.sent) == 1
    assert any(getattr(seg, "qq", None) == PERSONAL_OWNER for seg in context.sent[0][1].chain)
    assert any("尚未确认" in getattr(seg, "text", "") for seg in context.sent[0][1].chain)

    # 3) 20:50 同一天再次遇到同一种失败（unconfirmed）：不重复 @。
    plugin.client.responses.extend([team_info(), quota(1), envelope({"ret": 0}), quota(1)])
    run_claims(plugin, day=2, hhmm="20:50")
    assert len(context.sent) == 1

    # 4) 本人发送「超核通知 失败提醒 关」后恢复静默；再次「超核通知 失败提醒 开」可重新开启。
    turned_off = consume(
        plugin.cmd_failure_notify(group_event(sender=PERSONAL_OWNER), "关")
    )
    assert "已关闭" in turned_off[0].payload[1]
    plugin.client.responses.extend([OSError("synthetic network")])
    run_claims(plugin, day=3, hhmm="09:50")
    assert len(context.sent) == 1
    turned_on = consume(
        plugin.cmd_failure_notify(group_event(sender=PERSONAL_OWNER), "开")
    )
    assert "已开启" in turned_on[0].payload[1]


# ---------------- 验收 5：私聊登录与来源群前提校验（含 M3） ----------------


def test_private_login_not_in_any_bound_group_or_unbound_origin_never_claims(tmp_path):
    _, plugin, context = setup(tmp_path)
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})

    # 1) 私聊登录（origin=None），但 STRANGER_QQ 不在 FAKE_PLATFORM.bot.members（仅 42, 1001, 1002 在群内）→ 不领取。
    save_credential(plugin, owner=STRANGER_QQ, origin=None, team_id=91001)
    # 2) 群聊登录有来源群 UNBOUND_GROUP，但该群未绑定 → 不领取。
    save_credential(plugin, owner=MEMBER_IN_GROUP, origin=UNBOUND_GROUP, team_id=91002)

    run_claims(plugin, day=2, hhmm="09:50")
    assert plugin.client.calls == []
    assert context.sent == []

    # 3) 私聊登录（origin=None），PERSONAL_OWNER(1002) 是已绑定群 GROUP 的成员 → 正常领取，
    #    且失败提醒投递到第一个符合条件的已绑定群 GROUP。
    save_credential(plugin, owner=PERSONAL_OWNER, origin=None, team_id=91003)
    plugin.store.set_failure_notify("aiocqhttp", PERSONAL_OWNER, True)
    plugin.client.responses.extend([team_info(PERSONAL_OWNER, team_id=91003), quota(1), envelope({"ret": 999999})])

    run_claims(plugin, day=2, hhmm="09:50")
    assert plugin.client.calls == [
        TEST_FLOW_MAP["team_info"],
        TEST_FLOW_MAP["quota"],
        TEST_FLOW_MAP["daily_checkin"],
    ]
    assert len(context.sent) == 1
    assert context.sent[0][0] == f"aiocqhttp:GroupMessage:{GROUP}"


def test_half_origin_from_legacy_private_login_is_normalized_to_none(tmp_path):
    """M3 回归：只带 origin_platform_id、缺 origin_group_id 的记录归一为 (None, None)。"""
    _, plugin, _ = setup(tmp_path)
    save_credential(
        plugin,
        owner=PERSONAL_OWNER,
        origin=None,
        origin_platform="aiocqhttp",
        team_id=83001,
    )
    assert plugin.credentials.origin_of(PERSONAL_OWNER) == (None, None)


# ---------------- 验收 6：手动「超核 签到」按本群小队 / 个人凭证 / 提示登录分流 ----------------


def test_manual_claim_routes_by_team_then_personal_then_login_prompt(tmp_path):
    _, plugin, _ = setup(tmp_path)

    # 1) 既不在小队、也没有凭证 → 提示登录。
    no_cred = consume(plugin.cmd_claim(group_event(sender=PERSONAL_OWNER)))
    assert "登录" in no_cred[0].payload[1]
    assert plugin.client.calls == []

    # 2) 本群已登记 1001 的小队（71001），而 1002 不在该小队但有自己的可用凭证（代小号 STRANGER_QQ 发起）
    #    → 1002 发送「超核 签到」走个人路径，并记录真实所有者 STRANGER_QQ 的今日状态（覆盖 M2）。
    save_credential(plugin, owner=MEMBER_IN_GROUP, origin=GROUP, team_id=71001)
    save_credential(
        plugin,
        owner=STRANGER_QQ,
        initiator_qq=PERSONAL_OWNER,
        origin=GROUP,
        team_id=82002,
    )
    plugin.client.responses.extend(
        [team_info(MEMBER_IN_GROUP, team_id=71001), team_points_payload(6)]
    )
    consume(plugin.cmd_create_team(group_event(sender=MEMBER_IN_GROUP)))
    plugin.client.calls.clear()

    plugin.client.responses.extend(
        [
            team_info(STRANGER_QQ, team_id=82002),
            quota(1),
            envelope({"ret": 0}),
            quota(0),
        ]
    )
    personal_res = consume(plugin.cmd_claim(group_event(sender=PERSONAL_OWNER)))
    assert personal_res[0].payload == ("plain", "今日签到积分领取成功")
    _, ov = panel_call(
        __import__(plugin.__class__.__module__, fromlist=["x"]),
        plugin,
        "panel_overview",
    )
    assert ov["silent_claims"][STRANGER_QQ]["status"] == "claimed"


# ---------------- 验收 7：管理页凭证接口标注按个人领取与失败提醒状态 ----------------


def test_panel_credentials_marks_personal_owners_and_failure_notify(tmp_path):
    module, plugin, _ = setup(tmp_path)
    save_credential(plugin, owner=MEMBER_IN_GROUP, origin=GROUP, team_id=71001)
    save_credential(plugin, owner=PERSONAL_OWNER, origin=GROUP, team_id=82002)
    save_credential(plugin, owner=STRANGER_QQ, origin=None, team_id=93003)
    plugin.store.set_failure_notify("aiocqhttp", PERSONAL_OWNER, True)

    plugin.client.responses.extend(
        [team_info(MEMBER_IN_GROUP, team_id=71001), team_points_payload(6)]
    )
    consume(plugin.cmd_create_team(group_event(sender=MEMBER_IN_GROUP)))

    kind, data = panel_call(module, plugin, "panel_credentials")
    assert kind == "json"
    by_owner = {row["owner_qq"]: row for row in data["credentials"]}

    assert by_owner[MEMBER_IN_GROUP]["claim_mode"] == "team"
    assert by_owner[PERSONAL_OWNER]["claim_mode"] == "personal"
    assert by_owner[PERSONAL_OWNER]["delivery_group_id"] == GROUP
    assert by_owner[PERSONAL_OWNER]["delivery_group_name"] == "测试群"
    assert by_owner[PERSONAL_OWNER]["failure_notify"] is True
    assert by_owner[STRANGER_QQ]["claim_mode"] == "inactive"


# ---------------- 验收 8（Issue #34）：按个人领取者的失败提醒遵守个人时段，时段外不 @、进入时段后补发 ----------------


def test_personal_failure_notice_defers_outside_window_and_delivers_in_window_while_invalid_cred_ignores_window(
    tmp_path,
):
    module, plugin, context = setup(tmp_path)
    plugin.store.update_settings(
        {
            "reminder_times": ["10:00", "21:00"],
            "claim_time_source": "custom",
            "claim_times": ["09:50", "16:50", "20:50"],
            "auto_team_rewards": False,
        }
    )
    save_credential(plugin, owner=PERSONAL_OWNER, origin=GROUP, team_id=82002)
    save_credential(plugin, owner=MEMBER_IN_GROUP, origin=GROUP, team_id=82003)

    # PERSONAL_OWNER 与 MEMBER_IN_GROUP 均设置提醒时段 20:00-24:00，PERSONAL_OWNER 开启失败提醒
    consume(
        plugin.cmd_reminder_windows(
            group_event(sender=PERSONAL_OWNER, text="超核通知 提醒时段 20:00-24:00"),
            "20:00-24:00",
        )
    )
    consume(plugin.cmd_failure_notify(group_event(sender=PERSONAL_OWNER), "开"))
    consume(
        plugin.cmd_reminder_windows(
            group_event(sender=MEMBER_IN_GROUP, text="超核通知 提醒时段 20:00-24:00"),
            "20:00-24:00",
        )
    )

    # 1) 09:50 自动领取（均在 20:00-24:00 时段外）：
    #    - MEMBER_IN_GROUP 遇到 7001 凭证失效 → 时段外照常立即 @；
    #    - PERSONAL_OWNER 遇到 unconfirmed → 时段外不 @，且不记入 notices（notice_sent=False）。
    plugin.client.responses.extend(
        [
            {"ret": 7001, "data": {}},
            team_info(PERSONAL_OWNER, team_id=82002),
            quota(1),
            envelope({"ret": 0}),
            quota(1),
        ]
    )
    run_claims(plugin, day=2, hhmm="09:50")

    assert len(context.sent) == 1
    assert any(
        getattr(seg, "qq", None) == MEMBER_IN_GROUP for seg in context.sent[0][1].chain
    )
    assert not any(
        getattr(seg, "qq", None) == PERSONAL_OWNER for seg in context.sent[0][1].chain
    )
    assert (
        plugin.store.notice_sent(PERSONAL_OWNER, "unconfirmed", day="2026-11-02")
        is False
    )

    # 2) 10:00 提醒时刻仍在时段外：PERSONAL_OWNER 的未发失败提醒仍不补发
    context.sent.clear()
    t_morning = datetime(2026, 11, 2, 10, 0, tzinfo=module.timeutil.TZ)
    module.timeutil.now = lambda: t_morning
    plugin.store._clock = lambda: t_morning
    plugin.activity.clock = lambda: t_morning
    asyncio.run(plugin._run_reminders())
    assert context.sent == []
    assert (
        plugin.store.notice_sent(PERSONAL_OWNER, "unconfirmed", day="2026-11-02")
        is False
    )

    # 3) 20:50 自动领取（进入 20:00-24:00 时段内）：
    #    PERSONAL_OWNER 再次遇到 unconfirmed → 此时在时段内，立即发出 @ 提醒并记入 notices；
    #    随后 21:00 提醒时刻因已提醒过，不再重复补发。
    plugin.client.responses.extend(
        [
            team_info(PERSONAL_OWNER, team_id=82002),
            quota(1),
            envelope({"ret": 0}),
            quota(1),
        ]
    )
    run_claims(plugin, day=2, hhmm="20:50")
    assert len(context.sent) == 1
    assert any(
        getattr(seg, "qq", None) == PERSONAL_OWNER for seg in context.sent[0][1].chain
    )
    assert (
        plugin.store.notice_sent(PERSONAL_OWNER, "unconfirmed", day="2026-11-02")
        is True
    )

    context.sent.clear()
    t_night = datetime(2026, 11, 2, 21, 0, tzinfo=module.timeutil.TZ)
    module.timeutil.now = lambda: t_night
    plugin.store._clock = lambda: t_night
    plugin.activity.clock = lambda: t_night
    asyncio.run(plugin._run_reminders())
    assert context.sent == []

    # 4) 次日（11-03）：若仅在 09:50（时段外）执行过自动领取且失败，21:00 提醒时刻（时段内）无需再次跑 claim 也会自动补发！
    plugin.client.responses.extend(
        [
            team_info(PERSONAL_OWNER, team_id=82002),
            quota(1),
            envelope({"ret": 0}),
            quota(1),
        ]
    )
    run_claims(plugin, day=3, hhmm="09:50")
    assert context.sent == []
    assert (
        plugin.store.notice_sent(PERSONAL_OWNER, "unconfirmed", day="2026-11-03")
        is False
    )

    t_day3_night = datetime(2026, 11, 3, 21, 0, tzinfo=module.timeutil.TZ)
    module.timeutil.now = lambda: t_day3_night
    plugin.store._clock = lambda: t_day3_night
    plugin.activity.clock = lambda: t_day3_night
    asyncio.run(plugin._run_reminders())
    assert len(context.sent) == 1
    assert any(
        getattr(seg, "qq", None) == PERSONAL_OWNER for seg in context.sent[0][1].chain
    )
    assert (
        plugin.store.notice_sent(PERSONAL_OWNER, "unconfirmed", day="2026-11-03")
        is True
    )


def test_personal_40006_not_logged_in_retries_next_slot_and_mentions_once_within_window(
    tmp_path,
):
    """522114 返回 40006「请登录游戏后再来」时：个人路径记 not_logged_in、遵守提醒时段 @ 一次，下一领取时刻继续请求 522114。"""
    module, plugin, context = setup(tmp_path)
    plugin.store.update_settings(
        {
            "claim_time_source": "custom",
            "claim_times": ["09:50", "16:50", "20:50"],
            "auto_team_rewards": False,
        }
    )
    save_credential(plugin, owner=PERSONAL_OWNER, origin=GROUP, team_id=82002)
    consume(
        plugin.cmd_reminder_windows(
            group_event(sender=PERSONAL_OWNER, text="超核通知 提醒时段 16:00-24:00"),
            "16:00-24:00",
        )
    )
    consume(plugin.cmd_failure_notify(group_event(sender=PERSONAL_OWNER), "开"))

    real_40006 = envelope({"ret": 40006, "msg": "请登录游戏后再来"})

    # 1) 09:50（时段外）：521971 显示 giftQualified=1, remain=1，522114 返回 40006 请登录游戏后再来
    #    -> 记为 not_logged_in，时段外不发 @，不记 notice_sent
    plugin.client.responses.extend(
        [
            team_info(PERSONAL_OWNER, team_id=82002),
            quota(1, qualified=1),
            real_40006,
        ]
    )
    run_claims(plugin, day=7, hhmm="09:50")
    assert (
        plugin.store.owner_claim(PERSONAL_OWNER, "09:50", day="2026-11-07")["status"]
        == "not_logged_in"
    )
    assert context.sent == []
    assert (
        plugin.store.notice_sent(PERSONAL_OWNER, "not_logged_in", day="2026-11-07")
        is False
    )
    assert plugin.client.calls.count(TEST_FLOW_MAP["daily_checkin"]) == 1

    # 2) 16:50（进入 16:00-24:00 时段内）：再次请求 522114，仍返回 40006 请登录游戏后再来
    #    -> 记为 not_logged_in，未登录游戏不算失败、不发 @
    plugin.client.responses.extend(
        [
            team_info(PERSONAL_OWNER, team_id=82002),
            quota(1, qualified=1),
            real_40006,
        ]
    )
    run_claims(plugin, day=7, hhmm="16:50")
    assert (
        plugin.store.owner_claim(PERSONAL_OWNER, "16:50", day="2026-11-07")["status"]
        == "not_logged_in"
    )
    assert plugin.client.calls.count(TEST_FLOW_MAP["daily_checkin"]) == 2
    assert context.sent == []

    # 3) 20:50（同一天下一时刻）：仍未登录游戏时继续请求 522114，且不发 @
    plugin.client.responses.extend(
        [
            team_info(PERSONAL_OWNER, team_id=82002),
            quota(1, qualified=1),
            real_40006,
        ]
    )
    run_claims(plugin, day=7, hhmm="20:50")
    assert plugin.client.calls.count(TEST_FLOW_MAP["daily_checkin"]) == 3
    assert context.sent == []
