"""Issue #30: 超核身份识别/探测/金色描边、每人自定义超核专属奖励时刻、旧全局时刻迁移与解析失败固定文案。"""

from __future__ import annotations

import asyncio
import json
import shutil
import ssl
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from conftest import TEST_FLOW_MAP
from test_plugin_smoke import FakeEvent, consume, panel_call
from test_silent_mode import (
    GROUP,
    HEADERS,
    MEMBER_IN_GROUP,
    PERSONAL_OWNER,
    ROLE,
    envelope,
    group_event,
    quota,
    save_credential,
    setup,
    team_info,
    team_points_payload,
)

SUPERCORE_OWNER = "990222001"
NON_SUPERCORE_OWNER = "990222002"
UNKNOWN_OWNER = "990222003"
WX_OWNER = "oActH5Uid0000000000000000099"


def full_quota(
    *,
    daily_remain: int = 0,
    share_remain: int = 1,
    claim_task_remain: int = 0,
    login_reward_remain: int = 1,
    streak_7_remain: int = 1,
    streak_15_remain: int = 1,
    streak_28_remain: int = 1,
    spend_daily_remain: int = 1,
    spend_tier_remain: int = 1,
) -> dict:
    holds = {
        str(TEST_FLOW_MAP["daily_checkin"]): {"remain": daily_remain, "giftQualified": 1},
        str(TEST_FLOW_MAP["paid_checkin"]): {"remain": 1, "giftQualified": 1},
        str(TEST_FLOW_MAP["share_daily_task"]): {"remain": share_remain, "giftQualified": 1},
        str(TEST_FLOW_MAP["claim_daily_task"]): {"remain": claim_task_remain, "giftQualified": 1},
        str(TEST_FLOW_MAP["daily_login_reward"]): {"remain": login_reward_remain, "giftQualified": 1},
        str(TEST_FLOW_MAP["login_streak_7"]): {"remain": streak_7_remain, "giftQualified": 1},
        str(TEST_FLOW_MAP["login_streak_15"]): {"remain": streak_15_remain, "giftQualified": 1},
        str(TEST_FLOW_MAP["login_streak_28"]): {"remain": streak_28_remain, "giftQualified": 1},
        str(TEST_FLOW_MAP["daily_spend_reward"]): {"remain": spend_daily_remain, "giftQualified": 1},
        str(TEST_FLOW_MAP["team_gift"]): {"remain": 0, "giftQualified": 1},
    }
    for key in (
        "spend_198",
        "spend_328",
        "spend_648",
        "spend_1280",
        "spend_1980",
        "spend_3280",
    ):
        holds[str(TEST_FLOW_MAP[key])] = {"remain": spend_tier_remain, "giftQualified": 1}
    return envelope({"ret": 0, "holdList": holds})


def freeze_clock(module, plugin, monkeypatch, dt: datetime) -> None:
    monkeypatch.setattr(module.timeutil, "now", lambda: dt)
    plugin.store._clock = lambda: dt
    plugin.activity.clock = lambda: dt


def test_legacy_global_reward_time_keys_discarded_and_warned_when_non_empty(
    tmp_path, monkeypatch
):
    from core import store as store_mod
    from core.store import Store

    warnings: list[str] = []
    monkeypatch.setattr(
        store_mod.logger,
        "warning",
        lambda msg, *args: warnings.append(msg % args if args else str(msg)),
    )
    settings_path = tmp_path / "settings.json"
    # 1) 旧值为空时不写 WARNING，键全部丢弃
    settings_path.write_text(
        json.dumps(
            {
                "reminder_times": ["10:00", "21:00"],
                "daily_task_time": "",
                "daily_login_reward_time": "",
                "login_streak_reward_time": "",
                "daily_spend_reward_time": "",
                "spend_streak_reward_time": "",
            }
        ),
        encoding="utf-8",
    )
    s1 = Store(tmp_path)
    snap1 = s1.settings_snapshot()
    for legacy_key in store_mod.LEGACY_REWARD_TIME_KEYS:
        assert legacy_key not in snap1
    assert warnings == []

    # 2) 旧值非空时丢弃并记录 WARNING 说明已改为按人设置
    settings_path.write_text(
        json.dumps(
            {
                "reminder_times": ["10:00", "21:00"],
                "daily_task_time": "20:00",
                "daily_login_reward_time": "20:05",
                "login_streak_reward_time": "",
            }
        ),
        encoding="utf-8",
    )
    s2 = Store(tmp_path)
    snap2 = s2.settings_snapshot()
    for legacy_key in store_mod.LEGACY_REWARD_TIME_KEYS:
        assert legacy_key not in snap2
    assert len(warnings) == 2
    assert any("daily_task_time" in w and "按人设置" in w for w in warnings)
    assert any("daily_login_reward_time" in w and "按人设置" in w for w in warnings)
    persisted = json.loads(settings_path.read_text(encoding="utf-8"))
    for legacy_key in store_mod.LEGACY_REWARD_TIME_KEYS:
        assert legacy_key not in persisted


