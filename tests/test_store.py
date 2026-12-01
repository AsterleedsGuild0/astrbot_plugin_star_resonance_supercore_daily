import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from conftest import apply_test_activity
from core.store import MAX_BINDINGS, MAX_TEAM_MEMBERS, SettingsError, Store, TeamError

TZ = ZoneInfo("Asia/Shanghai")


class Clock:
    def __init__(self, text: str) -> None:
        self.value = datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)

    def __call__(self) -> datetime:
        return self.value


def make_store(tmp_path: Path, text: str = "2026-11-02 10:00") -> tuple[Store, Clock]:
    clock = Clock(text)
    store = Store(tmp_path, clock=clock)
    # 生产默认是「未配置」：这里显式写入一期编号，用例才有多数请求逻辑可测。
    apply_test_activity(store)
    return store, clock


def create(store: Store) -> dict:
    return store.create_team(
        umo="aiocqhttp:GroupMessage:1",
        platform_id="aiocqhttp",
        group_id="1",
        registrant="1001",
        name="测试小队",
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
    store, clock = make_store(tmp_path)
    team = create(store)
    store.join_team(team["team_id"], "1002")
    store.mark_done(team["team_id"], "1001")
    store.mark_done(team["team_id"], "1002")
    assert store.manual_points(store.get_team(team["team_id"])) == 2

    # 同步值已经包含此前的签到，只累加同步之后的标记。
    clock.value = datetime(2026, 11, 2, 11, 0, tzinfo=TZ)
    store.calibrate(team["team_id"], 40)
    assert store.manual_points(store.get_team(team["team_id"])) == 40
    clock.value = datetime(2026, 11, 2, 12, 0, tzinfo=TZ)
    store.unmark_done(team["team_id"], "1002")
    store.mark_done(team["team_id"], "1002")
    assert store.manual_points(store.get_team(team["team_id"])) == 41
    clock.value = datetime(2026, 11, 3, 9, 0, tzinfo=TZ)
    store.mark_done(team["team_id"], "1001")
    assert store.manual_points(store.get_team(team["team_id"])) == 42


def test_legacy_date_calibration_is_migrated(tmp_path):
    store, clock = make_store(tmp_path)
    team = create(store)
    store.mark_done(team["team_id"], "1001")
    state = json.loads(store.state_path.read_text(encoding="utf-8"))
    state["teams"][team["team_id"]]["calibrate"] = {"points": 3, "date": "2026-11-02"}
    store.state_path.write_text(json.dumps(state), encoding="utf-8")
    restored = Store(tmp_path, clock=clock)
    saved = restored.get_team(team["team_id"])
    assert saved["calibrate"] == {"points": 3, "at": "2026-11-02T00:00:00+08:00"}
    assert restored.manual_points(saved) == 4


def test_unmark_only_removes_manual_marks(tmp_path):
    store, _ = make_store(tmp_path)
    team = create(store)
    store.mark_done(team["team_id"], "1001", "auto")
    assert store.unmark_done(team["team_id"], "1001") is False
    store.mark_done(team["team_id"], "1001", "manual")
    assert store.unmark_done(team["team_id"], "1001") is True
    assert store.day_record(team["team_id"])["done"] == {}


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
    # 0 表示未配置（新装或清空地址后的状态），是合法值；负数仍然非法。
    assert store.update_settings({"act_id": 0})["act_id"] == 0
    with pytest.raises(SettingsError):
        store.update_settings({"act_id": -1})

    before = store.settings_snapshot()
    # derive 模式下 claim_times 是派生值，默认为空；custom 模式才由用户填写。
    assert before["claim_time_source"] == "derive"
    assert before["claim_times"] == []
    for bad_time in ("00:00", "00:10"):
        with pytest.raises(SettingsError):
            store.update_settings({"reminder_times": [bad_time]})
    with pytest.raises(SettingsError):
        store.update_settings({"reminder_times": ["10:00", "10:00"]})
    assert store.settings_snapshot() == before
    assert store.update_settings({"reminder_times": []})["reminder_times"] == []
    saved = store.update_settings(
        {"reminder_times": ["00:11", "09:30", "21:15"], "claim_times": ["09:35"],
         "activity_url": "https://example.com/a"}
    )
    assert saved["reminder_times"] == ["00:11", "09:30", "21:15"]
    # derive 模式不认自定义领取时刻，仍按提醒时刻推算。
    assert saved["claim_time_source"] == "derive"
    assert store.settings_snapshot()["activity_url"] == "https://example.com/a"

    store.settings_path.write_text(
        json.dumps({
            "reminder_times": ["00:00", "00:10", "bad", "10:00", "10:00"],
            "claim_times": ["10:05"],
        }),
        encoding="utf-8",
    )
    reloaded, _ = make_store(tmp_path)
    assert reloaded.settings_snapshot()["reminder_times"] == ["10:00"]
    # derive 模式下旧版残留的 claim_times 仍被丢弃，不会污染推算结果。
    assert reloaded.settings_snapshot()["claim_times"] == []


def test_custom_claim_times_are_independent_and_survive_reload(tmp_path):
    store, _ = make_store(tmp_path)
    saved = store.update_settings(
        {"claim_time_source": "custom", "claim_times": ["20:50", "09:50"]}
    )
    assert saved["claim_time_source"] == "custom"
    assert saved["claim_times"] == ["09:50", "20:50"]
    reloaded, _ = make_store(tmp_path)
    assert reloaded.settings_snapshot()["claim_time_source"] == "custom"
    assert reloaded.settings_snapshot()["claim_times"] == ["09:50", "20:50"]

    for bad in (["00:10"], ["00:00"], ["25:00"], ["12:60"]):
        with pytest.raises(SettingsError):
            store.update_settings({"claim_time_source": "custom", "claim_times": bad})
    # 与提醒时刻同规则：重复项被拒绝，而不是悄悄去重。
    with pytest.raises(SettingsError):
        store.update_settings({"claim_times": ["09:50", "09:50"]})
    with pytest.raises(SettingsError):
        store.update_settings({"claim_time_source": "other"})
    # 留空表示关闭自动领取，是合法值。
    assert store.update_settings({"claim_times": []})["claim_times"] == []


def test_legacy_v0101_and_v0110_settings_and_state_upgrade_cleanly(tmp_path):
    """模拟从 v0.10.1 以及带 mode/silent_notify 的 v0.11.0 升级，不报错且丢弃旧键。"""
    # 1) v0.10.1 设置与状态（无 claim_time_source、auto_team_rewards、claims、notices）
    v0101_dir = tmp_path / "v0101"
    v0101_dir.mkdir()
    (v0101_dir / "settings.json").write_text(
        json.dumps(
            {
                "bindings": [{"platform_id": "bot-main", "group_id": "990100001"}],
                "reminder_times": ["10:00", "12:00", "21:00"],
                "claim_before_minutes": 10,
                "monthly_summary_time": "12:00",
                "month_end_reset_time": "23:59",
                "activity_link_check_times": ["12:00", "18:00"],
                "activity_url": "https://act.supercore.qq.com/supercore/act/a/index.html",
                "act_id": 31015,
                "activity_flow_map": {"quota": 521971, "team_info": 522109},
                "card_theme": "light",
                "web_theme": "auto",
                "private_login_enabled": True,
                "group_login_enabled": True,
            }
        ),
        encoding="utf-8",
    )
    (v0101_dir / "state.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "month": "2026-11",
                "teams": {},
                "days": {},
            }
        ),
        encoding="utf-8",
    )
    upgraded_101, _ = make_store(v0101_dir)
    snap_101 = upgraded_101.settings_snapshot()
    assert snap_101["bindings"] == [{"platform_id": "bot-main", "group_id": "990100001"}]
    assert snap_101["claim_time_source"] == "derive"
    assert snap_101["auto_team_rewards"] is True
    assert "monthly_summary_time" not in snap_101
    assert "monthly_summary_time" not in json.loads(
        upgraded_101.settings_path.read_text(encoding="utf-8")
    )
    assert upgraded_101.snapshot()["claims"] == {}
    assert upgraded_101.snapshot()["notices"] == {}

    # 2) v0.11.0 设置（bindings 含 mode: silent 与 silent_notify）
    v0110_dir = tmp_path / "v0110"
    v0110_dir.mkdir()
    (v0110_dir / "settings.json").write_text(
        json.dumps(
            {
                "bindings": [
                    {
                        "platform_id": "aiocqhttp",
                        "group_id": "1",
                        "mode": "silent",
                        "silent_notify": {
                            "enabled": True,
                            "kinds": ["failed", "not_logged_in"],
                        },
                    },
                    {
                        "platform_id": "aiocqhttp",
                        "group_id": "2",
                        "mode": "reminder",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    upgraded_110, _ = make_store(v0110_dir)
    assert upgraded_110.settings_snapshot()["bindings"] == [
        {"platform_id": "aiocqhttp", "group_id": "1"},
        {"platform_id": "aiocqhttp", "group_id": "2"},
    ]
    persisted_110 = json.loads((v0110_dir / "settings.json").read_text(encoding="utf-8"))
    assert persisted_110["bindings"] == [
        {"platform_id": "aiocqhttp", "group_id": "1"},
        {"platform_id": "aiocqhttp", "group_id": "2"},
    ]


def test_personal_user_settings_persist_per_platform_and_qq_across_month_rollover(
    tmp_path,
):
    """个人设置按平台 + QQ 存放在 users.json，跨月清空小队数据时保留。"""
    store, clock = make_store(tmp_path, "2026-11-30 23:50")
    assert store.failure_notify_enabled("bot-a", "1001") is True
    assert store.paid_checkin_enabled("bot-a", "1001") is False
    assert store.user_settings("bot-a", "1001") == {
        "failure_notify": True,
        "notify_kinds": {"checkin_success": False, **{kind: True for kind in ("rewards", "auto_claimed", "failure", "supercore_failure", "invalid_credential")}},
        "paid_checkin": False,
        "reminder_windows": [],
        "workday_dnd": False,
        "notify_groups": None,
        "notify_card": False,
    }

    saved = store.set_failure_notify("bot-a", "1001", True)
    assert saved == {
        "failure_notify": True,
        "notify_kinds": {"checkin_success": False, **{kind: True for kind in ("rewards", "auto_claimed", "failure", "supercore_failure", "invalid_credential")}},
        "paid_checkin": False,
        "reminder_windows": [],
        "workday_dnd": False,
        "notify_groups": None,
        "notify_card": False,
    }
    assert store.failure_notify_enabled("bot-a", "1001") is True
    assert store.failure_notify_enabled("bot-b", "1001") is True
    assert store.failure_notify_enabled("bot-a", "1002") is True
    for bad_args in (
        ("", "1001", True),
        ("bot-a", "abc", True),
        ("bot-a", "1001", "yes"),  # type: ignore[arg-type]
    ):
        with pytest.raises(SettingsError):
            store.set_failure_notify(*bad_args)

    store.update_user_settings("bot-a", "1001", notify_kinds={"checkin_success": True})

    # 写入当月小队与按所有者台账，推进到次月触发 _roll_month。
    create(store)
    store.begin_owner_claim("1001", "09:50", day="2026-11-30")
    store.mark_notice_sent("1001", "failed", day="2026-11-30")
    clock.value = datetime(2026, 12, 1, 0, 5, tzinfo=TZ)

    assert store.teams() == []
    assert store.owner_claim("1001", "09:50", day="2026-11-30") is None
    assert store.notice_sent("1001", "failed", day="2026-11-30") is False
    # 个人设置保存在独立的 users.json，跨月完全保留。
    assert store.failure_notify_enabled("bot-a", "1001") is True
    assert store.user_settings("bot-a", "1001")["notify_kinds"]["checkin_success"] is True
    store.set_reminder_windows("bot-a", "1001", "12:00-13:00,19:00-24:00")
    store.set_workday_dnd("bot-a", "1001", True)
    clock.value = datetime(2027, 1, 1, 0, 5, tzinfo=TZ)
    assert store.teams() == []
    reloaded = Store(tmp_path, clock=clock)
    assert reloaded.user_settings("bot-a", "1001") == {
        "failure_notify": True,
        "notify_kinds": {"checkin_success": True, **{kind: True for kind in ("rewards", "auto_claimed", "failure", "supercore_failure", "invalid_credential")}},
        "paid_checkin": False,
        "reminder_windows": ["12:00-13:00", "19:00-24:00"],
        "workday_dnd": True,
        "notify_groups": None,
        "notify_card": False,
    }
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
        )
    other = store.create_team(
        umo="aiocqhttp:GroupMessage:2",
        platform_id="aiocqhttp",
        group_id="2",
        registrant="2001",
        name="另一个群的小队",
    )
    with pytest.raises(TeamError):
        store.join_team(other["team_id"], "1001")
    assert store.team_with_member("1001")["team_id"] == first["team_id"]


@pytest.mark.parametrize("operation", ["teams", "day_record", "mark_done", "manual_points"])
def test_public_operations_roll_month_without_snapshot(tmp_path, operation):
    store, clock = make_store(tmp_path, "2026-11-30 23:59")
    umo = "aiocqhttp:GroupMessage:1"
    store.update_settings({"bindings": [{"platform_id": "aiocqhttp", "group_id": "1"}]})
    team = create(store)
    team = store.calibrate(team["team_id"], 40)
    store.mark_done(team["team_id"], "1001")
    clock.value = datetime(2026, 12, 1, 0, 0, tzinfo=TZ)

    if operation == "teams":
        assert store.teams(umo) == []
    elif operation == "day_record":
        assert store.day_record(team["team_id"]) == {"done": {}, "all_done_sent": False}
    elif operation == "mark_done":
        with pytest.raises(TeamError, match="小队不存在"):
            store.mark_done(team["team_id"], "1001")
    else:
        assert store.manual_points(team) == 0

    # Inspect state directly so another public method cannot hide a missed rollover.
    assert store.state["month"] == "2026-12"
    assert store.state["teams"] == {}
    assert "2026-11-30" not in store.state["days"]
    assert "groups" not in store.state
    persisted = json.loads(store.state_path.read_text(encoding="utf-8"))
    assert persisted["month"] == "2026-12"
    assert persisted["teams"] == persisted["days"] == {}
    assert "groups" not in persisted
    assert store.is_bound("aiocqhttp", "1")
    assert create(store)["team_id"] != team["team_id"]


def test_bind_and_unbind_group_update_settings_bindings(tmp_path):
    store, _ = make_store(tmp_path)

    assert store.bind_group("aiocqhttp", "1") is True
    assert store.is_bound("aiocqhttp", "1")
    assert store.bind_group("aiocqhttp", "1") is False

    assert store.unbind_group("aiocqhttp", "1") is True
    assert not store.is_bound("aiocqhttp", "1")
    assert store.unbind_group("aiocqhttp", "1") is False


def test_existing_group_state_discards_groups_and_preserves_bindings(tmp_path):
    (tmp_path / "settings.json").write_text(
        json.dumps(
            {
                "bindings": [
                    {"platform_id": "aiocqhttp", "group_id": "1"},
                    {"platform_id": "aiocqhttp", "group_id": "2"},
                ]
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "state.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "month": "2026-11",
                "groups": {
                    "aiocqhttp:GroupMessage:1": {
                        "platform_id": "aiocqhttp",
                        "group_id": "1",
                    }
                },
                "teams": {},
                "days": {},
            }
        ),
        encoding="utf-8",
    )

    store, _ = make_store(tmp_path)
    assert "groups" not in store.snapshot()
    persisted = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert "groups" not in persisted
    assert store.is_bound("aiocqhttp", "1") is True
    assert store.is_bound("aiocqhttp", "2") is True

def test_bindings_default_deduplication_and_persistence(tmp_path):
    store, clock = make_store(tmp_path)
    assert store.settings_snapshot()["bindings"] == []
    assert not store.is_bound("adapter-a", "123")
    first = {"platform_id": "adapter-a", "group_id": "123"}
    second = {"platform_id": "adapter-b", "group_id": "123"}
    saved = store.update_settings({
        "bindings": [first, second, dict(first), {"platform_id": " adapter-a ", "group_id": " 123 "}]
    })
    assert saved["bindings"] == [first, second]
    assert store.is_bound("adapter-a", "123")
    assert store.is_bound("adapter-b", "123")
    assert not store.is_bound("adapter-c", "123")
    assert not store.is_bound("adapter-a", "124")
    first["group_id"] = "999"
    saved["bindings"].clear()
    assert store.is_bound("adapter-a", "123")
    restored = Store(tmp_path, clock=clock)
    assert restored.is_bound("adapter-a", "123")
    restored.update_settings({"bindings": []})
    assert not restored.is_bound("adapter-a", "123")


@pytest.mark.parametrize("bindings", [
    None, "123", [{}],
    [{"platform_id": "", "group_id": "123"}],
    [{"platform_id": 1, "group_id": "123"}],
    [{"platform_id": "a", "group_id": ""}],
    [{"platform_id": "a", "group_id": 123}],
    [{"platform_id": "a", "group_id": "12a"}],
    [{"platform_id": "a", "group_id": "１２３"}],
])
def test_invalid_bindings_leave_settings_unchanged(tmp_path, bindings):
    store, _ = make_store(tmp_path)
    before = store.settings_snapshot()
    saved_before = store.settings_path.read_text(encoding="utf-8")
    with pytest.raises(SettingsError):
        store.update_settings({"bindings": bindings})
    assert store.settings_snapshot() == before
    assert store.settings_path.read_text(encoding="utf-8") == saved_before

def test_bindings_limit_applies_after_deduplication(tmp_path):
    store, _ = make_store(tmp_path)
    bindings = [{"platform_id": "a", "group_id": str(index)} for index in range(MAX_BINDINGS)]
    saved = store.update_settings({"bindings": bindings + bindings})["bindings"]
    assert [(item["platform_id"], item["group_id"]) for item in saved] == [
        ("a", str(index)) for index in range(MAX_BINDINGS)
    ]
    with pytest.raises(SettingsError):
        store.update_settings({"bindings": bindings + [{"platform_id": "b", "group_id": "1"}]})
    assert store.settings_snapshot()["bindings"] == saved


def test_member_checkin_days_ignore_calibration_and_other_months(tmp_path):
    store, clock = make_store(tmp_path)
    team = create(store)
    team_id = team["team_id"]
    assert store.member_checkin_days(team_id) == {}
    store.mark_done(team_id, "1001")
    store.mark_done(team_id, "1001")
    store.join_team(team_id, "1002")
    store.mark_done(team_id, "1002", "auto")
    clock.value = datetime(2026, 11, 3, 10, 0, tzinfo=TZ)
    store.mark_done(team_id, "1001")
    clock.value = datetime(2026, 11, 3, 10, 1, tzinfo=TZ)
    store.calibrate(team_id, 100)
    assert store.manual_points(store.get_team(team_id)) == 100
    store.state["days"]["2026-10-31"] = {team_id: {"done": {"1001": {}}}}
    store.state["days"]["2026-12-01"] = {team_id: {"done": {"1001": {}}}}
    store.state["days"]["2026-11-01"] = {"other-team": {"done": {"2001": {}}}}
    assert store.member_checkin_days(team_id) == {"1001": 2, "1002": 1}
    assert store.member_checkin_days("missing") == {}
    assert store.unmark_done(team_id, "1001")
    assert store.member_checkin_days(team_id) == {"1001": 1, "1002": 1}
    clock.value = datetime(2026, 12, 1, 10, 0, tzinfo=TZ)
    assert store.member_checkin_days(team_id) == {}
    assert store.state["teams"] == store.state["days"] == {}


def test_goal_and_tier_congrats_defaults_and_persist(tmp_path):
    store, clock = make_store(tmp_path)
    team = create(store)
    assert "congrats_sent" not in team
    assert team["goal_points"] == 100
    assert team["tier_congrats_sent"] == []
    with pytest.raises(TeamError):
        store.set_goal(team["team_id"], 80)
    store.set_goal(team["team_id"], 200)
    store.mark_tier_congrats_sent(team["team_id"], [10, 50])
    restored = Store(tmp_path, clock=clock).get_team(team["team_id"])
    assert restored["goal_points"] == 200
    assert restored["tier_congrats_sent"] == [10, 50]


def test_legacy_congrats_sent_stripped_and_new_fields_migrated(tmp_path):
    store, clock = make_store(tmp_path)
    team = create(store)
    state = json.loads(store.state_path.read_text(encoding="utf-8"))
    state["teams"][team["team_id"]]["congrats_sent"] = True
    state["teams"][team["team_id"]].pop("goal_points", None)
    state["teams"][team["team_id"]].pop("tier_congrats_sent", None)
    state["teams"][team["team_id"]]["monthly_summary_sent"] = True
    store.state_path.write_text(json.dumps(state), encoding="utf-8")
    restored = Store(tmp_path, clock=clock)
    saved = restored.get_team(team["team_id"])
    assert "congrats_sent" not in saved
    assert saved["goal_points"] == 100
    assert saved["tier_congrats_sent"] == []
    assert "monthly_summary_sent" not in saved
    persisted = json.loads(restored.state_path.read_text(encoding="utf-8"))
    assert "monthly_summary_sent" not in persisted["teams"][team["team_id"]]

def test_legacy_team_link_is_stripped_on_load_and_activity_url_rejects_query(tmp_path):
    store, clock = make_store(tmp_path)
    team = create(store)
    assert "link" not in team
    state = json.loads(store.state_path.read_text(encoding="utf-8"))
    state["teams"][team["team_id"]]["link"] = "https://act.supercore.qq.com/x/index.html?team_inv_code=legacy"
    store.state_path.write_text(json.dumps(state), encoding="utf-8")
    restored = Store(tmp_path, clock=clock)
    assert "link" not in restored.get_team(team["team_id"])
    persisted = json.loads(store.state_path.read_text(encoding="utf-8"))
    assert "link" not in persisted["teams"][team["team_id"]]
    for bad_url in (
        "https://act.supercore.qq.com/index.html?team_inv_code=abc",
        "https://act.supercore.qq.com/index.html#frag",
    ):
        with pytest.raises(SettingsError):
            restored.update_settings({"activity_url": bad_url})


def test_schedule_settings_normalize_optional_jobs_and_flow_map(tmp_path):
    store, _ = make_store(tmp_path)
    saved = store.update_settings({
        "claim_before_minutes": 15,
        "month_end_reset_time": "9:05",
        "fallback_claim_time": "",
        "daily_task_time": "18:30",
        "activity_flow_map": {"paid_checkin": 522115},
        "web_theme": "dark",
    })
    assert saved["claim_before_minutes"] == 15
    assert saved["month_end_reset_time"] == "09:05"
    assert "daily_task_time" not in saved
    assert saved["activity_flow_map"]["paid_checkin"] == 522115
    # 只保留传入的键：代码里没有内置编号，不再自动补齐其它流程。
    assert set(saved["activity_flow_map"]) == {"paid_checkin"}
    assert saved["web_theme"] == "dark"


def test_credential_check_settings_default_and_validation(tmp_path):
    store, _ = make_store(tmp_path)
    settings = store.settings_snapshot()
    assert settings["credential_check_enabled"] is False
    assert settings["credential_check_interval_minutes"] == 60
    assert settings["credential_check_jitter_minutes"] == 20

    saved = store.update_settings({
        "credential_check_enabled": False,
        "credential_check_interval_minutes": "45",
        "credential_check_jitter_minutes": "10",
    })
    assert saved["credential_check_enabled"] is False
    assert saved["credential_check_interval_minutes"] == 45
    assert saved["credential_check_jitter_minutes"] == 10

    # 波动为 0 表示固定间隔，是合法值。
    assert store.update_settings({"credential_check_jitter_minutes": 0})[
        "credential_check_jitter_minutes"
    ] == 0

    for bad in (0, 1441, 30.5, True, "not-a-number"):
        with pytest.raises(SettingsError):
            store.update_settings({"credential_check_interval_minutes": bad})
    for bad in (-1, 1441, 30.5, True, "not-a-number"):
        with pytest.raises(SettingsError):
            store.update_settings({"credential_check_jitter_minutes": bad})
    # 波动不能吃掉整个间隔。
    with pytest.raises(SettingsError):
        store.update_settings({
            "credential_check_interval_minutes": 30,
            "credential_check_jitter_minutes": 30,
        })
    with pytest.raises(SettingsError):
        store.update_settings({"credential_check_enabled": "false"})
