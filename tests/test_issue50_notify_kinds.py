"""#50 通知类型门禁、迁移及多群投递回归。"""

import asyncio
import json

import pytest

from core import notify
from core.store import SettingsError, Store
from test_group_checkin_mute import (
    GROUP_A, GROUP_B, PLATFORM, bind, members, mentions, sent_to,
    set_bot_members, subscribe, texts,
)
from test_server_team_flow import OWNER, create, setup


@pytest.mark.parametrize("kind", [item["id"] for item in notify.NOTIFY_KINDS])
@pytest.mark.parametrize("group_on", [False, True])
@pytest.mark.parametrize("user_on", [False, True])
def test_gate_matrix(tmp_path, monkeypatch, kind, group_on, user_on):
    _, plugin, _, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    if kind == "link_missing":
        plugin.store.update_settings({"notify_link_missing": group_on})
        assert plugin._notify_enabled(kind, PLATFORM, GROUP_A, OWNER) is group_on
        return
    plugin.store.set_notify_muted(PLATFORM, GROUP_A, kind, not group_on)
    if kind in notify.USER_NOTIFY_KINDS:
        plugin.store.update_user_settings(PLATFORM, OWNER, notify_kinds={kind: user_on})
    expected = group_on and (user_on if kind in notify.USER_NOTIFY_KINDS else True)
    assert plugin._notify_enabled(kind, PLATFORM, GROUP_A, OWNER) is expected
    assert plugin._notify_enabled(kind, PLATFORM, GROUP_B) is True


def test_migration_is_idempotent_and_preserves_false(tmp_path):
    settings = {
        "bindings": [{"platform_id": PLATFORM, "group_id": GROUP_A}],
        "muted_checkin_groups": [{"platform_id": PLATFORM, "group_id": GROUP_A}],
        "notify_all_done": False,
        "notify_rewards": False,
    }
    users = {"schema_version": 1, "users": {PLATFORM: {OWNER: {"failure_notify": False}}}}
    (tmp_path / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    (tmp_path / "users.json").write_text(json.dumps(users), encoding="utf-8")
    store = Store(tmp_path)
    assert set(store.settings["group_notify"][0]["disabled"]) == {"checkin", "all_done", "tier_congrats"}
    assert not {"muted_checkin_groups", "notify_all_done", "notify_rewards"} & store.settings.keys()
    kinds = store.user_settings(PLATFORM, OWNER)["notify_kinds"]
    assert kinds["failure"] is kinds["supercore_failure"] is False
    assert kinds["invalid_credential"] is kinds["rewards"] is kinds["auto_claimed"] is True
    disk_users = json.loads((tmp_path / "users.json").read_text(encoding="utf-8"))
    assert "failure_notify" not in disk_users["users"][PLATFORM][OWNER]
    first_settings = store.settings_snapshot()
    first_users = store.user_settings(PLATFORM, OWNER)
    again = Store(tmp_path)
    assert again.settings_snapshot() == first_settings
    assert again.user_settings(PLATFORM, OWNER) == first_users


def test_migration_write_failure_does_not_block_startup(tmp_path, monkeypatch):
    from core import store as store_module

    (tmp_path / "settings.json").write_text(json.dumps({
        "bindings": [{"platform_id": PLATFORM, "group_id": GROUP_A}],
        "muted_checkin_groups": [{"platform_id": PLATFORM, "group_id": GROUP_A}],
    }), encoding="utf-8")
    (tmp_path / "users.json").write_text(json.dumps({
        "users": {PLATFORM: {OWNER: {"failure_notify": False}}},
    }), encoding="utf-8")

    def fail_write(*args):
        raise PermissionError("test")

    monkeypatch.setattr(store_module, "_write_json", fail_write)
    store = Store(tmp_path)
    assert store.notify_muted(PLATFORM, GROUP_A, "all_done")
    assert not store.user_settings(PLATFORM, OWNER)["notify_kinds"]["failure"]


def test_group_validation_merges_filters_and_unbinds(tmp_path):
    store = Store(tmp_path)
    store.bind_group(PLATFORM, GROUP_A)
    store.update_settings({"group_notify": [
        {"platform_id": PLATFORM, "group_id": GROUP_A, "disabled": ["rewards", "unknown"]},
        {"platform_id": PLATFORM, "group_id": GROUP_A, "disabled": ["failure", "rewards"]},
        {"platform_id": PLATFORM, "group_id": GROUP_B, "disabled": ["checkin"]},
    ]})
    assert store.settings["group_notify"] == [{"platform_id": PLATFORM, "group_id": GROUP_A, "disabled": ["failure", "rewards"]}]
    with pytest.raises(SettingsError):
        store.update_user_settings(PLATFORM, OWNER, notify_kinds={"checkin": False})
    store.unbind_group(PLATFORM, GROUP_A)
    assert store.settings["group_notify"] == []


def test_closed_registration_group_keeps_invalid_pending_for_subscriber_group(tmp_path, monkeypatch):
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER), GROUP_B: members(OWNER)})

    async def scenario():
        team = await create(plugin)
        subscribe(plugin, OWNER, GROUP_A, GROUP_B)
        plugin.store.set_notify_muted(PLATFORM, GROUP_A, "invalid_credential", True)
        plugin.store.set_notify_muted(PLATFORM, GROUP_B, "invalid_credential", True)
        plugin.credentials.mark_invalid(OWNER)
        plugin.store.mark_credential_invalid(team["team_id"], OWNER)
        await plugin._run_reminders()
        assert OWNER in plugin.store.get_team(team["team_id"])["pending_invalid_owners"]
        assert all("活动凭证已失效" not in texts(module, msg) for _, msg in context.sent)
        plugin.store.set_notify_muted(PLATFORM, GROUP_B, "invalid_credential", False)
        context.sent.clear()
        await plugin._run_reminders()
        group_b = sent_to(context, GROUP_B)
        assert any("活动凭证已失效" in texts(module, msg) and OWNER in mentions(module, msg) for msg in group_b)
        assert OWNER not in plugin.store.get_team(team["team_id"])["pending_invalid_owners"]
        assert all("活动凭证已失效" not in texts(module, msg) for msg in sent_to(context, GROUP_A))

    asyncio.run(scenario())


