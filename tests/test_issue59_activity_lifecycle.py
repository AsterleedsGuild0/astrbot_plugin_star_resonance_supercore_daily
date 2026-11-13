"""#59: activity lifetime comes from persisted dates, not the current month."""

import asyncio
import json
from datetime import datetime

import pytest

from conftest import TEST_ACTIVITY_URL, TEST_ACT_ID, TEST_FLOW_MAP, apply_test_activity
from core import activity_parser, timeutil
from core.credentials import ActivityNotConfigured, CredentialStore, activity_scope
from core.store import Store
from test_plugin_smoke import load_plugin, make_team, panel_call
from test_store import Clock, TZ


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=TZ)


def metadata(start="2026-11-10 08:00", end="2026-11-20 17:30"):
    return {
        "activity_url": TEST_ACTIVITY_URL,
        "act_id": TEST_ACT_ID,
        "activity_flow_map": dict(TEST_FLOW_MAP),
        "activity_start": start,
        "activity_end": end,
    }


@pytest.fixture
def plugin_env(tmp_path, monkeypatch):
    module, plugin, context = load_plugin(tmp_path)
    clock = Clock("2026-11-13 10:00")
    monkeypatch.setattr(module.timeutil, "now", clock)
    plugin.store._clock = clock
    plugin.activity.clock = clock
    return module, plugin, context, clock


@pytest.mark.parametrize("when", ["2026-11-10 07:59:59", "2026-11-20 17:31:00", "2026-12-01 10:00"])
def test_scope_rejects_future_or_expired_metadata_even_without_store_cleanup(when):
    with pytest.raises(ActivityNotConfigured, match="尚未开始|过期"):
        activity_scope(metadata(), now=at(when))


@pytest.mark.parametrize("field", ["activity_start", "activity_end"])
def test_legacy_metadata_without_dates_cannot_authorize_requests(field):
    settings = metadata()
    settings[field] = ""
    with pytest.raises(ActivityNotConfigured, match="起止时间"):
        activity_scope(settings, now=at("2026-11-13 10:00"))


def test_end_minute_is_included_but_next_minute_is_expired():
    scope = activity_scope(metadata(), now=at("2026-11-20 17:30:59"))
    assert scope["act_id"] == TEST_ACT_ID
    assert timeutil.is_active(at("2026-11-20 17:31:00"), "", "2026-11-20 17:30") is False


def test_reopening_expired_non_monthly_activity_clears_scope_and_keeps_authorization_data(tmp_path):
    clock = Clock("2026-11-13 10:00")
    store = Store(tmp_path, clock=clock)
    apply_test_activity(store)
    store.update_settings({"activity_start": "2026-11-10 08:00", "activity_end": "2026-11-14 23:59"})
    store.bind_group("aiocqhttp", "1")
    store.update_user_settings("aiocqhttp", "100001", workday_dnd=True)
    credentials = CredentialStore(tmp_path)
    credentials.save(
        "100001",
        {"T-OPENID": "issue59SyntheticOpenid", "T-APPID": "101813972",
         "T-ACCESS-TOKEN": "issue59SyntheticToken", "T-ACCOUNT-TYPE": "qc"},
        verified=True, consent_at=clock().isoformat(),
    )
    encrypted_before = credentials.data_path.read_bytes()
    clock.value = at("2026-11-15 00:00")

    reopened = Store(tmp_path, clock=clock)
    saved = reopened.settings_snapshot()
    assert saved["activity_url"] == saved["activity_start"] == saved["activity_end"] == ""
    assert saved["act_id"] == saved["flow_team_info"] == saved["flow_team_points"] == saved["flow_quota"] == 0
    assert saved["activity_flow_map"] == {}
    assert reopened.is_bound("aiocqhttp", "1")
    assert reopened.user_settings("aiocqhttp", "100001")["workday_dnd"] is True
    assert CredentialStore(tmp_path).usable("100001") is not None
    assert credentials.data_path.read_bytes() == encrypted_before
    assert json.loads(reopened.settings_path.read_text(encoding="utf-8"))["activity_url"] == ""


def test_missed_month_end_cleanup_is_compensated_on_restart(tmp_path):
    clock = Clock("2026-11-30 23:50")
    store = Store(tmp_path, clock=clock)
    apply_test_activity(store)
    store.bind_group("aiocqhttp", "1")
    store.create_team(umo="aiocqhttp:GroupMessage:1", platform_id="aiocqhttp", group_id="1", registrant="1001", name="旧小队")
    clock.value = at("2026-12-01 09:00")

    reopened = Store(tmp_path, clock=clock)
    assert reopened.teams() == []
    assert reopened.settings_snapshot()["activity_flow_map"] == {}
    assert reopened.settings_snapshot()["activity_url"] == ""
    assert reopened.is_bound("aiocqhttp", "1")


def test_dashboard_reports_real_activity_period_and_becomes_inactive_after_expiry(plugin_env):
    module, plugin, _, clock = plugin_env
    make_team(plugin)
    plugin.store.update_settings(metadata())
    kind, overview = panel_call(module, plugin, "panel_overview")
    assert kind == "json"
    assert overview["activity"]["start"] == "2026-11-10 08:00"
    assert overview["activity"]["end"] == "2026-11-20 17:30"
    assert overview["activity"]["active"] is True

    clock.value = at("2026-11-20 17:31")
    _, expired = panel_call(module, plugin, "panel_overview")
    assert expired["activity"]["active"] is False
    assert expired["settings"]["act_id"] == 0
    with pytest.raises(module.ActivityNotConfigured):
        plugin._activity_scope()
    with pytest.raises(module.ActivityError) as error:
        plugin.activity.scope()
    assert error.value.code == "not_configured"


