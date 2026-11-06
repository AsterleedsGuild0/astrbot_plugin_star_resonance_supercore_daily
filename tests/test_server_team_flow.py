"""Issue #2 command/reminder acceptance, with fictional HTTP and QQ identities."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from test_plugin_smoke import FakeEvent, LINK, load_plugin

OWNER = "990000001"
CAPTAIN = "990000002"
CROSS = "990000003"
WX = "990000004"
GAME_OTHER = "990000099"
TZ = ZoneInfo("Asia/Shanghai")


class Response:
    status = 200

    def __init__(self, payload):
        self.payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self, **kwargs):
        return self.payload


class ActivityHTTP:
    def __init__(self):
        self.calls = []
        self.role_calls = []
        self.fail = None
        self.scores = "3,7,2,1"
        self.claimed = set()
        self.daily_done = set()
        self.daily_unknown = set()
        self.only_owner = False
        self.daily_qualified = True
        self.claim_ret = 0
        self.reward_remains = {"522116": 1}
        self.reward_written = set()
        self.flow_responses: dict[int, object] = {}

    def post(self, url, **kwargs):
        if url.endswith("/GetRecentRoleList"):
            owner = kwargs["headers"]["T-OPENID"].removeprefix("fictional-openid-")
            self.role_calls.append(owner)
            return Response({"ret": self.fail or 0, "roles": [{
                "partition_name": "RmljdGlvbmFsQXJlYQ==", "partition_id": 1001,
                "role_name": "RmljdGlvbmFsUm9sZQ==", "role_id": "317823",
                "game_open_id": "fictional-game-openid-" + owner,
                "game_app_id": "1112123139", "device": "android",
                "area_id": 1001, "plat_id": 1,
            }]})
        flow = int(kwargs["json"]["flow_id"])
        assert flow in {
            522109, 522121, 521971, 522114, 522115, 521975,
            521976, 521979, 521980, 521973,
            521990, 521991, 521974, 521981, 521982, 521983,
            522113, 522116, 522117, 522118, 522119, 522120,
        }
        owner = kwargs["headers"]["T-OPENID"].removeprefix("fictional-openid-")
        self.calls.append((flow, owner))
        if self.fail:
            return Response({"ret": self.fail, "data": {}})
        if flow == 522109:
            mates = [
                {"Member_id": 11, "uid": OWNER, "name": "示例松果", "leader": 0},
                {"Member_id": 22, "uid": CAPTAIN, "name": "示例远帆", "leader": 1},
                {"Member_id": 33, "uid": GAME_OTHER, "name": "示例云雀", "leader": 0},
                {
                    "Member_id": 44,
                    "uid": "wx_synthetic_member_abcdefghi",
                    "name": "示例苔原",
                    "leader": 0,
                },
            ]
            if self.only_owner:
                mates = [mate for mate in mates if mate["uid"] == OWNER]
                mates[0]["leader"] = 1
            for index, mate in enumerate(mates):
                mate.update(
                    self=int(mate["uid"] == owner),
                    avatar="",
                    created_at=f"2026-11-0{index + 1}T08:00:00+08:00",
                    partitionName="RmljdGlvbmFsQXJlYQ==",
                    partitionId=1001,
                    roleName="RmljdGlvbmFsUm9sZQ==",
                    roleId="317823",
                    gameOpenid="fictional-game-openid-" + owner,
                    gameGopenid="1112123139",
                    areaId=1001,
                    platId=1,
                    device="android",
                    flag=0,
                )
            business = {
                "ret": 0,
                "status": 0,
                "data": {
                    "exist": 1,
                    "confirm": 1,
                    "team_id": 8123,
                    "team_name": "虚构观测小队",
                    "team_mates": mates,
                },
            }
        elif flow == 522121:
            business = {
                "ret": 0,
                "status": 0,
                "errCode": 0,
                "points": self.scores,
                "totalPoint": sum(int(value) for value in self.scores.split(",")),
            }
        elif flow == 522114:
            if self.claim_ret == 0:
                self.daily_done.add(owner)
            business = {"ret": self.claim_ret}
        elif flow == 521971:
            business = {
                "ret": 0,
                "holdList": {
                    "522113": {"remain": 0 if owner in self.claimed else 1, "total": 1},
                    # Every panel task flow reports a quota unless a test overrides it.
                    **{
                        str(reward): {"remain": 1}
                        for reward in (
                            522115, 521975, 521976, 521979, 521980,
                            521973, 521990, 521991, 521974, 521981, 521982, 521983,
                        )
                    },
                    **{
                        reward: {"remain": 0 if owner in self.claimed else remain}
                        for reward, remain in self.reward_remains.items()
                    },
                },
            }            # Panel reward writes flip that flow's quota to 0 so the post-check confirms.
            for reward in self.reward_written:
                business["holdList"][str(reward)] = {"remain": 0}
            if owner not in self.daily_unknown:
                business["holdList"]["522114"] = {
                    "remain": 0 if owner in self.daily_done else 1,
                    "giftQualified": 1 if self.daily_qualified else 0,
                }
        else:
            # Panel reward write flows (522115, 521975-521980, 521973, 521990-521983).
            override = self.flow_responses.get(flow)
            if isinstance(override, Exception):
                raise override
            if isinstance(override, dict):
                business = override
                if business.get("ret") == 0:
                    self.reward_written.add(flow)
            else:
                if self.claim_ret == 0:
                    self.reward_written.add(flow)
                business = {"ret": self.claim_ret}
        return Response({"ret": 0, "data": json.dumps(business)})


def setup(tmp_path, monkeypatch, day=8):
    module, plugin, context = load_plugin(tmp_path)
    now = datetime(2026, 11, day, 10, tzinfo=TZ)
    monkeypatch.setattr(module.timeutil, "now", lambda: now)
    plugin.store._clock = lambda: now
    http = ActivityHTTP()
    plugin.activity = module.ActivityService(
        plugin.store, plugin.credentials, client=http, clock=lambda: now
    )
    bot = context.get_platform_inst("aiocqhttp").bot
    bot.members = [
        {"user_id": qq, "card": label}
        for qq, label in [
            ("42", "示例机器人"),
            (OWNER, "示例群松果"),
            (CAPTAIN, "示例群远帆"),
            (CROSS, "示例群云雀"),
            (WX, "示例群苔原"),
        ]
    ]
    assert plugin.store.is_bound("aiocqhttp", "123456")
    return module, plugin, context, http, now


def save(plugin, owner=OWNER):
    plugin.credentials.save(
        owner,
        {
            "T-OPENID": "fictional-openid-" + owner,
            "T-ACCESS-TOKEN": "fictional-token-" + owner,
            "T-APPID": "101813972",
            "T-ACCOUNT-TYPE": "qc",
        },
        verified=True,
        consent_at="2026-11-01T00:00:00+08:00",
        team_id=8123,
        team_name="虚构观测小队",
        role={
            "partition_name": "RmljdGlvbmFsQXJlYQ==",
            "partition_id": 1001,
            "role_name": "RmljdGlvbmFsUm9sZQ==",
            "role_id": "317823",
            "game_open_id": "fictional-game-openid-" + owner,
            "game_app_id": "1112123139",
            "device": "android",
            "area_id": 1001,
            "plat_id": 1,
            "flag": 0,
        },
        nickname="虚构昵称",
        avatar="https://example.invalid/avatar.jpg",
    )


async def collect(generator):
    return [item async for item in generator]


async def create(plugin):
    save(plugin)
    result = await collect(plugin.cmd_create_team(FakeEvent(sender=OWNER)))
    assert result[0].payload[0] == "plain"
    return plugin.store.teams()[0]

def texts(module, chain):
    return "".join(
        item.text for item in chain.chain if isinstance(item, module.Comp.Plain)
    )


def mentions(module, chain):
    return [item.qq for item in chain.chain if isinstance(item, module.Comp.At)]


def test_creation_requires_credential_and_captures_server_snapshot(
    tmp_path, monkeypatch
):
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch)

    async def scenario():
        denied = await collect(
            plugin.cmd_create_team(FakeEvent(sender=OWNER))
        )
        assert "登录" in denied[0].payload[1]
        assert not plugin.store.teams() and not http.calls
        team = await create(plugin)
        assert team["captain_qq"] == CAPTAIN
        assert team["formed_on"] == "2026-11-01"
        assert set(team["members"]) == {OWNER, CAPTAIN}
        assert plugin.store.points(team) == 13
        rows = module.reminder.member_rows(team, {})
        assert [(row["member_id"], row["points"]) for row in rows] == [
            ("22", 7),
            ("11", 3),
            ("33", 2),
            ("44", 1),
        ]
        assert http.calls == [(522109, OWNER), (522121, OWNER)]

    asyncio.run(scenario())


def test_daily_claim_scheduler_is_silent_deduplicates_per_slot_and_syncs_points(tmp_path, monkeypatch):
    module, plugin, context, http, now = setup(tmp_path, monkeypatch)
    http.only_owner = True
    http.scores = "3"

    async def scenario():
        assert plugin._claim_times() == ["09:50", "16:50", "20:50"]
        team = await create(plugin)
        await plugin._run_claims()
        # 每日签到积分之后，同一时刻还会尝试小队奖励。小队只有 3 分，未达任何档位，
        # 所以只出现成行礼 522113；写入后复查 521971 一次，再刷新小队积分。
        assert [flow for flow, _ in http.calls[2:]] == [
            522109, 521971, 522114, 521971,
            522109, 522121,
            522109, 521971, 522113, 521971,
            522109, 522121,
        ]
        assert plugin.store.get_team(team["team_id"])["gift_states"]["11"]["checkin"] == "done"
        assert plugin.store.day_record(team["team_id"])["claims"]["11"]["status"] == "claimed"
        assert plugin.store.day_record(team["team_id"])["claim_slots"] == ["09:50"]
        assert plugin.store.day_record(team["team_id"])["reward_slots"] == ["09:50"]
        assert context.sent == []
        http.scores = "4"
        calls = len(http.calls)
        # Same slot on the same day does not execute again.
        await plugin._run_claims()
        assert len(http.calls) == calls
        assert context.sent == []
        # Next derived slot (16:50) runs once, sees already claimed, does not refresh points.
        later = datetime(2026, 11, 8, 16, 50, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: later)
        plugin.store._clock = lambda: later
        plugin.activity.clock = lambda: later
        await plugin._run_claims()
        # 签到复查只剩 522109+521971；奖励已在上一时刻领过，本时刻只读不写。
        assert [flow for flow, _ in http.calls[calls:]] == [
            522109, 521971, 522109, 521971
        ]
        assert plugin.store.points(plugin.store.get_team(team["team_id"])) == 3
        assert plugin.store.day_record(team["team_id"])["claim_slots"] == ["09:50", "16:50"]
        assert plugin.store.day_record(team["team_id"])["reward_slots"] == ["09:50", "16:50"]
        assert context.sent == []
        calls = len(http.calls)
        plugin.store.update_settings({"reminder_times": []})
        assert plugin._claim_times() == []
        assert module.timeutil.next_fire(now, plugin._claim_times()) is None
        assert len(http.calls) == calls

    asyncio.run(scenario())


def test_auto_team_rewards_switch_off_keeps_daily_claim_only(tmp_path, monkeypatch):
    """关闭开关时，即使积分已达档位也不发出任何奖励写请求。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    plugin.store.update_settings({"auto_team_rewards": False})

    async def scenario():
        team = await create(plugin)
        await plugin._run_claims()
        flows = [flow for flow, _ in http.calls]
        assert 522113 not in flows
        assert not {522116, 522117, 522118, 522119, 522120} & set(flows)
        # 签到仍然照常执行，开关只影响奖励。
        assert 522114 in flows
        assert "reward_slots" not in plugin.store.day_record(team["team_id"])
        assert context.sent == []

    asyncio.run(scenario())


def test_auto_claimed_receipt_is_sent_once_then_stays_quiet(tmp_path, monkeypatch):
    """代领成功后，提醒里回执「已代为领取」，同一档位同一人当天只回执一次。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    http.only_owner = True
    http.scores = "13"

    async def scenario():
        team = await create(plugin)
        await plugin._run_claims()
        # 插件确实代领成功：成行礼与 10 分档都写进当天台账。
        auto_claimed = plugin.store.day_record(team["team_id"])["auto_claimed"]
        assert auto_claimed["gift"] == [OWNER]
        assert auto_claimed["10"] == [OWNER]

        await plugin._run_reminders()
        assert len(context.sent) == 1
        text = texts(module, context.sent[-1][1])
        assert "成行礼已代为领取。" in text
        assert "10 分档礼包已代为领取。" in text
        # 代领回执不该再出现「请前往活动页领取」的催促。
        assert "请前往活动页领取" not in text
        assert mentions(module, context.sent[-1][1]) == [OWNER, OWNER]

        # 同一档位同一人当天已回执过：后续时刻不再重复。
        assert plugin.store.day_record(team["team_id"])["auto_claimed_sent"] == {
            "gift": [OWNER], "10": [OWNER]
        }
        later = datetime(2026, 11, 9, 16, 50, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: later)
        plugin.store._clock = lambda: later
        plugin.activity.clock = lambda: later
        await plugin._run_reminders()
        assert context.sent == context.sent[:1]

    asyncio.run(scenario())


def test_auto_claimed_receipt_is_not_recorded_for_unconfirmed_or_already(
    tmp_path, monkeypatch
):
    """只有 claimed 才写代领台账；unconfirmed / already 不得声称已代为领取。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    http.only_owner = True
    http.scores = "13"
    # 写请求返回成功，但复查 remain 仍待领 → unconfirmed。
    http.flow_responses = {
        522113: {"ret": 0, "msg": "恭喜您获得了礼包"},
    }

    async def scenario():
        team = await create(plugin)
        original_post = http.post

        def never_flip(url, **kwargs):
            flow = int(kwargs["json"].get("flow_id", -1))
            response = original_post(url, **kwargs)
            if flow in {522113, 522116}:
                # 写成功也不让 holdList 归零，模拟复查仍未生效。
                http.reward_written.discard(flow)
            return response

        http.post = never_flip
        await plugin._run_claims()
        assert "auto_claimed" not in plugin.store.day_record(team["team_id"])
        await plugin._run_reminders()
        if context.sent:
            text = texts(module, context.sent[-1][1])
            assert "已代为领取" not in text

    asyncio.run(scenario())


def test_auto_team_rewards_claims_all_reached_tiers_once_per_slot(tmp_path, monkeypatch):
    """9 日、小队 13 分：领成行礼与 10 分档，50 分以上不发；同一天不重复领。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    http.only_owner = True
    http.scores = "13"

    async def scenario():
        team = await create(plugin)
        await plugin._run_claims()
        flows = [flow for flow, _ in http.calls]
        assert 522113 in flows
        assert 522116 in flows
        # 未达成的档位不下发，避免拿注定失败的条件去换 40006。
        assert not {522117, 522118, 522119, 522120} & set(flows)
        assert plugin.store.day_record(team["team_id"])["reward_slots"] == ["09:50"]
        assert context.sent == []

        # 同一时刻重跑：签到与奖励都不再发请求。
        calls = len(http.calls)
        await plugin._run_claims()
        assert len(http.calls) == calls

        # 下一个时刻：已经领过，只读不写。
        later = datetime(2026, 11, 9, 16, 50, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: later)
        plugin.store._clock = lambda: later
        plugin.activity.clock = lambda: later
        calls = len(http.calls)
        await plugin._run_claims()
        reward_flows = [flow for flow, _ in http.calls[calls:]]
        assert 522113 not in reward_flows and 522116 not in reward_flows
        assert plugin.store.day_record(team["team_id"])["reward_slots"] == ["09:50", "16:50"]

    asyncio.run(scenario())


def test_auto_team_rewards_skips_gift_before_day_eight(tmp_path, monkeypatch):
    """7 日：成行礼未开放，只领已达成的档位。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=7)
    http.only_owner = True
    http.scores = "13"

    async def scenario():
        await create(plugin)
        await plugin._run_claims()
        flows = [flow for flow, _ in http.calls]
        assert 522113 not in flows
        assert 522116 in flows
        assert context.sent == []

    asyncio.run(scenario())


