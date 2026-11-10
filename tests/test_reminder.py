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




def test_tiers_reached():
    assert reminder.tiers_reached(9) == []
    assert reminder.tiers_reached(60) == [10, 50]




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


def test_status_card_member_label_precedence():
    rows = [
        {"qq": "1001", "done": True, "label": "登记名"},
        {"qq": "1002", "done": True},
        {"qq": "1003", "done": False, "label": "登记名"},
    ]
    _, data = status_card(rows=rows, member_labels={"1003": "群名片"})
    assert [member["label"] for member in data["members"]] == ["登记名", "队员", "群名片"]


def test_monthly_summary_and_tier_congrats_cards_use_constant_escaped_templates():
    template, data = reminder.compose_monthly_summary_card(
        team=team(name=LITERAL), today=LITERAL, points=300,
        member_days={"1001": 3}, member_labels={"1001": LITERAL}, settings={},
    )
    other_template, _ = reminder.compose_monthly_summary_card(
        team=team(), today="2026-11-30", points=500, member_days={}, member_labels={}, settings={},
    )
    assert template is other_template
    assert LITERAL not in template
    html = render(template, data)
    assert ESCAPED in html
    assert "<b>" not in html

    tc_tmpl, tc_data = reminder.compose_tier_congrats_card(
        team=team(name=LITERAL), now=at(11, 8), rows=[],
        member_labels={}, points=62, crossed_tiers=[10, 50], settings={},
    )
    tc_html = render(tc_tmpl, tc_data)
    assert ESCAPED in tc_html and "10 / 50 分档" in tc_html


def test_monthly_summary_card_lists_current_members_and_counts_everyone():
    _, data = reminder.compose_monthly_summary_card(
        team=team(member_labels={"1003": "登记名"}), today="2026-11-30", points=120,
        member_days={"1001": 20, "1003": 18, "9999": 2}, member_labels={"1001": "群名片"}, settings={},
    )
    assert [(member["label"], member["days"]) for member in data["members"]] == [
        ("群名片", 20), ("队员", 0), ("登记名", 18),
    ]
    # 已退出的 9999 不在名单里，但本月签到人次照算。
    assert data["monthly_checkins"] == 40
    assert data["top_tier"] == 100
    assert data["tiers_reached"] == [10, 50, 100]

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
            "captain": {
                "status": "claimed",
                "rewards": {"10": "claimed"},
                "checkin": "pending",
                "checked_at": "2026-11-08T09:00:00+08:00",
            },
            "guest": {"status": "unknown", "rewards": {}},
        },
    )


def test_server_roster_preserves_ids_points_and_all_members():
    rows = reminder.member_rows(server_team(), {}, today="2026-11-08")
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


def test_server_card_keeps_identities_without_personal_claim_details():
    roster = server_team()
    template, data = status_card(
        team=roster,
        rows=reminder.member_rows(
            roster, {"1002": {"source": "manual"}}, today="2026-11-08"
        ),
        member_labels={"1002": "群中小岚"},
        points=51,
    )
    assert data["projection"] == ""
    assert data["members"][0]["label"] == "青岚"
    assert data["members"][0]["group_label"] == "群中小岚"
    assert data["members"][0]["points"] == 31
    assert data["members"][0]["done"] is False
    assert data["members"][0]["checkin_status"] == "pending"
    assert "unknown_rewards" not in data
    assert [c["state"] for c in data["gift_claimers"]] == ["claimed"]
    assert [c["state"] for c in data["tiers"][0]["claimers"]] == ["claimed"]
    html = render(template, data)
    visible = re.sub(
        r"<[^>]*>", " ", re.sub(r"<style>.*?</style>", "", html, flags=re.S)
    )
    assert "群中小岚" in visible and "青岚" in visible
    assert "浮光" in visible
    assert "状态未知" not in visible
    assert "1002" not in visible and "1003" not in visible
    assert "https://" in data["gift_claimers"][0]["avatar"]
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


