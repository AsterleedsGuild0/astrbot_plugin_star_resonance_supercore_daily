"""提醒内容与卡片数据的纯函数。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import cards, claims, notify, rewards, timeutil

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
    *,
    today: str | None = None,
    credential_owners: set[str] | None = None,
    usable_credential_owners: set[str] | None = None,
    baseline: dict[str, int] | None = None,
    points_dropped: set[str] | None = None,
) -> list[dict[str, Any]]:
    labels = team.get("member_labels") or {}
    rows: list[dict[str, Any]] = []
    activity = team.get("activity_members") or {}
    today = today or timeutil.today()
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
        gift = (team.get("gift_states") or {}).get(member.get("member_id"), {})
        uid = member.get("uid") or ""
        has_cred = (
            uid in credential_owners
            if credential_owners is not None
            else bool(
                gift.get("checked_at")
                or gift.get("status") in {"claimed", "pending"}
                or any(
                    v in {"claimed", "unclaimed"}
                    for v in (gift.get("rewards") or {}).values()
                )
            )
        )
        has_usable_cred = (
            uid in usable_credential_owners
            if usable_credential_owners is not None
            else (
                has_cred
                and bool(
                    gift.get("credential_revision")
                    or (
                        credential_owners is None
                        and str(gift.get("checked_at") or "")[:10] == today
                        and gift.get("checkin") in {"done", "pending"}
                    )
                )
            )
        )
        if team.get("server_team_id"):
            checkin = (
                gift.get("checkin")
                if str(gift.get("checked_at") or "")[:10] == today
                else "unknown"
            )
            if checkin in {"done", "pending"}:
                source = "server"
                source_label = "官方记录"
            else:
                manual = done_map.get(qq) if qq else None
                if isinstance(manual, dict) and manual.get("source") in {"self", "admin"}:
                    checkin = "done"
                    source = manual["source"]
                    source_label = "管理员确认" if source == "admin" else "本人确认"
                else:
                    checkin = "unknown"
                    source = ""
                    synced_today = str(team.get("synced_at") or "")[:10] == today
                    member_id = member.get("member_id")
                    pts = member.get("points")
                    if (
                        synced_today
                        and baseline is not None
                        and member_id in baseline
                        and pts is not None
                    ):
                        delta = int(pts) - int(baseline[member_id])
                        if points_dropped and str(member_id) in points_dropped:
                            source_label = "积分异常"
                        elif delta in {0, 1, 2, 3}:
                            checkin = "done" if delta in {1, 3} else "pending"
                            source = "delta"
                            source_label = "积分推算"
                        else:
                            source_label = "积分异常"
                    elif has_usable_cred:
                        source_label = "查询失败"
                    elif has_cred or uid in (team.get("pending_invalid_owners") or []):
                        source_label = "凭证失效"
                    elif not synced_today:
                        source_label = "今日未同步"
                    elif baseline is None or member_id not in baseline:
                        source_label = "今日无基准"
                    else:
                        source_label = "积分异常"
            done = checkin == "done"
        else:
            manual = done_map.get(qq)
            server = (server_done or {}).get(qq)
            done = bool(manual or server)
            source = (server or {}).get("source") or (manual or {}).get("source") or ""
            checkin = "done" if done else "pending"
            source_label = (
                "自动"
                if source == "auto"
                else (
                    "服务器"
                    if source == "server"
                    else "未知"
                    if checkin == "unknown"
                    else "手动"
                )
            )
        rows.append(
            {
                "qq": qq,
                "uid": uid,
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
                "has_credential": has_cred,
                "has_usable_credential": has_usable_cred,
                "gift_status": gift.get("status", "unknown"),
                "reward_claims": gift.get("rewards") or {},
                "done": done,
                "checkin_status": checkin,
                "source": source,
                "source_label": source_label,
            }
        )
    return rows


def pending_members(rows: list[dict[str, Any]]) -> list[str]:
    return [
        row["qq"]
        for row in rows
        if row.get("qq")
        and row.get("reminder_enabled", True)
        and row.get("checkin_status", "done" if row["done"] else "pending") == "pending"
    ]


def reminder_queue(team: dict[str, Any]) -> set[str]:
    """已对应且未主动退出提醒队列的 QQ。"""
    opted_out = {str(qq) for qq in team.get("opted_out") or []}
    return {qq for qq in notify.team_people(team) if qq not in opted_out}


def mention_skip_reason(
    team: dict[str, Any],
    qq: str | None,
    *,
    now_dt: datetime,
    group_id: str | None = None,
    queue: set[str] | None = None,
    user_prefs: dict[str, Any] | None = None,
    respect_windows: bool = True,
    holidays_dir: Path | None = None,
) -> str:
    """判断某成员在指定群、指定时刻不被 @ 的原因标签；会被 @（或无对应 QQ）时返回空字符串。

    优先级（从高到低）：已退出提醒 > 不在本群提醒 > 不在提醒时段 > 工作时间免打扰。
    与实际 @ 过滤共用同一套函数，保证卡片标签与实际 @ 行为一致。
    """
    target = str(qq or "").strip()
    if not target:
        return ""
    active_queue = reminder_queue(team) if queue is None else queue
    if target not in active_queue:
        return "已退出提醒"
    platform_id = str(team.get("platform_id") or "")
    target_group = str(
        group_id if group_id is not None else (team.get("group_id") or "")
    )
    stored_groups = (
        user_prefs.get("notify_groups")
        if isinstance(user_prefs, dict)
        else None
    )
    if not platform_id and not target_group:
        cleaned = notify.clean_groups(stored_groups)
        subscribed = (
            target in (team.get("members") or [])
            if cleaned is None
            else bool(cleaned)
        )
    else:
        subscribed = notify.subscribes_to(
            team, target, stored_groups, platform_id, target_group
        )
    if not subscribed:
        return "不在本群提醒"
    if respect_windows:
        return timeutil.mention_block_reason(
            now_dt, user_prefs, holidays_dir=holidays_dir
        )
    return ""


def _lookup_member_prefs(
    user_prefs: dict[str, dict[str, Any]] | Callable[[str], dict[str, Any]] | None,
    key: str | None,
    row: dict[str, Any],
) -> dict[str, Any] | None:
    target = str(key or "").strip()
    prefs: dict[str, Any] | None = None
    if target:
        if callable(user_prefs):
            prefs = user_prefs(target)
        elif isinstance(user_prefs, dict):
            prefs = user_prefs.get(target)
    merged = dict(prefs) if isinstance(prefs, dict) else {}
    for field in (
        "reminder_windows",
        "workday_dnd",
        "notify_groups",
        "supercore_status",
    ):
        if field in row:
            merged[field] = row[field]
    return merged if merged else None



def tier_tiles(points: int) -> list[dict[str, Any]]:
    """Shared official rewards; personal claim state is never inferred from points."""
    return rewards.tier_metadata(points, embedded=True)


def gift_tiles() -> list[dict[str, Any]]:
    """Shared formation gift artwork and quantities."""
    return rewards.gift_metadata(embedded=True)
def _claimer_entry(member: dict[str, Any], state: str) -> dict[str, Any]:
    mapped = bool(member.get("mapped"))
    group_label = str(member.get("group_label") or "群成员")
    label = str(member.get("label") or "队员")
    name = group_label if mapped else label
    qq = member.get("qq")
    group_avatar = member.get("group_avatar") or (
        f"https://q1.qlogo.cn/g?b=qq&nk={qq}&s=100" if qq else ""
    )
    avatar = group_avatar if mapped else (member.get("activity_avatar") or "")
    return {
        "member_id": member.get("member_id"),
        "name": name,
        "initial": name[:1] or "?",
        "avatar": avatar,
        "state": state,
    }


def build_reward_claimers(
    members: list[dict[str, Any]],
    points: int,
    *,
    gift_opened: bool,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Build shared claimed / unclaimed avatar lists for formation gift and tiers."""
    eligible_members = [m for m in members if m.get("has_credential")]
    gift_claimed = [
        _claimer_entry(m, "claimed")
        for m in eligible_members
        if m.get("gift_status") == "claimed"
    ]
    gift_unclaimed = (
        [
            _claimer_entry(m, "unclaimed")
            for m in eligible_members
            if m.get("gift_status") == "pending"
        ]
        if gift_opened
        else []
    )
    gift_claimers = gift_claimed + gift_unclaimed
    tier_claimers: dict[str, list[dict[str, Any]]] = {}
    for tier in rewards.TIER_VALUES:
        key = str(tier)
        claimed = [
            _claimer_entry(m, "claimed")
            for m in eligible_members
            if (m.get("reward_claims") or {}).get(key) == "claimed"
        ]
        unclaimed = (
            [
                _claimer_entry(m, "unclaimed")
                for m in eligible_members
                if (m.get("reward_claims") or {}).get(key) == "unclaimed"
            ]
            if points >= tier
            else []
        )
        tier_claimers[key] = claimed + unclaimed
    return gift_claimers, tier_claimers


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
        return f"活动服务器 · 最近同步 {stamp}（北京时间）"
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