def test_auto_team_rewards_skips_unbound_groups_and_personal_owners(tmp_path, monkeypatch):
    """解绑群的小队与按个人路径领取的所有者都不触发小队奖励或消费签到。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)

    async def scenario():
        team = await create(plugin)
        # 解绑小队所在的群 123456，绑定另一个空群 991（OWNER 的登录来源群设为 991）。
        plugin.store.update_settings(
            {"bindings": [{"platform_id": "aiocqhttp", "group_id": "991"}]}
        )
        existing = plugin.credentials.get(OWNER)
        plugin.credentials.save(
            OWNER,
            existing["headers"],
            verified=True,
            consent_at=existing["consent_at"],
            team_id=existing["team_id"],
            team_name=existing["team_name"],
            role=existing["role"],
            nickname=existing["nickname"],
            avatar=existing["avatar"],
            origin_platform_id="aiocqhttp",
            origin_group_id="991",
        )
        calls = len(http.calls)
        await plugin._run_claims()
        await plugin._run_paid_checkin()
        # 个人路径只领每日签到积分 522114，绝不碰小队奖励或消费签到 522115。
        new_flows = [flow for flow, _ in http.calls[calls:]]
        assert 522114 in new_flows
        assert not {522113, 522115, 522116, 522117, 522118, 522119, 522120} & set(new_flows)
        assert "reward_slots" not in plugin.store.day_record(team["team_id"])

    asyncio.run(scenario())


def test_all_done_sent_still_delivers_late_auto_claimed_receipt_without_card(
    tmp_path, monkeypatch
):
    """M7 回归：当天全员已签（all_done_sent=True）后才代领成功的礼包，下一条提醒仍发送文字回执且不重复发卡。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    http.only_owner = True
    http.scores = "13"

    async def scenario():
        team = await create(plugin)
        # 标记当天已发送过全员已签提醒。
        http.daily_done.add(OWNER)
        plugin.store.mark_all_done_sent(team["team_id"])
        # 随后自动领取成功代领了成行礼与 10 分档。
        await plugin._run_claims()
        assert plugin.store.day_record(team["team_id"])["auto_claimed"] == {
            "gift": [OWNER],
            "10": [OWNER],
        }

        context.sent.clear()
        await plugin._run_reminders()
        assert len(context.sent) == 1
        chain = context.sent[-1][1]
        text = texts(module, chain)
        assert "成行礼已代为领取。" in text
        assert "10 分档礼包已代为领取。" in text
        assert not any(isinstance(seg, module.Comp.Image) for seg in chain.chain)

        # 同一天下一时刻不再重复发送回执。
        context.sent.clear()
        await plugin._run_reminders()
        assert context.sent == []

    asyncio.run(scenario())


def test_initialize_backfills_missing_reward_flows_from_current_activity_url(
    tmp_path, monkeypatch
):
    """M4 回归：从 18 键旧配置升级启动时，自动只读解析当前活动页补齐成行礼与档位礼包流程号，不改动地址。"""
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch, day=7)
    http.only_owner = True
    http.scores = "24"

    async def scenario():
        await create(plugin)
        original_settings = plugin.store.settings_snapshot()
        legacy_18_flows = {
            k: v
            for k, v in original_settings["activity_flow_map"].items()
            if k not in {
                "team_gift",
                "team_points_10",
                "team_points_50",
                "team_points_100",
                "team_points_200",
                "team_points_300",
            }
        }
        assert len(legacy_18_flows) == 18
        plugin.store.update_settings({"activity_flow_map": legacy_18_flows})

        async def fake_parse(url):
            assert url == original_settings["activity_url"]
            return {
                "act_id": 31015,
                "flows": dict(original_settings["activity_flow_map"]),
            }

        monkeypatch.setattr(module, "parse_activity_page", fake_parse)
        await plugin.initialize()
        await plugin.terminate()

        after = plugin.store.settings_snapshot()
        assert after["activity_url"] == original_settings["activity_url"]
        assert after["activity_flow_map"]["team_gift"] == 522113
        assert after["activity_flow_map"]["team_points_10"] == 522116

        http.calls.clear()
        await plugin._run_claims()
        flows = [flow for flow, _ in http.calls]
        assert 522116 in flows

    asyncio.run(scenario())

def test_auto_claim_reflects_in_subsequent_reminder_without_mentioning_no_credential(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=5)
    http.reward_remains = {}

    async def scenario():
        team = await create(plugin)
        save(plugin, CAPTAIN)
        # Map CROSS (no credential); OWNER is claimed; CAPTAIN is not logged in to game.
        await collect(
            plugin.cmd_map_member(
                FakeEvent(sender=OWNER, message=[module.Comp.At(qq=CROSS)]), 3
            )
        )
        original_post = http.post

        def custom_post(url, **kwargs):
            flow = int(kwargs["json"].get("flow_id", -1))
            owner = kwargs["headers"]["T-OPENID"].removeprefix("fictional-openid-")
            http.daily_qualified = owner != CAPTAIN or flow != 521971
            return original_post(url, **kwargs)

        http.post = custom_post
        await plugin._run_claims()
        assert context.sent == []
        await plugin._run_reminders()
        assert len(context.sent) == 1
        # OWNER is done (not mentioned); CAPTAIN is pending (mentioned); CROSS has no credential (not mentioned).
        assert mentions(module, context.sent[-1][1]) == [CAPTAIN]
        assert plugin.store.day_record(team["team_id"])["claims"]["33"]["status"] == "no_credential"

    asyncio.run(scenario())

def test_cmd_claim_manual_outcomes_and_shared_team_lock(tmp_path, monkeypatch):
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch)

    async def scenario():
        team = await create(plugin)
        activity_url = plugin.store.settings_snapshot()["activity_url"]

        # 1. No credential member -> login prompt
        for number, target in [(3, CROSS), (4, WX)]:
            await collect(
                plugin.cmd_map_member(
                    FakeEvent(sender=OWNER, message=[module.Comp.At(qq=target)]), number
                )
            )
        reply = await collect(plugin.cmd_claim(FakeEvent(sender=CROSS)))
        assert "登录" in reply[0].payload[1]
        assert activity_url not in reply[0].payload[1]

        # 2. Not logged in to game -> reason + activity_url
        http.daily_qualified = False
        reply = await collect(plugin.cmd_claim(FakeEvent(sender=OWNER)))
        assert reply[0].payload[1] == f"{module.CLAIM_MESSAGES['not_logged_in']}\n{activity_url}"

        # 3. Failed (e.g. business error) -> reason + activity_url
        http.daily_qualified = True
        http.claim_ret = -3001
        reply = await collect(plugin.cmd_claim(FakeEvent(sender=OWNER)))
        assert reply[0].payload[1] == f"{module.CLAIM_MESSAGES['failed']}\n{activity_url}"

        # 4. Success -> CLAIM_MESSAGES["claimed"] and refreshes team points
        http.claim_ret = 0
        http.scores = "4,7,2,1"
        reply = await collect(plugin.cmd_claim(FakeEvent(sender=OWNER)))
        assert reply[0].payload[1] == module.CLAIM_MESSAGES["claimed"]
        assert plugin.store.points(plugin.store.get_team(team["team_id"])) == 14

        # 5. Already claimed -> CLAIM_MESSAGES["already"]
        reply = await collect(plugin.cmd_claim(FakeEvent(sender=OWNER)))
        assert reply[0].payload[1] == module.CLAIM_MESSAGES["already"]

        # 6. Concurrent trigger reuses team lock without duplicate 522114 requests
        http.daily_done.clear()
        gate = asyncio.Event()
        original_post = http.post

        class GatedResponse(Response):
            async def __aenter__(self):
                if self.wait:
                    await gate.wait()
                return self

        def gated_post(url, **kwargs):
            resp = original_post(url, **kwargs)
            flow = int(kwargs["json"].get("flow_id", -1))
            gated = GatedResponse(resp.payload)
            gated.wait = flow == 522114
            return gated

        http.post = gated_post
        before_522114 = sum(1 for flow, _ in http.calls if flow == 522114)
        t1 = asyncio.create_task(collect(plugin.cmd_claim(FakeEvent(sender=OWNER))))
        t2 = asyncio.create_task(collect(plugin.cmd_claim(FakeEvent(sender=OWNER))))
        await asyncio.sleep(0.02)
        gate.set()
        r1, r2 = await asyncio.gather(t1, t2)
        after_522114 = sum(1 for flow, _ in http.calls if flow == 522114)
        assert after_522114 - before_522114 == 1
        assert {r1[0].payload[1], r2[0].payload[1]} == {
            module.CLAIM_MESSAGES["claimed"],
            module.CLAIM_MESSAGES["already"],
        }

    asyncio.run(scenario())


def test_daily_claim_and_baseline_only_run_for_bound_groups(tmp_path, monkeypatch):
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    http.only_owner = True
    http.scores = "3"

    async def scenario():
        await create(plugin)
        http.calls.clear()
        plugin.store.unbind_group("aiocqhttp", "123456")
        await plugin._run_claims()
        await plugin._run_baseline()
        assert http.calls == []

        plugin.store.bind_group("aiocqhttp", "123456")
        await plugin._run_claims()
        assert any(flow == 522114 for flow, _ in http.calls)

    asyncio.run(scenario())


def test_manual_correspondence_controls_mentions_not_credentials(tmp_path, monkeypatch):
    module, plugin, context, http, now = setup(tmp_path, monkeypatch)

    async def scenario():
        team = await create(plugin)
        before = plugin.credentials.rows()
        unbound = await collect(
            plugin.cmd_join(FakeEvent(sender=OWNER, message=[module.Comp.At(qq=CROSS)]))
        )
        assert CROSS not in plugin.store.get_team(team["team_id"])["members"]
        assert unbound[0].payload[0] == "plain"
        for number, target in [(3, CROSS), (4, WX)]:
            await collect(
                plugin.cmd_map_member(
                    FakeEvent(sender=OWNER, message=[module.Comp.At(qq=target)]), number
                )
            )
        current = plugin.store.get_team(team["team_id"])
        assert current["activity_members"]["22"]["reminder_qq"] == CAPTAIN
        assert current["activity_members"]["33"]["reminder_qq"] == CROSS
        assert current["activity_members"]["44"]["reminder_qq"] == WX
        assert plugin.credentials.rows() == before
        await plugin._run_reminders()
        assert not {CROSS, WX} & set(mentions(module, context.sent[-1][1]))
        gift_calls = [owner for flow, owner in http.calls if flow == 521971]
        assert CROSS not in gift_calls and WX not in gift_calls

    asyncio.run(scenario())


def test_refresh_priority_failure_snapshot_and_manual_mark_no_points(
    tmp_path, monkeypatch
):
    _, plugin, _, http, _ = setup(tmp_path, monkeypatch)

    async def scenario():
        team = await create(plugin)
        save(plugin, CAPTAIN)
        await collect(plugin.cmd_mark(FakeEvent(sender=OWNER)))
        assert plugin.store.points(plugin.store.get_team(team["team_id"])) == 13
        await collect(plugin.cmd_status(FakeEvent(sender=OWNER)))
        assert (522109, CAPTAIN) in http.calls
        before = plugin.store.get_team(team["team_id"])
        http.scores = "1,2"
        reply = await collect(plugin.cmd_sync(FakeEvent(sender=OWNER)))
        assert reply[0].payload[0] == "plain"
        after = plugin.store.get_team(team["team_id"])
        assert after["synced_at"] == before["synced_at"]
        assert after["activity_members"] == before["activity_members"]
        assert after["server_points"] == before["server_points"]
        plugin.credentials.delete(OWNER)
        reply = await collect(plugin.cmd_sync(FakeEvent(sender=OWNER)))
        assert "登录" in reply[0].payload[1]
        assert http.calls[-1][1] == OWNER

    asyncio.run(scenario())


def test_invalid_credential_notice_only_mentions_invalid_owners_and_deduplicates(
    tmp_path, monkeypatch
):
    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day=9)

    async def scenario():
        team = await create(plugin)
        await collect(
            plugin.cmd_map_member(
                FakeEvent(sender=OWNER, message=[module.Comp.At(qq=CROSS)]), 3
            )
        )
        # 1) 仅 CROSS 对应的 33（GAME_OTHER）凭证失效，OWNER（登记人）已签且已领奖，CAPTAIN（队长）无凭证：
        #    提醒只 @ CROSS，不 @ CAPTAIN 或 OWNER。
        save(plugin, GAME_OTHER)
        http.daily_done.add(OWNER)
        http.claimed.add(OWNER)
        original_post = http.post

        def fail_only_game_other(url, **kwargs):
            owner = kwargs["headers"]["T-OPENID"].removeprefix("fictional-openid-")
            if owner == GAME_OTHER:
                return Response({"ret": 7001, "data": {}})
            return original_post(url, **kwargs)

        http.post = fail_only_game_other
        await plugin._run_reminders()
        notice = context.sent[-1][1]
        assert mentions(module, notice) == [CROSS]
        assert CAPTAIN not in mentions(module, notice)
        assert OWNER not in mentions(module, notice)
        assert plugin.credentials.get(GAME_OTHER)["invalid"] is True

        # 2) 多份凭证同时失效时，分别 @ 各自所有者并去重
        http.post = original_post
        save(plugin, CAPTAIN)
        http.fail = 7001
        await collect(plugin.cmd_sync(FakeEvent(sender=OWNER)))
        await plugin._run_reminders()
        notice2 = context.sent[-1][1]
        assert mentions(module, notice2) == [OWNER, CAPTAIN]
        assert "登录" in texts(module, notice2)
        assert plugin.credentials.get(OWNER)["invalid"] is True
        assert plugin.credentials.get(CAPTAIN)["invalid"] is True
        assert not plugin.store.get_team(team["team_id"]).get("pending_invalid_owners")
        old = len(http.calls)
        await plugin._run_reminders()
        assert len(http.calls) == old

    asyncio.run(scenario())


@pytest.mark.parametrize("day", [7, 8, 9])
def test_gift_notices_follow_current_owner_quota_on_every_normal_reminder(
    tmp_path, monkeypatch, day
):
    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day)

    async def scenario():
        team = await create(plugin)
        http.claimed.add(OWNER)
        await plugin._run_reminders()
        assert mentions(module, context.sent[-1][1]) == [OWNER]
        http.claimed.clear()
        await plugin._run_reminders()
        current = plugin.store.get_team(team["team_id"])
        assert current["gift_states"]["11"]["rewards"]["10"] == "unclaimed"
        assert mentions(module, context.sent[-1][1]) == (
            [OWNER, OWNER, OWNER] if day >= 8 else [OWNER, OWNER]
        )
        notice = texts(module, context.sent[-1][1])
        assert ("成行礼" in notice) is (day >= 8)
        assert "10 分档" in notice and "50 分档" not in notice
        http.claimed.add(OWNER)
        await plugin._run_reminders()
        assert mentions(module, context.sent[-1][1]) == [OWNER]

    asyncio.run(scenario())


def test_login_success_binds_old_manual_team_without_changing_owner(
    tmp_path, monkeypatch
):
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    legacy = plugin.store.create_team(
        umo="aiocqhttp:GroupMessage:123456",
        platform_id="aiocqhttp",
        group_id="123456",
        registrant=OWNER,
        name="虚构旧小队",
        points=99,
    )

    class Login:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def start(self):
            return b"fictional-qr-bytes"

        async def finish(self, owner, *, scope):
            return {
                "T-OPENID": "fictional-openid-" + owner,
                "T-ACCESS-TOKEN": "fictional-token-" + owner,
                "T-APPID": "101813972",
                "T-ACCOUNT-TYPE": "qc",
            }, {"verified": True, "team_id": 8123, "team_name": "虚构观测小队"}

    monkeypatch.setattr(module, "QRLogin", Login)

    async def scenario():
        event = FakeEvent(sender=OWNER, group_id="")
        await plugin._complete_login(
            event,
            OWNER,
            {"platform_id": "aiocqhttp", "consent_at": "2026-11-08T10:00:00+08:00"},
        )
        team = plugin.store.get_team(legacy["team_id"])
        assert str(team["server_team_id"]) == "8123"
        assert plugin.store.points(team) == 13
        assert team["name"] == "示例远帆 的小队"
        assert plugin.credentials.rows()[0]["owner_qq"] == OWNER
        assert [flow for flow, _ in http.calls] == [522109, 522121, 521971]

    asyncio.run(scenario())