def test_supercore_identity_classification_persistence_and_wx_uid_owner(
    tmp_path, monkeypatch
):
    from core.claims import supercore_identity_from_payload

    # 真实响应形状分类：
    assert (
        supercore_identity_from_payload(
            envelope({"ret": 40006, "msg": "抱歉，仅限超核玩家才可参与"})
        )
        == "non_supercore"
    )
    assert (
        supercore_identity_from_payload(
            envelope({"ret": 40006, "msg": "很抱歉，活动仅限超核玩家参与。"})
        )
        == "non_supercore"
    )
    assert (
        supercore_identity_from_payload(
            envelope({"ret": 0, "msg": "恭喜您获得了礼包： 每日登录礼"})
        )
        == "supercore"
    )
    assert (
        supercore_identity_from_payload(
            envelope({"ret": 40006, "msg": "签到天数不足"})
        )
        == "supercore"
    )
    assert (
        supercore_identity_from_payload(
            envelope({"ret": 40006, "msg": "抱歉，你当前尚未满足条件，无法领取奖励"})
        )
        == "supercore"
    )
    assert (
        supercore_identity_from_payload(
            envelope({"ret": 40006, "msg": "今日已领取"})
        )
        == "supercore"
    )
    # 请登录游戏后再来、凭证失效、外层错误均不改变身份
    assert (
        supercore_identity_from_payload(
            envelope({"ret": 40006, "msg": "请登录游戏后再来"})
        )
        is None
    )
    assert supercore_identity_from_payload({"ret": 7001, "data": {}}) is None
    assert supercore_identity_from_payload({"ret": 50003, "data": {}}) is None

    module, plugin, _ = setup(tmp_path)
    nov_dt = datetime(2026, 11, 5, 20, 0, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, nov_dt)

    # 微信 uid 所有者与 QQ 所有者同样记录在 users.json 并跨月保留
    save_credential(plugin, owner=WX_OWNER, initiator_qq=MEMBER_IN_GROUP)
    plugin.client.responses.extend(
        [
            team_info(WX_OWNER),
            full_quota(),
            envelope({"ret": 40006, "msg": "签到天数不足"}),
            envelope({"ret": 40006, "msg": "签到天数不足"}),
            envelope({"ret": 40006, "msg": "签到天数不足"}),
        ]
    )
    asyncio.run(
        plugin.activity.claim_one_owner(WX_OWNER, tasks=["login_streak_reward"])
    )
    identity = plugin.store.supercore_identity("aiocqhttp", WX_OWNER)
    assert identity["status"] == "supercore"
    assert identity["flow_id"] == 521980
    assert identity["flow_key"] == "login_streak_28"
    assert identity["checked_at"].startswith("2026-11-05")

    # 「请登录游戏后再来」不覆盖已确认的 supercore，也不会把 unknown 改成别的状态
    save_credential(plugin, owner=PERSONAL_OWNER, initiator_qq=PERSONAL_OWNER)
    plugin.client.responses.extend(
        [
            team_info(PERSONAL_OWNER),
            full_quota(),
            envelope({"ret": 40006, "msg": "请登录游戏后再来"}),
        ]
    )
    asyncio.run(
        plugin.activity.claim_one_owner(
            PERSONAL_OWNER, tasks=["daily_login_reward"]
        )
    )
    assert (
        plugin.store.supercore_identity("aiocqhttp", PERSONAL_OWNER)["status"]
        == "unknown"
    )

    # 跨月（12 月）后超核身份与个人奖励时刻设置均保留
    plugin.store.set_supercore_reward_times(
        "aiocqhttp", WX_OWNER, {"daily_spend_reward": "21:30"}
    )
    dec_dt = datetime(2026, 12, 1, 0, 5, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, dec_dt)
    assert plugin.store.teams() == []
    after_roll = plugin.store.supercore_identity("aiocqhttp", WX_OWNER)
    assert after_roll["status"] == "supercore"
    assert (
        plugin.store.supercore_reward_times("aiocqhttp", WX_OWNER)[
            "daily_spend_reward"
        ]
        == "21:30"
    )


