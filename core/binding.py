"""Command-group gate shared with AstrBot's independently instantiated filters."""

from __future__ import annotations

from typing import Callable
from astrbot.api.event import filter

from . import permissions
from .store import Store
store: Store | None = None
consent_pending: Callable[[str, str], bool] = lambda platform, sender: False
session_active: Callable[..., bool] = lambda platform, sender, group_id="": False
delete_pending: Callable[..., bool] = lambda platform, sender, group_id="": False

LOGIN_ACTIONS = {"同意", "刷新二维码", "放弃登录"}


def is_delete_action(text: str) -> bool:
    return text == "取消删除" or text.startswith("确认删除 ")

def suspected_credential(text: str) -> bool:
    return any(
        name in text.upper()
        for name in (
            "T-ACCESS-TOKEN",
            "T-OPENID",
            "T-ACCOUNT-TYPE",
            "T-APPID",
            "REFRESH_TOKEN",
        )
    )


class BoundGroupFilter(filter.CustomFilter):
    def filter(self, event, cfg) -> bool:
        group_id = str(event.get_group_id() or "")
        platform_id = str(event.get_platform_id() or "")
        text = " ".join((event.get_message_str() or "").strip().split())
        if suspected_credential(text):
            return False
        if text == "超核":
            # 裸指令组在 CommandGroupFilter 中会直接抛出内置命令树；
            # 统一交给 bare_supercore 处理器在门禁后回复帮助卡片。
            return False
        if not group_id:
            if text == "超核凭证 检测":
                return permissions.is_astrbot_admin(event)
            # 只允许私聊可用的子指令通过同步过滤器；异步成员门禁在 handler 内执行。
            if (
                text in {"超核凭证 登录", "超核凭证 删除", "超核 帮助"}
                or text.startswith("超核凭证 登录 ")
            ):
                return True
            # 「设置链接」带参数，需要前缀匹配；设置链接是全局设置，私聊对管理员开放。
            return text == "超核 设置链接" or text.startswith("超核 设置链接 ")
        bound = bool(store is not None and store.is_bound(platform_id, group_id))
        if bound:
            return True
        parts = text.split()
        if len(parts) >= 2 and parts[-2:] == ["超核功能", "开启"]:
            return permissions.is_astrbot_admin(event)
        return False


class BareGroupCommandFilter(filter.CustomFilter):
    """只匹配「超核」这一个裸词，且要求事件已被唤醒。

    裸 `超核` 曾经用 `@filter.command("超核")` 注册，与 `@filter.command_group("超核")`
    的有效指令名完全相同，会被 AstrBot 的指令管理判定为「超核指令组 / 超核」冲突。
    改用自定义过滤器后该处理器不再进入指令表，冲突随之消失。
    """

    def filter(self, event, cfg) -> bool:
        if not event.is_at_or_wake_command:
            return False
        text = " ".join((event.get_message_str() or "").strip().split())
        return text == "超核"


class CredentialMessageFilter(filter.CustomFilter):
    def filter(self, event, cfg) -> bool:
        text = (event.get_message_str() or "").strip()
        group_id = str(event.get_group_id() or "")
        platform_id = str(event.get_platform_id() or "")
        sender_id = str(event.get_sender_id() or "")
        if group_id and suspected_credential(text):
            return True
        if is_delete_action(text):
            return delete_pending(platform_id, sender_id, group_id)
        if group_id:
            return text in LOGIN_ACTIONS and (
                session_active(platform_id, sender_id, group_id)
                or consent_pending(platform_id, sender_id)
            )
        return text in LOGIN_ACTIONS and (
            consent_pending(platform_id, sender_id)
            or session_active(platform_id, sender_id, "")
        )
