"""Issue #42: personal overview, panel ledger, status and opt-in receipts."""
import asyncio
from datetime import datetime

import pytest

from test_plugin_smoke import consume, panel_call
from test_silent_mode import (
    GROUP, PERSONAL_OWNER, MEMBER_IN_GROUP, STRANGER_QQ,
    setup, save_credential, group_event, team_info, quota, envelope,
)


def freeze(module, plugin, monkeypatch, hour=9, minute=50):
    moment = datetime(2026, 11, 7, hour, minute, tzinfo=module.timeutil.TZ)
    monkeypatch.setattr(module.timeutil, "now", lambda: moment)
    plugin.store._clock = lambda: moment
    plugin.activity.clock = lambda: moment
    return moment


@pytest.mark.parametrize("owner", [PERSONAL_OWNER, "wxSyntheticOpenid00000000001"])
def test_personal_overview_fields_and_unbinding(tmp_path, monkeypatch, owner):
    module, plugin, _ = setup(tmp_path)
    freeze(module, plugin, monkeypatch)
    save_credential(plugin, owner=owner, initiator_qq=MEMBER_IN_GROUP)
    plugin.store.finish_owner_claim(owner, "09:50", "claimed", tasks=[
        {"task": "daily_checkin", "status": "claimed"}
    ])
    kind, data = panel_call(module, plugin, "panel_overview")
    assert kind == "json"
    row = data["bindings"][0]["personal_members"][0]
    assert row["owner_qq"] == owner
    assert row["notify_qq"] == MEMBER_IN_GROUP
    assert row["label"] == "虚构昵称"
    assert row["avatar"] == "https://example.invalid/avatar.jpg"
    assert row["team_name"] == "虚构服务器小队"
    assert row["last_used_at"] == plugin.credentials.rows()[0]["last_used_at"]
    assert row["failure_notify"] is True
    assert row["today_claim"]["tasks"] == [{"task": "daily_checkin", "status": "claimed"}]
    plugin.store.update_settings({"bindings": []})
    _, data = panel_call(module, plugin, "panel_overview")
    assert data["bindings"] == []
    assert panel_call(module, plugin, "panel_claim_personal", args=(owner,),
                      body={"tasks": ["daily_checkin"]})[0] == "error"


def test_personal_panel_daily_ledger_excludes_same_slot_automatic_request(tmp_path, monkeypatch):
    module, plugin, _ = setup(tmp_path)
    freeze(module, plugin, monkeypatch)
    save_credential(plugin)
    plugin.client.responses = [team_info(), quota(1), envelope({"ret": 0}), quota(0)]
    kind, data = panel_call(module, plugin, "panel_claim_personal", args=(PERSONAL_OWNER,),
                            body={"tasks": ["daily_checkin"]})
    assert kind == "json"
    assert data["results"][0]["status"] == "claimed"
    entry = plugin.store.owner_claim(PERSONAL_OWNER, "09:50")
    assert entry["tasks"] == [{"task": "daily_checkin", "status": "claimed"}]
    asyncio.run(plugin._run_personal_claims("09:50", "2026-11-07"))
    assert plugin.client.calls.count(522114) == 1
    assert plugin.client.responses == []


def test_personal_automatic_switch_off_claims_daily_only(tmp_path, monkeypatch):
    module, plugin, context = setup(tmp_path)
    freeze(module, plugin, monkeypatch)
    save_credential(plugin)
    plugin.store.update_settings({"auto_team_rewards": False})
    plugin.client.responses = [team_info(), quota(1), envelope({"ret": 0}), quota(0)]
    asyncio.run(plugin._run_personal_claims("09:50", "2026-11-07"))
    assert plugin.client.calls == [522109, 521971, 522114, 521971]
    assert context.sent == []

@pytest.mark.parametrize("owner", [PERSONAL_OWNER, "wxSyntheticOpenid00000000001"])
def test_personal_status_text_and_stranger_login(tmp_path, monkeypatch, owner):
    module, plugin, _ = setup(tmp_path)
    freeze(module, plugin, monkeypatch)
    save_credential(plugin, owner=owner, initiator_qq=MEMBER_IN_GROUP)
    plugin.store.finish_owner_claim(owner, "09:50", "already", tasks=[
        {"task": "daily_checkin", "status": "already"},
        {"task": "paid_checkin", "status": "ineligible"},
        {"task": "team_gift", "status": "already"},
        {"task": "team_point_tiers", "status": "claimed"},
    ], rewards={"gift": "already", "10": "claimed", "50": "ineligible"})
    plugin.store.update_user_settings("aiocqhttp", MEMBER_IN_GROUP,
                                      failure_notify=True, reminder_windows=["18:00-24:00"])
    result = consume(plugin.cmd_status(group_event(sender=MEMBER_IN_GROUP)))[0].payload
    assert result[0] == "plain"
    text = result[1]
    for expected in (
        "按个人领取",
        "【今日】",
        "消费签到",
        "【本月】",
        "成行礼：已领取（11-07）",
        "档位：10✅ 50⚠️",
        "失败提醒：开启",
        "18:00-24:00",
    ):
        assert expected in text
    assert "小队成行礼：" not in text
    assert "小队积分档位奖励：" not in text
    assert "100" not in text.split("档位：")[1].splitlines()[0]
    stranger = consume(plugin.cmd_status(group_event(sender=STRANGER_QQ)))[0].payload
    assert stranger[0] == "plain" and "登录" in stranger[1]
    assert plugin.client.calls == []


def test_personal_receipt_requires_opt_in_window_and_deduplicates(tmp_path, monkeypatch):
    module, plugin, context = setup(tmp_path)
    moment = freeze(module, plugin, monkeypatch)
    save_credential(plugin)
    plugin.store.set_failure_notify("aiocqhttp", PERSONAL_OWNER, False)
    plugin.store.update_user_settings("aiocqhttp", PERSONAL_OWNER, notify_kinds={"auto_claimed": False})
    plugin.store.finish_owner_claim(PERSONAL_OWNER, "09:50", "claimed",
        rewards={"gift": "claimed", "10": "claimed", "50": "unconfirmed"})
    async def notify(at):
        await plugin._notify_personal_rewards(PERSONAL_OWNER, PERSONAL_OWNER,
            "aiocqhttp", GROUP, "2026-11-07", at)
    asyncio.run(notify(moment))
    assert context.sent == []
    plugin.store.update_user_settings("aiocqhttp", PERSONAL_OWNER,
        notify_kinds={"auto_claimed": True}, reminder_windows=["18:00-24:00"])
    asyncio.run(notify(moment))
    assert context.sent == []
    plugin.store.finish_owner_claim(PERSONAL_OWNER, "16:50", "already",
        rewards={"gift": "already", "10": "already"})
    asyncio.run(notify(moment.replace(hour=18)))
    asyncio.run(notify(moment.replace(hour=19)))
    assert len(context.sent) == 1
    _, message = context.sent[0]
    text = "".join(getattr(part, "text", "") for part in message.chain)
    assert "小队成行礼" in text and "10 分档" in text and "50 分档" not in text
