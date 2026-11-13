"""#53: opt-in success notices for confirmed scheduled daily claims."""

import asyncio
import json
from datetime import datetime

import pytest

from core.store import Store
from test_fallback_claims import full_quota, prepare as fallback_setup
from test_notify_delivery import GROUP_A, GROUP_B, bind, members, set_bot_members, subscribe
from test_plugin_smoke import FakeEvent, consume, panel_call
from test_server_team_flow import CAPTAIN, CROSS, OWNER, create, mentions, save, setup, texts
from test_silent_mode import (
    PERSONAL_OWNER, FakeClient, envelope, group_event, quota, run_claims,
    save_credential, setup as personal_setup, team_info,
)

PLATFORM = "aiocqhttp"


def enable(plugin, qq, enabled=True):
    plugin.store.update_user_settings(PLATFORM, qq, notify_kinds={"checkin_success": enabled})


def test_defaults_and_legacy_settings_survive_reload(tmp_path):
    (tmp_path / "users.json").write_text(json.dumps({
        "schema_version": 1, "issue49_migrated": True,
        "users": {PLATFORM: {
            OWNER: {"notify_kinds": {"rewards": False, "failure": True}},
            CAPTAIN: {"failure_notify": False},
        }},
    }), encoding="utf-8")
    store = Store(tmp_path)
    for qq in (OWNER, CAPTAIN, PERSONAL_OWNER):
        assert store.user_settings(PLATFORM, qq)["notify_kinds"]["checkin_success"] is False
    assert store.user_settings(PLATFORM, OWNER)["notify_kinds"]["rewards"] is False
    assert store.user_settings(PLATFORM, CAPTAIN)["notify_kinds"]["failure"] is False
    assert store.notify_muted(PLATFORM, GROUP_A, "checkin_success") is False
    store.update_user_settings(PLATFORM, OWNER, notify_kinds={"checkin_success": True})
    reloaded = Store(tmp_path)
    assert reloaded.user_settings(PLATFORM, OWNER)["notify_kinds"]["checkin_success"] is True
    assert reloaded.user_settings(PLATFORM, OWNER)["notify_kinds"]["rewards"] is False
    assert reloaded.user_settings(PLATFORM, CAPTAIN)["notify_kinds"]["checkin_success"] is False


def test_command_and_panel_share_setting(tmp_path, monkeypatch):
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    event = FakeEvent(sender=OWNER)
    assert "已关闭" in consume(plugin.cmd_checkin_success_notify(event, "查看"))[0].payload[1]
    assert "已开启" in consume(plugin.cmd_checkin_success_notify(event, "开"))[0].payload[1]
    assert plugin.store.user_settings(PLATFORM, OWNER)["notify_kinds"]["checkin_success"] is True
    result = panel_call(module, plugin, "panel_user_settings", body={
        "platform_id": PLATFORM, "qq": OWNER, "notify_kinds": {"checkin_success": False},
    })
    assert result[0] == "json"
    assert "已关闭" in consume(plugin.cmd_checkin_success_notify(event))[0].payload[1]
    assert "超核通知 签到成功" in consume(plugin.cmd_checkin_success_notify(event, "错误"))[0].payload[1]
    assert context.sent == []

def test_independent_member_panel_save_keeps_implicit_delivery_group(tmp_path, monkeypatch):
    module, plugin, context = personal_setup(tmp_path)
    moment = datetime(2026, 11, 2, 9, 50, tzinfo=module.timeutil.TZ)
    monkeypatch.setattr(module.timeutil, "now", lambda: moment)
    plugin.store._clock = plugin.activity.clock = lambda: moment
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})
    save_credential(plugin)
    snapshot = panel_call(module, plugin, "panel_notifications")[1]
    person = next(row for row in snapshot["people"] if row["qq"] == PERSONAL_OWNER)
    assert person["effective_groups"] == [{"platform_id": PLATFORM, "group_id": GROUP_A}]
    result = panel_call(module, plugin, "panel_user_settings", body={
        "platform_id": PLATFORM, "qq": PERSONAL_OWNER,
        "notify_groups": person["effective_groups"], "notify_kinds": {"checkin_success": True},
    })
    assert result[0] == "json"
    plugin.client.responses = [team_info(), quota(1), envelope({"ret": 0}), quota(0)]
    asyncio.run(plugin._run_claims())
    assert len(context.sent) == 1
    assert mentions(module, context.sent[0][1]) == [PERSONAL_OWNER]