def test_panel_mapping_validates_current_group_and_authentication(
    tmp_path, monkeypatch
):
    module, plugin, _, _, _ = setup(tmp_path, monkeypatch)

    async def scenario():
        team = await create(plugin)
        module.request.username = None
        assert (await plugin.panel_map_member(team["team_id"]))[2] == 401
        module.request.username = "admin"
        for invalid in ("not-digits", "1234", "012345678"):
            module.request.body = {"member_id": "33", "qq": invalid}
            res = await plugin.panel_map_member(team["team_id"])
            assert res[0] == "error" and res[2] == 400
        module.request.body = {"member_id": "33", "qq": "990000088"}
        res = await plugin.panel_map_member(team["team_id"])
        assert res[0] == "error" and res[2] == 400 and "本群" in res[1]
        module.request.body = {"member_id": "33", "qq": f" {CROSS} "}
        assert (await plugin.panel_map_member(team["team_id"])) == (
            "json",
            {"mapped": True},
        )
        module.request.body = {"points": 100}
        assert (await plugin.panel_sync_points(team["team_id"]))[2] == 400
        _, view = await plugin.panel_overview()
        row = next(m for m in view["teams"][0]["members"] if m["member_id"] == "33")
        assert row["qq"] == CROSS and row["points"] == 2
        assert view["teams"][0]["points_source"] == "server"

    asyncio.run(scenario())


def test_team_link_removed_and_reminder_uses_clean_activity_url(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch)
    save(plugin)

    async def scenario():
        # 1) 建队无需链接参数，存储与 overview 中不含 link 字段
        replies = await collect(plugin.cmd_create_team(FakeEvent(sender=OWNER)))
        assert "已绑定活动服务器小队" in replies[0].payload[1]
        team = plugin.store.teams()[0]
        assert "link" not in team

        # 2) 超核 链接 与 panel_set_link 已移除
        assert not hasattr(plugin, "cmd_set_link")
        assert not hasattr(plugin, "panel_set_link")
        assert not any(route.endswith("/link") for route in context.routes)

        # 3) 提醒消息末尾为设置中不含查询参数的活动页地址
        module.request.username = "admin"
        _, overview = await plugin.panel_overview()
        assert "link" not in overview["teams"][0]
        await plugin._run_reminders()
        sent_text = texts(module, context.sent[-1][1])
        activity_url = plugin.store.settings_snapshot()["activity_url"]
        assert activity_url == LINK
        assert "?" not in activity_url
        assert sent_text.endswith("\n" + activity_url)
        assert "team_inv_code" not in sent_text

    asyncio.run(scenario())

def test_reminder_text_multiline_no_unmapped_note_and_login_mode_prompts(
    tmp_path, monkeypatch
):
    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day=9)

    async def scenario():
        team = await create(plugin)
        save(plugin, CAPTAIN)
        plugin.credentials.mark_invalid(CAPTAIN)
        http.daily_done.add(OWNER)
        http.scores = "3,7,2,1"

        for idx, (p_on, g_on, expected_prompt) in enumerate(
            (
                (True, True, "在本群或私聊 Bot 发送「/超核 登录」"),
                (False, True, "在本群发送「/超核 登录」"),
                (True, False, "重新私聊 Bot 发送「超核 登录」"),
                (False, False, "在管理页面重新录入凭证"),
            )
        ):
            plugin.store.update_settings(
                {
                    "private_login_enabled": p_on,
                    "group_login_enabled": g_on,
                }
            )
            plugin.store.mark_credential_invalid(team["team_id"], CAPTAIN)
            await plugin._run_reminders()
            chain = context.sent[-1][1]
            # 渲染为带 @ 占位符的完整文本，验证分段换行
            rendered = "".join(
                item.text
                if isinstance(item, module.Comp.Plain)
                else f"@{item.qq}"
                if isinstance(item, module.Comp.At)
                else "[CARD]"
                for item in chain.chain
            )
            assert "未对应或退出提醒的队员不会被 @" not in rendered
            lines = rendered.splitlines()
            assert lines[0] == "【超核签到】示例远帆 的小队"
            if idx == 0:
                assert lines[1] == f"@{OWNER} 成行礼已满足条件且尚未领取，请前往活动页领取。"
                assert lines[2] == f"@{OWNER} 10 分档礼包已满足条件且尚未领取，请前往活动页领取。"
                invalid_line = lines[3]
                assert lines[4] == "[CARD]"
                assert lines[5] == LINK
            else:
                invalid_line = lines[1]
                assert lines[2] == "[CARD]"
                assert lines[3] == LINK
            assert invalid_line.startswith(
                f"活动凭证已失效，请凭证所有者{expected_prompt}："
            )
            assert f"@{CAPTAIN}" in invalid_line and f"@{OWNER}" not in invalid_line
    asyncio.run(scenario())

@pytest.mark.parametrize("unknown", [False, True])
def test_explicit_confirmation_refreshes_without_forcing_done(
    tmp_path, monkeypatch, unknown
):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch)

    async def scenario():
        team = await create(plugin)
        if unknown:
            http.daily_unknown.add(OWNER)
        await collect(plugin.cmd_mark(FakeEvent(sender=OWNER)))
        current = plugin.store.get_team(team["team_id"])
        assert current["gift_states"]["11"]["checkin"] == (
            "unknown" if unknown else "pending"
        )
        assert not plugin.store.day_record(team["team_id"])["done"]
        http.daily_unknown.clear()
        http.daily_done.add(OWNER)
        await collect(plugin.cmd_mark(FakeEvent(sender=OWNER)))
        assert plugin.store.member_checkin_days(team["team_id"]) == {"11": 1}
        assert (
            plugin.store.get_team(team["team_id"])["gift_states"]["11"]["checkin"]
            == "done"
        )
        assert not plugin.store.day_record(team["team_id"])["done"]

    asyncio.run(scenario())


def test_all_done_suppresses_subsequent_reminders_except_new_invalid_credential(
    tmp_path, monkeypatch
):
    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day=9)
    http.only_owner = True
    http.scores = "13"
    http.daily_done.add(OWNER)

    async def scenario():
        team = await create(plugin)
        await plugin._run_reminders()
        assert plugin.store.day_record(team["team_id"])["all_done_sent"]
        first_text = texts(module, context.sent[-1][1])
        assert "今天全员已签到，今天不再提醒。" in first_text
        assert "人次" not in first_text
        sent = len(context.sent)
        # 全员已签后，即使仍有未领取奖励，当天后续时刻也不再发送
        await plugin._run_reminders()
        assert len(context.sent) == sent
        # 唯一例外：当天出现新的凭证失效时，只发一条失效提示，不附卡片
        plugin.credentials.mark_invalid(OWNER)
        plugin.store.mark_credential_invalid(team["team_id"], OWNER)
        await plugin._run_reminders()
        assert len(context.sent) == sent + 1
        invalid_chain = context.sent[-1][1]
        assert "活动凭证已失效" in texts(module, invalid_chain)
        assert mentions(module, invalid_chain) == [OWNER]
        assert not any(
            isinstance(item, module.Comp.Image) for item in invalid_chain.chain
        )
        # 失效提示发出后，后续时刻继续静默
        await plugin._run_reminders()
        assert len(context.sent) == sent + 1

    asyncio.run(scenario())


@pytest.mark.parametrize("gate", ["optout", "unmapped", "absent", "credential"])
def test_personal_rewards_respect_mapping_membership_and_owner_gates(
    tmp_path, monkeypatch, gate
):
    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day=9)

    async def scenario():
        team = await create(plugin)
        http.daily_done.add(OWNER)
        if gate == "optout":
            plugin.store.leave_team(team["team_id"], OWNER)
        elif gate == "unmapped":
            team["activity_members"]["11"]["reminder_qq"] = None
            plugin.store.update_team(
                team["team_id"], activity_members=team["activity_members"]
            )
        elif gate == "absent":
            bot = context.get_platform_inst("aiocqhttp").bot
            bot.members = [
                mate for mate in bot.members if str(mate["user_id"]) != OWNER
            ]
        else:
            plugin.credentials.delete(OWNER)

        async def unchanged(team, members, **kwargs):
            return team, None

        monkeypatch.setattr(plugin, "_refresh_team", unchanged)
        await plugin._run_reminders()
        assert all(OWNER not in mentions(module, chain) for _, chain in context.sent)

    asyncio.run(scenario())


@pytest.mark.parametrize("points", [9, 10, 49, 50, 99, 100, 199, 200, 299, 300])
@pytest.mark.parametrize("claim", ["unclaimed", "claimed", "unknown"])
def test_reward_thresholds_require_known_personal_unclaimed_quota(
    tmp_path, monkeypatch, points, claim
):
    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day=7)
    http.only_owner = True
    http.scores = str(points)
    http.daily_done.add(OWNER)
    http.reward_remains = {
        str(flow): {"unclaimed": 1, "claimed": 0, "unknown": None}[claim]
        for flow in range(522116, 522121)
    }

    async def scenario():
        team = await create(plugin)
        plugin.store.set_goal(team["team_id"], 300)
        plugin.store.mark_tier_congrats_sent(
            team["team_id"], [10, 50, 100, 200, 300]
        )
        await plugin._run_reminders()
        expected = [
            tier
            for tier in (10, 50, 100, 200, 300)
            if points >= tier and claim == "unclaimed"
        ]
        if points >= 300 and not expected:
            assert context.sent == []
        else:
            message = context.sent[-1][1]
            assert mentions(module, message) == [OWNER] * len(expected)
            text = texts(module, message)
            for tier in (10, 50, 100, 200, 300):
                assert (f"{tier} 分档礼包" in text) is (tier in expected)
    asyncio.run(scenario())


@pytest.mark.parametrize("surface", ["private", "panel"])
def test_quoted_confirmation_and_revocation_use_authoritative_status(
    tmp_path, monkeypatch, surface
):
    module, plugin, _, http, now = setup(tmp_path, monkeypatch)

    async def scenario():
        team = await create(plugin)
        event = FakeEvent(
            sender=OWNER,
            text="已签",
            message=[
                module.Comp.Reply(
                    sender_id="42", message_str=module.reminder.REMINDER_MARKER
                )
            ],
        )
        await collect(plugin.on_group_message(event))
        assert (
            plugin.store.get_team(team["team_id"])["gift_states"]["11"]["checkin"]
            == "pending"
        )
        http.daily_done.add(OWNER)
        await collect(plugin.on_group_message(event))
        assert plugin.store.member_checkin_days(team["team_id"]) == {"11": 1}
        if surface == "private":
            await collect(
                plugin.cmd_delete_credential(FakeEvent(sender=OWNER, group_id=""))
            )
        else:
            module.request.username = "admin"
            module.request.body = {"owner_qq": OWNER}
            await plugin.panel_delete_credential()
        current = plugin.store.get_team(team["team_id"])
        assert "11" not in current["gift_states"]
        assert plugin.store.member_checkin_days(team["team_id"]) == {"11": 1}
        assert not plugin.store.day_record(team["team_id"])["done"]

    asyncio.run(scenario())


def test_issue7_delta_checkin_inference_priority_fallback_and_reuse(
    tmp_path, monkeypatch
):
    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day=8)

    async def scenario():
        # 1) 00:00 基准读取记录每名成员积分（11:3, 22:7, 33:2, 44:1）
        base_time = datetime(2026, 11, 8, 0, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: base_time)
        plugin.store._clock = lambda: base_time
        plugin.activity.clock = lambda: base_time
        team = await create(plugin)
        for number, target in [(3, CROSS), (4, WX)]:
            await collect(
                plugin.cmd_map_member(
                    FakeEvent(sender=OWNER, message=[module.Comp.At(qq=target)]), number
                )
            )
        await plugin._run_baseline()
        baseline, is_early = plugin.store.baseline_for_day(team["team_id"], "2026-11-08")
        assert baseline == {"11": 3, "22": 7, "33": 2, "44": 1}
        assert is_early is False

        # 2) 10:00 刷新：测试 Δ = 0, 1, 2, 3 及本人资格优先于积分推算
        #    11(OWNER，有本人凭证，521971 显示 pending，即使积分 Δ=1 也以本人资格为准 -> pending)
        #    22(CAPTAIN，无凭证，积分 7+1=8，Δ=1 -> 已签 · 积分推算)
        #    33(CROSS，无凭证，积分 2+2=4，Δ=2 -> 未知 · 积分异常)
        #    44(WX，无凭证，积分 1+3=4，Δ=3 -> 已签 · 积分推算)
        remind_time = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: remind_time)
        plugin.store._clock = lambda: remind_time
        plugin.activity.clock = lambda: remind_time
        http.claimed.add(OWNER)
        http.scores = "4,8,4,4"
        await plugin._run_reminders()
        team_now = plugin.store.get_team(team["team_id"])
        rows = module.reminder.member_rows(
            team_now,
            {},
            today="2026-11-08",
            credential_owners=plugin._credential_owners(team_now),
            baseline=baseline,
        )
        by_id = {r["member_id"]: r for r in rows}
        assert (by_id["11"]["checkin_status"], by_id["11"]["source_label"]) == ("pending", "官方记录")
        assert (by_id["22"]["checkin_status"], by_id["22"]["source_label"]) == ("done", "积分推算")
        assert (by_id["33"]["checkin_status"], by_id["33"]["source_label"]) == ("unknown", "积分异常")
        assert (by_id["44"]["checkin_status"], by_id["44"]["source_label"]) == ("done", "积分推算")
        # 提醒只 @ 未签的 OWNER(11)，不 @ 积分推算已签的 CAPTAIN(22)/WX(44) 或未知的 CROSS(33)
        assert mentions(module, context.sent[-1][1]) == [OWNER]

        # Δ=0 测试：33 积分原本为 2 时（重置当天的积分快照使 33=2，Δ=0 -> 未签 · 积分推算）
        plugin.store.record_daily_baseline(
            team["team_id"],
            {"11": 3, "22": 7, "33": 2, "44": 1},
            total_points=13,
            at=base_time,
        )
        http.scores = "4,8,2,4"
        team_zero, _ = await plugin._refresh_team(
            team_now, context.get_platform_inst("aiocqhttp").bot.members
        )
        rows_zero = module.reminder.member_rows(
            team_zero, {}, today="2026-11-08", baseline=baseline
        )
        by_id_zero = {r["member_id"]: r for r in rows_zero}
        assert (by_id_zero["33"]["checkin_status"], by_id_zero["33"]["source_label"]) == ("pending", "积分推算")
        claim_time = datetime(2026, 11, 8, 16, 50, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: claim_time)
        plugin.store._clock = lambda: claim_time
        plugin.activity.clock = lambda: claim_time
        http.scores = "4,8,3,4"
        http.claimed.add(OWNER)
        await plugin._run_claims()
        remind2_time = datetime(2026, 11, 8, 17, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: remind2_time)
        plugin.store._clock = lambda: remind2_time
        plugin.activity.clock = lambda: remind2_time
        calls_before_remind = len(http.calls)
        await plugin._run_reminders()
        # 提醒时刻刷 522109 + 522121，但 11 的 521971 复用自动领取结果，不再发 521971
        assert [f for f, _ in http.calls[calls_before_remind:]] == [522109, 522121]
        assert "全员已签到" in texts(module, context.sent[-1][1])
        sent_count = len(context.sent)
        await plugin._run_reminders()
        assert len(context.sent) == sent_count

        # 4) 次日（11月9日）无 00:05 当天基准时，回退到前一天最后一次读数，卡片标注“基准可能偏早”
        next_day = datetime(2026, 11, 9, 10, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: next_day)
        plugin.store._clock = lambda: next_day
        plugin.activity.clock = lambda: next_day
        http.scores = "5,9,3,4"
        base_9, early_9 = plugin.store.baseline_for_day(team["team_id"], "2026-11-09")
        assert base_9 == {"11": 4, "22": 8, "33": 3, "44": 4}
        assert early_9 is True
        team_9, _ = await plugin._refresh_team(
            plugin.store.get_team(team["team_id"]),
            context.get_platform_inst("aiocqhttp").bot.members,
        )
        team_9 = await plugin._refresh_gifts(team_9)
        rows_9 = module.reminder.member_rows(
            team_9,
            {},
            today="2026-11-09",
            credential_owners=plugin._credential_owners(team_9),
            baseline=base_9,
        )
        _, card_data_9 = module.reminder.compose_status_card(
            team=team_9,
            now=next_day,
            rows=rows_9,
            member_labels={},
            points=21,
            settings=plugin.store.settings_snapshot(),
            notes=[],
            baseline_early=early_9,
        )
        assert card_data_9["baseline_early"] is True
        assert "基准可能偏早" in card_data_9["source_note"]

        # 5) 次日（11月10日）小队没有任何可用凭证、读不到当日积分时：全员状态为未知
        day_10 = datetime(2026, 11, 10, 10, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: day_10)
        plugin.store._clock = lambda: day_10
        plugin.activity.clock = lambda: day_10
        plugin.credentials.mark_invalid(OWNER)
        team_10, _ = await plugin._refresh_team(
            plugin.store.get_team(team["team_id"]),
            context.get_platform_inst("aiocqhttp").bot.members,
        )
        team_10 = await plugin._refresh_gifts(team_10)
        base_10, _ = plugin.store.baseline_for_day(team["team_id"], "2026-11-10")
        rows_10 = module.reminder.member_rows(
            team_10,
            {},
            today="2026-11-10",
            credential_owners=plugin._credential_owners(team_10),
            baseline=base_10,
        )
        assert all(r["checkin_status"] == "unknown" for r in rows_10)

    asyncio.run(scenario())


