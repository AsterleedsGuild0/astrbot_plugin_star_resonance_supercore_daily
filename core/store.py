"""设置、小队与签到状态的持久化。"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit, urlunsplit
from astrbot.api import logger

from . import formation, notify, rewards, timeutil
from .claims import SUPERCORE_REWARD_DEFAULTS, SUPERCORE_REWARD_TASK_IDS

STATE_SCHEMA_VERSION = 1
DEFAULT_GOAL_POINTS = 100

# 默认不预置任何活动期信息：换期后编号全部变化，写死只会让新装用户
# 对着上一期的编号发请求。必须先设置活动地址并解析，插件才会工作。
DEFAULT_ACTIVITY_URL = ""
DEFAULT_SETTINGS: dict[str, Any] = {
    "bindings": [],
    "reminder_times": ["10:00", "17:00", "21:00"],
    "claim_before_minutes": 10,
    # 领取时刻来源：derive 沿用「提醒时刻前 N 分钟」，custom 用下面的独立列表。
    "claim_time_source": "derive",
    "claim_times": [],
    "daily_claim_enabled": True,
    "supercore_rewards_enabled": True,
    "fallback_claim_time": "23:30",
    "fallback_daily_enabled": True,
    "fallback_supercore_enabled": True,
    "supercore_time_source": "derive",
    "supercore_before_minutes": 9,
    "supercore_times": [],
    "month_end_reset_time": "23:59",
    "activity_link_check_times": ["12:00", "18:00"],
    "credential_check_enabled": False,
    "credential_check_interval_minutes": 60,
    "credential_check_jitter_minutes": 20,
    "activity_start": "",
    "activity_end": "",
    "activity_url": DEFAULT_ACTIVITY_URL,
    "act_id": 0,
    "flow_team_info": 0,
    "flow_team_points": 0,
    "flow_quota": 0,
    "activity_flow_map": {},
    "card_theme": "light",
    "web_theme": "auto",
    "private_login_enabled": True,
    "group_login_enabled": True,
    # 小队成行礼与积分档位礼包的自动领取。开启后会用各队员本人凭证真正
    # 提交领取请求；关闭时只领每日签到积分。
    "auto_team_rewards": True,
    # 只保存关闭的群级通知；新增类型对旧群默认开启。
    "group_notify": [],
    "notify_link_missing": True,
}
LEGACY_REWARD_TIME_KEYS = (
    "daily_task_time",
    "daily_login_reward_time",
    "login_streak_reward_time",
    "daily_spend_reward_time",
    "spend_streak_reward_time",
)
SUPERCORE_STATUSES = ("supercore", "non_supercore", "unknown")
CARD_THEMES = ("light", "dark")
WEB_THEMES = ("auto", "light", "dark")

USERS_SCHEMA_VERSION = 1
# 个人自动领取的非凭证失效类失败（默认开启，同一天同一种最多 @ 一次；
# not_logged_in 不算失败、不 @ 人；invalid_credential 默认即 @ 一次，不受个人开关控制）。
PERSONAL_FAILURE_KINDS = (
    "unconfirmed",
    "failed",
    "no_role",
    "recent_role_unavailable",
)
SUPERCORE_DEFAULT_ENABLED_TASKS = (
    "daily_login_reward",
    "daily_task",
    "login_streak_reward",
)
MAX_TEAM_MEMBERS = 5
MAX_BINDINGS = 50

# 区分「不修改该字段」与「显式写入 None（恢复默认订阅）」。
_UNSET = object()


class SettingsError(ValueError):
    pass


class TeamError(ValueError):
    pass


class TeamRouteConflict(TeamError):
    """The team's registration changed since it was read."""


def _group_qqs(members: list[dict[str, Any]]) -> set[str]:
    return {
        str(item.get("user_id", item.get("qq", "")))
        for item in members
        if isinstance(item, dict)
        and str(item.get("user_id", item.get("qq", ""))).isascii()
        and str(item.get("user_id", item.get("qq", ""))).isdecimal()
    }


def _valid_user_id(value: str) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value.isascii()
        and (
            value.isdecimal()
            or (
                re.fullmatch(r"[A-Za-z0-9_-]{28}", value) is not None
                and not value.isdigit()
            )
        )
    )

def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as error:
        raise SettingsError(f"无法读取数据文件 {path.name}：{error}") from error
    if not isinstance(data, dict):
        raise SettingsError(f"数据文件 {path.name} 必须是 JSON 对象")
    return data


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_path = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def _empty_state(month: str) -> dict[str, Any]:
    return {
        "schema_version": STATE_SCHEMA_VERSION,
        "month": month,
        "teams": {},
        # 身份对应与通知意愿跨期保留，不随本期队伍、签到台账清空。
        "member_links": {},
        "previous_team_registrations": [],
        "activity_key": [],
        "suppressed_teams": [],
        "days": {},
        # 按凭证所有者的领取台账：claims[day][owner][slot] = {...}
        # 小队与个人两条路径共用，切换路径时同一时刻不重复请求 522114。
        "claims": {},
        # 个人自动领取失败提醒去重：notices[day][owner][kind] = at
        "notices": {},
        # 超核身份补探测按天去重：probes[day][owner] = at
        "probes": {},
        # 个人超核专属奖励按天去重：supercore_rewards[day][owner][task_id] = {...}
        "supercore_rewards": {},
        # 渠道常量 game_app_id 回退被领取接口拒绝后按天停止常量重试：channel_appid_rejected[day][owner] = at
        "channel_appid_rejected": {},
    }


def _empty_users() -> dict[str, Any]:
    return {
        "schema_version": USERS_SCHEMA_VERSION,
        "issue49_migrated": True,
        "users": {},
    }


def _default_user_entry() -> dict[str, Any]:
    return {
        "notify_kinds": notify.clean_user_kinds(None),
        "paid_checkin": False,
        "reminder_windows": [],
        "workday_dnd": False,
        # None = 从未设置，投递时按 default_groups 计算；[] = 显式不订阅任何群。
        "notify_groups": None,
        "notify_card": False,
    }

def _normalize_user_windows(raw_windows: Any) -> list[str]:
    if isinstance(raw_windows, str):
        try:
            return timeutil.parse_reminder_windows(raw_windows)
        except ValueError:
            return []
    if isinstance(raw_windows, list) and all(isinstance(item, str) for item in raw_windows):
        try:
            return timeutil.parse_reminder_windows(raw_windows)
        except ValueError:
            return []
    return []


def _normalize_supercore_reward_times(raw_times: Any) -> dict[str, str] | None:
    if not isinstance(raw_times, dict):
        return None
    cleaned: dict[str, str] = {}
    for task_id in SUPERCORE_REWARD_TASK_IDS:
        if task_id not in raw_times:
            continue
        val = raw_times[task_id]
        if not isinstance(val, str):
            continue
        stripped = val.strip()
        if not stripped or stripped == "global":
            cleaned[task_id] = stripped
            continue
        parsed = timeutil.parse_hhmm(stripped)
        if parsed is not None:
            cleaned[task_id] = f"{parsed[0]:02d}:{parsed[1]:02d}"
    return cleaned if cleaned else None


def _normalize_users(raw: dict[str, Any] | None) -> dict[str, Any]:
    """归一化跨月保留的个人设置：users[platform_id][qq_or_uid] = {...}。"""
    normalized = _empty_users()
    if not isinstance(raw, dict) or not isinstance(raw.get("users"), dict):
        return normalized
    normalized["issue49_migrated"] = bool(raw.get("issue49_migrated", False))
    for platform_id, platform_users in raw["users"].items():
        if (
            not isinstance(platform_id, str)
            or not platform_id.strip()
            or not isinstance(platform_users, dict)
        ):
            continue
        clean_platform = platform_id.strip()
        bucket: dict[str, dict[str, Any]] = {}
        for qq, entry in platform_users.items():
            clean_qq = str(qq).strip()
            if not _valid_user_id(clean_qq) or not isinstance(entry, dict):
                continue
            raw_status = str(entry.get("supercore_status") or "unknown").strip()
            status = raw_status if raw_status in SUPERCORE_STATUSES else "unknown"
            raw_checked = entry.get("supercore_checked_at")
            checked_at = (
                str(raw_checked).strip()
                if isinstance(raw_checked, str) and str(raw_checked).strip()
                else None
            )
            raw_flow_id = entry.get("supercore_flow_id")
            flow_id = (
                int(raw_flow_id)
                if type(raw_flow_id) is int and raw_flow_id > 0
                else (
                    int(raw_flow_id)
                    if isinstance(raw_flow_id, str)
                    and raw_flow_id.isdigit()
                    and int(raw_flow_id) > 0
                    else None
                )
            )
            raw_flow_key = entry.get("supercore_flow_key")
            flow_key = (
                str(raw_flow_key).strip()
                if isinstance(raw_flow_key, str) and str(raw_flow_key).strip()
                else None
            )
            kept: dict[str, Any] = {
                "notify_kinds": notify.clean_user_kinds(
                    entry.get("notify_kinds"), entry.get("failure_notify", True)
                ),
                "paid_checkin": bool(entry.get("paid_checkin", False)),
                "reminder_windows": _normalize_user_windows(
                    entry.get("reminder_windows", [])
                ),
                "workday_dnd": bool(entry.get("workday_dnd", False)),
                "notify_groups": notify.clean_groups(entry.get("notify_groups")),
                "notify_card": bool(entry.get("notify_card", False)),
            }
            if status != "unknown":
                kept["supercore_status"] = status
            if checked_at is not None:
                kept["supercore_checked_at"] = checked_at
            if flow_id is not None:
                kept["supercore_flow_id"] = flow_id
            if flow_key is not None:
                kept["supercore_flow_key"] = flow_key
            normalized_times = _normalize_supercore_reward_times(
                entry.get("supercore_reward_times")
            )
            if normalized_times is not None:
                kept["supercore_reward_times"] = normalized_times
            for extra_key, extra_val in entry.items():
                if extra_key not in kept and extra_key != "failure_notify":
                    kept[extra_key] = copy.deepcopy(extra_val)
            bucket[clean_qq] = kept
        if bucket:
            normalized["users"][clean_platform] = bucket
    return normalized


def _clean_activity_url(url: str) -> str:
    raw = url.strip() if isinstance(url, str) else ""
    if not raw:
        return ""
    if not raw.lower().startswith(("http://", "https://")):
        raise SettingsError("活动链接必须以 http:// 或 https:// 开头")
    parts = urlsplit(raw)
    if not parts.netloc:
        raise SettingsError("活动链接必须以 http:// 或 https:// 开头")
    if parts.query or parts.fragment:
        raise SettingsError("活动链接不得包含查询参数或片段")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
def _leader_team_name(members: dict[str, Any]) -> str | None:
    leader = next((item for item in members.values() if item.get("leader")), None)
    name = str((leader or {}).get("name") or "").strip()
    return f"{name} 的小队" if name else None


