from jinja2.sandbox import SandboxedEnvironment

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


def test_tiers_reached():
    assert reminder.tiers_reached(9) == []
    assert reminder.tiers_reached(60) == [10, 50]


def test_all_done_text():
    text = reminder.all_done_text("测试小队", 3, 5)
    assert "全员已签到" in text
    assert "3 人次" in text


def test_status_card_keeps_strings_literal_and_escaped():
    literal = "{{ 7*7 }}<b>"
    rows = [{"qq": "1001", "label": "原名", "done": True, "source_label": literal}]
    template, data = reminder.compose_status_card(
        team=team(name=literal),
        today=literal,
        rows=rows,
        member_labels={"1001": literal},
        points=0,
        settings={"activity_end": "2026-11-30 23:59"},
        source_label=literal,
        notes=[literal],
    )
    assert literal not in template
    html = SandboxedEnvironment(autoescape=False).from_string(template).render(**data)
    assert html.count("{{ 7*7 }}&lt;b&gt;") == 6
    assert "<b>" not in html
    assert "49" not in html
    assert rows[0]["label"] == "原名"


def test_status_card_retains_projection_and_member_fallback():
    template, data = reminder.compose_status_card(
        team=team(),
        today="2026-11-02",
        rows=[{"qq": "1001", "done": False}],
        member_labels={},
        points=10,
        settings={"activity_end": "2026-11-30 23:59"},
        source_label="手动记录",
        notes=[],
    )
    html = SandboxedEnvironment().from_string(template).render(**data)
    assert "成行第 2 天" in html
    assert "剩余 28 天全勤预计可达 94 分" in html
    assert "<span>1001</span>" in html
    assert "差 40 分" in html
    assert "已达成" in html


def test_congrats_card_uses_supplied_monthly_checkins_and_constant_template():
    literal = "{{ 7*7 }}<b>"
    template, data = reminder.compose_congrats_card(
        team=team(name=literal), today=literal, points=300, monthly_checkins=123
    )
    other_template, _ = reminder.compose_congrats_card(
        team=team(), today="2026-11-30", points=500, monthly_checkins=456
    )
    assert template is other_template
    assert literal not in template
    html = SandboxedEnvironment(autoescape=False).from_string(template).render(**data)
    assert html.count("{{ 7*7 }}&lt;b&gt;") == 2
    assert "<b>" not in html
    assert "49" not in html
    assert "小队累计 123 人次签到" in html


def test_status_card_empty_members_and_constant_template():
    kwargs = {
        "team": team(),
        "today": "2026-11-02",
        "rows": [],
        "member_labels": {},
        "points": 0,
        "settings": {},
        "source_label": "",
        "notes": [],
    }
    template, data = reminder.compose_status_card(**kwargs)
    kwargs["team"] = team(name="另一小队")
    other_template, _ = reminder.compose_status_card(**kwargs)
    assert template is other_template
    html = SandboxedEnvironment().from_string(template).render(**data)
    assert "小队暂无队员" in html