def test_issue12_tier_congrats_single_and_multiple_tiers_once_per_month(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=7)

    async def scenario():
        http.scores = "2,3,1,1"  # total 7
        team = await create(plugin)
        http.daily_done.add(OWNER)
        await plugin._run_reminders()
        # 仅发送普通提醒，无档位恭喜卡
        assert len(context.sent) == 1
        assert "恭喜" not in texts(module, context.sent[-1][1])

        # 1) 跨过单个档位（10 分）：发送一张恭喜卡，@ 尚未确认领取该档的成员（OWNER 未领、CAPTAIN 无凭证未确认）
        context.sent.clear()
        t2 = datetime(2026, 11, 7, 17, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: t2)
        plugin.store._clock = lambda: t2
        plugin.activity.clock = lambda: t2
        http.scores = "5,5,1,1"  # total 12
        await plugin._run_reminders()
        congrats_chain = context.sent[0][1]
        assert "恭喜 示例远帆 的小队 达成 10 分档" in texts(module, congrats_chain)
        assert mentions(module, congrats_chain) == [OWNER, CAPTAIN]
        assert plugin.store.get_team(team["team_id"])["tier_congrats_sent"] == [10]

        # 同一档位本月不重复发送
        context.sent.clear()
        t3 = datetime(2026, 11, 7, 17, 30, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: t3)
        plugin.store._clock = lambda: t3
        plugin.activity.clock = lambda: t3
        await plugin._run_reminders()
        assert all("恭喜" not in texts(module, c) for _, c in context.sent)

        # 2) 一次跨过多个档位（50 分与 100 分，总分 105）：合并为一张恭喜卡片；
        #    OWNER 已领取 50 与 100 分档，因此恭喜卡只 @ 未确认领取的 CAPTAIN
        context.sent.clear()
        t4 = datetime(2026, 11, 7, 21, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: t4)
        plugin.store._clock = lambda: t4
        plugin.activity.clock = lambda: t4
        http.scores = "35,40,20,10"  # total 105
        http.claimed.add(OWNER)
        http.reward_remains = {"522116": 0, "522117": 0, "522118": 0}
        await plugin._run_reminders()
        congrats2 = context.sent[0][1]
        assert "恭喜 示例远帆 的小队 达成 50 / 100 分档" in texts(module, congrats2)
        assert mentions(module, congrats2) == [CAPTAIN]
        assert plugin.store.get_team(team["team_id"])["tier_congrats_sent"] == [
            10,
            50,
            100,
        ]

    asyncio.run(scenario())


def test_issue12_reward_goal_controls_reminders_and_unclaimed_notices(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)

    async def scenario():
        http.scores = "20,20,10,5"  # total 55
        team = await create(plugin)
        plugin.store.mark_tier_congrats_sent(team["team_id"], [10, 50])
        assert team["goal_points"] == 100

        # 1) 非法目标积分被拒绝
        bad = await collect(plugin.cmd_goal(FakeEvent(sender=OWNER), goal=80))
        assert "10、50、100、200 或 300" in bad[0].payload[1]
        module.request.username = "admin"
        module.request.body = {"goal_points": 80}
        assert (await plugin.panel_set_goal(team["team_id"]))[2] == 400

        # 2) 调到不高于当前积分（50 分）立即视为达标；OWNER 已领完奖励，CAPTAIN 无可用凭证 -> 达标后不发签到提醒
        ok = await collect(plugin.cmd_goal(FakeEvent(sender=OWNER), goal=50))
        assert "已达标" in ok[0].payload[1]
        http.claimed.add(OWNER)
        http.reward_remains = {"522116": 0, "522117": 0}
        context.sent.clear()
        await plugin._run_reminders()
        assert context.sent == []

        # 3) 达标后若有成员本人凭证可用且查询到有可领未领的奖励（OWNER 50 分档未领），仍在原提醒时刻发提醒，只 @ OWNER，不 @ 无凭证的 CAPTAIN
        http.claimed.clear()
        http.reward_remains = {"522116": 0, "522117": 1}
        await plugin._run_reminders()
        assert len(context.sent) == 1
        msg = context.sent[-1][1]
        assert mentions(module, msg) == [OWNER, OWNER]
        assert "尚未签到" not in texts(module, msg)
        assert "50 分档礼包" in texts(module, msg)

        # 4) 目标调高（200 分）后恢复签到提醒；管理面板也可修改目标
        module.request.body = {"goal_points": 200}
        res = await plugin.panel_set_goal(team["team_id"])
        assert res == ("json", {"goal_points": 200, "goal_reached": False})
        http.claimed.add(OWNER)
        http.reward_remains = {"522116": 0, "522117": 0}
        context.sent.clear()
        await plugin._run_reminders()
        assert len(context.sent) == 1
        assert "今天尚未签到" in texts(module, context.sent[-1][1])
        assert mentions(module, context.sent[-1][1]) == [OWNER]

        # 5) 达标后自动签到（#4）照常运行且不发群消息
        plugin.store.set_goal(team["team_id"], 50)
        context.sent.clear()
        await plugin._run_claims()
        assert context.sent == []
        assert plugin.store.day_record(team["team_id"])["claims"]["11"]["status"] == "claimed"

    asyncio.run(scenario())


def test_issue12_monthly_summary_at_end_day_noon_once_per_server_team(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=30)
    http.scores = "15,25,10,8"  # total 58 (< 100, still receives monthly summary)

    async def scenario():
        team = await create(plugin)
        # 验证 _next_summary 计算为活动结束日 12:00
        morning = datetime(2026, 11, 30, 10, 0, tzinfo=TZ)
        assert plugin._next_summary(morning) == datetime(2026, 11, 30, 12, 0, tzinfo=TZ)
        afternoon = datetime(2026, 11, 30, 12, 1, tzinfo=TZ)
        assert plugin._next_summary(afternoon) is None

        await plugin._run_monthly_summary()
        assert len(context.sent) == 1
        text = texts(module, context.sent[-1][1])
        assert "本月集结助力总结：总积分 58 分（达成 10 / 50 分档）" in text
        assert plugin.store.get_team(team["team_id"])["monthly_summary_sent"] is True

        # 每个小队只发一次
        await plugin._run_monthly_summary()
        assert len(context.sent) == 1

    asyncio.run(scenario())


def test_issue26_two_state_binding_model_and_bot_admin_commands(
    tmp_path, monkeypatch
):
    import importlib
    import types

    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=30)
    binding = importlib.import_module(module.__package__ + ".core.binding")
    umo = "aiocqhttp:GroupMessage:123456"
    group_obj = types.SimpleNamespace(group_owner=CAPTAIN, group_admins=[OWNER])
    logged_commands: list[str] = []
    monkeypatch.setattr(
        plugin,
        "_log_command",
        lambda event, command: logged_commands.append(f"{event.get_group_id() or 'private'}:{command}"),
    )

    async def scenario():
        save(plugin, OWNER)
        team = await create(plugin)

        # 1) 已绑定群内：群主、群管理员发「开启 / 关闭」回复「需要 Bot 管理员」；Bot 管理员发「开启」回复「本群已开启」。
        for sender in (CAPTAIN, OWNER, CROSS):
            ev = FakeEvent(sender=sender, admin=False, group=group_obj)
            assert (await collect(plugin.cmd_enable(ev)))[0].payload[1] == "需要 Bot 管理员"
            assert (await collect(plugin.cmd_disable(ev)))[0].payload[1] == "需要 Bot 管理员"

        admin_ev = FakeEvent(admin=True, group=group_obj)
        assert (await collect(plugin.cmd_enable(admin_ev)))[0].payload[1] == "本群已开启"

        # 2) Bot 管理员发「超核 关闭」等同解绑，保留小队记录与凭证；未绑定状态下所有非开启命令、被动回复和后台任务均不执行，且不写命令日志。
        dis = await collect(plugin.cmd_disable(admin_ev))
        assert "已关闭本群超核功能" in dis[0].payload[1]
        assert not plugin.store.is_bound("aiocqhttp", "123456")
        assert plugin.store.get_team(team["team_id"]) is not None
        assert plugin.credentials.usable(OWNER) is not None

        logged_commands.clear()
        # 未绑定群里非 Bot 管理员（含群主、群管、普通成员）发「超核 开启」被过滤器直接拦截，不唤醒、不回复、不记日志。
        for sender in (CAPTAIN, OWNER, CROSS):
            ev = FakeEvent(sender=sender, admin=False, group=group_obj, text="超核 开启")
            assert binding.BoundGroupFilter(False).filter(ev, {}) is False
            assert await collect(plugin.cmd_enable(ev)) == []

        assert await collect(plugin.cmd_disable(admin_ev)) == []
        assert await collect(plugin.cmd_create_team(FakeEvent(sender=OWNER))) == []
        assert await collect(plugin.cmd_status(FakeEvent(sender=OWNER))) == []
        assert await collect(plugin.cmd_sync(FakeEvent(sender=OWNER))) == []
        assert await collect(plugin.cmd_goal(FakeEvent(sender=OWNER), goal=200)) == []
        assert await collect(
            plugin.cmd_map_member(
                FakeEvent(sender=OWNER, message=[module.Comp.At(qq=CROSS)]), 3
            )
        ) == []
        assert await collect(plugin.cmd_join(FakeEvent(sender=CROSS))) == []
        assert await collect(plugin.cmd_leave(FakeEvent(sender=OWNER))) == []
        assert await collect(plugin.cmd_dissolve(FakeEvent(sender=OWNER))) == []
        assert await collect(plugin.cmd_delete_team(admin_ev)) == []
        assert await collect(plugin.cmd_mark(FakeEvent(sender=OWNER))) == []
        reply_ev = FakeEvent(
            sender=OWNER,
            text="已签",
            message=[module.Comp.Reply(sender_id="42", message_str="【超核签到】示例远帆 的小队")],
        )
        assert await collect(plugin.on_group_message(reply_ev)) == []
        assert await collect(plugin.cmd_claim(FakeEvent(sender=OWNER))) == []
        assert await collect(plugin.cmd_unmark(FakeEvent(sender=OWNER))) == []
        assert logged_commands == []

        http.calls.clear()
        context.sent.clear()
        await plugin._run_reminders()
        await plugin._run_claims()
        await plugin._run_baseline()
        await plugin._run_monthly_summary()
        assert context.sent == []
        assert http.calls == []

        # 3) Bot 管理员在未绑定群发「超核 开启」通过过滤器并重新绑定，原有小队记录立即恢复可用。
        enable_ev = FakeEvent(admin=True, group=group_obj, text="超核 开启")
        assert binding.BoundGroupFilter(False).filter(enable_ev, {}) is True
        en = await collect(plugin.cmd_enable(enable_ev))
        assert "已开启本群超核功能" in en[0].payload[1]
        assert plugin.store.is_bound("aiocqhttp", "123456") is True
        assert logged_commands == ["123456:开启"]
        assert (await collect(plugin.cmd_status(FakeEvent(sender=OWNER))))[0].payload[0] == "chain"

    asyncio.run(scenario())


def test_issue17_reminder_title_newline_and_card_omits_source_label_and_splits_goal_caption(
    tmp_path, monkeypatch
):
    from jinja2.sandbox import SandboxedEnvironment

    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day=8)

    async def scenario():
        base_time = datetime(2026, 11, 8, 0, 5, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: base_time)
        plugin.store._clock = lambda: base_time
        plugin.activity.clock = lambda: base_time
        team = await create(plugin)
        await plugin._run_baseline()

        remind_time = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: remind_time)
        plugin.store._clock = lambda: remind_time
        plugin.activity.clock = lambda: remind_time
        # 11(OWNER) 本人资格已签，22(CAPTAIN) 积分推算已签（7->8），33 未签，44 未对应
        http.daily_done.add(OWNER)
        http.scores = "4,8,2,1"
        await collect(
            plugin.cmd_map_member(
                FakeEvent(sender=OWNER, message=[module.Comp.At(qq=CROSS)]), 3
            )
        )
        context.sent.clear()
        await plugin._run_reminders()
        chain = context.sent[-1][1]
        rendered_msg = "".join(
            item.text
            if isinstance(item, module.Comp.Plain)
            else f"@{item.qq}"
            if isinstance(item, module.Comp.At)
            else "[CARD]"
            for item in chain.chain
        )
        msg_lines = rendered_msg.splitlines()
        # 1) 提醒文本标题后紧跟换行，第二行才是尚未签到与 @
        assert msg_lines[0] == "【超核签到】示例远帆 的小队"
        assert msg_lines[1] == f"今天尚未签到：@{CROSS}"

        # 全员已签与达标领奖提醒同样标题单独一行
        all_done_lines = module.reminder.all_done_text(
            "示例远帆 的小队", 5, 4, verified=True
        ).splitlines()
        assert all_done_lines[0] == "【超核签到】示例远帆 的小队"
        assert all_done_lines[1].startswith("今天全员已签到")

        # 2) 群卡片恢复签到来源标签（#20 取代 #17 该条，「本人资格」改为「官方记录」），目标与下一档分两行显示
        team_now = plugin.store.get_team(team["team_id"])
        baseline, early = plugin.store.baseline_for_day(
            team["team_id"], "2026-11-08"
        )
        rows = module.reminder.member_rows(
            team_now,
            {},
            today="2026-11-08",
            credential_owners=plugin._credential_owners(team_now),
            baseline=baseline,
        )
        for theme in ("light", "dark"):
            tmpl, card_data = module.reminder.compose_status_card(
                team=team_now,
                now=remind_time,
                rows=rows,
                member_labels={},
                points=15,
                settings={**plugin.store.settings_snapshot(), "card_theme": theme},
                notes=[],
                baseline_early=early,
            )
            assert card_data["goal_caption"] == "目标 100 分（差 85 分）"
            assert card_data["caption"] == "下一档 50 分，还差 35 分"
            html = SandboxedEnvironment().from_string(tmpl).render(**card_data)
            body = html.split("<body>", 1)[1]
            assert "本人资格" not in body
            assert "已签 · 官方记录" in body
            assert "已签 · 积分推算" in body
            assert "未签 · 积分推算" in body
            assert '<p class="caption">目标 100 分（差 85 分）</p>' in body
            assert '<p class="caption">下一档 50 分，还差 35 分</p>' in body

        # 3) 管理页 overview 仍保留 source 与 source_label
        module.request.username = "admin"
        _, overview = await plugin.panel_overview()
        panel_members = {
            m["member_id"]: m for m in overview["teams"][0]["members"]
        }
        assert panel_members["11"]["source_label"] == "官方记录"
        assert panel_members["22"]["source_label"] == "积分推算"

    asyncio.run(scenario())