def test_delayed_month_end_callback_executes_after_target_minute(plugin_env):
    module, plugin, _, clock = plugin_env
    team = make_team(plugin)
    plugin.store.update_settings({"fallback_claim_time": "", "month_end_reset_time": "20:30"})
    clock.value = at("2026-11-30 20:29")
    asyncio.run(plugin._run_month_end_reset())
    assert plugin.store.get_team(team["team_id"]) is not None

    clock.value = at("2026-11-30 20:31")
    asyncio.run(plugin._run_month_end_reset())
    assert plugin.store.get_team(team["team_id"]) is None
    assert plugin.store.settings_snapshot()["activity_url"] == ""
    assert plugin.store.is_bound("aiocqhttp", "123456")


def test_initialize_compensates_missed_same_month_reset_before_starting_jobs(plugin_env):
    _, plugin, _, clock = plugin_env
    make_team(plugin)
    plugin.store.update_settings({"fallback_claim_time": "", "month_end_reset_time": "20:30"})
    clock.value = at("2026-11-30 20:31")

    async def scenario():
        try:
            await plugin.initialize()
            assert plugin.store.teams() == []
            assert plugin.store.settings_snapshot()["activity_url"] == ""
        finally:
            await plugin.terminate()

    asyncio.run(scenario())


def test_month_end_cleanup_does_not_erase_already_configured_future_activity(plugin_env):
    _, plugin, _, clock = plugin_env
    team = make_team(plugin)
    plugin.store.update_settings({
        **metadata("2026-12-01 00:00", "2026-12-31 23:59"),
        "act_id": 32000, "fallback_claim_time": "", "month_end_reset_time": "20:30",
    })
    clock.value = at("2026-11-30 20:31")
    asyncio.run(plugin._run_month_end_reset())
    assert plugin.store.settings_snapshot()["act_id"] == 32000
    assert plugin.store.get_team(team["team_id"]) is not None
    assert plugin._activity_active(clock(), plugin._activity_settings()) is False

    clock.value = at("2026-12-01 00:00")
    assert plugin._activity_scope()["act_id"] == 32000


def parsed_period(start, end):
    return {
        "act_id": 32000, "activity_start": start, "activity_end": end,
        "flows": dict(TEST_FLOW_MAP), "route": "/amp2.WPESrv/WPEIndex",
        "route_verified": True, "skipped_flows": [],
    }


@pytest.mark.parametrize("start,end", [
    ("", "2026-11-30 23:59"),
    ("2026-11-01 00:00", ""),
    ("2026-10-01 00:00", "2026-10-31 23:59"),
])
def test_applying_missing_or_expired_dates_does_not_replace_valid_scope(plugin_env, monkeypatch, start, end):
    module, plugin, _, _ = plugin_env
    before = plugin.store.settings_snapshot()

    async def parse(_):
        return parsed_period(start, end)

    monkeypatch.setattr(module, "parse_activity_page", parse)
    parsed, error = asyncio.run(plugin._parse_and_apply_activity_url("https://act.supercore.qq.com/next/index.html"))
    assert parsed == {}
    assert "时间" in error or "过期" in error
    assert plugin.store.settings_snapshot() == before


def test_applying_future_activity_preserves_its_dates_without_activating_it_early(plugin_env, monkeypatch):
    module, plugin, _, clock = plugin_env

    async def parse(_):
        return parsed_period("2026-12-01 00:00", "2026-12-31 23:59")

    monkeypatch.setattr(module, "parse_activity_page", parse)
    _, error = asyncio.run(plugin._parse_and_apply_activity_url("https://act.supercore.qq.com/next/index.html"))
    assert error == ""
    assert plugin.store.settings_snapshot()["activity_start"] == "2026-12-01 00:00"
    assert plugin._activity_active(clock(), plugin._activity_settings()) is False
    clock.value = at("2026-12-01 00:00")
    assert plugin._activity_scope()["act_id"] == 32000


@pytest.mark.parametrize("include_period", [False, True])
def test_parser_requires_a_real_period_before_returning_activity_metadata(monkeypatch, include_period):
    page = {"componentConfig": []}
    if include_period:
        page["componentConfig"].append({
            "component": "c-text",
            "configurationData": {"textContent": "活动时间：2026年11月10日 08:00:00 至 2026年11月20日 17:30:59"},
        })
    config = {"activity_id": TEST_ACT_ID, "config": {"configs": {"page": page}}}
    monkeypatch.setattr(activity_parser, "extract_activity_config", lambda _: config)
    monkeypatch.setattr(activity_parser, "parse_flows", lambda _: dict(TEST_FLOW_MAP))
    monkeypatch.setattr(activity_parser, "parse_tier_amounts", lambda _: list(activity_parser.TIER_AMOUNTS))
    if not include_period:
        with pytest.raises(activity_parser.ActivityParseError, match="起止时间"):
            activity_parser.build_result(TEST_ACTIVITY_URL, "", "")
    else:
        parsed = activity_parser.build_result(TEST_ACTIVITY_URL, "", "")
        assert parsed["activity_start"] == "2026-11-10 08:00"
        assert parsed["activity_end"] == "2026-11-20 17:30"
