import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from core.store import MAX_TEAM_MEMBERS, SettingsError, Store, TeamError

TZ = ZoneInfo("Asia/Shanghai")


class Clock:
    def __init__(self, text: str) -> None:
        self.value = datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)

    def __call__(self) -> datetime:
        return self.value


def make_store(tmp_path: Path, text: str = "2026-11-02 10:00") -> tuple[Store, Clock]:
    clock = Clock(text)
    return Store(tmp_path, clock=clock), clock


def create(store: Store) -> dict:
    return store.create_team(
        umo="aiocqhttp:GroupMessage:1",
        platform_id="aiocqhttp",
        group_id="1",
        registrant="1001",
        name="测试小队",
        link="https://act.supercore.qq.com/x/index.html?team_inv_code=abc",
    )


def test_create_team_and_join_limit(tmp_path):
    store, _ = make_store(tmp_path)
    team = create(store)
    for qq in ["1002", "1003", "1004", "1005"]:
        store.join_team(team["team_id"], qq)
    with pytest.raises(TeamError):
        store.join_team(team["team_id"], "1006")
    assert len(store.get_team(team["team_id"])["members"]) == MAX_TEAM_MEMBERS


def test_same_qq_cannot_join_two_teams(tmp_path):
    store, _ = make_store(tmp_path)
    first = create(store)
    store.join_team(first["team_id"], "1002")
    assert store.team_of_member("aiocqhttp:GroupMessage:1", "1002")["team_id"] == first["team_id"]

    with pytest.raises(TeamError):
        store.create_team(
            umo="aiocqhttp:GroupMessage:1",
            platform_id="aiocqhttp",
            group_id="1",
            registrant="1002",
            name="另一个",
            link="https://act.supercore.qq.com/x/index.html?team_inv_code=def",
        )


def test_leave_marks_opt_out_and_clears_today(tmp_path):
    store, _ = make_store(tmp_path)
    team = create(store)
    store.join_team(team["team_id"], "1002")
    store.mark_done(team["team_id"], "1002")
    store.leave_team(team["team_id"], "1002")

    saved = store.get_team(team["team_id"])
    assert "1002" not in saved["members"]
    assert "1002" in saved["opted_out"]
    assert "1002" not in store.day_record(team["team_id"])["done"]

    store.join_team(team["team_id"], "1002")
    assert "1002" not in store.get_team(team["team_id"])["opted_out"]


def test_last_member_cannot_leave(tmp_path):
    store, _ = make_store(tmp_path)
    team = create(store)
    with pytest.raises(TeamError):
        store.leave_team(team["team_id"], "1001")


def test_manual_points_and_calibration(tmp_path):
    store, _ = make_store(tmp_path)
    team = create(store)
    store.join_team(team["team_id"], "1002")
    store.mark_done(team["team_id"], "1001")
    store.mark_done(team["team_id"], "1002")
    assert store.manual_points(store.get_team(team["team_id"])) == 2

    store.calibrate(team["team_id"], 40)
    assert store.manual_points(store.get_team(team["team_id"])) == 42


def test_unmark_only_removes_manual_marks(tmp_path):
    store, _ = make_store(tmp_path)
    team = create(store)
    store.mark_done(team["team_id"], "1001", "auto")
    assert store.unmark_done(team["team_id"], "1001") is False
    store.mark_done(team["team_id"], "1001", "manual")
    assert store.unmark_done(team["team_id"], "1001") is True
    assert store.day_record(team["team_id"])["done"] == {}


def test_month_rollover_clears_teams_but_keeps_groups(tmp_path):
    store, clock = make_store(tmp_path)
    store.set_group("aiocqhttp:GroupMessage:1", "aiocqhttp", "1", True)
    create(store)

    clock.value = datetime(2026, 12, 1, 10, 0, tzinfo=TZ)
    store.snapshot()
    assert store.teams("aiocqhttp:GroupMessage:1") == []
    assert store.is_group_enabled("aiocqhttp:GroupMessage:1") is True


def test_state_file_is_written_atomically(tmp_path):
    store, _ = make_store(tmp_path)
    create(store)
    data = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["month"] == "2026-11"
    assert not list(tmp_path.glob(".tmp-*"))


def test_settings_validation(tmp_path):
    store, _ = make_store(tmp_path)
    with pytest.raises(SettingsError):
        store.update_settings({"reminder_times": ["10:00", "99:99"]})
    with pytest.raises(SettingsError):
        store.update_settings({"activity_start": "2026-11-30 00:00", "activity_end": "2026-11-01 00:00"})
    with pytest.raises(SettingsError):
        store.update_settings({"act_id": 0})

    saved = store.update_settings(
        {"reminder_times": ["09:30", "21:15"], "activity_url": "https://example.com/a"}
    )
    assert saved["reminder_times"] == ["09:30", "21:15"]
    assert store.settings_snapshot()["activity_url"] == "https://example.com/a"


def test_delete_team_removes_day_records(tmp_path):
    store, _ = make_store(tmp_path)
    team = create(store)
    store.mark_done(team["team_id"], "1001")
    assert store.delete_team(team["team_id"]) is True
    assert store.get_team(team["team_id"]) is None
    assert store.day_record(team["team_id"])["done"] == {}


def test_one_qq_cannot_join_teams_in_different_groups(tmp_path):
    store, _ = make_store(tmp_path)
    first = create(store)
    with pytest.raises(TeamError):
        store.create_team(
            umo="aiocqhttp:GroupMessage:2",
            platform_id="aiocqhttp",
            group_id="2",
            registrant="1001",
            name="另一个群的小队",
            link="https://act.supercore.qq.com/x/index.html?team_inv_code=xyz",
        )
    other = store.create_team(
        umo="aiocqhttp:GroupMessage:2",
        platform_id="aiocqhttp",
        group_id="2",
        registrant="2001",
        name="另一个群的小队",
        link="https://act.supercore.qq.com/x/index.html?team_inv_code=xyz",
    )
    with pytest.raises(TeamError):
        store.join_team(other["team_id"], "1001")
    assert store.team_with_member("1001")["team_id"] == first["team_id"]


def test_manual_points_include_previous_days(tmp_path):
    store, _ = make_store(tmp_path)
    team = create(store)
    store.update_team(team["team_id"], calibrate={"points": 0, "date": "2026-11-01"})
    store.state["days"]["2026-11-01"] = {
        team["team_id"]: {"done": {"1001": {"source": "manual"}}, "all_done_sent": False, "tiers_notified": []}
    }
    assert store.manual_points(store.get_team(team["team_id"])) == 1