def test_issue18_self_confirmation_without_credential_and_unmark_and_priority(
    tmp_path, monkeypatch
):
    from jinja2.sandbox import SandboxedEnvironment

    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day=8)

    async def scenario():
        # 00:05 记录基准积分（11:3, 22:7, 33:2, 44:1）
        base_time = datetime(2026, 11, 8, 0, 5, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: base_time)
        plugin.store._clock = lambda: base_time
        plugin.activity.clock = lambda: base_time
        team = await create(plugin)
        for number, target in [(3, CROSS), (4, WX)]:
            await collect(
                plugin.cmd_map_member(
                    FakeEvent(sender=OWNER, message=[module.Comp.At(qq=target)]), number
                )
            )
        await plugin._run_baseline()

        remind_time = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: remind_time)
        plugin.store._clock = lambda: remind_time
        plugin.activity.clock = lambda: remind_time
        # 11(OWNER，有本人凭证，521971 pending)
        # 22(CAPTAIN，无凭证，Δ=0 -> pending · 积分推算)
        # 33(CROSS，无凭证，Δ=0 -> pending · 积分推算)
        # 44(WX，无凭证，Δ=1 -> done · 积分推算)
        http.claimed.add(OWNER)
        http.scores = "3,7,2,2"

        # 1) 有本人凭证的 OWNER 发送 超核 已签：只触发同步，状态以 521971 为准（pending），且不能手动撤销
        calls_before = len(http.calls)
        res_owner_mark = await collect(plugin.cmd_mark(FakeEvent(sender=OWNER)))
        assert "活动服务器显示今天尚未签到" in res_owner_mark[0].payload[1]
        assert len(http.calls) > calls_before
        assert OWNER not in plugin.store.day_record(team["team_id"], "2026-11-08")["done"]
        res_owner_unmark = await collect(plugin.cmd_unmark(FakeEvent(sender=OWNER)))
        assert "服务器签到状态不能手动撤销" in res_owner_unmark[0].payload[1]

        # 2) 无本人凭证的 CAPTAIN 发送 超核 已签，CROSS 回复提醒“已签”：
        #    记为当天已签（本人确认），优先于积分推算（Δ=0），不发网络请求，不改变积分
        calls_before = len(http.calls)
        points_before = plugin.store.points(plugin.store.get_team(team["team_id"]))
        res_cap_mark = await collect(plugin.cmd_mark(FakeEvent(sender=CAPTAIN)))
        assert "已记录：今天已签到（本人确认）" in res_cap_mark[0].payload[1]
        reply_event = FakeEvent(
            sender=CROSS,
            text="已签",
            message=[
                module.Comp.Reply(
                    sender_id="42", message_str=module.reminder.REMINDER_MARKER
                )
            ],
        )
        res_cross_reply = await collect(plugin.on_group_message(reply_event))
        assert "已记录：今天已签到（本人确认）" in res_cross_reply[0].payload[1]
        assert len(http.calls) == calls_before
        assert plugin.store.points(plugin.store.get_team(team["team_id"])) == points_before
        assert plugin.store.member_checkin_days(team["team_id"]) == {"44": 1}

        # 提醒不 @ 已本人确认的 CAPTAIN 与 CROSS，只 @ 未签的 OWNER
        context.sent.clear()
        await plugin._run_reminders()
        assert mentions(module, context.sent[-1][1]) == [OWNER]

        # 管理页与群卡片均显示来源“本人确认”（#20）
        module.request.username = "admin"
        _, overview = await plugin.panel_overview()
        panel_members = {
            m["member_id"]: m for m in overview["teams"][0]["members"]
        }
        assert (panel_members["22"]["checkin_status"], panel_members["22"]["source_label"]) == (
            "done",
            "本人确认",
        )
        assert (panel_members["33"]["checkin_status"], panel_members["33"]["source_label"]) == (
            "done",
            "本人确认",
        )
        team_now = plugin.store.get_team(team["team_id"])
        baseline, early = plugin.store.baseline_for_day(team["team_id"], "2026-11-08")
        rows = module.reminder.member_rows(
            team_now,
            plugin.store.day_record(team["team_id"], "2026-11-08")["done"],
            today="2026-11-08",
            credential_owners=plugin._credential_owners(team_now),
            baseline=baseline,
        )
        tmpl, card_data = module.reminder.compose_status_card(
            team=team_now,
            now=remind_time,
            rows=rows,
            member_labels={},
            points=points_before,
            settings=plugin.store.settings_snapshot(),
            notes=[],
            baseline_early=early,
        )
        card_body = SandboxedEnvironment().from_string(tmpl).render(**card_data).split("<body>", 1)[1]
        assert "已签 · 本人确认" in card_body

        # 3) 超核 撤销 后恢复为积分推算未签，下一条提醒重新 @ CAPTAIN
        res_cap_unmark = await collect(plugin.cmd_unmark(FakeEvent(sender=CAPTAIN)))
        assert "已撤销今天的本人确认" in res_cap_unmark[0].payload[1]
        res_cap_unmark_again = await collect(plugin.cmd_unmark(FakeEvent(sender=CAPTAIN)))
        assert "今天没有可撤销的本人确认" in res_cap_unmark_again[0].payload[1]
        context.sent.clear()
        await plugin._run_reminders()
        assert mentions(module, context.sent[-1][1]) == [CAPTAIN, OWNER]

        # 4) 次日自然失效：CROSS 在 11-08 的本人确认不会带到 11-09
        next_day = datetime(2026, 11, 9, 10, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: next_day)
        plugin.store._clock = lambda: next_day
        plugin.activity.clock = lambda: next_day
        context.sent.clear()
        await plugin._run_reminders()
        assert CROSS in mentions(module, context.sent[-1][1])

    asyncio.run(scenario())


def test_issue19_credential_identities_and_panel_member_checkin(
    tmp_path, monkeypatch
):
    from jinja2.sandbox import SandboxedEnvironment

    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day=8)

    async def scenario():
        base_time = datetime(2026, 11, 8, 0, 5, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: base_time)
        plugin.store._clock = lambda: base_time
        plugin.activity.clock = lambda: base_time
        team = await create(plugin)
        await collect(
            plugin.cmd_map_member(
                FakeEvent(sender=OWNER, message=[module.Comp.At(qq=CROSS)]), 3
            )
        )
        await plugin._run_baseline()

        remind_time = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: remind_time)
        plugin.store._clock = lambda: remind_time
        plugin.activity.clock = lambda: remind_time
        http.claimed.add(OWNER)
        http.scores = "3,7,2,1"

        # 1) 凭证列表接口返回两组身份信息（扫码账号活动昵称头像 + 关联群成员名片/昵称与头像），缺失字段按约定回退
        plugin.credentials.save(
            GAME_OTHER,
            {
                "T-OPENID": "fictional-openid-" + GAME_OTHER,
                "T-ACCESS-TOKEN": "fictional-token-" + GAME_OTHER,
                "T-APPID": "101813972",
                "T-ACCOUNT-TYPE": "qc",
            },
            verified=True,
            consent_at="2026-11-01T00:00:00+08:00",
            team_id=8123,
            team_name="虚构观测小队",
            initiator_qq=CROSS,
            role={},
            nickname="",
            avatar="",
        )
        # 立即标为失效以便 33(CROSS) 属于“无可用本人凭证”并可测试无昵称记录的回退与群成员名片
        plugin.credentials.mark_invalid(GAME_OTHER)
        OUTSIDER = "990000088"
        plugin.credentials.save(
            OUTSIDER,
            {
                "T-OPENID": "fictional-openid-" + OUTSIDER,
                "T-ACCESS-TOKEN": "fictional-token-" + OUTSIDER,
                "T-APPID": "101813972",
                "T-ACCOUNT-TYPE": "qc",
            },
            verified=True,
            consent_at="2026-11-01T00:00:00+08:00",
            team_id=None,
            team_name=None,
            initiator_qq="990000077",
            role={},
            nickname="",
            avatar="",
        )
        bot = context.get_platform_inst("aiocqhttp").bot
        bot.members = [
            {"user_id": "42", "card": "示例机器人"},
            {"user_id": OWNER, "card": "示例群松果"},
            {"user_id": CAPTAIN, "card": "", "nickname": "示例昵称远帆"},
            {"user_id": CROSS, "card": "示例群云雀"},
            {"user_id": WX, "card": "示例群苔原"},
        ]
        module.request.username = "admin"
        _, cred_resp = await plugin.panel_credentials()
        by_owner = {row["owner_qq"]: row for row in cred_resp["credentials"]}
        assert by_owner[OWNER]["nickname"] == "示例松果"
        assert by_owner[OWNER]["avatar"] == ""
        assert by_owner[OWNER]["initiator_qq"] == OWNER
        assert by_owner[OWNER]["initiator_label"] == "示例群松果"
        assert by_owner[OWNER]["initiator_avatar"] == f"https://q1.qlogo.cn/g?b=qq&nk={OWNER}&s=100"
        # GAME_OTHER 记录自身 nickname 为空，从已登记小队成员回退到“示例云雀”，发起人为 CROSS（群名片“示例群云雀”）
        assert by_owner[GAME_OTHER]["nickname"] == "示例云雀"
        assert by_owner[GAME_OTHER]["avatar"] == ""
        assert by_owner[GAME_OTHER]["initiator_qq"] == CROSS
        assert by_owner[GAME_OTHER]["initiator_label"] == "示例群云雀"
        assert by_owner[GAME_OTHER]["initiator_avatar"] == f"https://q1.qlogo.cn/g?b=qq&nk={CROSS}&s=100"
        # OUTSIDER 无活动昵称且发起人不在群成员列表中，双列均回退为各自的 QQ 号
        assert by_owner[OUTSIDER]["nickname"] == OUTSIDER
        assert by_owner[OUTSIDER]["avatar"] == ""
        assert by_owner[OUTSIDER]["initiator_qq"] == "990000077"
        assert by_owner[OUTSIDER]["initiator_label"] == "990000077"
        assert by_owner[OUTSIDER]["initiator_avatar"] == "https://q1.qlogo.cn/g?b=qq&nk=990000077&s=100"

        # 2) 面板标记与撤销接口鉴权与拒绝条件：未登录拒绝、有可用本人凭证拒绝、未对应群成员拒绝
        module.request.username = None
        assert (await plugin.panel_checkin_member(team["team_id"]))[2] == 401
        module.request.username = "admin"
        # 11(OWNER) 有可用本人凭证 -> 400 拒绝
        module.request.body = {"member_id": "11", "done": True}
        res_cred = await plugin.panel_checkin_member(team["team_id"])
        assert res_cred[0] == "error" and res_cred[2] == 400
        # 44(未对应) -> 400 拒绝
        module.request.body = {"member_id": "44", "done": True}
        res_unmapped = await plugin.panel_checkin_member(team["team_id"])
        assert res_unmapped[0] == "error" and res_unmapped[2] == 400

        # 3) 对已对应且无可用凭证的 22(CAPTAIN) 与 33(CROSS，凭证已失效) 标记今日已签：
        #    记为已签（管理员确认），不改积分，不计入月度已核实签到天数，之后的提醒不 @ 他们
        points_before = plugin.store.points(plugin.store.get_team(team["team_id"]))
        module.request.body = {"member_id": "22", "done": True}
        res_mark_22 = await plugin.panel_checkin_member(team["team_id"])
        assert res_mark_22 == ("json", {"done": True, "source": "admin"})
        module.request.body = {"member_id": "33", "done": True}
        res_mark_33 = await plugin.panel_checkin_member(team["team_id"])
        assert res_mark_33 == ("json", {"done": True, "source": "admin"})
        assert plugin.store.points(plugin.store.get_team(team["team_id"])) == points_before
        assert plugin.store.member_checkin_days(team["team_id"]) == {}

        # 管理页 overview 与群卡片均显示来源“管理员确认”（#20）
        _, overview = await plugin.panel_overview()
        panel_members = {m["member_id"]: m for m in overview["teams"][0]["members"]}
        assert (panel_members["22"]["checkin_status"], panel_members["22"]["source_label"]) == (
            "done",
            "管理员确认",
        )
        assert panel_members["11"]["has_usable_credential"] is True
        assert panel_members["22"]["has_usable_credential"] is False
        assert panel_members["33"]["has_credential"] is True
        assert panel_members["33"]["has_usable_credential"] is False

        team_now = plugin.store.get_team(team["team_id"])
        baseline, early = plugin.store.baseline_for_day(team["team_id"], "2026-11-08")
        rows = module.reminder.member_rows(
            team_now,
            plugin.store.day_record(team["team_id"], "2026-11-08")["done"],
            today="2026-11-08",
            credential_owners=plugin._credential_owners(team_now),
            usable_credential_owners=plugin._usable_credential_owners(team_now),
            baseline=baseline,
        )
        tmpl, card_data = module.reminder.compose_status_card(
            team=team_now,
            now=remind_time,
            rows=rows,
            member_labels={},
            points=points_before,
            settings=plugin.store.settings_snapshot(),
            notes=[],
            baseline_early=early,
        )
        card_body = SandboxedEnvironment().from_string(tmpl).render(**card_data).split("<body>", 1)[1]
        assert "已签 · 管理员确认" in card_body

        context.sent.clear()
        await plugin._run_reminders()
        assert mentions(module, context.sent[-1][1]) == [OWNER]

        # 4) 面板撤销后恢复未签，下一条提醒重新 @ CAPTAIN；队员本人也可在群里用 超核 撤销 撤销管理员确认
        module.request.body = {"member_id": "22", "done": False}
        res_unmark_22 = await plugin.panel_checkin_member(team["team_id"])
        assert res_unmark_22 == ("json", {"done": False, "unmarked": True})
        context.sent.clear()
        await plugin._run_reminders()
        assert mentions(module, context.sent[-1][1]) == [CAPTAIN, OWNER]

        # 5) 次日自动失效：CROSS 在 11-08 的管理员确认在 11-09 失效
        next_day = datetime(2026, 11, 9, 10, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: next_day)
        plugin.store._clock = lambda: next_day
        plugin.activity.clock = lambda: next_day
        context.sent.clear()
        await plugin._run_reminders()
        assert CROSS in mentions(module, context.sent[-1][1])

    asyncio.run(scenario())


