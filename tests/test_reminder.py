import re
from datetime import datetime

from jinja2.sandbox import SandboxedEnvironment

from core import reminder, timeutil

LITERAL = "{{ 7*7 }}<b>"
ESCAPED = "{{ 7*7 }}&lt;b&gt;"
WINDOW = {"activity_start": "2026-11-01 00:00", "activity_end": "2026-11-30 23:59"}


def at(month, day, hour=12):
    return datetime(2026, month, day, hour, 0, tzinfo=timeutil.TZ)


def render(template, data):
    return SandboxedEnvironment(autoescape=False).from_string(template).render(**data)


def team(**overrides):
    data = {
        "team_id": "t1",
        "name": "测试小队",
        "formed_on": "2026-11-01",
        "members": ["1001", "1002", "1003"],
        "member_labels": {},
    }
    data.update(overrides)
    return data


def status_card(**overrides):
    kwargs = {
        "team": team(),
        "now": at(11, 2),
        "rows": [],
        "member_labels": {},
        "points": 0,
        "settings": WINDOW,
        "notes": [],
    }
    kwargs.update(overrides)
    return reminder.compose_status_card(**kwargs)


def test_day_index_counts_from_formed_day():
    assert reminder.day_index("2026-11-01", "2026-11-01") == 1
    assert reminder.day_index("2026-11-01", "2026-11-03") == 3
    assert reminder.day_index("bad", "2026-11-03") == 1


def test_remaining_days():
    assert reminder.remaining_days("2026-11-30 23:59", "2026-11-30") == 0
    assert reminder.remaining_days("2026-11-30 23:59", "2026-11-20") == 10
    assert reminder.remaining_days("", "2026-11-20") == 0


def test_member_rows_merge_manual_and_server():
    rows = reminder.member_rows(
        team(),
        {"1001": {"source": "manual"}},
        {"1002": {"source": "auto"}},
    )
    assert [row["done"] for row in rows] == [True, True, False]
    assert reminder.pending_members(rows) == ["1003"]
    assert rows[1]["source_label"] == "自动"


def test_tier_hint_only_after_crossing():
    assert reminder.tier_hint(9) is None
    assert reminder.tier_hint(10) == "已达到 10 分档，记得在活动页领取档位礼包"
    assert reminder.tier_hint(120).startswith("已达到 100 分档")


def test_tiers_reached():
    assert reminder.tiers_reached(9) == []
    assert reminder.tiers_reached(60) == [10, 50]


def test_all_done_text():
    text = reminder.all_done_text("测试小队", 3, 5)
    assert "全员已签到" in text
    assert "3 人次" in text


def test_status_card_keeps_strings_literal_and_escaped():
    rows = [{"qq": "1001", "label": "原名", "done": True, "source": "auto", "source_label": LITERAL}]
    template, data = status_card(
        team=team(name=LITERAL),
        rows=rows,
        member_labels={"1001": LITERAL},
        notes=[LITERAL],
    )
    assert LITERAL not in template
    html = render(template, data)
    assert ESCAPED in html
    assert "<b>" not in html
    assert "49&lt;b&gt;" not in html
    assert rows[0]["label"] == "原名"


def test_status_card_projects_full_attendance_only_during_activity():
    rows = [{"qq": "1001", "done": False}, {"qq": "1002", "done": True}]
    _, during = status_card(rows=rows, points=10)
    # 10 分 + 今天还能补签的 1 人 + 剩余 28 天 × 2 人，与管理页面同一口径。
    assert during["projection"] == "全勤到活动结束约 67 分，可达 50 分档"
    for outside in (at(10, 31), at(12, 1)):
        _, data = status_card(rows=rows, points=10, now=outside)
        assert data["projection"] == ""


def test_tier_tiles_match_panel_states():
    assert [(t["state"], t["note"]) for t in reminder.tier_tiles(12)] == [
        ("reached", "已达成"), ("current", "12/50"), ("locked", "差 88"), ("locked", "差 188"), ("locked", "差 288"),
    ]
    assert reminder.tier_tiles(12)[1]["fill"] == 0.05
    assert all(t["state"] == "reached" for t in reminder.tier_tiles(300))


def test_card_theme_selects_template_and_defaults_to_light():
    light, _ = status_card(settings={**WINDOW})
    dark, _ = status_card(settings={**WINDOW, "card_theme": "dark"})
    assert light is not dark
    assert "#1441a3" in light and "#0a0d16" in dark
    assert status_card(settings={"card_theme": "bogus"})[0] is light


def test_sync_note_states_basis():
    note = reminder.sync_note({"calibrate": {"points": 5, "at": "2026-11-03T10:05:00+08:00"}})
    assert note == "手动记录：11月3日 10:05 记为 5 分，此后每次签到 +1"


def test_status_card_member_label_precedence():
    rows = [
        {"qq": "1001", "done": True, "label": "登记名"},
        {"qq": "1002", "done": True},
        {"qq": "1003", "done": False, "label": "登记名"},
    ]
    _, data = status_card(rows=rows, member_labels={"1003": "群名片"})
    assert [member["label"] for member in data["members"]] == ["登记名", "队员", "群名片"]


