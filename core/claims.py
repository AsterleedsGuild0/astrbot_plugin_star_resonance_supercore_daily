"""Daily sign-in claim outcomes and safe, user-facing result text."""

from __future__ import annotations

import json

# Panel multi-task catalogue. `keys` are semantic flow keys; the actual numbers
# come from the parsed activity page, so the panel and the scheduled jobs share
# one mapping without any built-in ids. Order here is display order only: the
# panel executes tasks in the order the administrator selects them.
# daily_task sends the share precondition first, then the daily task gift.
# team_gift and team_point_tiers are conditional: the service checks the 8th-day
# gate and the reached-tier set before sending anything (see reward_targets).
PANEL_TASKS = (
    {"id": "daily_checkin", "label": "每日签到", "keys": ("daily_checkin",), "note": "默认"},
    {
        "id": "paid_checkin",
        "label": "消费签到",
        "keys": ("paid_checkin",),
        "note": "当天消费满 10 元才可领",
    },
    {
        "id": "daily_login_reward",
        "label": "每日登录礼",
        "keys": ("daily_login_reward",),
        "note": "超核专属",
    },
    {
        "id": "daily_task",
        "label": "每日分享礼",
        "keys": ("share_daily_task", "claim_daily_task"),
        "note": "超核专属，先分享再领取",
    },
    {
        "id": "login_streak_reward",
        "label": "累登礼",
        "keys": ("login_streak_7", "login_streak_15", "login_streak_28"),
        "note": "超核专属",
    },
    {
        "id": "daily_spend_reward",
        "label": "每日消费礼",
        "keys": ("daily_spend_reward",),
        "note": "超核专属",
    },
    {
        "id": "spend_streak_reward",
        "label": "累充礼",
        "keys": (
            "spend_198", "spend_328", "spend_648",
            "spend_1280", "spend_1980", "spend_3280",
        ),
        "note": "超核专属",
    },
    {
        "id": "team_gift",
        "label": "小队成行礼",
        "keys": ("team_gift",),
        "note": "每月 8 日开放后才会领取",
    },
    {
        "id": "team_point_tiers",
        "label": "小队积分档位奖励",
        "keys": (
            "team_points_10", "team_points_50", "team_points_100",
            "team_points_200", "team_points_300",
        ),
        "note": "只领小队积分已达成的档位",
    },
)
DEFAULT_PANEL_TASKS = ("daily_checkin",)
# Team rewards and personal claims share this ordered reward selection.
AUTOMATIC_REWARD_TASKS = ("team_gift", "team_point_tiers")
# Personal claims run daily check-in and automatic team rewards; paid check-in
# is opt-in per owner and only runs at fallback (or the day's last claim slot).
AUTOMATIC_CLAIM_TASKS = (
    "daily_checkin", "paid_checkin", *AUTOMATIC_REWARD_TASKS,
)
PANEL_TASK_IDS = tuple(task["id"] for task in PANEL_TASKS)
# 需要按本期小队的开放日 / 已达档位再筛一遍的任务：编号齐全也不代表能发请求。
CONDITIONAL_PANEL_TASKS = frozenset(AUTOMATIC_REWARD_TASKS)

DEFAULT_SUPERCORE_REWARD_TIME = "global"

SUPERCORE_REWARD_TASKS = (
    {
        "id": "daily_login_reward",
        "label": "每日登录礼",
        "keys": ("daily_login_reward",),
        "default_time": DEFAULT_SUPERCORE_REWARD_TIME,
    },
    {
        "id": "daily_task",
        "label": "每日分享礼",
        "keys": ("share_daily_task", "claim_daily_task"),
        "default_time": DEFAULT_SUPERCORE_REWARD_TIME,
    },
    {
        "id": "login_streak_reward",
        "label": "累登礼",
        "keys": ("login_streak_7", "login_streak_15", "login_streak_28"),
        "default_time": DEFAULT_SUPERCORE_REWARD_TIME,
    },
    {
        "id": "daily_spend_reward",
        "label": "每日消费礼",
        "keys": ("daily_spend_reward",),
        "default_time": "",
    },
    {
        "id": "spend_streak_reward",
        "label": "累充礼",
        "keys": (
            "spend_198", "spend_328", "spend_648",
            "spend_1280", "spend_1980", "spend_3280",
        ),
        "default_time": "",
    },
)
SUPERCORE_REWARD_TASK_IDS = tuple(task["id"] for task in SUPERCORE_REWARD_TASKS)
SUPERCORE_REWARD_DEFAULTS = {
    task["id"]: task["default_time"] for task in SUPERCORE_REWARD_TASKS
}
SUPERCORE_REWARD_LABELS = {
    task["id"]: task["label"] for task in SUPERCORE_REWARD_TASKS
}
SUPERCORE_REWARD_BY_LABEL = {
    task["label"]: task["id"] for task in SUPERCORE_REWARD_TASKS
}
# 兼容历史称呼
SUPERCORE_REWARD_BY_LABEL["消费累充礼"] = "spend_streak_reward"
SUPERCORE_REWARD_BY_LABEL["每日任务礼"] = "daily_task"
SUPERCORE_REWARD_BY_LABEL["每日任务"] = "daily_task"