def test_server_daily_status_ignores_manual_marks_and_other_members():
    roster = server_team()
    roster["gift_states"]["captain"]["checkin"] = "done"
    roster["gift_states"]["guest"] = {
        "checkin": "pending",
        "checked_at": "2026-11-08T09:00:00+08:00",
    }
    rows = reminder.member_rows(
        roster,
        {"1003": {"source": "manual"}},
        today="2026-11-08",
    )
    assert {row["member_id"]: (row["checkin_status"], row["done"]) for row in rows} == {
        "captain": ("done", True),
        "guest": ("pending", False),
        "opted": ("unknown", False),
    }
    assert reminder.pending_members(rows) == []


def test_yesterdays_daily_status_never_becomes_today_done_or_pending():
    roster = server_team()
    for previous in ("done", "pending", "unknown"):
        roster["gift_states"]["captain"]["checkin"] = previous
        rows = reminder.member_rows(
            roster, {"1002": {"source": "manual"}}, today="2026-11-09"
        )
        assert rows[0]["checkin_status"] == "unknown"
        assert rows[0]["done"] is False
        assert reminder.pending_members(rows) == []


def test_server_monthly_summary_history_uses_activity_identity_not_reminder_qq():
    _, data = reminder.compose_monthly_summary_card(
        team=server_team(),
        today="2026-11-30",
        points=100,
        member_days={"captain": 12, "guest": 4, "former-member": 2},
        member_labels={"1002": "示例群名"},
        settings=WINDOW,
    )
    assert {member["member_id"]: member["days"] for member in data["members"]} == {
        "captain": 12,
        "guest": 4,
        "opted": 0,
    }
    assert data["monthly_checkins"] == 18


def test_build_reward_claimers_order_thresholds_and_invalid_credential_persistence():
    roster = server_team()
    roster["gift_states"]["opted"] = {
        "status": "pending",
        "rewards": {"10": "unclaimed", "50": "unclaimed", "100": "unclaimed"},
        "checkin": "unknown",
        "checked_at": "2026-11-08T09:00:00+08:00",
    }
    roster["gift_states"]["captain"]["rewards"] = {
        "10": "claimed",
        "50": "claimed",
        "100": "unclaimed",
    }
    # captain(1002) 与 opted(1003) 曾提交凭证，guest(wx-sample) 从未提交凭证
    rows = reminder.member_rows(
        roster,
        {},
        today="2026-11-08",
        credential_owners={"1002", "1003"},
    )
    # 1) 8 日已开放、小队积分 50 分：
    #    成行礼：captain(claimed) 在前，opted(unclaimed) 在后，guest 不显示
    #    10/50 分档（已达标）：claimed 在前，unclaimed 在后
    #    100 分档（未达标）：不显示 unclaimed
    gift_open, tiers_open = reminder.build_reward_claimers(
        rows, 50, gift_opened=True
    )
    assert [(c["member_id"], c["state"]) for c in gift_open] == [
        ("captain", "claimed"),
        ("opted", "unclaimed"),
    ]
    assert [(c["member_id"], c["state"]) for c in tiers_open["10"]] == [
        ("captain", "claimed"),
        ("opted", "unclaimed"),
    ]
    assert [(c["member_id"], c["state"]) for c in tiers_open["50"]] == [
        ("captain", "claimed"),
        ("opted", "unclaimed"),
    ]
    assert tiers_open["100"] == []

    # 2) 成行礼未开放（8 日前）：不显示未领取头像
    gift_unopened, _ = reminder.build_reward_claimers(
        rows, 50, gift_opened=False
    )
    assert [(c["member_id"], c["state"]) for c in gift_unopened] == [
        ("captain", "claimed"),
    ]


