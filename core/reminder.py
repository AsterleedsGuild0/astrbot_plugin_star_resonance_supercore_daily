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


SCALE_STOPS = [0, *cards.TIER_VALUES]


def scale_position(value: float) -> float:
    """积分在刻度尺上的位置：0、10、50、100、200、300 之间各占等宽一段。"""
    segments = len(SCALE_STOPS) - 1
    for index in range(segments):
        low, high = SCALE_STOPS[index], SCALE_STOPS[index + 1]
        if value <= high:
            return (index + (max(0, value) - low) / (high - low)) / segments
    return 1.0


def scale_geometry(points: int, projected: int | None, width: int = 670, pad: int = 16) -> dict[str, Any]:
    """刻度尺的 SVG 坐标；模板只负责绘制。"""
    span = width - pad * 2
    segments = len(SCALE_STOPS) - 1

    def x(value: float) -> float:
        return round(pad + scale_position(value) * span, 1)

    current = x(points)
    target = x(projected) if projected is not None else None
    return {
        "width": width,
        "start": pad,
        "end": width - pad,
        "current": current,
        # 预计段太短会和当前位置重叠，不画。
        "projected": target if target is not None and target - current > 12 else None,
        "minor": [round(pad + (index + step / 5) / segments * span, 1) for index in range(segments) for step in range(1, 5)],
        "ticks": [{"x": x(value), "label": value, "reached": value > 0 and points >= value} for value in SCALE_STOPS],
    }


def date_label(today: str) -> str:
    try:
        current = datetime.strptime(today, "%Y-%m-%d")
    except (TypeError, ValueError):
        return today
    return f"{current.month}月{current.day}日"


def compose_status_card(
    *,
    team: dict[str, Any],
    now: datetime,
    rows: list[dict[str, Any]],
    member_labels: dict[str, str],
    points: int,
    settings: dict[str, Any],
    source_label: str,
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
        members.append({**row, "label": label, "initial": label[:1]})
    next_tier = next((tier for tier in cards.TIER_VALUES if points < tier), None)
    caption = f"下一档 {next_tier} 分，还差 {next_tier - points} 分" if next_tier else "已达到全部档位"
    if projected is not None:
        caption += f" · 全勤到活动结束约 {projected} 分"
    return cards.STATUS_TEMPLATE, {
        "team_name": team.get("name") or "超核小队",
        "date_label": date_label(today),
        "day_index": day_index(team.get("formed_on", ""), today),
        "members": members,
        "done": len(rows) - pending,
        "total": len(rows),
        "points": points,
        "projected": projected,
        "scale": scale_geometry(points, projected),
        "caption": caption,
        "source_label": source_label,
        "notes": notes,
    }


def compose_congrats_card(
    *,
    team: dict[str, Any],
    today: str,
    points: int,
    member_days: dict[str, int],
    member_labels: dict[str, str],
) -> tuple[str, dict[str, Any]]:
    """member_days 来自 Store.member_checkin_days：合计含已退出的队员，名单只列当前队员。"""
    labels = team.get("member_labels") or {}
    members = []
    for qq in team.get("members", []):
        label = str(member_labels.get(qq) or labels.get(qq) or qq)
        members.append({"label": label, "initial": label[:1], "days": member_days.get(qq, 0)})
    return cards.CONGRATS_TEMPLATE, {
        "team_name": team.get("name") or "超核小队",
        "date_label": date_label(today),
        "points": points,
        "top_tier": max(tiers_reached(points), default=0),
        "scale": scale_geometry(points, None),
        "monthly_checkins": sum(member_days.values()),
        "members": members,
    }


def all_done_text(team_name: str, total: int, member_count: int) -> str:
    return f"{REMINDER_MARKER}{team_name} 今天全员已签到，本月已签到 {total} 人次（共 {member_count} 人）"
