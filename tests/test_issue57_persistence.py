"""#57: persisted settings and claims survive failed reads and writes."""

import builtins
import json
from pathlib import Path
from datetime import datetime

import pytest

from conftest import apply_test_activity
from core import store as store_module
from core.store import SettingsError, Store, TeamError
from test_store import Clock, TZ, create


@pytest.fixture
def prepared(tmp_path):
    clock = Clock("2026-11-08 10:00")
    store = Store(tmp_path, clock=clock)
    apply_test_activity(store)
    store.bind_group("aiocqhttp", "1")
    team = create(store)
    store.join_team(team["team_id"], "1002")
    store.mark_done(team["team_id"], "1002")
    store.update_user_settings("aiocqhttp", "1001", workday_dnd=True)
    store.finish_owner_claim("1001", "09:50", "claimed")
    store.finish_supercore_reward("1001", "daily_task", "claimed")
    return store, clock, team["team_id"]


def persisted_files(store):
    return {
        path: path.read_bytes()
        for path in (store.settings_path, store.state_path, store.users_path)
    }


@pytest.mark.parametrize("filename", ["settings.json", "state.json", "users.json"])
@pytest.mark.parametrize("content", ["{broken", "[]"])
def test_existing_invalid_json_is_not_replaced(prepared, filename, content):
    store, clock, _ = prepared
    target = store.data_dir / filename
    target.write_text(content, encoding="utf-8")
    before = persisted_files(store)

    with pytest.raises(SettingsError, match=filename):
        Store(store.data_dir, clock=clock)

    assert persisted_files(store) == before


@pytest.mark.parametrize("filename", ["settings.json", "state.json", "users.json"])
def test_unreadable_existing_file_does_not_initialize_empty_state(
    prepared, monkeypatch, filename
):
    store, clock, _ = prepared
    before = persisted_files(store)
    target = store.data_dir / filename
    original_open = builtins.open

    def fail_read(path, *args, **kwargs):
        if Path(path) == target:
            raise PermissionError("synthetic read failure")
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(store_module, "open", fail_read, raising=False)
        with pytest.raises(SettingsError, match=filename):
            Store(store.data_dir, clock=clock)

    assert persisted_files(store) == before


def test_missing_files_still_initialize_unconfigured_store(tmp_path):
    store = Store(tmp_path, clock=Clock("2026-11-08 10:00"))
    assert store.settings_snapshot()["activity_url"] == ""
    assert store.settings_snapshot()["bindings"] == []
    assert store.teams() == []
    assert store.owner_claims_today() == {}


WRITE_CASES = [
    ("settings", lambda store, team: store.update_settings({"private_login_enabled": False})),
    ("bind", lambda store, team: store.bind_group("aiocqhttp", "2")),
    ("unbind", lambda store, team: store.unbind_group("aiocqhttp", "1")),
    ("notifications", lambda store, team: store.set_notify_muted("aiocqhttp", "1", "checkin", True)),
    ("clear_activity", lambda store, team: store.clear_activity_url()),
    ("set_url", lambda store, team: store.set_activity_url("https://example.com/activity/index.html")),
    ("create", lambda store, team: store.create_team(
        umo="aiocqhttp:GroupMessage:2", platform_id="aiocqhttp", group_id="2",
        registrant="3001", name="另一个小队",
    )),
    ("join", lambda store, team: store.join_team(team, "1003")),
    ("leave", lambda store, team: store.leave_team(team, "1002")),
    ("update_team", lambda store, team: store.update_team(team, name="新名字")),
    ("delete_team", lambda store, team: store.delete_team(team)),
    ("mark", lambda store, team: store.mark_done(team, "1001")),
    ("unmark", lambda store, team: store.unmark_done(team, "1002")),
    ("owner_begin", lambda store, team: store.begin_owner_claim("1002", "10:00")),
    ("owner_finish", lambda store, team: store.finish_owner_claim("1001", "09:50", "failed")),
    ("supercore_begin", lambda store, team: store.begin_supercore_reward("1002", "daily_login_reward")),
    ("supercore_finish", lambda store, team: store.finish_supercore_reward("1001", "daily_task", "failed")),
    ("flow", lambda store, team: store.record_flow_ineligible("1001", 521973, "2026-11-08")),
    ("notice", lambda store, team: store.mark_notice_sent("1001", "failed")),
    ("probe", lambda store, team: store.mark_probe_attempted("1001")),
    ("team_check", lambda store, team: store.mark_team_check_attempted("1001")),
    ("channel_rejection", lambda store, team: store.record_channel_appid_rejected("1001")),
    ("user_settings", lambda store, team: store.update_user_settings("aiocqhttp", "1001", workday_dnd=False)),
]


