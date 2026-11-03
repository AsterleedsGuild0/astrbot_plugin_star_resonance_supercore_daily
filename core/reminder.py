"""提醒内容与卡片数据的纯函数。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from . import cards, rewards, timeutil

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
    return [value for value in rewards.TIER_VALUES if points >= value]


def member_rows(
    team: dict[str, Any],
    done_map: dict[str, dict[str, Any]],
    server_done: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    labels = team.get("member_labels") or {}
    rows: list[dict[str, Any]] = []
    activity = team.get("activity_members") or {}
    if team.get("server_team_id"):
        order = [key for key in team.get("activity_order", []) if key in activity]
        order.extend(key for key in activity if key not in order)
        ordered = sorted(
            (activity[key] for key in order),
            key=lambda member: not member.get("leader"),
        )
    else:
        ordered = [
            {"reminder_qq": qq, "name": labels.get(qq) or "队员"}
            for qq in team.get("members", [])
        ]
    for number, member in enumerate(ordered, 1):
        qq = member.get("reminder_qq")
        manual = done_map.get(qq)
        server = (server_done or {}).get(qq)
        done = bool(manual or server)
        source = (server or {}).get("source") or (manual or {}).get("source") or ""
        gift = (team.get("gift_states") or {}).get(member.get("member_id"), {})
        rows.append(
            {
                "qq": qq,
                "label": member.get("name") or "队员",
                "activity_avatar": member.get("avatar") or "",
                "group_avatar": "",
                "group_label": (labels.get(qq) or "群成员") if qq else "",
                "leader": bool(member.get("leader")),
                "member_id": member.get("member_id"),
                "number": number,
                "mapped": bool(qq),
                "mapping_source": member.get("mapping_source"),
                "reminder_enabled": bool(qq and qq in team.get("members", [])),
                "points": member.get("points") if team.get("server_team_id") else None,
                "gift_status": gift.get("status", "unknown"),
                "reward_claims": gift.get("rewards") or {},
                "done": done,
                "source": source,
                "source_label": "自动"
                if source == "auto"
                else ("服务器" if source == "server" else "手动"),
            }
        )
    return rows


def pending_members(rows: list[dict[str, Any]]) -> list[str]:
    return [row["qq"] for row in rows if row.get("qq") and row.get("reminder_enabled", True) and not row["done"]]


def tier_hint(points: int) -> str | None:
    reached = tiers_reached(points)
    if not reached:
        return None
    return f"已达到 {max(reached)} 分档，记得在活动页领取档位礼包"


def tier_tiles(points: int) -> list[dict[str, Any]]:
    """Shared official rewards; personal claim state is never inferred from points."""
    return rewards.tier_metadata(points, embedded=True)


def date_label(today: str) -> str:
    try:
        current = datetime.strptime(today, "%Y-%m-%d")
    except (TypeError, ValueError):
        return today
    return f"{current.month}月{current.day}日"


def sync_note(team: dict[str, Any]) -> str:
    """明确区分服务器快照与手动累计，并保留最后成功同步时间。"""
    if team.get("server_team_id"):
        try:
            at = datetime.fromisoformat(team.get("synced_at") or "")
        except ValueError:
            at = None
        stamp = f"{at.astimezone(timeutil.TZ):%m月%d日 %H:%M}" if at else "尚无成功同步"
        return f"活动服务器 · 最近同步 {stamp}（北京时间）；今日已签为手动标记，不影响服务器积分"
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
        if rows and not team.get("server_team_id") and timeutil.is_active(now, start, end)
        else None
    )
    members = []
    for row in rows:
        qq = row.get("qq")
        group_label = (
            str(member_labels.get(qq) or row.get("group_label") or "群成员")
            if qq
            else ""
        )
        label = str(row.get("label") or "队员") if team.get("server_team_id") else str(member_labels.get(qq) or row.get("label") or "队员")
        source = row.get("source")
        claims = row.get("reward_claims") or {}
        claimed = [
            str(tier)
            for tier in rewards.TIER_VALUES
            if claims.get(str(tier)) == "claimed"
        ]
        known = [
            str(tier)
            for tier in rewards.TIER_VALUES
            if claims.get(str(tier)) in {"claimed", "unclaimed"}
        ]
        claim_note = (
            f"本人已领取 {' / '.join(claimed)} 分档"
            if claimed
            else ("本人已领取：无" if known else "本人领取状态未知")
        )
        if 0 < len(known) < len(rewards.TIER_VALUES):
            claim_note += "；其余状态未知"
        members.append(
            {
                **row,
                "label": label,
                "initial": label[:1],
                "group_label": group_label,
                "group_initial": group_label[:1],
                "group_avatar": row.get("group_avatar")
                or (f"https://q1.qlogo.cn/g?b=qq&nk={qq}&s=100" if qq else ""),
                "gift_label": {
                    "unopened": "未开放",
                    "pending": "待领取",
                    "claimed": "已领取",
                }.get(row.get("gift_status"), "未知"),
                "claim_note": claim_note,
                "source_note": row.get("source_label")
                if source and source != "manual"
                else "",
            }
        )
    next_tier = next((tier for tier in rewards.TIER_VALUES if points < tier), None)
    caption = f"下一档 {next_tier} 分，还差 {next_tier - points} 分" if next_tier else "已达到全部档位"
    projection = ""
    if projected is not None:
        projection = f"全勤到活动结束约 {projected} 分"
        reachable = max(tiers_reached(projected), default=0)
        if reachable > max(tiers_reached(points), default=0):
            projection += f"，可达 {reachable} 分档"
    if team.get("server_team_id"):
        roster_title = "活动队员 · 今日手动标记"
    elif not rows:
        roster_title = "今日签到"
    elif pending:
        roster_title = f"今天还差 {pending} 人"
    else:
        roster_title = "今天全员已签"
    tiers = tier_tiles(points)
    return cards.STATUS_TEMPLATES[card_theme(settings)], {
        "team_name": team.get("name") or "超核小队",
        "date_label": date_label(today),
        "day_index": day_index(team.get("formed_on", ""), today),
        "members": members,
        "roster_title": roster_title,
        "done": sum(bool(row.get("done")) for row in rows),
        "total": len(rows),
        "server_mode": bool(team.get("server_team_id")),
        "points": points,
        "reward_groups": rewards.group_tiers(tiers),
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
    rows = member_rows(team, {})
    _, status = compose_status_card(
        team=team,
        now=timeutil.now(),
        rows=rows,
        member_labels=member_labels,
        points=points,
        settings=settings,
        notes=[],
    )
    members = [{**row, "days": member_days.get(row.get("qq"), 0)} for row in status["members"]]
    return cards.CONGRATS_TEMPLATES[card_theme(settings)], {
        "team_name": team.get("name") or "超核小队",
        "date_label": date_label(today),
        "points": points,
        "top_tier": max(tiers_reached(points), default=0),
        "reward_groups": status["reward_groups"],
        "monthly_checkins": sum(member_days.values()),
        "members": members,
        "server_mode": bool(team.get("server_team_id")),
        "source_note": sync_note(team),
    }


def all_done_text(team_name: str, total: int, member_count: int) -> str:
    return f"{REMINDER_MARKER}{team_name} 今天全员已签到，本月已签到 {total} 人次（共 {member_count} 人）"
