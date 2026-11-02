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


def compose_status_card(
    *,
    team: dict[str, Any],
    today: str,
    rows: list[dict[str, Any]],
    member_labels: dict[str, str],
    points: int,
    settings: dict[str, Any],
    source_label: str,
    notes: list[str],
) -> tuple[str, dict[str, Any]]:
    end = settings.get("activity_end") or ""
    left = remaining_days(end, today)
    projected = points + left * len(team.get("members", []))
    members = [
        {
            **row,
            "label": member_labels.get(row["qq"]) or row.get("label") or row["qq"],
            "source_label": row.get("source_label")
            or ("服务器" if row.get("source") == "server" else "手动"),
        }
        for row in rows
    ]
    return cards.STATUS_TEMPLATE, {
        "team_name": team.get("name") or "超核小队",
        "date": today,
        "day_index": day_index(team.get("formed_on", ""), today),
        "members": members,
        "points": points,
        "tiers": cards.TIER_VALUES,
        "days_left": left,
        "projected": projected,
        "source_label": source_label,
        "notes": notes,
    }


def compose_congrats_card(
    *, team: dict[str, Any], today: str, points: int, monthly_checkins: int
) -> tuple[str, dict[str, Any]]:
    return cards.CONGRATS_TEMPLATE, {
        "team_name": team.get("name") or "超核小队",
        "date": today,
        "points": points,
        "tiers": cards.TIER_VALUES,
        "monthly_checkins": monthly_checkins,
    }


def all_done_text(team_name: str, total: int, member_count: int) -> str:
    return f"{REMINDER_MARKER}{team_name} 今天全员已签到，本月已签到 {total} 人次（共 {member_count} 人）"
