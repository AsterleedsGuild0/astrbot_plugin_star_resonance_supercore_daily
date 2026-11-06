"""Issue #14 极简模式：静默群只登录与自动领取，不建队不提醒。

覆盖 issue 的 7 条验收标准。全部使用合成数据与合成 HTTP 响应，
不触达真实账号、真实凭证或线上接口。
"""

from __future__ import annotations

import asyncio
import importlib
import json
from datetime import datetime

import pytest

from conftest import TEST_FLOW_MAP
from test_plugin_smoke import FakeEvent, consume, load_plugin, make_team, panel_call

TZ_DAY = datetime(2026, 11, 2, 10, 0)
GROUP = "123456"
OWNER = "990111001"
OTHER = "990111002"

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


# ---------------------------------------------------------------- 合成响应


def envelope(business: dict) -> dict:
    return {"ret": 0, "msg": "", "data": json.dumps(business)}


def team_info(owner: str = OWNER) -> dict:
    """522109：本人所在的服务器小队，含一条 self=1 的本人记录。"""
    return envelope(
        {
            "ret": 0,
            "status": 0,
            "data": {
                "exist": 1,
                "team_id": 71001,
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


def quota(remain: int = 1, *, qualified: int = 1) -> dict:
    return envelope(
        {
            "ret": 0,
            "holdList": {
                str(TEST_FLOW_MAP["daily_checkin"]): {
                    "remain": remain,
                    "giftQualified": qualified,
                }
            },
        }
    )


class FakeClient:
    """按调用顺序返回预设响应；522109 的角色刷新单独记录。"""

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
            raise AssertionError("unexpected synthetic request")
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


# ---------------------------------------------------------------- 环境


def setup(tmp_path, *, mode: str = "silent", bindings: list | None = None):
    module, plugin, context = load_plugin(tmp_path)
    plugin.client = FakeClient()
    plugin.activity.client = plugin.client
    rows = bindings if bindings is not None else [
        {"platform_id": "aiocqhttp", "group_id": GROUP, "mode": mode}
    ]
    plugin.store.update_settings({"bindings": rows})
    return module, plugin, context


def store_module(module):
    """插件以包名加载，异常类型必须取同一份模块，否则 pytest.raises 抓不到。"""
    return importlib.import_module(module.__package__ + ".core.store")


def save_credential(plugin, owner: str = OWNER, *, origin: str | None = GROUP, team_id=71001):
    plugin.credentials.save(
        owner,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + owner},
        verified=True,
        consent_at="2026-11-02T08:00:00+08:00",
        team_id=team_id,
        team_name="虚构服务器小队",
        role=ROLE,
        nickname="虚构昵称",
        avatar="https://example.invalid/avatar.jpg",
        origin_platform_id="aiocqhttp" if origin else None,
        origin_group_id=origin,
    )


def group_event(sender: str = OWNER, text: str = "", group_id: str = GROUP, admin=False):
    return FakeEvent(sender=sender, group_id=group_id, text=text, admin=admin)


def run_claims(plugin, *, day: int = 2, hhmm: str = "09:50"):
    """把时间固定在领取时刻上执行一次自动领取。"""
    module = __import__(plugin.__class__.__module__, fromlist=["x"])
    fixed = datetime(2026, 11, day, int(hhmm[:2]), int(hhmm[3:]))
    original = module.timeutil.now
    module.timeutil.now = lambda: fixed.replace(tzinfo=module.timeutil.TZ)
    try:
        asyncio.run(plugin._run_claims())
    finally:
        module.timeutil.now = original


# ------------------------------------------------ 验收 1：不发任何群消息


def test_silent_group_never_sends_reminder_or_congrats(tmp_path):
    module, plugin, context = setup(tmp_path, mode="silent")
    # 静默群即使存在小队，也不该被提醒任务覆盖。
    make_team(plugin)
    plugin.store.update_settings(
        {"bindings": [{"platform_id": "aiocqhttp", "group_id": GROUP, "mode": "silent"}]}
    )
    plugin.store.update_settings({"reminder_times": ["10:00"]})

    asyncio.run(plugin._run_reminders())
    assert context.sent == []

    # 提醒/总结/奖励类任务的下一时刻都为空：不注册即不触发。
    now = datetime(2026, 11, 2, 10, 0, tzinfo=module.timeutil.TZ)
    assert plugin._has_reminder_groups() is False
    assert plugin._reminder_group_bindings() == []
    for key in (
        "daily_task_time",
        "daily_login_reward_time",
        "login_streak_reward_time",
        "daily_spend_reward_time",
        "spend_streak_reward_time",
    ):
        assert plugin._next_optional_time(now, key) is None


def test_silent_auto_claim_never_sends_group_messages(tmp_path):
    module, plugin, context = setup(tmp_path, mode="silent")
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})
    save_credential(plugin)
    plugin.client.responses.extend([team_info(), quota(1), envelope({"ret": 0}), quota(0)])

    run_claims(plugin)

    assert context.sent == []
    entry = plugin.store.owner_claim(OWNER, "09:50", day="2026-11-02")
    assert entry["status"] == "claimed"


