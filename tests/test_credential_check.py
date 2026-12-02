"""管理员强制检测的权限、完整范围与并发安全。"""

import asyncio
import importlib
from types import SimpleNamespace

import pytest

from test_plugin_smoke import FakeEvent
from test_server_team_flow import GAME_OTHER, OWNER, Response, collect, save, setup


def test_force_check_includes_invalid_unverified_and_unrouted_credentials(tmp_path, monkeypatch):
    _, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    save(plugin, OWNER)
    save(plugin, GAME_OTHER)
    plugin.credentials.mark_invalid(OWNER)
    record = plugin.credentials.get(GAME_OTHER)
    plugin.credentials.save(
        GAME_OTHER, record["headers"], verified=False, consent_at=record["consent_at"],
    )
    assert plugin.store.settings_snapshot()["credential_check_enabled"] is False

    result = asyncio.run(plugin._check_credentials(force=True))

    assert result["total"] == result["valid"] == 2
    assert result["invalid"] == result["failed"] == 0
    assert http.calls == [(522109, OWNER), (522109, GAME_OTHER)]
    assert plugin.credentials.usable(OWNER)
    assert plugin.credentials.get(GAME_OTHER)["verified"] is False
    assert plugin.credentials.usable(GAME_OTHER) is None
    assert "有效 2 份" in result["message"]


def test_force_check_isolates_invalid_and_network_failures(tmp_path, monkeypatch):
    _, plugin, context, http, _ = setup(tmp_path, monkeypatch)
    save(plugin, OWNER)
    save(plugin, GAME_OTHER)
    plugin.credentials.mark_invalid(GAME_OTHER)
    original = http.post

    def response(url, **kwargs):
        owner = kwargs["headers"]["T-OPENID"].removeprefix("fictional-openid-")
        if owner == OWNER:
            return Response({"ret": 7001, "data": {}})
        raise OSError("synthetic network error")

    monkeypatch.setattr(http, "post", response)
    result = asyncio.run(plugin._check_credentials(force=True))
    assert (result["valid"], result["invalid"], result["failed"]) == (0, 1, 1)
    assert plugin.credentials.get(OWNER)["invalid"] is True
    assert plugin.credentials.get(GAME_OTHER)["invalid"] is True
    notices = len(context.sent)
    monkeypatch.setattr(http, "post", original)
    result = asyncio.run(plugin._check_credentials(force=True))
    assert result["valid"] == 2
    assert len(context.sent) == notices
    assert plugin.credentials.usable(OWNER) and plugin.credentials.usable(GAME_OTHER)


@pytest.mark.parametrize("group_id", ["123456", ""])
@pytest.mark.parametrize("admin", [False, True])
def test_check_command_only_allows_superadmins(tmp_path, monkeypatch, group_id, admin):
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    save(plugin)
    # 群管理员身份不能代替 AstrBot 超级管理员身份。
    event = FakeEvent(
        sender=OWNER, group_id=group_id, admin=admin, text="超核凭证 检测",
        group=SimpleNamespace(group_owner=OWNER, group_admins=[OWNER]),
    )
    binding = importlib.import_module(module.__package__ + ".core.binding")
    if not group_id:
        assert binding.BoundGroupFilter(False).filter(event, {}) is admin
    results = asyncio.run(collect(plugin.cmd_check_credentials(event)))
    if admin:
        assert "有效 1 份" in results[-1].payload[1]
        assert event.stopped
        assert http.calls == [(522109, OWNER)]
    else:
        assert not http.calls
        assert not event.stopped
        assert not results if not group_id else "需要 Bot 超级管理员" in results[0].payload[1]


def test_superadmin_check_is_silent_in_unbound_groups(tmp_path, monkeypatch):
    _, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    save(plugin)
    event = FakeEvent(group_id="654321", sender=OWNER, admin=True)
    assert asyncio.run(collect(plugin.cmd_check_credentials(event))) == []
    assert not http.calls


def test_panel_check_auth_route_and_configuration_errors(tmp_path, monkeypatch):
    module, plugin, context, http, _ = setup(tmp_path, monkeypatch)
    save(plugin)
    route = next(value for key, value in context.routes.items() if key.endswith("/credentials/check"))
    assert route == (plugin.panel_check_credentials, ["POST"])
    module.request.username = None
    assert asyncio.run(plugin.panel_check_credentials())[2] == 401
    assert not http.calls
    module.request.username = "admin"
    response = asyncio.run(plugin.panel_check_credentials())
    assert response[0] == "json" and response[1]["valid"] == 1
    http.calls.clear()
    plugin.store.clear_activity_url()
    response = asyncio.run(plugin.panel_check_credentials())
    assert response[2] == 409
    assert "活动链接" in response[1]
    assert not http.calls
    assert plugin.credentials.usable(OWNER)


def test_empty_check_reports_zero(tmp_path, monkeypatch):
    _, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    result = asyncio.run(plugin._check_credentials(force=True))
    assert all(result[key] == 0 for key in ("total", "valid", "invalid", "failed"))
    assert not http.calls


def test_overlapping_manual_and_scheduled_checks_do_not_duplicate_requests(tmp_path, monkeypatch):
    module, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    save(plugin)
    original = plugin.activity.check_credential

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed(owner, *, force=False):
            entered.set()
            await release.wait()
            return await original(owner, force=force)

        monkeypatch.setattr(plugin.activity, "check_credential", delayed)
        task = asyncio.create_task(plugin._check_credentials(force=True))
        await asyncio.wait_for(entered.wait(), 2)
        response = await plugin.panel_check_credentials()
        assert response == ("error", "凭证检测正在进行，请稍后再试。", 409)
        await plugin._run_credential_check()
        release.set()
        assert (await task)["valid"] == 1
        assert http.calls == [(522109, OWNER)]
        assert not plugin._credential_check_lock.locked()

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["delete", "relogin"])
def test_force_check_does_not_restore_removed_or_replaced_credentials(tmp_path, monkeypatch, change):
    _, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    save(plugin)
    plugin.credentials.mark_invalid(OWNER)
    original = http.post

    def response(url, **kwargs):
        result = original(url, **kwargs)
        if change == "delete":
            plugin.credentials.delete_exact(OWNER)
        else:
            save(plugin)
            plugin.credentials.mark_invalid(OWNER)
        return result

    monkeypatch.setattr(http, "post", response)
    result = asyncio.run(plugin._check_credentials(force=True))
    assert result["failed"] == 1 and result["valid"] == 0
    if change == "delete":
        assert plugin.credentials.get(OWNER) is None
    else:
        assert plugin.credentials.get(OWNER)["invalid"] is True


def test_scheduled_check_still_skips_unusable_credentials(tmp_path, monkeypatch):
    _, plugin, _, http, _ = setup(tmp_path, monkeypatch)
    save(plugin)
    plugin.credentials.mark_invalid(OWNER)
    asyncio.run(plugin._run_credential_check())
    assert not http.calls