SUPERCORE_EXCLUSIVE_FLOW_KEYS = frozenset(
    key for task in SUPERCORE_REWARD_TASKS for key in task["keys"]
)
SUPERCORE_FLOW_LABELS = {
    "daily_login_reward": "每日登录礼",
    "share_daily_task": "每日分享礼",
    "claim_daily_task": "每日分享礼",
    "login_streak_7": "累登礼 7 天",
    "login_streak_15": "累登礼 15 天",
    "login_streak_28": "累登礼 28 天",
    "daily_spend_reward": "每日消费礼",
    "spend_198": "累充礼 198 元",
    "spend_328": "累充礼 328 元",
    "spend_648": "累充礼 648 元",
    "spend_1280": "累充礼 1280 元",
    "spend_1980": "累充礼 1980 元",
    "spend_3280": "累充礼 3280 元",
}

CLAIM_MESSAGES = {
    "claimed": "今日签到积分领取成功",
    "already": "今日签到积分已领取",
    "no_credential": "请先登录并保存本人凭证",
    "no_role": "未找到本人游戏角色，请登录游戏后刷新",
    "recent_role_unavailable": "角色服务未返回绑定或最近登录的游戏角色，本次未发出领取请求",
    "not_logged_in": "今天尚未登录游戏，登录后可再次领取",
    "team_not_ready": "小队尚未确认可签到，等待满员并由队长手动开队",
    "ineligible": "当前账号暂不符合领取条件",
    "not_supercore": "仅限超核玩家",
    "unconfirmed": "领取结果尚未确认，请稍后刷新",
    "failed": "活动服务器暂时无法完成领取",
    "invalid_credential": "活动凭证已失效，请重新登录",
}

PANEL_REWARD_MESSAGES = {
    "claimed": "已领取",
    "already": "今日已领取",
    "no_credential": CLAIM_MESSAGES["no_credential"],
    "no_role": CLAIM_MESSAGES["no_role"],
    "recent_role_unavailable": CLAIM_MESSAGES["recent_role_unavailable"],
    "not_logged_in": "不满足条件",
    "team_not_ready": CLAIM_MESSAGES["team_not_ready"],
    "ineligible": "不满足条件",
    "not_supercore": "仅限超核玩家",
    "unconfirmed": "未确认",
    "failed": "失败",
    "invalid_credential": "凭证失效",
}

CHANNEL_APPID_REJECTED_CLAIM_MESSAGES = {
    "failed": "角色服务暂不可用，按游戏渠道默认应用 ID 领取未被活动接口接受，今日不再用默认 ID 重试",
    "no_role": "角色服务暂不可用，按游戏渠道默认应用 ID 领取未被活动接口接受，今日不再用默认 ID 重试",
    "recent_role_unavailable": "角色服务未返回绑定或最近登录的游戏角色，且今日渠道默认应用 ID 已被活动接口拒绝、不再用默认 ID 重试，本次未发出领取请求",
}

CHANNEL_APPID_REJECTED_REWARD_MESSAGES = {
    "failed": CHANNEL_APPID_REJECTED_CLAIM_MESSAGES["failed"],
    "no_role": CHANNEL_APPID_REJECTED_CLAIM_MESSAGES["no_role"],
    "recent_role_unavailable": CHANNEL_APPID_REJECTED_CLAIM_MESSAGES[
        "recent_role_unavailable"
    ],
}

_APPID_REJECTION_CODES = frozenset({50003, 300011})
_APPID_REJECTION_MSG_HINTS = (
    "角色不存在",
    "角色无效",
    "角色错误",
    "角色信息错误",
    "角色信息无效",
    "未找到角色",
    "未绑定角色",
    "应用id无效",
    "应用id错误",
    "invalid role",
    "role invalid",
    "role not found",
    "missing role",
    "missing or invalid role",
    "invalid appid",
    "invalid app_id",
    "invalid game_app_id",
    "appid invalid",
    "app_id invalid",
    "game_app_id invalid",
)
_NON_APPID_40006_HINTS = (
    "仅限超核",
    "尚未满足条件",
    "天数不足",
    "登录游戏",
    "已领",
    "次数已用完",
)

# Known business codes are mapped conservatively. 40006 is flow- and msg-dependent
# and is handled explicitly in `claim_outcome`, never mapped blindly to `already`.
_BUSINESS_RESULTS = {
    40004: "ineligible",
    40005: "ineligible",
    9001: "ineligible",
    300011: "no_role",
    42001: "ineligible",
    300015: "ineligible",
    300020: "ineligible",
    -3001: "failed",
}


def _code(value: object) -> int | None:
    if type(value) is int:
        return value
    if type(value) is str:
        try:
            return int(value)
        except ValueError:
            return None
    return None