# ------------------------------------- 验收 2：领取时刻独立于提醒时刻


def test_claim_times_are_independent_and_validated(tmp_path):
    module, plugin, _ = setup(tmp_path, mode="silent")

    # derive：跟随提醒时刻提前 N 分钟。
    plugin.store.update_settings({"reminder_times": ["10:00"], "claim_before_minutes": 10})
    assert plugin._claim_times() == ["09:50"]

    # 提醒时刻留空不影响 custom 列表：静默群靠它驱动。
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})
    plugin.store.update_settings({"reminder_times": []})
    assert plugin._claim_times() == ["09:50"]

    # 留空关闭领取。
    plugin.store.update_settings({"claim_times": []})
    assert plugin._claim_times() == []


@pytest.mark.parametrize("value", ["00:10", "00:00", "23:60", "9点50", ""])
def test_invalid_claim_times_are_rejected(tmp_path, value):
    module, plugin, _ = setup(tmp_path, mode="silent")

    with pytest.raises(store_module(module).SettingsError):
        plugin.store.update_settings(
            {"claim_time_source": "custom", "claim_times": [value]}
        )


def test_claim_times_are_normalized_and_deduplicated(tmp_path):
    module, plugin, _ = setup(tmp_path, mode="silent")

    settings = plugin.store.update_settings(
        {"claim_time_source": "custom", "claim_times": ["9:50", "20:50"]}
    )

    assert settings["claim_times"] == ["09:50", "20:50"]


def test_same_owner_slot_claims_at_most_once(tmp_path):
    module, plugin, context = setup(tmp_path, mode="silent")
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})
    save_credential(plugin)
    plugin.client.responses.extend([team_info(), quota(1), envelope({"ret": 0}), quota(0)])

    run_claims(plugin)
    first = list(plugin.client.calls)
    # 第二次同一个时刻：占位失败，不应再发任何写请求。
    run_claims(plugin)
    assert plugin.client.calls == first
    assert plugin.client.calls.count(TEST_FLOW_MAP["daily_checkin"]) == 1


# ------------------------------ 验收 3：领取时序与结果分类、7001 停用


def test_silent_claim_follows_5_1_sequence(tmp_path):
    module, plugin, _ = setup(tmp_path, mode="silent")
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
def test_silent_claim_result_classification(tmp_path, payloads, expected, extra):
    module, plugin, context = setup(tmp_path, mode="silent")
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})
    save_credential(plugin)
    plugin.client.responses.extend(payloads)

    run_claims(plugin)

    entry = plugin.store.owner_claim(OWNER, "09:50", day="2026-11-02")
    assert entry["status"] == expected
    assert len(plugin.client.calls) == extra
    assert context.sent == []


def test_invalid_credential_disables_and_stays_silent(tmp_path):
    module, plugin, context = setup(tmp_path, mode="silent")
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})
    save_credential(plugin)
    plugin.client.responses.extend([{"ret": 7001, "data": {}}])

    run_claims(plugin)

    entry = plugin.store.owner_claim(OWNER, "09:50", day="2026-11-02")
    assert entry["status"] == "invalid_credential"
    assert plugin.credentials.usable(OWNER) is None
    assert context.sent == []
    # 凭证失效后下一时刻不再请求接口。
    plugin.store.update_settings({"claim_times": ["09:50", "20:50"]})
    plugin.client.responses.extend([team_info(), quota(1)])
    run_claims(plugin, hhmm="20:50")
    assert plugin.client.calls == [TEST_FLOW_MAP["team_info"]]


