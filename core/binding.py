"""Command-group gate shared with AstrBot's independently instantiated filters."""

from __future__ import annotations

from typing import Callable
from astrbot.api.event import filter

from .store import Store

store: Store | None = None
consent_pending: Callable[[str, str], bool] = lambda platform, sender: False
session_active: Callable[..., bool] = lambda platform, sender, group_id="": False

LOGIN_ACTIONS = {"同意", "刷新二维码", "放弃登录"}

def suspected_credential(text: str) -> bool:
    return any(
        name in text.upper()
        for name in (
            "T-ACCESS-TOKEN",
            "T-OPENID",
            "T-ACCOUNT-TYPE",
            "T-APPID",
        )
    )


class BoundGroupFilter(filter.CustomFilter):
    def filter(self, event, cfg) -> bool:
        group_id = str(event.get_group_id() or "")
        platform_id = str(event.get_platform_id() or "")
        text = event.get_message_str().strip()
        if suspected_credential(text):
            return False
        if not group_id:
            # 只允许两个私聊子指令通过同步过滤器；异步成员门禁在 handler 内执行。
            # 裸指令组仍被拦截，不能在门禁前输出帮助树。
            return text in {"超核 登录", "超核 删除凭证"}
        parts = text.split()
        if len(parts) >= 2 and parts[-2:] == ["超核", "开启"]:
            # 未绑定群也要让「开启」进入 handler，由 handler 区分 Bot 管理员与群管理员。
            return True
        umo = f"{platform_id}:GroupMessage:{group_id}"
        return bool(
            store is not None
            and store.is_bound(platform_id, group_id)
            and store.is_group_enabled(umo)
        )


class CredentialMessageFilter(filter.CustomFilter):
    def filter(self, event, cfg) -> bool:
        text = (event.get_message_str() or "").strip()
        group_id = str(event.get_group_id() or "")
        platform_id = str(event.get_platform_id() or "")
        sender_id = str(event.get_sender_id() or "")
        if group_id:
            if suspected_credential(text):
                return True
            return text in LOGIN_ACTIONS and (
                session_active(platform_id, sender_id, group_id)
                or consent_pending(platform_id, sender_id)
            )
        return text in LOGIN_ACTIONS and (
            consent_pending(platform_id, sender_id)
            or session_active(platform_id, sender_id, "")
        )