def test_issue22_status_card_all_done_style_light_and_dark():
    roster = server_team()
    roster["gift_states"]["captain"]["checkin"] = "done"
    roster["gift_states"]["guest"] = {
        "checkin": "done",
        "checked_at": "2026-11-08T09:00:00+08:00",
    }
    roster["gift_states"]["opted"] = {
        "checkin": "done",
        "checked_at": "2026-11-08T09:00:00+08:00",
    }
    rows = reminder.member_rows(roster, {}, today="2026-11-08")
    assert all(row["done"] for row in rows)
    for theme in ("light", "dark"):
        template, data = status_card(
            team=roster,
            rows=rows,
            points=51,
            settings={**WINDOW, "card_theme": theme},
        )
        assert data["all_done"] is True
        assert data["roster_title"] == "队员"
        html = render(template, data)
        assert 'class="card is-all-done"' in html
        assert html.count("今日全员已签") == 1
        assert "成行第" in html
        assert "小队成行礼" in html
        assert "小队积分档位奖励" in html
        assert 'class="today-done-mark"' in html
        assert 'class="today-num"' not in html
        assert 'class="points-value">51</span>' in html
        assert 'class="milestones"' in html


def test_issue30_delta_inference_accepts_two_as_pending_and_rejects_out_of_bounds():
    roster = server_team()
    roster["gift_states"] = {}
    baseline = {"captain": 10}
    expected_by_delta = {
        -1: ("unknown", False, "", "积分异常"),
        0: ("pending", False, "delta", "积分推算"),
        1: ("done", True, "delta", "积分推算"),
        2: ("pending", False, "delta", "积分推算"),
        3: ("done", True, "delta", "积分推算"),
        4: ("unknown", False, "", "积分异常"),
    }
    for delta, expected in expected_by_delta.items():
        roster["activity_members"]["captain"]["points"] = 10 + delta
        rows = reminder.member_rows(
            roster,
            {},
            today="2026-11-08",
            credential_owners=set(),
            baseline=baseline,
        )
        cap = next(r for r in rows if r["member_id"] == "captain")
        assert (
            cap["checkin_status"],
            cap["done"],
            cap["source"],
            cap["source_label"],
        ) == expected


def test_issue48_status_card_skip_reason_tags_and_priority():
    """#48 验收 1：四种未 @ 原因、多原因优先级、已签与被 @ 成员不显示标签，并按各自群独立判断。"""
    # 2026-11-09 是周一（法定工作日），10:00 处于 08:00-18:00 工作时间内
    workday_morning = datetime(2026, 11, 9, 10, 0, tzinfo=timeutil.TZ)
    roster = team(
        platform_id="aiocqhttp",
        group_id="10001",
        server_team_id="srv-48",
        synced_at="2026-11-09T09:50:00+08:00",
        members=["1001", "1002", "1003", "1004", "1005"],
        opted_out=["1006"],
        activity_order=["m1", "m2", "m3", "m4", "m5", "m6"],
        activity_members={
            "m1": {"member_id": "m1", "uid": "1001", "name": "已签队员", "leader": True, "points": 20, "reminder_qq": "1001", "mapping_source": "auto"},
            "m2": {"member_id": "m2", "uid": "1002", "name": "被艾特队员", "leader": False, "points": 18, "reminder_qq": "1002", "mapping_source": "auto"},
            "m3": {"member_id": "m3", "uid": "1003", "name": "免打扰队员", "leader": False, "points": 15, "reminder_qq": "1003", "mapping_source": "auto"},
            "m4": {"member_id": "m4", "uid": "1004", "name": "时段外队员", "leader": False, "points": 12, "reminder_qq": "1004", "mapping_source": "auto"},
            "m5": {"member_id": "m5", "uid": "1005", "name": "副群队员", "leader": False, "points": 10, "reminder_qq": "1005", "mapping_source": "auto"},
            "m6": {"member_id": "m6", "uid": "1006", "name": "退队队员", "leader": False, "points": 8, "reminder_qq": "1006", "mapping_source": "auto"},
        },
        gift_states={
            "m1": {"checkin": "done", "checked_at": "2026-11-09T09:50:00+08:00"},
            "m2": {"checkin": "pending", "checked_at": "2026-11-09T09:50:00+08:00"},
            "m3": {"checkin": "pending", "checked_at": "2026-11-09T09:50:00+08:00"},
            "m4": {"checkin": "pending", "checked_at": "2026-11-09T09:50:00+08:00"},
            "m5": {"checkin": "pending", "checked_at": "2026-11-09T09:50:00+08:00"},
            "m6": {"checkin": "pending", "checked_at": "2026-11-09T09:50:00+08:00"},
        },
    )
    prefs = {
        "1001": {"workday_dnd": True, "reminder_windows": ["18:00-24:00"]},
        "1002": {},
        "1003": {"workday_dnd": True},
        # 1004 同时开启了免打扰 + 不在时段，按优先级显示「不在提醒时段」
        "1004": {"workday_dnd": True, "reminder_windows": ["18:00-24:00"]},
        # 1005 只订阅副群 20002，且在登记群同时不满足时段与免打扰，在登记群按优先级显示「不在本群提醒」
        "1005": {
            "notify_groups": [{"platform_id": "aiocqhttp", "group_id": "20002"}],
            "workday_dnd": True,
            "reminder_windows": ["18:00-24:00"],
        },
        # 1006 同时退出提醒队列、不订阅本群、不在时段、免打扰，按最高优先级显示「已退出提醒」
        "1006": {
            "notify_groups": [],
            "workday_dnd": True,
            "reminder_windows": ["18:00-24:00"],
        },
    }
    rows = reminder.member_rows(roster, {}, today="2026-11-09")
    tmpl_a, data_a = status_card(
        team=roster,
        now=workday_morning,
        rows=rows,
        group_id="10001",
        user_prefs=prefs,
    )
    reasons_a = {m["member_id"]: m["skip_reason"] for m in data_a["members"]}
    assert reasons_a == {
        "m1": "",
        "m2": "",
        "m3": "工作时间免打扰",
        "m4": "不在提醒时段",
        "m5": "不在本群提醒",
        "m6": "已退出提醒",
    }
    html_a = render(tmpl_a, data_a)
    for label in ("工作时间免打扰", "不在提醒时段", "不在本群提醒", "已退出提醒"):
        assert f'<span class="skip-reason">{label}</span>' in html_a

    # 在副群 20002 中，若 1005 当前处于可提醒时段且无免打扰，他在副群被 @（无标签），而只订阅登记群的 1002 在副群显示「不在本群提醒」
    prefs["1005"] = {"notify_groups": [{"platform_id": "aiocqhttp", "group_id": "20002"}]}
    _, data_b = status_card(
        team=roster,
        now=workday_morning,
        rows=rows,
        group_id="20002",
        user_prefs=prefs,
    )
    reasons_b = {m["member_id"]: m["skip_reason"] for m in data_b["members"]}
    assert reasons_b["m5"] == ""
    assert reasons_b["m2"] == "不在本群提醒"