def panel_task_message(
    task: str, status: str, *, channel_appid_rejected: bool = False
) -> str:
    """Return daily sign-in copy for `daily_checkin` and general copy for other tasks."""
    if channel_appid_rejected:
        rejected_map = (
            CHANNEL_APPID_REJECTED_CLAIM_MESSAGES
            if task == "daily_checkin"
            else CHANNEL_APPID_REJECTED_REWARD_MESSAGES
        )
        if status in rejected_map:
            return rejected_map[status]
    if task == "daily_checkin":
        return CLAIM_MESSAGES.get(status, CLAIM_MESSAGES["failed"])
    if status == "already" and task in CONDITIONAL_PANEL_TASKS:
        return "此前已领"
    if status == "ineligible" and task in CONDITIONAL_PANEL_TASKS:
        # 这两个任务的「不可领」有两种含义，分开说清才不会被误当成失败。
        return "未开放或未达成，当前无可领项"
    return PANEL_REWARD_MESSAGES.get(status, PANEL_REWARD_MESSAGES["failed"])


def claim_outcome(
    payload: object, *, flow_id: int, daily_flow_id: int | None = None
) -> str:
    """Classify a write-flow response without echoing arbitrary server text.

    daily_flow_id 是本期的每日签到积分编号：该流程的 40006 除明确提示未登录游戏外
    按「已领」处理（调用方仍需复查 521971），其余流程要看服务端文案。编号随期次变化，所以由调用方传入。
    """
    if not isinstance(payload, dict):
        return "failed"
    outer = _code(payload.get("ret"))
    if outer == 7001:
        return "invalid_credential"
    business = payload.get("data")
    if isinstance(business, str):
        try:
            business = json.loads(business)
        except (ValueError, TypeError):
            return "failed"
    if not isinstance(business, dict):
        return "failed"
    biz = _code(business.get("ret"))
    err = _code(business.get("errCode"))
    if 7001 in (biz, err):
        return "invalid_credential"
    if outer != 0 or biz is None:
        return "failed"
    if biz == 0:
        return "claimed"
    if biz == 40006:
        raw_msg = business.get("msg")
        msg = raw_msg if isinstance(raw_msg, str) else ""
        if "仅限超核" in msg:
            return "not_supercore"
        if "尚未满足条件" in msg or "天数不足" in msg:
            return "ineligible"
        if "登录游戏" in msg:
            return "not_logged_in"
        if flow_id == daily_flow_id or "已领" in msg or "次数已用完" in msg:
            return "already"
        return "ineligible"
    return _BUSINESS_RESULTS.get(biz, "failed")


def is_appid_rejection_payload(payload: object) -> bool:
    """Return True when a write-flow response explicitly rejects the role / game_app_id."""
    if not isinstance(payload, dict):
        return False
    outer = _code(payload.get("ret"))
    if outer == 7001:
        return False
    if outer in _APPID_REJECTION_CODES:
        return True
    business = payload.get("data")
    if isinstance(business, str):
        try:
            business = json.loads(business)
        except (ValueError, TypeError):
            business = None
    biz = _code(business.get("ret")) if isinstance(business, dict) else None
    err = _code(business.get("errCode")) if isinstance(business, dict) else None
    if 7001 in (biz, err):
        return False
    if biz in _APPID_REJECTION_CODES or err in _APPID_REJECTION_CODES:
        return True
    if outer == 0 and biz == 0:
        return False
    outer_msg = payload.get("msg") if isinstance(payload.get("msg"), str) else ""
    biz_msg = (
        business.get("msg")
        if isinstance(business, dict) and isinstance(business.get("msg"), str)
        else ""
    )
    combined = f"{outer_msg} {biz_msg}".lower()
    if any(hint in combined for hint in _NON_APPID_40006_HINTS):
        return False
    return any(hint in combined for hint in _APPID_REJECTION_MSG_HINTS)


def supercore_identity_from_payload(payload: object) -> str | None:
    """从超核专属写流程响应判断超核身份：返回 'supercore' / 'non_supercore' / None。

    - msg 含「仅限超核」→ 'non_supercore'；
    - 成功（ret=0 biz_ret=0），或 40006 且 msg 含「签到天数不足」「尚未满足条件」「已领」「次数已用完」→ 'supercore'；
    - 其他响应（如「请登录游戏后再来」、网络或凭证错误）→ None（不改变身份）。
    """
    if not isinstance(payload, dict):
        return None
    if _code(payload.get("ret")) != 0:
        return None
    business = payload.get("data")
    if isinstance(business, str):
        try:
            business = json.loads(business)
        except (ValueError, TypeError):
            return None
    if not isinstance(business, dict):
        return None
    biz = _code(business.get("ret"))
    err = _code(business.get("errCode"))
    if 7001 in (biz, err) or biz is None:
        return None
    if biz == 0:
        return "supercore"
    if biz == 40006:
        raw_msg = business.get("msg")
        msg = raw_msg if isinstance(raw_msg, str) else ""
        if "仅限超核" in msg:
            return "non_supercore"
        if (
            "签到天数不足" in msg
            or "天数不足" in msg
            or "尚未满足条件" in msg
            or "已领" in msg
            or "次数已用完" in msg
        ):
            return "supercore"
    return None
