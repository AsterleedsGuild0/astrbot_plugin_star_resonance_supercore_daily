"""接口失效检测即时通知，仍遵循原有通知门禁和待通知记账。"""

import asyncio
from datetime import datetime, timedelta

import pytest

from test_notify_delivery import (
    GROUP_A, GROUP_B, bind, members, sent_to, set_bot_members, subscribe,
)
from test_server_team_flow import CROSS, GAME_OTHER, OWNER, create, mentions, save, setup, texts


@pytest.mark.parametrize("mode", ["team", "personal", "no_team"])
@pytest.mark.parametrize("endpoint", ["team_info", "team_points", "quota", "role", "write", "probe"])
def test_interface_invalidation_notifies_before_return_even_at_night(tmp_path, monkeypatch, mode, endpoint):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch)
    night = datetime(2026, 11, 8, 1, 7, tzinfo=module.timeutil.TZ)
    monkeypatch.setattr(module.timeutil, "now", lambda: night)
    plugin.activity.on_credential_invalid = plugin._notify_invalid_credential

    async def scenario():
        team = await create(plugin) if mode == "team" else None
        if mode == "personal":
            save(plugin)
        elif mode == "no_team":
            save(plugin)
            record = plugin.credentials.get(OWNER)
            plugin.credentials.save(
                OWNER, record["headers"], verified=True, consent_at=record["consent_at"],
                role=record["role"], origin_platform_id="aiocqhttp", origin_group_id=GROUP_A,
            )
        context.sent.clear()
        record = plugin.credentials.get(OWNER)
        http.fail = 7001
        team_id = team["team_id"] if team else None
        if endpoint in {"team_info", "team_points", "quota"}:
            with pytest.raises(module.ActivityError) as exc:
                await plugin.activity._query(record, endpoint, team_id)
            assert exc.value.code == "invalid_credential"
        elif endpoint == "role":
            with pytest.raises(module.ActivityError) as exc:
                await plugin.activity._claim_role(record, team_id=team_id)
            assert exc.value.code == "invalid_credential"
        elif endpoint == "write":
            status = await plugin.activity._write_outcome(record, 521975, team_id=team_id)
            assert status == "invalid_credential"
        else:
            await plugin.activity.probe_supercore_identity(OWNER, platform_id="aiocqhttp")
        assert plugin.credentials.get(OWNER)["invalid"]
        notices = sent_to(context, GROUP_A)
        assert len(notices) == 1
        assert mentions(module, notices[0]) == [OWNER]
        assert "活动凭证已失效" in texts(module, notices[0])
        assert not any(isinstance(seg, module.Comp.Image) for seg in notices[0].chain)
        if team:
            assert not plugin.store.get_team(team_id)["pending_invalid_owners"]
        else:
            assert plugin.store.notice_sent_ever(OWNER, "invalid_credential")
        await plugin.activity._invalidate_credential(record, team_id)
        await plugin._notify_invalid_credential(OWNER)
        assert len(context.sent) == 1

    asyncio.run(scenario())


def test_scheduled_credential_check_reads_all_usable_credentials(tmp_path, monkeypatch):
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    save(plugin, OWNER)
    save(plugin, GAME_OTHER)

    async def scenario():
        await plugin._run_credential_check()

    asyncio.run(scenario())
    assert http.calls == [(522109, OWNER), (522109, GAME_OTHER)]
    assert plugin.credentials.usable(OWNER)
    assert plugin.credentials.usable(GAME_OTHER)


def test_scheduled_credential_check_reuses_invalidation_for_7001(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch)
    save(plugin, OWNER)
    plugin.activity.on_credential_invalid = plugin._notify_invalid_credential
    http.fail = 7001

    async def scenario():
        await plugin._run_credential_check()

    asyncio.run(scenario())
    assert plugin.credentials.get(OWNER)["invalid"] is True
    notices = sent_to(context, GROUP_A)
    assert len(notices) == 1
    assert mentions(module, notices[0]) == [OWNER]
    assert "活动凭证已失效" in texts(module, notices[0])


@pytest.mark.parametrize("gate", ["group", "user", "queue", "subscription", "absent", "bot_absent", "delivery"])
def test_blocked_team_notice_keeps_pending_and_can_be_retried(tmp_path, monkeypatch, gate):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch)
    plugin.activity.on_credential_invalid = plugin._notify_invalid_credential
    bot = context.get_platform_inst("aiocqhttp").bot

    async def scenario():
        team = await create(plugin)
        context.sent.clear()
        if gate == "group":
            plugin.store.set_notify_muted("aiocqhttp", GROUP_A, "invalid_credential", True)
        elif gate == "user":
            plugin.store.update_user_settings("aiocqhttp", OWNER, notify_kinds={"invalid_credential": False})
        elif gate == "queue":
            plugin.store.leave_team(team["team_id"], OWNER)
        elif gate == "subscription":
            subscribe(plugin, OWNER)
        elif gate == "absent":
            bot.members = members()
        elif gate == "bot_absent":
            bot.members = [{"user_id": OWNER}]
        elif gate == "delivery":
            async def fail(*args, **kwargs):
                raise RuntimeError("synthetic delivery failure")
            monkeypatch.setattr(context, "send_message", fail)
        http.fail = 7001
        with pytest.raises(module.ActivityError):
            await plugin.activity._query(plugin.credentials.get(OWNER), "quota", team["team_id"])
        assert not context.sent
        assert OWNER in plugin.store.get_team(team["team_id"])["pending_invalid_owners"]
        if gate == "group":
            plugin.store.set_notify_muted("aiocqhttp", GROUP_A, "invalid_credential", False)
            await plugin._notify_invalid_credential(OWNER)
            assert len(context.sent) == 1
            assert not plugin.store.get_team(team["team_id"])["pending_invalid_owners"]

    asyncio.run(scenario())