def _format_supercore_claimed_text(
    sc_status: str,
    row: dict[str, Any],
    supercore_rewards_today: dict[str, dict[str, Any]] | None,
) -> str:
    if sc_status != "supercore":
        return ""
    if "supercore_rewards_text" in row:
        return str(row.get("supercore_rewards_text") or "")
    owner_map: dict[str, Any] = {}
    if isinstance(row.get("supercore_rewards"), dict):
        owner_map = row["supercore_rewards"]
    elif isinstance(supercore_rewards_today, dict):
        for key in (row.get("uid"), row.get("qq")):
            if key and str(key) in supercore_rewards_today:
                cand = supercore_rewards_today[str(key)]
                if isinstance(cand, dict):
                    owner_map = cand
                    break
    if not owner_map:
        return ""
    labels: list[str] = []
    for task in claims.SUPERCORE_REWARD_TASKS:
        tid = task["id"]
        entry = owner_map.get(tid)
        status = (
            entry.get("status")
            if isinstance(entry, dict)
            else entry
            if isinstance(entry, str)
            else None
        )
        if status in {"claimed", "already"}:
            labels.append(f"{task['label']}✓")
    return " ".join(labels)


def compose_status_card(
    *,
    team: dict[str, Any],
    now: datetime,
    rows: list[dict[str, Any]],
    member_labels: dict[str, str],
    points: int,
    settings: dict[str, Any],
    notes: list[str],
    baseline_early: bool = False,
    group_id: str | None = None,
    queue: set[str] | None = None,
    user_prefs: dict[str, dict[str, Any]] | Callable[[str], dict[str, Any]] | None = None,
    supercore_rewards_today: dict[str, dict[str, Any]] | None = None,
    holidays_dir: Path | None = None,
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
    active_queue = reminder_queue(team) if queue is None else queue
    members = []
    for row in rows:
        qq = row.get("qq")
        uid = row.get("uid")
        group_label = (
            str(member_labels.get(qq) or row.get("group_label") or "群成员")
            if qq
            else ""
        )
        label = str(row.get("label") or "队员") if team.get("server_team_id") else str(member_labels.get(qq) or row.get("label") or "队员")
        source = row.get("source")
        checkin = row.get("checkin_status", "done" if row.get("done") else "pending")
        qq_prefs = _lookup_member_prefs(user_prefs, str(qq) if qq else None, row)
        uid_prefs = _lookup_member_prefs(user_prefs, str(uid) if uid else None, row)
        sc_status = str(row.get("supercore_status") or "").strip()
        if sc_status not in ("supercore", "non_supercore"):
            for candidate_prefs in (uid_prefs, qq_prefs):
                cand = str((candidate_prefs or {}).get("supercore_status") or "").strip()
                if cand in ("supercore", "non_supercore"):
                    sc_status = cand
                    break
            else:
                sc_status = "unknown"
        if "skip_reason" in row:
            skip_reason = str(row.get("skip_reason") or "")
        elif qq and checkin == "pending":
            row_queue = active_queue
            if (
                row.get("reminder_enabled") is False
                and str(qq) not in (team.get("members") or [])
                and (qq_prefs or {}).get("notify_groups") is None
                and not team.get("platform_id")
            ):
                row_queue = active_queue - {str(qq)}
            skip_reason = mention_skip_reason(
                team,
                str(qq),
                now_dt=now,
                group_id=group_id,
                queue=row_queue,
                user_prefs=qq_prefs,
                holidays_dir=holidays_dir,
            )
        else:
            skip_reason = ""
        members.append(
            {
                **row,
                "label": label,
                "initial": label[:1],
                "group_label": group_label,
                "group_initial": group_label[:1],
                "group_avatar": row.get("group_avatar")
                or (f"https://q1.qlogo.cn/g?b=qq&nk={qq}&s=100" if qq else ""),
                "supercore_status": sc_status,
                "supercore_rewards_text": _format_supercore_claimed_text(
                    sc_status, row, supercore_rewards_today
                ),
                "skip_reason": skip_reason,
                "source_note": (
                    row.get("source_label") or ""
                    if team.get("server_team_id")
                    else (
                        row.get("source_label")
                        if source and source != "manual"
                        else ""
                    )
                ),
            }
        )
    goal_points = (
        int(team.get("goal_points") or 100)
        if team.get("goal_points") in rewards.TIER_VALUES
        else 100
    )
    goal_reached = points >= goal_points
    next_tier = next((tier for tier in rewards.TIER_VALUES if points < tier), None)
    caption = (
        f"下一档 {next_tier} 分，还差 {next_tier - points} 分"
        if next_tier
        else "已达到全部档位"
    )
    goal_caption = (
        f"目标 {goal_points} 分（已达标）"
        if goal_reached
        else f"目标 {goal_points} 分（差 {goal_points - points} 分）"
    )
    projection = ""
    if projected is not None:
        projection = f"全勤到活动结束约 {projected} 分"
        reachable = max(tiers_reached(projected), default=0)
        if reachable > max(tiers_reached(points), default=0):
            projection += f"，可达 {reachable} 分档"
    all_done = bool(rows) and all(bool(row.get("done")) for row in rows)
    if all_done:
        roster_title = "队员"
    elif team.get("server_team_id") or not rows:
        roster_title = "今日签到"
    elif pending:
        roster_title = f"今天还差 {pending} 人"
    else:
        roster_title = "今日签到"
    tiers = tier_tiles(points)
    gifts = gift_tiles()
    if team.get("server_team_id"):
        gift_claimers, tier_claimers = build_reward_claimers(
            members, points, gift_opened=now.day >= 8
        )
    else:
        gift_claimers, tier_claimers = [], {}
    for tier in tiers:
        tier["claimers"] = tier_claimers.get(str(tier["value"]), [])
    source_text = sync_note(team)
    if baseline_early and any(m.get("source") == "delta" for m in members):
        source_text += " · 基准可能偏早"
    return cards.STATUS_TEMPLATES[card_theme(settings)], {
        "team_name": team.get("name") or "超核小队",
        "date_label": date_label(today),
        "day_index": day_index(team.get("formed_on", ""), today),
        "members": members,
        "roster_title": roster_title,
        "done": sum(bool(row.get("done")) for row in rows),
        "total": len(rows),
        "all_done": all_done,
        "server_mode": bool(team.get("server_team_id")),
        "points": points,
        "goal_points": goal_points,
        "goal_reached": goal_reached,
        "gifts": gifts,
        "gift_claimers": gift_claimers,
        "tiers": tiers,
        "goal_caption": goal_caption,
        "caption": caption,
        "projection": projection,
        "source_note": source_text,
        "baseline_early": bool(
            baseline_early and any(m.get("source") == "delta" for m in members)
        ),
        "notes": notes,
    }


def compose_tier_congrats_card(
    *,
    team: dict[str, Any],
    now: datetime,
    rows: list[dict[str, Any]],
    member_labels: dict[str, str],
    points: int,
    crossed_tiers: list[int],
    settings: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """Render a milestone congratulations card when crossing one or more tiers."""
    _, status = compose_status_card(
        team=team,
        now=now,
        rows=rows,
        member_labels=member_labels,
        points=points,
        settings=settings,
        notes=[],
    )
    ordered = sorted(int(t) for t in crossed_tiers if int(t) in rewards.TIER_VALUES)
    if not ordered:
        ordered = [max(tiers_reached(points), default=10)]
    crossed_label = f"{' / '.join(str(t) for t in ordered)} 分档"
    return cards.TIER_CONGRATS_TEMPLATES[card_theme(settings)], {
        "team_name": status["team_name"],
        "date_label": status["date_label"],
        "points": points,
        "goal_points": status["goal_points"],
        "goal_reached": status["goal_reached"],
        "crossed_tiers": ordered,
        "crossed_label": crossed_label,
        "top_crossed": max(ordered),
        "goal_caption": status["goal_caption"],
        "caption": status["caption"],
        "gifts": status["gifts"],
        "gift_claimers": status["gift_claimers"],
        "tiers": status["tiers"],
        "members": status["members"],
        "server_mode": status["server_mode"],
        "source_note": status["source_note"],
    }


def compose_monthly_summary_card(
    *,
    team: dict[str, Any],
    today: str,
    points: int,
    member_days: dict[str, int],
    member_labels: dict[str, str],
    settings: dict[str, Any],
    credential_owners: set[str] | None = None,
    usable_credential_owners: set[str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Render the end-of-month summary card at 12:00 on the activity end day."""
    rows = member_rows(
        team,
        {},
        today=today,
        credential_owners=credential_owners,
        usable_credential_owners=usable_credential_owners,
    )
    try:
        now_dt = datetime.strptime(today, "%Y-%m-%d").replace(
            hour=12, tzinfo=timeutil.TZ
        )
    except (TypeError, ValueError):
        now_dt = timeutil.now()
    _, status = compose_status_card(
        team=team,
        now=now_dt,
        rows=rows,
        member_labels=member_labels,
        points=points,
        settings=settings,
        notes=[],
    )
    members = [
        {
            **row,
            "days": member_days.get(
                row.get("member_id") if team.get("server_team_id") else row.get("qq"),
                0,
            ),
        }
        for row in status["members"]
    ]
    reached = tiers_reached(points)
    tiers_reached_label = (
        f"已达成 {' / '.join(str(t) for t in reached)} 分档"
        if reached
        else "尚未达成积分档位"
    )
    return cards.MONTHLY_SUMMARY_TEMPLATES[card_theme(settings)], {
        "team_name": team.get("name") or "超核小队",
        "date_label": date_label(today),
        "points": points,
        "goal_points": status["goal_points"],
        "goal_reached": status["goal_reached"],
        "top_tier": max(reached, default=0),
        "tiers_reached": reached,
        "tiers_reached_label": tiers_reached_label,
        "gifts": status["gifts"],
        "gift_claimers": status["gift_claimers"],
        "tiers": status["tiers"],
        "monthly_checkins": sum(member_days.values()),
        "members": members,
        "server_mode": bool(team.get("server_team_id")),
        "source_note": sync_note(team),
    }


def all_done_text(
    team_name: str, total: int = 0, member_count: int = 0, *, verified: bool = False
) -> str:
    return f"{REMINDER_MARKER}{team_name}\n今日全员已签，今天不再催签。"


def compose_help_card(
    *,
    groups: list[dict[str, Any]],
    settings: dict[str, Any],
    is_private: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Render the help card for bound groups or private chats."""
    subtitle = (
        "私聊指令指南 · 星痕共鸣集结助力"
        if is_private
        else "群聊指令指南 · 星痕共鸣集结助力"
    )
    enabled = settings.get(
        "private_login_enabled" if is_private else "group_login_enabled", True
    )
    foot_note = (
        "删除凭证需二次确认；设置链接需 Bot 管理员权限。"
        if enabled
        else "本场景的扫码登录与凭证删除已关闭；设置链接需 Bot 管理员权限。"
    )
    return cards.HELP_TEMPLATES[card_theme(settings)], {
        "title": "超核指令帮助",
        "subtitle": subtitle,
        "groups": groups,
        "foot_note": foot_note,
    }


def compose_link_missing_card(
    *,
    settings: dict[str, Any],
    command_hint: str,
    reset_time: str = "",
) -> tuple[str, dict[str, Any]]:
    """Render the private reminder sent to Bot admins when the activity URL is unset."""
    detail = "本期超核活动链接尚未设置，提醒、自动签到与奖励领取都不会执行。"
    if reset_time:
        detail += f"每月最后一天 {reset_time} 会自动删除小队登记并清空活动链接，不影响游戏内队伍。"
    return cards.LINK_MISSING_TEMPLATES[card_theme(settings)], {
        "title": "活动链接待设置",
        "subtitle": "星痕共鸣 · 超核小队",
        "headline": "本期活动链接为空",
        "detail": detail,
        "steps": [
            {
                "usage": command_hint,
                "summary": "在群聊或私聊 Bot 发送，设置后立即恢复全部定时任务。",
            },
            {
                "usage": "管理页面 · 每月活动网址",
                "summary": "也可以打开插件管理页面填写活动链接，效果相同。",
            },
        ],
        "foot_note": "本提醒每天按设置时刻检查一次，地址设置后不再发送。",
    }