def test_issue48_status_card_supercore_gold_border():
    """#48 验收 2：已确认超核成员的群卡片头像带金边，非超核与未知身份不带。"""
    roster = server_team()
    rows = reminder.member_rows(roster, {}, today="2026-11-08")
    prefs = {
        "1002": {"supercore_status": "supercore"},
        "wx-sample": {"supercore_status": "non_supercore"},
        "1003": {"supercore_status": "unknown"},
    }
    for theme in ("light", "dark"):
        tmpl, data = status_card(
            team=roster,
            rows=rows,
            user_prefs=prefs,
            settings={**WINDOW, "card_theme": theme},
        )
        by_id = {m["member_id"]: m["supercore_status"] for m in data["members"]}
        assert by_id == {
            "captain": "supercore",
            "guest": "non_supercore",
            "opted": "unknown",
        }
        html = render(tmpl, data)
        assert 'class="identity-avatar is-supercore"' in html
        assert 'class="avatar group-avatar is-supercore"' in html
        assert 'class="avatar activity-avatar is-supercore"' in html
        assert html.count('class="identity-avatar is-supercore"') == 1
    tmpl, data = status_card(
        team=roster,
        rows=rows,
        user_prefs=prefs,
        supercore_rewards_today={
            "1002": {
                "daily_login_reward": {"status": "claimed"},
                "daily_task": {"status": "already"},
            }
        },
    )
    html = render(tmpl, data)
    assert ".supercore-claimed { color: var(--signed); font-weight: 500; white-space: nowrap; }" in html
    assert '<span class="supercore-claimed">每日登录礼✓</span> <span class="supercore-claimed">每日分享礼✓</span>' in html