def test_team_notice_uses_subscribed_group_and_mapped_qq_without_waiting_for_reminder(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch)
    bind(plugin, GROUP_A, GROUP_B)
    set_bot_members(module, plugin, {GROUP_A: members(), GROUP_B: members(OWNER)})
    plugin.activity.on_credential_invalid = plugin._notify_invalid_credential

    async def scenario():
        # 登记时保留本人映射，失效时本人已经只在订阅群里。
        set_bot_members(module, plugin, {GROUP_A: members(OWNER), GROUP_B: members(OWNER)})
        team = await create(plugin)
        subscribe(plugin, OWNER, GROUP_B)
        context.sent.clear()
        set_bot_members(module, plugin, {GROUP_A: members(), GROUP_B: members(OWNER)})
        http.fail = 7001
        with pytest.raises(module.ActivityError):
            await plugin.activity._query(plugin.credentials.get(OWNER), "team_points", team["team_id"])
        assert not sent_to(context, GROUP_A)
        assert len(sent_to(context, GROUP_B)) == 1
        assert mentions(module, sent_to(context, GROUP_B)[0]) == [OWNER]
        assert not plugin.store.get_team(team["team_id"])["pending_invalid_owners"]

    asyncio.run(scenario())


def test_concurrent_detection_and_relogin_do_not_duplicate_or_invalidate_new_tokens(tmp_path, monkeypatch):
    module, plugin, context, _, _ = setup(tmp_path, monkeypatch)
    plugin.activity.on_credential_invalid = plugin._notify_invalid_credential

    async def scenario():
        team = await create(plugin)
        context.sent.clear()
        old = plugin.credentials.get(OWNER)
        await asyncio.gather(*(plugin.activity._invalidate_credential(old, team["team_id"]) for _ in range(3)))
        assert len(context.sent) == 1
        headers = {**old["headers"], "T-ACCESS-TOKEN": "new-synthetic-token"}
        plugin.credentials.save(OWNER, headers, verified=True, consent_at=old["consent_at"], team_id=8123, role=old["role"])
        assert not await plugin.activity._invalidate_credential(old, team["team_id"])
        assert plugin.credentials.usable(OWNER)
        assert len(context.sent) == 1
        await plugin.activity._invalidate_credential(plugin.credentials.get(OWNER), team["team_id"])
        assert len(context.sent) == 2

    asyncio.run(scenario())


def test_network_error_or_successful_credential_renewal_does_not_notify(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch)
    plugin.activity.on_credential_invalid = plugin._notify_invalid_credential

    async def scenario():
        team = await create(plugin)
        context.sent.clear()
        record = plugin.credentials.get(OWNER)
        original = http.post

        def network_error(*args, **kwargs):
            raise OSError("synthetic network error")

        monkeypatch.setattr(http, "post", network_error)
        with pytest.raises(module.ActivityError) as exc:
            await plugin.activity._query(record, "quota", team["team_id"])
        assert exc.value.code == "network"
        assert plugin.credentials.usable(OWNER) and not context.sent
        monkeypatch.setattr(http, "post", original)
        http.fail = 7001

        async def renewed(active_record):
            http.fail = None
            return True

        monkeypatch.setattr(plugin.activity, "_try_refresh_credential", renewed)
        await plugin.activity._query(record, "quota", team["team_id"])
        assert plugin.credentials.usable(OWNER) and not context.sent

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["team", "personal", "no_team"])
def test_alt_account_notifies_mapped_member_or_login_initiator(tmp_path, monkeypatch, mode):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch)
    plugin.activity.on_credential_invalid = plugin._notify_invalid_credential

    async def scenario():
        team = await create(plugin) if mode == "team" else None
        save(plugin, GAME_OTHER)
        record = plugin.credentials.get(GAME_OTHER)
        plugin.credentials.save(
            GAME_OTHER, record["headers"], verified=True, consent_at=record["consent_at"],
            team_id=8123 if mode != "no_team" else None, role=record["role"],
            initiator_qq=CROSS, origin_platform_id="aiocqhttp", origin_group_id=GROUP_A,
        )
        if team:
            plugin.store.map_member(team["team_id"], "33", CROSS, members(OWNER, CROSS))
        context.sent.clear()
        http.fail = 7001
        with pytest.raises(module.ActivityError):
            await plugin.activity._query(plugin.credentials.get(GAME_OTHER), "quota")
        assert len(context.sent) == 1
        assert mentions(module, context.sent[0][1]) == [CROSS]
        assert GAME_OTHER not in mentions(module, context.sent[0][1])

    asyncio.run(scenario())


