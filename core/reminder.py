"""提醒内容与卡片数据的纯函数。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from . import cards, timeutil

REMINDER_MARKER = "【超核签到】"


def day_index(formed_on: str, today: str) -> int:
    try:
        formed = datetime.strptime(formed_on, "%Y-%m-%d").date()
        current = datetime.strptime(today, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return 1
    return max(1, (current - formed).days + 1)


def remaining_days(activity_end: str, today: str) -> int:
    end = timeutil.parse_datetime(activity_end)
    if end is None:
        return 0
    try:
        end_date = end.date()
        current = datetime.strptime(today, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return 0
    return max(0, (end_date - current).days)


def tiers_reached(points: int) -> list[int]:
    return [value for value in cards.TIER_VALUES if points >= value]


def member_rows(
    team: dict[str, Any],
    done_map: dict[str, dict[str, Any]],
    server_done: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    labels = team.get("member_labels") or {}
    rows: list[dict[str, Any]] = []
    for qq in team.get("members", []):
        manual = done_map.get(qq)
        server = (server_done or {}).get(qq)
        done = bool(manual or server)
        source = (server or {}).get("source") or (manual or {}).get("source") or ""
        rows.append(
            {
                "qq": qq,
                "label": labels.get(qq) or qq,
                "done": done,
                "source": source,
                "source_label": "自动" if source == "auto" else ("服务器" if source == "server" else "手动"),
            }
        )
    return rows


def pending_members(rows: list[dict[str, Any]]) -> list[str]:
    return [row["qq"] for row in rows if not row["done"]]


def tier_hint(points: int) -> str | None:
    reached = tiers_reached(points)
    if not reached:
        return None
    return f"已达到 {max(reached)} 分档，记得在活动页领取档位礼包"


def tier_tiles(points: int) -> list[dict[str, Any]]:
    """五个档位格：已达成、正在冲的下一档（带进度）、未达成。与管理页面口径一致。"""
    tiles = []
    previous = 0
    for value in cards.TIER_VALUES:
        if points >= value:
            tiles.append({"value": value, "state": "reached", "fill": 1, "note": "已达成"})
        elif points >= previous:
            fill = round(max(0, points - previous) / (value - previous), 3)
            tiles.append({"value": value, "state": "current", "fill": fill, "note": f"{points}/{value}"})
        else:
            tiles.append({"value": value, "state": "locked", "fill": 0, "note": f"差 {value - points}"})
        previous = value
    return tiles


def date_label(today: str) -> str:
    try:
        current = datetime.strptime(today, "%Y-%m-%d")
    except (TypeError, ValueError):
        return today
    return f"{current.month}月{current.day}日"


def sync_note(team: dict[str, Any]) -> str:
    """手动模式的积分口径，写在卡片页脚。"""
    calibrate = team.get("calibrate") or {}
    points = int(calibrate.get("points") or 0)
    try:
        at = datetime.fromisoformat(str(calibrate.get("at") or ""))
    except ValueError:
        return "积分为手动记录，不含消费积分"
    return f"手动记录：{at.month}月{at.day}日 {at:%H:%M} 记为 {points} 分，此后每次签到 +1"


def card_theme(settings: dict[str, Any]) -> str:
    theme = settings.get("card_theme")
    return theme if theme in cards.STATUS_TEMPLATES else "light"


def compose_status_card(
    *,
    team: dict[str, Any],
    now: datetime,
    rows: list[dict[str, Any]],
    member_labels: dict[str, str],
    points: int,
    settings: dict[str, Any],
    notes: list[str],
) -> tuple[str, dict[str, Any]]:
    today = timeutil.today(now)
    start = settings.get("activity_start") or ""
    end = settings.get("activity_end") or ""
    pending = len(pending_members(rows))
    # 与管理页面同一口径：活动进行中才预计；今天还没签的人当天仍能补上。
    projected = (
        points + pending + remaining_days(end, today) * len(rows)
        if rows and timeutil.is_active(now, start, end)
        else None
    )
    members = []
    for row in rows:
        label = str(member_labels.get(row["qq"]) or row.get("label") or row["qq"])
        source = row.get("source")
        members.append({
            **row, "label": label, "initial": label[:1],
            # 手动标记是常态，页脚已说明；只有其他来源才在名字下注明。
            "source_note": row.get("source_label") if source and source != "manual" else "",
        })
    next_tier = next((tier for tier in cards.TIER_VALUES if points < tier), None)
    caption = f"下一档 {next_tier} 分，还差 {next_tier - points} 分" if next_tier else "已达到全部档位"
    projection = ""
    if projected is not None:
        projection = f"全勤到活动结束约 {projected} 分"
        reachable = max(tiers_reached(projected), default=0)
        if reachable > max(tiers_reached(points), default=0):
            projection += f"，可达 {reachable} 分档"
    if not rows:
        roster_title = "今日签到"
    elif pending:
        roster_title = f"今天还差 {pending} 人"
    else:
        roster_title = "今天全员已签"
    return cards.STATUS_TEMPLATES[card_theme(settings)], {
        "team_name": team.get("name") or "超核小队",
        "date_label": date_label(today),
        "day_index": day_index(team.get("formed_on", ""), today),
        "members": members,
        "roster_title": roster_title,
        "done": len(rows) - pending,
        "total": len(rows),
        "points": points,
        "tiers": tier_tiles(points),
        "caption": caption,
        "projection": projection,
        "source_note": sync_note(team),
        "notes": notes,
    }


def compose_congrats_card(
    *,
    team: dict[str, Any],
    today: str,
    points: int,
    member_days: dict[str, int],
    member_labels: dict[str, str],
    settings: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """member_days 来自 Store.member_checkin_days：合计含已退出的队员，名单只列当前队员。"""
    labels = team.get("member_labels") or {}
    members = []
    for qq in team.get("members", []):
        label = str(member_labels.get(qq) or labels.get(qq) or qq)
        members.append({"label": label, "initial": label[:1], "days": member_days.get(qq, 0)})
    return cards.CONGRATS_TEMPLATES[card_theme(settings)], {
        "team_name": team.get("name") or "超核小队",
        "date_label": date_label(today),
        "points": points,
        "top_tier": max(tiers_reached(points), default=0),
        "tiers": tier_tiles(points),
        "monthly_checkins": sum(member_days.values()),
        "members": members,
    }


def all_done_text(team_name: str, total: int, member_count: int) -> str:
    return f"{REMINDER_MARKER}{team_name} 今天全员已签到，本月已签到 {total} 人次（共 {member_count} 人）"