def test_probing_on_save_startup_and_next_day_claim_slot(tmp_path, monkeypatch):
    module, plugin, context = setup(tmp_path)
    bot = context.get_platform_inst("aiocqhttp").bot
    bot.members.extend(
        [
            {"user_id": int(SUPERCORE_OWNER), "nickname": "超核甲", "card": "超核甲"},
            {"user_id": int(NON_SUPERCORE_OWNER), "nickname": "非超核乙", "card": "非超核乙"},
            {"user_id": int(UNKNOWN_OWNER), "nickname": "未知丙", "card": "未知丙"},
        ]
    )
    day1 = datetime(2026, 11, 5, 19, 0, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, day1)

    info_logs: list[str] = []
    orig_info = module.logger.info
    monkeypatch.setattr(
        module.logger,
        "info",
        lambda msg, *args: (
            info_logs.append(msg % args if args else str(msg)),
            orig_info(msg, *args),
        ),
    )

    # 1) 凭证保存后立即请求一次 521976 探测身份，INFO 日志含 owner/flow/result 且不含响应原文
    save_credential(plugin, owner=SUPERCORE_OWNER)
    plugin.client.responses.extend(
        [envelope({"ret": 40006, "msg": "签到天数不足_SECRET_SERVER_TEXT"})]
    )
    asyncio.run(plugin._refresh_after_login(SUPERCORE_OWNER, "aiocqhttp"))
    assert plugin.client.calls == [521976]
    assert (
        plugin.store.supercore_identity("aiocqhttp", SUPERCORE_OWNER)["status"]
        == "supercore"
    )
    probe_lines = [line for line in info_logs if "超核身份探测" in line]
    assert len(probe_lines) == 1
    assert f"owner={SUPERCORE_OWNER}" in probe_lines[0]
    assert "flow=521976" in probe_lines[0]
    assert "result=supercore" in probe_lines[0]
    assert "SECRET_SERVER_TEXT" not in probe_lines[0]

    # 2) 探测遇到「请登录游戏后再来」保持 unknown，当天后续领取时刻不再重复探测，次日第一个领取时刻再探测一次
    plugin.client.calls.clear()
    save_credential(plugin, owner=UNKNOWN_OWNER)
    plugin.client.responses.extend(
        [envelope({"ret": 40006, "msg": "请登录游戏后再来"})]
    )
    asyncio.run(plugin._refresh_after_login(UNKNOWN_OWNER, "aiocqhttp"))
    assert (
        plugin.store.supercore_identity("aiocqhttp", UNKNOWN_OWNER)["status"]
        == "unknown"
    )

    # 当天 20:50 领取时刻：UNKNOWN_OWNER 当天已探测过，不再发 521976
    plugin.client.calls.clear()
    freeze_clock(
        module,
        plugin,
        monkeypatch,
        datetime(2026, 11, 5, 20, 50, tzinfo=module.timeutil.TZ),
    )
    plugin.client.responses.extend(
        [
            team_info(SUPERCORE_OWNER, team_id=71001),
            quota(0),
            team_info(UNKNOWN_OWNER, team_id=71001),
            quota(0),
        ]
    )
    asyncio.run(plugin._run_claims())
    assert 521976 not in plugin.client.calls

    # 次日普通签到不探测超核身份；超核任务到默认时刻独立补探测。
    plugin.client.calls.clear()
    freeze_clock(
        module,
        plugin,
        monkeypatch,
        datetime(2026, 11, 6, 9, 50, tzinfo=module.timeutil.TZ),
    )
    plugin.client.responses.extend(
        [
            team_info(SUPERCORE_OWNER, team_id=71001),
            quota(0),
            team_info(UNKNOWN_OWNER, team_id=71001),
            quota(0),
        ]
    )
    asyncio.run(plugin._run_claims())
    assert 521976 not in plugin.client.calls
    plugin.store.update_settings({"daily_claim_enabled": False})
    plugin.store.set_supercore_reward_times("aiocqhttp", SUPERCORE_OWNER, {
        "daily_login_reward": "", "daily_task": "", "login_streak_reward": "",
    })
    now = datetime(2026, 11, 6, 20, 50, tzinfo=module.timeutil.TZ)
    assert plugin._next_supercore_reward_time(module.timeutil.now()).strftime("%H:%M") == "09:51"
    freeze_clock(module, plugin, monkeypatch, now)
    plugin.client.responses.append(envelope({"ret": 40006, "msg": "抱歉，仅限超核玩家才可参与"}))
    asyncio.run(plugin._run_supercore_rewards())
    assert plugin.client.calls.count(521976) == 1
    assert (
        plugin.store.supercore_identity("aiocqhttp", UNKNOWN_OWNER)["status"]
        == "non_supercore"
    )

    # 3) 启动时只对身份 unknown 的现有凭证补探测，已判定的不再请求，且多份凭证间隔 >= 1s
    save_credential(plugin, owner=NON_SUPERCORE_OWNER)
    # 此时 SUPERCORE_OWNER=supercore, UNKNOWN_OWNER=non_supercore, NON_SUPERCORE_OWNER=unknown
    sleeps: list[float] = []

    async def record_sleep(sec: float):
        sleeps.append(sec)

    plugin.activity._sleep = record_sleep
    plugin.client.calls.clear()
    plugin.client.responses.extend(
        [envelope({"ret": 40006, "msg": "抱歉，仅限超核玩家才可参与"})]
    )
    asyncio.run(plugin._probe_unknown_credentials_on_startup())
    assert plugin.client.calls == [521976]
    assert (
        plugin.store.supercore_identity("aiocqhttp", NON_SUPERCORE_OWNER)["status"]
        == "non_supercore"
    )
    # 4) 现有凭证存储的 game_app_id 与 GetRecentRoleList 返回不一致（如 1488 vs 1112123139）时，
    #    启动补探测正常调用 update_identity 更新角色，不抛 TypeError。
    stale_role_owner = "990222004"
    plugin.credentials.save(
        stale_role_owner,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + stale_role_owner},
        verified=True,
        consent_at="2026-11-02T08:00:00+08:00",
        team_id=71001,
        team_name="虚构服务器小队",
        role={**ROLE, "game_app_id": "1488"},
        nickname="旧角色号",
        avatar="https://example.invalid/avatar.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
    )
    plugin.client.calls.clear()
    plugin.client.responses.extend(
        [envelope({"ret": 40006, "msg": "抱歉，仅限超核玩家才可参与"})]
    )
    asyncio.run(plugin._probe_unknown_credentials_on_startup())
    assert plugin.client.calls == [521976]
    assert (
        plugin.credentials.get(stale_role_owner)["role"]["game_app_id"]
        == ROLE["game_app_id"]
    )
    assert (
        plugin.store.supercore_identity("aiocqhttp", stale_role_owner)["status"]
        == "non_supercore"
    )