@pytest.mark.parametrize("name,operation", WRITE_CASES, ids=[case[0] for case in WRITE_CASES])
def test_failed_write_keeps_live_and_reopened_state_equal(
    prepared, monkeypatch, name, operation
):
    store, clock, team = prepared
    before_state = store.snapshot()
    before_settings = store.settings_snapshot()
    before_users = store.all_user_settings()
    before_files = persisted_files(store)

    def fail_write(*args):
        raise OSError("synthetic disk full")

    with monkeypatch.context() as patch:
        patch.setattr(store_module, "_write_json", fail_write)
        with pytest.raises(OSError, match="synthetic disk full"):
            operation(store, team)
        assert store.snapshot() == before_state
        assert store.settings_snapshot() == before_settings
        assert store.all_user_settings() == before_users

    assert persisted_files(store) == before_files
    reopened = Store(store.data_dir, clock=clock)
    assert reopened.snapshot() == before_state
    assert reopened.settings_snapshot() == before_settings
    assert reopened.all_user_settings() == before_users


@pytest.mark.parametrize("kind", ["ordinary", "supercore"])
def test_failed_reservation_can_be_retried_without_duplicate_execution(
    prepared, monkeypatch, kind
):
    store, _, _ = prepared

    def reserve():
        if kind == "ordinary":
            return store.begin_owner_claim("1002", "10:00")
        return store.begin_supercore_reward("1002", "daily_login_reward")

    def fail_write(*args):
        raise OSError("synthetic disk full")

    with monkeypatch.context() as patch:
        patch.setattr(store_module, "_write_json", fail_write)
        with pytest.raises(OSError):
            reserve()

    assert reserve() is True
    assert reserve() is False


def test_failed_month_rollover_preserves_old_month_until_retry(prepared, monkeypatch):
    store, clock, _ = prepared
    before_state = store.snapshot()
    before_files = persisted_files(store)
    clock.value = datetime(2026, 12, 1, 0, 0, tzinfo=TZ)

    def fail_write(*args):
        raise OSError("synthetic disk full")

    with monkeypatch.context() as patch:
        patch.setattr(store_module, "_write_json", fail_write)
        with pytest.raises(OSError):
            store.teams()
        assert store.state == before_state

    assert persisted_files(store) == before_files
    assert store.teams() == []
    assert store.snapshot()["month"] == "2026-12"
    assert json.loads(store.state_path.read_text(encoding="utf-8"))["teams"] == {}
    assert store.user_settings("aiocqhttp", "1001")["workday_dnd"] is True


def test_validation_failure_does_not_publish_earlier_field_changes(prepared):
    store, _, team = prepared
    before = store.get_team(team)
    before_files = persisted_files(store)

    with pytest.raises(TeamError, match="不允许修改 members"):
        store.update_team(team, name="不应生效", members=["1003"])

    assert store.get_team(team) == before
    assert persisted_files(store) == before_files


def test_failed_multi_team_invalidation_cleanup_rolls_back_all_changes(prepared, monkeypatch):
    store, clock, first = prepared
    second = store.create_team(
        umo="aiocqhttp:GroupMessage:2", platform_id="aiocqhttp", group_id="2",
        registrant="3001", name="另一个小队",
    )["team_id"]
    for team in (first, second):
        store.mark_credential_invalid(team, "1001")
    store.mark_notice_sent("1001", "invalid_credential")
    before_state = store.snapshot()
    before_files = persisted_files(store)

    def fail_write(*args):
        raise OSError("synthetic disk full")

    with monkeypatch.context() as patch:
        patch.setattr(store_module, "_write_json", fail_write)
        with pytest.raises(OSError):
            store.clear_invalid_owner("1001")
        assert store.snapshot() == before_state

    assert persisted_files(store) == before_files
    assert Store(store.data_dir, clock=clock).snapshot() == before_state