def test_issue20_source_labels_and_unknown_reasons_shared_across_panel_and_card(
    tmp_path, monkeypatch
):
    from jinja2.sandbox import SandboxedEnvironment

    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day=8)

    async def scenario():
        base_time = datetime(2026, 11, 8, 0, 5, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: base_time)
        plugin.store._clock = lambda: base_time
        plugin.activity.clock = lambda: base_time
        team = await create(plugin)
        await collect(
            plugin.cmd_map_member(
                FakeEvent(sender=OWNER, message=[module.Comp.At(qq=CROSS)]), 3
            )
        )
        await plugin._run_baseline()

        remind_time = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: remind_time)
        plugin.store._clock = lambda: remind_time
        plugin.activity.clock = lambda: remind_time

        # 准备五种来源与未知原因场景：
        # 1) 四个已完成/待签来源：官方记录、积分推算、本人确认、管理员确认
        http.daily_done.add(OWNER)
        http.scores = "4,8,2,1"
        await collect(plugin.cmd_mark(FakeEvent(sender=CAPTAIN)))  # 22 本人确认
        module.request.username = "admin"
        module.request.body = {"member_id": "33", "done": True}
        await plugin.panel_checkin_member(team["team_id"])  # 33 管理员确认
        await plugin._run_reminders()

        _, overview = await plugin.panel_overview()
        panel_by_id = {m["member_id"]: m for m in overview["teams"][0]["members"]}
        assert (panel_by_id["11"]["checkin_status"], panel_by_id["11"]["source_label"]) == (
            "done",
            "官方记录",
        )
        assert (panel_by_id["22"]["checkin_status"], panel_by_id["22"]["source_label"]) == (
            "done",
            "本人确认",
        )
        assert (panel_by_id["33"]["checkin_status"], panel_by_id["33"]["source_label"]) == (
            "done",
            "管理员确认",
        )
        assert (panel_by_id["44"]["checkin_status"], panel_by_id["44"]["source_label"]) == (
            "pending",
            "积分推算",
        )
        team_now = plugin.store.get_team(team["team_id"])
        baseline, early = plugin.store.baseline_for_day(team["team_id"], "2026-11-08")
        rows = module.reminder.member_rows(
            team_now,
            plugin.store.day_record(team["team_id"], "2026-11-08")["done"],
            today="2026-11-08",
            credential_owners=plugin._credential_owners(team_now),
            usable_credential_owners=plugin._usable_credential_owners(team_now),
            baseline=baseline,
        )
        assert [
            (r["member_id"], r["checkin_status"], r["source_label"]) for r in rows
        ] == [
            (
                m["member_id"],
                m["checkin_status"],
                m["source_label"],
            )
            for m in overview["teams"][0]["members"]
        ]
        tmpl, card_data = module.reminder.compose_status_card(
            team=team_now,
            now=remind_time,
            rows=rows,
            member_labels={},
            points=15,
            settings=plugin.store.settings_snapshot(),
            notes=[],
            baseline_early=early,
        )
        body = SandboxedEnvironment().from_string(tmpl).render(**card_data).split("<body>", 1)[1]
        assert "本人资格" not in body
        for expected in (
            "已签 · 官方记录",
            "已签 · 本人确认",
            "已签 · 管理员确认",
            "未签 · 积分推算",
        ):
            assert expected in body

        # 2) 逐一核验五个「未知」原因分支，且管理页与群卡片一致
        # - 11: 有可用本人凭证，但当日本人查询失败，且无基准无法积分推算 -> 查询失败
        # - 22: 曾有本人凭证但已失效，且无基准 -> 凭证失效
        # - 33: 无凭证，今日已同步但不在基准中 -> 今日无基准
        # - 44: 无凭证，今日已同步、在基准中但 Δ=5 超出 0/1/3 -> 积分异常
        unknown_team = {
            **team_now,
            "synced_at": "2026-11-08T10:00:00+08:00",
            "gift_states": {
                "11": {
                    "status": "unknown",
                    "checked_at": "2026-11-08T10:00:00+08:00",
                    "month": "2026-11",
                    "credential_revision": "a" * 32,
                    "rewards": {},
                    "checkin": "unknown",
                },
                "22": {
                    "status": "claimed",
                    "checked_at": "2026-11-07T10:00:00+08:00",
                    "month": "2026-11",
                    "credential_revision": None,
                    "rewards": {"10": "claimed"},
                    "checkin": "unknown",
                },
            },
        }
        unknown_team["activity_members"] = {
            **unknown_team["activity_members"],
            "44": {**unknown_team["activity_members"]["44"], "points": 6},
        }
        partial_baseline = {"44": 1}  # 11、22、33 均不在 baseline 中，44 Δ=5
        unknown_rows = module.reminder.member_rows(
            unknown_team,
            {},
            today="2026-11-08",
            credential_owners={OWNER, CAPTAIN},
            usable_credential_owners={OWNER},
            baseline=partial_baseline,
        )
        unknown_by_id = {r["member_id"]: r for r in unknown_rows}
        assert (unknown_by_id["11"]["checkin_status"], unknown_by_id["11"]["source_label"]) == (
            "unknown",
            "查询失败",
        )
        assert (unknown_by_id["22"]["checkin_status"], unknown_by_id["22"]["source_label"]) == (
            "unknown",
            "凭证失效",
        )
        assert (unknown_by_id["33"]["checkin_status"], unknown_by_id["33"]["source_label"]) == (
            "unknown",
            "今日无基准",
        )
        assert (unknown_by_id["44"]["checkin_status"], unknown_by_id["44"]["source_label"]) == (
            "unknown",
            "积分异常",
        )

        # - 无凭证且今天尚未同步过 -> 今日未同步
        unsynced_rows = module.reminder.member_rows(
            {**unknown_team, "synced_at": "2026-11-07T21:00:00+08:00"},
            {},
            today="2026-11-08",
            credential_owners={OWNER, CAPTAIN},
            usable_credential_owners={OWNER},
            baseline=partial_baseline,
        )
        unsynced_by_id = {r["member_id"]: r for r in unsynced_rows}
        assert (unsynced_by_id["11"]["checkin_status"], unsynced_by_id["11"]["source_label"]) == (
            "unknown",
            "查询失败",
        )
        assert (unsynced_by_id["22"]["checkin_status"], unsynced_by_id["22"]["source_label"]) == (
            "unknown",
            "凭证失效",
        )
        assert (unsynced_by_id["33"]["checkin_status"], unsynced_by_id["33"]["source_label"]) == (
            "unknown",
            "今日未同步",
        )
        assert (unsynced_by_id["44"]["checkin_status"], unsynced_by_id["44"]["source_label"]) == (
            "unknown",
            "今日未同步",
        )

        # 渲染包含全部未知原因的群卡片，验证卡片文本
        combined_rows = [
            unknown_by_id["11"],
            unknown_by_id["22"],
            unsynced_by_id["33"],
            unknown_by_id["33"],
            unknown_by_id["44"],
        ]
        u_tmpl, u_card_data = module.reminder.compose_status_card(
            team=unknown_team,
            now=remind_time,
            rows=combined_rows,
            member_labels={},
            points=15,
            settings=plugin.store.settings_snapshot(),
            notes=[],
        )
        u_body = (
            SandboxedEnvironment().from_string(u_tmpl).render(**u_card_data).split("<body>", 1)[1]
        )
        for expected in (
            "未知 · 查询失败",
            "未知 · 凭证失效",
            "未知 · 今日未同步",
            "未知 · 今日无基准",
            "未知 · 积分异常",
        ):
            assert expected in u_body

    asyncio.run(scenario())


def test_issue21_delta_anomaly_drop_dedup_logging_and_midnight_baseline_boundary(
    tmp_path, monkeypatch
):
    module, plugin, context, http, now = setup(tmp_path, monkeypatch, day=8)

    async def scenario():
        # 1) 验证调度器中 daily_baseline 配置在 00:00 触发
        runner = plugin._scheduler._runners["daily_baseline"]
        next_at = runner._next_time(datetime(2026, 11, 7, 23, 50, tzinfo=TZ))
        assert next_at == datetime(2026, 11, 8, 0, 0, tzinfo=TZ)

        # 先在 11-07 21:00 建队，基准与最后积分均为 11:3, 22:7, 33:2, 44:1
        t_prev = datetime(2026, 11, 7, 21, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: t_prev)
        plugin.store._clock = lambda: t_prev
        plugin.activity.clock = lambda: t_prev
        team = await create(plugin)
        for number, target in [(3, CROSS), (4, WX)]:
            await collect(
                plugin.cmd_map_member(
                    FakeEvent(sender=OWNER, message=[module.Comp.At(qq=target)]), number
                )
            )

        # 2) 零点边界防护：
        # a) 若计时器在 23:59:59 提前唤醒且等待后仍未跨过零点（或直接调用 refresh_baseline 在 23:59 完成），
        #    读数只更新 11-07 的 last_points，绝不成为 11-08 的 baseline，也不覆盖 11-07 已有的 baseline
        plugin.store.record_daily_baseline(
            team["team_id"],
            {"11": 2, "22": 6, "33": 1, "44": 1},
            total_points=10,
            at=datetime(2026, 11, 7, 0, 0, tzinfo=TZ),
        )
        early_clock = datetime(2026, 11, 7, 23, 59, 59, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: early_clock)
        plugin.store._clock = lambda: early_clock
        plugin.activity.clock = lambda: early_clock

        async def no_advance_sleep(_delay):
            return None

        monkeypatch.setattr(module.asyncio, "sleep", no_advance_sleep)
        http.scores = "3,7,2,1"
        calls_before = len(http.calls)
        await plugin._run_baseline()
        assert len(http.calls) == calls_before  # 23:59 未跨零点不提前发请求

        # 即使 refresh_baseline 在 23:59:59 完成响应，也不会覆盖 11-07 baseline 或写入 11-08 baseline
        await plugin.activity.refresh_baseline(team["team_id"])
        base_7, early_7 = plugin.store.baseline_for_day(team["team_id"], "2026-11-07")
        assert base_7 == {"11": 2, "22": 6, "33": 1, "44": 1}
        assert early_7 is False
        assert plugin.store.day_record(team["team_id"], "2026-11-07")["last_points"] == {
            "11": 3,
            "22": 7,
            "33": 2,
            "44": 1,
        }
        assert "baseline" not in plugin.store.day_record(team["team_id"], "2026-11-08")

        # b) 计时器在 23:59:59 提前唤醒，sleep 等待跨过 00:00:00 后正常记录 11-08 零点基准
        current_clock = [datetime(2026, 11, 7, 23, 59, 59, tzinfo=TZ)]
        monkeypatch.setattr(module.timeutil, "now", lambda: current_clock[0])
        plugin.store._clock = lambda: current_clock[0]
        plugin.activity.clock = lambda: current_clock[0]

        async def advance_to_midnight(_delay):
            current_clock[0] = datetime(2026, 11, 8, 0, 0, 0, tzinfo=TZ)

        monkeypatch.setattr(module.asyncio, "sleep", advance_to_midnight)
        await plugin._run_baseline()
        base_8, early_8 = plugin.store.baseline_for_day(team["team_id"], "2026-11-08")
        assert base_8 == {"11": 3, "22": 7, "33": 2, "44": 1}
        assert early_8 is False
        assert plugin.store.get_team(team["team_id"])["synced_at"] == "2026-11-08T00:00:00+08:00"

        # 3) 增量 0/1/3 vs 2/负数/>3 及同日积分回落，以及异常日志去重与脱敏
        logs: list[str] = []
        monkeypatch.setattr(
            module.store_mod.logger if hasattr(module, "store_mod") else plugin.store.__class__.__init__.__globals__["logger"],
            "warning",
            lambda msg, *args: logs.append(msg % args if args else str(msg)),
        )
        t_morning = datetime(2026, 11, 8, 10, 0, tzinfo=TZ)
        current_clock[0] = t_morning
        # 11: 3->4 (Δ=1, 无可用凭证因把 11 凭证也标为失效或仅看 22/33/44)
        # 让 OWNER(11) 本人资格已签，测试 22/33/44 无凭证队员：
        # 第一次同步：22: 7->9 (Δ=2 异常), 33: 2->1 (Δ=-1 负数异常且回落), 44: 1->6 (Δ=5 >3 异常)
        http.daily_done.add(OWNER)
        http.claimed.add(OWNER)
        http.scores = "4,9,1,6"
        await plugin._run_reminders()
        _, overview1 = await plugin.panel_overview()
        m1 = {m["member_id"]: m for m in overview1["teams"][0]["members"]}
        assert (m1["22"]["checkin_status"], m1["22"]["source_label"]) == ("unknown", "积分异常")
        assert (m1["33"]["checkin_status"], m1["33"]["source_label"]) == ("unknown", "积分异常")
        assert (m1["44"]["checkin_status"], m1["44"]["source_label"]) == ("unknown", "积分异常")
        # 提醒发送状态卡但均不 @ 未知或已签成员
        assert mentions(module, context.sent[-1][1]) == []
        anomaly_logs = [line for line in logs if "stage=delta_anomaly" in line]
        assert anomaly_logs == [
            "[超核签到] stage=delta_anomaly delta=2 baseline=today",
            "[超核签到] stage=delta_anomaly delta=-1 baseline=today",
            "[超核签到] stage=delta_anomaly delta=5 baseline=today",
        ]
        # 再次以相同积分刷新，同一天同一异常不重复刷日志
        await plugin._refresh_team(
            plugin.store.get_team(team["team_id"]),
            context.get_platform_inst("aiocqhttp").bot.members,
        )
        assert [line for line in logs if "stage=delta_anomaly" in line] == anomaly_logs

        # 4) 同日积分回落判定：
        # 先让 22 涨到 10 (Δ=3 -> 已签 · 积分推算)，随后同日下一次同步回落到 8 (相对基准 Δ=1，但比上一次读数 10 少 -> 未知 · 积分异常)
        t_noon = datetime(2026, 11, 8, 12, 0, tzinfo=TZ)
        current_clock[0] = t_noon
        http.scores = "4,10,2,4"  # 22: 7+3=10(Δ=3, 不低于上次9), 33: 2+0=2(Δ=0, 高于上次1), 44: 1+3=4(Δ=3, 低于上次6 -> 回落!)
        team_noon, _ = await plugin._refresh_team(
            plugin.store.get_team(team["team_id"]),
            context.get_platform_inst("aiocqhttp").bot.members,
        )
        team_noon = await plugin._refresh_gifts(team_noon)
        _, overview2 = await plugin.panel_overview()
        m2 = {m["member_id"]: m for m in overview2["teams"][0]["members"]}
        assert (m2["22"]["checkin_status"], m2["22"]["source_label"]) == ("done", "积分推算")
        assert (m2["33"]["checkin_status"], m2["33"]["source_label"]) == ("pending", "积分推算")
        # 44 虽然相对基准 Δ=3，但从 6 回落到 4，判为 未知 · 积分异常
        assert (m2["44"]["checkin_status"], m2["44"]["source_label"]) == ("unknown", "积分异常")
        # 且 44 不计入 verified 已核实签到
        assert "44" not in plugin.store.day_record(team["team_id"], "2026-11-08").get("verified", {})

        # 接下来 22 从 10 回落到 8（相对基准 Δ=1，但低于上次 10 -> 未知 · 积分异常）
        http.scores = "4,8,2,4"
        await plugin._refresh_team(
            plugin.store.get_team(team["team_id"]),
            context.get_platform_inst("aiocqhttp").bot.members,
        )
        _, overview3 = await plugin.panel_overview()
        m3 = {m["member_id"]: m for m in overview3["teams"][0]["members"]}
        assert (m3["22"]["checkin_status"], m3["22"]["source_label"]) == ("unknown", "积分异常")

        # 5) 次日（11-09）无零点基准回退到前一天读数（22=8, 33=2, 44=4），若发生异常（如 22: 8->10, Δ=2），日志标记 baseline=fallback
        current_clock[0] = datetime(2026, 11, 9, 10, 0, tzinfo=TZ)
        http.scores = "4,10,2,4"
        await plugin._refresh_team(
            plugin.store.get_team(team["team_id"]),
            context.get_platform_inst("aiocqhttp").bot.members,
        )
        assert "[超核签到] stage=delta_anomaly delta=2 baseline=fallback" in logs

        # 所有异常日志均不含任何 QQ、昵称、member_id、team_id 或群号
        forbidden = {
            OWNER,
            CAPTAIN,
            CROSS,
            WX,
            team["team_id"],
            str(team["server_team_id"]),
            "11",
            "22",
            "33",
            "44",
            "示例远帆",
            "示例松果",
            "示例云雀",
            "示例苔原",
        }
        for line in logs:
            if "stage=delta_anomaly" in line:
                for token in forbidden:
                    assert token not in f" {line} "

    asyncio.run(scenario())