@pytest.mark.parametrize("source", ["self", "admin", "points"])
def test_marked_or_inferred_checkin_does_not_send_success(tmp_path, monkeypatch, source):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=8)
    plugin.store.update_settings({"auto_team_rewards": False})

    async def scenario():
        team = await create(plugin)
        enable(plugin, CAPTAIN)
        if source == "self":
            reply = [item async for item in plugin.cmd_mark(FakeEvent(sender=CAPTAIN))]
            assert "本人确认" in reply[0].payload[1]
        elif source == "admin":
            module.request.body = {"member_id": "22", "done": True}
            assert (await plugin.panel_checkin_member(team["team_id"]))[1]["source"] == "admin"
        else:
            plugin.store.record_daily_baseline(team["team_id"], {"11": 3, "22": 7, "33": 2, "44": 1})
            plugin.store.record_points_only(team["team_id"], {"22": 8})
            current = plugin.store.get_team(team["team_id"])
            baseline, _ = plugin.store.baseline_for_day(team["team_id"])
            rows = module.reminder.member_rows(current, {}, today="2026-11-08", baseline=baseline)
            captain = next(row for row in rows if row["member_id"] == "22")
            assert (captain["checkin_status"], captain["source_label"]) == ("done", "积分推算")
        http.daily_done.add(OWNER)
        context.sent.clear()
        await plugin._run_claims()
        assert context.sent == []

    asyncio.run(scenario())


def test_paid_checkin_alone_does_not_send_daily_success(tmp_path, monkeypatch):
    module, plugin, context = personal_setup(tmp_path)
    moment = datetime(2026, 11, 8, 20, 50, tzinfo=module.timeutil.TZ)
    monkeypatch.setattr(module.timeutil, "now", lambda: moment)
    plugin.store._clock = plugin.activity.clock = lambda: moment
    save_credential(plugin)
    enable(plugin, PERSONAL_OWNER)
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["20:50"], "fallback_claim_time": ""})
    plugin.store.set_paid_checkin(PLATFORM, PERSONAL_OWNER, True)
    plugin.client.responses = [team_info(), full_quota(daily_remain=0, paid_remain=1),
                               envelope({"ret": 0}), full_quota(daily_remain=0, paid_remain=0)]
    asyncio.run(plugin._run_claims())
    tasks = plugin.store.owner_claim(PERSONAL_OWNER, "20:50")["tasks"]
    assert {row["task"]: row["status"] for row in tasks}["paid_checkin"] == "claimed"
    assert context.sent == []


def test_team_and_personal_actual_claims_are_combined_per_group(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=8)
    plugin.store.update_settings({"auto_team_rewards": False})
    context.get_platform_inst(PLATFORM).bot.members.append({"user_id": PERSONAL_OWNER})

    async def scenario():
        await create(plugin)
        save(plugin, CAPTAIN)  # 成功领取但没有开启通知。
        save_credential(plugin, owner=PERSONAL_OWNER, team_id=82002)
        personal_http = FakeClient()
        personal_http.responses = [team_info(PERSONAL_OWNER, team_id=82002), quota(1), envelope({"ret": 0}), quota(0)]
        original_post = http.post

        def post(url, **kwargs):
            if str(kwargs.get("headers", {}).get("T-OPENID", "")).startswith("SYNTHETIC_OPENID"):
                return personal_http.post(url, **kwargs)
            return original_post(url, **kwargs)

        http.post = post
        enable(plugin, OWNER)
        enable(plugin, PERSONAL_OWNER)
        context.sent.clear()
        await plugin._run_claims()
        assert OWNER in http.daily_done and CAPTAIN in http.daily_done
        assert personal_http.responses == []
        assert len(context.sent) == 1
        target, message = context.sent[0]
        assert target == f"{PLATFORM}:GroupMessage:{GROUP_A}"
        assert set(mentions(module, message)) == {OWNER, PERSONAL_OWNER}
        assert texts(module, message).strip() == "今日签到积分已自动领取。"
        assert CAPTAIN not in mentions(module, message)
        await plugin._run_claims()
        assert len(context.sent) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("personal_first", [False, True])
