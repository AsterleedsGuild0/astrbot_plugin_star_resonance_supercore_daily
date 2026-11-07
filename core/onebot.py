"""与 OneBot 平台的只读交互：群成员与机器人身份。"""

from __future__ import annotations

import asyncio
from typing import Any

from astrbot.api import logger


def _call_action(context: Any, platform_id: str):
    platform = context.get_platform_inst(platform_id)
    if platform is None:
        return None
    bot = getattr(platform, "bot", None)
    action = getattr(bot, "call_action", None)
    return action if callable(action) else None


async def group_members(context: Any, platform_id: str, group_id: str) -> list[dict[str, Any]] | None:
    """返回群成员列表；平台不可用或调用失败时返回 None。"""
    action = _call_action(context, platform_id)
    if action is None:
        logger.debug(
            "[超核签到] onebot_action_unavailable action=get_group_member_list platform=%s group=%s",
            platform_id,
            group_id,
        )
        return None
    logger.debug(
        "[超核签到] onebot_action action=get_group_member_list platform=%s group=%s",
        platform_id,
        group_id,
    )
    try:
        data = await asyncio.wait_for(action("get_group_member_list", group_id=int(group_id)), timeout=10)
    except Exception as exc:  # noqa: BLE001 - OneBot 各实现的异常类型不统一
        logger.debug(f"[超核签到] get_group_member_list 失败 platform={platform_id} group={group_id} error={type(exc).__name__}")
        return None
    if isinstance(data, dict):
        data = data.get("data")
    if not isinstance(data, list):
        return None
    return [item for item in data if isinstance(item, dict)]


async def friend_ids(context: Any, platform_id: str) -> set[str] | None:
    """返回该 Bot 的好友 QQ 集合；平台不可用或调用失败时返回 None，调用方据此不发私聊。"""
    action = _call_action(context, platform_id)
    if action is None:
        return None
    try:
        data = await asyncio.wait_for(action("get_friend_list"), timeout=10)
    except Exception:  # noqa: BLE001 - OneBot 各实现的异常类型不统一
        return None
    if isinstance(data, dict):
        data = data.get("data")
    if not isinstance(data, list):
        return None
    return {
        str(item.get("user_id"))
        for item in data
        if isinstance(item, dict) and item.get("user_id") is not None
    }


async def bot_self_id(context: Any, platform_id: str) -> str | None:
    action = _call_action(context, platform_id)
    if action is None:
        logger.debug(
            "[超核签到] onebot_action_unavailable action=get_login_info platform=%s",
            platform_id,
        )
        return None
    logger.debug(
        "[超核签到] onebot_action action=get_login_info platform=%s", platform_id
    )
    try:
        info = await asyncio.wait_for(action("get_login_info"), timeout=5)
    except Exception:  # noqa: BLE001
        return None
    if isinstance(info, dict) and "data" in info:
        info = info["data"]
    if isinstance(info, dict):
        user_id = info.get("user_id") or info.get("uin")
        if user_id:
            return str(user_id)
    return None


def membership_check(
    members: list[dict[str, Any]] | None,
    self_id: str | None,
    team: dict[str, Any],
) -> tuple[bool, list[str], str | None]:
    """返回 (是否可以发送, 仍在群内的队员, 跳过原因)。

    放行条件只看「Bot 在不在这个群」：小队成员可能全部对应在其他已绑定群，
    登记群仍要照常发卡片与名单（#25）。队员在不在群里只影响能不能被 @，
    由 `present` 交给调用方过滤。
    """
    if members is None:
        return False, [], "target_existence_unknown"
    if self_id is None:
        return False, [], "target_existence_unknown"
    ids = {str(item.get("user_id")) for item in members}
    if self_id not in ids:
        return False, [], "group_membership_missing"
    present = [qq for qq in team.get("members", []) if qq in ids]
    return True, present, None
