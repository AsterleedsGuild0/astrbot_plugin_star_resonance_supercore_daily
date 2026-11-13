"""队员自选通知群的订阅解析与身份识别（#25）。

订阅按「平台 + QQ」保存在 `users.json`，与提醒时段、工作时间免打扰同一份跨月设置。
`notify_groups` 为 `None` 表示从未设置过（按默认值计算），空列表表示显式不订阅
任何群；两者语义不同，因此不能用「空即默认」的写法。
"""

from __future__ import annotations

from typing import Any, Callable, Iterable

MAX_NOTIFY_GROUPS = 50

# 通知元数据同时用于存储校验、投递门禁和管理页面。
NOTIFY_KINDS: tuple[dict[str, Any], ...] = (
    {"id": "checkin", "label": "签到提醒", "note": "未签提醒与状态卡片",
     "group_only": False, "user_level": True, "admin_only": False, "accounting": "本次不补发"},
    {"id": "all_done", "label": "全员已签提示", "note": "所有队员签到后的完成提示",
     "group_only": True, "user_level": False, "admin_only": False, "accounting": "当天补发"},
    {"id": "rewards", "label": "领奖提示", "note": "提醒领取符合条件的奖励",
     "group_only": False, "user_level": True, "admin_only": False, "accounting": "当天补发"},
    {"id": "auto_claimed", "label": "代领回执", "note": "通知已代领的奖励",
     "group_only": False, "user_level": True, "admin_only": False, "accounting": "当天补发"},
    {"id": "checkin_success", "label": "签到成功", "note": "自动领到每日签到积分",
     "group_only": False, "user_level": True, "admin_only": False, "user_default": False, "accounting": "本次不补发"},
    {"id": "tier_congrats", "label": "档位恭喜", "note": "达成新积分档位",
     "group_only": True, "user_level": False, "admin_only": False, "accounting": "下次提醒补发"},
    {"id": "invalid_credential", "label": "凭证失效提示", "note": "提醒重新登录",
     "group_only": False, "user_level": True, "admin_only": True, "accounting": "保留待通知记录"},
    {"id": "failure", "label": "个人失败提醒", "note": "个人自动领取失败",
     "group_only": False, "user_level": True, "admin_only": False, "accounting": "当天补发"},
    {"id": "supercore_failure", "label": "超核奖励失败", "note": "超核专属奖励领取失败",
     "group_only": False, "user_level": True, "admin_only": False, "accounting": "当天补发"},
    {"id": "monthly_summary", "label": "月度总结", "note": "月末小队总结",
     "group_only": True, "user_level": False, "admin_only": False, "accounting": "当月不补发"},
    {"id": "link_missing", "label": "活动链接缺失提醒", "note": "私聊管理员",
     "group_only": False, "user_level": False, "admin_only": True, "accounting": "下次巡检提醒"},
)
GROUP_NOTIFY_KINDS = frozenset(
    item["id"] for item in NOTIFY_KINDS if item["id"] != "link_missing"
)
USER_NOTIFY_KINDS = frozenset(
    item["id"] for item in NOTIFY_KINDS if item["user_level"] and item["id"] != "checkin"
)


def clean_user_kinds(raw: Any, legacy_failure: Any = True) -> dict[str, bool]:
    source = raw if isinstance(raw, dict) else {}
    return {
        kind: source[kind] if type(source.get(kind)) is bool else (
            legacy_failure if kind in {"failure", "supercore_failure"} and type(legacy_failure) is bool else kind != "checkin_success"
        )
        for kind in sorted(USER_NOTIFY_KINDS)
    }


class NotifyError(ValueError):
    """通知群订阅输入不合法。"""


def _pair(platform_id: Any, group_id: Any) -> tuple[str, str] | None:
    if not isinstance(platform_id, str) or not isinstance(group_id, str):
        return None
    platform = platform_id.strip()
    group = group_id.strip()
    if not platform or not group:
        return None
    if not group.isascii() or not group.isdecimal():
        return None
    return platform, group


def clean_groups(raw: Any) -> list[dict[str, str]] | None:
    """宽松归一化：`None` 保持未设置，非法项丢弃，去重并保序。

    只用于读取旧数据；写入路径用 `parse_groups` 严格校验，避免静默吞掉错误输入。
    """
    if raw is None:
        return None
    if not isinstance(raw, list):
        return None
    kept: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        pair = _pair(item.get("platform_id"), item.get("group_id"))
        if pair is None or pair in seen:
            continue
        seen.add(pair)
        kept.append({"platform_id": pair[0], "group_id": pair[1]})
    return kept