# ------------------------------ 验收 4：手动签到按凭证所有者并回复文案


def test_manual_claim_in_silent_group_uses_credential_owner(tmp_path):
    module, plugin, _ = setup(tmp_path, mode="silent")
    save_credential(plugin)
    plugin.client.responses.extend([team_info(), quota(1), envelope({"ret": 0}), quota(0)])

    results = consume(plugin.cmd_claim(group_event()))

    assert results[0].payload == ("plain", "已自动领取今日签到积分")
    assert TEST_FLOW_MAP["daily_checkin"] in plugin.client.calls


def test_manual_claim_without_credential_prompts_login(tmp_path):
    module, plugin, _ = setup(tmp_path, mode="silent")

    results = consume(plugin.cmd_claim(group_event()))

    text = results[0].payload[1]
    assert "登录" in text
    assert plugin.client.calls == []


# --------------------------- 验收 5：未绑定静默、静默群拒绝小队命令


def test_unbound_group_stays_completely_silent(tmp_path):
    module, plugin, context = setup(tmp_path, mode="silent")
    event = group_event(group_id="654321", text="超核 建队 " + "https://example.invalid/x")

    assert consume(plugin.cmd_create_team(event)) == []
    assert not event.stopped
    assert context.sent == []


@pytest.mark.parametrize(
    "handler",
    [
        "cmd_create_team",
        "cmd_join",
        "cmd_leave",
        "cmd_map_member",
        "cmd_sync",
        "cmd_goal",
        "cmd_dissolve",
        "cmd_mark",
        "cmd_unmark",
        "cmd_status",
        "cmd_delete_team",
    ],
)
def test_silent_group_explains_blocked_commands(tmp_path, handler):
    module, plugin, context = setup(tmp_path, mode="silent")
    event = group_event(text="超核 指令")

    results = consume(getattr(plugin, handler)(event))

    assert len(results) == 1
    text = results[0].payload[1]
    assert "静默模式" in text
    assert "签到" in text
    assert context.sent == []


def test_silent_help_lists_only_allowed_commands(tmp_path):
    module, plugin, _ = setup(tmp_path, mode="silent")
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})

    groups = plugin._help_groups(f"aiocqhttp:GroupMessage:{GROUP}", is_private=False)
    names = {item["name"] for group in groups for item in group["commands"]}

    # 删除凭证只允许私聊，群聊帮助本来就不列。
    assert {"登录", "签到", "帮助"} <= names
    assert not names & {"建队", "加入", "对应", "同步", "状态", "已签", "解散", "目标"}
    assert "静默模式" in {group["category"] for group in groups}
    text = module.SupercoreCheckin._help_text(groups, is_private=False)
    assert "09:50" in text

    private_groups = plugin._help_groups(
        f"aiocqhttp:FriendMessage:{OWNER}", is_private=True
    )
    private_names = {
        item["name"] for group in private_groups for item in group["commands"]
    }
    assert "删除凭证" in private_names


# ------------------------------ 验收 6：管理页接口（模式与领取时刻）


def test_panel_bindings_persists_mode_and_notify(tmp_path):
    module, plugin, _ = setup(tmp_path, mode="reminder")

    kind, data = panel_call(
        module,
        plugin,
        "panel_bindings",
        body={
            "bindings": [
                {
                    "platform_id": "aiocqhttp",
                    "group_id": GROUP,
                    "mode": "silent",
                    "silent_notify": {
                        "enabled": True,
                        "kinds": ["invalid_credential", "failed"],
                    },
                }
            ]
        },
    )

    assert kind == "json"
    binding = plugin.store.binding_of("aiocqhttp", GROUP)
    assert binding["mode"] == "silent"
    assert binding["silent_notify"] == {
        "enabled": True,
        "kinds": ["invalid_credential", "failed"],
    }
    assert data["bindings"][0]["mode"] == "silent"


def test_panel_bindings_rejects_unknown_mode(tmp_path):
    module, plugin, _ = setup(tmp_path, mode="reminder")

    kind, _, status = panel_call(
        module,
        plugin,
        "panel_bindings",
        body={
            "bindings": [
                {"platform_id": "aiocqhttp", "group_id": GROUP, "mode": "hybrid"}
            ]
        },
    )

    assert kind == "error" and status == 400
    assert plugin.store.group_mode("aiocqhttp", GROUP) == "reminder"


