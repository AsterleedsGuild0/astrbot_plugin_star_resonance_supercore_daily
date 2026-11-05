"""Daily sign-in claim outcomes and safe, user-facing result text."""

from __future__ import annotations

import json

# Panel multi-task catalogue. `keys` are DEFAULT_FLOW_MAP names, so the panel and
# the scheduled jobs share one mapping. Order here is display order only: the
# panel executes tasks in the order the administrator selects them.
# 521989 is the share precondition for 521972, so `daily_task` sends both in that
# order; 521972 reports remain=0 until the share runs, so it cannot be treated as
# already claimed. 522113 and 522116-522120 stay out of ACTIVITY_FLOW_IDS.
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
        "note": "先分享再领取",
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
)
DEFAULT_PANEL_TASKS = ("daily_checkin",)
PANEL_TASK_IDS = tuple(task["id"] for task in PANEL_TASKS)

CLAIM_MESSAGES = {
    "claimed": "已自动领取今日签到积分",
    "already": "今日签到积分已领取",
    "no_credential": "请先登录并保存本人凭证",
    "no_role": "未找到本人游戏角色，请登录游戏后刷新",
    "not_logged_in": "今天尚未登录游戏，登录后可再次领取",
    "ineligible": "当前账号暂不符合领取条件",
    "unconfirmed": "领取结果尚未确认，请稍后刷新",
    "failed": "活动服务器暂时无法完成领取",
    "invalid_credential": "活动凭证已失效，请重新登录",
}

# Known business codes are mapped conservatively. Do not infer a specific
# prerequisite or forward arbitrary server messages for codes without evidence.
_BUSINESS_RESULTS = {
    40006: "already",
    40004: "ineligible",
    40005: "ineligible",
    9001: "ineligible",
    300011: "no_role",
    42001: "ineligible",
    300015: "ineligible",
    300020: "ineligible",
    -3001: "failed",
}


def claim_outcome(payload: object) -> str:
    """Classify a 522114 response without forwarding arbitrary server text."""
    if not isinstance(payload, dict):
        return "failed"
    outer = payload.get("ret")
    if type(outer) in (str, int) and str(outer) == "7001":
        return "invalid_credential"
    business = payload.get("data")
    if isinstance(business, str):
        try:
            business = json.loads(business)
        except (ValueError, TypeError):
            return "failed"
    if not isinstance(business, dict):
        return "failed"
    for value in (outer, business.get("ret")):
        if type(value) in (str, int) and str(value) == "7001":
            return "invalid_credential"
    for value in (business.get("ret"), outer):
        if type(value) in (str, int):
            try:
                code = int(value)
            except ValueError:
                continue
            if code == 0:
                return "claimed"
            return _BUSINESS_RESULTS.get(code, "failed")
    return "failed"
