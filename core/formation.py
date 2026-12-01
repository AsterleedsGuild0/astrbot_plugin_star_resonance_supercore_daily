"""官方组队状态与只读展示；成员对应不代表小队已经开队。"""

TEAM_TASKS = frozenset({"daily_checkin", "paid_checkin", "team_gift", "team_point_tiers"})


def snapshot(team: dict, member_count: int, maximum: int) -> dict:
    limit = team.get("limit_mate", maximum)
    current = team.get("current_mate", member_count)
    confirm = team.get("confirm")
    valid = (
        type(limit) is int and 1 <= limit <= maximum
        and type(current) is int and current == member_count and current <= limit
    )
    if not valid:
        state = "unknown"
    elif current < limit:
        state = "collecting"
    elif type(confirm) is not int or confirm not in (0, 1):
        state = "unknown"
    else:
        state = "ready" if confirm == 1 else "awaiting_confirmation"
    return {
        "formation_state": state,
        "current_mate": member_count,
        "limit_mate": limit if type(limit) is int and 1 <= limit <= maximum else maximum,
        "confirmed": type(confirm) is int and confirm == 1,
    }


def ready(team: dict) -> bool:
    return team.get("server_team_id") is None or team.get("formation_state") == "ready"


def label(team: dict) -> str:
    state = team.get("formation_state")
    if state == "collecting":
        return f"集结中 {team.get('current_mate', 0)}/{team.get('limit_mate', 5)}"
    if state == "awaiting_confirmation":
        return "已满员，等待队长开队"
    if state == "ready":
        return "已确认开队"
    return "开队状态待确认"