def validate_settings(raw: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """合并并校验设置，非法值抛 SettingsError。"""
    merged = dict(current)
    for key in DEFAULT_SETTINGS:
        if key in raw:
            merged[key] = raw[key]

    bindings = merged.get("bindings", [])
    if not isinstance(bindings, list):
        raise SettingsError("绑定必须是平台与群号对象列表")
    normalized = []
    seen = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise SettingsError("每项绑定必须包含 platform_id 和 group_id")
        platform_id = binding.get("platform_id")
        group_id = binding.get("group_id")
        if not isinstance(platform_id, str) or not platform_id.strip():
            raise SettingsError("platform_id 必须是非空字符串")
        if not isinstance(group_id, str) or not group_id.strip():
            raise SettingsError("group_id 必须是非空数字字符串")
        platform_id, group_id = platform_id.strip(), group_id.strip()
        if not group_id.isascii() or not group_id.isdecimal():
            raise SettingsError("group_id 必须是数字字符串")
        # 旧版 v0.11.0 曾写入群级 mode / silent_notify，按 #14 修订在加载与保存时直接丢弃。
        pair = (platform_id, group_id)
        if pair not in seen:
            seen.add(pair)
            normalized.append(
                {
                    "platform_id": platform_id,
                    "group_id": group_id,
                }
            )
    if len(normalized) > MAX_BINDINGS:
        raise SettingsError(f"最多绑定 {MAX_BINDINGS} 个群")
    merged["bindings"] = normalized

    # 只保留已绑定的群和已知类型；重复群条目合并，解绑时自动清理。
    bound_pairs = {(item["platform_id"], item["group_id"]) for item in normalized}
    group_notify = merged.get("group_notify", [])
    if not isinstance(group_notify, list):
        raise SettingsError("群通知设置必须是平台与群号对象列表")
    disabled_by_group: dict[tuple[str, str], set[str]] = {}
    for item in group_notify:
        if not isinstance(item, dict):
            raise SettingsError("群通知设置必须是平台与群号对象列表")
        pair = (str(item.get("platform_id") or "").strip(), str(item.get("group_id") or "").strip())
        if not all(pair):
            raise SettingsError("群通知设置必须包含 platform_id 与 group_id")
        disabled = item.get("disabled", [])
        if not isinstance(disabled, list):
            raise SettingsError("关闭的通知类型必须是列表")
        if pair in bound_pairs:
            disabled_by_group.setdefault(pair, set()).update(
                kind for kind in disabled if isinstance(kind, str) and kind in notify.GROUP_NOTIFY_KINDS
            )
    merged["group_notify"] = [
        {"platform_id": platform_id, "group_id": group_id, "disabled": sorted(disabled)}
        for (platform_id, group_id), disabled in sorted(disabled_by_group.items()) if disabled
    ]
    for legacy_key in ("muted_checkin_groups", "notify_all_done", "notify_rewards"):
        merged.pop(legacy_key, None)

    times = merged.get("reminder_times")
    if not isinstance(times, list) or not all(isinstance(item, str) for item in times):
        raise SettingsError("提醒时刻必须是时间字符串列表")
    stripped = [item.strip() for item in times]
    parsed_times = [timeutil.parse_hhmm(item) for item in stripped]
    if any(parsed is None for parsed in parsed_times):
        raise SettingsError("提醒时刻格式应为 HH:MM")
    try:
        before_minutes = int(merged.get("claim_before_minutes", 10))
    except (TypeError, ValueError) as exc:
        raise SettingsError("自动签到提前分钟数必须是整数") from exc
    if not 0 <= before_minutes <= 720:
        raise SettingsError("自动签到提前分钟数必须在 0 到 720 之间")
    if any(
        parsed[0] * 60 + parsed[1] <= before_minutes
        for parsed in parsed_times
        if parsed is not None
    ) and before_minutes:
        raise SettingsError("提醒时刻必须晚于自动签到提前时间")
    valid_times = [f"{h:02d}:{m:02d}" for h, m in sorted(set(parsed_times))]  # type: ignore[misc]
    if len(valid_times) != len(stripped):
        raise SettingsError("提醒时刻不能重复")
    if len(valid_times) > 24:
        raise SettingsError("提醒时刻最多设置 24 个")
    merged["reminder_times"] = valid_times
    merged["claim_before_minutes"] = before_minutes

    source = merged.get("claim_time_source", "derive")
    if source not in ("derive", "custom"):
        raise SettingsError("领取时刻来源只能是 derive 或 custom")
    merged["claim_time_source"] = source
    custom_times = merged.get("claim_times")
    if not isinstance(custom_times, list) or not all(
        isinstance(item, str) for item in custom_times
    ):
        raise SettingsError("领取时刻必须是时间字符串列表")
    stripped_custom = [item.strip() for item in custom_times]
    parsed_custom = [timeutil.parse_hhmm(item) for item in stripped_custom]
    if any(parsed is None for parsed in parsed_custom):
        raise SettingsError("领取时刻格式应为 HH:MM")
    # 与提醒时刻同一条 00:10 下限：更早的领取时刻没有意义，也不该被静默接受。
    if any(parsed is not None and parsed <= (0, 10) for parsed in parsed_custom):
        raise SettingsError("领取时刻必须晚于 00:10")
    normalized_custom = [
        f"{h:02d}:{m:02d}" for h, m in sorted(set(parsed_custom))  # type: ignore[misc]
    ]
    if len(normalized_custom) != len(stripped_custom):
        raise SettingsError("领取时刻不能重复")
    if len(normalized_custom) > 24:
        raise SettingsError("领取时刻最多设置 24 个")
    # derive 模式下领取时刻是派生值：写入只会成为过期缓存，一律清空。
    merged["claim_times"] = normalized_custom if source == "custom" else []

    reset = merged.get("month_end_reset_time") or ""
    if not isinstance(reset, str):
        raise SettingsError("月末自动清空时间格式应为 HH:MM，留空表示关闭")
    reset_parsed = timeutil.parse_hhmm(reset) if reset else None
    if reset and reset_parsed is None:
        raise SettingsError("月末自动清空时间格式应为 HH:MM，留空表示关闭")
    merged["month_end_reset_time"] = (
        f"{reset_parsed[0]:02d}:{reset_parsed[1]:02d}" if reset_parsed else ""
    )

    fallback = merged.get("fallback_claim_time", "23:30")
    if not isinstance(fallback, str):
        raise SettingsError("兜底领取时刻格式应为 HH:MM，留空表示关闭")
    fallback = fallback.strip()
    fallback_parsed = timeutil.parse_hhmm(fallback) if fallback else None
    if fallback and fallback_parsed is None:
        raise SettingsError("兜底领取时刻格式应为 HH:MM，留空表示关闭")
    if fallback_parsed and fallback_parsed > (23, 45):
        raise SettingsError("兜底领取时刻不能晚于 23:45")
    merged["fallback_claim_time"] = (
        f"{fallback_parsed[0]:02d}:{fallback_parsed[1]:02d}" if fallback_parsed else ""
    )

    # 兼容旧面板的单时刻写入；新配置优先，持久化只保留新字段。
    if "supercore_reward_default_time" in raw and not any(
        key in raw for key in ("supercore_time_source", "supercore_times")
    ):
        legacy = raw["supercore_reward_default_time"]
        if not isinstance(legacy, str):
            raise SettingsError("超核奖励默认时刻格式应为 HH:MM，留空表示关闭")
        merged["supercore_time_source"] = "custom"
        merged["supercore_times"] = [legacy.strip()] if legacy.strip() else []
    merged.pop("supercore_reward_default_time", None)
    sc_source = merged.get("supercore_time_source", "derive")
    if sc_source not in ("derive", "custom"):
        raise SettingsError("超核领取时刻来源只能是 derive 或 custom")
    sc_before = merged.get("supercore_before_minutes", 9)
    if isinstance(sc_before, bool) or not isinstance(sc_before, (int, str)):
        raise SettingsError("超核奖励提前分钟数必须是整数")
    try:
        sc_before = int(sc_before)
    except ValueError as exc:
        raise SettingsError("超核奖励提前分钟数必须是整数") from exc
    if not 0 <= sc_before <= 720:
        raise SettingsError("超核奖励提前分钟数必须在 0 到 720 之间")
    if sc_source == "derive" and sc_before and any(
        h * 60 + m <= sc_before for h, m in parsed_times
    ):
        raise SettingsError("提醒时刻必须晚于超核奖励提前时间")
    sc_times = merged.get("supercore_times", [])
    if not isinstance(sc_times, list) or not all(isinstance(item, str) for item in sc_times):
        raise SettingsError("超核领取时刻必须是时间字符串列表")
    sc_parsed = [timeutil.parse_hhmm(item.strip()) for item in sc_times]
    if any(item is None for item in sc_parsed):
        raise SettingsError("超核领取时刻格式应为 HH:MM")
    if any(item <= (0, 10) for item in sc_parsed):
        raise SettingsError("超核领取时刻必须晚于 00:10")
    if len(set(sc_parsed)) != len(sc_parsed):
        raise SettingsError("超核领取时刻不能重复")
    if len(sc_parsed) > 24:
        raise SettingsError("超核领取时刻最多设置 24 个")
    merged["supercore_time_source"] = sc_source
    merged["supercore_before_minutes"] = sc_before
    merged["supercore_times"] = (
        [f"{h:02d}:{m:02d}" for h, m in sorted(sc_parsed)] if sc_source == "custom" else []
    )

    for legacy_key in LEGACY_REWARD_TIME_KEYS:
        merged.pop(legacy_key, None)
    if fallback_parsed and reset_parsed and fallback_parsed >= reset_parsed:
        raise SettingsError("兜底领取时刻必须早于月末失效解散时刻")

    check_times = merged.get("activity_link_check_times")
    if not isinstance(check_times, list) or not all(
        isinstance(item, str) for item in check_times
    ):
        raise SettingsError("链接巡检时刻必须是时间字符串列表")
    stripped_checks = [item.strip() for item in check_times]
    parsed_checks = [timeutil.parse_hhmm(item) for item in stripped_checks]
    if any(parsed is None for parsed in parsed_checks):
        raise SettingsError("链接巡检时刻格式应为 HH:MM")
    normalized_checks = [f"{h:02d}:{m:02d}" for h, m in sorted(set(parsed_checks))]  # type: ignore[misc]
    if len(normalized_checks) != len(stripped_checks):
        raise SettingsError("链接巡检时刻不能重复")
    if len(normalized_checks) > 24:
        raise SettingsError("链接巡检时刻最多设置 24 个")
    merged["activity_link_check_times"] = normalized_checks

    credential_check_enabled = merged.get("credential_check_enabled", False)
    if type(credential_check_enabled) is not bool:
        raise SettingsError("凭证巡检开关必须是布尔值")
    credential_check_interval = merged.get("credential_check_interval_minutes", 60)
    if type(credential_check_interval) is int:
        normalized_credential_interval = credential_check_interval
    elif isinstance(credential_check_interval, str) and re.fullmatch(
        r"[+-]?\d+", credential_check_interval.strip()
    ):
        normalized_credential_interval = int(credential_check_interval.strip())
    else:
        raise SettingsError("凭证巡检间隔必须是整数")
    credential_check_interval = normalized_credential_interval
    if not 1 <= credential_check_interval <= 1440:
        raise SettingsError("凭证巡检间隔必须在 1 到 1440 分钟之间")
    merged["credential_check_enabled"] = credential_check_enabled
    merged["credential_check_interval_minutes"] = credential_check_interval

    # 随机波动：每轮在 ±jitter 分钟内随机偏移，避免固定间隔形成自动化特征。
    credential_check_jitter = merged.get("credential_check_jitter_minutes", 20)
    if type(credential_check_jitter) is int:
        normalized_jitter = credential_check_jitter
    elif isinstance(credential_check_jitter, str) and re.fullmatch(
        r"[+-]?\d+", credential_check_jitter.strip()
    ):
        normalized_jitter = int(credential_check_jitter.strip())
    else:
        raise SettingsError("凭证巡检随机波动必须是整数")
    if not 0 <= normalized_jitter <= 1440:
        raise SettingsError("凭证巡检随机波动必须在 0 到 1440 分钟之间")
    # 波动不能吃掉整个间隔，否则间隔失效、退化成无规律请求。
    if normalized_jitter >= credential_check_interval:
        raise SettingsError("凭证巡检随机波动必须小于巡检间隔")
    merged["credential_check_jitter_minutes"] = normalized_jitter

    for key in ("activity_start", "activity_end"):
        value = merged.get(key) or ""
        if not isinstance(value, str) or (value and timeutil.parse_datetime(value) is None):
            raise SettingsError(f"{key} 格式应为 YYYY-MM-DD HH:MM，留空表示尚未解析")
        merged[key] = value

    start = timeutil.parse_datetime(merged.get("activity_start") or "")
    end = timeutil.parse_datetime(merged.get("activity_end") or "")
    if start and end and start >= end:
        raise SettingsError("活动开始时间必须早于结束时间")

    url = merged.get("activity_url") or ""
    if not isinstance(url, str):
        raise SettingsError("活动页地址必须是字符串")
    merged["activity_url"] = _clean_activity_url(url)

    # 0 表示未配置：新装或刚清空活动地址时就是 0，不能因此报错。
    for key in ("act_id", "flow_team_info", "flow_team_points", "flow_quota"):
        try:
            merged[key] = int(merged.get(key) or 0)
        except (TypeError, ValueError) as exc:
            raise SettingsError(f"{key} 必须是整数") from exc
        if merged[key] < 0:
            raise SettingsError(f"{key} 不能为负数")

    flow_map = merged.get("activity_flow_map")
    if not isinstance(flow_map, dict):
        raise SettingsError("活动流程编号必须是对象")
    # 空映射是合法状态：未设置活动地址时没有任何编号可用。
    # 非空时逐项校验，键集合由解析结果决定，不再补内置默认值。
    normalized_flows: dict[str, int] = {}
    for key, value in flow_map.items():
        if not isinstance(key, str) or not key:
            raise SettingsError("活动流程编号的键必须是非空字符串")
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise SettingsError(f"活动流程 {key} 必须是整数") from exc
        if parsed <= 0:
            raise SettingsError(f"活动流程 {key} 必须是正整数")
        normalized_flows[key] = parsed
    merged["activity_flow_map"] = normalized_flows

    if merged.get("card_theme") not in CARD_THEMES:
        raise SettingsError("群卡片配色只能是 light 或 dark")
    if merged.get("web_theme") not in WEB_THEMES:
        raise SettingsError("WebUI 配色只能是 auto、light 或 dark")
    for key in (
        "private_login_enabled",
        "group_login_enabled",
        "auto_team_rewards",
        "daily_claim_enabled",
        "supercore_rewards_enabled",
        "fallback_daily_enabled",
        "fallback_supercore_enabled",
        "credential_check_enabled",
        "notify_link_missing",
    ):
        if type(merged.get(key)) is not bool:
            raise SettingsError(f"{key} 必须是布尔值")
    return merged

class Store:
    def __init__(self, data_dir: str | Path, clock: Callable[[], datetime] = timeutil.now):
        self.data_dir = Path(data_dir)
        self._clock = clock
        self._lock = threading.RLock()
        self._state_write_active = False
        self._state_write_dirty = False
        self.settings_path = self.data_dir / "settings.json"
        self.state_path = self.data_dir / "state.json"
        self.users_path = self.data_dir / "users.json"

        raw_settings_disk = _read_json(self.settings_path)
        loaded_settings = dict(raw_settings_disk or {})
        legacy_notify = any(
            key in loaded_settings for key in ("muted_checkin_groups", "notify_all_done", "notify_rewards", "monthly_summary_time")
        )
        old_muted = loaded_settings.pop("muted_checkin_groups", [])
        if isinstance(old_muted, list):
            existing_groups = loaded_settings.get("group_notify", [])
            if not isinstance(existing_groups, list):
                existing_groups = []
            loaded_settings["group_notify"] = [
                *existing_groups,
                *(
                    {**item, "disabled": ["checkin", "all_done", "tier_congrats"]}
                    for item in old_muted if isinstance(item, dict)
                    and item.get("platform_id") and item.get("group_id")
                ),
            ]
        had_legacy_binding_keys = isinstance(
            loaded_settings.get("bindings"), list
        ) and any(
            isinstance(item, dict) and ("mode" in item or "silent_notify" in item)
            for item in loaded_settings["bindings"]
        )
        had_legacy_reward_keys = False
        for legacy_key in LEGACY_REWARD_TIME_KEYS:
            if legacy_key in loaded_settings:
                had_legacy_reward_keys = True
                legacy_val = loaded_settings.pop(legacy_key, None)
                if isinstance(legacy_val, str) and legacy_val.strip():
                    logger.warning(
                        "[超核签到] 旧全局设置 %s=%r 已丢弃，超核专属奖励已改为按人设置",
                        legacy_key,
                        legacy_val,
                    )
                elif legacy_val not in (None, ""):
                    logger.warning(
                        "[超核签到] 旧全局设置 %s 已丢弃，超核专属奖励已改为按人设置",
                        legacy_key,
                    )
        # 旧版曾把推算结果写成 claim_times 持久化。derive 模式下它是派生值，
        # 读进来只会让推算结果覆盖用户改动，所以继续丢弃；切到 custom 后
        # 这个键才是用户真实设置，必须保留。
        if loaded_settings.get("claim_time_source") != "custom":
            loaded_settings.pop("claim_times", None)
        raw_times = loaded_settings.get("reminder_times")
        if isinstance(raw_times, list):
            kept_times: list[str] = []
            for item in raw_times:
                parsed = timeutil.parse_hhmm(item) if isinstance(item, str) else None
                if parsed is None or parsed <= (0, 10):
                    logger.warning("[超核签到] 丢弃不合规的旧提醒时刻: %r", item)
                    continue
                normalized = f"{parsed[0]:02d}:{parsed[1]:02d}"
                if normalized not in kept_times:
                    kept_times.append(normalized)
            loaded_settings["reminder_times"] = sorted(kept_times)[:24]
        elif "reminder_times" in loaded_settings:
            logger.warning("[超核签到] 丢弃不合规的旧提醒时刻设置")
            loaded_settings.pop("reminder_times", None)
        # 旧实例可能已把月末解散提前到 23:30 之前；不改其重置安排，禁用新增兜底。
        if "fallback_claim_time" not in loaded_settings:
            reset = timeutil.parse_hhmm(loaded_settings.get("month_end_reset_time") or "")
            if reset and reset <= (23, 30):
                loaded_settings["fallback_claim_time"] = ""
                logger.warning("[超核签到] 旧月末解散时刻不晚于 23:30，兜底领取默认关闭")
        self.settings = validate_settings(loaded_settings, copy.deepcopy(DEFAULT_SETTINGS))
        if (
            had_legacy_binding_keys or had_legacy_reward_keys or legacy_notify
            or "supercore_reward_default_time" in loaded_settings
        ) and self.settings_path.exists():
            try:
                self._save_settings()
            except OSError:
                logger.exception("[超核签到] 通知设置迁移写入失败，下次启动重试")
        raw_users_disk = _read_json(self.users_path)
        self.users = _normalize_users(raw_users_disk)
        if isinstance(raw_users_disk, dict) and not self.users.get("issue49_migrated"):
            try:
                self._migrate_issue49_users()
            except OSError:
                logger.exception("[超核签到] 个人设置迁移写入失败，下次启动重试")
        if isinstance(raw_users_disk, dict) and isinstance(raw_users_disk.get("users"), dict) and any(
            "failure_notify" in entry
            for bucket in raw_users_disk["users"].values() if isinstance(bucket, dict)
            for entry in bucket.values() if isinstance(entry, dict)
        ):
            try:
                self._save_users()
            except OSError:
                logger.exception("[超核签到] 个人通知迁移写入失败，下次启动重试")
        self.state = _read_json(self.state_path) or _empty_state(self._month())
        changed = "groups" in self.state
        self.state.pop("groups", None)
        self.state.setdefault("teams", {})
        self.state.setdefault("days", {})
        self.state.setdefault("claims", {})
        self.state.setdefault("notices", {})
        self.state.setdefault("probes", {})
        self.state.setdefault("supercore_rewards", {})
        if "suppressed_teams" not in self.state:
            self.state["suppressed_teams"] = []
            changed = True
        if "member_links" not in self.state:
            self.state["member_links"] = {}
            for team in self.state["teams"].values():
                self._remember_team(team)
            changed = True
        with self._locked(write=True):
            if "groups" in self.state:
                self.state.pop("groups", None)
                changed = True
            for team in self.state["teams"].values():
                if "link" in team:
                    team.pop("link", None)
                    changed = True
                if "congrats_sent" in team:
                    team.pop("congrats_sent", None)
                    changed = True
                if team.get("goal_points") not in rewards.TIER_VALUES:
                    team["goal_points"] = DEFAULT_GOAL_POINTS
                    changed = True
                if not isinstance(team.get("tier_congrats_sent"), list):
                    initial_pts = int(
                        team.get("server_points")
                        if team.get("server_team_id") is not None
                        else (team.get("calibrate") or {}).get("points") or 0
                    )
                    team["tier_congrats_sent"] = [
                        t for t in rewards.TIER_VALUES if initial_pts >= t
                    ]
                    changed = True
                if "monthly_summary_sent" in team:
                    team.pop("monthly_summary_sent", None)
                    changed = True
                calibrate = team.get("calibrate") or {}
                if "date" in calibrate and "at" not in calibrate:
                    # v0.2 只记日期，当天所有标记都计入；换成当天零点保持原口径。
                    team["calibrate"] = {
                        "points": int(calibrate.get("points") or 0),
                        "at": f"{calibrate['date']}T00:00:00+08:00",
                    }
                    changed = True
                if team.get("server_team_id") is not None:
                    leader_name = _leader_team_name(team.get("activity_members") or {})
                    if leader_name and team.get("name") != leader_name:
                        team["name"] = leader_name
                        changed = True
            changed = self._recover_verified_history() or changed
            if changed:
                self._save_state()

    # ---- 基础 ----

    def _month(self) -> str:
        return timeutil.month_of(self._clock())

    def _save_state(self) -> None:
        if self._state_write_active:
            self._state_write_dirty = True
        else:
            _write_json(self.state_path, self.state)

    def _save_settings(self, settings: dict[str, Any] | None = None) -> None:
        updated = self.settings if settings is None else settings
        _write_json(self.settings_path, updated)
        self.settings = updated

    def _save_users(self, users: dict[str, Any] | None = None) -> None:
        updated = self.users if users is None else users
        _write_json(self.users_path, updated)
        self.users = updated
    def _activity_key(self) -> list:
        if not self.settings.get("act_id"):
            return []
        return [
            self.settings["act_id"],
            self.settings.get("activity_start") or "",
            self.settings.get("activity_end") or "",
        ]

    def _team_registrations(self) -> list[dict[str, Any]]:
        """Project the current official teams without copying per-period state."""
        registrations = []
        for team in self.state["teams"].values():
            if team.get("server_team_id") is None:
                continue
            members = team.get("activity_members", {}).values()
            leader = next((mate["uid"] for mate in members if mate.get("leader")), None)
            if leader is not None:
                registrations.append(
                    {
                        "platform_id": team["platform_id"],
                        "group_id": team["group_id"],
                        "leader": leader,
                        "teammates": [mate["uid"] for mate in members if mate["uid"] != leader],
                    }
                )
        return registrations

    def _roll_month(self) -> None:
        now_dt = self._clock()
        self.expire_activity(now_dt)
        month = timeutil.month_of(now_dt)
        key = self._activity_key()
        previous_key = self.state.get("activity_key") or []
        started = timeutil.is_active(
            now_dt, self.settings.get("activity_start") or "",
            self.settings.get("activity_end") or "",
        )
        replaced = bool(key and previous_key and key != previous_key and started)
        if (
            self.state.get("month") == month
            and self.state.get("schema_version") == STATE_SCHEMA_VERSION
            and not replaced
        ):
            if key and not previous_key:
                updated = {**self.state, "activity_key": key}
                _write_json(self.state_path, updated)
                self.state = updated
            return
        rolled = _empty_state(month)
        rolled["member_links"] = self.state.get("member_links", {})
        rolled["activity_key"] = key or previous_key
        if key and key == previous_key and not replaced:
            rolled["suppressed_teams"] = self.state.get("suppressed_teams", [])
            if started:
                rolled["teams"] = self.state.get("teams", {})
        rolled["previous_team_registrations"] = self.state.get("previous_team_registrations", [])
        if not rolled["teams"]:
            rolled["previous_team_registrations"] = (
                self._team_registrations() or rolled["previous_team_registrations"]
            )
        _write_json(self.state_path, rolled)
        self.state = rolled

    @contextmanager
    def _locked(self, *, write: bool = False) -> Iterator[None]:
        with self._lock:
            if not self._state_write_active:
                self._roll_month()
            if not write or self._state_write_active:
                yield
                return
            # Only writers stage a copy; nested changes commit once as one unit.
            previous = self.state
            self.state = copy.deepcopy(previous)
            self._state_write_active = True
            self._state_write_dirty = False
            try:
                yield
                if self._state_write_dirty:
                    _write_json(self.state_path, self.state)
            except BaseException:
                self.state = previous
                raise
            finally:
                self._state_write_active = False
                self._state_write_dirty = False

    def _recover_verified_history(self) -> bool:
        """Recover missed sign-ins only from later, same-day points snapshots."""
        changed = False
        month = self.state["month"]
        for day, teams in self.state["days"].items():
            if not day.startswith(f"{month}-"):
                continue
            for team_id, bucket in teams.items():
                team = self.state["teams"].get(team_id) or {}
                baseline = bucket.get("baseline")
                points = bucket.get("last_points")
                baseline_at = str(bucket.get("baseline_at") or "")
                last_at = str(bucket.get("last_points_at") or "")
                if (
                    team.get("server_team_id") is None
                    or not isinstance(baseline, dict)
                    or not isinstance(points, dict)
                    or baseline_at[:10] != day
                    or last_at[:10] != day
                    or baseline_at >= last_at
                ):
                    continue
                verified = bucket.get("verified")
                if verified is None:
                    verified = {}
                if not isinstance(verified, dict):
                    continue
                dropped = set(bucket.get("points_dropped") or [])
                members = team.get("activity_members") or {}
                for member_id, value in points.items():
                    start = baseline.get(member_id)
                    if (
                        member_id not in members
                        or member_id in dropped
                        or type(start) is not int
                        or type(value) is not int
                        or value - start not in (1, 3)
                    ):
                        continue
                    previous = verified.get(member_id)
                    if previous is not None:
                        if not isinstance(previous, dict) or previous.get("status") != "pending":
                            continue
                        observed_at = str(previous.get("at") or "")
                        if observed_at[:10] != day or observed_at >= last_at:
                            continue
                    verified[member_id] = {
                        "status": "done",
                        "at": last_at,
                        "source": "delta",
                    }
                    bucket["verified"] = verified
                    changed = True
        return changed

    def snapshot(self) -> dict[str, Any]:
        with self._locked():
            return copy.deepcopy(self.state)

    # ---- 设置 ----

    def settings_snapshot(self) -> dict[str, Any]:
        with self._locked():
            return copy.deepcopy(self.settings)

    def update_settings(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._locked():
            merged = validate_settings(raw, self.settings)
            self._save_settings(merged)
            return copy.deepcopy(merged)

    def _clear_activity_settings(self) -> None:
        updated = {
            **self.settings,
            "activity_url": "",
            "act_id": 0,
            "activity_flow_map": {},
            "flow_team_info": 0,
            "flow_team_points": 0,
            "flow_quota": 0,
            "activity_start": "",
            "activity_end": "",
        }
        if updated != self.settings:
            self._save_settings(updated)

    def expire_activity(self, now: datetime | None = None) -> bool:
        """Expire persisted metadata even when the month-end job was missed."""
        with self._lock:
            end_text = self.settings.get("activity_end") or ""
            if (
                not self.settings.get("activity_url")
                or not end_text
                or timeutil.is_active(now or self._clock(), "", end_text)
            ):
                return False
            self._clear_activity_settings()
            logger.info("[超核签到] 活动已过期，已清空本期活动地址与流程编号")
            return True

    def clear_activity_url(self) -> None:
        """Clear the current cycle URL and its flow ids after the month-end reset.

        编号属于某一期活动，地址清空后继续留着只会让插件对着旧编号发请求，
        所以一并清掉，等下次设置地址时重新解析。
        """
        with self._locked():
            self._clear_activity_settings()

    @staticmethod
    def normalize_activity_url(url: str) -> str:
        """只校验并规范化地址，不落盘。

        设置链接要先解析成功才写设置，所以校验与写入必须能分开调用。
        """
        return _clean_activity_url(url)

    def set_activity_url(self, url: str) -> str:
        """Validate and store the activity URL, returning the normalized form."""
        with self._locked():
            normalized = _clean_activity_url(url)
            merged = validate_settings({"activity_url": normalized}, self.settings)
            self._save_settings(merged)
            return normalized

    def is_bound(self, platform_id: str, group_id: str) -> bool:
        with self._locked():
            return any(
                binding["platform_id"] == platform_id and binding["group_id"] == group_id
                for binding in self.settings["bindings"]
            )

    def notify_muted(self, platform_id: str, group_id: str, kind: str) -> bool:
        with self._locked():
            return any(
                item["platform_id"] == platform_id and item["group_id"] == group_id
                and kind in item["disabled"]
                for item in self.settings.get("group_notify") or []
            )

    def set_notify_muted(
        self, platform_id: str, group_id: str, kind: str, muted: bool
    ) -> dict[str, Any]:
        if kind not in notify.GROUP_NOTIFY_KINDS:
            raise SettingsError("未知的群通知类型")
        if type(muted) is not bool:
            raise SettingsError("muted 必须是布尔值")
        with self._locked():
            if not self.is_bound(platform_id, group_id):
                raise SettingsError("只能设置已绑定的群")
            current = copy.deepcopy(self.settings.get("group_notify") or [])
            entry = next((item for item in current if item["platform_id"] == platform_id and item["group_id"] == group_id), None)
            if entry is None:
                entry = {"platform_id": platform_id, "group_id": group_id, "disabled": []}
                current.append(entry)
            disabled = set(entry["disabled"])
            if muted:
                disabled.add(kind)
            else:
                disabled.discard(kind)
            entry["disabled"] = sorted(disabled)
            merged = validate_settings({"group_notify": current}, self.settings)
            self._save_settings(merged)
            return self.settings_snapshot()

    def checkin_muted(self, platform_id: str, group_id: str) -> bool:
        return self.notify_muted(platform_id, group_id, "checkin")

    def set_checkin_muted(self, platform_id: str, group_id: str, muted: bool) -> dict[str, Any]:
        return self.set_notify_muted(platform_id, group_id, "checkin", muted)

    def bind_group(self, platform_id: str, group_id: str) -> bool:
        """绑定一个群；已绑定时返回 False，新增绑定时返回 True。"""
        with self._locked():
            pair = (platform_id, group_id)
            bindings = self.settings["bindings"]
            if any(
                item["platform_id"] == pair[0] and item["group_id"] == pair[1]
                for item in bindings
            ):
                return False
            if len(bindings) >= MAX_BINDINGS:
                raise SettingsError("名额已满")
            merged = validate_settings(
                {"bindings": [*bindings, {"platform_id": platform_id, "group_id": group_id}]},
                self.settings,
            )
            self._save_settings(merged)
            return True

    def unbind_group(self, platform_id: str, group_id: str) -> bool:
        """解除绑定一个群；原已绑定时返回 True，否则返回 False。"""
        with self._locked():
            bindings = self.settings["bindings"]
            kept = [
                item
                for item in bindings
                if not (item["platform_id"] == platform_id and item["group_id"] == group_id)
            ]
            if len(kept) == len(bindings):
                return False
            merged = validate_settings({"bindings": kept}, self.settings)
            self._save_settings(merged)
            return True

    # ---- 个人设置（按平台 + QQ 保存，跨月保留） ----

    def all_user_settings(self) -> list[dict[str, Any]]:
        """列出全部个人设置，供管理页「通知」页签汇总（#40）。

        只读快照：每个元素是 `user_settings` 的返回结构外加 `platform_id` 与 `qq`，
        不包含任何凭证内容。
        """
        with self._lock:
            platforms = [
                (str(platform_id), str(qq))
                for platform_id, bucket in (self.users.get("users") or {}).items()
                if isinstance(bucket, dict)
                for qq in bucket
            ]
        return [
            {"platform_id": platform_id, "qq": qq, **self.user_settings(platform_id, qq)}
            for platform_id, qq in sorted(platforms)
        ]

    def user_settings(self, platform_id: str, qq: str) -> dict[str, Any]:
        """读取指定平台实例与 QQ 的个人设置；不存在时返回默认值。"""
        clean_platform = str(platform_id or "").strip()
        clean_qq = str(qq or "").strip()
        with self._lock:
            stored = (
                self.users.get("users", {})
                .get(clean_platform, {})
                .get(clean_qq)
            )
            if not isinstance(stored, dict):
                result = _default_user_entry()
                result["failure_notify"] = result["notify_kinds"]["failure"]
                return result
            kinds = notify.clean_user_kinds(stored.get("notify_kinds"), stored.get("failure_notify", True))
            result: dict[str, Any] = {
                "notify_kinds": kinds,
                "failure_notify": kinds["failure"],
                "paid_checkin": bool(stored.get("paid_checkin", False)),
                "reminder_windows": _normalize_user_windows(
                    stored.get("reminder_windows", [])
                ),
                "workday_dnd": bool(stored.get("workday_dnd", False)),
                "notify_groups": notify.clean_groups(stored.get("notify_groups")),
                "notify_card": bool(stored.get("notify_card", False)),
            }
            raw_status = str(stored.get("supercore_status") or "unknown").strip()
            status = raw_status if raw_status in SUPERCORE_STATUSES else "unknown"
            if status != "unknown" or "supercore_status" in stored:
                result["supercore_status"] = status
            if stored.get("supercore_checked_at") is not None:
                result["supercore_checked_at"] = stored.get("supercore_checked_at")
            if stored.get("supercore_flow_id") is not None:
                result["supercore_flow_id"] = stored.get("supercore_flow_id")
            if stored.get("supercore_flow_key") is not None:
                result["supercore_flow_key"] = stored.get("supercore_flow_key")
            normalized_times = _normalize_supercore_reward_times(
                stored.get("supercore_reward_times")
            )
            if normalized_times is not None:
                result["supercore_reward_times"] = normalized_times
            for key, value in stored.items():
                if key not in {
                    "failure_notify",
                    "notify_kinds",
                    "paid_checkin",
                    "reminder_windows",
                    "workday_dnd",
                    "notify_groups",
                    "notify_card",
                    "supercore_status",
                    "supercore_checked_at",
                    "supercore_flow_id",
                    "supercore_flow_key",
                    "supercore_reward_times",
                }:
                    result[key] = copy.deepcopy(value)
            return result

    def failure_notify_enabled(self, platform_id: str, qq: str) -> bool:
        return bool(self.user_settings(platform_id, qq).get("failure_notify", True))

    def paid_checkin_enabled(self, platform_id: str, qq: str) -> bool:
        prefs = self.user_settings(platform_id, qq)
        value = prefs.get("paid_checkin_account")
        return value if type(value) is bool else bool(prefs.get("paid_checkin", False))

    def reminder_windows(self, platform_id: str, qq: str) -> list[str]:
        return list(self.user_settings(platform_id, qq).get("reminder_windows") or [])

    def workday_dnd_enabled(self, platform_id: str, qq: str) -> bool:
        return bool(self.user_settings(platform_id, qq).get("workday_dnd", False))

    def notify_groups(self, platform_id: str, qq: str) -> list[dict[str, str]] | None:
        """返回原始订阅值：`None` 表示从未设置，列表表示显式订阅（可能为空）。"""
        return self.user_settings(platform_id, qq).get("notify_groups")

    def notify_card_enabled(self, platform_id: str, qq: str) -> bool:
        return bool(self.user_settings(platform_id, qq).get("notify_card", False))

    def update_user_settings(
        self,
        platform_id: str,
        qq: str,
        *,
        failure_notify: bool | None = None,
        notify_kinds: Any = _UNSET,
        paid_checkin: bool | None = None,
        paid_checkin_account: bool | None = None,
        reminder_windows: str | list[str] | None = None,
        workday_dnd: bool | None = None,
        notify_groups: Any = _UNSET,
        notify_card: bool | None = None,
        supercore_status: str | None = None,
        supercore_checked_at: str | None = _UNSET,  # type: ignore[assignment]
        supercore_flow_id: int | None = _UNSET,  # type: ignore[assignment]
        supercore_flow_key: str | None = _UNSET,  # type: ignore[assignment]
        supercore_reward_times: Any = _UNSET,
    ) -> dict[str, Any]:
        """校验并原子写入指定平台与所有者（QQ 或微信 uid）的个人设置（跨月保留）。"""
        if not isinstance(platform_id, str) or not platform_id.strip():
            raise SettingsError("platform_id 必须是非空字符串")
        clean_qq = str(qq or "").strip()
        if not _valid_user_id(clean_qq):
            raise SettingsError("QQ 号必须是数字字符串")
        if failure_notify is not None and type(failure_notify) is not bool:
            raise SettingsError("失败提醒开关必须是布尔值")
        if notify_kinds is not _UNSET:
            if not isinstance(notify_kinds, dict) or any(
                kind not in notify.USER_NOTIFY_KINDS or type(enabled) is not bool
                for kind, enabled in notify_kinds.items()
            ):
                raise SettingsError("个人通知类型或开关无效")
        if paid_checkin is not None and type(paid_checkin) is not bool:
            raise SettingsError("消费签到开关必须是布尔值")
        if paid_checkin_account is not None and type(paid_checkin_account) is not bool:
            raise SettingsError("账号消费签到开关必须是布尔值")
        if workday_dnd is not None and type(workday_dnd) is not bool:
            raise SettingsError("工作时间免打扰开关必须是布尔值")
        if notify_card is not None and type(notify_card) is not bool:
            raise SettingsError("通知卡片开关必须是布尔值")
        if supercore_status is not None and supercore_status not in SUPERCORE_STATUSES:
            raise SettingsError("超核身份状态无效")
        parsed_windows: list[str] | None = None
        if reminder_windows is not None:
            try:
                parsed_windows = timeutil.parse_reminder_windows(reminder_windows)
            except ValueError as exc:
                raise SettingsError(str(exc)) from exc
        parsed_groups: list[dict[str, str]] | None = None
        if notify_groups is not _UNSET:
            try:
                parsed_groups = notify.parse_groups(notify_groups)
            except notify.NotifyError as exc:
                raise SettingsError(str(exc)) from exc
        parsed_reward_times: dict[str, str] | None = None
        if supercore_reward_times is not _UNSET:
            if supercore_reward_times is None:
                parsed_reward_times = None
            elif not isinstance(supercore_reward_times, dict):
                raise SettingsError("奖励时刻必须是对象")
            else:
                parsed_reward_times = {}
                for task_id, val in supercore_reward_times.items():
                    if task_id not in SUPERCORE_REWARD_TASK_IDS:
                        raise SettingsError(f"未知的超核奖励类型：{task_id}")
                    if val is None or val == "":
                        parsed_reward_times[task_id] = ""
                        continue
                    if not isinstance(val, str):
                        raise SettingsError("奖励时刻格式应为 HH:MM，或填「关」关闭")
                    text = val.strip()
                    if text in {"global", "跟随全局"}:
                        parsed_reward_times[task_id] = "global"
                        continue
                    if text in {"", "关", "关闭", "清除", "清空", "off"}:
                        parsed_reward_times[task_id] = ""
                        continue
                    hhmm = timeutil.parse_hhmm(text)
                    if hhmm is None:
                        raise SettingsError("奖励时刻格式应为 HH:MM（如 21:00），或填「关」关闭")
                    if hhmm <= (0, 10):
                        raise SettingsError("奖励时刻必须晚于 00:10")
                    parsed_reward_times[task_id] = f"{hhmm[0]:02d}:{hhmm[1]:02d}"
        clean_platform = platform_id.strip()
        with self._lock:
            updated = copy.deepcopy(self.users)
            bucket = updated.setdefault("users", {}).setdefault(clean_platform, {})
            existing = bucket.get(clean_qq)
            entry = (
                {
                    **_default_user_entry(),
                    **copy.deepcopy(existing),
                }
                if isinstance(existing, dict)
                else _default_user_entry()
            )
            kinds = notify.clean_user_kinds(entry.get("notify_kinds"), entry.get("failure_notify", True))
            if failure_notify is not None:
                kinds["failure"] = failure_notify
            if notify_kinds is not _UNSET:
                kinds.update(notify_kinds)
            entry["notify_kinds"] = kinds
            entry.pop("failure_notify", None)
            if paid_checkin is not None:
                entry["paid_checkin"] = paid_checkin
            if paid_checkin_account is not None:
                entry["paid_checkin_account"] = paid_checkin_account
            if parsed_windows is not None:
                entry["reminder_windows"] = parsed_windows
            if workday_dnd is not None:
                entry["workday_dnd"] = workday_dnd
            if notify_groups is not _UNSET:
                entry["notify_groups"] = parsed_groups
            if notify_card is not None:
                entry["notify_card"] = notify_card
            if supercore_status is not None:
                entry["supercore_status"] = supercore_status
            if supercore_checked_at is not _UNSET:
                entry["supercore_checked_at"] = supercore_checked_at
            if supercore_flow_id is not _UNSET:
                entry["supercore_flow_id"] = (
                    int(supercore_flow_id) if supercore_flow_id else None
                )
            if supercore_flow_key is not _UNSET:
                entry["supercore_flow_key"] = (
                    str(supercore_flow_key) if supercore_flow_key else None
                )
            if supercore_reward_times is not _UNSET:
                if parsed_reward_times is None:
                    entry["supercore_reward_times"] = None
                else:
                    current_times = dict(
                        _normalize_supercore_reward_times(
                            entry.get("supercore_reward_times")
                        )
                        or {}
                    )
                    current_times.update(parsed_reward_times)
                    entry["supercore_reward_times"] = current_times
            bucket[clean_qq] = entry
            _write_json(self.users_path, updated)
            self.users = updated
            return self.user_settings(clean_platform, clean_qq)
    def set_failure_notify(
        self, platform_id: str, qq: str, enabled: bool
    ) -> dict[str, Any]:
        """写入个人自动领取失败提醒开关，保存在每月重置的 state 之外。"""
        return self.update_user_settings(
            platform_id, qq, failure_notify=enabled
        )

    def set_paid_checkin(
        self, platform_id: str, qq: str, enabled: bool
    ) -> dict[str, Any]:
        """写入个人自动领取消费签到开关，保存在每月重置的 state 之外。"""
        return self.update_user_settings(
            platform_id, qq, paid_checkin_account=enabled
        )

    def _migrate_issue49_users(self) -> None:
        """#49 一次性升级迁移：

        `supercore_reward_times` 中显式存为旧默认值 `21:00` 的默认开启项（每日登录礼、每日分享礼、累登礼），
        因旧版凭证页自动保存与本人手填无法区分，统一清除，改为跟随新的默认时刻（20:50）。
        通过 `issue49_migrated` 保证只执行一次；#50 迁移时保留旧失败提醒的实际值。
        """
        with self._lock:
            updated = copy.deepcopy(self.users)
            for platform_users in (updated.get("users") or {}).values():
                if not isinstance(platform_users, dict):
                    continue
                for entry in platform_users.values():
                    if not isinstance(entry, dict):
                        continue
                    times = entry.get("supercore_reward_times")
                    if isinstance(times, dict):
                        for task_id in SUPERCORE_DEFAULT_ENABLED_TASKS:
                            if times.get(task_id) == "21:00":
                                times.pop(task_id, None)
                        if not times:
                            entry.pop("supercore_reward_times", None)
            updated["issue49_migrated"] = True
            if self.users_path.exists() or updated.get("users"):
                self._save_users(updated)
            else:
                self.users = updated
    def set_reminder_windows(
        self, platform_id: str, qq: str, windows: str | list[str]
    ) -> dict[str, Any]:
        """写入个人提醒时段（空字符串或空列表清除），保存在每月重置的 state 之外。"""
        return self.update_user_settings(
            platform_id, qq, reminder_windows=windows
        )

    def set_workday_dnd(
        self, platform_id: str, qq: str, enabled: bool
    ) -> dict[str, Any]:
        """写入工作时间免打扰开关，保存在每月重置的 state 之外。"""
        return self.update_user_settings(
            platform_id, qq, workday_dnd=enabled
        )

    def can_mention_user(
        self,
        platform_id: str,
        qq: str,
        now_dt: datetime | None = None,
        *,
        holidays_dir: Path | None = None,
    ) -> bool:
        """判断指定时刻是否可以对某成员发起非凭证失效类 @ 提醒。"""
        prefs = self.user_settings(platform_id, qq)
        return timeutil.can_mention_member(
            now_dt or self._clock(), prefs, holidays_dir=holidays_dir
        )

    def supercore_identity(self, platform_id: str, owner_qq: str) -> dict[str, Any]:
        """返回指定平台与所有者的超核身份记录（status / checked_at / flow_id / flow_key）。"""
        prefs = self.user_settings(platform_id, owner_qq)
        status = prefs.get("supercore_status") or "unknown"
        if status not in SUPERCORE_STATUSES:
            status = "unknown"
        return {
            "status": status,
            "checked_at": prefs.get("supercore_checked_at"),
            "flow_id": prefs.get("supercore_flow_id"),
            "flow_key": prefs.get("supercore_flow_key"),
        }

    def record_supercore_identity(
        self,
        platform_id: str,
        owner_qq: str,
        status: str,
        *,
        flow_id: int | None = None,
        flow_key: str | None = None,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        """记录超核或非超核身份判定结果（跨月保留）。"""
        if status not in ("supercore", "non_supercore"):
            raise SettingsError("超核身份状态只能更新为 supercore 或 non_supercore")
        stamp = (at or self._clock()).astimezone(timeutil.TZ).isoformat(
            timespec="seconds"
        )
        return self.update_user_settings(
            platform_id,
            owner_qq,
            supercore_status=status,
            supercore_checked_at=stamp,
            supercore_flow_id=flow_id,
            supercore_flow_key=flow_key,
        )

    def supercore_schedule_times(self) -> list[str]:
        """全局超核领取时刻，与普通签到的来源和偏移量互相独立。"""
        settings = self.settings_snapshot()
        if settings["supercore_time_source"] == "custom":
            return list(settings["supercore_times"])
        return timeutil.derive_claim_times(
            settings["reminder_times"], settings["supercore_before_minutes"]
        )

    def supercore_reward_times(
        self, platform_id: str, owner_qq: str
    ) -> dict[str, str]:
        """个人设置：global 跟随全局、HH:MM 自定义、空字符串关闭。

        确认超核的默认开启项目回显 global，不把全局推算值写成个人时刻。
        """
        prefs = self.user_settings(platform_id, owner_qq)
        status = prefs.get("supercore_status") or "unknown"
        stored = prefs.get("supercore_reward_times") or {}
        result: dict[str, str] = {}
        for task_id in SUPERCORE_REWARD_TASK_IDS:
            if task_id in stored:
                result[task_id] = str(stored[task_id] or "")
            elif status == "supercore":
                result[task_id] = "global" if SUPERCORE_REWARD_DEFAULTS.get(task_id) else ""
            else:
                result[task_id] = ""
        return result

    def effective_supercore_reward_times(
        self, platform_id: str, owner_qq: str
    ) -> dict[str, str]:
        """兼容单时刻接口；实际多时刻调度使用 effective_supercore_reward_schedules。"""
        return {
            task_id: slots[0] if slots else ""
            for task_id, slots in self.effective_supercore_reward_schedules(platform_id, owner_qq).items()
        }

    def effective_supercore_reward_schedules(
        self, platform_id: str, owner_qq: str
    ) -> dict[str, list[str]]:
        """个人单时刻（或关闭）优先；确认超核的默认开启项目继承全局列表。"""
        prefs = self.user_settings(platform_id, owner_qq)
        status = prefs.get("supercore_status") or "unknown"
        if not self.settings_snapshot()["supercore_rewards_enabled"] or status == "non_supercore":
            return {task_id: [] for task_id in SUPERCORE_REWARD_TASK_IDS}
        preferences = self.supercore_reward_times(platform_id, owner_qq)
        defaults = self.supercore_schedule_times()
        return {
            task_id: (list(defaults) if status == "supercore" else [])
            if value == "global" else [value] if value else []
            for task_id, value in preferences.items()
        }

    def set_supercore_reward_times(
        self,
        platform_id: str,
        owner_qq: str,
        updates: dict[str, str],
        *,
        allow_reprobe_non_supercore: bool = False,
    ) -> dict[str, Any]:
        """校验并更新个人超核奖励时刻。非超核玩家拒绝开启任何时刻（关闭允许）。"""
        if not isinstance(updates, dict) or not updates:
            raise SettingsError("请提供要修改的超核奖励时刻")
        prefs = self.user_settings(platform_id, owner_qq)
        status = prefs.get("supercore_status") or "unknown"
        normalized_updates: dict[str, str] = {}
        enabling_any = False
        for task_id, raw_val in updates.items():
            if task_id not in SUPERCORE_REWARD_TASK_IDS:
                raise SettingsError(f"未知的超核奖励类型：{task_id}")
            if raw_val is None or raw_val == "":
                normalized_updates[task_id] = ""
                continue
            if not isinstance(raw_val, str):
                raise SettingsError("奖励时刻格式应为 HH:MM（如 21:00），或填「关」关闭")
            text = raw_val.strip()
            if text in {"global", "跟随全局"}:
                normalized_updates[task_id] = "global"
                enabling_any = True
                continue
            if text in {"", "关", "关闭", "清除", "清空", "off"}:
                normalized_updates[task_id] = ""
                continue
            hhmm = timeutil.parse_hhmm(text)
            if hhmm is None:
                raise SettingsError("奖励时刻格式应为 HH:MM（如 21:00），或填「关」关闭")
            if hhmm <= (0, 10):
                raise SettingsError("奖励时刻必须晚于 00:10")
            normalized_updates[task_id] = f"{hhmm[0]:02d}:{hhmm[1]:02d}"
            enabling_any = True
        if status == "non_supercore" and enabling_any and not allow_reprobe_non_supercore:
            raise SettingsError("你的账号不是超核玩家，超核专属奖励无法领取")
        return self.update_user_settings(
            platform_id,
            owner_qq,
            supercore_reward_times=normalized_updates,
        )
    # ---- 小队 ----

    def teams(self, umo: str | None = None) -> list[dict[str, Any]]:
        with self._locked():
            items = []
            for team_id, team in self.state["teams"].items():
                if umo is not None and team.get("umo") != umo:
                    continue
                items.append({"team_id": team_id, **copy.deepcopy(team)})
            items.sort(key=lambda item: item.get("created_at", ""))
            return items

    def registered_server_team_ids(self) -> set[str]:
        with self._locked():
            return {
                str(team["server_team_id"]) for team in self.state["teams"].values()
                if team.get("server_team_id") is not None
            }

    def get_team(self, team_id: str) -> dict[str, Any] | None:
        with self._locked():
            team = self.state["teams"].get(team_id)
            return {"team_id": team_id, **copy.deepcopy(team)} if team else None

    def team_route_matches(self, team_id: str, umo: str) -> bool:
        with self._locked():
            team = self.state["teams"].get(team_id)
            return team is not None and team["umo"] == umo

    def team_of_member(self, umo: str, qq: str) -> dict[str, Any] | None:
        with self._locked():
            for team_id, team in self.state["teams"].items():
                if team.get("umo") == umo and qq in team.get("members", []):
                    return {"team_id": team_id, **copy.deepcopy(team)}
        return None

    def team_with_member(self, qq: str) -> dict[str, Any] | None:
        """跨群查找提醒队列或服务器对应关系；退出提醒不释放对应关系。"""
        with self._locked():
            for team_id, team in self.state["teams"].items():
                mapped = {
                    member.get("reminder_qq")
                    for member in team.get("activity_members", {}).values()
                }
                if qq in team.get("members", []) or qq in mapped:
                    return {"team_id": team_id, **copy.deepcopy(team)}
        return None

    def create_team(
        self,
        *,
        umo: str,
        platform_id: str,
        group_id: str,
        registrant: str,
        name: str,
        points: int = 0,
        activity: dict[str, Any] | None = None,
        group_members: list[dict[str, Any]] | None = None,
        initial_mappings: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        with self._locked(write=True):
            if self.team_with_member(registrant):
                raise TeamError("你已经在某个小队中")
            now_dt = self._clock()
            team_id = uuid.uuid4().hex[:12]
            team = {
                "umo": umo,
                "platform_id": platform_id,
                "group_id": group_id,
                "registrant": registrant,
                "name": name,
                "members": [registrant],
                "formed_on": timeutil.today(now_dt),
                "calibrate": {"points": max(0, int(points)), "at": now_dt.isoformat(timespec="seconds")},
                "captain_qq": None,
                "server_team_id": None,
                "opted_out": [],
                "goal_points": DEFAULT_GOAL_POINTS,
                "tier_congrats_sent": [
                    t for t in rewards.TIER_VALUES if max(0, int(points)) >= t
                ],
                "created_at": now_dt.isoformat(timespec="seconds"),
            }
            if activity is not None:
                team = self._activity_team(
                    team_id,
                    team,
                    activity,
                    group_members or [],
                    initial_mappings=initial_mappings,
                )
                if registrant not in team["members"]:
                    raise TeamError("建队人未对应到当前群成员，请稍后重试")
                team["tier_congrats_sent"] = [
                    t
                    for t in rewards.TIER_VALUES
                    if int(team.get("server_points") or 0) >= t
                ]
                self._record_points_snapshot(team_id, team)
            self._replace_team(team_id, team)
            return {"team_id": team_id, **copy.deepcopy(team)}

    def _remember_team(self, team: dict[str, Any]) -> None:
        links = self.state.setdefault("member_links", {})
        opted_out = set(team.get("opted_out", []))
        for member in (team.get("activity_members") or {}).values():
            qq = member.get("reminder_qq")
            if not qq:
                continue
            links[member["uid"]] = {
                "platform_id": team["platform_id"],
                "group_id": team["group_id"],
                "qq": qq,
                "mapping_source": member.get("mapping_source"),
                "notification_mode": member.get("notification_mode", "team"),
                "queued": qq not in opted_out,
                "goal_points": team.get("goal_points", DEFAULT_GOAL_POINTS),
            }

    def member_links(self) -> dict[str, dict[str, Any]]:
        with self._locked():
            return copy.deepcopy(self.state.get("member_links", {}))

    def previous_team_groups(self, snapshot: dict[str, Any]) -> list[tuple[str, str]]:
        """One candidate per matching former roster, even when groups coincide."""
        members = snapshot["activity_members"].values()
        leader = next(mate["uid"] for mate in members if mate["leader"])
        teammates = {mate["uid"] for mate in members if mate["uid"] != leader}
        with self._locked():
            return [
                (registration["platform_id"], registration["group_id"])
                for registration in self.state.get("previous_team_registrations", [])
                if registration["leader"] == leader
                and not teammates.isdisjoint(registration["teammates"])
            ]

    def _detach_members(self, uids: set[str], *, except_team: str | None = None) -> None:
        for team_id, current in list(self.state["teams"].items()):
            if team_id == except_team:
                continue
            removed = {
                key for key, mate in (current.get("activity_members") or {}).items()
                if mate["uid"] in uids
            }
            if not removed:
                continue
            team = copy.deepcopy(current)
            for member in team["activity_members"].values():
                member.setdefault("notification_mode", "team")
            team["auto_registered"] = True
            qqs = {team["activity_members"][key].get("reminder_qq") for key in removed}
            for key in removed:
                team["activity_members"].pop(key)
                team.get("gift_states", {}).pop(key, None)
            team["activity_order"] = [key for key in team["activity_order"] if key not in removed]
            team["members"] = [qq for qq in team["members"] if qq not in qqs]
            if team.get("captain_qq") in qqs:
                team["captain_qq"] = None
            # 只确认这些成员已离队，余下名单未经重新核验，不能继续催签。
            team.update(self._formation_fields(current, {
                "formation_state": "unknown",
                "current_mate": len(team["activity_members"]),
                "limit_mate": current.get("limit_mate", MAX_TEAM_MEMBERS),
            }))
            team["points_updated"] = False
            self._day_bucket(team_id)["all_done_sent"] = False
            if team["activity_members"]:
                self._replace_team(team_id, team)
            else:
                self.delete_team(team_id, suppress_recovery=False)

    def record_no_team(self, owner: str) -> None:
        with self._locked(write=True):
            self._detach_members({owner})

    def register_discovered_team(
        self, snapshot: dict[str, Any], *, platform_id: str, group_id: str,
        registrant: str, group_members: list[dict[str, Any]],
        initial_mappings: dict[str, str] | None = None,
        explicit_source_group: str | None = None,
    ) -> dict[str, Any] | None:
        """Reuse discovery mapping; an explicit source makes registration insert-only."""
        with self._locked(write=True):
            if not self.is_bound(platform_id, group_id):
                if explicit_source_group is not None:
                    raise TeamError("目标群未在当前 Bot 下绑定")
                return None
            if explicit_source_group is not None and not self.is_bound(
                platform_id, explicit_source_group
            ):
                raise TeamRouteConflict("凭证来源群已变更，请刷新后重试")
            server_id = snapshot["server_team_id"]
            suppressed = self.state["suppressed_teams"]
            if server_id in suppressed and explicit_source_group is None:
                return None
            existing = next((
                (key, team) for key, team in self.state["teams"].items()
                if team.get("server_team_id") == server_id
            ), None)
            if existing:
                if explicit_source_group is not None:
                    raise TeamRouteConflict("这个官方小队已登记，请刷新后重试")
                team_id, current = existing
                if not current.get("auto_registered"):
                    current = {**current, "auto_registered": True}
                if (current["platform_id"], current["group_id"]) != (platform_id, group_id):
                    return None
            else:
                team_id = uuid.uuid4().hex[:12]
                current = {
                    "umo": f"{platform_id}:GroupMessage:{group_id}",
                    "platform_id": platform_id, "group_id": group_id,
                    "registrant": registrant, "name": "", "members": [],
                    "opted_out": [], "server_team_id": None,
                    "auto_registered": True,
                    "goal_points": DEFAULT_GOAL_POINTS,
                    "created_at": self._clock().isoformat(timespec="seconds"),
                }
            self._detach_members(
                {mate["uid"] for mate in snapshot["activity_members"].values()},
                except_team=team_id,
            )
            team = self._activity_team(
                team_id, current, snapshot, group_members,
                initial_mappings=initial_mappings,
            )
            if explicit_source_group is not None:
                # An old mapping outside the selected scope must not change a
                # personal route into a team route with no recipient.
                for member in team["activity_members"].values():
                    if not member.get("reminder_qq"):
                        member["notification_mode"] = "personal"
                if server_id in suppressed:
                    suppressed.remove(server_id)
            if not existing:
                uids = {mate["uid"] for mate in snapshot["activity_members"].values()}
                goals = [
                    link["goal_points"] for uid, link in self.state["member_links"].items()
                    if uid in uids and link.get("notification_mode") == "team"
                    and link.get("goal_points") in rewards.TIER_VALUES
                ]
                team["goal_points"] = min(goals, default=DEFAULT_GOAL_POINTS)
                team["tier_congrats_sent"] = [
                    tier for tier in rewards.TIER_VALUES
                    if int(team.get("server_points") or 0) >= tier
                ]
            self._record_points_snapshot(team_id, team)
            self._replace_team(team_id, team)
            return {"team_id": team_id, **copy.deepcopy(team)}

    def _replace_team(self, team_id: str, team: dict[str, Any]) -> None:
        """Stage a complete team in the enclosing state transaction."""
        if team.get("auto_registered"):
            team["notifications_enabled"] = any(
                member.get("notification_mode") == "team" and member.get("reminder_qq")
                for member in (team.get("activity_members") or {}).values()
            )
        self.state["teams"][team_id] = team
        self._remember_team(team)
        self._save_state()
    def _formation_fields(self, current: dict, snapshot: dict) -> dict:
        now = self._clock().astimezone(timeutil.TZ).isoformat(timespec="seconds")
        state = snapshot.get("formation_state", "unknown")
        observed = current.get("ready_observed_at") or ""
        waiting = bool(current.get("formation_waiting"))
        catchup = current.get("formation_catchup_day") or ""
        if state == "ready":
            observed = observed or now
            if waiting:
                catchup = timeutil.today(self._clock())
            waiting = False
        else:
            waiting = True
        return {
            "formation_state": state,
            "current_mate": snapshot.get("current_mate", len(snapshot.get("activity_members", {}))),
            "limit_mate": snapshot.get("limit_mate", MAX_TEAM_MEMBERS),
            "confirmed": snapshot.get("confirmed", False),
            "ready_observed_at": observed,
            "formed_on": observed[:10],
            "formed_on_source": "observed" if observed else "",
            "formation_waiting": waiting,
            "formation_catchup_day": catchup,
        }

    def record_team_formation(self, team_id: str, snapshot: dict) -> None:
        with self._locked(write=True):
            team = self.state["teams"].get(team_id)
            if team is None or team.get("server_team_id") != snapshot["server_team_id"]:
                raise TeamError("服务器队伍与已绑定的小队不一致")
            fields = self._formation_fields(team, snapshot)
            if any(team.get(key) != value for key, value in fields.items()):
                team.update(fields)
                if not formation.ready(team):
                    self._day_bucket(team_id)["all_done_sent"] = False
                self._save_state()


    def _activity_team(
        self,
        team_id: str,
        current: dict[str, Any],
        snapshot: dict[str, Any],
        group_members: list[dict[str, Any]],
        *,
        initial_mappings: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        server_id = snapshot["server_team_id"]
        if current.get("server_team_id") not in (None, server_id):
            raise TeamError("服务器队伍与已绑定的小队不一致")
        if any(
            key != team_id and value.get("server_team_id") == server_id
            for key, value in self.state["teams"].items()
        ):
            raise TeamError("这个服务器队伍已登记，请联系群管理员")
        team = copy.deepcopy(current)
        previous = team.get("activity_members", {})
        team.update(copy.deepcopy(snapshot))
        team.update(self._formation_fields(current, snapshot))
        if not snapshot.get("points_updated", "server_points" in snapshot):
            team.setdefault("server_points", None)
            team.setdefault("synced_at", None)
            old_by_uid = {mate["uid"]: mate for mate in previous.values()}
            for member in team.get("activity_members", {}).values():
                old = old_by_uid.get(member["uid"], {})
                if "points" in old:
                    member["points"] = old["points"]
        old_roster = {mate["uid"] for mate in previous.values()}
        new_roster = {mate["uid"] for mate in team.get("activity_members", {}).values()}
        if old_roster != new_roster or not formation.ready(team):
            self._day_bucket(team_id)["all_done_sent"] = False
        reused_ids = {
            key for key, mate in previous.items()
            if key in team["activity_members"]
            and mate["uid"] != team["activity_members"][key]["uid"]
        }
        if reused_ids:
            for day in self.state["days"].values():
                bucket = day.get(team_id, {})
                for field in ("baseline", "last_points", "verified"):
                    for key in reused_ids:
                        bucket.get(field, {}).pop(key, None)
        team.pop("link", None)
        present = _group_qqs(group_members)
        used: set[str] = set()
        members = team["activity_members"]

        def available(qq: str) -> bool:
            occupied = self.team_with_member(qq)
            return qq not in used and (
                occupied is None or occupied["team_id"] == team_id
            )

        for member in members.values():
            member["reminder_qq"] = None
            member["mapping_source"] = None
            old = next((mate for mate in previous.values() if mate["uid"] == member["uid"]), {})
            if "notification_mode" in old:
                member["notification_mode"] = old["notification_mode"]
        if team.get("auto_registered"):
            links = self.state.get("member_links", {})
            for member in members.values():
                old = next((
                    mate for mate in previous.values() if mate["uid"] == member["uid"]
                ), None)
                link = links.get(member["uid"])
                member["notification_mode"] = (
                    old.get("notification_mode", "team") if old is not None
                    else (link or {}).get("notification_mode", "personal")
                )
                if link is not None:
                    target = link.get("qq")
                    if (
                        link["platform_id"] == team["platform_id"]
                        and (
                            link["group_id"] == team["group_id"]
                            or link.get("notification_mode") == "personal"
                        )
                        and target in present and available(target)
                    ):
                        member.update(
                            reminder_qq=target, mapping_source=link.get("mapping_source")
                        )
                        used.add(target)
        # Explicit manual/QR mapping takes precedence over default same-QQ auto mapping.
        if initial_mappings:
            for member_id in team["activity_order"]:
                member = members[member_id]
                target = initial_mappings.get(member["uid"])
                if (
                    target and target in present and available(target)
                    and (not team.get("auto_registered") or member["uid"] not in links)
                ):
                    member.update(reminder_qq=target, mapping_source="manual")
                    used.add(target)
        for member_id in team["activity_order"]:
            member = members[member_id]
            old = previous.get(member_id, {})
            qq = old.get("reminder_qq")
            if (
                member["reminder_qq"] is None
                and old.get("mapping_source") == "manual"
                and old.get("uid") == member["uid"]
                and qq
                and available(qq)
            ):
                member.update(reminder_qq=qq, mapping_source="manual")
                used.add(qq)
        for member_id in team["activity_order"]:
            member = members[member_id]
            qq = member["uid"]
            old = previous.get(member_id, {})
            already_auto = (
                old.get("mapping_source") == "auto"
                and old.get("uid") == qq
                and old.get("reminder_qq") == qq
            )
            if (
                member["reminder_qq"] is None
                and (qq in present or already_auto)
                and available(qq)
                and (not team.get("auto_registered") or qq not in links)
            ):
                member.update(reminder_qq=qq, mapping_source="auto")
                used.add(qq)
        opted_out = set(team.get("opted_out", []))
        if team.get("auto_registered"):
            for member in members.values():
                link = links.get(member["uid"])
                if link and member.get("reminder_qq"):
                    if link.get("queued"):
                        opted_out.discard(member["reminder_qq"])
                    else:
                        opted_out.add(member["reminder_qq"])
            team["opted_out"] = sorted(opted_out)
            team["notifications_enabled"] = any(
                member.get("notification_mode") == "team"
                and member.get("reminder_qq")
                for member in members.values()
            )
        team["members"] = [
            members[member_id]["reminder_qq"]
            for member_id in team["activity_order"]
            if members[member_id]["reminder_qq"] in present
            and members[member_id]["reminder_qq"] not in opted_out
            and members[member_id].get("notification_mode") != "personal"
        ]
        team["captain_qq"] = next(
            (member["reminder_qq"] for member in members.values() if member["leader"]),
            None,
        )
        team["name"] = _leader_team_name(members) or team.get("name") or "活动小队"
        now_dt = self._clock()
        month = timeutil.month_of(now_dt)
        previous_gifts = team.get("gift_states", {})
        previous_gifts_by_uid = {
            mate["uid"]: previous_gifts.get(key, {})
            for key, mate in previous.items()
        }
        team["gift_states"] = {
            member_id: previous_gifts_by_uid[member["uid"]]
            if previous_gifts_by_uid.get(member["uid"], {}).get("month") == month
            else {
                "status": "unopened" if now_dt.day < 8 else "unknown",
                "checkin": "unknown",
                "checked_at": None,
                "month": month,
                "rewards": {
                    str(points): "unknown" for points in (10, 50, 100, 200, 300)
                },
            }
            for member_id, member in members.items()
        }
        team.setdefault("pending_invalid_owners", [])
        return team

    def _record_points_snapshot(
        self,
        team_id: str,
        team: dict[str, Any],
        *,
        as_baseline: bool = False,
    ) -> None:
        if team.get("points_updated") is False:
            return
        synced_at = str(team.get("synced_at") or "")
        day = synced_at[:10] or timeutil.today(self._clock())
        bucket = self._day_bucket(team_id, day)
        prev_last = (
            bucket.get("last_points")
            if isinstance(bucket.get("last_points"), dict)
            else {}
        )
        dropped = set(bucket.get("points_dropped") or [])
        pts = {
            str(member_id): int(member.get("points") or 0)
            for member_id, member in (team.get("activity_members") or {}).items()
            if member.get("points") is not None
        }
        for member_id, value in pts.items():
            if member_id in prev_last and value < int(prev_last[member_id]):
                dropped.add(member_id)
            elif member_id in prev_last and value >= int(prev_last[member_id]):
                dropped.discard(member_id)
        if as_baseline:
            dropped.clear()
        if dropped:
            bucket["points_dropped"] = sorted(dropped)
        else:
            bucket.pop("points_dropped", None)
        bucket["last_points"] = dict(pts)
        bucket["last_points_at"] = synced_at
        if as_baseline:
            bucket["baseline"] = dict(pts)
            bucket["baseline_at"] = synced_at
        baseline, baseline_early = self.baseline_for_day(team_id, day)
        if baseline is not None:
            for member_id, value in pts.items():
                if member_id not in baseline:
                    continue
                delta = value - int(baseline[member_id])
                if member_id in dropped or delta not in {0, 1, 2, 3}:
                    self._log_delta_anomaly(
                        team_id,
                        day,
                        member_id,
                        delta=delta,
                        baseline_early=baseline_early,
                    )

    def _log_delta_anomaly(
        self,
        team_id: str,
        day: str,
        member_id: str,
        *,
        delta: int,
        baseline_early: bool,
    ) -> None:
        bucket = self._day_bucket(team_id, day)
        logged = set(bucket.get("anomaly_logged") or [])
        baseline_tag = "fallback" if baseline_early else "today"
        key = f"{member_id}:{delta}:{baseline_tag}"
        if key in logged:
            return
        logged.add(key)
        bucket["anomaly_logged"] = sorted(logged)
        logger.warning(
            "[超核签到] stage=delta_anomaly delta=%d baseline=%s",
            delta,
            baseline_tag,
        )
    def bind_activity(
        self,
        team_id: str,
        snapshot: dict[str, Any],
        group_members: list[dict[str, Any]],
        *,
        initial_mappings: dict[str, str] | None = None,
        as_baseline: bool = False,
    ) -> dict[str, Any]:
        with self._locked(write=True):
            current = self.state["teams"].get(team_id)
            if current is None:
                raise TeamError("小队不存在")
            was_manual = current.get("server_team_id") is None
            team = self._activity_team(
                team_id,
                current,
                snapshot,
                group_members,
                initial_mappings=initial_mappings,
            )
            if was_manual:
                team["tier_congrats_sent"] = [
                    t
                    for t in rewards.TIER_VALUES
                    if int(team.get("server_points") or 0) >= t
                ]
            self._record_points_snapshot(
                team_id, team, as_baseline=as_baseline
            )
            self._replace_team(team_id, team)
            return {"team_id": team_id, **copy.deepcopy(team)}

    def record_daily_baseline(
        self,
        team_id: str,
        points_map: dict[str, int],
        *,
        total_points: int | None = None,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        """Record 00:00 daily points baseline and update current member points."""
        with self._locked(write=True):
            current = self.state["teams"].get(team_id)
            if current is None or current.get("server_team_id") is None:
                raise TeamError("服务器小队不存在")
            stamp_dt = (at or self._clock()).astimezone(timeutil.TZ)
            stamp = stamp_dt.isoformat(timespec="seconds")
            day = timeutil.today(stamp_dt)
            team = copy.deepcopy(current)
            members = team.get("activity_members", {})
            for member_id, value in points_map.items():
                key = str(member_id)
                if key in members:
                    members[key]["points"] = max(0, int(value))
            if total_points is not None:
                team["server_points"] = max(0, int(total_points))
            team["synced_at"] = stamp
            team["points_updated"] = True
            team["points_error"] = None
            self._record_points_snapshot(team_id, team, as_baseline=True)
            self._replace_team(team_id, team)
            return {"team_id": team_id, **copy.deepcopy(team)}

    def record_points_only(
        self,
        team_id: str,
        points_map: dict[str, int] | None,
        *,
        total_points: int | None = None,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        """Update scores without a baseline; None means member scores are unknown."""
        with self._locked(write=True):
            current = self.state["teams"].get(team_id)
            if current is None or current.get("server_team_id") is None:
                raise TeamError("服务器小队不存在")
            stamp_dt = (at or self._clock()).astimezone(timeutil.TZ)
            stamp = stamp_dt.isoformat(timespec="seconds")
            team = copy.deepcopy(current)
            members = team.get("activity_members", {})
            if points_map is None:
                for member in members.values():
                    member.pop("points", None)
            else:
                for member_id, value in points_map.items():
                    key = str(member_id)
                    if key in members:
                        members[key]["points"] = max(0, int(value))
            if total_points is not None:
                team["server_points"] = max(0, int(total_points))
            team["synced_at"] = stamp
            team["points_updated"] = True
            team["points_error"] = None
            self._record_points_snapshot(team_id, team, as_baseline=False)
            self._replace_team(team_id, team)
            return {"team_id": team_id, **copy.deepcopy(team)}

    def baseline_for_day(
        self, team_id: str, day: str | None = None
    ) -> tuple[dict[str, int] | None, bool]:
        """Return (baseline_points_by_member_id, is_early_fallback)."""
        with self._locked():
            target = day or timeutil.today(self._clock())
            today_bucket = self.state["days"].get(target, {}).get(team_id, {})
            if isinstance(today_bucket.get("baseline"), dict):
                return copy.deepcopy(today_bucket["baseline"]), False
            try:
                prev_day = (
                    datetime.strptime(target, "%Y-%m-%d").date()
                    - timedelta(days=1)
                ).strftime("%Y-%m-%d")
            except ValueError:
                return None, False
            prev_bucket = self.state["days"].get(prev_day, {}).get(team_id, {})
            for field in ("last_points", "baseline"):
                if isinstance(prev_bucket.get(field), dict):
                    return copy.deepcopy(prev_bucket[field]), True
            return None, False
    def map_member(
        self, team_id: str, member_id: str, qq: str, group_members: list[dict[str, Any]],
        *, join_reminder: bool = True,
    ) -> dict[str, Any]:
        with self._locked(write=True):
            current = self.state["teams"].get(team_id)
            if current is None:
                raise TeamError("小队不存在")
            team = copy.deepcopy(current)
            members = team.get("activity_members", {})
            member = members.get(str(member_id))
            if member is None:
                raise TeamError("活动队员不存在")
            if qq not in _group_qqs(group_members):
                raise TeamError("只能对应已绑定群的成员")
            if any(
                key != str(member_id) and value.get("reminder_qq") == qq
                for key, value in members.items()
            ):
                raise TeamError("这个群成员已经对应另一位活动队员")
            existing = self.team_with_member(qq)
            if existing and existing["team_id"] != team_id:
                raise TeamError("这个 QQ 已在其他小队中")
            old_qq = member.get("reminder_qq")
            link = self.state.get("member_links", {}).get(member["uid"])
            if not join_reminder and (
                old_qq not in (None, qq)
                or link is not None and link.get("qq") != qq
            ):
                return {"team_id": team_id, **copy.deepcopy(team)}
            member.update(reminder_qq=qq, mapping_source="manual")
            if not join_reminder and old_qq is None:
                member["notification_mode"] = (link or {}).get("notification_mode", "personal")
            if join_reminder:
                member["notification_mode"] = "team"
                team["notifications_enabled"] = True
            if old_qq and old_qq != qq and old_qq in team["members"]:
                team["members"].remove(old_qq)
            if join_reminder:
                if qq not in team["members"]:
                    team["members"].append(qq)
                team["opted_out"] = [
                    value for value in team.get("opted_out", []) if value != qq
                ]
            if member["leader"]:
                team["captain_qq"] = qq
            self._replace_team(team_id, team)
            return {"team_id": team_id, **copy.deepcopy(team)}

    def unmap_member(
        self, team_id: str, member_id: str, *, expected_qq: str | None = None
    ) -> dict[str, Any]:
        """解除当前对应和提醒关联，保留服务器成员、凭证与签到奖励历史。"""
        with self._locked(write=True):
            current = self.state["teams"].get(team_id)
            if current is None:
                raise TeamError("小队不存在")
            team = copy.deepcopy(current)
            member = team.get("activity_members", {}).get(str(member_id))
            if member is None:
                raise TeamError("活动队员不存在")
            qq = member.get("reminder_qq")
            if not qq:
                raise TeamError("该活动队员没有对应关系")
            if expected_qq is not None and qq != expected_qq:
                raise TeamError("对应关系已变更，请刷新后重新确认")
            member.update(reminder_qq=None, mapping_source=None)
            link = self.state.setdefault("member_links", {}).get(member["uid"])
            if link is not None:
                link.update(qq=None, queued=False)
            team["members"] = [value for value in team["members"] if value != qq]
            team["opted_out"] = [value for value in team.get("opted_out", []) if value != qq]
            if member.get("leader"):
                team["captain_qq"] = None
            self._replace_team(team_id, team)
            return {"team_id": team_id, **copy.deepcopy(team)}

    def clear_owner_observations(self, team_id: str, owner_qq: str) -> None:
        """Forget current personal quotas on explicit deletion; retain verified history."""
        with self._locked(write=True):
            current = self.state["teams"].get(team_id)
            if current is None:
                return
            states = copy.deepcopy(current.get("gift_states", {}))
            changed = False
            for member_id, member in current.get("activity_members", {}).items():
                if member["uid"] == owner_qq and member_id in states:
                    states.pop(member_id)
                    changed = True
            if changed:
                self.update_team(team_id, gift_states=states)

    def mark_credential_invalid(self, team_id: str, owner_qq: str) -> None:
        """Record pending invalidation notice while retaining last known reward states."""
        with self._locked(write=True):
            current = self.state["teams"].get(team_id)
            if current is None:
                return
            team = copy.deepcopy(current)
            states = team.get("gift_states", {})
            for member_id, member in team.get("activity_members", {}).items():
                if member.get("uid") == owner_qq and member_id in states:
                    states[member_id]["checkin"] = "unknown"
                    states[member_id]["credential_revision"] = None
            team["pending_invalid_owners"] = sorted(
                set(team.get("pending_invalid_owners", [])) | {owner_qq}
            )
            self._replace_team(team_id, team)
    def acknowledge_invalid_owners(self, team_id: str, owners: list[str]) -> None:
        with self._locked(write=True):
            current = self.state["teams"].get(team_id)
            if current is None:
                return
            team = copy.deepcopy(current)
            team["pending_invalid_owners"] = [
                qq for qq in team.get("pending_invalid_owners", []) if qq not in owners
            ]
            self._replace_team(team_id, team)

    def clear_invalid_owner(self, owner_qq: str) -> None:
        with self._locked(write=True):
            for team_id, current in list(self.state["teams"].items()):
                pending = current.get("pending_invalid_owners") or []
                if owner_qq in pending:
                    team = copy.deepcopy(current)
                    team["pending_invalid_owners"] = [
                        qq for qq in pending if qq != owner_qq
                    ]
                    self._replace_team(team_id, team)
            changed = False
            for day_bucket in self.state.get("notices", {}).values():
                if not isinstance(day_bucket, dict):
                    continue
                owner_bucket = day_bucket.get(str(owner_qq))
                if isinstance(owner_bucket, dict) and "invalid_credential" in owner_bucket:
                    owner_bucket.pop("invalid_credential", None)
                    changed = True
            if changed:
                self._save_state()

    def move_team_group(
        self, team_id: str, *, platform_id: str, from_group_id: str, group_id: str
    ) -> bool:
        with self._locked(write=True):
            team = self.state["teams"].get(team_id)
            if team is None:
                return False
            if (team["platform_id"], team["group_id"]) != (platform_id, from_group_id):
                raise TeamRouteConflict("小队登记群已变更，请刷新后重试")
            if group_id == from_group_id:
                raise TeamError("目标群不能与当前登记群相同")
            if not self.is_bound(platform_id, group_id):
                raise TeamError("目标群未在当前 Bot 下绑定")
            team["group_id"] = group_id
            team["umo"] = f"{platform_id}:GroupMessage:{group_id}"
            self._replace_team(team_id, team)
            return True

    def delete_team(self, team_id: str, *, suppress_recovery: bool = True) -> bool:
        with self._locked(write=True):
            team = self.state["teams"].pop(team_id, None)
            removed = team is not None
            if team and suppress_recovery and team.get("server_team_id") is not None:
                blocked = self.state.setdefault("suppressed_teams", [])
                if team["server_team_id"] not in blocked:
                    blocked.append(team["server_team_id"])
            if removed:
                for day in self.state["days"].values():
                    day.pop(team_id, None)
                self._save_state()
            return removed

    def retire_activity_teams(self) -> None:
        """Preserve registration groups before the scheduled month-end cleanup."""
        with self._locked(write=True):
            registrations = self._team_registrations()
            if registrations:
                self.state["previous_team_registrations"] = registrations
            for team_id in tuple(self.state["teams"]):
                self.delete_team(team_id, suppress_recovery=False)

    def join_team(self, team_id: str, qq: str) -> None:
        with self._locked(write=True):
            team = self.state["teams"].get(team_id)
            if team is None:
                raise TeamError("小队不存在")
            if team.get("server_team_id") is not None and not any(
                member.get("reminder_qq") == qq
                for member in team.get("activity_members", {}).values()
            ):
                raise TeamError("请先把活动队员对应到这个群成员")
            if qq in team["members"]:
                return
            existing = self.team_with_member(qq)
            if existing and existing["team_id"] != team_id:
                raise TeamError("这个 QQ 已在其他小队中")
            if len(team["members"]) >= MAX_TEAM_MEMBERS:
                raise TeamError(f"小队已满（最多 {MAX_TEAM_MEMBERS} 人）")
            if qq in team.get("opted_out", []):
                team["opted_out"].remove(qq)
            for member in (team.get("activity_members") or {}).values():
                if member.get("reminder_qq") == qq and team.get("auto_registered"):
                    member["notification_mode"] = "team"
                    team["notifications_enabled"] = True
            team["members"].append(qq)
            self._remember_team(team)
            self._save_state()

    def leave_team(self, team_id: str, qq: str) -> None:
        with self._locked(write=True):
            team = self.state["teams"].get(team_id)
            if team is None:
                raise TeamError("小队不存在")
            if qq not in team["members"]:
                raise TeamError("你不在这个小队中")
            if len(team["members"]) <= 1 and team.get("server_team_id") is None:
                raise TeamError("最后一名队员请使用“解散”删除小队")
            team["members"].remove(qq)
            team["opted_out"] = sorted(set(team.get("opted_out", [])) | {qq})
            self._remember_team(team)
            today_bucket = self.state["days"].get(timeutil.today(self._clock()), {})
            if team_id in today_bucket:
                today_bucket[team_id].get("done", {}).pop(qq, None)
            self._save_state()

    def update_team(self, team_id: str, **changes: Any) -> dict[str, Any]:
        with self._locked(write=True):
            team = self.state["teams"].get(team_id)
            if team is None:
                raise TeamError("小队不存在")
            for key, value in changes.items():
                if key in {"members", "umo", "created_at", "link", "congrats_sent"}:
                    raise TeamError(f"不允许修改 {key}")
                team[key] = value
            if "goal_points" in changes:
                self._remember_team(team)
            self._save_state()
            return {"team_id": team_id, **copy.deepcopy(team)}

    def set_goal(self, team_id: str, goal_points: int) -> dict[str, Any]:
        with self._locked(write=True):
            if type(goal_points) is not int or goal_points not in rewards.TIER_VALUES:
                raise TeamError("目标积分只能是 10、50、100、200 或 300")
            return self.update_team(team_id, goal_points=goal_points)

    def mark_tier_congrats_sent(self, team_id: str, tiers: list[int]) -> dict[str, Any]:
        with self._locked(write=True):
            current = self.state["teams"].get(team_id)
            if current is None:
                raise TeamError("小队不存在")
            existing = {
                int(v)
                for v in (current.get("tier_congrats_sent") or [])
                if type(v) in (int, str) and str(v).isdigit() and int(v) in rewards.TIER_VALUES
            }
            merged = sorted(
                existing | {int(t) for t in tiers if int(t) in rewards.TIER_VALUES}
            )
            return self.update_team(team_id, tier_congrats_sent=merged)

    def calibrate(self, team_id: str, points: int) -> dict[str, Any]:
        """把小队积分同步为活动页上的数字；此后记录到的签到在此基础上累加。"""
        with self._locked(write=True):
            team = self.state["teams"].get(team_id)
            if team and team.get("server_team_id") is not None:
                raise TeamError("服务器小队请从活动服务器刷新积分")
            return self.update_team(
                team_id,
                calibrate={"points": max(0, int(points)), "at": self._clock().isoformat(timespec="seconds")},
            )

    # ---- 每日状态 ----

    def _day_bucket(self, team_id: str, day: str | None = None) -> dict[str, Any]:
        day = day or timeutil.today(self._clock())
        bucket = self.state["days"].setdefault(day, {}).setdefault(
            team_id, {"done": {}, "all_done_sent": False}
        )
        bucket.setdefault("done", {})
        bucket.setdefault("all_done_sent", False)
        return bucket

    def day_record(self, team_id: str, day: str | None = None) -> dict[str, Any]:
        with self._locked():
            return copy.deepcopy(self._day_bucket(team_id, day))

    def record_activity_observations(
        self,
        team_id: str,
        states: dict,
        *,
        at: datetime | None = None,
        inferred_checkins: dict[str, str] | None = None,
    ) -> dict:
        """Persist current quotas and verified daily observations by activity ID."""
        with self._locked(write=True):
            team = self.state["teams"].get(team_id)
            if team is None or team.get("server_team_id") is None:
                raise TeamError("服务器小队不存在")
            observed_at = (at or self._clock()).astimezone(timeutil.TZ)
            stamp = observed_at.isoformat(timespec="seconds")
            day = timeutil.today(observed_at)
            verified = self._day_bucket(team_id, day).setdefault("verified", {})
            observed_members = set()
            for member_id, state in states.items():
                if (
                    member_id in team.get("activity_members", {})
                    and str(state.get("checked_at", ""))[:10] == day
                    and state.get("checkin") in ("done", "pending")
                ):
                    previous = verified.get(member_id)
                    if previous and str(previous.get("at") or "") > str(state["checked_at"]):
                        continue
                    verified[member_id] = {
                        "status": state["checkin"],
                        "at": state["checked_at"],
                    }
                    observed_members.add(member_id)
            for member_id, status in (inferred_checkins or {}).items():
                previous = verified.get(member_id)
                if (
                    member_id in team.get("activity_members", {})
                    and member_id not in observed_members
                    and status in ("done", "pending")
                    and (
                        previous is None
                        or (
                            status == "done"
                            and previous.get("status") == "pending"
                            and stamp >= str(previous.get("at") or "")
                        )
                    )
                ):
                    verified[member_id] = {
                        "status": status,
                        "at": stamp,
                        "source": "delta",
                    }
            updated = {**team, "gift_states": copy.deepcopy(states)}
            self._replace_team(team_id, updated)
            return {"team_id": team_id, **copy.deepcopy(updated)}

    def record_claim_result(self, team_id: str, member_id: str, result: dict) -> None:
        """Persist one daily task result; credentials and role identifiers stay out."""
        with self._locked(write=True):
            team = self.state["teams"].get(team_id)
            if team is None or member_id not in team.get("activity_members", {}):
                raise TeamError("活动队员不存在")
            day = str(result.get("at", ""))[:10]
            try:
                datetime.strptime(day, "%Y-%m-%d")
                datetime.fromisoformat(str(result.get("at", "")))
            except ValueError as exc:
                raise TeamError("领取结果时间无效") from exc
            if result.get("status") not in {
                "claimed",
                "already",
                "no_credential",
                "no_role",
                "recent_role_unavailable",
                "not_logged_in",
                "ineligible",
                "unconfirmed",
                "failed",
                "invalid_credential",
            }:
                raise TeamError("领取结果状态无效")
            states = copy.deepcopy(team.get("gift_states", {}))
            state = states.setdefault(member_id, {})
            state["claim_status"] = result["status"]
            state["claim_at"] = result["at"]
            # Re-read the team inside the storage lock so concurrent refreshes cannot
            # be overwritten by the caller's stale gift state.
            updated = {**team, "gift_states": states}
            bucket = self._day_bucket(team_id, day)
            claims = bucket.setdefault("claims", {})
            claims[member_id] = {
                "status": result["status"],
                "at": result["at"],
            }
            self._replace_team(team_id, updated)


    def mark_done(self, team_id: str, qq: str, source: str = "manual") -> None:
        with self._locked(write=True):
            team = self.state["teams"].get(team_id)
            if team is None:
                raise TeamError("小队不存在")
            if not formation.ready(team):
                raise TeamError(formation.label(team))
            if team.get("server_team_id") is not None and source not in {"self", "admin"}:
                raise TeamError("服务器签到状态只能通过活动查询更新")
            bucket = self._day_bucket(team_id)
            bucket["done"][qq] = {
                "source": source,
                "at": self._clock().isoformat(timespec="seconds"),
            }
            self._save_state()

    def unmark_done(self, team_id: str, qq: str) -> bool:
        with self._locked(write=True):
            team = self.state["teams"].get(team_id)
            bucket = self._day_bucket(team_id)
            entry = bucket["done"].get(qq)
            allowed_sources = (
                {"self", "admin"}
                if team and team.get("server_team_id") is not None
                else {"manual"}
            )
            if not entry or entry.get("source") not in allowed_sources:
                return False
            bucket["done"].pop(qq, None)
            self._save_state()
            return True
    def mark_claim_slot(self, team_id: str, slot: str, day: str | None = None) -> None:
        with self._locked(write=True):
            if team_id not in self.state["teams"]:
                raise TeamError("小队不存在")
            bucket = self._day_bucket(team_id, day)
            slots = bucket.setdefault("claim_slots", [])
            if slot not in slots:
                slots.append(slot)
            self._save_state()

    def mark_reward_slot(self, team_id: str, slot: str, day: str | None = None) -> None:
        """记录本时刻已执行过小队奖励领取，与签到时刻分开去重。

        两者分开是因为签到成功与否不该影响奖励领取：签到已领时仍要尝试
        成行礼与档位礼包，反之奖励全部已领也不该拦住签到。
        """
        with self._locked(write=True):
            if team_id not in self.state["teams"]:
                raise TeamError("小队不存在")
            bucket = self._day_bucket(team_id, day)
            slots = bucket.setdefault("reward_slots", [])
            if slot not in slots:
                slots.append(slot)
            self._save_state()

    # ---- 按凭证所有者的领取台账（小队与个人路径统一去重） ----

    def owner_claim(self, owner_qq: str, slot: str, day: str | None = None) -> dict | None:
        """返回该所有者当天该时刻的领取记录，没有则为 None。"""
        with self._locked():
            day = day or timeutil.today(self._clock())
            entry = (
                self.state["claims"]
                .get(day, {})
                .get(str(owner_qq), {})
                .get(str(slot))
            )
            return copy.deepcopy(entry) if isinstance(entry, dict) else None

    def begin_owner_claim(
        self, owner_qq: str, slot: str, day: str | None = None
    ) -> bool:
        """占位一次领取。已占用时返回 False，调用方必须跳过写请求。

        先占位再发请求：即使进程在请求途中被杀，重启后也不会重放同一个
        时刻，避免对 522114 造成重复请求。
        """
        with self._locked(write=True):
            day = day or timeutil.today(self._clock())
            slots = self.state["claims"].setdefault(day, {}).setdefault(
                str(owner_qq), {}
            )
            if str(slot) in slots:
                return False
            slots[str(slot)] = {
                "status": "pending",
                "at": self._clock().isoformat(timespec="seconds"),
            }
            if str(slot).startswith("formation:"):
                slots[str(slot)]["source"] = "formation"
            self._save_state()
            return True

    def finish_owner_claim(
        self,
        owner_qq: str,
        slot: str,
        status: str,
        *,
        day: str | None = None,
        tasks: list[dict] | None = None,
        rewards: dict[str, str] | None = None,
    ) -> None:
        with self._locked(write=True):
            day = day or timeutil.today(self._clock())
            slots = self.state["claims"].setdefault(day, {}).setdefault(
                str(owner_qq), {}
            )
            slots[str(slot)] = {
                "status": status,
                "at": self._clock().isoformat(timespec="seconds"),
            }
            if slot == "fallback":
                slots[str(slot)]["source"] = "fallback"
            elif slot.startswith("formation:"):
                slots[str(slot)]["source"] = "formation"
            if tasks is not None:
                slots[str(slot)]["tasks"] = [
                    {"task": row["task"], "status": row["status"]}
                    for row in tasks
                ]
            if rewards is not None:
                slots[str(slot)]["rewards"] = dict(rewards)
            self._save_state()

    def _gift_claimed_date(self, owner: str, up_to_day: str) -> str:
        first_already = ""
        for d, owners in sorted(self.state["claims"].items()):
            if d > up_to_day or not isinstance(owners, dict):
                continue
            slots = owners.get(str(owner))
            if not isinstance(slots, dict):
                continue
            for entry in sorted(
                (e for e in slots.values() if isinstance(e, dict)),
                key=lambda e: str(e.get("at") or ""),
            ):
                gift_st = (entry.get("rewards") or {}).get("gift")
                if gift_st == "claimed":
                    return d[5:10]
                if gift_st == "already" and not first_already:
                    first_already = d[5:10]
        return first_already or up_to_day[5:10]

    def owner_claims_today(self, day: str | None = None) -> dict[str, dict]:
        """当天各所有者的最后一次领取状态，供管理页与凭证列表展示。"""
        with self._locked():
            day = day or timeutil.today(self._clock())
            result: dict[str, dict] = {}
            for owner, slots in self.state["claims"].get(day, {}).items():
                entries = sorted(
                    (entry for entry in slots.values() if isinstance(entry, dict)),
                    key=lambda entry: str(entry.get("at") or ""),
                )
                if not entries:
                    continue
                latest = copy.deepcopy(entries[-1])
                tasks: dict[str, dict] = {}
                rewards: dict[str, str] = {}
                for d, owners in sorted(self.state["claims"].items()):
                    if d >= day or not isinstance(owners, dict):
                        continue
                    prev_slots = owners.get(str(owner))
                    if not isinstance(prev_slots, dict):
                        continue
                    for prev_entry in prev_slots.values():
                        if not isinstance(prev_entry, dict):
                            continue
                        for key, status in (prev_entry.get("rewards") or {}).items():
                            if status in {"claimed", "already"}:
                                rewards[key] = "already"
                for entry in entries:
                    for row in entry.get("tasks", []):
                        tasks[row["task"]] = dict(row)
                    for key, status in entry.get("rewards", {}).items():
                        # 后续资格查询的 already 不抹掉今天确实代领成功的回执。
                        if status == "already" and rewards.get(key) == "claimed":
                            continue
                        rewards[key] = status
                if tasks:
                    latest["tasks"] = list(tasks.values())
                if rewards:
                    latest["rewards"] = rewards
                    if rewards.get("gift") in {"claimed", "already"}:
                        latest["gift_claimed_date"] = self._gift_claimed_date(
                            str(owner), day
                        )
                result[owner] = latest
            return result

    def formation_attempts(self, day: str) -> dict[str, str]:
        """含进行中的补领，避免跨半小时时段或重启后过快重试。"""
        with self._locked():
            return {
                owner: max((
                    entry["at"] for entry in slots.values()
                    if entry.get("source") == "formation"
                ), default="")
                for owner, slots in self.state["claims"].get(day, {}).items()
            }

    def owner_notifiable_rewards(self, owner: str, day: str) -> dict[str, str]:
        with self._locked():
            result: dict[str, str] = {}
            slots = self.state["claims"].get(day, {}).get(str(owner), {})
            for entry in sorted(slots.values(), key=lambda row: str(row.get("at") or "")):
                if entry.get("source") == "formation":
                    continue
                for key, status in (entry.get("rewards") or {}).items():
                    if status != "already" or result.get(key) != "claimed":
                        result[key] = status
            return result


    def last_fallback_claims(self) -> dict[str, dict]:
        """保留本期最近一次兜底详情供次日查看，不混入今日签到状态。"""
        with self._locked():
            result: dict[str, dict] = {}
            for day, owners in sorted(self.state["claims"].items()):
                for owner, slots in owners.items():
                    if isinstance(slots.get("fallback"), dict):
                        result[owner] = {"day": day, **copy.deepcopy(slots["fallback"])}
            return result

    def record_flow_ineligible(
        self, owner: str, flow: int, day: str, status: str = "ineligible"
    ) -> None:
        """记录已确认领取、非超核或有依据的当天不可达结论。"""
        with self._locked(write=True):
            all_days = self.state.setdefault("ineligible_flows", {})
            for stale_day in [d for d in list(all_days) if d < day]:
                all_days.pop(stale_day, None)
            day_bucket = all_days.setdefault(day, {})
            owner_key = str(owner)
            current = day_bucket.get(owner_key)
            if isinstance(current, list):
                current = {str(int(f)): "ineligible" for f in current if type(f) in (int, str) and str(f).isdigit()}
                day_bucket[owner_key] = current
            elif not isinstance(current, dict):
                current = {}
                day_bucket[owner_key] = current
            flow_key = str(int(flow))
            if current.get(flow_key) != status:
                current[flow_key] = status
                self._save_state()

    def flow_conclusion(self, owner: str, flow: int, day: str) -> str | None:
        """读取某人某流程当天的结论；无记录或跨天时返回 None。"""
        with self._locked():
            entry = (
                self.state.get("ineligible_flows", {})
                .get(day, {})
                .get(str(owner))
            )
            if isinstance(entry, dict):
                val = entry.get(str(int(flow)))
                if val == "unreachable":
                    return "ineligible"
                return val if isinstance(val, str) and val in {"claimed", "already", "not_supercore"} else None
            # Older ineligible entries did not distinguish transient conditions.
            return None

    def flow_ineligible(self, owner: str, flow: int, day: str) -> bool:
        return self.flow_conclusion(owner, flow, day) is not None
    def notice_sent(self, owner_qq: str, kind: str, day: str | None = None) -> bool:
        """同一天同一种失败只提醒一次。"""
        with self._locked():
            day = day or timeutil.today(self._clock())
            return str(kind) in self.state["notices"].get(day, {}).get(
                str(owner_qq), {}
            )

    def mark_notice_sent(
        self, owner_qq: str, kind: str, day: str | None = None
    ) -> None:
        with self._locked(write=True):
            day = day or timeutil.today(self._clock())
            kinds = self.state["notices"].setdefault(day, {}).setdefault(
                str(owner_qq), {}
            )
            kinds[str(kind)] = self._clock().isoformat(timespec="seconds")
            self._save_state()

    def notice_sent_ever(self, owner_qq: str, kind: str) -> bool:
        """同一次失效（或同一种跨天单次提醒）是否已经发过提醒。"""
        with self._locked():
            owner_key = str(owner_qq)
            kind_key = str(kind)
            return any(
                isinstance(day_bucket, dict)
                and kind_key in (day_bucket.get(owner_key) or {})
                for day_bucket in self.state.get("notices", {}).values()
            )

    def probe_attempted(self, owner_qq: str, day: str | None = None) -> bool:
        """当天是否已对该所有者执行过超核身份补探测（每天最多一次）。"""
        with self._locked():
            day = day or timeutil.today(self._clock())
            return str(owner_qq) in self.state.setdefault("probes", {}).get(day, {})

    def mark_probe_attempted(self, owner_qq: str, day: str | None = None) -> None:
        with self._locked(write=True):
            day = day or timeutil.today(self._clock())
            bucket = self.state.setdefault("probes", {}).setdefault(day, {})
            bucket[str(owner_qq)] = self._clock().isoformat(timespec="seconds")
            self._save_state()


    def team_check_attempted(self, owner_qq: str, day: str | None = None) -> bool:
        """当天是否已对无小队凭证执行过 522109 加入小队检测（每天最多一次）。"""
        with self._locked():
            day = day or timeutil.today(self._clock())
            return str(owner_qq) in self.state.setdefault("team_checks", {}).get(day, {})

    def mark_team_check_attempted(self, owner_qq: str, day: str | None = None) -> None:
        with self._locked(write=True):
            day = day or timeutil.today(self._clock())
            bucket = self.state.setdefault("team_checks", {}).setdefault(day, {})
            bucket[str(owner_qq)] = self._clock().isoformat(timespec="seconds")
            self._save_state()

    def channel_appid_rejected(self, owner_qq: str, day: str | None = None) -> bool:
        """当天该 owner 的渠道常量 game_app_id 回退是否已被领取接口明确拒绝。"""
        with self._locked():
            day = day or timeutil.today(self._clock())
            return str(owner_qq) in self.state.get("channel_appid_rejected", {}).get(
                day, {}
            )

    def record_channel_appid_rejected(
        self, owner_qq: str, day: str | None = None
    ) -> None:
        """记录当天该 owner 渠道常量回退领取被拒，停止当天后续常量重试并清理历史日期桶。"""
        with self._locked(write=True):
            day = day or timeutil.today(self._clock())
            all_days = self.state.setdefault("channel_appid_rejected", {})
            for stale_day in [d for d in list(all_days) if d < day]:
                all_days.pop(stale_day, None)
            bucket = all_days.setdefault(day, {})
            owner_key = str(owner_qq)
            if owner_key not in bucket:
                bucket[owner_key] = self._clock().isoformat(timespec="seconds")
                self._save_state()

    def migrate_owner_state(self, old_owner: str, new_owner: str) -> None:
        """微信无小队凭证加入小队后，将所有者从授权 openid 迁移到活动 uid（个人设置、超核身份、奖励时刻、领取台账），不留两份。"""
        old_key = str(old_owner or "").strip()
        new_key = str(new_owner or "").strip()
        if not old_key or not new_key or old_key == new_key:
            return
        with self._locked(write=True):
            users_changed = False
            updated_users = copy.deepcopy(self.users)
            for plat, bucket in (updated_users.get("users") or {}).items():
                if not isinstance(bucket, dict) or old_key not in bucket:
                    continue
                old_entry = bucket.pop(old_key)
                users_changed = True
                if not isinstance(old_entry, dict):
                    continue
                target_entry = (
                    copy.deepcopy(bucket.get(new_key))
                    if isinstance(bucket.get(new_key), dict)
                    else _default_user_entry()
                )
                for flag in ("failure_notify", "paid_checkin", "workday_dnd", "notify_card"):
                    if old_entry.get(flag):
                        target_entry[flag] = True
                if (
                    type(old_entry.get("paid_checkin_account")) is bool
                    and type(target_entry.get("paid_checkin_account")) is not bool
                ):
                    target_entry["paid_checkin_account"] = old_entry["paid_checkin_account"]
                if old_entry.get("reminder_windows") and not target_entry.get("reminder_windows"):
                    target_entry["reminder_windows"] = copy.deepcopy(old_entry["reminder_windows"])
                if old_entry.get("notify_groups") is not None and target_entry.get("notify_groups") is None:
                    target_entry["notify_groups"] = copy.deepcopy(old_entry["notify_groups"])
                old_sc = str(old_entry.get("supercore_status") or "unknown")
                new_sc = str(target_entry.get("supercore_status") or "unknown")
                if old_sc in ("supercore", "non_supercore") and new_sc not in ("supercore", "non_supercore"):
                    for sc_key in (
                        "supercore_status",
                        "supercore_checked_at",
                        "supercore_flow_id",
                        "supercore_flow_key",
                    ):
                        if sc_key in old_entry:
                            target_entry[sc_key] = copy.deepcopy(old_entry[sc_key])
                old_times = _normalize_supercore_reward_times(
                    old_entry.get("supercore_reward_times")
                )
                new_times = _normalize_supercore_reward_times(
                    target_entry.get("supercore_reward_times")
                )
                if old_times:
                    merged_times = dict(old_times)
                    if new_times:
                        merged_times.update(new_times)
                    target_entry["supercore_reward_times"] = merged_times
                bucket[new_key] = target_entry
            if users_changed:
                _write_json(self.users_path, updated_users)
                self.users = updated_users

            state_changed = False
            for section in ("claims", "supercore_rewards", "notices"):
                for day_bucket in (self.state.get(section) or {}).values():
                    if not isinstance(day_bucket, dict) or old_key not in day_bucket:
                        continue
                    old_map = day_bucket.pop(old_key)
                    state_changed = True
                    if not isinstance(old_map, dict):
                        continue
                    target_map = day_bucket.setdefault(new_key, {})
                    if isinstance(target_map, dict):
                        for k, v in old_map.items():
                            target_map.setdefault(k, copy.deepcopy(v))
            for section in ("probes", "team_checks", "channel_appid_rejected"):
                for day_bucket in (self.state.get(section) or {}).values():
                    if not isinstance(day_bucket, dict) or old_key not in day_bucket:
                        continue
                    stamp = day_bucket.pop(old_key)
                    state_changed = True
                    day_bucket.setdefault(new_key, stamp)
            for day_bucket in (self.state.get("ineligible_flows") or {}).values():
                if not isinstance(day_bucket, dict) or old_key not in day_bucket:
                    continue
                old_flows = day_bucket.pop(old_key)
                state_changed = True
                existing_target = day_bucket.get(new_key)
                if isinstance(existing_target, list):
                    target_flows: dict[str, str] = {
                        str(int(f)): "ineligible"
                        for f in existing_target
                        if type(f) in (int, str) and str(f).isdigit()
                    }
                elif isinstance(existing_target, dict):
                    target_flows = dict(existing_target)
                else:
                    target_flows = {}
                if isinstance(old_flows, list):
                    for f in old_flows:
                        if type(f) in (int, str) and str(f).isdigit():
                            target_flows.setdefault(str(int(f)), "ineligible")
                elif isinstance(old_flows, dict):
                    for k, v in old_flows.items():
                        target_flows.setdefault(str(k), str(v))
                day_bucket[new_key] = target_flows
            if state_changed:
                self._save_state()

    def begin_supercore_reward(
        self,
        owner_qq: str,
        task_id: str,
        day: str | None = None,
        *,
        retry_unsettled: bool = False,
        schedule_slot: str | None = None,
        retry_partial: bool = False,
        recover_pending: bool = False,
    ) -> bool:
        """占位执行超核奖励；未完成项目在后续时刻可重试，同一时刻不重复。

        不传 schedule_slot 时保留旧调用的至多一次重试语义。
        retry_partial 仅供已确认仍有未完成流程的多档奖励使用，逐流程结论仍负责去重。
        """
        with self._locked(write=True):
            day = day or timeutil.today(self._clock())
            tasks = (
                self.state.setdefault("supercore_rewards", {})
                .setdefault(day, {})
                .setdefault(str(owner_qq), {})
            )
            existing = tasks.get(str(task_id))
            if isinstance(existing, dict):
                if not retry_unsettled:
                    return False
                status = existing.get("status")
                if status == "not_supercore":
                    return False
                if status == "pending":
                    if not recover_pending:
                        return False
                else:
                    if status in {"claimed", "already"} and not retry_partial:
                        return False
                    last_slot = existing.get("schedule_slot")
                    if schedule_slot:
                        if last_slot and schedule_slot <= last_slot:
                            return False
                        if not last_slot and existing.get("retried_at_schedule"):
                            return False
                    elif existing.get("retried_at_schedule"):
                        return False
            tasks[str(task_id)] = {
                "status": "pending",
                "at": self._clock().isoformat(timespec="seconds"),
                **({"schedule_slot": schedule_slot} if schedule_slot else {}),
                **(
                    {"retried_at_schedule": True}
                    if retry_unsettled and isinstance(existing, dict)
                    else {}
                ),
            }
            self._save_state()
            return True

    def finish_supercore_reward(
        self, owner_qq: str, task_id: str, status: str, day: str | None = None
    ) -> None:
        with self._locked(write=True):
            day = day or timeutil.today(self._clock())
            tasks = (
                self.state.setdefault("supercore_rewards", {})
                .setdefault(day, {})
                .setdefault(str(owner_qq), {})
            )
            existing = tasks.get(str(task_id))
            retried = isinstance(existing, dict) and bool(
                existing.get("retried_at_schedule")
            )
            tasks[str(task_id)] = {
                "status": status,
                "at": self._clock().isoformat(timespec="seconds"),
                **({"retried_at_schedule": True} if retried else {}),
                **(
                    {"schedule_slot": existing["schedule_slot"]}
                    if isinstance(existing, dict) and existing.get("schedule_slot") else {}
                ),
            }
            self._save_state()

    def supercore_rewards_today(self, day: str | None = None) -> dict[str, dict[str, dict]]:
        with self._locked():
            day = day or timeutil.today(self._clock())
            return copy.deepcopy(
                self.state.setdefault("supercore_rewards", {}).get(day, {})
            )

    def mark_all_done_sent(self, team_id: str) -> None:
        with self._locked(write=True):
            bucket = self._day_bucket(team_id)
            bucket["all_done_sent"] = True
            self._save_state()

    def mark_reminder_sent(self, team_id: str, day: str | None = None) -> None:
        with self._locked(write=True):
            if team_id not in self.state["teams"]:
                return
            self._day_bucket(team_id, day)["reminder_sent"] = True
            self._save_state()

    def mark_reward_notices_sent(
        self, team_id: str, notices: dict[str, list[str]], day: str | None = None
    ) -> None:
        with self._locked(write=True):
            if team_id not in self.state["teams"] or not notices:
                return
            bucket = self._day_bucket(team_id, day)
            sent = bucket.setdefault("reward_notices_sent", {})
            for tier_key, qqs in notices.items():
                if not qqs:
                    continue
                existing = list(sent.get(str(tier_key)) or [])
                for qq in qqs:
                    if qq and str(qq) not in existing:
                        existing.append(str(qq))
                sent[str(tier_key)] = existing
            self._save_state()

    def mark_auto_claimed(
        self, team_id: str, claims: dict[str, list[str]], day: str | None = None
    ) -> None:
        """记录本插件当天代为领取成功的奖励，供随后提醒回执。

        `claims` 的键与 `reward_notices_sent` 一致（`gift` 或档位字符串），
        值是提醒 QQ。与 `reward_notices_sent` 分开存：后者记的是「已发过
        催促」，这里记的是「插件已经替这个人领到了」，两者文案相反。
        """
        with self._locked(write=True):
            if team_id not in self.state["teams"] or not claims:
                return
            bucket = self._day_bucket(team_id, day)
            claimed = bucket.setdefault("auto_claimed", {})
            for tier_key, qqs in claims.items():
                if not qqs:
                    continue
                existing = list(claimed.get(str(tier_key)) or [])
                for qq in qqs:
                    if qq and str(qq) not in existing:
                        existing.append(str(qq))
                claimed[str(tier_key)] = existing
            self._save_state()

    def mark_auto_claimed_sent(
        self, team_id: str, notices: dict[str, list[str]], day: str | None = None
    ) -> None:
        """记录代领回执已随提醒发出，同一档位同一人当天只回执一次。"""
        with self._locked(write=True):
            if team_id not in self.state["teams"] or not notices:
                return
            bucket = self._day_bucket(team_id, day)
            sent = bucket.setdefault("auto_claimed_sent", {})
            for tier_key, qqs in notices.items():
                if not qqs:
                    continue
                existing = list(sent.get(str(tier_key)) or [])
                for qq in qqs:
                    if qq and str(qq) not in existing:
                        existing.append(str(qq))
                sent[str(tier_key)] = existing
            self._save_state()

    def member_checkin_days(self, team_id: str) -> dict[str, int]:
        """Count verified activity IDs for server teams; QQ manual days otherwise."""
        with self._locked():
            month = self.state["month"]
            days: dict[str, int] = {}
            server = self.state["teams"].get(team_id, {}).get("server_team_id") is not None
            for day, teams in self.state["days"].items():
                if not day.startswith(f"{month}-"):
                    continue
                bucket = teams.get(team_id, {})
                entries = bucket.get("verified" if server else "done", {})
                for member_id, entry in entries.items():
                    if not server or entry.get("status") == "done":
                        days[member_id] = days.get(member_id, 0) + 1
            return days

    def points(self, team: dict[str, Any]) -> int | None:
        """服务器累计分不随手动“已签”增加；旧小队保持手动口径。"""
        with self._locked():
            if team["team_id"] not in self.state["teams"]:
                return 0
            if team.get("server_team_id") is not None:
                value = team.get("server_points")
                return int(value) if value is not None else None
            return self.manual_points(team)

    def manual_points(self, team: dict[str, Any]) -> int:
        """手动模式下的小队积分：同步值 + 同步之后记录到的签到人次。

        同步时活动页的总分已经包含此前领到的积分，所以只累加同步时刻之后的标记。
        """
        with self._locked():
            if team["team_id"] not in self.state["teams"]:
                return 0
            calibrate = team.get("calibrate") or {}
            total = int(calibrate.get("points") or 0)
            since = str(calibrate.get("at") or "")
            since_day = since[:10]
            for day, teams in self.state["days"].items():
                if day < since_day:
                    continue
                for entry in teams.get(team["team_id"], {}).get("done", {}).values():
                    if day > since_day or str((entry or {}).get("at") or "") >= since:
                        total += 1
            return total