def parse_groups(raw: Any) -> list[dict[str, str]] | None:
    """严格解析命令与接口输入；非法项抛 `NotifyError`。"""
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise NotifyError("通知群必须是平台与群号对象列表")
    kept: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise NotifyError("通知群必须是平台与群号对象列表")
        pair = _pair(item.get("platform_id"), item.get("group_id"))
        if pair is None:
            raise NotifyError("通知群的 platform_id 与 group_id 必须是非空数字字符串")
        if pair in seen:
            continue
        seen.add(pair)
        kept.append({"platform_id": pair[0], "group_id": pair[1]})
    if len(kept) > MAX_NOTIFY_GROUPS:
        raise NotifyError(f"最多订阅 {MAX_NOTIFY_GROUPS} 个通知群")
    return kept


def team_group(team: dict[str, Any]) -> tuple[str, str]:
    return str(team.get("platform_id") or ""), str(team.get("group_id") or "")


def default_groups(team: dict[str, Any], qq: str) -> list[dict[str, str]]:
    """未显式设置时的默认订阅。

    仍在登记群提醒队列里的队员只订阅登记群，与 #25 之前的唯一投递点一致；
    `超核通知 退出队列` 会把人移出队列，于是默认值变成「一个都不订阅」，
    沿用旧行为，无需为老数据做迁移。
    """
    if qq and qq in (team.get("members") or []):
        platform_id, group_id = team_group(team)
        if platform_id and group_id:
            return [{"platform_id": platform_id, "group_id": group_id}]
    return []


def subscribed_groups(
    team: dict[str, Any], qq: str, stored: Any
) -> list[dict[str, str]]:
    """显式设置优先；`None` 表示从未设置，按默认值计算。"""
    cleaned = clean_groups(stored)
    return default_groups(team, qq) if cleaned is None else cleaned


def subscribes_to(
    team: dict[str, Any], qq: str, stored: Any, platform_id: str, group_id: str
) -> bool:
    target = (platform_id, group_id)
    return any(
        (item["platform_id"], item["group_id"]) == target
        for item in subscribed_groups(team, qq, stored)
    )


def team_people(team: dict[str, Any]) -> list[str]:
    """小队里所有可能被通知的 QQ：提醒队列成员与各活动队员的对应 QQ。"""
    people: list[str] = []

    def add(value: Any) -> None:
        qq = str(value or "").strip()
        if qq and qq not in people:
            people.append(qq)

    for qq in team.get("members") or []:
        add(qq)
    for mate in (team.get("activity_members") or {}).values():
        if isinstance(mate, dict):
            add(mate.get("reminder_qq"))
    return people


def resolve_member(
    team: dict[str, Any], qq: str, *, credential_owner: str | None = None
) -> str | None:
    """按已有对应找活动队员，再按凭证所有者匹配（同 #9 的小号映射）。"""
    members = team.get("activity_members") or {}
    if qq:
        for member_id, mate in members.items():
            if isinstance(mate, dict) and mate.get("reminder_qq") == qq:
                return member_id
    if credential_owner:
        for member_id, mate in members.items():
            if isinstance(mate, dict) and mate.get("uid") == credential_owner:
                return member_id
    return None


def group_subscribers(
    team: dict[str, Any],
    *,
    platform_id: str,
    group_id: str,
    people: Iterable[str],
    stored_lookup: Callable[[str], Any],
) -> list[str]:
    """返回在指定群里订阅了通知的 QQ 列表（是否真在群内由调用方核对）。"""
    subscribers: list[str] = []
    for qq in people:
        if not qq or qq in subscribers:
            continue
        if subscribes_to(team, qq, stored_lookup(qq), platform_id, group_id):
            subscribers.append(qq)
    return subscribers


def wants_card(*, qq: str, stored_lookup: Callable[[str], Any]) -> bool:
    """订阅者是否希望在其他通知群同时收到小队卡片（默认关）。"""
    entry = stored_lookup(qq)
    return bool(isinstance(entry, dict) and entry.get("notify_card"))


# ---------------------------------------------------------------- 通知页签（#40）

# 个人通知开关的分类。管理页「通知」页签按这些分组摆放开关，而不是平铺一堆，
# 排查时先定位「是哪一类通知没发出来」再找具体开关。
# `switch` 指向 users.json 里的字段名，`command` 是等价的群内命令名。
NOTIFY_PERSON_GROUPS: tuple[dict[str, Any], ...] = (
    {
        "id": "queue",
        "label": "提醒队列",
        "note": "决定这个人是否会被 @。退出后不再 @ 他，但状态卡片与名单里仍会显示名字。",
    },
    {
        "id": "delivery",
        "label": "投递范围",
        "note": "决定在哪些群 @ 他。一个都不订阅时，他在任何群都不会被 @。",
    },
    {
        "id": "quiet",
        "label": "打扰控制",
        "note": "时段外不 @ 他，状态卡片照常发送；凭证失效提示不受这些设置限制。",
    },
    {
        "id": "failure",
        "label": "失败提醒",
        "note": "个人失败与超核奖励失败分别控制；签到成功通知默认关闭，另行设置。",
    },
    {
        "id": "kinds",
        "label": "通知类型",
        "note": "按类型控制个人通知；凭证失效提示仅管理员可修改。",
    },
)
