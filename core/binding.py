"""Command-group gate shared with AstrBot's independently instantiated filters."""

from __future__ import annotations

from typing import Callable
from astrbot.api.event import filter

from .store import Store

store: Store | None = None
consent_pending: Callable[[str, str], bool] = lambda platform, sender: False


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
        return bool(store is not None and store.is_bound(platform_id, group_id))


class CredentialMessageFilter(filter.CustomFilter):
    def filter(self, event, cfg) -> bool:
        text = event.get_message_str().strip()
        if event.get_group_id():
            return suspected_credential(text)
        return text == "同意" and consent_pending(
            str(event.get_platform_id() or ""), str(event.get_sender_id() or "")
        )