def test_panel_overview_exposes_claim_times_and_silent_claims(tmp_path):
    module, plugin, _ = setup(tmp_path, mode="silent")
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})

    kind, data = panel_call(module, plugin, "panel_overview")

    assert kind == "json"
    assert data["schedule"]["claim_times"] == ["09:50"]
    assert data["bindings"][0]["mode"] == "silent"
    assert data["silent_claims"] == {}


def test_panel_credential_origin_only_accepts_bound_group(tmp_path):
    module, plugin, _ = setup(tmp_path, mode="silent")
    save_credential(plugin, origin=None)

    kind, _, status = panel_call(
        module,
        plugin,
        "panel_credential_origin",
        body={"owner_qq": OWNER, "platform_id": "aiocqhttp", "group_id": "654321"},
    )
    assert kind == "error" and status == 400
    assert plugin.credentials.origin_of(OWNER) == (None, None)

    kind, data = panel_call(
        module,
        plugin,
        "panel_credential_origin",
        body={"owner_qq": OWNER, "platform_id": "aiocqhttp", "group_id": GROUP},
    )
    assert kind == "json"
    assert plugin.credentials.origin_of(OWNER) == ("aiocqhttp", GROUP)

    # 清空归属群：旧凭证回退为「按群成员判定」。
    kind, _ = panel_call(
        module,
        plugin,
        "panel_credential_origin",
        body={"owner_qq": OWNER, "platform_id": "", "group_id": ""},
    )
    assert kind == "json"
    assert plugin.credentials.origin_of(OWNER) == (None, None)


# ------------------------- 验收 7：失败提醒默认关闭且同日同类型只 @ 一次


def test_failure_notice_is_off_by_default(tmp_path):
    module, plugin, context = setup(tmp_path, mode="silent")
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})
    save_credential(plugin)
    plugin.client.responses.extend([OSError("synthetic network")])

    run_claims(plugin)

    assert context.sent == []
    assert plugin.store.notice_sent(OWNER, "failed", day="2026-11-02") is False


def test_failure_notice_at_most_once_per_day_and_kind(tmp_path):
    module, plugin, context = setup(tmp_path, mode="silent")
    plugin.store.update_settings(
        {
            "claim_time_source": "custom",
            "claim_times": ["09:50", "20:50"],
            "bindings": [
                {
                    "platform_id": "aiocqhttp",
                    "group_id": GROUP,
                    "mode": "silent",
                    "silent_notify": {"enabled": True, "kinds": ["failed"]},
                }
            ],
        }
    )
    save_credential(plugin)
    plugin.client.responses.extend([OSError("synthetic network")])

    run_claims(plugin)
    assert len(context.sent) == 1
    assert plugin.store.notice_sent(OWNER, "failed", day="2026-11-02") is True

    plugin.client.responses.extend([OSError("synthetic network")])
    run_claims(plugin, hhmm="20:50")
    # 同一天同一种失败只提醒一次。
    assert len(context.sent) == 1


def test_success_never_sends_notice_even_when_enabled(tmp_path):
    module, plugin, context = setup(tmp_path, mode="silent")
    plugin.store.update_settings(
        {
            "claim_time_source": "custom",
            "claim_times": ["09:50"],
            "bindings": [
                {
                    "platform_id": "aiocqhttp",
                    "group_id": GROUP,
                    "mode": "silent",
                    "silent_notify": {"enabled": True, "kinds": ["failed", "unconfirmed"]},
                }
            ],
        }
    )
    save_credential(plugin)
    plugin.client.responses.extend([team_info(), quota(1), envelope({"ret": 0}), quota(0)])

    run_claims(plugin)

    assert context.sent == []


def test_reminder_group_keeps_existing_behavior(tmp_path):
    """老配置（没有 mode）必须仍按提醒模式工作。"""
    module, plugin, _ = setup(tmp_path, bindings=[{"platform_id": "aiocqhttp", "group_id": GROUP}])

    assert plugin.store.group_mode("aiocqhttp", GROUP) == "reminder"
    assert plugin.store.is_silent("aiocqhttp", GROUP) is False
    assert plugin._has_reminder_groups() is True