def test_congrats_card_uses_constant_escaped_template():
    template, data = reminder.compose_congrats_card(
        team=team(name=LITERAL), today=LITERAL, points=300,
        member_days={"1001": 3}, member_labels={"1001": LITERAL}, settings={},
    )
    other_template, _ = reminder.compose_congrats_card(
        team=team(), today="2026-11-30", points=500, member_days={}, member_labels={}, settings={},
    )
    assert template is other_template
    assert LITERAL not in template
    html = render(template, data)
    assert ESCAPED in html
    assert "<b>" not in html


def test_congrats_card_lists_current_members_and_counts_everyone():
    _, data = reminder.compose_congrats_card(
        team=team(member_labels={"1003": "登记名"}), today="2026-11-30", points=120,
        member_days={"1001": 20, "1003": 18, "9999": 2}, member_labels={"1001": "群名片"}, settings={},
    )
    assert [(member["label"], member["days"]) for member in data["members"]] == [
        ("群名片", 20), ("队员", 0), ("登记名", 18),
    ]
    # 已退出的 9999 不在名单里，但本月签到人次照算。
    assert data["monthly_checkins"] == 40
    assert data["top_tier"] == 100


def test_status_card_empty_members_and_constant_template():
    template, data = status_card(settings={})
    other_template, _ = status_card(settings={}, team=team(name="另一小队"))
    assert template is other_template
    assert data["projection"] == ""
    assert "小队暂无队员" in render(template, data)


def server_team():
    return team(
        server_team_id="sample-server-team",
        synced_at="2026-11-08T09:00:00+08:00",
        members=["1002"],
        activity_order=["guest", "captain", "opted"],
        activity_members={
            "guest": {
                "member_id": "guest",
                "uid": "wx-sample",
                "name": "浮光",
                "leader": False,
                "points": 7,
            },
            "captain": {
                "member_id": "captain",
                "uid": "1002",
                "name": "青岚",
                "leader": True,
                "points": 31,
                "reminder_qq": "1002",
                "mapping_source": "auto",
            },
            "opted": {
                "member_id": "opted",
                "uid": "1003",
                "name": "晚星",
                "leader": False,
                "points": 13,
                "reminder_qq": "1003",
                "mapping_source": "manual",
            },
        },
        gift_states={
            "captain": {"status": "claimed", "rewards": {"10": "claimed"}},
            "guest": {"status": "unknown", "rewards": {}},
        },
    )


def test_server_roster_preserves_ids_points_and_all_members():
    rows = reminder.member_rows(server_team(), {})
    assert [(row["number"], row["member_id"], row["points"]) for row in rows] == [
        (1, "captain", 31),
        (2, "guest", 7),
        (3, "opted", 13),
    ]
    assert rows[0]["leader"] and rows[0]["mapping_source"] == "auto"
    assert not rows[1]["mapped"] and not rows[1]["reminder_enabled"]
    assert rows[2]["mapped"] and not rows[2]["reminder_enabled"]
    assert reminder.pending_members(rows) == ["1002"]
    assert rows[0]["gift_status"] == "claimed"
    assert rows[1]["gift_status"] == "unknown"


def test_server_card_distinguishes_identity_claims_and_manual_markers():
    roster = server_team()
    template, data = status_card(
        team=roster,
        rows=reminder.member_rows(roster, {"1002": {"source": "manual"}}),
        member_labels={"1002": "群中小岚"},
        points=51,
    )
    assert data["projection"] == ""
    assert data["members"][0]["label"] == "青岚"
    assert data["members"][0]["group_label"] == "群中小岚"
    assert data["members"][0]["points"] == 31
    assert data["members"][0]["claim_note"].startswith("本人已领取 10 分档")
    assert data["members"][1]["claim_note"] == "本人领取状态未知"
    html = render(template, data)
    for text in (
        "队长",
        'class="crown"',
        "未对应",
        "31 分",
        "活动服务器",
        "11月08日 09:00",
        "今日手动已签",
        "本人领取状态未知",
        "成行礼 · 已领取",
    ):
        assert text in html
    visible = re.sub(
        r"<[^>]*>", " ", re.sub(r"<style>.*?</style>", "", html, flags=re.S)
    )
    assert "群中小岚" in visible and "青岚" not in visible
    assert "浮光" in visible and "群成员" in visible
    assert "1002" not in visible and "1003" not in visible
    assert "https://" not in html
    assert "data:image/jpeg;base64," in html


def test_manual_names_never_fall_back_to_qq():
    roster = team()
    rows = reminder.member_rows(roster, {})
    assert all(row["label"] == "队员" for row in rows)
    template, data = status_card(team=roster, rows=rows)
    html = render(template, data)
    visible = re.sub(
        r"<[^>]*>", " ", re.sub(r"<style>.*?</style>", "", html, flags=re.S)
    )
    assert all(qq not in visible for qq in roster["members"])


def test_server_card_preserves_last_sync_stamp():
    roster = server_team()
    assert "11月08日 09:00" in reminder.sync_note(roster)
    assert "不影响服务器积分" in reminder.sync_note(roster)