def test_supercore_personal_reward_times_defaults_enforcement_and_execution(
    tmp_path, monkeypatch
):
    module, plugin, context = setup(tmp_path)
    bot = context.get_platform_inst("aiocqhttp").bot
    bot.members.extend(
        [
            {"user_id": int(SUPERCORE_OWNER), "nickname": "超核甲", "card": "超核甲"},
            {"user_id": int(NON_SUPERCORE_OWNER), "nickname": "非超核乙", "card": "非超核乙"},
            {"user_id": int(UNKNOWN_OWNER), "nickname": "未知丙", "card": "未知丙"},
        ]
    )
    now_dt = datetime(2026, 11, 6, 21, 0, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, now_dt)

    async def fast_sleep(_):
        return None

    plugin.activity._sleep = fast_sleep

    save_credential(plugin, owner=SUPERCORE_OWNER, team_id=81001)
    save_credential(plugin, owner=NON_SUPERCORE_OWNER, team_id=81002)
    save_credential(plugin, owner=UNKNOWN_OWNER, team_id=81003)

    plugin.store.record_supercore_identity(
        "aiocqhttp",
        SUPERCORE_OWNER,
        "supercore",
        flow_id=521976,
        flow_key="login_streak_7",
        at=now_dt,
    )
    plugin.store.record_supercore_identity(
        "aiocqhttp",
        NON_SUPERCORE_OWNER,
        "non_supercore",
        flow_id=521976,
        flow_key="login_streak_7",
        at=now_dt,
    )

    # 1) 默认值：超核玩家在 21:00 默认开启每日登录礼、每日分享礼、累登礼，消费礼与累充礼默认关闭；
    #    非超核与未知身份在 21:00 默认不发任何超核专属请求。
    assert plugin.store.effective_supercore_reward_times(
        "aiocqhttp", SUPERCORE_OWNER
    ) == {
        "daily_login_reward": "09:51",
        "daily_task": "09:51",
        "login_streak_reward": "09:51",
        "daily_spend_reward": "",
        "spend_streak_reward": "",
    }
    assert all(
        v == ""
        for v in plugin.store.effective_supercore_reward_times(
            "aiocqhttp", NON_SUPERCORE_OWNER
        ).values()
    )
    assert all(
        v == ""
        for v in plugin.store.effective_supercore_reward_times(
            "aiocqhttp", UNKNOWN_OWNER
        ).values()
    )

    # 21:00 执行：只有 SUPERCORE_OWNER 执行三项默认任务；
    # 累登礼 7 天 remain=0 跳过，15/28 天返回「签到天数不足」不提醒；
    # 每日分享礼先调用 521989 再调用 521972。
    plugin.store.set_failure_notify("aiocqhttp", SUPERCORE_OWNER, True)
    plugin.client.responses.extend(
        [
            # daily_login_reward (521975)
            team_info(SUPERCORE_OWNER, team_id=81001),
            full_quota(),
            envelope({"ret": 0, "msg": "恭喜您获得了礼包： 每日登录礼"}),
            full_quota(login_reward_remain=0),
            # daily_task (521989 -> 521972)
            team_info(SUPERCORE_OWNER, team_id=81001),
            full_quota(share_remain=1, claim_task_remain=0),
            envelope({"ret": 0, "msg": ""}),
            envelope({"ret": 0, "msg": "恭喜您获得了礼包： 分享礼"}),
            full_quota(share_remain=0, claim_task_remain=0),
            # login_streak_reward (7天 remain=0 跳过，只发 15天 521979 和 28天 521980)
            team_info(SUPERCORE_OWNER, team_id=81001),
            full_quota(streak_7_remain=0, streak_15_remain=1, streak_28_remain=1),
            envelope({"ret": 40006, "msg": "签到天数不足"}),
            envelope({"ret": 40006, "msg": "签到天数不足"}),
        ]
    )
    asyncio.run(plugin._run_supercore_rewards())
    assert [
        c
        for c in plugin.client.calls
        if c not in (522109, 521971)
    ] == [521975, 521989, 521972, 521979, 521980]
    # 成功与「签到天数不足」均不发提醒消息
    assert context.sent == []

    # 同一人同一类奖励每天最多一次：再次运行不发任何请求
    plugin.client.calls.clear()
    asyncio.run(plugin._run_supercore_rewards())
    assert plugin.client.calls == []

    # 2) 非超核不能开启个人时刻：群命令和面板接口均拒绝，且不改变原设置
    denied_cmd = consume(
        plugin.cmd_supercore_reward_times(
            group_event(
                sender=NON_SUPERCORE_OWNER,
                text="超核专属 领取时间 每日登录礼 21:30",
            ),
            "每日登录礼",
            "21:30",
        )
    )[0].payload[1]
    assert "你的账号不是超核玩家，超核专属奖励无法领取" in denied_cmd

    kind, panel_err, status_code = panel_call(
        module,
        plugin,
        "panel_user_settings",
        body={
            "platform_id": "aiocqhttp",
            "qq": NON_SUPERCORE_OWNER,
            "supercore_reward_times": {"daily_login_reward": "21:30"},
        },
    )
    assert kind == "error" and status_code == 400
    assert "你的账号不是超核玩家，超核专属奖励无法领取" in panel_err

    # 3) 命令与面板写同一份数据，非法时刻被拒绝且不改变原设置；修改后无需重启立即生效
    ok_cmd = consume(
        plugin.cmd_supercore_reward_times(
            group_event(
                sender=SUPERCORE_OWNER,
                text="超核专属 领取时间 每日消费礼 21:15",
            ),
            "每日消费礼",
            "21:15",
        )
    )[0].payload[1]
    assert "21:15" in ok_cmd
    assert (
        plugin.store.supercore_reward_times("aiocqhttp", SUPERCORE_OWNER)[
            "daily_spend_reward"
        ]
        == "21:15"
    )
    # 调度器下一时刻立即包含 21:15
    next_fire = plugin._next_supercore_reward_time(now_dt)
    assert next_fire == datetime(2026, 11, 6, 21, 15, tzinfo=module.timeutil.TZ)

    # 非法时刻被拒绝且原值 21:15 保持不变
    bad_cmd = consume(
        plugin.cmd_supercore_reward_times(
            group_event(
                sender=SUPERCORE_OWNER,
                text="超核专属 领取时间 每日消费礼 99:99",
            ),
            "每日消费礼",
            "99:99",
        )
    )[0].payload[1]
    assert "HH:MM" in bad_cmd
    assert (
        plugin.store.supercore_reward_times("aiocqhttp", SUPERCORE_OWNER)[
            "daily_spend_reward"
        ]
        == "21:15"
    )

    # 面板接口写入同一份数据
    kind, panel_ok = panel_call(
        module,
        plugin,
        "panel_user_settings",
        body={
            "platform_id": "aiocqhttp",
            "qq": SUPERCORE_OWNER,
            "supercore_reward_times": {"daily_spend_reward": "21:25"},
        },
    )
    assert kind == "json"
    assert panel_ok["supercore_reward_times"]["daily_spend_reward"] == "21:25"
    view_cmd = consume(
        plugin.cmd_supercore_reward_times(
            group_event(sender=SUPERCORE_OWNER, text="超核专属 领取时间")
        )
    )[0].payload[1]
    assert "每日消费礼：21:25" in view_cmd
    assert "超核玩家" in view_cmd