def test_panel_claim_member_outcomes_auth_and_busy_lock(tmp_path, monkeypatch):
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    logged: list[str] = []
    orig_info = module.logger.info

    def capture_info(msg, *args, **kwargs):
        logged.append(msg % args if args else str(msg))
        return orig_info(msg, *args, **kwargs)

    monkeypatch.setattr(module.logger, "info", capture_info)

    async def scenario():
        team = await create(plugin)
        http.calls.clear()

        # 1. 未登录 Dashboard 返回 401
        module.request.username = None
        module.request.body = {"member_id": "11", "tasks": ["daily_checkin"]}
        res_unauth = await plugin.panel_claim_member(team["team_id"])
        assert res_unauth[0] == "error" and res_unauth[2] == 401
        assert http.calls == []

        # 2. 对没有可用凭证的队员调用返回 400
        module.request.username = "admin"
        module.request.body = {"member_id": "22", "tasks": ["daily_checkin"]}
        res_no_cred = await plugin.panel_claim_member(team["team_id"])
        assert res_no_cred == ("error", module.CLAIM_MESSAGES["no_credential"], 400)
        assert http.calls == []

        # 3. 同一小队已有领取在执行时 (_lock(team_id)) 返回 409，不重复提交
        async with plugin.activity._lock(team["team_id"]):
            module.request.body = {"member_id": "11", "tasks": ["daily_checkin"]}
            res_busy = await plugin.panel_claim_member(team["team_id"])
            assert res_busy[0] == "error" and res_busy[2] == 409
        assert http.calls == []

        # 4. 非法任务清单在发出任何请求前返回 400
        for tasks in (
            [],
            ["share_daily_task"],
            ["521989"],
            ["522113"],
            ["daily_checkin", "522116"],
            ["daily_checkin", "paid_checkin", "daily_login_reward", "login_streak_reward", "daily_spend_reward", "spend_streak_reward", "extra"],
        ):
            module.request.body = {"member_id": "11", "tasks": tasks}
            res_bad = await plugin.panel_claim_member(team["team_id"])
            assert res_bad[0] == "error" and res_bad[2] == 400
        assert http.calls == []

        # 5. 队员不存在返回 404
        module.request.body = {"member_id": "not-a-member", "tasks": ["daily_checkin"]}
        res_missing = await plugin.panel_claim_member(team["team_id"])
        assert res_missing[0] == "error" and res_missing[2] == 404

        # 6. 有凭证的队员首次未领：请求 522114 并刷新小队积分与资格，INFO 日志不含凭证
        http.scores = "4,7,2,1"
        module.request.body = {"member_id": "11", "tasks": ["daily_checkin"]}
        res_claimed = await plugin.panel_claim_member(team["team_id"])
        assert res_claimed[0] == "json"
        assert res_claimed[1]["results"] == [
            {
                "task": "daily_checkin",
                "status": "claimed",
                "message": module.CLAIM_MESSAGES["claimed"],
            }
        ]
        assert [flow for flow, _ in http.calls].count(522114) == 1
        assert plugin.store.points(plugin.store.get_team(team["team_id"])) == 14
        cmd_logs = [line for line in logged if "command_received command=panel_claim" in line]
        assert len(cmd_logs) == 1
        assert "tasks=daily_checkin" in cmd_logs[0]
        assert "fictional-token-" not in cmd_logs[0] and "fictional-openid-" not in cmd_logs[0]

        # 7. 资格表显示已领时不再请求 522114
        http.calls.clear()
        res_already = await plugin.panel_claim_member(team["team_id"])
        assert res_already[1]["results"] == [
            {
                "task": "daily_checkin",
                "status": "already",
                "message": module.CLAIM_MESSAGES["already"],
            }
        ]
        assert any(flow == 521971 for flow, _ in http.calls)
        assert all(flow != 522114 for flow, _ in http.calls)

        # 8. 凭证失效 (7001) 与命令共用同一处理：标记失效后再次调用返回 400
        http.fail = 7001
        res_invalid = await plugin.panel_claim_member(team["team_id"])
        assert res_invalid[1]["results"] == [
            {
                "task": "daily_checkin",
                "status": "invalid_credential",
                "message": module.CLAIM_MESSAGES["invalid_credential"],
            }
        ]
        assert plugin.credentials.usable(OWNER) is None
        res_after_invalid = await plugin.panel_claim_member(team["team_id"])
        assert res_after_invalid[0] == "error" and res_after_invalid[2] == 400

    asyncio.run(scenario())


def test_panel_claim_member_runs_multiple_tasks_in_selected_order(tmp_path, monkeypatch):
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    waits: list[float] = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    plugin.activity._sleep = fake_sleep

    async def scenario():
        team = await create(plugin)
        http.calls.clear()
        http.daily_done.add(OWNER)
        module.request.username = "admin"
        module.request.body = {
            "member_id": "11",
            "tasks": ["daily_login_reward", "paid_checkin", "daily_checkin"],
        }
        res = await plugin.panel_claim_member(team["team_id"])
        assert res[0] == "json"
        assert [row["task"] for row in res[1]["results"]] == [
            "daily_login_reward", "paid_checkin", "daily_checkin"
        ]
        assert [row["status"] for row in res[1]["results"]] == [
            "claimed", "claimed", "already"
        ]
        assert [row["message"] for row in res[1]["results"]] == [
            "已领取", "已领取", module.CLAIM_MESSAGES["already"]
        ]
        flows = [flow for flow, _ in http.calls]
        # Selected order is execution order; skipped daily_checkin neither sends 522114 nor sleeps.
        assert flows.index(521975) < flows.index(522115)
        assert 522114 not in flows
        assert waits == [1.0]
        # paid_checkin claimed -> refreshed 522121 points.
        assert 522121 in flows
        # Duplicates are dropped but keep their first position.
        http.calls.clear()
        module.request.body = {
            "member_id": "11",
            "tasks": ["daily_checkin", "daily_login_reward", "daily_checkin"],
        }
        dup = await plugin.panel_claim_member(team["team_id"])
        assert [row["task"] for row in dup[1]["results"]] == [
            "daily_checkin", "daily_login_reward"
        ]
        assert [row["message"] for row in dup[1]["results"]] == [
            module.CLAIM_MESSAGES["already"], "今日已领取"
        ]

    asyncio.run(scenario())


def test_panel_claim_member_messages_error_isolation_and_refresh_scope(
    tmp_path, monkeypatch
):
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    plugin.activity._sleep = lambda _: asyncio.sleep(0)

    async def scenario():
        team = await create(plugin)
        module.request.username = "admin"

        # 1. Non-supercore member checks daily_checkin (already) -> daily_login_reward (40006 仅限超核)
        http.daily_done.add(OWNER)
        http.flow_responses[521975] = {
            "ret": 40006,
            "msg": "抱歉，仅限超核玩家才可参与",
        }
        http.calls.clear()
        module.request.body = {
            "member_id": "11",
            "tasks": ["daily_checkin", "daily_login_reward"],
        }
        res_non_sc = await plugin.panel_claim_member(team["team_id"])
        assert res_non_sc == (
            "json",
            {
                "results": [
                    {
                        "task": "daily_checkin",
                        "status": "already",
                        "message": module.CLAIM_MESSAGES["already"],
                    },
                    {
                        "task": "daily_login_reward",
                        "status": "not_supercore",
                        "message": "仅限超核玩家",
                    },
                ]
            },
            200,
        ) if len(res_non_sc) == 3 else res_non_sc[1] == {
            "results": [
                {
                    "task": "daily_checkin",
                    "status": "already",
                    "message": module.CLAIM_MESSAGES["already"],
                },
                {
                    "task": "daily_login_reward",
                    "status": "not_supercore",
                    "message": "仅限超核玩家",
                },
            ]
        }
        assert 522121 not in [flow for flow, _ in http.calls]

        # 2. Claiming only a supercore gift does NOT trigger 522121 team-points refresh.
        http.flow_responses[521975] = {
            "ret": 0,
            "msg": "恭喜您获得了礼包： 每日登录礼 ",
        }
        http.calls.clear()
        module.request.body = {
            "member_id": "11",
            "tasks": ["daily_login_reward"],
        }
        res_gift_only = await plugin.panel_claim_member(team["team_id"])
        assert res_gift_only[1]["results"] == [
            {
                "task": "daily_login_reward",
                "status": "claimed",
                "message": "已领取",
            }
        ]
        assert 522121 not in [flow for flow, _ in http.calls]

        # 3. 3 tasks where task 2 throws network error: returns 200 JSON (no 500),
        # task 3 still executes, task 1 persists, and refresh reuses today's claim.
        http.daily_done.discard(OWNER)
        http.flow_responses[521973] = OSError("synthetic reset")
        http.flow_responses[522115] = {
            "ret": 40006,
            "msg": "抱歉，你当前尚未满足条件，无法领取奖励",
        }
        http.scores = "5,7,2,1"
        http.calls.clear()
        module.request.body = {
            "member_id": "11",
            "tasks": ["daily_checkin", "daily_spend_reward", "paid_checkin"],
        }
        res_partial = await plugin.panel_claim_member(team["team_id"])
        assert res_partial[0] == "json"
        assert res_partial[1]["results"] == [
            {
                "task": "daily_checkin",
                "status": "claimed",
                "message": module.CLAIM_MESSAGES["claimed"],
            },
            {
                "task": "daily_spend_reward",
                "status": "failed",
                "message": "失败",
            },
            {
                "task": "paid_checkin",
                "status": "ineligible",
                "message": "不满足条件",
            },
        ]
        assert plugin.store.day_record(team["team_id"])["claims"]["11"]["status"] == "claimed"
        assert plugin.store.points(plugin.store.get_team(team["team_id"])) == 15
        # reuse_today_claim=True skips re-reading 521971 for OWNER during _refresh_after_claim:
        # 521971 was called only twice (prepare + 522114 confirm).
        assert [flow for flow, who in http.calls if flow == 521971 and who == OWNER] == [
            521971, 521971
        ]

    asyncio.run(scenario())


def test_issue22_recovered_credential_clears_and_skips_invalid_notice(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=5)

    async def scenario():
        team = await create(plugin)
        team_id = team["team_id"]
        save(plugin, CAPTAIN)

        # 1) 凭证失效 -> mark_credential_invalid 记录到 pending_invalid_owners；
        #    随后重新扫码或管理页录入通过核对保存新凭证 -> 立即从所有小队的待通知失效列表中移除，下一条提醒不再误报失效
        http.fail = 7001
        await collect(plugin.cmd_sync(FakeEvent(sender=OWNER)))
        assert plugin.credentials.usable(OWNER) is None
        assert plugin.store.get_team(team_id)["pending_invalid_owners"] == [OWNER]

        http.fail = None
        save(plugin, OWNER)
        assert plugin.credentials.usable(OWNER) is not None
        assert plugin.store.get_team(team_id)["pending_invalid_owners"] == []

        context.sent.clear()
        await plugin._run_reminders()
        assert len(context.sent) == 1
        assert "活动凭证已失效" not in texts(module, context.sent[-1][1])

        # 2) 发提醒前复核：若列表中残留的 owner 当前已有可用凭证，跳过其失效提示并从列表中移除；
        #    确实失效的 CAPTAIN 仍正常发出失效提示并从列表中移除
        plugin.credentials.mark_invalid(CAPTAIN)
        plugin.store.mark_credential_invalid(team_id, OWNER)
        plugin.store.mark_credential_invalid(team_id, CAPTAIN)
        assert sorted(plugin.store.get_team(team_id)["pending_invalid_owners"]) == sorted(
            [OWNER, CAPTAIN]
        )
        context.sent.clear()
        await plugin._run_reminders()
        msg = context.sent[-1][1]
        assert "活动凭证已失效" in texts(module, msg)
        assert CAPTAIN in mentions(module, msg)
        assert plugin.store.get_team(team_id)["pending_invalid_owners"] == []

        # 仅残留有可用凭证的 OWNER 时，不发失效提示，同时清除列表
        plugin.store.mark_credential_invalid(team_id, OWNER)
        context.sent.clear()
        await plugin._run_reminders()
        msg2 = context.sent[-1][1]
        assert "活动凭证已失效" not in texts(module, msg2)
        assert plugin.store.get_team(team_id)["pending_invalid_owners"] == []

    asyncio.run(scenario())


def test_issue22_multiline_merged_tier_mentions_and_congrats_deduplication(
    tmp_path, monkeypatch
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)

    async def scenario():
        http.scores = "20,20,10,5"  # total 55 -> reaches 10 & 50
        http.reward_remains = {"522116": 1, "522117": 1}
        team = await create(plugin)
        save(plugin, CAPTAIN)
        for number, target in [(3, CROSS), (4, WX)]:
            await collect(
                plugin.cmd_map_member(
                    FakeEvent(sender=OWNER, message=[module.Comp.At(qq=target)]), number
                )
            )
        plugin.store.record_daily_baseline(
            team["team_id"],
            {"11": 20, "22": 20, "33": 10, "44": 5},
            total_points=55,
            at=datetime(2026, 11, 9, 0, 0, tzinfo=TZ),
        )
        # OWNER(11) 已签，成行礼已领，10/50 分档未领；
        # CAPTAIN(22) 已签，成行礼未领，10 分档未领、50 分档已领；
        # CROSS(33)、WX(44) 未签（积分推算 Δ=0）；
        # GAME_OTHER(33 的 uid) 凭证失效
        http.daily_done.update({OWNER, CAPTAIN})
        orig_post = http.post

        def custom_post(url, **kwargs):
            resp = orig_post(url, **kwargs)
            if not url.endswith("/GetRecentRoleList") and int(kwargs["json"]["flow_id"]) == 521971:
                who = kwargs["headers"]["T-OPENID"].removeprefix("fictional-openid-")
                data = json.loads(resp.payload["data"])
                if who == OWNER:
                    data["holdList"]["522113"]["remain"] = 0
                    data["holdList"]["522116"]["remain"] = 1
                    data["holdList"]["522117"]["remain"] = 1
                elif who == CAPTAIN:
                    data["holdList"]["522113"]["remain"] = 1
                    data["holdList"]["522116"]["remain"] = 1
                    data["holdList"]["522117"]["remain"] = 0
                resp.payload["data"] = json.dumps(data)
            return resp

        http.post = custom_post
        plugin.store.mark_credential_invalid(team["team_id"], GAME_OTHER)

        await plugin._run_reminders()
        assert len(context.sent) == 1
        chain = context.sent[-1][1]
        # 验证没有任何纯空白 Plain("\n") 段（避免被 AstrBot aiocqhttp 过滤掉换行）
        for idx, seg in enumerate(chain.chain):
            if isinstance(seg, module.Comp.Plain):
                next_is_image = (
                    idx + 1 < len(chain.chain)
                    and isinstance(chain.chain[idx + 1], module.Comp.Image)
                )
                if not next_is_image:
                    assert seg.text.strip()

        rendered = "".join(
            item.text
            if isinstance(item, module.Comp.Plain)
            else f"@{item.qq}"
            if isinstance(item, module.Comp.At)
            else "[CARD]"
            for item in chain.chain
        )
        lines = rendered.splitlines()
        assert lines == [
            "【超核签到】示例远帆 的小队",
            f"今天尚未签到：@{CROSS}@{WX}",
            "完成后发送 /超核 已签 刷新状态。",
            f"@{CAPTAIN} 成行礼已满足条件且尚未领取，请前往活动页领取。",
            f"@{OWNER}@{CAPTAIN} 10 分档礼包已满足条件且尚未领取，请前往活动页领取。",
            f"@{OWNER} 50 分档礼包已满足条件且尚未领取，请前往活动页领取。",
            f"活动凭证已失效，请凭证所有者在本群或私聊 Bot 发送「/超核 登录」：@{CROSS}",
            "[CARD]",
            LINK,
        ]

        # 同一天下一提醒时刻：已提醒过的档位（成行礼、10 分、50 分）不再重复 @
        context.sent.clear()
        t2 = datetime(2026, 11, 9, 17, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: t2)
        plugin.store._clock = lambda: t2
        plugin.activity.clock = lambda: t2
        await plugin._run_reminders()
        rendered2 = "".join(
            item.text
            if isinstance(item, module.Comp.Plain)
            else f"@{item.qq}"
            if isinstance(item, module.Comp.At)
            else "[CARD]"
            for item in context.sent[-1][1].chain
        )
        assert rendered2.splitlines() == [
            "【超核签到】示例远帆 的小队",
            f"今天尚未签到：@{CROSS}@{WX}",
            "完成后发送 /超核 已签 刷新状态。",
            "[CARD]",
            LINK,
        ]

        # 跨过新档位（100 分档，目标设为 200 分）时：
        # 档位恭喜消息 @ 了 100 分档未领取成员，同一时刻后面的常规提醒不再重复 @ 100 分档；两条消息仍分别发送
        plugin.store.set_goal(team["team_id"], 200)
        http.scores = "40,40,15,10"  # total 105 -> crosses 100
        http.reward_remains["522118"] = 1
        context.sent.clear()
        t3 = datetime(2026, 11, 9, 21, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: t3)
        plugin.store._clock = lambda: t3
        plugin.activity.clock = lambda: t3
        await plugin._run_reminders()
        assert len(context.sent) == 2
        congrats_text = texts(module, context.sent[0][1])
        regular_text = texts(module, context.sent[1][1])
        assert "恭喜 示例远帆 的小队 达成 100 分档" in congrats_text
        assert OWNER in mentions(module, context.sent[0][1])
        assert CAPTAIN in mentions(module, context.sent[0][1])
        assert "100 分档礼包" not in regular_text

    asyncio.run(scenario())