def test_rewards_reach_other_group_and_are_booked_only_after_delivery(tmp_path, monkeypatch):
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER), GROUP_B: members(OWNER)})

    async def scenario():
        team = await create(plugin)
        subscribe(plugin, OWNER, GROUP_A, GROUP_B)
        for group in (GROUP_A, GROUP_B):
            plugin.store.set_notify_muted(PLATFORM, group, "checkin", True)
            plugin.store.set_notify_muted(PLATFORM, group, "rewards", True)
        plugin._reward_notice_targets = lambda **kw: (
            [] if OWNER in (kw["day"].get("reward_notices_sent", {}).get("gift") or [])
            else [("gift", "成行礼", [OWNER])], []
        )
        context.sent.clear()
        await plugin._run_reminders()
        assert not plugin.store.day_record(team["team_id"]).get("reward_notices_sent")
        assert not any("尚未领取" in texts(module, msg) for _, msg in context.sent)
        plugin.store.set_notify_muted(PLATFORM, GROUP_B, "rewards", False)
        context.sent.clear()
        await plugin._run_reminders()
        assert not sent_to(context, GROUP_A)
        group_b = sent_to(context, GROUP_B)
        assert len(group_b) == 1
        assert "尚未领取" in texts(module, group_b[0])
        assert texts(module, group_b[0]).endswith("\n" + plugin.store.settings_snapshot()["activity_url"])
        assert OWNER in plugin.store.day_record(team["team_id"])["reward_notices_sent"]["gift"]
        context.sent.clear()
        await plugin._run_reminders()
        assert not any("尚未领取" in texts(module, msg) for _, msg in context.sent)

    asyncio.run(scenario())


@pytest.mark.parametrize("reason", ["goal_reached", "checkin_muted", "all_done_sent"])
@pytest.mark.parametrize("kind", ["rewards", "auto_claimed"])
def test_registered_reward_reminders_include_activity_link_without_card(
    tmp_path, monkeypatch, reason, kind
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER)})
    http.scores = "13,0,0,0"

    async def scenario():
        team = await create(plugin)
        if reason == "goal_reached":
            plugin.store.set_goal(team["team_id"], 10)
        elif reason == "checkin_muted":
            plugin.store.set_notify_muted(PLATFORM, GROUP_A, "checkin", True)
        else:
            plugin.store.mark_all_done_sent(team["team_id"])

        reward = [("gift", "成行礼", [OWNER])]
        monkeypatch.setattr(
            plugin, "_reward_notice_targets",
            lambda **kwargs: (reward, []) if kind == "rewards" else ([], reward),
        )
        context.sent.clear()
        await plugin._run_reminders()
        sent = sent_to(context, GROUP_A)
        assert len(sent) == 1
        assert OWNER in mentions(module, sent[0])
        text = texts(module, sent[0])
        assert ("尚未领取" if kind == "rewards" else "已代为领取") in text
        assert not any(isinstance(item, module.Comp.Image) for item in sent[0].chain)
        activity_url = plugin.store.settings_snapshot()["activity_url"]
        assert activity_url and text.endswith("\n" + activity_url)
        assert text.count(activity_url) == 1
        sent_key = "reward_notices_sent" if kind == "rewards" else "auto_claimed_sent"
        assert OWNER in plugin.store.day_record(team["team_id"])[sent_key]["gift"]

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["rewards", "auto_claimed"])
def test_goal_reached_reward_flow_includes_link_and_deduplicates(tmp_path, monkeypatch, kind):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER)})
    http.only_owner = True
    http.scores = "13"

    async def scenario():
        team = await create(plugin)
        if kind == "auto_claimed":
            await plugin._run_claims()
        plugin.store.set_goal(team["team_id"], 10)
        context.sent.clear()
        await plugin._run_reminders()
        sent = sent_to(context, GROUP_A)
        assert len(sent) == 1
        text = texts(module, sent[0])
        assert ("尚未领取" if kind == "rewards" else "已代为领取") in text
        assert not any(isinstance(item, module.Comp.Image) for item in sent[0].chain)
        assert text.endswith("\n" + plugin.store.settings_snapshot()["activity_url"])
        assert OWNER in mentions(module, sent[0])
        sent_key = "reward_notices_sent" if kind == "rewards" else "auto_claimed_sent"
        assert OWNER in plugin.store.day_record(team["team_id"])[sent_key]["gift"]
        await plugin._run_reminders()
        assert len(sent_to(context, GROUP_A)) == 1

    asyncio.run(scenario())