def test_unknown_identity_paused_on_not_supercore_and_share_stops_when_rejected(
    tmp_path, monkeypatch
):
    module, plugin, context = setup(tmp_path)
    bot = context.get_platform_inst("aiocqhttp").bot
    bot.members.append(
        {"user_id": int(UNKNOWN_OWNER), "nickname": "未知丙", "card": "未知丙"}
    )
    now_dt = datetime(2026, 11, 6, 21, 30, tzinfo=module.timeutil.TZ)
    freeze_clock(module, plugin, monkeypatch, now_dt)

    async def fast_sleep(_):
        return None

    plugin.activity._sleep = fast_sleep

    save_credential(plugin, owner=UNKNOWN_OWNER, team_id=81003)
    plugin.store.set_failure_notify("aiocqhttp", UNKNOWN_OWNER, True)

    # 未知身份允许设置时刻
    # 设 daily_task 在 21:20、daily_login_reward 在 21:30：
    # 21:30 触发时，daily_task 先跑，前置流程 521989 返回「仅限超核」，
    # 立即停止，不再请求 521972，也不再请求后续的 daily_login_reward (521975)；
    # 身份记为 non_supercore，暂停全部个人时刻（原设置保留在 users.json）；
    # 开启了失败提醒的本人被 @ 一次，说明原因。
    plugin.store.set_supercore_reward_times(
        "aiocqhttp",
        UNKNOWN_OWNER,
        {"daily_task": "21:20", "daily_login_reward": "21:30"},
    )
    assert plugin.store.effective_supercore_reward_times(
        "aiocqhttp", UNKNOWN_OWNER
    )["daily_task"] == "21:20"
    plugin.client.responses.extend(
        [
            team_info(UNKNOWN_OWNER, team_id=81003),
            full_quota(share_remain=1, claim_task_remain=0),
            envelope({"ret": 40006, "msg": "抱歉，仅限超核玩家才可参与"}),
        ]
    )
    asyncio.run(plugin._run_supercore_rewards())
    assert [
        c for c in plugin.client.calls if c not in (522109, 521971)
    ] == [521989]
    assert 521972 not in plugin.client.calls
    assert 521975 not in plugin.client.calls
    assert (
        plugin.store.supercore_identity("aiocqhttp", UNKNOWN_OWNER)["status"]
        == "non_supercore"
    )
    # 原设置保留，但生效时刻已全部清空
    assert (
        plugin.store.user_settings("aiocqhttp", UNKNOWN_OWNER)[
            "supercore_reward_times"
        ]["daily_task"]
        == "21:20"
    )
    assert all(
        v == ""
        for v in plugin.store.effective_supercore_reward_times(
            "aiocqhttp", UNKNOWN_OWNER
        ).values()
    )
    # 失败提醒只 @ 本人一次
    assert len(context.sent) == 1
    msg_text = "".join(
        getattr(seg, "text", "") for seg in context.sent[0][1].chain
    )
    assert "不是超核玩家" in msg_text

    # 次日到点不再发任何请求，也不再 @
    context.sent.clear()
    plugin.client.calls.clear()
    freeze_clock(
        module,
        plugin,
        monkeypatch,
        datetime(2026, 11, 7, 21, 30, tzinfo=module.timeutil.TZ),
    )
    asyncio.run(plugin._run_supercore_rewards())
    assert plugin.client.calls == []
    assert context.sent == []


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node.js is needed to exercise the shipped static UI",
)
def test_manage_ui_renders_supercore_gold_ring_tooltip_and_non_supercore_picker():
    """验证队员与个人领取卡片的超核描边、凭证页账号金色徽标，以及非超核代领任务默认不勾选。"""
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
  Intl, Date, Set, Map, URL, console,
});
vm.runInContext(prefix + "\n" + credPart, context);

