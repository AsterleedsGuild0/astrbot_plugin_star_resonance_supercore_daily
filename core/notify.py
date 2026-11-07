"""队员自选通知群的订阅解析与身份识别（#25）。

订阅按「平台 + QQ」保存在 `users.json`，与提醒时段、工作日免打扰同一份跨月设置。
`notify_groups` 为 `None` 表示从未设置过（按默认值计算），空列表表示显式不订阅
任何群；两者语义不同，因此不能用「空即默认」的写法。
"""

from __future__ import annotations

from typing import Any, Callable, Iterable

MAX_NOTIFY_GROUPS = 50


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
    `超核 退出提醒队列` 会把人移出队列，于是默认值变成「一个都不订阅」，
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


# ---------------------------------------------------------------- 通知清单（#40）

# 管理页「通知」页签展示的投递清单。纯数据，不含任何运行期状态；
# `switch` 指向 settings 里能整体关闭该投递的布尔键，`command` 是等价的群内命令名
# （在 SUPERCORE_COMMAND_SPECS 里按名查找，用法串由后端按当前唤醒词生成）。
NOTIFICATION_KINDS: tuple[dict[str, Any], ...] = (
    {
        "id": "checkin",
        "label": "签到提醒",
        "when": "每个提醒时刻",
        "audience": "已对应、在提醒队列、订阅了本群、当天未签且处于个人可提醒时段的队员",
        "dedupe": "按人按天，已 @ 过的不重复",
        "window_limited": True,
        "switch": None,
        "command": None,
    },
    {
        "id": "all_done",
        "label": "全员已签提示",
        "when": "全员已签，当天第一次",
        "audience": "登记群（附完成样式的状态卡片）",
        "dedupe": "当天一次",
        "window_limited": False,
        "switch": "notify_all_done",
        "command": None,
    },
    {
        "id": "goal_reached",
        "label": "达标后停止签到提醒",
        "when": "小队积分达到奖励目标后",
        "audience": "登记群只保留领奖提示与代领回执",
        "dedupe": "—",
        "window_limited": False,
        "switch": None,
        "command": "目标",
    },
    {
        "id": "reward_notice",
        "label": "领奖催促",
        "when": "有队员存在可领未领的档位奖励或成行礼",
        "audience": "符合条件的队员，按档位合并 @",
        "dedupe": "按人按档位按天一次",
        "window_limited": True,
        "switch": "notify_rewards",
        "command": None,
    },
    {
        "id": "auto_claimed",
        "label": "代领回执",
        "when": "插件代为领取成功",
        "audience": "被代领的队员",
        "dedupe": "按人按档位按天一次",
        "window_limited": True,
        "switch": "notify_rewards",
        "command": None,
    },
    {
        "id": "tier_congrats",
        "label": "档位恭喜卡片",
        "when": "小队积分跨过 10/50/100/200/300",
        "audience": "登记群，@ 尚未领取该档的队员",
        "dedupe": "每档每月一次",
        "window_limited": True,
        "switch": None,
        "command": None,
    },
    {
        "id": "invalid_credential",
        "label": "凭证失效提示",
        "when": "活动接口返回 7001",
        "audience": "凭证所有者对应的群成员",
        "dedupe": "恢复前只 @ 一次",
        "window_limited": False,
        "switch": None,
        "command": "登录",
    },
    {
        "id": "personal_failure",
        "label": "个人领取失败提醒",
        "when": "个人路径遇到未登录游戏、结果未确认或领取失败",
        "audience": "开启「失败提醒」的本人",
        "dedupe": "按人按类型按天一次，时段外留待补发",
        "window_limited": True,
        "switch": None,
        "command": "失败提醒",
    },
    {
        "id": "monthly_summary",
        "label": "月末总结卡片",
        "when": "月末总结时刻",
        "audience": "每支服务器小队的登记群",
        "dedupe": "每月一次",
        "window_limited": False,
        "switch": None,
        "command": None,
    },
    {
        "id": "link_missing",
        "label": "活动地址缺失提醒",
        "when": "地址巡检时刻且活动地址为空",
        "audience": "Bot 管理员私聊",
        "dedupe": "每个巡检时刻一次",
        "window_limited": False,
        "switch": None,
        "command": "设置链接",
    },
    {
        "id": "subscription",
        "label": "副群合并提醒",
        "when": "每个提醒时刻",
        "audience": "登记群以外的订阅群，同一群同一小队合并成一条",
        "dedupe": "与登记群共用按人台账",
        "window_limited": True,
        "switch": None,
        "command": "在此通知",
    },
)

# 与通知直接相关的群命令，供「通知」页签的命令对照表按名筛选。
NOTIFY_COMMAND_NAMES: tuple[str, ...] = (
    "在此通知",
    "此处不通知",
    "通知卡片",
    "提醒时段",
    "工作日免打扰",
    "失败提醒",
    "退出提醒队列",
    "加入",
)