def test_issue34_acceptance1_reminder_windows_boundaries_validation_and_panel_sync(
    tmp_path, monkeypatch
):
    """验收 1：时段内 @、时段外不 @；多时段、24:00、边界时刻判定；非法输入拒绝；面板 401 与修改同步。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    logged: list[str] = []
    orig_info = module.logger.info

    def capture_info(msg, *args, **kwargs):
        logged.append(msg % args if args else str(msg))
        return orig_info(msg, *args, **kwargs)

    monkeypatch.setattr(module.logger, "info", capture_info)

    async def scenario():
        team = await create(plugin)
        for number, target in [(3, CROSS), (4, WX)]:
            await collect(
                plugin.cmd_map_member(
                    FakeEvent(sender=OWNER, message=[module.Comp.At(qq=target)]), number
                )
            )
        plugin.store.record_daily_baseline(
            team["team_id"],
            {"11": 2, "22": 6, "33": 1, "44": 1},
            total_points=10,
            at=datetime(2026, 11, 9, 0, 0, tzinfo=TZ),
        )
        # 全员均未签（11 pending，22/33/44 Δ=0 pending）
        http.scores = "2,6,1,1"

        # 1. OWNER 设置多时段：12:00-13:00,19:00-24:00
        set_res = await collect(
            plugin.cmd_reminder_windows(
                FakeEvent(sender=OWNER, text="超核 提醒时段 12:00-13:00,19:00-24:00"),
                "12:00-13:00,19:00-24:00",
            )
        )
        assert "已设置个人提醒时段：12:00-13:00、19:00-24:00" in set_res[0].payload[1]

        # 2. 不合法输入（跨午夜、格式错误、24:00 作为开始时刻）在命令中报错且不改变原有设置
        for bad_input in ("22:00-08:00", "18:00-18:00", "24:00-24:00", "25:00-26:00", "abc"):
            bad_res = await collect(
                plugin.cmd_reminder_windows(
                    FakeEvent(sender=OWNER, text=f"超核 提醒时段 {bad_input}"),
                    bad_input,
                )
            )
            assert "用法：" in bad_res[0].payload[1]
        assert plugin.store.reminder_windows("aiocqhttp", OWNER) == [
            "12:00-13:00",
            "19:00-24:00",
        ]

        # 3. 面板接口未登录返回 401，非法输入返回 400 且不改变原有设置
        module.request.username = None
        module.request.body = {
            "member_id": "11",
            "reminder_windows": "10:00-12:00",
        }
        unauth = await plugin.panel_member_settings(team["team_id"])
        assert unauth[0] == "error" and unauth[2] == 401
        module.request.body = {
            "platform_id": "aiocqhttp",
            "qq": OWNER,
            "reminder_windows": "10:00-12:00",
        }
        unauth_user = await plugin.panel_user_settings()
        assert unauth_user[0] == "error" and unauth_user[2] == 401

        module.request.username = "admin"
        for bad_body in (
            {"member_id": "11", "reminder_windows": "23:00-07:00"},
            {"member_id": "11", "reminder_windows": "bad-format"},
            {"member_id": "11", "workday_dnd": "yes"},
        ):
            module.request.body = bad_body
            bad_panel = await plugin.panel_member_settings(team["team_id"])
            assert bad_panel[0] == "error" and bad_panel[2] == 400
        assert plugin.store.reminder_windows("aiocqhttp", OWNER) == [
            "12:00-13:00",
            "19:00-24:00",
        ]

        # 4. 边界时刻验证（含开始、不含结束，24:00 表示当天结束）：
        #    - 10:00（时段外）：OWNER 不被 @，未设时段的 CAPTAIN/CROSS/WX 被 @
        #    - 12:00（开始时刻，时段内）：OWNER 被 @
        #    - 13:00（结束时刻，时段外）：OWNER 不被 @
        #    - 19:00（第二段开始时刻，时段内）：OWNER 被 @
        #    - 23:59（24:00 结束前，时段内）：OWNER 被 @
        for hh, mm, expect_owner in (
            (10, 0, False),
            (12, 0, True),
            (13, 0, False),
            (19, 0, True),
            (23, 59, True),
        ):
            now_dt = datetime(2026, 11, 9, hh, mm, tzinfo=TZ)
            monkeypatch.setattr(module.timeutil, "now", lambda dt=now_dt: dt)
            plugin.store._clock = lambda dt=now_dt: dt
            plugin.activity.clock = lambda dt=now_dt: dt
            context.sent.clear()
            await plugin._run_reminders()
            sent_mentions = mentions(module, context.sent[-1][1])
            assert (OWNER in sent_mentions) is expect_owner
            assert CAPTAIN in sent_mentions

        # 5. 面板修改后立即生效，记 INFO 日志（含队员与 source=panel），命令查到的就是新设置
        logged.clear()
        module.request.body = {
            "member_id": "11",
            "reminder_windows": "20:00-24:00",
            "workday_dnd": True,
        }
        ok_panel = await plugin.panel_member_settings(team["team_id"])
        assert ok_panel == (
            "json",
            {
                "platform_id": "aiocqhttp",
                "qq": OWNER,
                "reminder_windows": ["20:00-24:00"],
                "workday_dnd": True,
                "failure_notify": False,
            },
        )
        assert any(
            "面板修改队员个人设置" in line
            and "source=panel" in line
            and f"qq={OWNER}" in line
            for line in logged
        )
        view_res = await collect(
            plugin.cmd_reminder_windows(
                FakeEvent(sender=OWNER, text="超核 提醒时段"), ""
            )
        )
        assert "20:00-24:00" in view_res[0].payload[1]
        assert "已开启（工作日 08:00–18:00 不 @）" in view_res[0].payload[1]

        # 6. 命令清除时段恢复全天可 @
        clear_res = await collect(
            plugin.cmd_reminder_windows(
                FakeEvent(sender=OWNER, text="超核 提醒时段 清除"), "清除"
            )
        )
        assert "恢复为全天可 @" in clear_res[0].payload[1]
        assert plugin.store.reminder_windows("aiocqhttp", OWNER) == []

    asyncio.run(scenario())


def test_issue34_acceptance2_workday_holiday_cn_judgment_and_missing_year_warning(
    tmp_path, monkeypatch
):
    """验收 2：用 2026 年数据判定调休上班日、法定节假日、普通工作日；08:00 不 @、18:00 @；缺失年份 WARNING。"""
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    warnings: list[str] = []
    orig_warn = module.timeutil.logger.warning

    def capture_warn(msg, *args, **kwargs):
        warnings.append(msg % args if args else str(msg))
        return orig_warn(msg, *args, **kwargs)

    monkeypatch.setattr(module.timeutil.logger, "warning", capture_warn)
    module.timeutil._missing_year_warned.clear()

    # 1. 2026 年节假日数据判定：
    #    - 2026-01-04（周日，元旦调休上班，isOffDay=false）→ 工作日 True
    #    - 2026-10-01（周四，国庆节，isOffDay=true）→ 休息日 False
    #    - 2026-11-04（普通周三，未列出）→ 工作日 True
    #    - 2026-11-07（普通周六，未列出）→ 休息日 False
    assert module.timeutil.is_workday(datetime(2026, 1, 4, 10, 0, tzinfo=TZ)) is True
    assert module.timeutil.is_workday(datetime(2026, 10, 1, 10, 0, tzinfo=TZ)) is False
    assert module.timeutil.is_workday(datetime(2026, 11, 4, 10, 0, tzinfo=TZ)) is True
    assert module.timeutil.is_workday(datetime(2026, 11, 7, 10, 0, tzinfo=TZ)) is False
    assert warnings == []

    # 2. 开启工作日免打扰后：
    #    - 工作日（如 2026-01-04 调休周日、2026-11-04 普通周三）08:00 不 @、17:59 不 @、18:00 @、07:59 @
    #    - 休息日（如 2026-10-01 国庆周四、2026-11-07 普通周六）08:00 照常 @、全天 @
    dnd_prefs = {"reminder_windows": [], "workday_dnd": True}
    for workday_date in ((2026, 1, 4), (2026, 11, 4)):
        y, m, d = workday_date
        assert (
            module.timeutil.can_mention_member(
                datetime(y, m, d, 7, 59, tzinfo=TZ), dnd_prefs
            )
            is True
        )
        assert (
            module.timeutil.can_mention_member(
                datetime(y, m, d, 8, 0, tzinfo=TZ), dnd_prefs
            )
            is False
        )
        assert (
            module.timeutil.can_mention_member(
                datetime(y, m, d, 17, 59, tzinfo=TZ), dnd_prefs
            )
            is False
        )
        assert (
            module.timeutil.can_mention_member(
                datetime(y, m, d, 18, 0, tzinfo=TZ), dnd_prefs
            )
            is True
        )
    for off_date in ((2026, 10, 1), (2026, 11, 7)):
        y, m, d = off_date
        for hh in (8, 10, 12, 17, 18, 21):
            assert (
                module.timeutil.can_mention_member(
                    datetime(y, m, d, hh, 0, tzinfo=TZ), dnd_prefs
                )
                is True
            )

    # 3. 某年数据缺失时（如 2099 年）：按周一到周五判定，且每天最多记一条 WARNING
    warnings.clear()
    # 2099-01-01 是周四（工作日），2099-01-03 是周六（休息日）
    assert module.timeutil.is_workday(datetime(2099, 1, 1, 9, 0, tzinfo=TZ)) is True
    assert module.timeutil.is_workday(datetime(2099, 1, 1, 15, 0, tzinfo=TZ)) is True
    assert len(warnings) == 1
    assert "2099" in warnings[0]
    assert module.timeutil.is_workday(datetime(2099, 1, 3, 9, 0, tzinfo=TZ)) is False
    assert len(warnings) == 2


def test_issue34_acceptance3_invalid_cred_all_outside_reward_retry_and_personal_failure_retry(
    tmp_path, monkeypatch
):
    """验收 3：
    - 凭证失效提示在时段外仍然 @；
    - 所有待提醒队员都在时段外时，仍发送状态卡片且文字不含 @；
    - 时段外没 @ 的领奖提示（含恭喜卡片与常规提醒）在下一个时段内的时刻补发；
    - 插件每月清空小队数据后，个人设置仍在；
    - 按个人领取的人的失败提醒在时段外不 @，进入时段后补发。
    """
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)

    async def scenario():
        http.scores = "20,20,10,5"  # total 55 -> reaches 10 & 50
        http.reward_remains = {"522116": 1, "522117": 0}
        team = await create(plugin)
        save(plugin, CAPTAIN)
        for number, target in [(3, CROSS), (4, WX)]:
            await collect(
                plugin.cmd_map_member(
                    FakeEvent(sender=OWNER, message=[module.Comp.At(qq=target)]), number
                )
            )
        plugin.store.record_daily_baseline(
            team["team_id"],
            {"11": 20, "22": 20, "33": 10, "44": 5},
            total_points=55,
            at=datetime(2026, 11, 9, 0, 0, tzinfo=TZ),
        )
        # 全员把时段设为 20:00-24:00，因此在 10:00 全部处于时段外
        for qq in (OWNER, CAPTAIN, CROSS, WX):
            plugin.store.set_reminder_windows("aiocqhttp", qq, "20:00-24:00")

        # 1) 所有待提醒队员都在时段外（10:00，无凭证失效）：
        #    仍发送状态卡片，文字中不 @ 任何人；且 OWNER/CAPTAIN 的成行礼与 10 分档领奖提示不记入 reward_notices_sent
        t_morning = datetime(2026, 11, 9, 10, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: t_morning)
        plugin.store._clock = lambda: t_morning
        plugin.activity.clock = lambda: t_morning
        context.sent.clear()
        await plugin._run_reminders()
        assert len(context.sent) == 1
        morning_chain = context.sent[-1][1]
        assert mentions(module, morning_chain) == []
        assert any(
            isinstance(seg, module.Comp.Image) for seg in morning_chain.chain
        )
        assert (
            plugin.store.day_record(team["team_id"], "2026-11-09").get(
                "reward_notices_sent"
            )
            is None
        )

        # 2) 凭证失效提示在时段外（12:00）照常 @：
        #    同时跨过 100 分档（把总分升至 105，目标设 200），恭喜卡在 12:00 发送但因时段外不 @ 任何人，
        #    且 100 分档不记入 reward_notices_sent，留待 21:00 进入时段后补发！
        plugin.store.set_goal(team["team_id"], 200)
        http.scores = "40,40,15,10"
        http.reward_remains["522118"] = 1
        plugin.store.mark_credential_invalid(team["team_id"], GAME_OTHER)
        t_noon = datetime(2026, 11, 9, 12, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: t_noon)
        plugin.store._clock = lambda: t_noon
        plugin.activity.clock = lambda: t_noon
        context.sent.clear()
        await plugin._run_reminders()
        assert len(context.sent) == 2
        congrats_chain = context.sent[0][1]
        regular_chain = context.sent[1][1]
        # 恭喜卡在时段外不 @
        assert mentions(module, congrats_chain) == []
        # 常规提醒里签到与领奖均因时段外不 @，只有凭证失效的 CROSS 被照常 @
        assert mentions(module, regular_chain) == [CROSS]
        assert "活动凭证已失效" in texts(module, regular_chain)
        assert "今天尚未签到" not in texts(module, regular_chain)
        assert (
            plugin.store.day_record(team["team_id"], "2026-11-09").get(
                "reward_notices_sent"
            )
            is None
        )

        # 3) 21:00 进入时段（20:00-24:00）后：
        #    此前时段外没 @ 出去的签到提醒、成行礼、10 分档、100 分档领奖提示全部补发，并记入 reward_notices_sent
        t_night = datetime(2026, 11, 9, 21, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: t_night)
        plugin.store._clock = lambda: t_night
        plugin.activity.clock = lambda: t_night
        context.sent.clear()
        await plugin._run_reminders()
        assert len(context.sent) == 1
        night_chain = context.sent[-1][1]
        night_text = texts(module, night_chain)
        assert "今天尚未签到" in night_text
        assert "成行礼已满足条件且尚未领取" in night_text
        assert "10 分档礼包已满足条件且尚未领取" in night_text
        assert "100 分档礼包已满足条件且尚未领取" in night_text
        sent_rewards = plugin.store.day_record(team["team_id"], "2026-11-09").get(
            "reward_notices_sent"
        )
        assert sent_rewards is not None
        assert OWNER in sent_rewards.get("gift", [])
        assert OWNER in sent_rewards.get("10", [])
        assert OWNER in sent_rewards.get("100", [])

        # 4) 月末重置解散小队 + 跨月清空 state.json 后，个人提醒时段与免打扰设置完整保留
        plugin.store.set_workday_dnd("aiocqhttp", OWNER, True)
        plugin.store.set_failure_notify("aiocqhttp", OWNER, True)
        t_next_month = datetime(2026, 12, 1, 10, 0, tzinfo=TZ)
        monkeypatch.setattr(module.timeutil, "now", lambda: t_next_month)
        plugin.store._clock = lambda: t_next_month
        plugin.activity.clock = lambda: t_next_month
        assert plugin.store.teams() == []
        assert plugin.store.user_settings("aiocqhttp", OWNER) == {
            "failure_notify": True,
            "reminder_windows": ["20:00-24:00"],
            "workday_dnd": True,
        }

    asyncio.run(scenario())