for (const scheme of ["light", "dark"]) {
  context.document.documentElement.dataset.scheme = scheme;
  vm.runInContext(`
  state.overview = {
    now: "2026-11-08T12:00:00+08:00",
    activity: {active: true, days_left: 22},
    schedule: {},
    settings: {},
    claim_tasks: [
      {id: "daily_checkin", label: "每日签到", note: "默认", default: true, supercore_only: false},
      {id: "daily_login_reward", label: "每日登录礼", note: "超核专属", default: true, supercore_only: true},
      {id: "daily_task", label: "每日分享礼", note: "超核专属，先分享再领取", default: false, supercore_only: true},
    ],
    bindings: [{
      platform_id: "aiocqhttp",
      group_id: "123456",
      group_name: "测试群",
      personal_members: [
        {
          owner_qq: "2001",
          notify_qq: "2001",
          label: "独立超核甲",
          has_usable_credential: true,
          supercore_status: "supercore",
          supercore_tooltip: "超核玩家（依据：累登礼 7 天，2026-11-08）",
        },
        {
          owner_qq: "2002",
          notify_qq: "2002",
          label: "独立非超核乙",
          has_usable_credential: true,
          supercore_status: "non_supercore",
          supercore_tooltip: "",
        },
      ],
    }],
    teams: [{
      team_id: "t1",
      name: "一队",
      platform_id: "aiocqhttp",
      group_id: "123456",
      server_team_id: "s1",
      bound: true,
      points: 20,
      done_today: 1,
      member_count: 3,
      day_index: 5,
      rewards: [],
      gifts: [],
      members: [
        {
          member_id: "m1",
          number: 1,
          qq: "1001",
          label: "队员超核",
          group_label: "队员超核",
          leader: true,
          mapped: true,
          reminder_enabled: true,
          checkin_status: "done",
          source: "server",
          source_label: "官方记录",
          has_usable_credential: true,
          supercore_status: "supercore",
          supercore_tooltip: "超核玩家（依据：每日登录礼，2026-11-05）",
        },
        {
          member_id: "m2",
          number: 2,
          qq: "1002",
          label: "队员非超核",
          group_label: "队员非超核",
          leader: false,
          mapped: true,
          reminder_enabled: true,
          checkin_status: "pending",
          source: "server",
          source_label: "官方记录",
          has_usable_credential: true,
          supercore_status: "non_supercore",
          supercore_tooltip: "",
        },
        {
          member_id: "m3",
          number: 3,
          qq: "1003",
          label: "队员未知",
          group_label: "队员未知",
          leader: false,
          mapped: true,
          reminder_enabled: true,
          checkin_status: "pending",
          source: "server",
          source_label: "官方记录",
          has_usable_credential: true,
          supercore_status: "unknown",
          supercore_tooltip: "",
        },
      ],
    }],
  };
  this.m1HTML = memberRow(state.overview.teams[0].members[0], state.overview.teams[0]);
  this.m2HTML = memberRow(state.overview.teams[0].members[1], state.overview.teams[0]);
  this.m3HTML = memberRow(state.overview.teams[0].members[2], state.overview.teams[0]);
  this.p1HTML = personalMemberRow(state.overview.bindings[0].personal_members[0]);
  this.p2HTML = personalMemberRow(state.overview.bindings[0].personal_members[1]);

  state.claimOpen = "t1:m2";
  this.m2Picker = claimTaskPicker(state.overview.teams[0].members[1], state.overview.teams[0]);
  this.m2Default = claimSelection(state.overview.teams[0].members[1], state.overview.teams[0]);

  credentials.consent = "说明";
  credentials.rows = [
    {
      owner_qq: "1001",
      initiator_qq: "1001",
      platform_id: "aiocqhttp",
      team_id: "s1",
      team_name: "一队",
      nickname: "队员超核",
      initiator_label: "队员超核",
      claim_mode: "team",
      verified: true,
      invalid: false,
      supercore_status: "supercore",
      supercore_tooltip: "超核玩家（依据：每日登录礼，2026-11-05）",
      supercore_reward_times: {
        daily_login_reward: "21:00",
        daily_task: "21:00",
        login_streak_reward: "21:00",
        daily_spend_reward: "",
        spend_streak_reward: "",
      },
    },
    {
      owner_qq: "1002",
      initiator_qq: "1002",
      platform_id: "aiocqhttp",
      team_id: "s1",
      team_name: "一队",
      nickname: "队员非超核",
      initiator_label: "队员非超核",
      claim_mode: "team",
      verified: true,
      invalid: false,
      supercore_status: "non_supercore",
      supercore_tooltip: "",
      supercore_reward_times: {},
    },
  ];
  renderCredentials();
  this.credHTML = $("credentials-list").innerHTML;
  `, context);

  // 1) 队员卡片：只有超核有 is-supercore 和悬停提示，非超核与未知没有
  assert(context.m1HTML.includes("is-supercore"));
  assert(context.m1HTML.includes('title="超核玩家（依据：每日登录礼，2026-11-05）"'));
  assert(!context.m2HTML.includes("is-supercore"));
  assert(!context.m3HTML.includes("is-supercore"));

  // 2) 个人领取卡片：只有超核有 is-supercore 和悬停提示
  assert(context.p1HTML.includes("is-supercore"));
  assert(context.p1HTML.includes('title="超核玩家（依据：累登礼 7 天，2026-11-08）"'));
  assert(!context.p2HTML.includes("is-supercore"));

  // 3) 凭证页：金色徽标只属于扫码账号，不给关联群成员标超核；默认 21:00，非超核禁用。
  const row1001 = context.credHTML.split('data-owner-row="1001"')[1].split("</tr>")[0];
  const row1002 = context.credHTML.split('data-owner-row="1002"')[1].split("</tr>")[0];
  assert(row1001.split("</th>")[0].includes("credential-supercore-badge is-supercore"));
  assert(!row1001.split('class="credential-initiator"')[1].split("</td>")[0].includes("is-supercore"));
  assert(row1001.includes('title="超核玩家（依据：每日登录礼，2026-11-05）"'));
  assert(row1001.includes('value="21:00"'));
  assert(!row1002.includes("is-supercore"));
  assert(row1002.includes("非超核"));

  // 4) 代领弹窗：非超核成员的超核专属任务默认不勾选，且标注「非超核」
  assert.deepEqual(Array.from(context.m2Default), ["daily_checkin"]);
  assert(context.m2Picker.includes("is-non-supercore"));
  assert(context.m2Picker.includes(">非超核<"));
}
"""
    subprocess.run(
        [shutil.which("node"), "-e", script, str(app)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_parse_activity_failure_returns_fixed_copy_and_logs_warning_only(
    tmp_path, monkeypatch
):
    module, plugin, _ = setup(tmp_path)
    url = "https://act.supercore.qq.com/supercore/act/newcycle/index.html"
    warnings: list[str] = []
    monkeypatch.setattr(
        module.logger,
        "warning",
        lambda msg, *args: warnings.append(msg % args if args else str(msg)),
    )

    for exc in (
        OSError("connection reset by peer 10.0.0.1:443"),
        ssl.SSLError("CERTIFICATE_VERIFY_FAILED internal detail"),
    ):
        warnings.clear()

        async def fail_parse(_target, _exc=exc):
            raise _exc

        monkeypatch.setattr(module, "parse_activity_page", fail_parse)

        # 1) 群命令「超核 设置链接」
        ev = FakeEvent(sender="1001", admin=True, text=f"超核 设置链接 {url}")
        reply = consume(plugin.cmd_set_activity_url(ev, url))[0].payload[1]
        assert reply == "活动页解析失败，请检查链接或稍后重试。"
        assert str(exc) not in reply
        assert type(exc).__name__ not in reply
        assert any(
            type(exc).__name__ in w and str(exc) in w for w in warnings
        )

        # 2) 面板解析接口（apply=True 与 apply=False）
        for apply_flag in (True, False):
            warnings.clear()
            kind, err_msg, code = panel_call(
                module,
                plugin,
                "panel_parse_activity",
                body={"activity_url": url, "apply": apply_flag},
            )
            assert kind == "error" and code == 502
            assert err_msg == "活动页解析失败，请检查链接或稍后重试"
            assert str(exc) not in err_msg
            assert type(exc).__name__ not in err_msg
            assert any(
                type(exc).__name__ in w and str(exc) in w for w in warnings
            )


def test_personal_credential_invalidated_in_probe_notifies_once_and_resets_on_relogin(
    tmp_path, monkeypatch
):
    module, plugin, context = setup(tmp_path)
    bot = context.get_platform_inst("aiocqhttp").bot
    bot.members.append(
        {"user_id": int(UNKNOWN_OWNER), "nickname": "独立真红", "card": "独立真红"}
    )
    info_logs: list[str] = []
    orig_info = module.logger.info
    monkeypatch.setattr(
        module.logger,
        "info",
        lambda msg, *args: (
            info_logs.append(msg % args if args else str(msg)),
            orig_info(msg, *args),
        ),
    )

    # 1) 凌晨 01:07 启动补探测时，按个人领取的凭证在 _claim_role 遇到 7001 失效：
    #    记录 INFO 日志「凭证已失效」（不含响应原文），夜里不立即 @。
    freeze_clock(
        module,
        plugin,
        monkeypatch,
        datetime(2026, 11, 8, 1, 7, tzinfo=module.timeutil.TZ),
    )
    save_credential(plugin, owner=UNKNOWN_OWNER, team_id=88001)
    plugin.credentials.save(
        UNKNOWN_OWNER,
        {**HEADERS, "T-OPENID": HEADERS["T-OPENID"] + UNKNOWN_OWNER},
        verified=True,
        consent_at="2026-11-02T08:00:00+08:00",
        team_id=88001,
        team_name="独立测试队",
        role={**ROLE, "game_app_id": "1488"},
        nickname="独立真红",
        avatar="https://example.invalid/avatar.jpg",
        origin_platform_id="aiocqhttp",
        origin_group_id=GROUP,
    )
    # 让 _claim_role (GetRecentRoleList) 返回 7001
    import importlib

    activity_mod = importlib.import_module(module.__package__ + ".core.activity")
    orig_resolve = activity_mod.resolve_claim_role

    async def fail_role_7001(*args, **kwargs):
        raise module.CredentialError("activity", "invalid_credential")

    monkeypatch.setattr(activity_mod, "resolve_claim_role", fail_role_7001)
    asyncio.run(plugin._probe_unknown_credentials_on_startup())
    assert plugin.credentials.get(UNKNOWN_OWNER)["invalid"] is True
    assert any(
        f"owner={UNKNOWN_OWNER}" in line and "凭证已失效" in line
        for line in info_logs
    )
    assert context.sent == []
    monkeypatch.setattr(activity_mod, "resolve_claim_role", orig_resolve)
    # 2) 当天第一个领取时刻（09:50）：补发一次凭证失效 @ 提醒
    freeze_clock(
        module,
        plugin,
        monkeypatch,
        datetime(2026, 11, 8, 9, 50, tzinfo=module.timeutil.TZ),
    )
    asyncio.run(plugin._run_claims())
    assert len(context.sent) == 1
    umo, msg = context.sent[0]
    assert umo == f"aiocqhttp:GroupMessage:{GROUP}"
    assert any(getattr(seg, "qq", None) == UNKNOWN_OWNER for seg in msg.chain)
    assert any("活动凭证已失效" in getattr(seg, "text", "") for seg in msg.chain)

    # 3) 当天后续领取时刻（18:50）与第二天（11-09 09:50）：同一次失效不再重复 @
    context.sent.clear()
    freeze_clock(
        module,
        plugin,
        monkeypatch,
        datetime(2026, 11, 8, 18, 50, tzinfo=module.timeutil.TZ),
    )
    asyncio.run(plugin._run_claims())
    assert context.sent == []

    freeze_clock(
        module,
        plugin,
        monkeypatch,
        datetime(2026, 11, 9, 9, 50, tzinfo=module.timeutil.TZ),
    )
    asyncio.run(plugin._run_claims())
    assert context.sent == []

    # 4) 重新登录后（白天 10:30），如果在探测中再次遇到 7001（例如 521976 返回 7001），
    #    白天立即 @ 一次，且之后领取时刻不再重复 @
    freeze_clock(
        module,
        plugin,
        monkeypatch,
        datetime(2026, 11, 9, 10, 30, tzinfo=module.timeutil.TZ),
    )
    save_credential(plugin, owner=UNKNOWN_OWNER, team_id=88001)
    assert not plugin.store.notice_sent_ever(UNKNOWN_OWNER, "invalid_credential")
    plugin.client.responses.extend([{"ret": 7001, "msg": "SECRET_RAW_7001", "data": {}}])
    info_logs.clear()
    asyncio.run(plugin._refresh_after_login(UNKNOWN_OWNER, "aiocqhttp"))
    assert plugin.credentials.get(UNKNOWN_OWNER)["invalid"] is True
    assert any(
        f"owner={UNKNOWN_OWNER}" in line and "凭证已失效" in line
        for line in info_logs
    )
    assert not any("SECRET_RAW_7001" in line for line in info_logs)
    assert len(context.sent) == 1
    assert any(
        getattr(seg, "qq", None) == UNKNOWN_OWNER
        for seg in context.sent[0][1].chain
    )

    # 18:50 领取时刻不再重复 @
    context.sent.clear()
    freeze_clock(
        module,
        plugin,
        monkeypatch,
        datetime(2026, 11, 9, 18, 50, tzinfo=module.timeutil.TZ),
    )
    asyncio.run(plugin._run_claims())
    assert context.sent == []

    # 5) 微信凭证按个人领取且失效时，@ initiator_qq；探测遇到非 7001 的 ActivityError 记录 code=...
    save_credential(
        plugin,
        owner=WX_OWNER,
        initiator_qq=PERSONAL_OWNER,
        origin=GROUP,
        team_id=88002,
    )
    info_logs.clear()
    plugin.client.responses.extend([OSError("synthetic network error")])
    asyncio.run(plugin.activity.probe_supercore_identity(WX_OWNER, platform_id="aiocqhttp"))
    assert any(
        f"owner={WX_OWNER}" in line and "code=network" in line
        for line in info_logs
    )

    plugin.credentials.mark_invalid(WX_OWNER)
    context.sent.clear()
    asyncio.run(
        plugin._notify_pending_invalid_personal_credentials(
            datetime(2026, 11, 9, 12, 0, tzinfo=module.timeutil.TZ),
            daytime_only=True,
        )
    )
    assert len(context.sent) == 1
    assert any(
        getattr(seg, "qq", None) == PERSONAL_OWNER
        for seg in context.sent[0][1].chain
    )