def test_reward_and_receipt_share_one_activity_link(tmp_path, monkeypatch):
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER)})

    async def scenario():
        await create(plugin)
        plugin.store.set_notify_muted(PLATFORM, GROUP_A, "checkin", True)
        monkeypatch.setattr(plugin, "_reward_notice_targets", lambda **kwargs: (
            [("gift", "成行礼", [OWNER])], [("10", "10 分档奖励", [OWNER])]
        ))
        context.sent.clear()
        await plugin._run_reminders()
        sent = sent_to(context, GROUP_A)
        assert len(sent) == 1
        text = texts(module, sent[0])
        assert "尚未领取" in text and "已代为领取" in text
        activity_url = plugin.store.settings_snapshot()["activity_url"]
        assert activity_url and text.count(activity_url) == 1
        assert text.endswith("\n" + activity_url)

    asyncio.run(scenario())


def test_reward_reminder_does_not_append_empty_activity_link(tmp_path, monkeypatch):
    module, plugin, context, _, now = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER)})

    async def scenario():
        team = await create(plugin)
        plugin.store.set_notify_muted(PLATFORM, GROUP_A, "checkin", True)
        monkeypatch.setattr(plugin, "_reward_notice_targets", lambda **kwargs: (
            [("gift", "成行礼", [OWNER])], []
        ))
        settings = plugin.store.settings_snapshot()
        settings["activity_url"] = "  "
        context.sent.clear()
        await plugin._deliver_team_reminder_group(
            team, GROUP_A, members(OWNER), [], [OWNER], 0, "2026-11-09", now,
            settings, False, registered=True,
        )
        sent = sent_to(context, GROUP_A)
        assert len(sent) == 1
        assert texts(module, sent[0]).endswith("请前往活动页领取。")

    asyncio.run(scenario())


def test_supercore_failure_retries_in_other_subscribed_group(tmp_path, monkeypatch):
    module, plugin, context, _, now = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER), GROUP_B: members(OWNER)})

    async def scenario():
        await create(plugin)
        subscribe(plugin, OWNER, GROUP_A, GROUP_B)
        for group in (GROUP_A, GROUP_B):
            plugin.store.set_notify_muted(PLATFORM, group, "supercore_failure", True)
        plugin.store.begin_supercore_reward(
            OWNER, "daily_task", day="2026-11-09", schedule_slot="20:51"
        )
        plugin.store.finish_supercore_reward(OWNER, "daily_task", "failed", day="2026-11-09")
        context.sent.clear()
        await plugin._flush_pending_supercore_failure_notices(now)
        assert not context.sent
        assert not plugin.store.notice_sent(OWNER, "supercore:slot:20:51", day="2026-11-09")
        plugin.store.set_notify_muted(PLATFORM, GROUP_B, "supercore_failure", False)
        await plugin._flush_pending_supercore_failure_notices(now)
        assert not sent_to(context, GROUP_A)
        assert len(sent_to(context, GROUP_B)) == 1
        assert OWNER in mentions(module, sent_to(context, GROUP_B)[0])
        assert plugin.store.notice_sent(OWNER, "supercore:slot:20:51", day="2026-11-09")
        await plugin._flush_pending_supercore_failure_notices(now)
        assert len(sent_to(context, GROUP_B)) == 1

    asyncio.run(scenario())


