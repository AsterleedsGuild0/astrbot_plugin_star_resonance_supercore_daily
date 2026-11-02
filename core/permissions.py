"""群管理权限判断。"""

from __future__ import annotations

import inspect
from typing import Any


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def is_astrbot_admin(event: Any) -> bool:
    checker = getattr(event, "is_admin", None)
    return bool(checker()) if callable(checker) else False


async def is_group_admin(event: Any) -> bool:
    get_group = getattr(event, "get_group", None)
    if not callable(get_group):
        return False
    try:
        group = await _maybe_await(get_group())
    except Exception:  # noqa: BLE001 - 适配器实现不一致
        return False
    if group is None:
        return False
    sender = str(getattr(event, "get_sender_id", lambda: "")() or "").strip()
    if not sender:
        return False
    owner = str(getattr(group, "group_owner", "") or "").strip()
    admins = {str(item).strip() for item in (getattr(group, "group_admins", None) or [])}
    return sender == owner or sender in admins


async def can_manage_group(event: Any) -> bool:
    if is_astrbot_admin(event):
        return True
    return await is_group_admin(event)
