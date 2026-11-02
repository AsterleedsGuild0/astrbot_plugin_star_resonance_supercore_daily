from core import reminder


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


def test_tier_crossed():
    assert reminder.tier_crossed(9, 10) == [10]
    assert reminder.tier_crossed(5, 60) == [10, 50]
    assert reminder.tier_crossed(60, 60) == []


def test_reminder_text_contains_mentions_and_hint():
    text = reminder.reminder_text("测试小队", ["1001", "1002"], "已达到 10 分档", "/超核 已签")
    assert text.startswith(reminder.REMINDER_MARKER)
    assert "@1001 @1002" in text
    assert "已达到 10 分档" in text
    assert "/超核 已签" in text


def test_all_done_text():
    text = reminder.all_done_text("测试小队", 3, 5)
    assert "全员已签到" in text
    assert "3 人次" in text


def test_status_card_escapes_html():
    html = reminder.compose_status_card(
        team=team(name="<script>"),
        today="2026-11-02",
        rows=[{"qq": "1001", "label": "<b>", "done": False}],
        points=0,
        settings={"activity_end": "2026-11-30 23:59"},
        source_label="手动记录",
        notes=["<i>"],
    )
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "成行第 2 天" in html