def test_personal_receipt_does_not_depend_on_failure_setting(tmp_path, monkeypatch):
    module, plugin, context, _, clock = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    plugin.store.update_user_settings(PLATFORM, OWNER, notify_kinds={"failure": False, "auto_claimed": True})
    plugin.store.finish_owner_claim(OWNER, "09:50", "claimed", rewards={"gift": "claimed"})

    async def scenario():
        await plugin._notify_personal_rewards(OWNER, OWNER, PLATFORM, GROUP_A, "2026-11-09", clock)
        assert len(sent_to(context, GROUP_A)) == 1
        assert "已代为领取" in texts(module, sent_to(context, GROUP_A)[0])
        assert plugin.store.notice_sent(OWNER, "reward:gift", day="2026-11-09")

    asyncio.run(scenario())


@pytest.mark.parametrize("method,kind", [
    ("cmd_reward_notify", "rewards"),
    ("cmd_auto_claimed_notify", "auto_claimed"),
    ("cmd_supercore_failure_notify", "supercore_failure"),
])
def test_member_commands_modify_only_their_kind(tmp_path, monkeypatch, method, kind):
    from test_plugin_smoke import FakeEvent

    _, plugin, _, _, _ = setup(tmp_path, monkeypatch, day=9)

    async def scenario():
        event = FakeEvent(sender=OWNER)
        before = plugin.store.user_settings(PLATFORM, OWNER)["notify_kinds"]
        assert [item async for item in getattr(plugin, method)(event, "关")]
        kinds = plugin.store.user_settings(PLATFORM, OWNER)["notify_kinds"]
        assert kinds[kind] is False
        assert {name: value for name, value in kinds.items() if name != kind} == {
            name: value for name, value in before.items() if name != kind
        }
        assert [item async for item in getattr(plugin, method)(event, "开")]
        assert plugin.store.user_settings(PLATFORM, OWNER)["notify_kinds"][kind] is True

    asyncio.run(scenario())


def test_all_sections_filtered_is_silent_and_retains_pending(tmp_path, monkeypatch):
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER)})

    async def scenario():
        team = await create(plugin)
        for kind in notify.GROUP_NOTIFY_KINDS:
            plugin.store.set_notify_muted(PLATFORM, GROUP_A, kind, True)
        plugin.credentials.mark_invalid(OWNER)
        plugin.store.mark_credential_invalid(team["team_id"], OWNER)
        monkeypatch.setattr(plugin, "_reward_notice_targets", lambda **kwargs: (
            [("gift", "成行礼", [OWNER])], [("10", "10 分档奖励", [OWNER])]
        ))
        context.sent.clear()
        await plugin._run_reminders()
        assert context.sent == []
        day = plugin.store.day_record(team["team_id"])
        assert day["reminder_sent"] is True
        assert not day.get("reward_notices_sent")
        assert not day.get("auto_claimed_sent")
        assert OWNER in plugin.store.get_team(team["team_id"])["pending_invalid_owners"]

    asyncio.run(scenario())


def test_monthly_summary_gate_does_not_book_when_disabled(tmp_path, monkeypatch):
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A)
    set_bot_members(module, plugin, {GROUP_A: members(OWNER)})

    async def scenario():
        team = await create(plugin)
        plugin.store.set_notify_muted(PLATFORM, GROUP_A, "monthly_summary", True)
        context.sent.clear()
        await plugin._run_monthly_summary()
        assert context.sent == []
        assert not plugin.store.get_team(team["team_id"])["monthly_summary_sent"]
        plugin.store.set_notify_muted(PLATFORM, GROUP_A, "monthly_summary", False)
        await plugin._run_monthly_summary()
        assert len(sent_to(context, GROUP_A)) == 1
        assert plugin.store.get_team(team["team_id"])["monthly_summary_sent"]

    asyncio.run(scenario())


def test_panel_lists_all_kinds_and_independent_group_settings(tmp_path, monkeypatch):
    module, plugin, _, _, _ = setup(tmp_path, monkeypatch, day=9)
    bind(plugin, GROUP_A, GROUP_B)
    module.request.username = "admin"

    async def scenario():
        module.request.body = {"platform_id": PLATFORM, "group_id": GROUP_A, "kind": "monthly_summary", "muted": True}
        assert (await plugin.panel_group_notify())[0] == "json"
        data = (await plugin.panel_notifications())[1]
        assert {item["id"] for item in data["kinds"]} == {item["id"] for item in notify.NOTIFY_KINDS}
        assert all({"id", "label", "note", "group_only", "user_level", "admin_only", "accounting"} <= item.keys() for item in data["kinds"])
        groups = {row["group_id"]: row for row in data["groups"]}
        assert groups[GROUP_A]["disabled"] == ["monthly_summary"]
        assert groups[GROUP_B]["disabled"] == []
        assert data["switches"] == {"notify_link_missing": True}
        module.request.body["kind"] = "link_missing"
        assert (await plugin.panel_group_notify())[2] == 400

    asyncio.run(scenario())