@pytest.mark.parametrize("team_left,personal_dnd,expected", [
    (True, False, True),
    (False, True, True),
    (False, False, True),
    (True, True, False),
])
def test_same_qq_uses_any_eligible_success_source(
    tmp_path, monkeypatch, personal_first, team_left, personal_dnd, expected,
):
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)

    async def scenario():
        team = await create(plugin)
        if team_left:
            plugin.store.leave_team(team["team_id"], OWNER)
        enable(plugin, OWNER)
        subscribe(plugin, OWNER, GROUP_A)
        if personal_dnd:
            plugin.store.update_user_settings(PLATFORM, PERSONAL_OWNER, workday_dnd=True)
        team_source = (team["team_id"], PLATFORM, GROUP_A, OWNER, OWNER)
        personal_source = (None, PLATFORM, GROUP_A, PERSONAL_OWNER, OWNER)
        successes = [personal_source, team_source] if personal_first else [team_source, personal_source]
        context.sent.clear()

        await plugin._notify_checkin_successes(successes, "2026-11-09")
        if expected:
            assert len(context.sent) == 1
            assert mentions(module, context.sent[0][1]) == [OWNER]
            assert texts(module, context.sent[0][1]).strip() == "今日签到积分已自动领取。"
        else:
            assert context.sent == []

        # 同一天即使解除拦截或重复处理也不补发、不重复 @。
        plugin.store.update_user_settings(PLATFORM, PERSONAL_OWNER, workday_dnd=False)
        await plugin._notify_checkin_successes(successes, "2026-11-09")
        assert len(context.sent) == int(expected)

    asyncio.run(scenario())


def test_scheduled_team_and_personal_claims_for_same_qq(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=8)
    plugin.store.update_settings({"auto_team_rewards": False})

    async def scenario():
        team = await create(plugin)
        plugin.store.map_member(team["team_id"], "11", CROSS, context.get_platform_inst(PLATFORM).bot.members)
        plugin.store.leave_team(team["team_id"], CROSS)
        subscribe(plugin, CROSS, GROUP_A)
        enable(plugin, CROSS)
        save_credential(plugin, owner=PERSONAL_OWNER, initiator_qq=CROSS, team_id=82002)
        personal_http = FakeClient()
        personal_http.responses = [team_info(PERSONAL_OWNER, team_id=82002), quota(1), envelope({"ret": 0}), quota(0)]
        original_post = http.post

        def post(url, **kwargs):
            if str(kwargs.get("headers", {}).get("T-OPENID", "")).startswith("SYNTHETIC_OPENID"):
                return personal_http.post(url, **kwargs)
            return original_post(url, **kwargs)

        http.post = post
        context.sent.clear()
        await plugin._run_claims()
        assert OWNER in http.daily_done and personal_http.responses == []
        assert len(context.sent) == 1
        assert context.sent[0][0] == f"{PLATFORM}:GroupMessage:{GROUP_A}"
        assert mentions(module, context.sent[0][1]) == [CROSS]
        assert texts(module, context.sent[0][1]).strip() == "今日签到积分已自动领取。"

    asyncio.run(scenario())


@pytest.mark.parametrize("payloads", [
    [team_info(), quota(0)],
    [team_info(), quota(1), envelope({"ret": 40006}), quota(0)],
    [team_info(), quota(1), envelope({"ret": 0}), quota(1)],
    [team_info(), quota(1, qualified=0)],
])
def test_personal_already_or_unconfirmed_never_sends_success(tmp_path, payloads):
    module, plugin, context = personal_setup(tmp_path)
    plugin.store.update_settings({"claim_time_source": "custom", "claim_times": ["09:50"]})
    save_credential(plugin)
    enable(plugin, PERSONAL_OWNER)
    plugin.store.update_user_settings(PLATFORM, PERSONAL_OWNER, notify_kinds={"failure": False})
    plugin.client.responses.extend(payloads)
    run_claims(plugin)
    assert context.sent == []