def test_reminder_detects_invalid_once_without_duplicate_scheduled_notice(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch)
    plugin.activity.on_credential_invalid = plugin._notify_invalid_credential

    async def scenario():
        await create(plugin)
        context.sent.clear()
        http.fail = 7001
        await asyncio.wait_for(plugin._run_reminders(), timeout=3)
        notices = [msg for _, msg in context.sent if "活动凭证已失效" in texts(module, msg)]
        assert len(notices) == 1
        assert mentions(module, notices[0]) == [OWNER]

    asyncio.run(scenario())


def test_relogin_during_notice_membership_query_suppresses_stale_notice(tmp_path, monkeypatch):
    _, plugin, context, _, _ = setup(tmp_path, monkeypatch)
    plugin.activity.on_credential_invalid = plugin._notify_invalid_credential

    async def scenario():
        team = await create(plugin)
        context.sent.clear()
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed_members(*args):
            entered.set()
            await release.wait()
            return members(OWNER)

        monkeypatch.setattr(plugin, "_cached_group_members", delayed_members)
        task = asyncio.create_task(plugin.activity._invalidate_credential(
            plugin.credentials.get(OWNER), team["team_id"]
        ))
        await asyncio.wait_for(entered.wait(), timeout=2)
        save(plugin)
        release.set()
        await task
        assert not context.sent
        assert plugin.credentials.usable(OWNER)
        assert not plugin.store.get_team(team["team_id"])["pending_invalid_owners"]

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["team", "personal", "no_team"])
@pytest.mark.parametrize("blocked_by", ["muted", "delivery", "network"])
def test_force_check_retries_unsent_invalid_notices_without_repeating_sent(
    tmp_path, monkeypatch, mode, blocked_by
):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch)

    async def scenario():
        team = await create(plugin) if mode == "team" else None
        if mode != "team":
            save(plugin)
        if mode == "no_team":
            record = plugin.credentials.get(OWNER)
            plugin.credentials.save(
                OWNER, record["headers"], verified=True, consent_at=record["consent_at"],
                role=record["role"], origin_platform_id="aiocqhttp", origin_group_id=GROUP_A,
            )
        context.sent.clear()
        original_send = context.send_message
        if blocked_by == "delivery":
            async def fail_send(*args, **kwargs):
                raise RuntimeError("synthetic delivery failure")
            monkeypatch.setattr(context, "send_message", fail_send)
        else:
            plugin.store.set_notify_muted("aiocqhttp", GROUP_A, "invalid_credential", True)
        http.fail = 7001
        assert (await plugin._check_credentials(force=True))["invalid"] == 1
        assert plugin.credentials.get(OWNER)["invalid"]
        assert not context.sent
        if team:
            assert OWNER in plugin.store.get_team(team["team_id"])["pending_invalid_owners"]
        else:
            assert not plugin.store.notice_sent_ever(OWNER, "invalid_credential")

        monkeypatch.setattr(context, "send_message", original_send)
        plugin.store.set_notify_muted("aiocqhttp", GROUP_A, "invalid_credential", False)
        if blocked_by == "network":
            original_post = http.post

            def fail_read(*args, **kwargs):
                raise OSError("synthetic network error")

            monkeypatch.setattr(http, "post", fail_read)
            assert (await plugin._check_credentials(force=True))["failed"] == 1
            assert not context.sent
            monkeypatch.setattr(http, "post", original_post)
        assert (await plugin._check_credentials(force=True))["invalid"] == 1
        notices = sent_to(context, GROUP_A)
        assert len(notices) == 1
        assert mentions(module, notices[0]) == [OWNER]
        assert "活动凭证已失效" in texts(module, notices[0])
        if team:
            assert not plugin.store.get_team(team["team_id"])["pending_invalid_owners"]
        else:
            assert plugin.store.notice_sent_ever(OWNER, "invalid_credential")

        # 同一天重复检测、跨天检测和并发通知出口都不能重发同一次失效。
        assert (await plugin._check_credentials(force=True))["invalid"] == 1
        tomorrow = module.timeutil.now() + timedelta(days=1)
        monkeypatch.setattr(module.timeutil, "now", lambda: tomorrow)
        await asyncio.gather(
            plugin._check_credentials(force=True),
            plugin._notify_invalid_credential(OWNER),
            plugin._notify_invalid_credential(OWNER),
        )
        assert len(context.sent) == 1

    asyncio.run(scenario())