@pytest.mark.parametrize("entry", ["command", "panel"])
def test_manual_daily_claim_does_not_send_success(tmp_path, monkeypatch, entry):
    module, plugin, context = personal_setup(tmp_path)
    moment = datetime(2026, 11, 7, 9, 50, tzinfo=module.timeutil.TZ)
    monkeypatch.setattr(module.timeutil, "now", lambda: moment)
    plugin.store._clock = plugin.activity.clock = lambda: moment
    save_credential(plugin)
    enable(plugin, PERSONAL_OWNER)
    plugin.client.responses = [team_info(), quota(1), envelope({"ret": 0}), quota(0)]
    if entry == "command":
        result = consume(plugin.cmd_claim(group_event()))
        assert result
    else:
        result = panel_call(module, plugin, "panel_claim_personal", args=(PERSONAL_OWNER,), body={"tasks": ["daily_checkin"]})
        assert result[0] == "json" and result[1]["results"][0]["status"] == "claimed"
    assert context.sent == []


def test_fallback_success_stays_silent(tmp_path, monkeypatch):
    _, plugin, context = fallback_setup(tmp_path, monkeypatch)
    enable(plugin, PERSONAL_OWNER)
    plugin.store.update_settings({"auto_team_rewards": False, "fallback_supercore_enabled": False})
    plugin.client.responses = [team_info(), full_quota(daily_remain=1), envelope({"ret": 0}), full_quota(daily_remain=0)]
    asyncio.run(plugin._run_fallback_claims())
    assert plugin.store.owner_claim(PERSONAL_OWNER, "fallback")["status"] == "claimed"
    assert context.sent == []


def test_subscription_group_switch_and_dedup_persist_across_reload(tmp_path, monkeypatch):
    module, plugin, context, _, now = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER, CAPTAIN), GROUP_B: members(OWNER, CAPTAIN)})
    enable(plugin, OWNER)
    enable(plugin, CAPTAIN)
    subscribe(plugin, OWNER, GROUP_A, GROUP_B)
    subscribe(plugin, CAPTAIN, GROUP_A, GROUP_B)
    plugin.store.set_notify_muted(PLATFORM, GROUP_A, "checkin_success", True)
    successes = [(None, PLATFORM, GROUP_A, qq, qq) for qq in (OWNER, CAPTAIN)]

    async def scenario():
        await asyncio.gather(plugin._notify_checkin_successes(successes, "2026-11-09"),
                             plugin._notify_checkin_successes(successes, "2026-11-09"))
        assert len(context.sent) == 1
        assert context.sent[0][0] == f"{PLATFORM}:GroupMessage:{GROUP_B}"
        assert set(mentions(module, context.sent[0][1])) == {OWNER, CAPTAIN}
        assert texts(module, context.sent[0][1]).strip() == "今日签到积分已自动领取。"
        plugin.store.set_notify_muted(PLATFORM, GROUP_A, "checkin_success", False)
        plugin.store = Store(plugin.store.data_dir, clock=lambda: now)
        await plugin._notify_checkin_successes(successes, "2026-11-09")
        assert len(context.sent) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("block", ["windows", "workday", "not_subscribed", "not_in_group"])
def test_blocked_notices_are_not_delayed(tmp_path, monkeypatch, block):
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    enable(plugin, OWNER)
    if block == "windows":
        plugin.store.update_user_settings(PLATFORM, OWNER, reminder_windows=["18:00-24:00"])
    elif block == "workday":
        plugin.store.update_user_settings(PLATFORM, OWNER, workday_dnd=True)
    elif block == "not_subscribed":
        subscribe(plugin, OWNER)
    else:
        set_bot_members(module, plugin, {GROUP_A: members(CAPTAIN)})
    successes = [(None, PLATFORM, GROUP_A, OWNER, OWNER)]

    async def scenario():
        await plugin._notify_checkin_successes(successes, "2026-11-09")
        assert context.sent == []
        plugin.store.update_user_settings(PLATFORM, OWNER, reminder_windows=[], workday_dnd=False)
        # A later reminder has no success event to replay.
        await plugin._flush_pending_personal_failure_notices(module.timeutil.now())
        assert context.sent == []
        if block in {"windows", "workday", "not_in_group"}:
            await plugin._notify_checkin_successes(successes, "2026-11-09")
            assert context.sent == []

    asyncio.run(scenario())
