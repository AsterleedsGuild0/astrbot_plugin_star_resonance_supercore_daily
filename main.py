from __future__ import annotations

import asyncio
import random
import re
import secrets
import time
import unicodedata
from contextvars import ContextVar
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Any

import astrbot.api.message_components as Comp
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, register
from astrbot.api.web import error_response, json_response, request
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

from .core import avatars, binding, cards, formation, notify, permissions, reminder, rewards, timeutil
from .core.activity import ActivityError, ActivityService, claim_batch, silent_batch
from .core.activity_parser import (
    ActivityParseError,
    FLOW_KEYS,
    parse_activity_page,
)
from .core.binding import (
    BareGroupCommandFilter,
    BoundGroupFilter,
    CredentialMessageFilter,
)
from .core.claims import (
    AUTOMATIC_CLAIM_TASKS,
    AUTOMATIC_REWARD_TASKS,
    CHANNEL_APPID_REJECTED_CLAIM_MESSAGES,
    CHANNEL_APPID_REJECTED_REWARD_MESSAGES,
    CLAIM_MESSAGES,
    DEFAULT_PANEL_TASKS,
    PANEL_REWARD_MESSAGES,
    PANEL_TASK_IDS,
    PANEL_TASKS,
    SUPERCORE_EXCLUSIVE_FLOW_KEYS,
    SUPERCORE_FLOW_LABELS,
    SUPERCORE_REWARD_BY_LABEL,
    SUPERCORE_REWARD_DEFAULTS,
    SUPERCORE_REWARD_LABELS,
    SUPERCORE_REWARD_TASK_IDS,
    SUPERCORE_REWARD_TASKS,
    panel_task_message,
)
from .core.credentials import (
    CONSENT_SECTIONS,
    CONSENT_TEXT,
    ActivityNotConfigured,
    CredentialError,
    CredentialStore,
    activity_scope,
    parse_headers,
    verify_owner,
)
from .core.qr_login import QRLogin, WeChatQRLogin
from .core.panel_login import PanelCredentialLogin, PanelLoginError
from .core.log_buffer import PluginLogBuffer, attach_log_buffer, detach_log_buffer
from .core.onebot import OneBotQueryCache, bot_self_id, friend_ids, group_members, membership_check
from .core.scheduler import ScheduledTask, TaskScheduler
from .core.store import SettingsError, Store, TeamError, TeamRouteConflict
from .core import store as store_module

PLUGIN_NAME = "astrbot_plugin_star_resonance_supercore_checkin"
PLUGIN_VERSION = "v1.0.0"
COMMAND_GROUP = "超核"
SUPERCORE_SLOT_FAILURE_STATUSES = frozenset({
    "failed",
    "unconfirmed",
    "no_role",
    "recent_role_unavailable",
})


def _format_supercore_slot_failure_text(
    items: list[tuple[str, str]], *, channel_appid_rejected: bool = False
) -> str:
    grouped: dict[str, list[str]] = {}
    for task_id, status in items:
        reason = (
            CHANNEL_APPID_REJECTED_REWARD_MESSAGES.get(status)
            if channel_appid_rejected
            else None
        ) or PANEL_REWARD_MESSAGES.get(status, "失败")
        label = SUPERCORE_REWARD_LABELS.get(task_id, task_id)
        grouped.setdefault(reason, []).append(f"「{label}」")
    if len(grouped) == 1:
        reason, labels = next(iter(grouped.items()))
        return f"超核专属奖励{''.join(labels)}自动领取未完成（{reason}）。"
    parts = [f"{''.join(labels)}（{reason}）" for reason, labels in grouped.items()]
    return f"超核专属奖励自动领取未完成：{'；'.join(parts)}。"
# 提前执行命令与被动回复；扫码轮询独立任务，不阻塞高优先级事件处理。
# 凭证交互停止后续传播，防止同意回复被 LLM 或其他插件继续处理。
HANDLER_PRIORITY = 100_000
# 本期活动作用域的键全部由 parse-activity 写入、clear-activity 清空，设置接口不能单独改。
PARSED_ACTIVITY_KEYS = frozenset({
    "activity_url",
    "act_id",
    "activity_flow_map",
    "flow_team_info",
    "flow_team_points",
    "flow_quota",
    "activity_start",
    "activity_end",
})

SUPERCORE_COMMAND_SPECS: tuple[dict[str, Any], ...] = (
    {
        "name": "登录",
        "group": "超核凭证",
        "handler": "cmd_login",
        "category": "登录与凭证",
        "usage_suffix": "登录 [QQ|微信]",
        "summary": "开始扫码登录并加密保存本人活动凭证（默认 QQ，支持微信）",
        "scopes": ("group", "private"),
        "admin_badge": "",
    },
    {
        "name": "删除",
        "group": "超核凭证",
        "handler": "cmd_delete_credential",
        "category": "登录与凭证",
        "usage_suffix": "删除 [@队员]",
        "summary": "二次确认后删除本人凭证；Bot 管理员可在群内指定队员",
        "scopes": ("group", "private"),
        "admin_badge": "",
    },
    {
        "name": "检测",
        "group": "超核凭证",
        "handler": "cmd_check_credentials",
        "category": "登录与凭证",
        "usage_suffix": "检测",
        "summary": "立即强制检测所有已保存凭证，包括已标记失效的凭证",
        "scopes": ("group", "private"),
        "admin_badge": "Bot 超级管理员",
    },
    {
        "name": "建队",
        "group": "超核小队",
        "handler": "cmd_create_team",
        "category": "小队",
        "usage_suffix": "建队",
        "summary": "用本人可用凭证读取并绑定活动服务器小队",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "加入",
        "group": "超核小队",
        "handler": "cmd_join",
        "category": "小队",
        "usage_suffix": "加入 [@队员]",
        "summary": "加入对应小队的提醒队列，或代已对应队员加入（支持多 @）",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "对应",
        "group": "超核小队",
        "handler": "cmd_map_member",
        "category": "小队",
        "usage_suffix": "对应 <序号> @某人",
        "summary": "按状态卡序号将活动队员对应到群成员并加入提醒",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "同步",
        "group": "超核小队",
        "handler": "cmd_sync",
        "category": "小队",
        "usage_suffix": "同步 [积分]",
        "summary": "从活动服务器刷新小队积分与成员状态；数字积分仅适用于旧手动小队",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "目标",
        "group": "超核小队",
        "handler": "cmd_goal",
        "category": "小队",
        "usage_suffix": "目标 <积分>",
        "summary": "设置小队奖励目标（10/50/100/200/300 分）",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "解散",
        "group": "超核小队",
        "handler": "cmd_dissolve",
        "category": "小队",
        "usage_suffix": "解散",
        "summary": "删除本队在群内的登记记录，不影响游戏内队伍",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "解绑",
        "group": "超核小队",
        "handler": "cmd_unbind_member",
        "category": "小队",
        "usage_suffix": "解绑 [@队员]",
        "summary": "解除活动队员与群成员的对应及提醒关联，不删除活动成员或凭证",
        "scopes": ("group",),
        "admin_badge": "群管 / Bot 管理员",
    },
    {
        "name": "删除小队",
        "group": "超核小队",
        "handler": "cmd_delete_team",
        "category": "小队",
        "usage_suffix": "删除小队 @某人",
        "summary": "删除被 @ 队员所在的小队登记，不影响游戏内队伍",
        "scopes": ("group",),
        "admin_badge": "群管 / Bot 管理员",
    },
    {
        "name": "签到",
        "group": "超核",
        "handler": "cmd_claim",
        "category": "签到",
        "usage_suffix": "签到",
        "summary": "立即用本人凭证领取今日登录游戏积分",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "已签",
        "group": "超核",
        "handler": "cmd_mark",
        "category": "签到",
        "usage_suffix": "已签",
        "summary": "有凭证时同步状态，无凭证时确认今日已签",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "撤销",
        "group": "超核",
        "handler": "cmd_unmark",
        "category": "签到",
        "usage_suffix": "撤销",
        "summary": "撤销今天无凭证时的本人确认或手动标记",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "状态",
        "group": "超核",
        "handler": "cmd_status",
        "category": "签到",
        "usage_suffix": "状态",
        "summary": "小队成员查看状态卡片；独立成员查每日签到、消费签到、8 日起小队成行礼及已达成档位的文字结果（关闭自动领取范围后只自动领每日签到）",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "消费签到",
        "group": "超核",
        "handler": "cmd_paid_checkin",
        "category": "签到",
        "usage_suffix": "消费签到 [开|关|查看]",
        "summary": "查看或切换本人的自动领取消费签到开关（默认关闭，开启后只在兜底或当天最后一个领取时刻请求一次）",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "退出队列",
        "group": "超核通知",
        "handler": "cmd_leave",
        "category": "个人提醒",
        "usage_suffix": "退出队列",
        "summary": "暂停本人的群内 @ 提醒，保留成员对应，不影响游戏内队伍",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "失败提醒",
        "group": "超核通知",
        "handler": "cmd_failure_notify",
        "category": "个人提醒",
        "usage_suffix": "失败提醒 [开|关|查看]",
        "summary": "设置个人自动领取失败的 @ 提醒",
        "scopes": ("group",),
        "admin_badge": "",
    },
    *(
        {"name": name, "group": "超核通知", "handler": handler, "category": "个人提醒",
         "usage_suffix": f"{name} [开|关|查看]", "summary": summary,
         "scopes": ("group",), "admin_badge": ""}
        for name, handler, summary in (
            ("领奖提醒", "cmd_reward_notify", "设置领奖提示"),
            ("代领回执", "cmd_auto_claimed_notify", "设置代领成功回执"),
            ("签到成功", "cmd_checkin_success_notify", "设置自动签到成功通知（默认关闭）"),
            ("超核失败提醒", "cmd_supercore_failure_notify", "设置超核奖励失败提醒"),
        )
    ),
    {
        "name": "提醒时段",
        "group": "超核通知",
        "handler": "cmd_reminder_windows",
        "category": "个人提醒",
        "usage_suffix": "提醒时段 [HH:MM-HH:MM,...|清除]",
        "summary": "查看或设置你可以被 @ 的时段（如 18:00-24:00）",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "工作免打扰",
        "group": "超核通知",
        "handler": "cmd_workday_dnd",
        "category": "个人提醒",
        "usage_suffix": "工作免打扰 [开|关]",
        "summary": "法定工作日 08:00–18:00 不 @ 你",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "本群开",
        "group": "超核通知",
        "handler": "cmd_notify_here",
        "category": "个人提醒",
        "usage_suffix": "本群开",
        "summary": "把本群加入你的通知群，可多选",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "本群关",
        "group": "超核通知",
        "handler": "cmd_notify_here_off",
        "category": "个人提醒",
        "usage_suffix": "本群关",
        "summary": "把本群移出你的通知群（在登记群发送也有效）",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "小队卡片",
        "group": "超核通知",
        "handler": "cmd_notify_card",
        "category": "个人提醒",
        "usage_suffix": "小队卡片 [开|关]",
        "summary": "在登记群以外的通知群是否同时收到小队卡片",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "领取时间",
        "group": "超核专属",
        "handler": "cmd_supercore_reward_times",
        "category": "超核专属",
        "usage_suffix": "领取时间 [<每日登录礼|每日分享礼|累登礼|每日消费礼|累充礼> <HH:MM|关|跟随全局>]",
        "summary": "查看或设置本人超核奖励时刻，支持个人时刻、关闭或跟随全局（默认登录礼、分享礼、累登礼跟随全局）",
        "scopes": ("group",),
        "admin_badge": "",
    },
    {
        "name": "开启",
        "group": "超核功能",
        "handler": "cmd_enable",
        "category": "功能开关",
        "usage_suffix": "开启",
        "summary": "绑定本群并启用超核指令与定时提醒",
        "scopes": ("group",),
        "admin_badge": "仅 Bot 管理员",
    },
    {
        "name": "关闭",
        "group": "超核功能",
        "handler": "cmd_disable",
        "category": "功能开关",
        "usage_suffix": "关闭",
        "summary": "解除本群绑定，保留小队记录与已存凭证",
        "scopes": ("group",),
        "admin_badge": "仅 Bot 管理员",
    },
    {
        "name": "设置链接",
        "group": "超核",
        "handler": "cmd_set_activity_url",
        "category": "设置",
        "usage_suffix": "设置链接 <URL>",
        "summary": "设置本期超核活动链接并立即生效（月末自动清空后需重新设置）",
        "scopes": ("group", "private"),
        "admin_badge": "仅 Bot 管理员",
    },
    {
        "name": "帮助",
        "group": "超核",
        "handler": "cmd_help",
        "category": "设置",
        "usage_suffix": "帮助",
        "summary": "查看当前会话可用的超核指令说明卡片",
        "scopes": ("group", "private"),
        "admin_badge": "",
    },
)


def _register_supercore_subcommand(group: Any, subcommand: str, **kwargs: Any):
    """Register a grouped command and record its full identity on the handler."""
    decorator = group.command(subcommand, **kwargs)

    def wrapper(func):
        spec = next(spec for spec in SUPERCORE_COMMAND_SPECS if spec["name"] == subcommand)
        setattr(func, "_supercore_subcommand", f"{spec['group']} {subcommand}")
        return decorator(func)

    return wrapper


def _onebot_query_batch(func):
    @wraps(func)
    async def wrapper(self, *args, **kwargs):
        if self._onebot_batch_cache.get() is not None:
            return await func(self, *args, **kwargs)
        cache = OneBotQueryCache()
        token = self._onebot_batch_cache.set(cache)
        try:
            return await func(self, *args, **kwargs)
        finally:
            self._onebot_batch_cache.reset(token)
            await cache.close()

    return wrapper


@register(
    PLUGIN_NAME,
    "AsterleedsGuild0",
    "星痕共鸣超核小队签到提醒",
    PLUGIN_VERSION,
)
class SupercoreCheckin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        data_dir = Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME
        self.store = Store(data_dir)
        binding.store = self.store
        self.credentials = CredentialStore(
            data_dir, on_verified_save=self.store.clear_invalid_owner
        )
        self.activity = ActivityService(
            self.store, self.credentials,
            on_credential_invalid=self._notify_invalid_credential,
        )
        self._invalid_notice_lock = asyncio.Lock()
        self._checkin_success_lock = asyncio.Lock()
        self._team_discovery_lock = asyncio.Lock()
        self._credential_check_lock = asyncio.Lock()
        self._reminder_locks: dict[str, asyncio.Lock] = {}
        self._login_sessions: dict[str, dict[str, Any]] = {}
        self._delete_sessions: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._panel_login = PanelCredentialLogin(
            self.credentials, self.store, scope=self._activity_scope,
            delete=self._delete_credential,
            mapping=lambda owner, platform: tuple(sorted(self._credential_mappings(platform).get(owner, set()))),
            refresh=self._refresh_after_login,
            factories=lambda channel: WeChatQRLogin if channel == "wx" else QRLogin,
        )
        # 面板代领的逐项进度，供前端在小队页显示“执行中/执行完成/待执行”。
        self._claim_progress: dict[str, dict[str, Any]] = {}
        self._supercore_inflight: set[tuple[str, str, str]] = set()
        self._supercore_recovery_attempted: set[tuple[str, str, str]] = set()
        self._member_cache: dict[tuple[str, str], tuple[float, set[str]]] = {}
        # 面板展示缓存与任务批次分离；并行调度任务各用自己的实时名单。
        self._panel_query_cache = OneBotQueryCache(ttl=60)
        self._onebot_batch_cache: ContextVar[OneBotQueryCache | None] = ContextVar(
            "supercore_onebot_batch", default=None
        )
        self._log_buffer = PluginLogBuffer()
        self._log_buffer_attached = attach_log_buffer(logger, self._log_buffer)
        binding.consent_pending = self._consent_pending
        binding.session_active = self._session_active
        binding.delete_pending = self._delete_pending
        self._scheduler = TaskScheduler(
            [
                ScheduledTask(
                    "reminder",
                    lambda now: timeutil.next_fire(now, self._reminder_times()),
                    self._run_reminders,
                ),
                ScheduledTask(
                    "daily_claim",
                    self._next_daily_claim,
                    self._run_claims,
                ),
                ScheduledTask(
                    "fallback_claim",
                    self._next_fallback_claim,
                    self._run_fallback_claims,
                ),
                ScheduledTask(
                    "paid_checkin",
                    self._next_daily_claim,
                    self._run_paid_checkin,
                ),
                ScheduledTask(
                    "daily_baseline",
                    lambda now: timeutil.next_fire(now, ["00:00"]),
                    self._run_baseline,
                ),
                ScheduledTask(
                    "supercore_rewards",
                    self._next_supercore_reward_time,
                    self._run_supercore_rewards,
                ),
                ScheduledTask(
                    "month_end_reset",
                    self._next_month_end_reset,
                    self._run_month_end_reset,
                ),
                ScheduledTask(
                    "team_discovery",
                    self._next_team_discovery,
                    self._run_team_discovery,
                ),
                ScheduledTask(
                    "credential_check",
                    self._next_credential_check,
                    self._run_credential_check,
                ),
                ScheduledTask(
                    "activity_link_check",
                    lambda now: timeutil.next_fire(
                        now, self._link_check_times()
                    ),
                    self._run_activity_link_check,
                ),
            ]
        )
        # Hot reload replaces matching routes, but does not remove retired routes.
        registered = getattr(context, "registered_web_apis", None)
        if isinstance(registered, list):
            registered[:] = [
                api for api in registered
                if not api[0].startswith(f"/{PLUGIN_NAME}/panel/")
            ]
        for route, handler, method in (
            ("overview", self.panel_overview, "GET"),
            ("bots", self.panel_bots, "GET"),
            ("groups", self.panel_groups, "GET"),
            ("bindings", self.panel_bindings, "POST"),
            ("settings", self.panel_save_settings, "POST"),
            ("parse-activity", self.panel_parse_activity, "POST"),
            ("clear-activity", self.panel_clear_activity, "POST"),
            ("teams/register", self.panel_register_team, "POST"),
            ("teams/<team_id>/delete", self.panel_delete_team, "POST"),
            ("teams/<team_id>/group", self.panel_move_team_group, "POST"),
            ("teams/<team_id>/points", self.panel_sync_points, "POST"),
            ("teams/<team_id>/mapping", self.panel_map_member, "POST"),
            ("teams/<team_id>/unmapping", self.panel_unmap_member, "POST"),
            ("teams/<team_id>/goal", self.panel_set_goal, "POST"),
            ("teams/<team_id>/checkin", self.panel_checkin_member, "POST"),
            ("teams/<team_id>/claim", self.panel_claim_member, "POST"),
            ("personal/<owner_qq>/claim", self.panel_claim_personal, "POST"),
            ("claim-progress", self.panel_claim_progress, "GET"),
            ("credentials", self.panel_credentials, "GET"),
            ("credentials", self.panel_save_credential, "POST"),
            ("credentials/delete", self.panel_delete_credential, "POST"),
            ("credentials/check", self.panel_check_credentials, "POST"),
            ("credentials/login", self.panel_credential_login, "POST"),
            ("credentials/login-status", self.panel_credential_login_status, "GET"),
            ("user-settings", self.panel_user_settings, "POST"),
            ("notifications", self.panel_notifications, "GET"),
            ("notification-queue", self.panel_notification_queue, "POST"),
            ("group-checkin", self.panel_group_checkin, "POST"),
            ("group-notify", self.panel_group_notify, "POST"),
            ("logs", self.panel_logs, "GET"),
            ("log-level", self.panel_log_level, "GET"),
            ("log-level", self.panel_set_log_level, "POST"),
        ):
            context.register_web_api(
                f"/{PLUGIN_NAME}/panel/{route}", handler, [method], "超核签到管理"
            )

    async def initialize(self) -> None:
        await self._run_month_end_reset()
        await self._backfill_missing_flows()
        await self._run_team_discovery()
        await self._probe_unknown_credentials_on_startup()
        self._scheduler.start()
        logger.info("[超核签到] 插件已启动")
    async def _backfill_missing_flows(self) -> None:
        """从 v0.9.15/v0.10.1 升级时自动补齐当前活动页缺失的语义流程编号。

        不修改已保存的 activity_url 或现有编号；仅当活动地址已配置且映射缺少
        新增语义键（如 team_gift、team_points_*）时只读解析一次当前活动页。
        """
        settings = self.store.settings_snapshot()
        url = (settings.get("activity_url") or "").strip()
        flow_map = dict(settings.get("activity_flow_map") or {})
        if not url or not flow_map:
            return
        missing = [key for key in FLOW_KEYS if key not in flow_map]
        if not missing:
            return
        try:
            parsed = await parse_activity_page(url)
        except Exception as exc:
            logger.warning(
                "[超核签到] 启动补齐流程编号跳过 error=%s", type(exc).__name__
            )
            return
        act_id = int(settings.get("act_id") or 0)
        parsed_act_id = int(parsed.get("act_id") or 0)
        if act_id and parsed_act_id and act_id != parsed_act_id:
            logger.warning(
                "[超核签到] 启动补齐流程编号跳过 reason=act_id_mismatch"
            )
            return
        added: list[str] = []
        for key in missing:
            val = (parsed.get("flows") or {}).get(key)
            if val:
                flow_map[key] = int(val)
                added.append(key)
        if not added:
            return
        try:
            self.store.update_settings({"activity_flow_map": flow_map})
            logger.info(
                "[超核签到] 已从当前活动页补齐流程编号 count=%s keys=%s",
                len(added),
                ",".join(added),
            )
        except SettingsError as exc:
            logger.warning("[超核签到] 补齐流程编号写回失败 error=%s", exc)
    async def terminate(self) -> None:
        self.credentials.close()
        await self._panel_login.close()
        await self._scheduler.stop()
        for owner in list(self._login_sessions):
            await self._cancel_login(owner)
        for key in list(self._delete_sessions):
            self._cancel_delete(key)
        self._member_cache.clear()
        await self._panel_query_cache.close()
        registered = getattr(self.context, "registered_web_apis", None)
        if isinstance(registered, list):
            registered[:] = [
                api for api in registered if getattr(api[1], "__self__", None) is not self
            ]
        if self._log_buffer_attached:
            detach_log_buffer(logger, self._log_buffer)
            self._log_buffer_attached = False
        self._log_buffer.close()
        if getattr(binding.consent_pending, "__self__", None) is self:
            binding.consent_pending = lambda platform, sender: False
        if getattr(binding.session_active, "__self__", None) is self:
            binding.session_active = lambda platform, sender, group_id="": False
        if getattr(binding.delete_pending, "__self__", None) is self:
            binding.delete_pending = lambda platform, sender, group_id="": False
    # ---------------------------------------------------------------- 通用

    def _reminder_times(self) -> list[str]:
        return list(self.store.settings_snapshot().get("reminder_times") or [])

    def _claim_times(self) -> list[str]:
        """领取时刻：默认沿用提醒时刻推算，custom 模式下用独立列表。"""
        settings = self.store.settings_snapshot()
        if settings.get("claim_time_source") == "custom":
            return list(settings.get("claim_times") or [])
        return timeutil.derive_claim_times(
            self._reminder_times(), int(settings.get("claim_before_minutes", 10))
        )

    def _next_daily_claim(self, now: datetime) -> datetime | None:
        if not self.store.settings_snapshot()["daily_claim_enabled"]:
            return None
        return timeutil.next_fire(now, self._claim_times())

    def _next_fallback_claim(self, now: datetime) -> datetime | None:
        settings = self.store.settings_snapshot()
        if not (
            settings["daily_claim_enabled"] and settings["fallback_daily_enabled"]
            or settings["supercore_rewards_enabled"] and settings["fallback_supercore_enabled"]
        ):
            return None
        value = settings.get("fallback_claim_time") or ""
        return timeutil.next_fire(now, [value]) if value else None

    @_onebot_query_batch
    @claim_batch
    async def _run_fallback_claims(self) -> None:
        """每天静默补领一次；不探测未知身份，也不调用任何通知入口。"""
        now_dt = timeutil.now()
        settings = self._activity_settings(now_dt)
        value = settings.get("fallback_claim_time") or ""
        today = timeutil.today(now_dt)
        reset_time = settings.get("month_end_reset_time") or ""
        current_hhmm = now_dt.strftime("%H:%M")
        if (
            not value or current_hhmm < value
            or not (
                settings["daily_claim_enabled"] and settings["fallback_daily_enabled"]
                or settings["supercore_rewards_enabled"] and settings["fallback_supercore_enabled"]
            )
            or not self._activity_active(now_dt, settings)
            or not timeutil.within_claim_day(now_dt, today, reset_time)
        ):
            return
        rows = self._usable_credential_rows()
        routing = await self._resolve_credential_routing(rows)
        teams = [
            team for team in self.store.teams()
            if self.store.is_bound(team["platform_id"], team["group_id"])
        ]
        allowed = self.activity.scope()["allowed"]
        keys_by_task = {task["id"]: task["keys"] for task in PANEL_TASKS}
        done = self.store.supercore_rewards_today(today)
        points_cache: dict[str, int] = {}
        for row in rows:
            if not timeutil.within_claim_day(timeutil.now(), today, reset_time):
                break
            owner = str(row.get("owner_qq") or "")
            route = routing.get(owner) or {}
            mode = route.get("claim_mode")
            if mode not in {"team", "personal", "no_team"}:
                continue
            team = next(
                (
                    team for team in teams
                    if row.get("team_id") is not None
                    and str(team.get("server_team_id")) == str(row.get("team_id"))
                    and any(
                        mate.get("uid") == owner
                        for mate in (team.get("activity_members") or {}).values()
                    )
                ),
                None,
            )
            if mode == "team" and team is None:
                continue
            plat = (
                team["platform_id"]
                if team
                else (route.get("platform_id") or self._owner_platform(owner))
            )
            tasks: list[str] = []
            if mode != "no_team" and settings["daily_claim_enabled"] and settings["fallback_daily_enabled"]:
                tasks.append("daily_checkin")
                if self._member_paid_checkin_enabled(
                    plat, owner, str(route.get("notify_qq") or owner)
                ):
                    tasks.append("paid_checkin")
                if settings.get("auto_team_rewards"):
                    tasks.extend(AUTOMATIC_REWARD_TASKS)
            supercore_settings = self.store.settings_snapshot()
            if (
                supercore_settings["supercore_rewards_enabled"]
                and supercore_settings["fallback_supercore_enabled"]
                and supercore_settings["fallback_claim_time"]
                and current_hhmm >= supercore_settings["fallback_claim_time"]
                and self.store.supercore_identity(plat, owner)["status"] == "supercore"
            ):
                effective = self.store.effective_supercore_reward_schedules(plat, owner)
                empty_supercore_follow = (
                    supercore_settings["supercore_time_source"] == "derive"
                    and not supercore_settings["reminder_times"]
                )
                preferences = (
                    self.store.supercore_reward_times(plat, owner) if empty_supercore_follow else {}
                )
                for task in SUPERCORE_REWARD_TASKS:
                    task_id = task["id"]
                    # 没有提醒时刻只停止常规定时，跟随全局的开启项目仍可兜底。
                    due = any(slot <= current_hhmm for slot in effective.get(task_id, []))
                    if (
                        (due or preferences.get(task_id) == "global")
                        and not self._is_supercore_task_settled(owner, task_id, today)
                    ):
                        tasks.append(task_id)
            tasks = [
                task for task in tasks
                if all(allowed.get(key) for key in keys_by_task[task])
            ]
            if not tasks or not self.store.begin_owner_claim(owner, "fallback", day=today):
                continue
            try:
                result = await self.activity.claim_one_owner(
                    owner, tasks=tasks, points_cache=points_cache,
                    team_id=team["team_id"] if team else None, fallback=True,
                    claim_guard=self._require_auto_claim_scope,
                )
            except (ActivityError, TeamError) as error:
                self.store.finish_owner_claim(owner, "fallback", "failed", day=today)
                logger.info(
                    "[超核签到] 兜底领取失败 code=%s",
                    getattr(error, "code", "team_conflict"),
                )
                continue
            self.store.finish_owner_claim(
                owner, "fallback", result["status"], day=today,
                tasks=result.get("tasks"), rewards=result.get("rewards"),
            )
            for task in result.get("tasks") or []:
                if task["task"] in SUPERCORE_REWARD_TASK_IDS:
                    self.store.finish_supercore_reward(
                        owner, task["task"], task["status"], day=today
                    )
            logger.info("[超核签到] 兜底领取完成 status=%s", result["status"])

    def _activity_settings(self, now: datetime | None = None) -> dict[str, Any]:
        self.store.expire_activity(now or timeutil.now())
        return self.store.settings_snapshot()

    def _activity_active(self, now: datetime, settings: dict[str, Any]) -> bool:
        try:
            activity_scope(settings, now=now)
        except ActivityNotConfigured:
            return False
        return True

    def _next_supercore_reward_time(self, now: datetime) -> datetime | None:
        settings = self.store.settings_snapshot()
        day = timeutil.today(now)
        self._supercore_recovery_attempted = {
            key for key in self._supercore_recovery_attempted if key[0] == day
        }
        if settings["supercore_rewards_enabled"] and self._activity_active(now, settings):
            pending = self.store.supercore_rewards_today(day)
            for row in self._usable_credential_rows():
                owner = str(row.get("owner_qq") or "")
                plat = self._owner_platform(owner)
                if self.store.supercore_identity(plat, owner)["status"] == "non_supercore":
                    continue
                schedules = self.store.effective_supercore_reward_schedules(plat, owner)
                for task_id, entry in (pending.get(owner) or {}).items():
                    key = (day, owner, task_id)
                    if (
                        entry.get("status") == "pending"
                        and key not in self._supercore_inflight
                        and key not in self._supercore_recovery_attempted
                        and any(slot <= now.strftime("%H:%M") for slot in schedules.get(task_id, []))
                    ):
                        return now
        today_times, configured_times = self._supercore_reward_schedule_times(day)
        tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        today_target = timeutil.next_fire(now, today_times)
        if today_target is not None and today_target < tomorrow:
            return today_target
        return timeutil.next_fire(tomorrow - timedelta(microseconds=1), configured_times)

    def _link_check_times(self) -> list[str]:
        value = self.store.settings_snapshot().get("activity_link_check_times")
        return [item for item in value or [] if item]

    def _next_credential_check(self, now: datetime) -> datetime | None:
        settings = self.store.settings_snapshot()
        # 默认关闭：巡检会按固定间隔反复请求活动接口，交由管理员显式开启。
        if not settings.get("credential_check_enabled"):
            return None
        interval = int(settings.get("credential_check_interval_minutes") or 60)
        # 每轮在 ±jitter 分钟内随机偏移，避免固定间隔形成明显的自动化特征。
        jitter = int(settings.get("credential_check_jitter_minutes") or 0)
        offset = interval
        if jitter > 0:
            offset = max(1, interval + random.randint(-jitter, jitter))
        return now + timedelta(minutes=offset)
    def _next_team_discovery(self, now: datetime) -> datetime:
        target = now + timedelta(minutes=30)
        start = timeutil.parse_datetime(
            self.store.settings_snapshot().get("activity_start") or ""
        )
        return start if start and now < start < target else target

    @_onebot_query_batch
    @silent_batch
    @claim_batch
    async def _run_team_discovery(self) -> None:
        """定期发现本期真实队伍；与领取开关独立，不发送恢复公告。"""
        async with self._team_discovery_lock:
            settings = self._activity_settings()
            if not self._activity_active(timeutil.now(), settings):
                return
            rows = self._usable_credential_rows()
            routing = await self._resolve_credential_routing(rows)
            points_cache: dict = {}
            for row in rows:
                owner = str(row["owner_qq"])
                route = routing.get(owner) or {}
                if route.get("claim_mode") not in {"team", "personal", "no_team"}:
                    continue
                try:
                    snapshot = await self.activity.discover_team(owner, points_cache=points_cache)
                    if snapshot is None:
                        continue
                    registered = next((
                        team for team in self.store.teams()
                        if team.get("server_team_id") == snapshot["server_team_id"]
                    ), None)
                    uids = {mate["uid"] for mate in snapshot["activity_members"].values()}
                    links = self.store.member_links()
                    if registered:
                        platform_id, group_id = registered["platform_id"], registered["group_id"]
                    else:
                        previous_groups = self.store.previous_team_groups(snapshot)
                        if len(previous_groups) > 1:
                            logger.info("[超核签到] stage=team_discovery reason=history_ambiguous")
                            continue
                        if previous_groups:
                            platform_id, group_id = previous_groups[0]
                        else:
                            pairs = {
                                (info["platform_id"], info["group_id"])
                                for uid, info in routing.items()
                                if (uid in uids or uid == owner)
                                and info.get("platform_id") and info.get("group_id")
                            }
                            # A prior team route hides the original source group.
                            # Re-resolve it using the newly verified official roster.
                            movers = [
                                {**item, "team_id": snapshot["server_team_id"]}
                                for item in rows
                                if (item["owner_qq"] in uids or item is row)
                                and routing[item["owner_qq"]]["claim_mode"] == "team"
                            ]
                            if movers:
                                moved_routes = await self._resolve_credential_routing(movers)
                                pairs.update(
                                    (info["platform_id"], info["group_id"])
                                    for info in moved_routes.values()
                                    if info.get("platform_id") and info.get("group_id")
                                )
                            if len(pairs) != 1:
                                logger.info("[超核签到] stage=team_discovery reason=group_ambiguous")
                                continue
                            platform_id, group_id = next(iter(pairs))
                    if not self.store.is_bound(platform_id, group_id):
                        logger.info("[超核签到] stage=team_discovery reason=group_unbound")
                        continue
                    members = await self._mapping_candidates({
                        "platform_id": platform_id, "group_id": group_id,
                    })
                    if members is None:
                        continue
                    registered_members = await self._cached_group_members(platform_id, group_id)
                    self_id = await self._cached_self_id(platform_id)
                    present = {str(item.get("user_id")) for item in members}
                    if not self_id or self_id not in {
                        str(item.get("user_id")) for item in registered_members or []
                    }:
                        continue
                    identities = {str(row.get("initiator_qq") or owner), owner}
                    identities.update(
                        str(link["qq"]) for uid, link in links.items()
                        if uid in uids and link.get("qq")
                    )
                    if not identities & present:
                        continue
                    self.activity._require_claim_batch()
                    initial_mappings = {
                        str(item["owner_qq"]): str(item.get("initiator_qq") or item["owner_qq"])
                        for item in self._usable_credential_rows()
                        if str(item["owner_qq"]) in uids
                    }
                    self.store.register_discovered_team(
                        snapshot, platform_id=platform_id, group_id=group_id,
                        registrant=str(row.get("initiator_qq") or owner),
                        group_members=members, initial_mappings=initial_mappings,
                    )
                except (ActivityError, CredentialError, TeamError, OSError) as error:
                    logger.info(
                        "[超核签到] stage=team_discovery reason=%s",
                        error.code if isinstance(error, ActivityError) else "storage_or_conflict",
                    )
            await self._run_formation_catchups()

    @silent_batch
    @claim_batch
    async def _run_formation_catchups(self, team_id: str | None = None) -> None:
        """只有已观察到等待开队的队伍才补领；不调用任何消息出口。"""
        at = self.activity._claim_batch_time()
        settings = self._activity_settings(at)
        due = [slot for slot in self._claim_times() if slot < at.strftime("%H:%M")]
        if (
            not settings["daily_claim_enabled"] or not due
            or not self._activity_active(timeutil.now(), settings)
        ):
            return
        today = timeutil.today(at)
        daily_flow = (settings.get("activity_flow_map") or {}).get("daily_checkin")
        if not daily_flow:
            return
        rows = self._usable_credential_rows()
        routing = await self._resolve_credential_routing(rows)
        points_cache: dict[str, int] = {}
        latest_attempts = self.store.formation_attempts(today)
        for team in self.store.teams():
            if (
                team_id is not None and team["team_id"] != team_id
                or not formation.ready(team)
                or team.get("formation_catchup_day") != today
                or not self.store.is_bound(team["platform_id"], team["group_id"])
            ):
                continue
            uids = {mate["uid"] for mate in team.get("activity_members", {}).values()}
            settled = True
            for row in rows:
                owner = str(row["owner_qq"])
                if owner not in uids or (routing.get(owner) or {}).get("claim_mode") == "inactive":
                    continue
                if self.store.flow_conclusion(owner, int(daily_flow), today) in {"claimed", "already"}:
                    continue
                attempted = latest_attempts.get(owner)
                if (
                    attempted
                    and at - datetime.fromisoformat(attempted) < timedelta(minutes=30)
                ):
                    settled = False
                    continue
                if not self.activity._claim_batch_valid():
                    return
                half_hour = at.replace(minute=at.minute // 30 * 30).strftime("%H:%M")
                slot = f"formation:{team['server_team_id']}:{half_hour}"
                if not self.store.begin_owner_claim(owner, slot, day=today):
                    settled = False
                    continue
                tasks = ["daily_checkin"]
                if settings.get("auto_team_rewards"):
                    tasks.extend(AUTOMATIC_REWARD_TASKS)
                try:
                    result = await self.activity.claim_one_owner(
                        owner, tasks=tasks, points_cache=points_cache,
                        team_id=team["team_id"], silent=True,
                        claim_guard=self._require_auto_claim_scope,
                    )
                    if not self.activity._claim_batch_valid():
                        return
                    self.store.finish_owner_claim(
                        owner, slot, result["status"], day=today,
                        tasks=result.get("tasks"), rewards=result.get("rewards"),
                    )
                    settled = settled and result["status"] in {"claimed", "already", "invalid_credential"}
                except (ActivityError, CredentialError, TeamError) as error:
                    if not self.activity._claim_batch_valid():
                        return
                    self.store.finish_owner_claim(owner, slot, "failed", day=today)
                    settled = False
                    logger.info(
                        "[超核签到] stage=formation_catchup code=%s",
                        getattr(error, "code", "storage_or_conflict"),
                    )
            current = self.store.get_team(team["team_id"])
            if settled and current and formation.ready(current):
                self.store.update_team(team["team_id"], formation_catchup_day="")


    def _next_month_end_reset(self, now: datetime) -> datetime | None:
        value = self.store.settings_snapshot().get("month_end_reset_time") or ""
        return timeutil.month_end_fire(now, value) if value else None

    def _bound_event(self, event) -> bool:
        return bool(event.get_group_id()) and self.store.is_bound(
            str(event.get_platform_id() or ""), str(event.get_group_id() or "")
        )

    @staticmethod
    def _member_labels(members):
        return {
            str(member["user_id"]): str(member.get("card") or member.get("nickname") or "群成员")
            for member in members or [] if member.get("user_id") is not None
        }

    @staticmethod
    def _at_targets(event: AstrMessageEvent) -> list[str]:
        self_id = str(event.get_self_id() or "")
        targets: list[str] = []
        for component in getattr(event.message_obj, "message", []) or []:
            if isinstance(component, Comp.At):
                qq = str(component.qq or "")
                if qq and qq != self_id and qq != "all" and qq not in targets:
                    targets.append(qq)
        return targets

    @staticmethod
    def _at_names(event: AstrMessageEvent) -> dict[str, str]:
        """被 @ 者的群名片或昵称（AstrBot 转换消息时已填好）。"""
        return {
            str(component.qq): str(component.name)
            for component in getattr(event.message_obj, "message", []) or []
            if isinstance(component, Comp.At) and getattr(component, "name", "")
        }

    def _wake_prefix(self, umo: str) -> str:
        try:
            config = self.context.get_config(umo)
            prefixes = config["wake_prefix"]
        except Exception:
            logger.error("[超核签到] wake_prefix_lookup")
            return "<唤醒词>"
        if not isinstance(prefixes, list):
            logger.error("[超核签到] wake_prefix_type")
            return "<唤醒词>"
        if not prefixes:
            return ""
        prefix = prefixes[0]
        if not isinstance(prefix, str):
            logger.error("[超核签到] wake_prefix_type")
            return "<唤醒词>"
        if any(unicodedata.category(char).startswith("C") for char in prefix):
            logger.error("[超核签到] wake_prefix_control")
            return "<唤醒词>"
        return prefix

    def _cmd(self, umo: str, sub: str) -> str:
        name = sub.split(" ", 1)[0]
        group = next(
            (spec["group"] for spec in SUPERCORE_COMMAND_SPECS if spec["name"] == name),
            COMMAND_GROUP,
        )
        return f"{self._wake_prefix(umo)}{group} {sub}"

    def _login_prompt(self, umo: str = "", *, relogin: bool = False) -> str:
        settings = self.store.settings_snapshot()
        private_on = bool(settings.get("private_login_enabled", True))
        group_on = bool(settings.get("group_login_enabled", True))
        cmd = self._cmd(umo, "登录")
        group_place = "本群" if ":GroupMessage:" in umo else "已绑定的群里"
        if private_on and group_on:
            place = f"在{group_place}或私聊 Bot"
        elif group_on:
            place = f"在{group_place}"
        elif private_on:
            place = "私聊 Bot"
        else:
            action = "重新录入" if relogin else "录入"
            return f"请由管理员在管理页面{action}凭证。"
        separator = " " if private_on else ""
        if relogin:
            return f"请{place}{separator}发送「{cmd}」重新登录。"
        return f"请先{place}{separator}发送「{cmd}」。"

    def _credential_mode_enabled(self, group_id: str) -> bool:
        key = "group_login_enabled" if group_id else "private_login_enabled"
        return bool(self.store.settings_snapshot().get(key, True))

    def _delete_guidance(self, umo: str = "") -> str:
        settings = self.store.settings_snapshot()
        private_on = bool(settings.get("private_login_enabled", True))
        group_on = bool(settings.get("group_login_enabled", True))
        cmd = self._cmd(umo, "删除")
        if private_on and group_on:
            place = "在已绑定群或私聊 Bot"
        elif group_on:
            place = "在已绑定群"
        elif private_on:
            place = "私聊 Bot"
        else:
            return "请联系 Bot 管理员在管理页面删除保存的凭证。"
        separator = " " if place.endswith("Bot") else ""
        return f"可{place}{separator}发送「{cmd}」，二次确认后删除保存的凭证。"

    def _mode_disabled_reply(
        self, is_group: bool, umo: str = "", *, action: str = "登录"
    ) -> str:
        settings = self.store.settings_snapshot()
        private_on = bool(settings.get("private_login_enabled", True))
        group_on = bool(settings.get("group_login_enabled", True))
        if action == "删除":
            where = "群聊" if is_group else "私聊"
            return f"{where}凭证操作未开启。{self._delete_guidance(umo)}"
        cmd = self._cmd(umo, "登录")
        if is_group:
            if private_on:
                return f"群聊扫码登录未开启，请私聊 Bot 发送「{cmd}」或在管理页面录入凭证。"
            return "群聊和私聊扫码登录均未开启，请由管理员在管理页面录入凭证。"
        if group_on:
            return f"私聊扫码登录未开启，请在已绑定的群里发送「{cmd}」或在管理页面录入凭证。"
        return "私聊和群聊扫码登录均未开启，请由管理员在管理页面录入凭证。"
    def _activity_error_reply(self, error: Exception, umo: str) -> str:
        if isinstance(error, ActivityError):
            if error.code == "no_credential":
                return self._login_prompt(umo) + "登录后再刷新或建队。"
            if error.code == "invalid_credential":
                return "活动凭证已失效。" + self._login_prompt(umo, relogin=True)
        return str(error)

    def _event_ids(self, event: AstrMessageEvent) -> tuple[str, str, str, str]:
        # AstrBot 开启 unique_session 时群消息的 UMO 会按发送者拆分，小队数据统一用群级 UMO。
        platform_id = str(event.get_platform_id() or "")
        group_id = str(event.get_group_id() or "")
        umo = f"{platform_id}:GroupMessage:{group_id}" if group_id else event.unified_msg_origin
        return umo, platform_id, group_id, str(event.get_sender_id() or "")

    def _log_command(self, event: AstrMessageEvent, command: str) -> None:
        _, platform_id, group_id, _ = self._event_ids(event)
        logger.info(
            "[超核签到] command_received command=%s platform=%s group=%s",
            command,
            platform_id,
            group_id or "private",
        )

    def _bind_group(self, platform_id: str, group_id: str) -> bool:
        changed = self.store.bind_group(platform_id, group_id)
        if changed:
            self._panel_query_cache.clear()
        return changed

    def _unbind_group(self, platform_id: str, group_id: str) -> bool:
        changed = self.store.unbind_group(platform_id, group_id)
        if changed:
            self._panel_query_cache.clear()
        return changed
    def _team_for(self, umo: str, qq: str) -> dict[str, Any] | None:
        return self.store.team_of_member(umo, qq)

    async def _mapping_candidates(
        self, team: dict[str, Any], *, registered_members: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]] | None:
        """对应关系的候选群成员：同一 Bot 下所有已绑定群的成员并集（#25）。

        队员可能只在其他已绑定群里，只允许对应登记群成员会挡住这种情况。
        """
        platform_id = str(team["platform_id"])
        pairs = [
            (platform_id, str(item["group_id"]))
            for item in self.store.settings_snapshot().get("bindings") or []
            if str(item["platform_id"]) == platform_id
        ]
        registered = (platform_id, str(team["group_id"]))
        if registered not in pairs:
            pairs.append(registered)
        merged: dict[str, dict[str, Any]] = {}
        for _, group_id in pairs:
            members = (
                registered_members if group_id == registered[1] and registered_members is not None
                else await self._cached_group_members(platform_id, group_id)
            )
            if members is None:
                if registered_members is not None:
                    # An explicit registration has already verified the target.
                    # Other groups contribute mappings only when their roster is available.
                    continue
                # 任何一个群读不到名单就无法判断「他是否在已绑定群里」，直接放弃。
                return None
            for item in members:
                if item.get("user_id") is None:
                    continue
                merged.setdefault(str(item["user_id"]), item)
        return list(merged.values())

    def _credential_owners(self, team: dict[str, Any]) -> set[str]:
        server_team_id = team.get("server_team_id")
        if server_team_id is None:
            return set()
        try:
            return {
                str(row["owner_qq"])
                for row in self.credentials.rows()
                if row.get("verified")
                and str(row.get("team_id")) == str(server_team_id)
            }
        except CredentialError:
            return set()

    def _usable_credential_owners(self, team: dict[str, Any]) -> set[str]:
        server_team_id = team.get("server_team_id")
        if server_team_id is None:
            return set()
        try:
            return {
                str(row["owner_qq"])
                for row in self.credentials.rows()
                if row.get("verified")
                and not row.get("invalid")
                and str(row.get("team_id")) == str(server_team_id)
            }
        except CredentialError:
            return set()
    async def _render_card(self, card: tuple[str, dict[str, Any]]) -> str | None:
        template, data = card
        try:
            data = await avatars.embed_card_avatars(data)
            return await self.html_render(template, data, options=dict(cards.RENDER_OPTIONS))
        except Exception:  # noqa: BLE001 - 渲染失败时降级为纯文本
            logger.info("[超核签到] stage=card_render success=false")
            return None

    async def _send_chain(self, umo: str, chain: list[Any]) -> bool:
        try:
            await self.context.send_message(umo, MessageChain(chain=chain))
            return True
        except Exception:
            logger.info("[超核签到] stage=message_send success=false")
            return False

    async def _refresh_team(self, team, members, *, owner_qq=None, slot=None):
        """失败只记录固定错误码；卡片继续使用上次成功快照。"""
        if members is None:
            return team, "群成员读取失败，已保留最近同步数据。"
        all_members = await self._mapping_candidates(team)
        if all_members is None:
            all_members = members
        try:
            refreshed = await self.activity.refresh(
                team["team_id"], all_members, owner_qq=owner_qq, slot=slot
            )
            await self._run_formation_catchups(refreshed["team_id"])
            refreshed = self.store.get_team(refreshed["team_id"]) or refreshed
            return refreshed, None
        except (ActivityError, TeamError) as exc:
            code = exc.code if isinstance(exc, ActivityError) else "team_conflict"
            logger.info("[超核签到] stage=team_refresh code=%s success=false", code)
            message = self._activity_error_reply(exc, team.get("umo", ""))
            return self.store.get_team(team["team_id"]) or team, message
    async def _refresh_gifts(self, team, *, reuse_today_claim: bool = False):
        try:
            return await self.activity.refresh_gifts(
                team["team_id"], reuse_today_claim=reuse_today_claim
            )
        except (ActivityError, TeamError) as exc:
            code = exc.code if isinstance(exc, ActivityError) else "team_conflict"
            logger.info("[超核签到] stage=gift_refresh code=%s success=false", code)
            current = self.store.get_team(team["team_id"]) or team
            return {**current, "gift_states": {}}

    def _owner_platform(
        self, owner: str, *, preferred_platform: str | None = None
    ) -> str:
        if preferred_platform and preferred_platform.strip():
            return preferred_platform.strip()
        try:
            record = self.credentials.get(owner)
        except CredentialError:
            record = None
        if record and record.get("origin_platform_id"):
            return str(record["origin_platform_id"])
        for team in self.store.teams():
            if team.get("server_team_id") is not None and record and str(
                team.get("server_team_id")
            ) == str(record.get("team_id")):
                return str(team["platform_id"])
            for mate in (team.get("activity_members") or {}).values():
                if mate.get("uid") == owner or mate.get("reminder_qq") == owner:
                    return str(team["platform_id"])
        bindings = self.store.settings_snapshot().get("bindings") or []
        if bindings:
            return str(bindings[0]["platform_id"])
        platforms = sorted(self._platforms())
        return platforms[0] if platforms else "aiocqhttp"

    def _supercore_identity_meta(
        self, platform_id: str, owner: str | None
    ) -> dict[str, Any]:
        if not owner:
            return {
                "supercore_status": "unknown",
                "supercore_checked_at": None,
                "supercore_flow_id": None,
                "supercore_flow_key": None,
                "supercore_flow_label": "",
                "supercore_tooltip": "",
            }
        info = self.store.supercore_identity(platform_id, owner)
        status = info["status"]
        checked_at = info["checked_at"]
        flow_id = info["flow_id"]
        flow_key = info["flow_key"]
        flow_label = SUPERCORE_FLOW_LABELS.get(str(flow_key or ""), "")
        if not flow_label and flow_id:
            flow_map = self.store.settings_snapshot().get("activity_flow_map") or {}
            matched_key = next(
                (k for k, v in flow_map.items() if int(v) == int(flow_id)), ""
            )
            flow_label = SUPERCORE_FLOW_LABELS.get(matched_key, f"流程 {flow_id}")
        date_str = str(checked_at or "")[:10]
        tooltip = ""
        if status == "supercore":
            basis_parts = [p for p in (flow_label, date_str) if p]
            basis = "，".join(basis_parts) if basis_parts else "已核实"
            tooltip = f"超核玩家（依据：{basis}）"
        return {
            "supercore_status": status,
            "supercore_checked_at": checked_at,
            "supercore_flow_id": flow_id,
            "supercore_flow_key": flow_key,
            "supercore_flow_label": flow_label,
            "supercore_tooltip": tooltip,
        }

    @claim_batch
    async def _probe_unknown_credentials_on_startup(self) -> None:
        """插件启动时，对现有的、身份为「未知」的可用凭证各补探测一次，间隔不小于 1 秒。"""
        now_dt = timeutil.now()
        settings = self._activity_settings(now_dt)
        if not self._activity_active(now_dt, settings):
            return
        usable_rows = self._usable_credential_rows()
        if not usable_rows:
            return
        today = timeutil.today(now_dt)
        routing = await self._resolve_credential_routing(usable_rows)
        probed_count = 0
        for row in usable_rows:
            owner = str(row.get("owner_qq") or "").strip()
            if not owner:
                continue
            if (routing.get(owner) or {}).get("claim_mode") not in {"team", "personal", "no_team"}:
                continue
            plat = self._owner_platform(owner)
            if self.store.supercore_identity(plat, owner)["status"] != "unknown":
                continue
            if probed_count > 0:
                await self.activity._sleep(1.0)
            probed_count += 1
            self.store.mark_probe_attempted(owner, today)
            await self.activity.probe_supercore_identity(
                owner, platform_id=plat, claim_guard=self._require_auto_claim_scope
            )
        await self._notify_pending_invalid_personal_credentials(
            now_dt, daytime_only=True
        )
    @claim_batch
    async def _probe_unknown_credentials_for_today(self, today: str) -> None:
        """每天第一个领取时刻，对已尝试过首次探测但结果仍为「未知」的可用凭证补探测一次（每份凭证每天最多一次）。"""
        usable_rows = self._usable_credential_rows()
        if not usable_rows:
            return
        has_prior_probes = bool(self.store.state.get("probes"))
        if not has_prior_probes:
            return
        routing = await self._resolve_credential_routing(usable_rows)
        probed_count = 0
        for row in usable_rows:
            owner = str(row.get("owner_qq") or "").strip()
            if not owner:
                continue
            route = routing.get(owner) or {}
            if route.get("claim_mode") == "inactive":
                continue
            plat = self._owner_platform(owner, preferred_platform=route.get("platform_id"))
            if self.store.supercore_identity(plat, owner)["status"] != "unknown":
                continue
            if self.store.probe_attempted(owner, today):
                continue
            if probed_count > 0:
                await self.activity._sleep(1.0)
            probed_count += 1
            self.store.mark_probe_attempted(owner, today)
            await self.activity.probe_supercore_identity(
                owner, platform_id=plat, claim_guard=self._require_auto_claim_scope
            )
        await self._notify_pending_invalid_personal_credentials(
            timeutil.now(), daytime_only=True
        )

    async def _refresh_after_login(
        self,
        owner: str,
        platform_id: str | None = None,
        *,
        initiator: str | None = None,
    ) -> None:
        should_probe = False
        if self.credentials.usable(owner) is not None:
            self.store.clear_invalid_owner(owner)
            should_probe = True
        targets = {owner}
        if initiator:
            targets.add(initiator)
        team = next(
            (
                candidate
                for candidate in self.store.teams()
                if (
                    any(
                        mate.get("uid") == owner
                        or mate.get("reminder_qq") in targets
                        for mate in candidate.get("activity_members", {}).values()
                    )
                    if candidate.get("server_team_id") is not None
                    else bool(targets & set(candidate.get("members", [])))
                )
                and (platform_id is None or candidate["platform_id"] == platform_id)
            ),
            None,
        )
        if team and self.store.is_bound(team["platform_id"], team["group_id"]):
            members = await self._mapping_candidates(team)
            if members is not None:
                present = {str(item.get("user_id")) for item in members}
                if targets & present:
                    team, _ = await self._refresh_team(team, members, owner_qq=owner)
                    await self._refresh_gifts(team)
        if should_probe and self.credentials.usable(owner) is not None:
            plat = self._owner_platform(owner, preferred_platform=platform_id)
            today = timeutil.today(timeutil.now())
            self.store.mark_probe_attempted(owner, today)
            await self.activity.probe_supercore_identity(owner, platform_id=plat)
            await self._notify_pending_invalid_personal_credentials(
                timeutil.now(), daytime_only=True
            )
    # ---------------------------------------------------------------- 指令：群管理

    def _consent_pending(self, platform_id: str, owner: str) -> bool:
        session = self._login_sessions.get(owner)
        return bool(
            session
            and session["platform_id"] == platform_id
            and session["notice_ready"]
            and session["task"] is None
            and session["expires"] > time.monotonic()
        )

    def _session_active(
        self, platform_id: str, owner: str, group_id: str = ""
    ) -> bool:
        session = self._login_sessions.get(owner)
        if not session or session["platform_id"] != platform_id:
            return False
        if session.get("group_id", "") != group_id:
            return False
        return bool(
            session["notice_ready"] and session["expires"] > time.monotonic()
        )

    def _is_reply_to_session(
        self, event: AstrMessageEvent, session: dict[str, Any]
    ) -> bool:
        self_id = str(event.get_self_id() or "")
        recorded_ids = session.get("message_ids") or set()
        for component in getattr(event.message_obj, "message", []) or []:
            if not isinstance(component, Comp.Reply):
                continue
            reply_id = str(getattr(component, "id", "") or "").strip()
            if recorded_ids:
                if reply_id and reply_id in recorded_ids:
                    return True
                return False
            sender_id = str(getattr(component, "sender_id", "") or "")
            if sender_id and sender_id != "0" and sender_id != self_id:
                return False
            reply_time = getattr(component, "time", 0) or 0
            text = (getattr(component, "message_str", "") or "").strip()
            if reply_time and reply_time >= int(session.get("started_wall", 0)):
                return sender_id == self_id
            if any(
                marker in text
                for marker in (
                    "愿意提交的话",
                    "这次会做什么",
                    "请用加入活动时使用的 QQ 扫码",
                    "请用加入活动时使用的微信扫码",
                    "二维码已过期",
                )
            ):
                return not sender_id or sender_id == "0" or sender_id == self_id
            return False
        return False

    async def _send_login_chain(
        self,
        event: AstrMessageEvent,
        session: dict[str, Any],
        chain: list[Any],
        *,
        qr_image: bool = False,
    ) -> None:
        group_id = session.get("group_id", "")
        if group_id or qr_image:
            prefix = [Comp.At(qq=session["initiator_qq"]), Comp.Plain(" ")] if group_id else []
            full_chain = prefix + list(chain)
            platform = self.context.get_platform_inst(session["platform_id"])
            bot = getattr(platform, "bot", None) if platform else None
            action = getattr(bot, "call_action", None)
            if callable(action):
                segments = []
                for seg in full_chain:
                    if isinstance(seg, Comp.At):
                        segments.append(
                            {"type": "at", "data": {"qq": str(seg.qq)}}
                        )
                        segments.append({"type": "text", "data": {"text": " "}})
                    elif isinstance(seg, Comp.Plain):
                        text = getattr(seg, "text", "")
                        if text and text.strip():
                            segments.append(
                                {"type": "text", "data": {"text": text}}
                            )
                    elif isinstance(seg, Comp.Image):
                        file_val = getattr(seg, "file", None) or getattr(
                            seg, "value", None
                        )
                        if isinstance(file_val, (bytes, bytearray)):
                            import base64

                            file_val = "base64://" + base64.b64encode(
                                file_val
                            ).decode("ascii")
                        segments.append(
                            {
                                "type": "image",
                                "data": {"file": str(file_val or "")},
                            }
                        )
                try:
                    target = {"group_id": int(group_id)} if group_id else {
                        "user_id": int(session.get("initiator_qq") or event.get_sender_id())
                    }
                    resp = await action(
                        "send_group_msg" if group_id else "send_private_msg",
                        message=segments,
                        **target,
                    )
                    if isinstance(resp, dict) and "data" in resp and isinstance(
                        resp["data"], dict
                    ):
                        resp = resp["data"]
                    msg_id = (
                        resp.get("message_id")
                        if isinstance(resp, dict)
                        else None
                    )
                    if msg_id is not None and str(msg_id).strip():
                        session.setdefault("message_ids", set()).add(str(msg_id).strip())
                        if qr_image:
                            session.setdefault("qr_message_ids", set()).add(str(msg_id).strip())
                    return
                except AssertionError:
                    pass
            resp = await event.send(event.chain_result(full_chain))
            if isinstance(resp, dict):
                data = resp.get("data", resp)
                msg_id = data.get("message_id") if isinstance(data, dict) else None
                if msg_id is not None and str(msg_id).strip():
                    session.setdefault("message_ids", set()).add(str(msg_id).strip())
                    if qr_image:
                        session.setdefault("qr_message_ids", set()).add(str(msg_id).strip())
            return
        if len(chain) == 1 and isinstance(chain[0], Comp.Plain):
            await event.send(event.plain_result(chain[0].text))
        else:
            await event.send(event.chain_result(chain))

    async def _recall_login_qr(self, session: dict[str, Any]) -> None:
        message_ids = session.pop("qr_message_ids", set())
        if not message_ids:
            return
        try:
            platform = self.context.get_platform_inst(session["platform_id"])
            action = getattr(getattr(platform, "bot", None), "call_action", None)
            if not callable(action):
                return
            for message_id in message_ids:
                try:
                    await asyncio.wait_for(
                        action("delete_msg", message_id=int(message_id)), timeout=5
                    )
                except Exception:
                    logger.debug("[超核签到] credential_stage=qr_recall success=false")
        except Exception:
            logger.debug("[超核签到] credential_stage=qr_recall success=false")

    async def _login_allowed(self, event) -> bool:
        if event.get_group_id():
            return False
        platform_id = str(event.get_platform_id() or "")
        owner = str(event.get_sender_id() or "")
        if platform_id not in self._platforms() or not owner:
            return False
        pairs = {
            (item["platform_id"], item["group_id"])
            for item in self.store.settings_snapshot()["bindings"]
            if item["platform_id"] == platform_id
        }
        # 解绑后不保留旧名单；提醒仍调用实时 group_members，不读此缓存。
        bound = {
            (item["platform_id"], item["group_id"])
            for item in self.store.settings_snapshot()["bindings"]
        }
        self._member_cache = {
            key: value for key, value in self._member_cache.items() if key in bound
        }
        for pair in sorted(pairs):
            cached = self._member_cache.get(pair)
            if cached and cached[0] > time.monotonic() and owner in cached[1]:
                return True
            # 缓存过期、首次请求或名单未命中，都只重拉一次。
            members = await group_members(self.context, *pair)
            if members is None:
                self._member_cache.pop(pair, None)
                return False
            ids = {
                str(item["user_id"])
                for item in members
                if item.get("user_id") is not None
            }
            self._member_cache[pair] = (time.monotonic() + 600, ids)
            if owner in ids:
                return True
        return False

    async def _cancel_login(self, owner: str) -> None:
        session = self._login_sessions.pop(owner, None)
        if not session:
            return
        session["expiry"].cancel()
        task = session["task"]
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._recall_login_qr(session)

    async def _cancel_disabled_credential_sessions(self, settings: dict[str, Any]) -> None:
        logins = list(self._login_sessions.items())
        deletions = list(self._delete_sessions.items())

        def disabled(group_id: str) -> bool:
            key = "group_login_enabled" if group_id else "private_login_enabled"
            return not settings.get(key, True)

        for key, session in deletions:
            if disabled(key[1]) and self._delete_sessions.get(key) is session:
                self._cancel_delete(key)
        for owner, session in logins:
            if disabled(session.get("group_id", "")) and self._login_sessions.get(owner) is session:
                await self._cancel_login(owner)

    def _apply_scanned_team_check(
        self,
        initiator: str,
        metadata: dict[str, Any],
        group_members_list: list[dict[str, Any]] | None = None,
        *,
        join_reminder: bool | None = None,
    ) -> str | None:
        scanned_uid = metadata.get("owner_qq") or initiator
        if metadata.get("team_id") is None:
            return None
        server_team_id = str(metadata["team_id"])
        registered = next(
            (
                team
                for team in self.store.teams()
                if team.get("server_team_id") is not None
                and str(team.get("server_team_id")) == server_team_id
            ),
            None,
        )
        if registered is None:
            return None
        mate = next(
            (
                item
                for item in registered.get("activity_members", {}).values()
                if item.get("uid") == scanned_uid
            ),
            None,
        )
        if mate is not None:
            if join_reminder is None:
                join_reminder = not registered.get("auto_registered", False)
            mapped_qq = mate.get("reminder_qq")
            if mapped_qq is None and scanned_uid == initiator and join_reminder:
                mapped_qq = initiator
            if mapped_qq == initiator:
                return None
            updated = self.store.map_member(
                registered["team_id"],
                mate["member_id"],
                initiator,
                list(group_members_list or []),
                join_reminder=join_reminder,
            )
            if updated["activity_members"][mate["member_id"]].get("reminder_qq") != initiator:
                return None
            return metadata.get("self_name") or mate.get("name") or scanned_uid
        if scanned_uid == initiator:
            return None
        return metadata.get("self_name") or scanned_uid

    def _delete_pending(self, platform_id: str, sender: str, group_id: str = "") -> bool:
        session = self._delete_sessions.get((platform_id, group_id, sender))
        return bool(session and session["expires"] > time.monotonic())

    def _cancel_delete(self, key: tuple[str, str, str]) -> None:
        session = self._delete_sessions.pop(key, None)
        if session and session.get("expiry"):
            session["expiry"].cancel()

    def _credential_mappings(self, platform_id: str) -> dict[str, set[str]]:
        mappings: dict[str, set[str]] = {}
        for team in self.store.teams():
            if team.get("platform_id") != platform_id or not self.store.is_bound(
                platform_id, str(team.get("group_id") or "")
            ):
                continue
            for mate in (team.get("activity_members") or {}).values():
                owner = str(mate.get("uid") or "")
                target = str(mate.get("reminder_qq") or "")
                if owner and target:
                    mappings.setdefault(owner, set()).add(target)
        return mappings

    def _credential_candidates(self, platform_id: str, member: str) -> list[dict[str, Any]]:
        """当前小队对应优先于旧发起人；扫码账号本人始终保留撤回权。"""
        mappings = self._credential_mappings(platform_id)
        result = []
        for row in self.credentials.rows():
            owner = str(row["owner_qq"])
            mapped = mappings.get(owner, set())
            if (
                owner == member
                or member in mapped
                or not mapped and row.get("initiator_qq") == member
            ):
                result.append({**row, "mapping_ambiguous": len(mapped) > 1 and owner != member})
        return result

    async def _finish_delete(self, event: AstrMessageEvent, text: str) -> str:
        _, platform_id, group_id, sender = self._event_ids(event)
        key = (platform_id, group_id, sender)
        session = self._delete_sessions.get(key)
        if not session or session["expires"] <= time.monotonic():
            self._cancel_delete(key)
            return ""
        if text == "取消删除":
            self._cancel_delete(key)
            event.stop_event()
            return "已取消删除，凭证和登录状态未改变。"
        if text != f"确认删除 {session['code']}":
            return ""
        self._cancel_delete(key)
        event.stop_event()

        def valid() -> bool:
            if not self._credential_mode_enabled(group_id):
                return False
            if group_id and not self._bound_event(event):
                return False
            if session["admin_target"] and not permissions.is_astrbot_admin(event):
                return False
            rows = self._credential_candidates(platform_id, session["member"])
            if session["owner"] is None:
                return not rows
            if tuple(sorted(self._credential_mappings(platform_id).get(session["owner"], set()))) != session["mapping"]:
                return False
            if (
                len(rows) != 1
                or rows[0]["owner_qq"] != session["owner"]
                or rows[0]["mapping_ambiguous"]
            ):
                return False
            record = self.credentials.get(session["owner"])
            return bool(record and record.get("revision") == session["revision"])

        if not valid():
            return "权限、设置、绑定或凭证已变化，请重新发起删除。"
        for owner, expected in session["logins"].items():
            if self._login_sessions.get(owner) is not expected:
                return "关联登录状态已变化，请重新发起删除。"
        for owner, expected in session["logins"].items():
            if expected is not None:
                await self._cancel_login(owner)
        if not valid() or any(
            self._login_sessions.get(owner) is not None for owner in session["logins"]
        ):
            return "权限、设置、绑定或凭证已变化，请重新发起删除。"
        owner = session["owner"]
        if owner is None:
            return "已取消对应的进行中登录；没有已保存的凭证。"
        try:
            if not self.credentials.delete_exact(owner, expected_revision=session["revision"]):
                return "凭证已变化或不存在，请重新发起删除。"
        except CredentialError:
            return "凭证删除失败，请联系管理员。"
        cleanup_failed = False
        try:
            for team in self.store.teams():
                self.store.clear_owner_observations(team["team_id"], owner)
        except Exception as error:
            cleanup_failed = True
            logger.warning("[超核签到] credential_observation_clear_failed error=%s", type(error).__name__)
        target = f"成员 {session['member']} 的" if session["admin_target"] else "本人的"
        cancelled = any(value is not None for value in session["logins"].values())
        login_note = "，并取消对应的进行中登录" if cancelled else ""
        cleanup_note = "状态清理失败，请联系管理员。" if cleanup_failed else ""
        return (
            f"已删除{target}插件凭证{login_note}。{cleanup_note}"
            "删除副本不会撤销授权；请在 QQ 或微信授权管理中自行解除应用授权。"
        )

    @filter.custom_filter(CredentialMessageFilter, False)
    @filter.event_message_type(filter.EventMessageType.ALL, priority=HANDLER_PRIORITY)
    async def credential_message(self, event: AstrMessageEvent):
        """拦截群内凭证，处理登录及凭证删除的会话回复。"""
        group_id = str(event.get_group_id() or "")
        text = (event.get_message_str() or "").strip()
        if group_id and binding.suspected_credential(text):
            event.stop_event()
            yield event.plain_result(
                "疑似账号凭证，请发送者立即撤回。群内不接收、不保存凭证，请使用扫码登录或管理页面。"
            )
            return
        owner = str(event.get_sender_id() or "")
        platform_id = str(event.get_platform_id() or "")
        if binding.is_delete_action(text):
            result = await self._finish_delete(event, text)
            if result:
                yield event.plain_result(result)
            return
        if text not in binding.LOGIN_ACTIONS:
            return
        session = self._login_sessions.get(owner)
        if (
            not session
            or session["platform_id"] != platform_id
            or session.get("group_id", "") != group_id
            or not session["notice_ready"]
            or session["expires"] <= time.monotonic()
        ):
            return
        if group_id:
            if not self._bound_event(event):
                return
            if not self._is_reply_to_session(event, session):
                return
        event.stop_event()
        if text != "放弃登录" and not self._credential_mode_enabled(group_id):
            await self._cancel_login(owner)
            yield event.plain_result(self._mode_disabled_reply(bool(group_id), session.get("umo", "")))
            return
        if not group_id and not await self._login_allowed(event):
            await self._cancel_login(owner)
            return
        if self._login_sessions.get(owner) is not session:
            return
        if text != "放弃登录" and not self._credential_mode_enabled(group_id):
            await self._cancel_login(owner)
            yield event.plain_result(self._mode_disabled_reply(bool(group_id), session.get("umo", "")))
            return
        if text == "放弃登录":
            await self._cancel_login(owner)
            await self._send_login_chain(
                event, session, [Comp.Plain("已放弃本次登录。")]
            )
            return
        if text == "同意":
            if session["task"] is not None:
                return
            session["consent_at"] = timeutil.now().isoformat()
            session["event"] = event
            session["task"] = asyncio.create_task(
                self._complete_login(event, owner, session)
            )
            return
        if text == "刷新二维码":
            if not session.get("consent_at"):
                return
            session["event"] = event
            task = session.get("task")
            if task is not None and not task.done():
                refresh_event = session.get("refresh_event")
                if refresh_event is not None:
                    refresh_event.set()
            else:
                session["task"] = asyncio.create_task(
                    self._complete_login(event, owner, session)
                )

    async def _complete_login(
        self, event, owner: str, session: dict[str, Any]
    ) -> None:
        try:
            scope = self._activity_scope()
        except ActivityNotConfigured as exc:
            await self._send_login_chain(
                event, session, [Comp.Plain(f"{exc}。设置好活动链接后再来登录。")]
            )
            return
        is_wx = session.get("login_channel") == "wx"
        qr_prompt = (
            (
                "请用加入活动时使用的微信扫码并确认授权（应用名显示「腾讯游戏活动号」）。"
                if is_wx
                else "请用加入活动时使用的 QQ 扫码（不一定是群里这个账号）。"
            )
            + "如需换一张可回复「刷新二维码」，取消请回复「放弃登录」。"
        )
        login_cls = WeChatQRLogin if is_wx else QRLogin
        refresh_event = asyncio.Event()
        session["refresh_event"] = refresh_event

        async def exchange():
            while True:
                refresh_event.clear()
                current_event = session.get("event", event)
                async with login_cls() as login:
                    png = await login.start()
                    if (
                        self._login_sessions.get(owner) is not session
                        or not self._credential_mode_enabled(session.get("group_id", ""))
                    ):
                        return
                    await self._send_login_chain(
                        current_event,
                        session,
                        [Comp.Image.fromBytes(png), Comp.Plain(qr_prompt)],
                        qr_image=True,
                    )
                    del png
                    finish_task = asyncio.create_task(login.finish(owner, scope=scope))
                    refresh_wait = asyncio.create_task(refresh_event.wait())
                    tasks = {finish_task, refresh_wait}
                    try:
                        done, _ = await asyncio.wait(
                            tasks, return_when=asyncio.FIRST_COMPLETED
                        )
                    finally:
                        for task in tasks:
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                        await self._recall_login_qr(session)
                    if refresh_wait in done and refresh_event.is_set():
                        continue
                    headers, metadata = finish_task.result()
                    scanned_owner = metadata.get("owner_qq") or owner
                    has_team = metadata.get("team_id") is not None
                    clean_meta = {
                        key: metadata[key]
                        for key in (
                            "verified",
                            "team_id",
                            "team_name",
                            "role",
                            "nickname",
                            "avatar",
                            "refresh_token",
                            "pending_identity",
                        )
                        if key in metadata
                    }
                    group_members_list = None
                    registered = next(
                        (
                            team
                            for team in self.store.teams()
                            if has_team
                            and team.get("server_team_id") is not None
                            and str(team.get("server_team_id"))
                            == str(metadata["team_id"])
                        ),
                        None,
                    )
                    if registered is not None:
                        group_members_list = await self._mapping_candidates(
                            registered
                        )
                    if (
                        self._login_sessions.get(owner) is not session
                        or not self._credential_mode_enabled(session.get("group_id", ""))
                        or session.get("group_id") and not self.store.is_bound(
                            session["platform_id"], session["group_id"]
                        )
                    ):
                        return
                    mapped_name = self._apply_scanned_team_check(
                        owner, metadata, group_members_list
                    )
                    self.credentials.save(
                        scanned_owner,
                        headers,
                        consent_at=session["consent_at"],
                        initiator_qq=owner,
                        # 仅群聊扫码记录登录来源群；私聊登录无来源群，两者均存 None。
                        origin_platform_id=(
                            (session.get("platform_id") or None)
                            if session.get("group_id")
                            else None
                        ),
                        origin_group_id=session.get("group_id") or None,
                        **clean_meta,
                    )
                    headers.clear()
                await self._refresh_after_login(
                    scanned_owner, session["platform_id"], initiator=owner
                )
                if is_wx:
                    if has_team:
                        reply_text = (
                            "微信凭证已加密保存，身份已核对。"
                            + (
                                f"已将游戏账号 {mapped_name} 对应到你。"
                                if mapped_name
                                else ""
                            )
                            + "后续过期时插件会自动尝试续期。"
                            + self._delete_guidance(session.get("umo", ""))
                        )
                    else:
                        reply_text = (
                            "微信凭证已加密保存（尚未加入活动小队，活动身份待确认；"
                            "超核专属奖励照常检测与领取，加入小队后将自动切换为小队或个人领取）。"
                            "后续过期时插件会自动尝试续期。"
                            + self._delete_guidance(session.get("umo", ""))
                        )
                else:
                    if has_team:
                        reply_text = (
                            "凭证已加密保存，身份已核对。"
                            + (
                                f"已将游戏账号 {mapped_name} 对应到你。"
                                if mapped_name
                                else ""
                            )
                            + "注意：同一 QQ 在其他设备或浏览器登录活动页后，此处保存的凭证会失效，需要重新扫码。"
                            + self._delete_guidance(session.get("umo", ""))
                            + "取消授权请到 QQ 授权管理。"
                        )
                    else:
                        reply_text = (
                            "凭证已加密保存（尚未加入活动小队；"
                            "超核专属奖励照常检测与领取，加入小队后将自动切换为小队或个人领取）。"
                            + "注意：同一 QQ 在其他设备或浏览器登录活动页后，此处保存的凭证会失效，需要重新扫码。"
                            + self._delete_guidance(session.get("umo", ""))
                            + "取消授权请到 QQ 授权管理。"
                        )
                await self._send_login_chain(
                    session.get("event", current_event),
                    session,
                    [Comp.Plain(reply_text)],
                )
                return

        try:
            remaining = max(
                0.1, session.get("expires", time.monotonic() + 600) - time.monotonic()
            )
            await asyncio.wait_for(exchange(), timeout=remaining)
        except CredentialError as exc:
            logger.info(
                "[超核签到] credential_stage=%s status=%s success=false",
                exc.stage,
                exc.status,
            )
            await self._login_reply(
                session.get("event", event),
                str(exc).replace("超核凭证 登录", self._cmd(session.get("umo", ""), "登录")),
                session=session,
            )
            if (
                exc.reason == "expired"
                and session.get("group_id")
                and session.get("expires", 0) > time.monotonic()
            ):
                session["task"] = None
                return
        except TeamError as exc:
            logger.info("[超核签到] credential_stage=identity status=team_conflict success=false")
            await self._login_reply(
                session.get("event", event), str(exc), session=session
            )
        except asyncio.TimeoutError:
            await self._login_reply(
                session.get("event", event),
                f"登录会话已超时，请重新发送「{self._cmd(session.get('umo', ''), '登录')}」；也可改用管理页面录入。",
                session=session,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.info("[超核签到] credential_stage=delivery success=false")
            await self._login_reply(
                session.get("event", event),
                f"登录流程未完成，请重新发送「{self._cmd(session.get('umo', ''), '登录')}」，或改用管理页面录入。",
                session=session,
            )
        finally:
            await self._recall_login_qr(session)
            if session.get("task") is not None:
                expiry = session.get("expiry")
                if expiry is not None:
                    expiry.cancel()
                if self._login_sessions.get(owner) is session:
                    self._login_sessions.pop(owner, None)
    async def _login_reply(
        self, event, message: str, *, session: dict[str, Any] | None = None
    ) -> None:
        try:
            if session is not None and session.get("group_id"):
                await self._send_login_chain(
                    event, session, [Comp.Plain(message)]
                )
            else:
                await event.send(event.plain_result(message))
        except Exception:
            logger.info("[超核签到] credential_stage=delivery success=false")

    @filter.custom_filter(BoundGroupFilter, False)
    @filter.command_group(COMMAND_GROUP)
    def supercore(self):
        """超核小队签到"""

    @filter.custom_filter(BoundGroupFilter, False)
    @filter.command_group("超核凭证")
    def credential_commands(self):
        """超核凭证指令"""

    @filter.custom_filter(BoundGroupFilter, False)
    @filter.command_group("超核小队")
    def team_commands(self):
        """超核小队指令"""

    @filter.custom_filter(BoundGroupFilter, False)
    @filter.command_group("超核通知")
    def notify_commands(self):
        """超核通知指令"""

    @filter.custom_filter(BoundGroupFilter, False)
    @filter.command_group("超核专属")
    def exclusive_commands(self):
        """超核专属指令"""

    @filter.custom_filter(BoundGroupFilter, False)
    @filter.command_group("超核功能")
    def feature_commands(self):
        """超核功能指令"""

    @_register_supercore_subcommand(credential_commands, "检测", priority=HANDLER_PRIORITY)
    async def cmd_check_credentials(self, event: AstrMessageEvent):
        _, _, group_id, _ = self._event_ids(event)
        if group_id and not self._bound_event(event):
            return
        if not permissions.is_astrbot_admin(event):
            if group_id:
                yield event.plain_result("需要 Bot 超级管理员")
            return
        self._log_command(event, "检测")
        event.stop_event()
        yield event.plain_result("正在强制检测所有凭证，请稍候…")
        try:
            result = await self._check_credentials(force=True)
            yield event.plain_result(result["message"])
        except ActivityError as error:
            yield event.plain_result(str(error))
        except CredentialError:
            yield event.plain_result("凭证存储不可用")

    @_register_supercore_subcommand(credential_commands, "登录", priority=HANDLER_PRIORITY)
    async def cmd_login(self, event: AstrMessageEvent, channel: str = ""):
        """在已绑定群聊或已绑定 Bot 的群成员私聊时开始扫码登录（支持 QQ / 微信）。"""
        umo, platform_id, group_id, owner = self._event_ids(event)
        settings = self.store.settings_snapshot()
        if group_id:
            if not self._bound_event(event):
                return
            self._log_command(event, "登录")
            event.stop_event()
            if not settings.get("group_login_enabled", True):
                yield event.plain_result(self._mode_disabled_reply(True, umo))
                return
        else:
            membership_started = time.monotonic()
            if not await self._login_allowed(event):
                return
            settings = self.store.settings_snapshot()
            self._log_command(event, "登录")
            membership_elapsed = time.monotonic() - membership_started
            logger.info(
                "[超核签到] stage=consent_membership success=true over_2s=%s over_10s=%s",
                str(membership_elapsed > 2).lower(),
                str(membership_elapsed > 10).lower(),
            )
            event.stop_event()
            if not settings.get("private_login_enabled", True):
                yield event.plain_result(self._mode_disabled_reply(False, umo))
                return
        raw_channel = (channel or "").strip()
        if not raw_channel:
            text_norm = " ".join((event.get_message_str() or "").strip().split())
            if "登录" in text_norm:
                raw_channel = text_norm.split("登录", 1)[1].strip()
        norm_channel = raw_channel.lower()
        if norm_channel in {"", "qq", "qc"}:
            login_channel = "qq"
        elif norm_channel in {"微信", "wx", "wechat"}:
            login_channel = "wx"
        else:
            usage = self._cmd(umo, "登录 [QQ|微信]")
            yield event.plain_result(
                f"登录方式只能是 QQ 或 微信（不填默认 QQ）。用法：{usage}"
            )
            return
        if self._panel_login.busy(owner):
            yield event.plain_result("管理页面已有进行中的重新登录，请先完成或取消。")
            return
        if owner in self._login_sessions:
            existing = self._login_sessions[owner]
            where = "原群聊" if existing.get("group_id") else "原私聊"
            yield event.plain_result(
                f"已有进行中的登录，请在{where}完成同意或扫码，或回复「放弃登录」取消。"
                + self._delete_guidance(umo)
            )
            return
        session = {
            "platform_id": platform_id,
            "group_id": group_id,
            "umo": umo,
            "initiator_qq": owner,
            "login_channel": login_channel,
            "started_wall": int(time.time()),
            "expires": time.monotonic() + 600,
            "task": None,
            "notice_ready": False,
            "message_ids": set(),
            "event": event,
        }
        self._login_sessions[owner] = session

        def expire_session():
            if self._login_sessions.get(owner) is session:
                self._login_sessions.pop(owner, None)
                task = session.get("task")
                if task and not task.done():
                    task.cancel()
                asyncio.create_task(
                    self._login_reply(
                        session.get("event", event),
                        f"登录会话已超时，请重新发送「{self._cmd(umo, '登录')}」；也可改用管理页面录入。",
                        session=session,
                    )
                )

        session["expiry"] = asyncio.get_running_loop().call_later(
            600, expire_session
        )
        theme = settings.get("card_theme", "light")
        template = cards.CONSENT_TEMPLATES.get(
            theme, cards.CONSENT_TEMPLATES["light"]
        )
        sections = []
        for title, text in CONSENT_SECTIONS:
            if title == "怎么删除和撤销":
                text = self._delete_guidance(umo) + text[text.index("撤销 QQ 授权："):]
            else:
                text = text.replace("超核专属 领取时间", self._cmd(umo, "领取时间"))
            sections.append((title, text))
        consent_text = "\n\n".join(f"{title}\n{text}" for title, text in sections)
        render_started = time.monotonic()
        card = await self._render_card((template, {"sections": sections}))
        render_elapsed = time.monotonic() - render_started
        logger.info(
            "[超核签到] stage=consent_render success=%s over_2s=%s over_10s=%s",
            str(bool(card)).lower(),
            str(render_elapsed > 2).lower(),
            str(render_elapsed > 10).lower(),
        )
        if self._login_sessions.get(owner) is not session:
            return
        if not self._credential_mode_enabled(group_id):
            await self._cancel_login(owner)
            return
        target_app = (
            "加入活动时使用的微信扫码"
            if login_channel == "wx"
            else "加入活动时使用的 QQ 扫码（不一定是群里这个账号）"
        )
        if group_id:
            instruction = (
                "愿意提交的话，请在 10 分钟内引用回复本条消息并发送「同意」，"
                f"再用{target_app}；回复「放弃登录」可取消。"
            )
        else:
            instruction = (
                "愿意提交的话，请在 10 分钟内回复「同意」，"
                f"再用{target_app}。"
            )
        # 停止传播后框架可能不再恢复生成器；发布回复前必须提交待确认状态。
        session["notice_ready"] = True
        if group_id:
            if card:
                image = (
                    Comp.Image.fromURL(card)
                    if card.startswith("http")
                    else Comp.Image.fromFileSystem(card)
                )
                await self._send_login_chain(
                    event, session, [image, Comp.Plain(instruction)]
                )
            else:
                await self._send_login_chain(
                    event,
                    session,
                    [Comp.Plain(consent_text + "\n\n" + instruction)],
                )
            return
        if card:
            image = (
                Comp.Image.fromURL(card)
                if card.startswith("http")
                else Comp.Image.fromFileSystem(card)
            )
            yield event.chain_result([image, Comp.Plain(instruction)])
        else:
            yield event.plain_result(consent_text + "\n\n" + instruction)

    async def _delete_credential(self, owner: str, *, expected_revision: str | None = None) -> bool:
        """管理页面按所选所有者删除一条凭证，不扩展到其他发起人记录。"""
        record = self.credentials.get(owner)
        if not record or expected_revision is not None and record["revision"] != expected_revision:
            return False
        platform_id = self._owner_platform(owner)
        mapping = self._credential_mappings(platform_id).get(owner, set())
        initiator = str(record.get("initiator_qq") or "")
        if initiator and initiator != owner and self._login_sessions.get(initiator):
            rows = self._credential_candidates(platform_id, initiator)
            if len(rows) != 1 or rows[0]["owner_qq"] != owner or rows[0]["mapping_ambiguous"]:
                raise CredentialError("identity")
        logins = {
            member: self._login_sessions.get(member)
            for member in {owner, initiator} - {""}
        }
        for member, expected in logins.items():
            if self._login_sessions.get(member) is not expected:
                return False
            if expected is not None:
                await self._cancel_login(member)
        if any(self._login_sessions.get(member) is not None for member in logins):
            return False
        if self._credential_mappings(platform_id).get(owner, set()) != mapping:
            return False
        deleted = self.credentials.delete_exact(owner, expected_revision=record["revision"])
        if deleted:
            for team in self.store.teams():
                self.store.clear_owner_observations(team["team_id"], owner)
        return deleted

    @_register_supercore_subcommand(credential_commands, "删除", priority=HANDLER_PRIORITY)
    async def cmd_delete_credential(self, event: AstrMessageEvent):
        umo, platform_id, group_id, sender = self._event_ids(event)
        if platform_id not in self._platforms() or not sender:
            return
        if group_id and not self._bound_event(event):
            return
        self._log_command(event, "删除")
        event.stop_event()
        key = (platform_id, group_id, sender)
        previous_code = (self._delete_sessions.get(key) or {}).get("code")
        self._cancel_delete(key)
        if not self._credential_mode_enabled(group_id):
            yield event.plain_result(
                self._mode_disabled_reply(bool(group_id), umo, action="删除")
            )
            return
        targets = self._at_targets(event)
        if len(targets) > 1 or targets and not group_id:
            yield event.plain_result("请只指定一个群成员，或不指定以删除本人凭证。")
            return
        member = targets[0] if targets else sender
        admin_target = member != sender
        if admin_target and not permissions.is_astrbot_admin(event):
            yield event.plain_result("只有 Bot 管理员可以指定其他成员删除凭证。")
            return
        rows = self._credential_candidates(platform_id, member)
        if len(rows) > 1:
            yield event.plain_result("对应多个凭证，请联系 Bot 管理员在管理页面逐个处理。")
            return
        if rows and rows[0]["mapping_ambiguous"]:
            yield event.plain_result("凭证对应关系不明确，请联系 Bot 管理员在管理页面处理。")
            return
        row = rows[0] if rows else None
        if row is None and member not in self._login_sessions:
            yield event.plain_result("没有找到对应凭证或进行中的登录。")
            return
        record = self.credentials.get(row["owner_qq"]) if row else None
        if row and not record:
            yield event.plain_result("凭证已变化，请重新发起删除。")
            return
        login_members = {member}
        if record:
            initiator = str(record.get("initiator_qq") or member)
            if initiator != member and self._login_sessions.get(initiator):
                initiator_rows = self._credential_candidates(platform_id, initiator)
                if (
                    len(initiator_rows) != 1
                    or initiator_rows[0]["owner_qq"] != row["owner_qq"]
                    or initiator_rows[0]["mapping_ambiguous"]
                ):
                    yield event.plain_result("关联登录的目标不明确，请先结束该登录后重试。")
                    return
            login_members.add(initiator)
        code = secrets.token_hex(4)
        while code == previous_code:
            code = secrets.token_hex(4)
        session = {
            "member": member,
            "owner": row["owner_qq"] if row else None,
            "revision": record.get("revision") if record else None,
            "mapping": tuple(sorted(self._credential_mappings(platform_id).get(row["owner_qq"], set()))) if row else (),
            "admin_target": admin_target,
            "logins": {owner: self._login_sessions.get(owner) for owner in login_members},
            "code": code,
            "expires": time.monotonic() + 300,
        }
        self._delete_sessions[key] = session

        def expire() -> None:
            if self._delete_sessions.get(key) is session:
                self._cancel_delete(key)

        session["expiry"] = asyncio.get_running_loop().call_later(300, expire)
        target = f"管理员代删成员 {member} 的" if admin_target else "本人关联的"
        account = ("微信" if row and row.get("account_type") == "wx" else "QQ") if row else ""
        nickname = "".join(
            char for char in str(row.get("nickname") or "")
            if not unicodedata.category(char).startswith("C")
        )[:32].strip() if row and not row.get("pending_identity") else ""
        name_note = f"（{nickname}）" if nickname else ""
        description = f"{account}活动凭证{name_note}" if row else "进行中登录（暂无已保存凭证）"
        yield event.plain_result(
            f"即将处理{target}{description}。确认后将删除 Bot 保存的副本、停止相关自动领取，"
            "并取消对应的进行中登录；不会撤销 QQ／微信应用授权，请在对应应用授权管理中解除。"
            f"请在 5 分钟内发送「确认删除 {session['code']}」，或发送「取消删除」。"
        )

    @_register_supercore_subcommand(feature_commands, "开启", priority=HANDLER_PRIORITY)
    async def cmd_enable(self, event: AstrMessageEvent):
        umo, platform_id, group_id, _ = self._event_ids(event)
        if not group_id:
            return
        bound = self.store.is_bound(platform_id, group_id)
        if not permissions.is_astrbot_admin(event):
            if bound:
                self._log_command(event, "开启")
                yield event.plain_result("需要 Bot 管理员")
            return
        self._log_command(event, "开启")
        if bound:
            yield event.plain_result("本群已开启")
            return
        try:
            self._bind_group(platform_id, group_id)
        except SettingsError as exc:
            if str(exc) == "名额已满":
                yield event.plain_result("名额已满")
            else:
                logger.info("[超核签到] enable_bind_failed error=%s", exc)
            return
        yield event.plain_result(
            f"已开启本群超核功能。{self._login_prompt(umo)}再发送「{self._cmd(umo, '建队')}」登记小队。"
        )

    @_register_supercore_subcommand(feature_commands, "关闭", priority=HANDLER_PRIORITY)
    async def cmd_disable(self, event: AstrMessageEvent):
        _, platform_id, group_id, _ = self._event_ids(event)
        if not self._bound_event(event):
            return
        self._log_command(event, "关闭")
        if not permissions.is_astrbot_admin(event):
            yield event.plain_result("需要 Bot 管理员")
            return
        self._unbind_group(platform_id, group_id)
        for key in list(self._delete_sessions):
            if key[:2] == (platform_id, group_id):
                self._cancel_delete(key)
        for owner, session in list(self._login_sessions.items()):
            if (
                session.get("platform_id") == platform_id
                and session.get("group_id") == group_id
                and self._login_sessions.get(owner) is session
            ):
                await self._cancel_login(owner)
        yield event.plain_result("已关闭本群超核功能，小队记录和凭证已保留")

    @_register_supercore_subcommand(supercore, "设置链接", priority=HANDLER_PRIORITY)
    async def cmd_set_activity_url(self, event: AstrMessageEvent, url: str = ""):
        """设置本期超核活动页地址；月末清空后由 Bot 管理员重新设置。"""
        umo, _, group_id, _ = self._event_ids(event)
        if not permissions.is_astrbot_admin(event):
            if group_id and self._bound_event(event):
                self._log_command(event, "设置链接")
                yield event.plain_result("需要 Bot 管理员")
            return
        # 群聊需要已绑定，私聊直接可用：本命令就是用来从「无链接」恢复的。
        if group_id and not self._bound_event(event):
            return
        self._log_command(event, "设置链接")
        text = (url or "").strip()
        if not text:
            yield event.plain_result(
                f"用法：{self._cmd(umo, '设置链接 <活动链接>')}"
            )
            return
        try:
            normalized = self.store.normalize_activity_url(text)
        except SettingsError as exc:
            yield event.plain_result(str(exc))
            return
        # 换期后接口编号会变，这里顺带解析并写入，避免下个月还要改代码。
        parsed, parse_error = await self._parse_and_apply_activity_url(normalized)
        await self._scheduler.restart()
        if parse_error:
            yield event.plain_result(
                "活动页解析失败，请检查链接或稍后重试。"
            )
            return
        yield event.plain_result(
            f"已设置本期活动链接并解析接口编号：\n{normalized}\n"
            f"actId {parsed['act_id']}   活动时间 {parsed['activity_start']} ~ "
            f"{parsed['activity_end']}\n"
            f"{len(parsed['flows'])} 项流程编号已更新"
            f"（累充档位 {'已核对' if parsed['tier_amounts'] else '未核对'}）。\n"
            f"提醒、自动签到与奖励领取已恢复；月末失效后需重新设置。"
        )

    def _activity_scope(self) -> dict[str, Any]:
        """取本期请求作用域；未设置活动地址时抛 ActivityNotConfigured。

        所有需要活动编号的入口都先过这一关，避免拿空编号去请求。
        """
        return activity_scope(self._activity_settings(), now=timeutil.now())

    async def _parse_and_apply_activity_url(
        self, url: str
    ) -> tuple[dict[str, Any], str]:
        """解析活动页并把 actId、时间与流程编号一次性写入设置。

        返回 (解析结果, 错误说明)。先解析成功再落盘：解析失败时连活动地址
        也不写，避免出现「新地址 + 上一期编号」的半套状态。
        """
        try:
            normalized = self.store.normalize_activity_url(url)
        except SettingsError as exc:
            return {}, str(exc)
        try:
            parsed = await parse_activity_page(normalized)
        except Exception as exc:
            logger.warning(
                "[超核签到] 活动页解析失败：%s: %s", type(exc).__name__, exc
            )
            return {}, "活动页解析失败，请检查链接或稍后重试"
        start = timeutil.parse_datetime(parsed.get("activity_start") or "")
        end = timeutil.parse_datetime(parsed.get("activity_end") or "")
        if start is None or end is None:
            return {}, "活动起止时间未完整解析，请提供包含有效期的官方活动链接"
        if not timeutil.is_active(timeutil.now(), "", parsed["activity_end"]):
            return {}, "活动链接已经过期，请设置当前有效的活动链接"
        flows = {key: int(parsed["flows"][key]) for key in FLOW_KEYS if parsed["flows"].get(key)}
        payload: dict[str, Any] = {
            "activity_url": normalized,
            "act_id": parsed["act_id"],
            "activity_flow_map": flows,
            "flow_team_info": flows.get("team_info", 0),
            "flow_team_points": flows.get("team_points", 0),
            "flow_quota": flows.get("quota", 0),
            "activity_start": parsed["activity_start"],
            "activity_end": parsed["activity_end"],
        }
        try:
            self.store.update_settings(payload)
        except SettingsError as exc:
            logger.warning(f"[超核签到] 解析结果写入设置失败：{exc}")
            return {}, str(exc)
        await self._run_team_discovery()
        parsed["activity_url"] = normalized
        logger.info(
            "[超核签到] 活动页已解析：actId=%s 流程=%s 项 时间=%s ~ %s 路由=%s%s",
            parsed["act_id"], len(flows), parsed["activity_start"],
            parsed["activity_end"], parsed["route"],
            "" if parsed["route_verified"] else "（未验证）",
        )
        skipped = parsed.get("skipped_flows") or []
        if skipped:
            # 附加流程缺失不影响签到，但要留痕，便于判断是页面改版还是配置变动。
            logger.warning(
                "[超核签到] 附加流程未解析到，已跳过：%s", "、".join(skipped)
            )
        return parsed, ""

    @_register_supercore_subcommand(
        team_commands, "删除小队", priority=HANDLER_PRIORITY
    )
    async def cmd_delete_team(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "删除小队")
        if not await permissions.can_manage_group(event):
            yield event.plain_result("需要群主、群管理员或 Bot 管理员才能删除小队")
            return
        targets = self._at_targets(event)
        if not targets:
            yield event.plain_result("请 @ 该小队的一名队员")
            return
        team = self._team_for(umo, targets[0])
        if team is None:
            yield event.plain_result("被 @ 的队员不在任何小队中")
            return
        self.store.delete_team(team["team_id"])
        logger.info(
            f"[超核签到] 管理员 {sender} 删除小队 {team['team_id']} 群={group_id}"
        )
        yield event.plain_result(f"已删除小队登记：{team.get('name') or team['team_id']}，不影响游戏内队伍。")

    @_register_supercore_subcommand(team_commands, "解绑", priority=HANDLER_PRIORITY)
    async def cmd_unbind_member(self, event: AstrMessageEvent):
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not group_id or not self._bound_event(event):
            return
        self._log_command(event, "解绑")
        if not await permissions.can_manage_group(event):
            yield event.plain_result("需要群主、群管理员或 Bot 管理员才能解绑成员")
            return
        targets = self._at_targets(event)
        if len(targets) > 1:
            yield event.plain_result(f"一次只能解绑一名队员。用法：{self._cmd(umo, '解绑 [@队员]')}")
            return
        target = targets[0] if targets else sender
        matches = [
            (team, member_id)
            for team in self.store.teams(umo)
            if team["platform_id"] == platform_id and team["group_id"] == group_id
            for member_id, member in team.get("activity_members", {}).items()
            if member.get("reminder_qq") == target
        ]
        if len(matches) != 1:
            yield event.plain_result("目标在本群没有活动成员对应关系，或对应不唯一，请在管理页面核对。")
            return
        team, member_id = matches[0]
        try:
            self.store.unmap_member(team["team_id"], member_id, expected_qq=target)
        except TeamError as exc:
            yield event.plain_result(str(exc))
            return
        yield event.plain_result(
            "已解除成员对应关系及提醒关联；活动队员、积分、奖励历史和凭证均保留。"
            "同 QQ 的成员在后续同步时仍可能自动重新绑定。"
            f"可由本队队员发送「{self._cmd(umo, '对应 <序号> @某人')}」重新对应。"
        )

    # ---------------------------------------------------------------- 指令：小队

    @_register_supercore_subcommand(
        team_commands, "建队", priority=HANDLER_PRIORITY
    )
    async def cmd_create_team(self, event: AstrMessageEvent):
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "建队")
        if not (self.store.settings_snapshot().get("activity_url") or "").strip():
            yield event.plain_result("请联系管理员设置本期活动链接后再登记小队。")
            return
        if not self._activity_active(timeutil.now(), self._activity_settings()):
            return
        credential = self.credentials.usable_for_initiator(sender)
        if not credential:
            yield event.plain_result(self._login_prompt(umo))
            return
        members = await group_members(self.context, platform_id, group_id)
        if members is None:
            yield event.plain_result("群成员读取失败，未建队，请稍后重试。")
            return
        try:
            team = await self.activity.create_team(
                umo=umo,
                platform_id=platform_id,
                group_id=group_id,
                registrant=sender,
                group_members=members,
            )
        except (TeamError, ActivityError) as exc:
            yield event.plain_result(self._activity_error_reply(exc, umo))
            return
        points = self.store.points(team)
        score = f"{points} 分" if points is not None else "待同步"
        yield event.plain_result(
            f"已登记活动小队，小队积分 {score}。"
            f"已自动加入 {len(team['members'])} 名对应队员。"
            f"未对应的活动队员可先查看 {self._cmd(umo, '状态')}，"
            f"再发送 {self._cmd(umo, '对应 <序号> @某人')}。"
        )

    @_register_supercore_subcommand(
        team_commands, "同步", priority=HANDLER_PRIORITY
    )
    async def cmd_sync(self, event: AstrMessageEvent, points: int = -1):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "同步")
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        if points != -1:
            if team.get("server_team_id") is not None:
                yield event.plain_result(
                    f"服务器小队不接受手动积分，请发送「{self._cmd(umo, '同步')}」从活动服务器刷新。"
                )
                return
            if points < 0:
                yield event.plain_result("积分不能为负数")
                return
            self.store.calibrate(team["team_id"], points)
            yield event.plain_result(f"已把手动小队积分同步为 {points} 分，此后每次签到 +1")
            return
        members = await group_members(
            self.context, team["platform_id"], team["group_id"]
        )
        team, error = await self._refresh_team(team, members, owner_qq=sender)
        if error:
            yield event.plain_result(error)
            return
        if team.get("points_updated") is False:
            state = formation.label(team) if not formation.ready(team) else "积分暂不可读"
            last = self.store.points(team)
            previous = f"；保留上次积分 {last} 分" if last is not None else ""
            yield event.plain_result(f"已更新小队名单，{state}{previous}。")
            return
        team = await self._refresh_gifts(team)
        yield event.plain_result(
            f"已从活动服务器刷新，小队积分 {self.store.points(team)} 分。"
        )
    @_register_supercore_subcommand(
        team_commands, "目标", priority=HANDLER_PRIORITY
    )
    async def cmd_goal(self, event: AstrMessageEvent, goal: int = -1):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "目标")
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        if goal not in rewards.TIER_VALUES:
            yield event.plain_result("目标积分只能是 10、50、100、200 或 300")
            return
        updated = self.store.set_goal(team["team_id"], int(goal))
        points = self.store.points(updated)
        if points is None:
            yield event.plain_result(f"已将小队奖励目标设为 {goal} 分（积分待同步）。")
            return
        if points >= goal:
            yield event.plain_result(
                f"已将小队奖励目标设为 {goal} 分（当前 {points} 分，已达标，本月暂停签到提醒）。"
            )
        else:
            yield event.plain_result(
                f"已将小队奖励目标设为 {goal} 分（当前 {points} 分，还差 {goal - points} 分）。"
            )

    @_register_supercore_subcommand(
        team_commands, "对应", priority=HANDLER_PRIORITY
    )
    async def cmd_map_member(self, event: AstrMessageEvent, number: int = 0):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "对应")
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        targets = self._at_targets(event)
        rows = reminder.member_rows(team, {})
        if (
            len(targets) != 1
            or number < 1
            or number > len(rows)
            or not team.get("activity_members")
        ):
            yield event.plain_result(
                f"先查看「{self._cmd(umo, '状态')}」中的序号，再发送「{self._cmd(umo, '对应 <序号> @某人')}」。"
            )
            return
        members = await self._mapping_candidates(team)
        if members is None:
            yield event.plain_result("群成员读取失败，未修改对应关系。")
            return
        try:
            self.store.map_member(
                team["team_id"], rows[number - 1]["member_id"], targets[0], members
            )
        except TeamError as exc:
            yield event.plain_result(str(exc))
            return
        yield event.plain_result("已对应并加入提醒队列；凭证所有者没有改变。")

    @_register_supercore_subcommand(
        team_commands, "加入", priority=HANDLER_PRIORITY
    )
    async def cmd_join(self, event: AstrMessageEvent, text: str = ""):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "加入")
        teams = self.store.teams(umo)
        if not teams:
            yield event.plain_result(f"本群还没有小队，先发送 {self._cmd(umo, '建队')}")
            return
        targets = self._at_targets(event)
        if targets:
            mine = self._team_for(umo, sender)
            if mine is None:
                yield event.plain_result("仅超核小队成员可以代其他队员加入")
                return
            added, skipped = [], []
            for qq in targets:
                other = self.store.team_of_member(umo, qq)
                if other and other["team_id"] != mine["team_id"]:
                    skipped.append(qq)
                    continue
                try:
                    self.store.join_team(mine["team_id"], qq)
                    added.append(qq)
                except TeamError as exc:
                    yield event.plain_result(str(exc))
                    return
            names = self._at_names(event)
            lines = []
            if added:
                lines.append("已加入：" + "、".join(names.get(qq, qq) for qq in added))
            if skipped:
                lines.append("已在其他小队，跳过：" + "、".join(names.get(qq, qq) for qq in skipped))
            yield event.plain_result("\n".join(lines) or "没有可加入的队员")
            return
        candidates = [
            team
            for team in teams
            if team.get("server_team_id") is None
            or any(
                mate.get("reminder_qq") == sender
                for mate in team.get("activity_members", {}).values()
            )
        ]
        if len(candidates) != 1:
            yield event.plain_result(f"没有唯一对应的小队，请先由队员发送「{self._cmd(umo, '对应 <序号> @某人')}」。")
            return
        try:
            self.store.join_team(candidates[0]["team_id"], sender)
        except TeamError as exc:
            yield event.plain_result(str(exc))
            return
        yield event.plain_result(f"已加入 {candidates[0].get('name') or '小队'}")


    @_register_supercore_subcommand(
        notify_commands, "退出队列", priority=HANDLER_PRIORITY
    )
    async def cmd_leave(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "退出队列")
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        try:
            self.store.leave_team(team["team_id"], sender)
        except TeamError as exc:
            yield event.plain_result(str(exc))
            return
        yield event.plain_result("已退出提醒队列，不再被 @ 提醒")

    @_register_supercore_subcommand(
        team_commands, "解散", priority=HANDLER_PRIORITY
    )
    async def cmd_dissolve(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "解散")
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        self.store.delete_team(team["team_id"])
        yield event.plain_result("已删除本群的小队登记，不影响游戏内队伍。")
    # ---------------------------------------------------------------- 指令：签到

    def _has_usable_member_credential(self, team: dict[str, Any], qq: str) -> bool:
        server_team_id = team.get("server_team_id")
        if server_team_id is None:
            return False
        mate = next(
            (
                item
                for item in (team.get("activity_members") or {}).values()
                if item.get("reminder_qq") == qq or item.get("uid") == qq
            ),
            None,
        )
        if not mate or not mate.get("uid"):
            return False
        record = self.credentials.usable(mate["uid"])
        return bool(record and str(record.get("team_id")) == str(server_team_id))

    async def _confirm_checkin(self, team, sender):
        if not formation.ready(team):
            return formation.label(team)
        if team.get("server_team_id") is None:
            self.store.mark_done(team["team_id"], sender, "manual")
            return "已记录：今天已签到"
        if not self._has_usable_member_credential(team, sender):
            self.store.mark_done(team["team_id"], sender, "self")
            return "已记录：今天已签到（本人确认），今天的提醒不再 @ 你。"
        members = await group_members(
            self.context, team["platform_id"], team["group_id"]
        )
        team, _ = await self._refresh_team(team, members)
        team = await self._refresh_gifts(team)
        today = timeutil.today()
        day = self.store.day_record(team["team_id"], today)
        baseline, _ = self.store.baseline_for_day(team["team_id"], today)
        rows = reminder.member_rows(
            team,
            day["done"],
            today=today,
            credential_owners=self._credential_owners(team),
            usable_credential_owners=self._usable_credential_owners(team),
            baseline=baseline,
            points_dropped=set(day.get("points_dropped") or []),
        )
        row = next((row for row in rows if row.get("qq") == sender), {})
        return {
            "done": "活动服务器已确认：今天已签到。",
            "pending": "活动服务器显示今天尚未签到，请先在活动页完成签到。",
            "unknown": "今天的活动签到状态未知，请本人登录后重试刷新。",
        }[row.get("checkin_status", "unknown")]
    @_register_supercore_subcommand(
        supercore, "已签", priority=HANDLER_PRIORITY
    )
    async def cmd_mark(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "已签")
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        yield event.plain_result(await self._confirm_checkin(team, sender))

    async def _claim_member(
        self, team: dict[str, Any], target_qq: str
    ) -> tuple[str, str]:
        try:
            results = await self.activity.claim_daily(
                team["team_id"], target_qq=target_qq
            )
        except (ActivityError, TeamError):
            return "failed", CLAIM_MESSAGES["failed"]
        if not results:
            return "no_credential", CLAIM_MESSAGES["no_credential"]
        status = str(results[0].get("status") or "failed")
        if status not in CLAIM_MESSAGES:
            status = "failed"
        owner = str(results[0].get("owner_qq") or "")
        today = timeutil.today()
        if status == "claimed":
            members = await group_members(
                self.context, team["platform_id"], team["group_id"]
            )
            team, _ = await self._refresh_team(team, members)
            await self._refresh_gifts(team, reuse_today_claim=True)
        message = (
            CHANNEL_APPID_REJECTED_CLAIM_MESSAGES.get(status)
            if self._channel_appid_rejection_active(owner, today)
            else None
        ) or CLAIM_MESSAGES[status]
        return status, message

    def _registered_team_for(self, umo: str, qq: str) -> dict[str, Any] | None:
        """查找发送者在本群所属的已登记服务器小队（含退出提醒队列但仍对应的成员）。"""
        for team in self.store.teams(umo):
            if team.get("server_team_id") is None:
                continue
            if qq in team.get("members", []):
                return team
            for mate in (team.get("activity_members") or {}).values():
                if mate.get("reminder_qq") == qq or mate.get("uid") == qq:
                    return team
        return None

    @_register_supercore_subcommand(supercore, "签到", priority=HANDLER_PRIORITY)
    async def cmd_claim(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "签到")
        # 发送者在本群已登记的小队里，按小队执行；否则有凭证就按个人执行；都没有时提示登录。
        team = self._registered_team_for(umo, sender)
        if team is not None:
            status, message = await self._claim_member(team, sender)
            if status == "no_credential":
                yield event.plain_result(self._login_prompt(umo))
                return
            if status in {"claimed", "already"}:
                yield event.plain_result(message)
                return
            activity_url = (
                self.store.settings_snapshot().get("activity_url")
                or "https://act.supercore.qq.com/supercore/act/ab0922188bc984de4a956f78c6bcd7ce4/index.html"
            )
            yield event.plain_result(f"{message}\n{activity_url}")
            return
        yield event.plain_result(await self._claim_personal_member(umo, sender))

    async def _claim_personal_member(self, umo: str, sender: str) -> str:
        """按个人路径手动执行今日签到，不依赖已登记小队。"""
        record = self.credentials.usable(sender)
        if record is None:
            record = self.credentials.usable_for_initiator(sender)
        if record is None:
            return self._login_prompt(umo)
        if record.get("team_id") is None:
            record = await self.activity.check_no_team_credential(
                str(record["owner_qq"])
            )
        if record is None:
            return self._login_prompt(umo)
        if record.get("team_id") is None:
            return "凭证已保存，尚未加入活动小队；每日签到需要加入活动小队后才能领取。"
        actual_owner = str(record["owner_qq"])
        now_dt = timeutil.now()
        today = timeutil.today(now_dt)
        manual_slot = f"manual:{now_dt.strftime('%H:%M')}"
        try:
            result = await self.activity.claim_one_owner(sender)
        except ActivityError:
            self.store.finish_owner_claim(
                actual_owner, manual_slot, "failed", day=today
            )
            return CLAIM_MESSAGES["failed"]
        status = str(result.get("status") or "failed")
        if status not in CLAIM_MESSAGES:
            status = "failed"
        self.store.finish_owner_claim(
            actual_owner, manual_slot, status, day=today,
            tasks=result.get("tasks"), rewards=result.get("rewards"),
        )
        message = (
            CHANNEL_APPID_REJECTED_CLAIM_MESSAGES.get(status)
            if self._channel_appid_rejection_active(actual_owner, today)
            else None
        ) or CLAIM_MESSAGES[status]
        if status in {"claimed", "already"}:
            return message
        activity_url = (
            self.store.settings_snapshot().get("activity_url")
            or "https://act.supercore.qq.com/supercore/act/ab0922188bc984de4a956f78c6bcd7ce4/index.html"
        )
        return f"{message}\n{activity_url}"

    @_register_supercore_subcommand(
        notify_commands, "失败提醒", priority=HANDLER_PRIORITY
    )
    async def cmd_failure_notify(self, event: AstrMessageEvent, action: str = ""):
        """查看或切换本人的个人自动领取失败提醒开关（跨月保留）。"""
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "失败提醒")
        choice = (action or "").strip()
        cmd_open = self._cmd(umo, "失败提醒 开")
        cmd_usage = self._cmd(umo, "失败提醒 [开|关|查看]")
        details = (
            "个人领取遇到结果未确认、无角色或领取失败时（未登录游戏不提醒），"
            "同一天同一种最多 @ 你一次。超核奖励失败、代领回执和凭证失效分别控制。"
        )
        if choice in {"", "查看"}:
            enabled = self.store.failure_notify_enabled(platform_id, sender)
            state = "已开启" if enabled else "已关闭"
            yield event.plain_result(
                f"个人自动领取失败提醒：{state}。{details}"
                + ("" if enabled else f"发送「{cmd_open}」可开启。")
            )
            return
        if choice == "开":
            self.store.set_failure_notify(platform_id, sender, True)
            yield event.plain_result("已开启个人自动领取失败提醒。" + details)
            return
        if choice == "关":
            self.store.set_failure_notify(platform_id, sender, False)
            yield event.plain_result(
                "已关闭个人自动领取失败提醒。超核奖励失败、代领回执和凭证失效不受影响。"
            )
            return
        yield event.plain_result(f"用法：{cmd_usage}")

    def _personal_notify_command(self, event: AstrMessageEvent, action: str, kind: str, label: str) -> str | None:
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not group_id or not self._bound_event(event):
            return None
        self._log_command(event, label)
        choice = (action or "").strip()
        if choice in {"", "查看"}:
            enabled = self.store.user_settings(platform_id, sender)["notify_kinds"][kind]
            return f"{label}：{'已开启' if enabled else '已关闭'}。"
        if choice in {"开", "关"}:
            enabled = choice == "开"
            self.store.update_user_settings(platform_id, sender, notify_kinds={kind: enabled})
            return f"已{'开启' if enabled else '关闭'}{label}。"
        return f"用法：{self._cmd(umo, label + ' [开|关|查看]')}"

    @_register_supercore_subcommand(notify_commands, "领奖提醒", priority=HANDLER_PRIORITY)
    async def cmd_reward_notify(self, event: AstrMessageEvent, action: str = ""):
        result = self._personal_notify_command(event, action, "rewards", "领奖提醒")
        if result is not None:
            yield event.plain_result(result)

    @_register_supercore_subcommand(notify_commands, "代领回执", priority=HANDLER_PRIORITY)
    async def cmd_auto_claimed_notify(self, event: AstrMessageEvent, action: str = ""):
        result = self._personal_notify_command(event, action, "auto_claimed", "代领回执")
        if result is not None:
            yield event.plain_result(result)

    @_register_supercore_subcommand(notify_commands, "签到成功", priority=HANDLER_PRIORITY)
    async def cmd_checkin_success_notify(self, event: AstrMessageEvent, action: str = ""):
        result = self._personal_notify_command(event, action, "checkin_success", "签到成功")
        if result is not None:
            yield event.plain_result(result)

    @_register_supercore_subcommand(notify_commands, "超核失败提醒", priority=HANDLER_PRIORITY)
    async def cmd_supercore_failure_notify(self, event: AstrMessageEvent, action: str = ""):
        result = self._personal_notify_command(event, action, "supercore_failure", "超核失败提醒")
        if result is not None:
            yield event.plain_result(result)

    @_register_supercore_subcommand(
        supercore, "消费签到", priority=HANDLER_PRIORITY
    )
    async def cmd_paid_checkin(self, event: AstrMessageEvent, action: str = ""):
        """查看或切换本人的自动领取消费签到开关（默认关闭，跨月保留）。"""
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "消费签到")
        choice = (action or "").strip()
        cmd_open = self._cmd(umo, "消费签到 开")
        cmd_usage = self._cmd(umo, "消费签到 [开|关|查看]")
        owner = self._resolve_credential_owner_for_sender(platform_id, sender)
        details = (
            "开启后只在晚间兜底时刻（兜底关闭时为当天最后一个领取时刻）请求一次消费签到积分；"
            "关闭时不自动请求，管理页面手动代领不受影响。"
        )
        if choice in {"", "查看"}:
            enabled = self._member_paid_checkin_enabled(
                platform_id, owner or sender, sender
            )
            state = "已开启" if enabled else "已关闭"
            yield event.plain_result(
                f"自动领取消费签到：{state}。{details}"
                + ("" if enabled else f"发送「{cmd_open}」可开启。")
            )
            return
        if choice == "开":
            if owner:
                self.store.set_paid_checkin(platform_id, owner, True)
            else:
                self.store.update_user_settings(
                    platform_id, sender, paid_checkin=True, paid_checkin_account=True
                )
            yield event.plain_result("已开启自动领取消费签到。" + details)
            return
        if choice == "关":
            if owner:
                self.store.set_paid_checkin(platform_id, owner, False)
            else:
                self.store.update_user_settings(
                    platform_id, sender, paid_checkin=False, paid_checkin_account=False
                )
            yield event.plain_result(
                "已关闭自动领取消费签到：自动领取与兜底不再请求消费签到。"
            )
            return
        yield event.plain_result(f"用法：{cmd_usage}")
    def _format_user_reminder_settings(self, platform_id: str, qq: str) -> str:
        prefs = self.store.user_settings(platform_id, qq)
        windows = prefs.get("reminder_windows") or []
        win_text = "、".join(windows) if windows else "全天可 @"
        dnd_text = (
            "已开启（工作日 08:00–18:00 不 @）"
            if prefs.get("workday_dnd")
            else "已关闭"
        )
        return (
            f"个人提醒时段：{win_text}\n"
            f"工作时间免打扰：{dnd_text}\n"
            "（凭证失效提示不受时段限制）"
        )

    @_register_supercore_subcommand(
        notify_commands, "提醒时段", priority=HANDLER_PRIORITY
    )
    async def cmd_reminder_windows(
        self, event: AstrMessageEvent, raw_windows: str = ""
    ):
        """查看、设置或清除本人的可提醒时段（跨月保留）。"""
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "提醒时段")
        text = " ".join((event.get_message_str() or "").strip().split())
        after_sub = ""
        marker = "提醒时段"
        if marker in text:
            after_sub = text.split(marker, 1)[1].strip()
        arg = after_sub or (raw_windows or "").strip()
        if arg in {"", "查看"}:
            yield event.plain_result(
                self._format_user_reminder_settings(platform_id, sender)
            )
            return
        if arg in {"清除", "清空"}:
            self.store.set_reminder_windows(platform_id, sender, [])
            yield event.plain_result(
                "已清除个人提醒时段，恢复为全天可 @。\n"
                + self._format_user_reminder_settings(platform_id, sender)
            )
            return
        try:
            updated = self.store.set_reminder_windows(platform_id, sender, arg)
        except SettingsError as exc:
            yield event.plain_result(
                f"{exc}\n用法：{self._cmd(umo, '提醒时段 18:00-24:00')}（多个时段用英文逗号分隔，发送「{self._cmd(umo, '提醒时段 清除')}」恢复全天可 @）"
            )
            return
        win_text = "、".join(updated.get("reminder_windows") or [])
        yield event.plain_result(
            f"已设置个人提醒时段：{win_text}（含开始、不含结束；时段外不 @ 你，不影响卡片发送设置）。"
        )

    @_register_supercore_subcommand(
        notify_commands, "工作免打扰", priority=HANDLER_PRIORITY
    )
    async def cmd_workday_dnd(self, event: AstrMessageEvent, action: str = ""):
        """查看或切换本人的工作时间免打扰开关（工作日 08:00–18:00 不 @，跨月保留）。"""
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "工作免打扰")
        choice = (action or "").strip()
        if choice in {"", "查看"}:
            yield event.plain_result(
                self._format_user_reminder_settings(platform_id, sender)
            )
            return
        if choice == "开":
            self.store.set_workday_dnd(platform_id, sender, True)
            yield event.plain_result(
                "已开启工作时间免打扰：法定工作日（含调休上班日）08:00–18:00 不 @ 你；休息日照常提醒。"
            )
            return
        if choice == "关":
            self.store.set_workday_dnd(platform_id, sender, False)
            yield event.plain_result("已关闭工作时间免打扰。")
            return
        yield event.plain_result(
            f"用法：{self._cmd(umo, '工作免打扰 开')} 或 {self._cmd(umo, '工作免打扰 关')}"
        )

    # ------------------------------------------------- 指令：个人通知群（#25）

    def _notify_team_for_sender(
        self, event: AstrMessageEvent
    ) -> tuple[dict[str, Any] | None, str | None, str]:
        """找出「发送者本人」所属的活动小队，返回 (小队, 活动队员 ID, 失败原因)。

        先按已有对应（`reminder_qq`）找，再按发送者本人凭证的所有者匹配（同 #9
        的小号映射）。找不到时说明原因，命令层据此提示登录或请管理员对应。

        通过凭证所有者匹配时，还要求该队员确实对应到**发送者本人**：否则订阅
        会写进 `users.json` 却永远不会被 @（提醒按 `reminder_qq` 投递），
        属于谎报成功，因此改为返回 `unmapped`。
        """
        _, platform_id, _, sender = self._event_ids(event)
        if platform_id not in self._platforms():
            return None, None, "other_bot"
        try:
            record = self.credentials.usable(sender)
            if record is None:
                # 小号场景：凭证所有者的记录由发送者发起扫码，owner 仍是本人游戏号。
                record = self.credentials.usable_for_initiator(sender)
        except CredentialError:
            record = None
        owner = str((record or {}).get("owner_qq") or "")
        for team in self.store.teams():
            if str(team.get("platform_id")) != platform_id:
                continue
            member_id = notify.resolve_member(
                team, sender, credential_owner=owner or None
            )
            if member_id is None:
                continue
            mate = (team.get("activity_members") or {}).get(member_id) or {}
            if mate.get("reminder_qq") != sender:
                # 凭证所有者是这名队员，但该队员对应的是别人（或还没对应）。
                return None, member_id, "not_mapped_to_self"
            return team, member_id, ""
        if record is None:
            return None, None, "not_logged_in"
        return None, None, "unmapped"

    def _describe_notify_groups(self, team: dict[str, Any], qq: str) -> str:
        groups = notify.subscribed_groups(
            team, qq, self.store.notify_groups(str(team["platform_id"]), qq)
        )
        if not groups:
            return "（当前没有订阅任何群）"
        platform_id = str(team["platform_id"])
        registered = str(team["group_id"])
        labels = []
        for item in groups:
            mark = "（登记群）" if item["group_id"] == registered else ""
            scope = "" if item["platform_id"] == platform_id else "（其他 Bot）"
            labels.append(f"{item['group_id']}{mark}{scope}")
        return "、".join(labels)

    @_register_supercore_subcommand(
        notify_commands, "本群开", priority=HANDLER_PRIORITY
    )
    async def cmd_notify_here(self, event: AstrMessageEvent):
        """把本群加入本人的通知群（可多选，跨月保留）。"""
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "本群开")
        team, _, reason = self._notify_team_for_sender(event)
        if team is None:
            yield event.plain_result(self._notify_unresolved_reply(umo, reason))
            return
        current = notify.subscribed_groups(
            team, sender, self.store.notify_groups(platform_id, sender)
        )
        pair = (platform_id, group_id)
        if any((item["platform_id"], item["group_id"]) == pair for item in current):
            yield event.plain_result(
                "本群已在你的通知群里。\n当前通知群：" + self._describe_notify_groups(team, sender)
            )
            return
        try:
            self.store.update_user_settings(
                platform_id,
                sender,
                notify_groups=[*current, {"platform_id": platform_id, "group_id": group_id}],
            )
        except SettingsError as exc:
            yield event.plain_result(str(exc))
            return
        yield event.plain_result(
            "已把本群加入你的通知群。\n当前通知群：" + self._describe_notify_groups(team, sender)
        )

    @_register_supercore_subcommand(
        notify_commands, "本群关", priority=HANDLER_PRIORITY
    )
    async def cmd_notify_here_off(self, event: AstrMessageEvent):
        """把本群移出本人的通知群；在登记群发送也有效。"""
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "本群关")
        team, _, reason = self._notify_team_for_sender(event)
        if team is None:
            yield event.plain_result(self._notify_unresolved_reply(umo, reason))
            return
        current = notify.subscribed_groups(
            team, sender, self.store.notify_groups(platform_id, sender)
        )
        pair = (platform_id, group_id)
        remaining = [
            item
            for item in current
            if (item["platform_id"], item["group_id"]) != pair
        ]
        try:
            self.store.update_user_settings(
                platform_id, sender, notify_groups=remaining
            )
        except SettingsError as exc:
            yield event.plain_result(str(exc))
            return
        suffix = "（卡片与名单里仍会显示你的名字，只是不再 @ 你）"
        if not remaining:
            yield event.plain_result(
                "已把本群移出你的通知群，你现在一个通知群都没有订阅" + suffix
            )
            return
        yield event.plain_result(
            "已把本群移出你的通知群。\n当前通知群："
            + self._describe_notify_groups(team, sender)
        )

    @_register_supercore_subcommand(
        notify_commands, "小队卡片", priority=HANDLER_PRIORITY
    )
    async def cmd_notify_card(self, event: AstrMessageEvent, action: str = ""):
        """查看或切换「在其他通知群同时收到小队卡片」，默认关。"""
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "小队卡片")
        team, _, reason = self._notify_team_for_sender(event)
        if team is None:
            yield event.plain_result(self._notify_unresolved_reply(umo, reason))
            return
        choice = (action or "").strip()
        if choice in {"", "查看"}:
            enabled = self.store.notify_card_enabled(platform_id, sender)
            yield event.plain_result(
                ("通知卡片：已开启" if enabled else "通知卡片：已关闭")
                + "（仅控制其他通知群是否附卡片，不改变登记群设置）"
            )
            return
        if choice not in {"开", "关"}:
            yield event.plain_result(
                f"用法：{self._cmd(umo, '小队卡片 开')} 或 {self._cmd(umo, '小队卡片 关')}"
            )
            return
        try:
            self.store.update_user_settings(
                platform_id, sender, notify_card=(choice == "开")
            )
        except SettingsError as exc:
            yield event.plain_result(str(exc))
            return
        if choice == "开":
            yield event.plain_result(
                "已开启通知卡片：其他通知群发送提醒时，按提醒设置附上小队卡片。"
            )
            return
        yield event.plain_result("已关闭通知卡片：其他通知群的提醒不再附小队卡片。")


    def _resolve_credential_owner_for_sender(
        self, platform_id: str, sender: str
    ) -> str | None:
        try:
            record = self.credentials.usable(sender)
            if record is None:
                record = self.credentials.usable_for_initiator(sender)
            if record is not None:
                return str(record["owner_qq"])
            for row in self.credentials.rows():
                if (
                    str(row.get("owner_qq")) == sender
                    or str(row.get("initiator_qq")) == sender
                ):
                    return str(row["owner_qq"])
        except CredentialError:
            pass
        for team in self.store.teams():
            if str(team.get("platform_id")) != platform_id:
                continue
            for mate in (team.get("activity_members") or {}).values():
                if mate.get("reminder_qq") == sender and mate.get("uid"):
                    return str(mate["uid"])
        return None

    def _format_supercore_reward_settings(
        self, platform_id: str, owner_qq: str
    ) -> str:
        meta = self._supercore_identity_meta(platform_id, owner_qq)
        status = meta["supercore_status"]
        if status == "supercore":
            basis_parts = [
                p
                for p in (
                    meta["supercore_flow_label"],
                    str(meta["supercore_checked_at"] or "")[:10],
                )
                if p
            ]
            basis = f"（依据：{'，'.join(basis_parts)}）" if basis_parts else ""
            status_line = f"超核身份：超核玩家{basis}"
        elif status == "non_supercore":
            status_line = "超核身份：非超核玩家（超核专属奖励已暂停）"
        else:
            status_line = "超核身份：未知（将在首次执行或下次领取时刻自动检测）"
        times = self.store.supercore_reward_times(platform_id, owner_qq)
        lines = [status_line]
        for task in SUPERCORE_REWARD_TASKS:
            tid = task["id"]
            val = times.get(tid) or ""
            if val == "global":
                slots = self.store.supercore_schedule_times()
                disp = "跟随全局（" + (" / ".join(slots) or "未设置时刻") + "）"
            else:
                disp = val or "已关闭"
            if status == "non_supercore" and val:
                disp = f"已暂停（原设置 {disp}）"
            lines.append(f"{task['label']}：{disp}")
        return "\n".join(lines)

    @_register_supercore_subcommand(
        exclusive_commands, "领取时间", priority=HANDLER_PRIORITY
    )
    async def cmd_supercore_reward_times(
        self, event: AstrMessageEvent, reward_name: str = "", raw_time: str = ""
    ):
        """查看或设置本人超核专属奖励的自定义领取时刻（跨月保留）。"""
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "领取时间")
        owner = self._resolve_credential_owner_for_sender(platform_id, sender)
        if not owner:
            yield event.plain_result(
                "没有找到你的活动凭证。" + self._login_prompt(umo) + "登录后再设置超核奖励时刻。"
            )
            return
        text = " ".join((event.get_message_str() or "").strip().split())
        after_sub = ""
        marker = "领取时间"
        if marker in text:
            after_sub = text.split(marker, 1)[1].strip()
        tokens = after_sub.split() if after_sub else [
            t for t in (reward_name.strip(), raw_time.strip()) if t
        ]
        usage = (
            f"用法：{self._cmd(umo, '领取时间')} 查看当前设置，或 "
            f"{self._cmd(umo, '领取时间 <每日登录礼|每日分享礼|累登礼|每日消费礼|累充礼> <HH:MM|关|跟随全局>')}"
        )
        if not tokens or tokens == ["查看"]:
            yield event.plain_result(
                self._format_supercore_reward_settings(platform_id, owner)
                + f"\n{usage}"
            )
            return
        if len(tokens) != 2:
            yield event.plain_result(usage)
            return
        name_token, time_token = tokens
        task_id = SUPERCORE_REWARD_BY_LABEL.get(name_token) or (
            name_token if name_token in SUPERCORE_REWARD_TASK_IDS else None
        )
        if task_id is None:
            yield event.plain_result(
                "奖励名称只能是：每日登录礼、每日分享礼、累登礼、每日消费礼、累充礼。\n"
                + usage
            )
            return
        try:
            self.store.set_supercore_reward_times(
                platform_id, owner, {task_id: time_token}
            )
        except SettingsError as exc:
            yield event.plain_result(str(exc))
            return
        self._scheduler.reschedule({"supercore_rewards", "fallback_claim"})
        updated_times = self.store.supercore_reward_times(platform_id, owner)
        new_val = updated_times.get(task_id) or ""
        label = SUPERCORE_REWARD_LABELS[task_id]
        if new_val:
            description = "跟随全局" if new_val == "global" else new_val
            yield event.plain_result(
                f"已将「{label}」领取时刻设为 {description}。\n"
                + self._format_supercore_reward_settings(platform_id, owner)
            )
        else:
            yield event.plain_result(
                f"已关闭「{label}」自动领取。\n"
                + self._format_supercore_reward_settings(platform_id, owner)
            )
    def _notify_unresolved_reply(self, umo: str, reason: str) -> str:
        if reason == "other_bot":
            return "本群不属于已绑定的 Bot，无法设置通知群。"
        if reason == "not_logged_in":
            return (
                "没有找到你对应的活动队员。"
                + self._login_prompt(umo)
                + "也可请管理员在管理页面把你对应到活动队员。"
            )
        if reason == "not_mapped_to_self":
            return (
                "你的凭证对应的活动队员已对应到别的群成员，提醒不会 @ 你。"
                "请让管理员在管理页面把该活动队员对应到你，再来设置通知群。"
            )
        return (
            "已找到你的凭证，但它不在任何已登记的小队里。"
            "请先在已登记小队中让管理员把你对应到活动队员。"
        )

    @_register_supercore_subcommand(
        supercore, "撤销", priority=HANDLER_PRIORITY
    )
    async def cmd_unmark(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "撤销")
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        if team.get("server_team_id") is not None:
            if self.store.unmark_done(team["team_id"], sender):
                yield event.plain_result("已撤销今天的本人确认")
                return
            if self._has_usable_member_credential(team, sender):
                yield event.plain_result("服务器签到状态不能手动撤销，请刷新活动状态。")
                return
            yield event.plain_result("今天没有可撤销的本人确认")
            return
        if not self.store.unmark_done(team["team_id"], sender):
            yield event.plain_result("今天没有可撤销的手动标记")
            return
        yield event.plain_result("已撤销今天的手动标记")

    def _fallback_claim_note(self, owner: str) -> str:
        entry = self.store.last_fallback_claims().get(owner)
        if not entry:
            return ""
        labels = {task["id"]: task["label"] for task in PANEL_TASKS}
        details = "；".join(
            f"{labels.get(row['task'], row['task'])}：{panel_task_message(row['task'], row['status'])}"
            for row in entry.get("tasks", [])
        ) or entry.get("status", "")
        return f"最近兜底（{entry['day']}）：{details}"

    async def _personal_status(self, umo: str, sender: str) -> str:
        rows = [
            row for row in self.credentials.rows()
            if str(row.get("owner_qq")) == sender
            or str(row.get("initiator_qq")) == sender
        ]
        if not rows:
            return self._login_prompt(umo)
        routing = await self._resolve_credential_routing(rows)
        now_dt = timeutil.now()
        today = timeutil.today(now_dt)
        claims = self.store.owner_claims_today(today)
        sections = []
        for row in rows:
            owner = str(row["owner_qq"])
            route = routing.get(owner, {})
            if route.get("claim_mode") == "team":
                continue
            entry = claims.get(owner, {})
            is_no_team = route.get("claim_mode") == "no_team" or row.get("team_id") is None
            mode_label = (
                "无小队（凭证已保存，尚未加入活动小队）"
                if is_no_team
                else "按个人领取"
                if route.get("claim_mode") == "personal"
                else "暂未满足自动领取前提"
            )
            lines = [f"{row.get('nickname') or owner} · {mode_label}"]
            task_results = {
                item["task"]: item["status"] for item in entry.get("tasks", [])
            }
            if not task_results and entry.get("status"):
                task_results["daily_checkin"] = entry["status"]
            if is_no_team:
                sc_plat = self._owner_platform(
                    owner, preferred_platform=route.get("platform_id")
                )
                sc_today = (
                    self.store.supercore_rewards_today(today).get(owner) or {}
                )
                for task_id, sc_entry in sc_today.items():
                    if task_id not in task_results and isinstance(sc_entry, dict) and sc_entry.get("status"):
                        task_results[task_id] = str(sc_entry["status"])
                lines.append(self._format_supercore_reward_settings(sc_plat, owner))
            today_lines: list[str] = []
            for task in PANEL_TASKS:
                if task["id"] in {"team_gift", "team_point_tiers"}:
                    continue
                if is_no_team:
                    if task["id"] not in task_results:
                        continue
                elif task["id"] not in {
                    "daily_checkin", "paid_checkin"
                } and task["id"] not in task_results:
                    continue
                status = task_results.get(task["id"])
                rejected_active = self._channel_appid_rejection_active(owner, today)
                if task["id"] == "paid_checkin":
                    if status in {"claimed", "already"} or entry.get("source") == "fallback":
                        message = (
                            panel_task_message(
                                "paid_checkin",
                                status,
                                channel_appid_rejected=rejected_active,
                            )
                            if status
                            else "今日未尝试"
                        )
                    else:
                        message = "兜底时领取" if route.get("paid_checkin") else "未开启"
                else:
                    message = (
                        panel_task_message(
                            task["id"],
                            status,
                            channel_appid_rejected=rejected_active,
                        )
                        if status
                        else "今日未尝试"
                    )
                today_lines.append(f"{task['label']}：{message}")
            if today_lines:
                lines.append("【今日】")
                lines.extend(today_lines)
            rewards_map = entry.get("rewards") if isinstance(entry.get("rewards"), dict) else {}
            if not is_no_team or rewards_map:
                lines.append("【本月】")
                gift_status = rewards_map.get("gift")
                if gift_status in {"claimed", "already"}:
                    gift_date = (
                        entry.get("gift_claimed_date")
                        or str(entry.get("at") or "")[5:10]
                        or today[5:10]
                    )
                    gift_text = f"已领取（{gift_date}）" if gift_date else "已领取"
                elif gift_status == "unopened" or now_dt.day < 8:
                    gift_text = "未开放（每月 8 日起）"
                else:
                    gift_text = "待领取"
                lines.append(f"成行礼：{gift_text}")
                tier_tokens = []
                for tier in rewards.TIER_VALUES:
                    tier_key = str(tier)
                    if tier_key not in rewards_map:
                        continue
                    tier_status = rewards_map[tier_key]
                    if tier_status in {None, "unreached", "locked"}:
                        continue
                    mark = "✅" if tier_status in {"claimed", "already"} else "⚠️"
                    tier_tokens.append(f"{tier}{mark}")
                lines.append(
                    f"档位：{' '.join(tier_tokens)}"
                    if tier_tokens
                    else "档位：未达成"
                )
            fallback_note = self._fallback_claim_note(owner)
            if fallback_note:
                lines.append(fallback_note)
            lines.append(f"失败提醒：{'开启' if route.get('failure_notify') else '关闭'}")
            windows = route.get("reminder_windows") or []
            lines.append("提醒时段：" + ("、".join(windows) if windows else "全天"))
            if route.get("workday_dnd"):
                lines.append("工作时间免打扰：开启")
            if row.get("invalid"):
                lines.append("活动凭证已失效。" + self._login_prompt(umo, relogin=True))
            sections.append("\n".join(lines))
        return "\n\n".join(sections) or "请在已登记小队所在群查询状态；如需登录，" + self._login_prompt(umo)

    @_register_supercore_subcommand(
        supercore, "状态", priority=HANDLER_PRIORITY
    )
    async def cmd_status(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id:
            return
        self._log_command(event, "状态")
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result(await self._personal_status(umo, sender))
            return
        members = await group_members(
            self.context, team["platform_id"], team["group_id"]
        )
        if team.get("server_team_id") is not None:
            team, _ = await self._refresh_team(
                team, members, slot=timeutil.now().isoformat(timespec="minutes")
            )
            team = await self._refresh_gifts(team)
        settings = self.store.settings_snapshot()
        now_dt = timeutil.now()
        today = timeutil.today(now_dt)
        day = self.store.day_record(team["team_id"], today)
        baseline, baseline_early = self.store.baseline_for_day(
            team["team_id"], today
        )
        rows = reminder.member_rows(
            team,
            day["done"],
            today=today,
            credential_owners=self._credential_owners(team),
            usable_credential_owners=self._usable_credential_owners(team),
            baseline=baseline,
            points_dropped=set(day.get("points_dropped") or []),
        )
        points = self.store.points(team)
        fallback_notes = [
            f"{row.get('label') or '队员'} · {note}"
            for row in rows
            if (note := self._fallback_claim_note(str(row.get("uid") or "")))
        ]
        plat = str(team["platform_id"])
        html = reminder.compose_status_card(
            team=team,
            now=now_dt,
            rows=rows,
            points=points,
            settings=settings,
            notes=fallback_notes,
            baseline_early=baseline_early,
            member_labels=self._member_labels(members),
            group_id=str(team["group_id"]),
            user_prefs=lambda key, p=plat: self.store.user_settings(p, key),
            supercore_rewards_today=self._supercore_rewards_summary_today(today),
        )
        card = await self._render_card(html)
        if card:
            yield event.chain_result(
                [Comp.Image.fromURL(card) if card.startswith("http") else Comp.Image.fromFileSystem(card)]
            )
            return
        done = sum(row["done"] for row in rows)
        score = f"{points} 分" if points is not None else "积分待同步"
        yield event.plain_result(
            f"{team.get('name') or '小队'} 今日已签 {done}/{len(rows)} 人 · 小队 {score}"
            + ("\n" + "\n".join(fallback_notes) if fallback_notes else "")
        )

    @classmethod
    def registered_subcommands(cls) -> dict[str, str]:
        """Return `{subcommand_name: method_name}` from actual `@supercore.command` registrations."""
        registered: dict[str, str] = {}
        for attr_name, value in cls.__dict__.items():
            subcommand = getattr(value, "_supercore_subcommand", None)
            if isinstance(subcommand, str):
                registered[subcommand] = attr_name
        return registered

    def _help_groups(self, umo: str, *, is_private: bool) -> list[dict[str, Any]]:
        scope = "private" if is_private else "group"
        enabled = self._credential_mode_enabled("" if is_private else "group")
        registered = self.registered_subcommands()
        groups: list[dict[str, Any]] = []
        by_category: dict[str, list[dict[str, str]]] = {}
        for spec in SUPERCORE_COMMAND_SPECS:
            if f"{spec['group']} {spec['name']}" not in registered:
                continue
            if scope not in spec["scopes"]:
                continue
            if not enabled and spec["name"] in {"登录", "删除"}:
                continue
            category = spec["category"]
            if category not in by_category:
                by_category[category] = []
                groups.append({"category": category, "commands": by_category[category]})
            by_category[category].append(
                {
                    "name": spec["name"],
                    "usage": self._cmd(
                        umo,
                        "删除" if is_private and spec["name"] == "删除"
                        else spec["usage_suffix"],
                    ),
                    "summary": spec["summary"],
                    "admin_badge": spec["admin_badge"],
                }
            )
        return groups
    @staticmethod
    def _help_text(groups: list[dict[str, Any]], *, is_private: bool) -> str:
        title = "【超核帮助】" + ("私聊可用指令" if is_private else "群聊可用指令")
        lines = [title]
        for group in groups:
            lines.append(f"\n[{group['category']}]")
            for item in group["commands"]:
                badge = f"（{item['admin_badge']}）" if item.get("admin_badge") else ""
                lines.append(f"{item['usage']}{badge}：{item['summary']}")
        return "\n".join(lines)

    async def _reply_help(
        self, event: AstrMessageEvent, *, command_label: str = "帮助"
    ):
        umo, _, group_id, _ = self._event_ids(event)
        is_private = not bool(group_id)
        if group_id:
            if not self._bound_event(event):
                return None
        else:
            if not await self._login_allowed(event):
                return None
        self._log_command(event, command_label)
        event.stop_event()
        settings = self.store.settings_snapshot()
        groups = self._help_groups(umo, is_private=is_private)
        html = reminder.compose_help_card(
            groups=groups,
            settings=settings,
            is_private=is_private,
        )
        card = await self._render_card(html)
        if card:
            return event.chain_result(
                [
                    Comp.Image.fromURL(card)
                    if card.startswith("http")
                    else Comp.Image.fromFileSystem(card)
                ]
            )
        return event.plain_result(self._help_text(groups, is_private=is_private))

    @_register_supercore_subcommand(supercore, "帮助", priority=HANDLER_PRIORITY)
    async def cmd_help(self, event: AstrMessageEvent):
        """查看当前会话可用的超核指令说明卡片。"""
        result = await self._reply_help(event, command_label="帮助")
        if result is not None:
            yield result

    @filter.custom_filter(BareGroupCommandFilter, False)
    @filter.event_message_type(filter.EventMessageType.ALL, priority=HANDLER_PRIORITY)
    async def cmd_bare_supercore(self, event: AstrMessageEvent):
        """只发送「超核」不带子命令时，回复当前会话的帮助卡片。"""
        result = await self._reply_help(event, command_label="帮助")
        if result is not None:
            yield result


    # ---------------------------------------------------------------- 回复提醒录入

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=HANDLER_PRIORITY)
    async def on_group_message(self, event: AstrMessageEvent):
        if not self._bound_event(event):
            return
        if (event.get_message_str() or "").strip() != "已签":
            return
        if not self._is_reply_to_reminder(event):
            return
        umo, _, group_id, sender = self._event_ids(event)
        if not group_id:
            return
        self._log_command(event, "回复提醒:已签")
        team = self._team_for(umo, sender)
        if team is None:
            return
        yield event.plain_result(await self._confirm_checkin(team, sender))

    @staticmethod
    def _is_reply_to_reminder(event: AstrMessageEvent) -> bool:
        self_id = str(event.get_self_id() or "")
        for component in getattr(event.message_obj, "message", []) or []:
            if not isinstance(component, Comp.Reply):
                continue
            if str(component.sender_id or "") != self_id:
                return False
            text = (component.message_str or "").strip()
            return text.startswith(reminder.REMINDER_MARKER)
        return False

    # ---------------------------------------------------------------- 提醒

    @_onebot_query_batch
    async def _run_reminders(self) -> None:
        now_dt = timeutil.now()
        settings = self._activity_settings(now_dt)
        if not self._activity_active(now_dt, settings):
            return
        for binding_item in self.store.settings_snapshot().get("bindings", []):
            platform_id = binding_item["platform_id"]
            group_id = binding_item["group_id"]
            umo = f"{platform_id}:GroupMessage:{group_id}"
            teams = self.store.teams(umo)
            if not teams:
                continue
            members = await self._cached_group_members(platform_id, group_id)
            self_id = await self._cached_self_id(platform_id)
            for team in teams:
                await self._remind_team(team, members, self_id, now_dt, settings)
        # 补发与本轮提醒共用名单，不使用面板展示缓存。
        await self._flush_pending_personal_failure_notices(now_dt)
        await self._flush_pending_supercore_failure_notices(now_dt)

    def _onebot_query_key(self, platform_id: str, action: str, group_id: str = "") -> tuple:
        platform = self.context.get_platform_inst(platform_id)
        return (str(platform_id), id(getattr(platform, "bot", None)), action, str(group_id))

    async def _cached_group_members(
        self, platform_id: str, group_id: str
    ) -> list[dict[str, Any]] | None:
        cache = self._onebot_batch_cache.get()
        if cache is None:
            return await group_members(self.context, platform_id, group_id)
        return await cache.get(
            self._onebot_query_key(platform_id, "get_group_member_list", group_id),
            lambda: group_members(self.context, platform_id, group_id),
        )

    async def _cached_self_id(self, platform_id: str) -> str | None:
        cache = self._onebot_batch_cache.get()
        if cache is None:
            return await bot_self_id(self.context, platform_id)
        return await cache.get(
            self._onebot_query_key(platform_id, "get_login_info"),
            lambda: bot_self_id(self.context, platform_id),
        )

    @_onebot_query_batch
    @claim_batch
    async def _run_claims(self) -> None:
        """按人区分执行自动领取：已登记小队走小队路径，其余可用凭证按个人路径领取。"""
        now_dt = timeutil.now()
        settings = self._activity_settings(now_dt)
        claim_times = self._claim_times()
        if not settings["daily_claim_enabled"] or not claim_times or not self._activity_active(now_dt, settings):
            return
        today = timeutil.today(now_dt)
        current_hhmm = now_dt.strftime("%H:%M")
        due_slots = [slot for slot in claim_times if slot <= current_hhmm]
        if not due_slots:
            return
        slot = due_slots[-1]
        await self._check_no_team_credentials_for_today(today)
        successes: list[tuple[str | None, str, str, str, str]] = []
        await self._run_team_claims(slot, today, successes)
        await self._run_team_rewards(slot, today)
        await self._run_personal_claims(slot, today, successes)
        await self._notify_checkin_successes(successes, today)
        if not (settings.get("fallback_claim_time") or "").strip() and self._is_last_claim_slot(slot):
            await self._run_paid_checkin(slot=slot)

    async def _check_no_team_credentials_for_today(self, today: str) -> None:
        """每天第一个领取时刻，对「无小队」凭证读一次 522109；发现已加入小队后自动更新归入小队或个人路径，同一天不重复读取。"""
        try:
            no_team_rows = [
                row
                for row in self.credentials.rows()
                if row.get("verified")
                and not row.get("invalid")
                and row.get("team_id") is None
            ]
        except CredentialError:
            return
        routing = await self._resolve_credential_routing(no_team_rows)
        for row in no_team_rows:
            owner = str(row.get("owner_qq") or "").strip()
            if not owner or self.store.team_check_attempted(owner, today):
                continue
            if (routing.get(owner) or {}).get("claim_mode") != "no_team":
                continue
            self.store.mark_team_check_attempted(owner, today)
            initiator = str(row.get("initiator_qq") or owner)
            updated = await self.activity.check_no_team_credential(owner)
            if updated and updated.get("team_id") is not None:
                new_owner = str(updated["owner_qq"])
                registered = next(
                    (
                        team
                        for team in self.store.teams()
                        if team.get("server_team_id") is not None
                        and str(team.get("server_team_id"))
                        == str(updated["team_id"])
                    ),
                    None,
                )
                if registered is not None and self.store.is_bound(
                    registered["platform_id"], registered["group_id"]
                ):
                    members = await self._mapping_candidates(registered)
                    if members is not None:
                        self._apply_scanned_team_check(
                            initiator,
                            {
                                "owner_qq": new_owner,
                                "team_id": updated["team_id"],
                                "self_name": updated.get("nickname") or "",
                            },
                            members,
                            join_reminder=False,
                        )
                        team, _ = await self._refresh_team(
                            registered, members, owner_qq=new_owner
                        )
                        await self._refresh_gifts(team)
    @_onebot_query_batch
    @claim_batch
    async def _run_team_claims(
        self, slot: str, today: str,
        successes: list[tuple[str | None, str, str, str, str]] | None = None,
    ) -> None:
        """小队路径：遍历已绑定群内的已登记服务器小队，共用所有者时刻去重台账。"""
        for team in self.store.teams():
            if (
                team.get("server_team_id") is None
                or not self.store.is_bound(team["platform_id"], team["group_id"])
            ):
                continue
            if not formation.ready(team):
                continue
            day = self.store.day_record(team["team_id"], today)
            if slot in day.get("claim_slots", []):
                continue
            try:
                results = await self.activity.claim_daily(
                    team["team_id"], slot=slot, day=today,
                    claim_guard=self._require_auto_claim_scope,
                )
            except (ActivityError, TeamError) as error:
                code = error.code if isinstance(error, ActivityError) else "team_conflict"
                logger.info("[超核签到] 自动领取失败 code=%s", code)
                continue
            self.store.mark_claim_slot(team["team_id"], slot, today)
            if successes is not None:
                successes.extend(
                    (str(team["team_id"]), str(team["platform_id"]), str(team["group_id"]),
                     str(result.get("owner_qq") or ""), str(result.get("reminder_qq") or ""))
                    for result in results if result.get("status") == "claimed" and result.get("reminder_qq")
                )
            if any(result["status"] == "claimed" for result in results):
                members = await self._cached_group_members(
                    team["platform_id"], team["group_id"]
                )
                team, _ = await self._refresh_team(team, members)
                await self._refresh_gifts(team, reuse_today_claim=True)
    @_onebot_query_batch
    @claim_batch
    async def _run_team_rewards(self, slot: str, today: str) -> None:
        """小队路径：领完每日签到积分后，再领小队成行礼与已达成的档位礼包。

        与 `_run_team_claims` 共用同一个领取时刻，但去重键独立（`reward_slots`），
        所以签到已领时仍会尝试奖励。个人路径不调用本方法。
        """
        if not self.store.settings_snapshot().get("auto_team_rewards"):
            return
        for team in self.store.teams():
            if (
                team.get("server_team_id") is None
                or not self.store.is_bound(team["platform_id"], team["group_id"])
            ):
                continue
            if not formation.ready(team):
                continue
            day = self.store.day_record(team["team_id"], today)
            if slot in day.get("reward_slots", []):
                continue
            try:
                results = await self.activity.claim_team_rewards(
                    team["team_id"], claim_guard=self._require_auto_claim_scope
                )
            except (ActivityError, TeamError) as error:
                code = error.code if isinstance(error, ActivityError) else "team_conflict"
                logger.info("[超核签到] 小队奖励领取失败 code=%s", code)
                continue
            if not results:
                continue
            self.store.mark_reward_slot(team["team_id"], slot, today)
            for result in results:
                if result.get("status") not in {"claimed", "already"}:
                    logger.info(
                        "[超核签到] 小队奖励领取 member=%s status=%s rewards=%s",
                        result.get("member_id"),
                        result.get("status"),
                        result.get("rewards"),
                    )
            # 记下真正由本插件代领成功的成员，供下一次提醒回执「已代为领取」。
            self._record_auto_claimed(team, results, today)
            if any(result.get("status") == "claimed" for result in results):
                members = await self._cached_group_members(
                    team["platform_id"], team["group_id"]
                )
                team, _ = await self._refresh_team(team, members)
                await self._refresh_gifts(team, reuse_today_claim=True)

    def _record_auto_claimed(
        self, team: dict[str, Any], results: list[dict[str, object]], today: str
    ) -> None:
        """把 status=claimed 的成员按档位写入当天台账。

        只有 `claimed` 算代领成功；`unconfirmed`、`already`、`ineligible`
        都不写入，提醒里也就不会声称「已代为领取」。
        """
        claims: dict[str, list[str]] = {}
        for result in results:
            rewards_map = result.get("rewards")
            if not isinstance(rewards_map, dict):
                continue
            member_id = result.get("member_id")
            mate = (team.get("activity_members") or {}).get(str(member_id), {})
            qq = mate.get("reminder_qq")
            if not qq:
                continue
            for tier_key, status in rewards_map.items():
                if status != "claimed":
                    continue
                bucket = claims.setdefault(str(tier_key), [])
                if str(qq) not in bucket:
                    bucket.append(str(qq))
        if not claims:
            return
        try:
            self.store.mark_auto_claimed(team["team_id"], claims, today)
        except (OSError, TeamError):
            logger.info("[超核签到] 代领台账写入失败")

    async def _resolve_credential_routing(
        self,
        raw_rows: list[dict[str, Any]],
        *,
        member_ids_by_pair: dict[tuple[str, str], set[str]] | None = None,
        panel: bool = False,
    ) -> dict[str, dict[str, Any]]:
        """每次领取或面板查询时动态计算每份凭证的领取方式、投递群与失败提醒状态。

        规则（#14 修订）：
        - 凭证的 `team_id` 已被某个已绑定群中的已登记小队（`server_team_id`）对应：
          `claim_mode = "team"`（按小队领取）。
        - 未被任何已绑定群的已登记小队对应：
          - 有来源群（`origin_platform_id` + `origin_group_id`）：来源群必须已绑定，
            投递群即为来源群；
          - 无来源群（私聊登录或旧凭证）：本人必须是某个已绑定群的成员，用群成员
            读取核对，投递群为第一个符合条件的已绑定群；
          - 满足前提且 `verified` 时，有小队为 `personal`，无小队为 `no_team`；
            否则为 `inactive`（不满足前提，不领取）。
        """
        bindings = self.store.settings_snapshot().get("bindings") or []
        bound_pairs = [
            (str(item["platform_id"]), str(item["group_id"])) for item in bindings
        ]
        bound_set = set(bound_pairs)
        registered_server_teams = {
            str(team["server_team_id"])
            for team in self.store.teams()
            if team.get("server_team_id") is not None
            and (team["platform_id"], team["group_id"]) in bound_set
        }
        cached_members: dict[tuple[str, str], set[str]] = (
            dict(member_ids_by_pair) if member_ids_by_pair is not None else {}
        )

        async def members_in_group(pair: tuple[str, str]) -> set[str]:
            if pair not in cached_members:
                raw_members = await (
                    self._panel_group_members(*pair) if panel
                    else self._cached_group_members(*pair)
                )
                cached_members[pair] = {
                    str(member["user_id"])
                    for member in (raw_members or [])
                    if isinstance(member, dict) and member.get("user_id") is not None
                }
            return cached_members[pair]

        routing: dict[str, dict[str, Any]] = {}
        for row in raw_rows:
            owner_qq = str(row.get("owner_qq") or "")
            if not owner_qq:
                continue
            initiator_qq = str(row.get("initiator_qq") or owner_qq)
            team_id_str = (
                str(row["team_id"]) if row.get("team_id") is not None else None
            )
            origin_platform = row.get("origin_platform_id") or None
            origin_group = row.get("origin_group_id") or None
            if not origin_platform or not origin_group:
                origin_platform, origin_group = None, None

            if team_id_str is not None and team_id_str in registered_server_teams:
                personal_member = next((
                    mate
                    for team in self.store.teams()
                    if str(team.get("server_team_id")) == team_id_str
                    for mate in (team.get("activity_members") or {}).values()
                    if mate.get("uid") == owner_qq
                ), None)
                personal_delivery = (
                    personal_member is not None
                    and personal_member.get("notification_mode") == "personal"
                )
            else:
                personal_delivery = False
            if (
                team_id_str is not None and team_id_str in registered_server_teams
                and not personal_delivery
            ):
                matched_team = next(
                    (
                        t
                        for t in self.store.teams()
                        if t.get("server_team_id") is not None
                        and str(t.get("server_team_id")) == team_id_str
                        and (t["platform_id"], t["group_id"]) in bound_set
                    ),
                    None,
                )
                team_plat = (
                    str(matched_team["platform_id"])
                    if matched_team is not None
                    else (origin_platform or (bound_pairs[0][0] if bound_pairs else "aiocqhttp"))
                )
                team_mate = next(
                    (mate for mate in ((matched_team or {}).get("activity_members") or {}).values()
                     if str(mate.get("uid") or "") == owner_qq), None
                )
                team_notify_qq = str((team_mate or {}).get("reminder_qq") or initiator_qq)
                t_notify_prefs = self.store.user_settings(team_plat, team_notify_qq)
                routing[owner_qq] = {
                    "claim_mode": "team",
                    "platform_id": None,
                    "group_id": None,
                    "notify_qq": team_notify_qq,
                    "failure_notify": bool(t_notify_prefs.get("failure_notify", True)),
                    "paid_checkin": self._member_paid_checkin_enabled(
                        team_plat, owner_qq, team_notify_qq
                    ),
                }
                continue
            target_platform: str | None = None
            target_group: str | None = None
            notify_qq = initiator_qq
            if origin_platform is not None and origin_group is not None:
                if self.store.is_bound(origin_platform, origin_group):
                    target_platform = origin_platform
                    target_group = origin_group
            else:
                for pair in bound_pairs:
                    ids = await members_in_group(pair)
                    if not self.store.is_bound(*pair):
                        continue
                    if owner_qq in ids:
                        target_platform, target_group = pair
                        notify_qq = owner_qq
                        break
                    if initiator_qq in ids:
                        target_platform, target_group = pair
                        notify_qq = initiator_qq
                        break
            eligible = bool(row.get("verified") and target_platform and target_group)
            mode = ("no_team" if team_id_str is None else "personal") if eligible else "inactive"
            check_platform = target_platform or origin_platform
            if check_platform:
                notify_prefs = self.store.user_settings(check_platform, notify_qq)
                owner_prefs = self.store.user_settings(check_platform, owner_qq)
                failure_notify = bool(notify_prefs.get("failure_notify", True))
                paid_checkin = self._member_paid_checkin_enabled(
                    check_platform, owner_qq, notify_qq
                )
                reminder_windows = list(
                    notify_prefs.get("reminder_windows")
                    or owner_prefs.get("reminder_windows")
                    or []
                )
                workday_dnd = bool(
                    notify_prefs.get("workday_dnd")
                    or owner_prefs.get("workday_dnd")
                )
            else:
                failure_notify = any(
                    self.store.failure_notify_enabled(plat, notify_qq)
                    for plat, _ in bound_pairs
                ) if bound_pairs else True
                paid_checkin = any(
                    self._member_paid_checkin_enabled(plat, owner_qq, notify_qq)
                    for plat, _ in bound_pairs
                )
                reminder_windows = []
                workday_dnd = False
                for plat, _ in bound_pairs:
                    prefs = self.store.user_settings(plat, notify_qq)
                    if prefs.get("reminder_windows") or prefs.get("workday_dnd"):
                        reminder_windows = list(prefs.get("reminder_windows") or [])
                        workday_dnd = bool(prefs.get("workday_dnd"))
                        break
            routing[owner_qq] = {
                "claim_mode": mode,
                "platform_id": target_platform,
                "group_id": target_group,
                "notify_qq": notify_qq,
                "failure_notify": failure_notify,
                "paid_checkin": paid_checkin,
                "reminder_windows": reminder_windows,
                "workday_dnd": workday_dnd,
            }
        return routing

    async def _require_auto_claim_scope(self, record: dict[str, Any]) -> None:
        """Recheck the live binding immediately before every automatic write."""
        owner = str(record.get("owner_qq") or "")
        route = (await self._resolve_credential_routing([record])).get(owner) or {}
        if route.get("claim_mode") == "team":
            valid = any(
                team.get("server_team_id") is not None
                and str(team["server_team_id"]) == str(record.get("team_id"))
                and self.store.is_bound(team["platform_id"], team["group_id"])
                for team in self.store.teams()
            )
        else:
            platform_id, group_id = route.get("platform_id"), route.get("group_id")
            valid = bool(
                route.get("claim_mode") in {"personal", "no_team"}
                and platform_id and group_id and self.store.is_bound(platform_id, group_id)
            )
        if not valid:
            raise ActivityError("claim_inactive")

    async def _personal_claim_targets(
        self,
    ) -> list[tuple[str, str, str, str]]:
        """返回本次应走个人路径自动领取的 (owner_qq, notify_qq, platform_id, group_id) 列表。"""
        usable_rows = self._usable_credential_rows()
        if not usable_rows:
            return []
        routing = await self._resolve_credential_routing(usable_rows)
        targets: list[tuple[str, str, str, str]] = []
        for row in usable_rows:
            owner = str(row.get("owner_qq") or "")
            info = routing.get(owner)
            registered = next((
                team for team in self.store.teams()
                if str(team.get("server_team_id")) == str(row.get("team_id"))
            ), None)
            if registered is not None and not formation.ready(registered):
                continue
            if (
                info
                and info["claim_mode"] == "personal"
                and info["platform_id"]
                and info["group_id"]
            ):
                targets.append(
                    (
                        owner,
                        str(info["notify_qq"] or owner),
                        str(info["platform_id"]),
                        str(info["group_id"]),
                    )
                )
        return sorted(targets, key=lambda item: item[0])

    def _is_daytime_for_invalid_notice(self, now_dt: datetime) -> bool:
        """凭证在白天（当天第一个领取时刻到最后一个提醒时刻之间）失效时立即提醒。"""
        claim_times = sorted(t for t in self._claim_times() if t)
        reminder_times = sorted(t for t in self._reminder_times() if t)
        if not claim_times or not reminder_times:
            return False
        first_claim = claim_times[0]
        last_reminder = reminder_times[-1]
        if first_claim > last_reminder:
            return False
        hhmm = now_dt.astimezone(timeutil.TZ).strftime("%H:%M")
        return first_claim <= hhmm <= last_reminder

    async def _notify_invalid_credential(self, owner: str) -> None:
        """接口确认凭证失效后立即投递，只处理该凭证，不触发签到卡片等其他通知。"""
        now_dt = timeutil.now()
        teams = [
            team for team in self.store.teams()
            if owner in (team.get("pending_invalid_owners") or [])
            and self.store.is_bound(team["platform_id"], team["group_id"])
        ]
        for team in teams:
            async with self._invalid_notice_lock:
                current = self.store.get_team(team["team_id"])
                if not current or owner not in (current.get("pending_invalid_owners") or []):
                    continue
                if self.credentials.usable(owner) is not None:
                    self.store.acknowledge_invalid_owners(team["team_id"], [owner])
                    continue
                platform_id = str(current["platform_id"])
                queue = self._reminder_queue(current)
                groups = [str(current["group_id"])] + self._subscription_groups(
                    current, queue, exclude=str(current["group_id"])
                )
                registered_umo = current["umo"]
                for group_id in groups:
                    if not self._notify_enabled("invalid_credential", platform_id, group_id):
                        continue
                    members = await self._cached_group_members(platform_id, group_id)
                    self_id = await self._cached_self_id(platform_id)
                    present = {str(item.get("user_id")) for item in members or []}
                    if not self_id or self_id not in present:
                        continue
                    current = self.store.get_team(team["team_id"])
                    record = self.credentials.get(owner)
                    if (not current or current["umo"] != registered_umo
                            or owner not in (current.get("pending_invalid_owners") or [])
                            or not record or not record.get("invalid")):
                        break
                    if not self.store.is_bound(platform_id, group_id):
                        continue
                    queue = self._reminder_queue(current)
                    allow = self._group_mention_filter(
                        current, queue, group_id, now_dt, respect_windows=False
                    )
                    targets = self._invalid_owner_targets(current, [owner], present, allow)
                    targets = [qq for qq in targets if self._notify_enabled(
                        "invalid_credential", platform_id, group_id, qq
                    )]
                    if not targets:
                        continue
                    umo = f"{platform_id}:GroupMessage:{group_id}"
                    text = "活动凭证已失效。" + self._login_prompt(umo, relogin=True)
                    if await self._send_chain(umo, [
                        Comp.At(qq=targets[0]), Comp.Plain(f" {text}")
                    ]):
                        self.store.acknowledge_invalid_owners(team["team_id"], [owner])
                        break
        await self._notify_pending_invalid_personal_credentials(now_dt, owner=owner)

    async def _notify_pending_invalid_personal_credentials(
        self, now_dt: datetime, *, daytime_only: bool = False, owner: str | None = None
    ) -> None:
        """检查按个人领取且处于失效状态、尚未发过失效提醒的凭证并 @ 本人一次。"""
        if daytime_only and not self._is_daytime_for_invalid_notice(now_dt):
            return
        try:
            invalid_rows = [
                row
                for row in self.credentials.rows()
                if row.get("verified")
                and row.get("invalid")
                and (owner is None or str(row.get("owner_qq") or "") == owner)
                and not self.store.notice_sent_ever(
                    str(row.get("owner_qq") or ""), "invalid_credential"
                )
            ]
        except CredentialError:
            return
        if not invalid_rows:
            return
        today = timeutil.today(now_dt)
        routing = await self._resolve_credential_routing(invalid_rows)
        for row in sorted(
            invalid_rows, key=lambda item: str(item.get("owner_qq") or "")
        ):
            owner = str(row.get("owner_qq") or "").strip()
            if not owner:
                continue
            info = routing.get(owner)
            if (
                not info
                or info.get("claim_mode") not in {"personal", "no_team"}
                or not info.get("platform_id")
                or not info.get("group_id")
            ):
                continue
            await self._notify_personal_failure(
                owner,
                str(info.get("notify_qq") or owner),
                "invalid_credential",
                str(info["platform_id"]),
                str(info["group_id"]),
                today,
                now_dt=now_dt,
            )

    @claim_batch
    async def _run_personal_claims(
        self, slot: str, today: str,
        successes: list[tuple[str | None, str, str, str, str]] | None = None,
    ) -> None:
        """按个人路径领取与小队相同的签到及符合资格的奖励。"""
        now_dt = timeutil.now()
        await self._notify_pending_invalid_personal_credentials(
            now_dt, daytime_only=False
        )
        targets = await self._personal_claim_targets()
        if not targets:
            return
        settings = self.store.settings_snapshot()
        base_tasks = (
            ["daily_checkin", *AUTOMATIC_REWARD_TASKS]
            if settings.get("auto_team_rewards")
            else ["daily_checkin"]
        )
        fallback_cleared = not (settings.get("fallback_claim_time") or "").strip()
        is_last_slot = self._is_last_claim_slot(slot)
        points_cache: dict[str, int] = {}
        for owner, notify_qq, platform_id, group_id in targets:
            if not self.store.begin_owner_claim(owner, slot, day=today):
                continue
            owner_tasks = list(base_tasks)
            if (
                fallback_cleared
                and is_last_slot
                and self._member_paid_checkin_enabled(platform_id, owner, notify_qq)
                and "paid_checkin" not in owner_tasks
            ):
                owner_tasks.insert(1, "paid_checkin")
            try:
                result = await self.activity.claim_one_owner(
                    owner,
                    tasks=owner_tasks,
                    points_cache=points_cache,
                    claim_guard=self._require_auto_claim_scope,
                )
            except ActivityError as error:
                self.store.finish_owner_claim(owner, slot, "failed", day=today)
                logger.info(
                    "[超核签到] 个人自动领取失败 owner=%s slot=%s code=%s",
                    owner,
                    slot,
                    error.code,
                )
                await self._notify_personal_failure(
                    owner,
                    notify_qq,
                    "failed",
                    platform_id,
                    group_id,
                    today,
                    now_dt=now_dt,
                )
                continue
            status = str(result.get("status") or "failed")
            self.store.finish_owner_claim(
                owner, slot, status, day=today,
                tasks=result.get("tasks"), rewards=result.get("rewards"),
            )
            if successes is not None and any(
                row.get("task") == "daily_checkin" and row.get("status") == "claimed"
                for row in result.get("tasks") or []
            ):
                successes.append((None, platform_id, group_id, owner, notify_qq))
            logger.info(
                "[超核签到] 个人自动领取 owner=%s slot=%s status=%s",
                owner,
                slot,
                status,
            )
            await self._notify_personal_rewards(
                owner, notify_qq, platform_id, group_id, today, now_dt
            )
            if status == "invalid_credential" or status in store_module.PERSONAL_FAILURE_KINDS:
                await self._notify_personal_failure(
                    owner,
                    notify_qq,
                    status,
                    platform_id,
                    group_id,
                    today,
                    now_dt=now_dt,
                )

    async def _notify_checkin_successes(
        self, successes: list[tuple[str | None, str, str, str, str]], today: str,
    ) -> None:
        """仅投递本次常规领取的确认成功项，同群合并并按成员、群、日期去重。"""
        if not successes:
            return
        async with self._checkin_success_lock:
            groups: dict[tuple[str, str], dict[str, list[tuple[str, str | None]]]] = {}
            for team_id, platform_id, origin_group, owner, qq in successes:
                if not qq:
                    continue
                if not self.store.user_settings(platform_id, qq)["notify_kinds"]["checkin_success"]:
                    continue
                team = self.store.get_team(team_id) if team_id else None
                if team_id:
                    if not team or not any(
                        str(mate.get("uid") or "") == owner
                        and str(mate.get("reminder_qq") or "") == qq
                        for mate in (team.get("activity_members") or {}).values()
                    ):
                        continue
                    subscriptions = notify.subscribed_groups(
                        team, qq, self.store.notify_groups(platform_id, qq)
                    )
                else:
                    subscriptions = self.store.notify_groups(platform_id, qq)
                    if subscriptions is None:
                        subscriptions = [{"platform_id": platform_id, "group_id": origin_group}]
                for pair in subscriptions:
                    group_id = pair["group_id"]
                    if pair["platform_id"] != platform_id or not self.store.is_bound(platform_id, group_id):
                        continue
                    groups.setdefault((platform_id, group_id), {}).setdefault(qq, []).append((owner, team_id))

            for (platform_id, group_id), people in groups.items():
                now_dt = timeutil.now()
                if timeutil.today(now_dt) != today:
                    return
                key = f"checkin_success:{platform_id}:{group_id}"
                pending = {
                    qq: info for qq, info in people.items()
                    if not self.store.notice_sent(qq, key, day=today)
                }
                if not pending:
                    continue
                # 先占位：拦截、发送失败或结果未知均不补发，重启后也不会重复 @。
                for qq in pending:
                    self.store.mark_notice_sent(qq, key, day=today)
                if not self._notify_enabled("checkin_success", platform_id, group_id):
                    continue
                members = await self._cached_group_members(platform_id, group_id)
                self_id = await self._cached_self_id(platform_id)
                present = {str(item.get("user_id")) for item in members or []}
                if not self_id or self_id not in present:
                    continue
                now_dt = timeutil.now()
                if timeutil.today(now_dt) != today or not self.store.is_bound(platform_id, group_id):
                    continue
                targets = []
                for qq, sources in pending.items():
                    if qq not in present or not self._notify_enabled("checkin_success", platform_id, group_id, qq):
                        continue
                    for owner, team_id in sources:
                        if team_id:
                            team = self.store.get_team(team_id)
                            if not team or not self._group_mention_filter(
                                team, self._reminder_queue(team), group_id, now_dt
                            )(qq):
                                continue
                        else:
                            subscriptions = self.store.notify_groups(platform_id, qq)
                            if subscriptions is not None and not any(
                                pair["platform_id"] == platform_id and pair["group_id"] == group_id
                                for pair in subscriptions
                            ):
                                continue
                            prefs = self.store.user_settings(platform_id, qq)
                            owner_prefs = self.store.user_settings(platform_id, owner)
                            effective = prefs if prefs.get("reminder_windows") or prefs.get("workday_dnd") else owner_prefs
                            if not timeutil.can_mention_member(now_dt, effective):
                                continue
                        targets.append(qq)
                        break
                if targets:
                    chain: list[Any] = []
                    for qq in targets:
                        chain.extend((Comp.At(qq=qq), Comp.Plain(" ")))
                    chain.append(Comp.Plain("今日签到积分已自动领取。"))
                    await self._send_chain(f"{platform_id}:GroupMessage:{group_id}", chain)

    async def _flush_pending_personal_failure_notices(
        self, now_dt: datetime
    ) -> None:
        """提醒时刻补发：早前在时段外未 @ 出去的个人自动领取失败提醒，进入可提醒时段后补发。"""
        today = timeutil.today(now_dt)
        today_claims = self.store.owner_claims_today(today)
        if not today_claims:
            return
        targets = await self._personal_claim_targets()
        for owner, notify_qq, platform_id, group_id in targets:
            latest = today_claims.get(owner)
            if not isinstance(latest, dict) or latest.get("source") in {"fallback", "formation"}:
                continue
            status = str(latest.get("status") or "")
            if status in store_module.PERSONAL_FAILURE_KINDS:
                await self._notify_personal_failure(
                    owner,
                    notify_qq,
                    status,
                    platform_id,
                    group_id,
                    today,
                    now_dt=now_dt,
                )
            await self._notify_personal_rewards(
                owner, notify_qq, platform_id, group_id, today, now_dt
            )

    async def _flush_pending_supercore_failure_notices(self, now_dt: datetime) -> None:
        """补发当天因开关或时段未发送的超核奖励失败；兜底领取保持静默。"""
        today = timeutil.today(now_dt)
        pending = self.store.supercore_rewards_today(today)
        if not pending:
            return
        rows = self._usable_credential_rows()
        routing = await self._resolve_credential_routing(rows)
        latest = self.store.owner_claims_today(today)
        for row in rows:
            owner = str(row.get("owner_qq") or "")
            if (latest.get(owner) or {}).get("source") == "fallback":
                continue
            platform_id, group_id, notify_qq = self._owner_delivery_context(owner, row, routing)
            if not platform_id or not group_id:
                continue
            owner_entries = pending.get(owner) or {}
            if not isinstance(owner_entries, dict):
                continue
            slot_groups: dict[str, list[tuple[str, str]]] = {}
            ordered_ids = [
                *(task["id"] for task in SUPERCORE_REWARD_TASKS),
                *(
                    tid
                    for tid in owner_entries
                    if tid not in SUPERCORE_REWARD_TASK_IDS
                ),
            ]
            for task_id in ordered_ids:
                result = owner_entries.get(task_id)
                if not isinstance(result, dict):
                    continue
                status = str(result.get("status") or "")
                if status == "not_supercore":
                    await self._notify_supercore_reward_failure(
                        owner, notify_qq, task_id, status, platform_id, group_id, today, now_dt
                    )
                elif status in SUPERCORE_SLOT_FAILURE_STATUSES:
                    slot_key = str(result.get("schedule_slot") or "default")
                    slot_groups.setdefault(slot_key, []).append((task_id, status))
            for slot_key, items in sorted(slot_groups.items()):
                await self._notify_supercore_slot_failures(
                    owner,
                    notify_qq,
                    slot_key,
                    items,
                    platform_id,
                    group_id,
                    today,
                    now_dt,
                )

    async def _notify_personal_rewards(
        self, owner: str, notify_qq: str, platform_id: str,
        group_id: str, today: str, now_dt: datetime,
    ) -> None:
        if not self.store.is_bound(platform_id, group_id):
            return
        if not self._notify_enabled("auto_claimed", platform_id, group_id, notify_qq):
            return
        prefs = self.store.user_settings(platform_id, notify_qq)
        owner_prefs = self.store.user_settings(platform_id, owner)
        effective = prefs if prefs.get("reminder_windows") or prefs.get("workday_dnd") else owner_prefs
        if not timeutil.can_mention_member(now_dt, effective):
            return
        notifiable = self.store.owner_notifiable_rewards(owner, today)
        claimed = [
            key for key, status in notifiable.items()
            if status == "claimed"
            and (key == "gift" or key in {str(tier) for tier in rewards.TIER_VALUES})
            and not self.store.notice_sent(owner, f"reward:{key}", day=today)
        ]
        if not claimed:
            return
        names = ["小队成行礼" if key == "gift" else f"{key} 分档奖励" for key in claimed]
        sent = await self._send_chain(
            f"{platform_id}:GroupMessage:{group_id}",
            [Comp.At(qq=notify_qq), Comp.Plain(" 已代为领取：" + "、".join(names))],
        )
        if sent:
            for key in claimed:
                self.store.mark_notice_sent(owner, f"reward:{key}", day=today)

    def _usable_credential_rows(self) -> list[dict[str, Any]]:
        try:
            return [
                row
                for row in self.credentials.rows()
                if row.get("verified") and not row.get("invalid")
            ]
        except CredentialError:
            return []
    def _notify_enabled(
        self, kind: str, platform_id: str = "", group_id: str = "", qq: str | None = None
    ) -> bool:
        """通知投递的统一开关门禁；签到的队列、订阅和时段由原有业务规则处理。"""
        if kind == "link_missing":
            return bool(self.store.settings_snapshot().get("notify_link_missing", True))
        if kind not in notify.GROUP_NOTIFY_KINDS:
            return False
        if self.store.notify_muted(platform_id, group_id, kind):
            return False
        if qq and kind in notify.USER_NOTIFY_KINDS:
            return self.store.user_settings(platform_id, qq)["notify_kinds"].get(kind, True)
        return True

    def _can_mention(
        self, platform_id: str, qq: str, now_dt: datetime
    ) -> bool:
        return self.store.can_mention_user(platform_id, qq, now_dt)

    async def _notify_personal_failure(
        self, owner: str, notify_qq: str, kind: str, platform_id: str,
        group_id: str, today: str, *, now_dt: datetime | None = None,
    ) -> None:
        args = (owner, notify_qq, kind, platform_id, group_id, today)
        if kind == "invalid_credential":
            async with self._invalid_notice_lock:
                await self._deliver_personal_failure(*args, now_dt=now_dt)
        else:
            await self._deliver_personal_failure(*args, now_dt=now_dt)

    def _channel_appid_rejection_active(self, owner: str, today: str) -> bool:
        """当天该 owner 的渠道常量回退被拒且尚未取得核验角色时，通知写明拒绝原因。"""
        if not owner or not self.store.channel_appid_rejected(owner, today):
            return False
        try:
            record = self.credentials.get(owner)
        except CredentialError:
            record = None
        return (record or {}).get("role_app_id_verified") is not True

    async def _deliver_personal_failure(
        self,
        owner: str,
        notify_qq: str,
        kind: str,
        platform_id: str,
        group_id: str,
        today: str,
        *,
        now_dt: datetime | None = None,
    ) -> None:
        """个人自动领取失败提醒：凭证失效默认 @ 一次，其他失败仅在本人开启开关且处于可提醒时段内 @ 一次。"""
        if not self.store.is_bound(platform_id, group_id):
            return
        if kind not in CLAIM_MESSAGES:
            return
        if kind == "invalid_credential":
            record = self.credentials.get(owner)
            if not record or not record.get("invalid"):
                return
        check_dt = now_dt or timeutil.now()
        notify_kind = "invalid_credential" if kind == "invalid_credential" else "failure"
        if not self._notify_enabled(notify_kind, platform_id, group_id, notify_qq):
            return
        if kind != "invalid_credential":
            if kind not in store_module.PERSONAL_FAILURE_KINDS:
                return
            # 时段外不 @，也不记入 notices，留待进入可提醒时段后补发。
            notify_prefs = self.store.user_settings(platform_id, notify_qq)
            owner_prefs = self.store.user_settings(platform_id, owner)
            effective_prefs = (
                notify_prefs
                if (
                    notify_prefs.get("reminder_windows")
                    or notify_prefs.get("workday_dnd")
                )
                else owner_prefs
            )
            if not timeutil.can_mention_member(check_dt, effective_prefs):
                return
        if kind == "invalid_credential":
            if self.store.notice_sent_ever(owner, kind):
                return
            # 沿用小队出口的成员校验：Bot 或 @ 对象已不在群时不发，也不记成已通知。
            members = await self._cached_group_members(platform_id, group_id)
            self_id = await self._cached_self_id(platform_id)
            present = {str(item.get("user_id")) for item in members or []}
            if not self_id or self_id not in present or str(notify_qq) not in present:
                return
        elif self.store.notice_sent(owner, kind, day=today):
            return
        umo = f"{platform_id}:GroupMessage:{group_id}"
        if kind == "invalid_credential":
            text = "活动凭证已失效。" + self._login_prompt(umo, relogin=True)
        else:
            reason_msg = (
                CHANNEL_APPID_REJECTED_CLAIM_MESSAGES.get(kind)
                if self._channel_appid_rejection_active(owner, today)
                else None
            ) or CLAIM_MESSAGES[kind]
            text = f"{reason_msg}（自动领取未完成，成功后不再提醒）"
        sent = await self._send_chain(
            umo, [Comp.At(qq=notify_qq), Comp.Plain(f" {text}")]
        )
        if sent:
            self.store.mark_notice_sent(owner, kind, day=today)
            logger.info(
                "[超核签到] 个人失败提醒已发送 owner=%s kind=%s", owner, kind
            )
        else:
            logger.info(
                "[超核签到] 个人失败提醒发送失败 owner=%s kind=%s", owner, kind
            )

    def _member_paid_checkin_enabled(
        self, platform_id: str, owner: str, notify_qq: str | None = None
    ) -> bool:
        prefs = self.store.user_settings(platform_id, owner)
        # 旧版按通知 QQ 或账号任一开启；账号显式设置后不再受关联 QQ 覆盖。
        account_setting = prefs.get("paid_checkin_account")
        if type(account_setting) is bool:
            return account_setting
        if prefs.get("paid_checkin"):
            return True
        if notify_qq and notify_qq != owner:
            return bool(self.store.user_settings(platform_id, notify_qq).get("paid_checkin", False))
        return False

    def _is_last_claim_slot(self, slot: str) -> bool:
        claim_times = sorted(t for t in self._claim_times() if t)
        return bool(claim_times and slot == claim_times[-1])

    def _is_supercore_task_settled(
        self, owner: str, task_id: str, today: str
    ) -> bool:
        """判断某人的某项超核专属奖励在当天是否已有最终结论（已领取、此前已领、今天不可能满足）。"""
        done_entry = (
            self.store.supercore_rewards_today(today).get(owner, {}).get(task_id)
        )
        status = (
            str(done_entry.get("status") or "")
            if isinstance(done_entry, dict)
            else ""
        )
        if (today, owner, task_id) in self._supercore_inflight:
            return True
        if status == "pending":
            return False
        if status == "not_supercore":
            return True
        keys = next(
            (t["keys"] for t in SUPERCORE_REWARD_TASKS if t["id"] == task_id),
            (),
        )
        if status in {"claimed", "already"} and (len(keys) <= 1 or task_id == "daily_task"):
            return True
        try:
            allowed = self.activity.scope()["allowed"]
        except ActivityError:
            return False
        flows = [int(allowed[k]) for k in keys if allowed.get(k)]
        if not flows:
            return False
        return all(
            self.store.flow_conclusion(owner, flow, today) is not None
            for flow in flows
        )

    def _supercore_rewards_summary_today(
        self, today: str | None = None
    ) -> dict[str, dict[str, Any]]:
        """汇总当天每人已执行的超核专属奖励状态（合并定时与面板/兜底台账），供状态卡片展示。"""
        day = today or timeutil.today(timeutil.now())
        summary = self.store.supercore_rewards_today(day)
        for owner, entry in self.store.owner_claims_today(day).items():
            for row in entry.get("tasks") or []:
                tid = row.get("task")
                st = row.get("status")
                if tid in SUPERCORE_REWARD_TASK_IDS and st in {"claimed", "already"}:
                    summary.setdefault(str(owner), {})[str(tid)] = {"status": str(st)}
        return summary

    @_onebot_query_batch
    @claim_batch
    async def _run_paid_checkin(self, *, slot: str | None = None) -> None:
        """仅当兜底领取被清空且当前为当天最后一个领取时刻时，为开启了消费签到的队员请求一次。"""
        now_dt = timeutil.now()
        settings = self._activity_settings(now_dt)
        if not self._activity_active(now_dt, settings):
            return
        if not settings["daily_claim_enabled"] or (settings.get("fallback_claim_time") or "").strip():
            return
        if slot is None:
            claim_times = self._claim_times()
            current_hhmm = now_dt.strftime("%H:%M")
            due_slots = [s for s in claim_times if s <= current_hhmm]
            if not due_slots:
                return
            slot = due_slots[-1]
        if not self._is_last_claim_slot(slot):
            return
        flow_map = settings.get("activity_flow_map") or {}
        if "paid_checkin" not in flow_map:
            return
        today = timeutil.today(now_dt)
        points_cache: dict[str, int] = {}
        for team in self.store.teams():
            if (
                team.get("server_team_id") is None
                or not self.store.is_bound(team["platform_id"], team["group_id"])
            ):
                continue
            if not formation.ready(team):
                continue
            claimed_any = False
            for member_id in team.get("activity_order", []):
                mate = (team.get("activity_members") or {}).get(member_id, {})
                if mate.get("notification_mode") == "personal":
                    continue
                owner = str(mate.get("uid") or "").strip()
                if not owner:
                    continue
                if not self._member_paid_checkin_enabled(
                    str(team["platform_id"]), owner, mate.get("reminder_qq")
                ):
                    continue
                try:
                    res = await self.activity.claim_one_owner(
                        owner,
                        tasks=["paid_checkin"],
                        points_cache=points_cache,
                        team_id=team["team_id"],
                        claim_guard=self._require_auto_claim_scope,
                    )
                    if res.get("status") == "claimed":
                        claimed_any = True
                except (ActivityError, TeamError) as error:
                    logger.info(
                        "[超核签到] 消费签到执行失败 code=%s",
                        getattr(error, "code", "team_conflict"),
                    )
            if claimed_any:
                members = await self._cached_group_members(
                    team["platform_id"], team["group_id"]
                )
                refreshed, _ = await self._refresh_team(team, members)
                await self._refresh_gifts(refreshed, reuse_today_claim=True)

    def _supercore_reward_schedule_times(self, day: str) -> tuple[list[str], list[str]]:
        """分别汇总当天可执行时刻和不受当天台账影响的配置时刻。"""
        settings = self.store.settings_snapshot()
        if not settings["supercore_rewards_enabled"]:
            return [], []
        usable_rows = self._usable_credential_rows()
        if not usable_rows:
            return [], []
        done_today = self.store.supercore_rewards_today(day)
        today_times: set[str] = set()
        configured_times: set[str] = set()
        for row in usable_rows:
            owner = str(row.get("owner_qq") or "").strip()
            if not owner:
                continue
            plat = self._owner_platform(owner)
            if (
                self.store.supercore_identity(plat, owner)["status"] == "unknown"
                and self.store.state.get("probes")
            ):
                probe_times = self.store.supercore_schedule_times()
                configured_times.update(probe_times)
                if not self.store.probe_attempted(owner, day):
                    today_times.update(probe_times)
            effective = self.store.effective_supercore_reward_schedules(plat, owner)
            owner_done = done_today.get(owner) or {}
            for task_id, slots in effective.items():
                configured_times.update(slots)
                if self._is_supercore_task_settled(owner, task_id, day):
                    continue
                existing = owner_done.get(task_id) or {}
                last_slot = existing.get("schedule_slot")
                if not last_slot and existing.get("retried_at_schedule"):
                    continue
                today_times.update(slot for slot in slots if not last_slot or slot > last_slot)
        return sorted(today_times), sorted(configured_times)
    def _owner_delivery_context(
        self, owner: str, row: dict[str, Any], routing: dict[str, dict[str, Any]]
    ) -> tuple[str | None, str | None, str]:
        """查找凭证所有者的通知群 (platform_id, group_id, notify_qq)。"""
        initiator = str(row.get("initiator_qq") or owner)
        route = routing.get(owner) or {}
        if route.get("claim_mode") in {"personal", "no_team"}:
            return (
                route.get("platform_id"), route.get("group_id"),
                str(route.get("notify_qq") or initiator),
            )
        team_id_str = (
            str(row["team_id"]) if row.get("team_id") is not None else None
        )
        if team_id_str is not None:
            for team in self.store.teams():
                if (
                    team.get("server_team_id") is not None
                    and str(team.get("server_team_id")) == team_id_str
                    and self.store.is_bound(team["platform_id"], team["group_id"])
                ):
                    mate = next(
                        (
                            item
                            for item in (team.get("activity_members") or {}).values()
                            if item.get("uid") == owner
                        ),
                        None,
                    )
                    notify_qq = str(
                        (mate or {}).get("reminder_qq") or initiator or owner
                    )
                    return str(team["platform_id"]), str(team["group_id"]), notify_qq
        route = routing.get(owner) or {}
        if route.get("platform_id") and route.get("group_id"):
            return (
                str(route["platform_id"]),
                str(route["group_id"]),
                str(route.get("notify_qq") or initiator or owner),
            )
        return None, None, initiator

    @_onebot_query_batch
    @claim_batch
    async def _run_supercore_rewards(self) -> None:
        """独立执行到点的超核专属奖励，不依赖每日签到结果。"""
        now_dt = timeutil.now()
        settings = self._activity_settings(now_dt)
        if not settings["supercore_rewards_enabled"] or not self._activity_active(now_dt, settings):
            return
        default_times = self.store.supercore_schedule_times()
        if any(slot <= now_dt.strftime("%H:%M") for slot in default_times):
            await self._probe_unknown_credentials_for_today(timeutil.today(now_dt))
        usable_rows = self._usable_credential_rows()
        if not usable_rows:
            return
        today = timeutil.today(now_dt)
        current_hhmm = now_dt.strftime("%H:%M")
        pending = self.store.supercore_rewards_today(today)
        routing = await self._resolve_credential_routing(usable_rows)
        for row in usable_rows:
            owner = str(row.get("owner_qq") or "").strip()
            if not owner:
                continue
            if (routing.get(owner) or {}).get("claim_mode") not in {"team", "personal", "no_team"}:
                for task_id, entry in (pending.get(owner) or {}).items():
                    key = (today, owner, task_id)
                    if entry.get("status") == "pending" and key not in self._supercore_inflight:
                        self._supercore_recovery_attempted.add(key)
                continue
            plat, group_id, notify_qq = self._owner_delivery_context(
                owner, row, routing
            )
            check_plat = plat or self._owner_platform(owner)
            effective = self.store.effective_supercore_reward_schedules(
                check_plat, owner
            )
            # 延迟唤醒只补本次最近的到点时刻，不在一次运行中连发多个历史时刻。
            task_order = {
                task["id"]: idx for idx, task in enumerate(SUPERCORE_REWARD_TASKS)
            }
            due_tasks = sorted(
                (
                    (max(due), task["id"])
                    for task in SUPERCORE_REWARD_TASKS
                    if (due := [slot for slot in effective[task["id"]] if slot <= current_hhmm])
                ),
                key=lambda item: (item[0], task_order[item[1]]),
            )
            touched_slots: list[str] = []
            for schedule_slot, task_id in due_tasks:
                # 执行前再次检查身份：若前一项刚被判为 non_supercore，立即停止后续任务
                if (
                    self.store.supercore_identity(check_plat, owner)["status"]
                    == "non_supercore"
                ):
                    break
                inflight_key = (today, owner, task_id)
                if (
                    (pending.get(owner, {}).get(task_id) or {}).get("status") == "pending"
                    and inflight_key not in self._supercore_inflight
                ):
                    self._supercore_recovery_attempted.add(inflight_key)
                if self._is_supercore_task_settled(owner, task_id, today):
                    continue
                if not self.store.begin_supercore_reward(
                    owner, task_id, day=today, retry_unsettled=True, schedule_slot=schedule_slot,
                    retry_partial=task_id in {"login_streak_reward", "spend_streak_reward"},
                    recover_pending=True,
                ):
                    continue
                if schedule_slot not in touched_slots:
                    touched_slots.append(schedule_slot)
                self._supercore_inflight.add(inflight_key)
                try:
                    result = await self.activity.claim_one_owner(
                        owner, tasks=[task_id], claim_guard=self._require_auto_claim_scope,
                    )
                except asyncio.CancelledError:
                    self._supercore_recovery_attempted.discard(inflight_key)
                    raise
                except ActivityError as error:
                    self.store.finish_supercore_reward(
                        owner, task_id, "failed", day=today
                    )
                    logger.info(
                        "[超核签到] 超核奖励领取失败 owner=%s task=%s code=%s",
                        owner,
                        task_id,
                        error.code,
                    )
                    continue
                finally:
                    self._supercore_inflight.discard(inflight_key)
                task_rows = result.get("tasks") or []
                status = str(
                    (task_rows[0] if task_rows else result).get("status")
                    or "failed"
                )
                self.store.finish_supercore_reward(
                    owner, task_id, status, day=today
                )
                if status not in {"already", "ineligible", "not_logged_in"}:
                    logger.info(
                        "[超核签到] 超核奖励领取 owner=%s task=%s status=%s",
                        owner,
                        task_id,
                        status,
                    )
                if status == "not_supercore":
                    if plat and group_id:
                        await self._notify_supercore_reward_failure(
                            owner,
                            notify_qq,
                            task_id,
                            "not_supercore",
                            plat,
                            group_id,
                            today,
                            now_dt,
                        )
                    break
                if status == "invalid_credential":
                    if plat and group_id:
                        await self._notify_personal_failure(
                            owner,
                            notify_qq,
                            "invalid_credential",
                            plat,
                            group_id,
                            today,
                            now_dt=now_dt,
                        )
            if plat and group_id and touched_slots:
                owner_entries = (
                    self.store.supercore_rewards_today(today).get(owner) or {}
                )
                for slot_key in touched_slots:
                    items = [
                        (task["id"], str(entry.get("status") or ""))
                        for task in SUPERCORE_REWARD_TASKS
                        if isinstance((entry := owner_entries.get(task["id"])), dict)
                        and str(entry.get("schedule_slot") or "") == slot_key
                        and str(entry.get("status") or "") in SUPERCORE_SLOT_FAILURE_STATUSES
                    ]
                    if items:
                        await self._notify_supercore_slot_failures(
                            owner,
                            notify_qq,
                            slot_key,
                            items,
                            plat,
                            group_id,
                            today,
                            now_dt,
                        )

    async def _resolve_supercore_failure_group(
        self,
        owner: str,
        notify_qq: str,
        platform_id: str,
        group_id: str,
        now_dt: datetime,
    ) -> str | None:
        if not self.store.is_bound(platform_id, group_id):
            return None
        if not self._notify_enabled("supercore_failure", platform_id, group_id, notify_qq):
            # 登记群关闭不能阻止同 Bot 下其他已订阅群接收。
            fallback_group = None
            for team in self.store.teams():
                if str(team.get("platform_id")) != platform_id or str(team.get("group_id")) != group_id:
                    continue
                if not any(str(mate.get("uid") or "") == owner
                           for mate in (team.get("activity_members") or {}).values()):
                    continue
                queue = self._reminder_queue(team)
                for candidate in self._subscription_groups(team, queue, exclude=group_id):
                    if not self._notify_enabled("supercore_failure", platform_id, candidate, notify_qq):
                        continue
                    if not self._group_mention_filter(team, queue, candidate, now_dt)(notify_qq):
                        continue
                    members = await self._cached_group_members(platform_id, candidate)
                    self_id = await self._cached_self_id(platform_id)
                    present = {str(item.get("user_id")) for item in members or []}
                    if self_id and self_id in present and notify_qq in present:
                        fallback_group = candidate
                        break
                if fallback_group:
                    break
            if fallback_group is None:
                return None
            group_id = fallback_group
        notify_prefs = self.store.user_settings(platform_id, notify_qq)
        owner_prefs = self.store.user_settings(platform_id, owner)
        effective_prefs = (
            notify_prefs
            if (
                notify_prefs.get("reminder_windows")
                or notify_prefs.get("workday_dnd")
            )
            else owner_prefs
        )
        if not timeutil.can_mention_member(now_dt, effective_prefs):
            return None
        return group_id

    async def _notify_supercore_slot_failures(
        self,
        owner: str,
        notify_qq: str,
        schedule_slot: str,
        items: list[tuple[str, str]],
        platform_id: str,
        group_id: str,
        today: str,
        now_dt: datetime,
    ) -> None:
        """同一 owner 同一时刻的超核专属奖励未完成项合并为一条消息，按 (day, owner, schedule_slot) 去重。"""
        if not items:
            return
        target_group = await self._resolve_supercore_failure_group(
            owner, notify_qq, platform_id, group_id, now_dt
        )
        if target_group is None:
            return
        notice_key = f"supercore:slot:{schedule_slot or 'default'}"
        if self.store.notice_sent(owner, notice_key, day=today):
            return
        text = _format_supercore_slot_failure_text(
            items,
            channel_appid_rejected=self._channel_appid_rejection_active(owner, today),
        )
        umo = f"{platform_id}:GroupMessage:{target_group}"
        sent = await self._send_chain(
            umo, [Comp.At(qq=notify_qq), Comp.Plain(f" {text}")]
        )
        if sent:
            self.store.mark_notice_sent(owner, notice_key, day=today)

    async def _notify_supercore_reward_failure(
        self,
        owner: str,
        notify_qq: str,
        task_id: str,
        status: str,
        platform_id: str,
        group_id: str,
        today: str,
        now_dt: datetime,
    ) -> None:
        """超核专属奖励特殊状态反馈（not_supercore / invalid_credential / 单项兼容）。"""
        if status == "invalid_credential":
            if not self.store.is_bound(platform_id, group_id):
                return
            await self._notify_personal_failure(
                owner,
                notify_qq,
                "invalid_credential",
                platform_id,
                group_id,
                today,
                now_dt=now_dt,
            )
            return
        if status in SUPERCORE_SLOT_FAILURE_STATUSES:
            await self._notify_supercore_slot_failures(
                owner,
                notify_qq,
                "default",
                [(task_id, status)],
                platform_id,
                group_id,
                today,
                now_dt,
            )
            return
        target_group = await self._resolve_supercore_failure_group(
            owner, notify_qq, platform_id, group_id, now_dt
        )
        if target_group is None:
            return
        notice_key = "supercore:not_supercore"
        if self.store.notice_sent(owner, notice_key, day=today):
            return
        label = SUPERCORE_REWARD_LABELS.get(task_id, task_id)
        text = f"你的账号不是超核玩家，超核专属奖励（{label}）无法领取，已暂停你的超核奖励定时领取。"
        umo = f"{platform_id}:GroupMessage:{target_group}"
        sent = await self._send_chain(
            umo, [Comp.At(qq=notify_qq), Comp.Plain(f" {text}")]
        )
        if sent:
            self.store.mark_notice_sent(owner, notice_key, day=today)
    async def _run_month_end_reset(self) -> None:
        now_dt = timeutil.now()
        settings = self._activity_settings(now_dt)
        value = settings.get("month_end_reset_time") or ""
        parsed = timeutil.parse_hhmm(value)
        if parsed is None:
            return
        _, end = timeutil.month_bounds(now_dt)
        target = end.replace(hour=parsed[0], minute=parsed[1])
        if now_dt.date() != target.date() or now_dt < target:
            return
        start = timeutil.parse_datetime(settings.get("activity_start") or "")
        if start and start > now_dt:
            return
        self.store.retire_activity_teams()
        self.store.clear_activity_url()
        logger.info("[超核签到] 月末已解散本期小队并清空活动 URL")

    async def _check_credentials(self, *, force: bool = False) -> dict[str, Any]:
        if self._credential_check_lock.locked():
            raise ActivityError("check_busy")
        async with self._credential_check_lock:
            settings = self.store.settings_snapshot()
            flow_map = settings.get("activity_flow_map") or {}
            if not (
                str(settings.get("activity_url") or "").strip()
                and settings.get("act_id")
                and flow_map.get("team_info")
            ):
                raise ActivityError("not_configured")
            rows = self.credentials.rows() if force else self._usable_credential_rows()
            result = {"total": len(rows), "valid": 0, "invalid": 0, "failed": 0}
            for row in rows:
                owner = str(row["owner_qq"])
                try:
                    checked = await self.activity.check_credential(owner, force=force)
                    result["valid" if checked else "failed"] += 1
                except ActivityError as error:
                    result["invalid" if error.code == "invalid_credential" else "failed"] += 1
                    logger.info(
                        "[超核签到] credential_check owner=%s success=false code=%s",
                        owner, error.code,
                    )
                except Exception as error:  # noqa: BLE001 - 单个失败不应中断整批
                    result["failed"] += 1
                    logger.warning(
                        "[超核签到] credential_check owner=%s success=false error=%s",
                        owner, type(error).__name__,
                    )
            return {
                **result,
                "message": (
                    f"凭证检测完成：共 {result['total']} 份，有效 {result['valid']} 份，"
                    f"失效 {result['invalid']} 份，检测失败 {result['failed']} 份。"
                    "检测失败不改变凭证有效状态。"
                ),
            }

    async def _run_credential_check(self) -> None:
        """定时巡检仍只读取当前可用凭证，与手动检测互斥。"""
        try:
            await self._check_credentials()
        except (ActivityError, CredentialError) as error:
            logger.info("[超核签到] credential_check skipped=%s", type(error).__name__)

    async def _run_activity_link_check(self) -> None:
        """链接为空时私聊 Bot 管理员，避免月末清空后无人察觉。

        不能加 `_activity_active()` 门禁：本任务本身就是用来处理链接缺失的。
        """
        if (self.store.settings_snapshot().get("activity_url") or "").strip():
            return
        await self._notify_admins_missing_activity_url()

    def _admin_ids(self) -> list[str]:
        """读取 AstrBot 全局 admins_id；不要传 umo，否则拿到的是会话级配置。"""
        try:
            config = self.context.get_config()
            admins = config.get("admins_id") or []
        except Exception:
            logger.info("[超核签到] admin_lookup success=false")
            return []
        if not isinstance(admins, list):
            return []
        # 私聊目标必须是 QQ 号；AstrBot 默认的 "astrbot" 之类占位 ID 不发送。
        return [str(item).strip() for item in admins if str(item).strip().isdigit()]

    async def _notify_admins_missing_activity_url(self) -> None:
        if not self._notify_enabled("link_missing"):
            return
        admins = self._admin_ids()
        if not admins:
            logger.info("[超核签到] link_check_admins success=false")
            return
        settings = self.store.settings_snapshot()
        card = reminder.compose_link_missing_card(
            settings=settings,
            command_hint=self._cmd("", "设置链接 <活动链接>"),
            reset_time=settings.get("month_end_reset_time") or "",
        )
        rendered = await self._render_card(card)
        chain: list[Any] = []
        if rendered:
            chain.append(
                Comp.Image.fromURL(rendered)
                if rendered.startswith("http")
                else Comp.Image.fromFileSystem(rendered)
            )
        else:
            chain.append(Comp.Plain(self._link_missing_text(settings)))
        # 只用已绑定群所在的 Bot，且只发给该 Bot 的好友；好友列表读不到时整实例跳过，
        # 不靠“试发一次”探测目标（主动投递 fail-closed）。
        bound_platforms = {
            item["platform_id"] for item in settings.get("bindings", [])
        } & set(self._platforms())
        sent = False
        for platform_id in sorted(bound_platforms):
            friends = await friend_ids(self.context, platform_id)
            if friends is None:
                logger.info(
                    "[超核签到] link_check_skipped platform=%s reason=target_existence_unknown",
                    platform_id,
                )
                continue
            for admin in admins:
                if admin not in friends:
                    logger.info(
                        "[超核签到] link_check_skipped platform=%s admin=%s reason=friend_relationship_missing",
                        platform_id,
                        admin,
                    )
                    continue
                if await self._send_chain(
                    f"{platform_id}:FriendMessage:{admin}", list(chain)
                ):
                    sent = True
        if not sent:
            logger.info("[超核签到] link_check_delivery success=false")

    def _link_missing_text(self, settings: dict[str, Any]) -> str:
        detail = "本期超核活动链接尚未设置，提醒、自动签到与奖励领取都不会执行。"
        reset_time = settings.get("month_end_reset_time") or ""
        if reset_time:
            detail += f"每月最后一天 {reset_time} 会自动删除小队登记并清空活动链接，不影响游戏内队伍。"
        return (
            "【超核签到】活动链接待设置\n"
            f"{detail}\n"
            f"发送「{self._cmd('', '设置链接 <活动链接>')}」即可恢复，"
            "也可以在插件管理页面填写。"
        )

    async def _run_baseline(self) -> None:
        """Record 00:00 daily points baseline via team_points for each bound team."""
        now_dt = timeutil.now()
        if (now_dt.hour, now_dt.minute) == (23, 59):
            target = timeutil.next_fire(now_dt, ["00:00"])
            if target is not None:
                delay = (target - now_dt).total_seconds()
                if 0 < delay <= 60:
                    await asyncio.sleep(delay + 0.05)
                    now_dt = timeutil.now()
            if (now_dt.hour, now_dt.minute) == (23, 59):
                return
        settings = self._activity_settings(now_dt)
        if not self._activity_active(now_dt, settings):
            return
        for team in self.store.teams():
            if (
                team.get("server_team_id") is None
                or not self.store.is_bound(team["platform_id"], team["group_id"])
            ):
                continue
            try:
                await self.activity.refresh_baseline(team["team_id"])
            except (ActivityError, TeamError) as error:
                code = (
                    error.code if isinstance(error, ActivityError) else "team_conflict"
                )
                logger.info("[超核签到] 积分基准读取失败 code=%s", code)

    async def _remind_team(
        self,
        team: dict[str, Any],
        members: list[dict[str, Any]] | None,
        self_id: str | None,
        now_dt: datetime,
        settings: dict[str, Any],
    ) -> None:
        lock = self._reminder_locks.setdefault(team["team_id"], asyncio.Lock())
        async with lock:
            current = self.store.get_team(team["team_id"])
            if current is not None and current["umo"] == team["umo"]:
                await self._send_team_reminder(
                    current, members, self_id, now_dt, settings
                )

    @staticmethod
    def _append_text(chain: list[Any], text: str) -> None:
        if not text:
            return
        if chain and isinstance(chain[-1], Comp.Plain):
            chain[-1].text += text
        else:
            chain.append(Comp.Plain(text))

    @staticmethod
    def _reminder_queue(team: dict[str, Any]) -> set[str]:
        """已对应且未主动退出提醒队列的 QQ。"""
        return reminder.reminder_queue(team)

    @staticmethod
    def _pending_qqs(rows: list[dict[str, Any]]) -> list[str]:
        """今日未签的 QQ；是否 @ 由订阅关系与个人时段决定，不在这里筛。"""
        return [
            str(row["qq"])
            for row in rows
            if row.get("qq") and row.get("checkin_status") == "pending"
        ]

    def _group_mention_filter(
        self,
        team: dict[str, Any],
        queue: set[str],
        group_id: str,
        now_dt: datetime,
        *,
        respect_windows: bool = True,
    ) -> Callable[[str], bool]:
        """某群里可以 @ 的 QQ：在提醒队列、当前可 @、且订阅了这个群。

        与状态卡片的未 @ 原因标签共用 `reminder.mention_skip_reason`，
        凭证失效提示不受个人提醒时段限制（#34），调用方传 `respect_windows=False`。
        """
        platform_id = str(team["platform_id"])

        def allow(qq: str) -> bool:
            target = str(qq or "")
            if not target:
                return False
            return not reminder.mention_skip_reason(
                team,
                target,
                now_dt=now_dt,
                group_id=group_id,
                queue=queue,
                user_prefs=self.store.user_settings(platform_id, target),
                respect_windows=respect_windows,
            )

        return allow

    def _subscription_groups(
        self, team: dict[str, Any], queue: set[str], *, exclude: str
    ) -> list[str]:
        """登记群以外的订阅群，只保留同一 Bot 下仍然绑定的群。"""
        platform_id = str(team["platform_id"])
        bound = {
            str(item["group_id"])
            for item in self.store.settings_snapshot().get("bindings") or []
            if str(item["platform_id"]) == platform_id
        }
        groups: list[str] = []
        for qq in sorted(queue):
            stored = self.store.notify_groups(platform_id, qq)
            for item in notify.subscribed_groups(team, qq, stored):
                group_id = item["group_id"]
                if item["platform_id"] != platform_id or group_id == exclude:
                    continue
                if group_id in bound and group_id not in groups:
                    groups.append(group_id)
        return groups

    def _reward_notice_targets(
        self,
        *,
        team: dict[str, Any],
        day: dict[str, Any],
        points: int,
        today: str,
        now_dt: datetime,
        present_ids: set[str],
        allow_mention: Callable[[str], bool],
    ) -> tuple[list[tuple[str, str, list[str]]], list[tuple[str, str, list[str]]]]:
        """按档位汇总「已代领回执」与「待领取催促」，只保留 allow_mention 通过的人。"""
        if team.get("server_team_id") is None:
            return [], []
        sent_rewards = day.get("reward_notices_sent") or {}
        auto_claimed = day.get("auto_claimed") or {}
        auto_claimed_sent = day.get("auto_claimed_sent") or {}
        eligible_by_tier: dict[str, list[str]] = {}
        claimed_by_tier: dict[str, list[str]] = {}
        for member_id, mate in team.get("activity_members", {}).items():
            qq = mate.get("reminder_qq")
            if not qq or qq not in present_ids or not allow_mention(qq):
                continue
            record = self.credentials.usable(mate["uid"])
            state = team.get("gift_states", {}).get(member_id, {})
            if (
                not record
                or str(record.get("team_id")) != team["server_team_id"]
                or record["revision"] != state.get("credential_revision")
                or str(state.get("checked_at", ""))[:10] != today
            ):
                continue
            if (
                now_dt.day >= 8
                and state.get("status") == "pending"
                and qq not in (sent_rewards.get("gift") or [])
            ):
                q_list = eligible_by_tier.setdefault("gift", [])
                if qq not in q_list:
                    q_list.append(qq)
            for tier in rewards.TIER_VALUES:
                tier_key = str(tier)
                if (
                    points >= tier
                    and state.get("rewards", {}).get(tier_key) == "unclaimed"
                    and qq not in (sent_rewards.get(tier_key) or [])
                ):
                    q_list = eligible_by_tier.setdefault(tier_key, [])
                    if qq not in q_list:
                        q_list.append(qq)
        # 代领回执独立成一行：这些成员的状态已经是 claimed，不会进上面的催促列表。
        all_claimed_by_tier: dict[str, set[str]] = {}
        for tier_key, qqs in auto_claimed.items():
            pending_qqs = [
                qq
                for qq in qqs
                if qq in present_ids
                and allow_mention(qq)
                and qq not in (auto_claimed_sent.get(str(tier_key)) or [])
            ]
            if pending_qqs:
                claimed_by_tier[str(tier_key)] = pending_qqs
            # 互斥用全量记录：已经代领过的人，无论回执是否已发，
            # 都不该再被催「请前往活动页领取」。
            all_claimed_by_tier[str(tier_key)] = {str(qq) for qq in qqs}
        tier_defs = [
            ("gift", "小队成行礼"),
            *((str(tier), f"{tier} 分档奖励") for tier in rewards.TIER_VALUES),
        ]
        auto_claimed_notices: list[tuple[str, str, list[str]]] = []
        reward_notices: list[tuple[str, str, list[str]]] = []
        for tier_key, tier_label in tier_defs:
            qqs = claimed_by_tier.get(tier_key)
            if qqs:
                auto_claimed_notices.append((tier_key, tier_label, qqs))
        for tier_key, tier_label in tier_defs:
            qqs = eligible_by_tier.get(tier_key)
            if not qqs:
                continue
            # 同一时刻里「已代为领取」与「请前往领取」对同一人互斥，
            # 后者会让回执变成误导。
            already_claimed = all_claimed_by_tier.get(tier_key) or set()
            remaining = [qq for qq in qqs if str(qq) not in already_claimed]
            if remaining:
                reward_notices.append((tier_key, tier_label, remaining))
        return reward_notices, auto_claimed_notices

    def _invalid_owner_targets(
        self,
        team: dict[str, Any],
        invalid_owners: list[str],
        present_ids: set[str],
        allow_mention: Callable[[str], bool],
    ) -> list[str]:
        targets: list[str] = []
        for owner_id in invalid_owners:
            mate = next(
                (
                    item
                    for item in team.get("activity_members", {}).values()
                    if item.get("uid") == owner_id
                ),
                None,
            )
            record = None
            try:
                record = self.credentials.get(owner_id)
            except CredentialError:
                record = None
            qq = (
                (mate or {}).get("reminder_qq")
                or (record or {}).get("initiator_qq")
                or owner_id
            )
            target = str(qq or "")
            if (
                target
                and target not in targets
                and target in present_ids
                and allow_mention(target)
            ):
                targets.append(target)
        return targets

    async def _send_team_reminder(self, team, members, self_id, now_dt, settings) -> None:
        if team.get("notifications_enabled") is False:
            return
        if not self.store.is_bound(team["platform_id"], team["group_id"]):
            return
        ok, _, reason = membership_check(members, self_id, team)
        if not ok:
            logger.info("[超核签到] stage=reminder_preflight reason=%s", reason)
            return
        today = timeutil.today(now_dt)
        # The member list belongs to this registration, not a refreshed route.
        team_id, registered_umo = team["team_id"], team["umo"]
        if team.get("server_team_id") is not None:
            team, _ = await self._refresh_team(
                team, members, slot=now_dt.isoformat(timespec="minutes")
            )
            if team["umo"] != registered_umo:
                return
            team = await self._refresh_gifts(team, reuse_today_claim=True)
        if (
            team["umo"] != registered_umo
            or not self.store.team_route_matches(team_id, registered_umo)
        ):
            return
        recovered = [owner for owner in team.get("pending_invalid_owners") or []
                     if self.credentials.usable(owner) is not None]
        if recovered:
            self.store.acknowledge_invalid_owners(team["team_id"], recovered)
            team = self.store.get_team(team["team_id"]) or team
        day = self.store.day_record(team["team_id"], today)
        baseline, baseline_early = self.store.baseline_for_day(team["team_id"], today)
        rows = reminder.member_rows(
            team, day["done"], today=today,
            credential_owners=self._credential_owners(team),
            usable_credential_owners=self._usable_credential_owners(team),
            baseline=baseline, points_dropped=set(day.get("points_dropped") or []),
        )
        queue = self._reminder_queue(team)
        points = self.store.points(team) or 0
        sent_tiers = {int(v) for v in (team.get("tier_congrats_sent") or [])
                      if str(v).isdigit() and int(v) in rewards.TIER_VALUES}
        crossed = [tier for tier in rewards.TIER_VALUES if points >= tier and tier not in sent_tiers]
        platform_id, group_id = str(team["platform_id"]), str(team["group_id"])
        if crossed and self._notify_enabled("tier_congrats", platform_id, group_id):
            await self._send_tier_congrats(
                team=team, members=members,
                present_ids={str(item.get("user_id")) for item in members or []},
                now_dt=now_dt, today=today, rows=rows, points=points,
                crossed_tiers=crossed, settings=settings,
            )
            team = self.store.get_team(team_id)
            if team is None or team["umo"] != registered_umo:
                return
        if not self._notify_enabled("checkin", platform_id, group_id):
            # 过期的签到提醒不补发；其他类型各自控制记账。
            self.store.mark_reminder_sent(team["team_id"], today)
        await self._deliver_team_reminder_group(
            team, group_id, members or [], rows, queue, points, today, now_dt,
            settings, baseline_early, registered=True,
        )
        await self._send_subscription_reminders(
            team=team, rows=rows, queue=queue, points=points, today=today,
            now_dt=now_dt, settings=settings, baseline_early=baseline_early,
        )

    async def _deliver_team_reminder_group(
        self, team, group_id, members, rows, queue, points, today, now_dt,
        settings, baseline_early, *, registered,
    ) -> None:
        async with self._invalid_notice_lock:
            await self._deliver_team_reminder_group_locked(
                team, group_id, members, rows, queue, points, today, now_dt,
                settings, baseline_early, registered=registered,
            )

    async def _deliver_team_reminder_group_locked(
        self, team, group_id, members, rows, queue, points, today, now_dt,
        settings, baseline_early, *, registered,
    ) -> None:
        """登记群和订阅群共用段落过滤、发送和记账，避免三者的条件漂移。"""
        if (team.get("notifications_enabled") is False
                or not self.store.team_route_matches(team["team_id"], team["umo"])):
            return
        platform_id = str(team["platform_id"])
        day = self.store.day_record(team["team_id"], today)
        ready = formation.ready(team)
        current = self.store.get_team(team["team_id"]) or team
        present = {str(item.get("user_id")) for item in members}
        allow = self._group_mention_filter(team, queue, group_id, now_dt)
        allow_invalid = self._group_mention_filter(
            team, queue, group_id, now_dt, respect_windows=False
        )
        pending = [qq for qq in self._pending_qqs(rows) if qq in present]
        queued = [qq for qq in pending if qq in queue]
        here_pending = [qq for qq in queued if allow(qq)]
        all_done = bool(rows) and all(row["done"] for row in rows)
        goal = int(team.get("goal_points") or 100)
        goal_reached = points >= goal
        reward_rows, claimed_rows = self._reward_notice_targets(
            team=team, day=day, points=points, today=today, now_dt=now_dt,
            present_ids=present, allow_mention=allow,
        ) if ready else ([], [])

        def filter_rows(kind, entries):
            return [(key, label, targets) for key, label, qqs in entries
                    if (targets := [qq for qq in qqs
                                    if self._notify_enabled(kind, platform_id, group_id, qq)])]

        reward_rows = filter_rows("rewards", reward_rows)
        claimed_rows = filter_rows("auto_claimed", claimed_rows)
        invalid = {}
        for owner in current.get("pending_invalid_owners") or []:
            targets = self._invalid_owner_targets(team, [owner], present, allow_invalid)
            if targets and self._notify_enabled("invalid_credential", platform_id, group_id, targets[0]):
                invalid[owner] = targets[0]

        # 各段只在业务前提满足时收集，群/个人门禁已在这里或 filter_rows 中应用。
        sections: list[tuple[str, list[Any]]] = []
        if ready and self._notify_enabled("checkin", platform_id, group_id) and not goal_reached and not all_done and not day["all_done_sent"]:
            if here_pending:
                fragment: list[Any] = [Comp.Plain("今天尚未签到：")]
                fragment.extend(Comp.At(qq=qq) for qq in here_pending)
                if registered:
                    fragment.append(Comp.Plain("\n完成后发送 " + self._cmd(team["umo"], "已签") + " 刷新状态。"))
                sections.append(("checkin", fragment))
            elif registered and queued:
                mentionable = any(self._can_mention(platform_id, qq, now_dt) for qq in queued)
                reason = "已改为在其他通知群提醒，本群不 @" if mentionable else "当前不在他们的可提醒时段内，暂不 @"
                sections.append(("checkin", [Comp.Plain(
                    f"今天仍有队员尚未签到（{reason}），完成后发送 "
                    + self._cmd(team["umo"], "已签") + " 刷新状态。"
                )]))
        if ready and registered and all_done and not goal_reached and not day["all_done_sent"] and self._notify_enabled("all_done", platform_id, group_id):
            sections.append(("all_done", [Comp.Plain("今日全员已签，今天不再催签。")]))
        for kind, entries in (("auto_claimed", claimed_rows), ("rewards", reward_rows)):
            for _, label, qqs in entries:
                fragment = [Comp.At(qq=qq) for qq in qqs]
                text = f" {label}已代为领取。" if kind == "auto_claimed" else f" {label}已满足条件且尚未领取，请前往活动页领取。"
                fragment.append(Comp.Plain(text))
                sections.append((kind, fragment))
        if invalid:
            fragment = [Comp.Plain(f"活动凭证已失效。{self._login_prompt(team['umo'], relogin=True)}凭证所有者：")]
            fragment.extend(Comp.At(qq=qq) for qq in dict.fromkeys(invalid.values()))
            sections.append(("invalid_credential", fragment))

        checkin_enabled = ready and self._notify_enabled("checkin", platform_id, group_id)
        if registered:
            include_card = (checkin_enabled and not day["all_done_sent"] and not goal_reached
                            and not (pending and not queued)
                            and (not all_done or self._notify_enabled("all_done", platform_id, group_id)))
        else:
            include_card = checkin_enabled and bool(sections) and any(
                notify.wants_card(qq=qq, stored_lookup=lambda q: self.store.user_settings(platform_id, q))
                for qq in queue if allow(qq)
            )
        card_url = None
        if include_card:
            labels = self._member_labels(members)
            if not registered:
                labels = self._member_labels(await self._mapping_candidates(team) or members)
            card_url = await self._render_card(reminder.compose_status_card(
                team=team, now=now_dt, rows=rows, points=points, settings=settings,
                notes=[], baseline_early=baseline_early, member_labels=labels,
                group_id=group_id, queue=queue,
                user_prefs=lambda q: self.store.user_settings(platform_id, q),
                supercore_rewards_today=self._supercore_rewards_summary_today(today),
            ))
        if not sections and not card_url:
            return
        chain: list[Any] = [Comp.Plain(f"{reminder.REMINDER_MARKER}{team.get('name') or '小队'}")]
        if goal_reached and (reward_rows or claimed_rows):
            self._append_text(chain, f"\n已达成本月奖励目标（{goal} 分）")
        for _, fragment in sections:
            self._append_text(chain, "\n")
            chain.extend(fragment)
        if card_url:
            self._append_text(chain, "\n")
            chain.append(Comp.Image.fromURL(card_url) if card_url.startswith("http") else Comp.Image.fromFileSystem(card_url))
        activity_url = (settings.get("activity_url") or "").strip()
        if activity_url and (card_url or not registered or reward_rows or claimed_rows):
            chain.append(Comp.Plain("\n" + activity_url))
        umo = team["umo"] if registered else f"{platform_id}:GroupMessage:{group_id}"
        if not self.store.team_route_matches(team["team_id"], team["umo"]):
            return
        if not await self._send_chain(umo, chain):
            return
        kinds = {kind for kind, _ in sections}
        if registered:
            self.store.mark_reminder_sent(team["team_id"], today)
        if "rewards" in kinds:
            self.store.mark_reward_notices_sent(team["team_id"], {key: qqs for key, _, qqs in reward_rows}, today)
        if "auto_claimed" in kinds:
            self.store.mark_auto_claimed_sent(team["team_id"], {key: qqs for key, _, qqs in claimed_rows}, today)
        if "all_done" in kinds:
            self.store.mark_all_done_sent(team["team_id"])
        if "invalid_credential" in kinds:
            self.store.acknowledge_invalid_owners(team["team_id"], list(invalid))

    async def _send_subscription_reminders(
        self, *, team, rows, queue, points, today, now_dt, settings,
        baseline_early=False, **_unused,
    ) -> None:
        platform_id = str(team["platform_id"])
        for group_id in self._subscription_groups(team, queue, exclude=str(team["group_id"])):
            if not self.store.team_route_matches(team["team_id"], team["umo"]):
                return
            members = await self._cached_group_members(platform_id, group_id)
            if members is None:
                continue
            self_id = await self._cached_self_id(platform_id)
            if not self_id or self_id not in {str(item.get("user_id")) for item in members}:
                continue
            await self._deliver_team_reminder_group(
                team, group_id, members, rows, queue, points, today, now_dt,
                settings, baseline_early, registered=False,
            )

    async def _send_tier_congrats(
        self,
        *,
        team: dict[str, Any],
        members: list[dict[str, Any]] | None,
        present_ids: set[str],
        now_dt: datetime,
        today: str,
        rows: list[dict[str, Any]],
        points: int,
        crossed_tiers: list[int],
        settings: dict[str, Any],
    ) -> None:
        if not formation.ready(team):
            return
        if team.get("notifications_enabled") is False:
            return
        platform_id = str(team["platform_id"])
        group_id = str(team["group_id"])
        if not self._notify_enabled("tier_congrats", platform_id, group_id):
            return
        queue = self._reminder_queue(team)
        allow_here = self._group_mention_filter(team, queue, group_id, now_dt)
        notify_rewards = self._notify_enabled("rewards", platform_id, group_id)
        unconfirmed: list[str] = []
        tier_unconfirmed: dict[str, list[str]] = {}
        if notify_rewards:
            if team.get("server_team_id") is not None:
                for member_id in team.get("activity_order", []):
                    mate = team.get("activity_members", {}).get(member_id, {})
                    qq = mate.get("reminder_qq")
                    if (
                        not qq
                        or qq not in present_ids
                        or qq not in queue
                        or not allow_here(qq)
                        or not self._notify_enabled("rewards", platform_id, group_id, qq)
                    ):
                        continue
                    state = team.get("gift_states", {}).get(member_id, {})
                    claims = state.get("rewards") or {}
                    for tier in crossed_tiers:
                        if claims.get(str(tier)) != "claimed":
                            t_list = tier_unconfirmed.setdefault(str(tier), [])
                            if qq not in t_list:
                                t_list.append(qq)
                            if qq not in unconfirmed:
                                unconfirmed.append(qq)
            else:
                for qq in team.get("members", []):
                    if (qq in present_ids and qq not in unconfirmed and allow_here(qq)
                            and self._notify_enabled("rewards", platform_id, group_id, qq)):
                        unconfirmed.append(qq)
                for tier in crossed_tiers:
                    tier_unconfirmed[str(tier)] = list(unconfirmed)
        card_url = await self._render_card(
            reminder.compose_tier_congrats_card(
                team=team,
                now=now_dt,
                rows=rows,
                member_labels=self._member_labels(members),
                points=points,
                crossed_tiers=crossed_tiers,
                settings=settings,
            )
        )
        crossed_label = " / ".join(str(t) for t in crossed_tiers)
        chain: list[Any] = [
            Comp.Plain(
                f"{reminder.REMINDER_MARKER}恭喜 {team.get('name') or '小队'} 达成 {crossed_label} 分档！"
            )
        ]
        if unconfirmed:
            chain.append(Comp.Plain("\n请尚未领取该档奖励的队员前往活动页领取："))
            chain.extend(Comp.At(qq=qq) for qq in unconfirmed)
        self._append_text(chain, "\n")
        if card_url:
            chain.append(
                Comp.Image.fromURL(card_url)
                if card_url.startswith("http")
                else Comp.Image.fromFileSystem(card_url)
            )
        activity_url = (settings.get("activity_url") or "").strip()
        if activity_url:
            chain.append(Comp.Plain("\n" + activity_url))
        if not self.store.team_route_matches(team["team_id"], team["umo"]):
            return
        if await self._send_chain(team["umo"], chain):
            self.store.mark_tier_congrats_sent(team["team_id"], crossed_tiers)
            if tier_unconfirmed:
                self.store.mark_reward_notices_sent(
                    team["team_id"], tier_unconfirmed, today
                )
    # ---------------------------------------------------------------- 管理面板

    @staticmethod
    def _panel_denied():
        if not getattr(request, "username", None):
            return error_response("未登录 Dashboard", status_code=401)
        return None

    def _platforms(self):
        return {
            str(inst.meta().id): inst
            for inst in self.context.platform_manager.platform_insts
            if inst.meta().name == "aiocqhttp"
        }

    def _binding_rows(self):
        teams = self.store.teams()
        return [
            {
                **item,
                "team_count": sum(
                    team["platform_id"] == item["platform_id"] and team["group_id"] == item["group_id"]
                    for team in teams
                ),
            }
            for item in self.store.settings_snapshot()["bindings"]
        ]
    @staticmethod
    def _panel_refresh_requested() -> bool:
        return str(request.query.get("refresh", "")).lower() in {"true", "1"}

    async def _panel_group_members(
        self, platform_id: str, group_id: str
    ) -> list[dict[str, Any]] | None:
        return await self._panel_query_cache.get(
            self._onebot_query_key(platform_id, "get_group_member_list", group_id),
            lambda: group_members(self.context, platform_id, group_id),
            refresh=self._panel_refresh_requested(),
        )

    async def _panel_onebot_action(
        self, platform_id: str, action: str, group_id: str = ""
    ) -> Any:
        inst = self._platforms().get(platform_id)
        if inst is None:
            return None

        async def load():
            try:
                kwargs = {"group_id": int(group_id)} if group_id else {}
                data = await asyncio.wait_for(
                    inst.bot.call_action(action, **kwargs),
                    timeout=10 if action == "get_group_list" else 5,
                )
                if isinstance(data, dict) and "data" in data:
                    data = data["data"]
                expected = list if action == "get_group_list" else dict
                return data if isinstance(data, expected) else None
            except Exception:
                logger.debug("[超核签到] panel_onebot_failed action=%s", action)
                return None

        return await self._panel_query_cache.get(
            self._onebot_query_key(platform_id, action, group_id), load,
            ttl=300, refresh=self._panel_refresh_requested(),
        )

    async def _group_names(self, pairs: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
        """面板共用群列表；未拿到群名的群再查询详情。"""
        names: dict[tuple[str, str], str] = {}
        for platform_id in sorted({platform_id for platform_id, _ in pairs}):
            groups = await self._panel_onebot_action(platform_id, "get_group_list")
            for group in groups or []:
                if isinstance(group, dict) and group.get("group_id") is not None:
                    name = str(group.get("group_name") or "").strip()
                    if name:
                        names[(platform_id, str(group["group_id"]))] = name
        for platform_id, group_id in sorted(pairs):
            if names.get((platform_id, group_id)):
                continue
            info = await self._panel_onebot_action(platform_id, "get_group_info", group_id)
            if info:
                name = str(info.get("group_name") or "").strip()
                if name:
                    names[(platform_id, group_id)] = name
        return names

    async def _group_member_index(
        self, pairs: set[tuple[str, str]]
    ) -> tuple[
        dict[tuple[str, str], set[str] | None],
        dict[tuple[str, str], dict[str, str]],
    ]:
        """按群读取一次成员名单，同时给出 QQ 集合与群名片。

        成员集合用 `None` 表示读取失败（未知），区别于空群；名片表在失败时为空。
        两者共用同一次查询，强制刷新时也不会重复请求。
        """
        ids: dict[tuple[str, str], set[str] | None] = {}
        labels: dict[tuple[str, str], dict[str, str]] = {}
        for pair in sorted(pairs):
            members = await self._panel_group_members(*pair)
            labels[pair] = self._member_labels(members)
            if members is None:
                ids[pair] = None
                continue
            ids[pair] = {
                str(member["user_id"])
                for member in members
                if isinstance(member, dict) and member.get("user_id") is not None
            }
        return ids, labels

    @staticmethod
    def _flatten_member_labels(
        member_labels: dict[tuple[str, str], dict[str, str]]
    ) -> dict[tuple[str, str], str]:
        """把「按群」的群名片表压平成「按平台 + QQ」的显示名。

        同一个人在不同群可能有不同群名片；按群号排序取第一个非空值，
        保证每次渲染的结果一致（搜索框不该在刷新后换名字）。
        """
        flat: dict[tuple[str, str], str] = {}
        for (platform_id, _), labels in sorted(member_labels.items()):
            for qq, name in labels.items():
                if name:
                    flat.setdefault((platform_id, qq), name)
        return flat

    @staticmethod
    def _person_label(
        platform_id: str,
        qq: str,
        member_labels: dict[tuple[str, str], str],
        personal_labels: dict[str, str],
    ) -> str:
        """按成员搜索用的显示名：优先群名片/昵称，其次凭证昵称，最后回落 QQ。"""
        name = str(member_labels.get((platform_id, qq)) or "").strip()
        return name or str(personal_labels.get(qq) or "").strip() or qq

    @staticmethod
    def _registration_server_team_id(row: dict[str, Any]) -> str | None:
        if not row.get("verified") or row.get("invalid") or row.get("pending_identity"):
            return None
        server_id = str(row.get("team_id"))
        return server_id if re.fullmatch(r"[0-9]{1,40}", server_id) else None

    def _registration_group(
        self, routing: dict[str, dict[str, Any]], owner: str, platform_id: str,
    ) -> str | None:
        route = routing.get(owner) or {}
        group_id = route.get("group_id")
        if (
            route.get("claim_mode") == "personal" and route.get("platform_id") == platform_id
            and group_id and self.store.is_bound(platform_id, group_id)
        ):
            return group_id
        return None

    def _unregistered_teams(
        self, rows: list[dict[str, Any]], routing: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        registered = self.store.registered_server_team_ids()
        teams: dict[str, dict[str, Any]] = {}
        for row in rows:
            server_id = self._registration_server_team_id(row)
            if server_id is None or server_id in registered:
                continue
            owner = str(row["owner_qq"])
            platform_id = (routing.get(owner) or {}).get("platform_id")
            if not platform_id or self._registration_group(routing, owner, platform_id) is None:
                continue
            if server_id not in teams:
                teams[server_id] = {
                    "server_team_id": server_id, "name": "",
                    "credential_count": 0, "platform_ids": set(), "member_labels": [],
                }
            team = teams[server_id]
            team["name"] = team["name"] or row.get("team_name") or ""
            team["credential_count"] += 1
            team["platform_ids"].add(platform_id)
            label = (row.get("nickname") or "").strip()
            if (
                label and label != owner and len(team["member_labels"]) < 3
                and label not in team["member_labels"]
            ):
                team["member_labels"].append(label)
        return [
            {**team, "name": team["name"] or "活动小队", "platform_ids": sorted(team["platform_ids"])}
            for team in teams.values()
        ]

    async def panel_overview(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        now = timeutil.now()
        today = timeutil.today(now)
        settings = self._activity_settings(now)
        settings.pop("bindings", None)
        end = timeutil.parse_datetime(settings["activity_end"])
        claim_times = self._claim_times()
        next_reminder = timeutil.next_fire(now, settings["reminder_times"])
        next_claim = self._next_daily_claim(now)
        all_teams = self.store.teams()
        bindings = self._binding_rows()
        names = await self._group_names(
            {(item["platform_id"], item["group_id"]) for item in bindings}
            | {(team["platform_id"], team["group_id"]) for team in all_teams}
        )
        labels: dict[tuple[str, str], dict[str, str]] = {}
        member_ids_by_pair: dict[tuple[str, str], set[str]] = {}
        for pair in {(team["platform_id"], team["group_id"]) for team in all_teams}:
            members = await self._panel_group_members(*pair)
            labels[pair] = self._member_labels(members)
            member_ids_by_pair[pair] = {
                str(member["user_id"]) for member in members or []
                if member.get("user_id") is not None
            }
        teams = []
        for team in all_teams:
            if team.get("server_team_id") is not None and self.store.is_bound(
                team["platform_id"], team["group_id"]
            ):
                team = await self._refresh_gifts(team, reuse_today_claim=True)
            pair = (team["platform_id"], team["group_id"])
            day = self.store.day_record(team["team_id"], today)
            baseline, baseline_early = self.store.baseline_for_day(
                team["team_id"], today
            )
            points = self.store.points(team)
            members = reminder.member_rows(
                team,
                day["done"],
                today=today,
                credential_owners=self._credential_owners(team),
                usable_credential_owners=self._usable_credential_owners(team),
                baseline=baseline,
                points_dropped=set(day.get("points_dropped") or []),
            )
            member_days = (
                self.store.member_checkin_days(team["team_id"])
                if team.get("server_team_id") is not None
                else {}
            )
            for member in members:
                if team.get("server_team_id") is not None:
                    member["verified_checkin_days"] = member_days.get(
                        member.get("member_id"), 0
                    )
                qq = member.get("qq")
                group_label = labels.get(pair, {}).get(qq) or "群成员"
                member["group_label"] = group_label
                member["group_avatar"] = (
                    f"https://q1.qlogo.cn/g?b=qq&nk={qq}&s=100" if qq else ""
                )
                if team.get("server_team_id") is None:
                    member["label"] = group_label
                user_prefs = (
                    self.store.user_settings(team["platform_id"], qq)
                    if qq
                    else {
                        "failure_notify": True,
                        "paid_checkin": False,
                        "reminder_windows": [],
                        "workday_dnd": False,
                    }
                )
                member["reminder_windows"] = list(
                    user_prefs.get("reminder_windows") or []
                )
                member["workday_dnd"] = bool(user_prefs.get("workday_dnd", False))
                member["failure_notify"] = bool(
                    user_prefs.get("failure_notify", True)
                )
                member["paid_checkin"] = self._member_paid_checkin_enabled(
                    team["platform_id"], str(member.get("uid") or qq or ""), qq
                )
                member["notify_groups"] = notify.subscribed_groups(
                    team, qq, user_prefs.get("notify_groups")
                ) if qq else []
                member["notify_card"] = bool(user_prefs.get("notify_card", False))
                member.update(
                    self._supercore_identity_meta(
                        team["platform_id"], member.get("uid") or qq
                    )
                )
            reward_rows = rewards.tier_metadata(points or 0, embedded=True)
            if team.get("server_team_id") is not None:
                gift_claimers, tier_claimers = reminder.build_reward_claimers(
                    members, points or 0, gift_opened=now.day >= 8
                )
            else:
                gift_claimers, tier_claimers = [], {}
            for tier in reward_rows:
                tier["claimers"] = tier_claimers.get(str(tier["value"]), [])
            teams.append(
                {
                    **{
                        key: team.get(key, "")
                        for key in (
                            "team_id",
                            "name",
                            "platform_id",
                            "group_id",
                            "registrant",
                            "formed_on",
                            "server_team_id",
                            "formation_state", "current_mate", "limit_mate", "ready_observed_at",
                        )
                    },
                    "group_name": names.get(pair),
                    "bound": self.store.is_bound(*pair),
                    "day_index": reminder.day_index(team.get("formed_on", ""), today),
                    "formation_label": formation.label(team) if team.get("server_team_id") is not None else "",
                    "points_known": team.get("server_team_id") is None or team.get("server_points") is not None,
                    "points": points,
                    "points_source": "server"
                    if team.get("server_team_id") is not None
                    else "manual",
                    "synced": (
                        {
                            "points": team.get("server_points"),
                            "at": team.get("synced_at"),
                        }
                        if team.get("server_team_id") is not None
                        else {
                            key: (team.get("calibrate") or {}).get(key)
                            for key in ("points", "at")
                        }
                    ),
                    "rewards": reward_rows,
                    "gifts": rewards.gift_metadata(embedded=True),
                    "gift_claimers": gift_claimers,
                    "baseline_early": bool(
                        baseline_early and any(m.get("source") == "delta" for m in members)
                    ),
                    "goal_points": (
                        int(team.get("goal_points") or 100)
                        if team.get("goal_points") in rewards.TIER_VALUES
                        else 100
                    ),
                    "goal_reached": points is not None and points
                    >= (
                        int(team.get("goal_points") or 100)
                        if team.get("goal_points") in rewards.TIER_VALUES
                        else 100
                    ),
                    "tiers_reached": reminder.tiers_reached(points or 0),
                    "next_tier": next(
                        (tier for tier in rewards.TIER_VALUES if points < tier), None
                    ) if points is not None else None,
                    "members": members,
                    "done_today": sum(member["done"] for member in members),
                    "member_count": len(members),
                    "claiming": self.activity._lock(team["team_id"]).locked(),
                }
            )
        credential_rows = self.credentials.rows()
        routing = await self._resolve_credential_routing(
            credential_rows, member_ids_by_pair=member_ids_by_pair, panel=True
        )
        today_claims = self.store.owner_claims_today(today)
        personal_by_pair: dict[tuple[str, str], list[dict]] = {}
        for row in credential_rows:
            owner = str(row["owner_qq"])
            route = routing.get(owner, {})
            if route.get("claim_mode") not in {"personal", "no_team"}:
                continue
            if not route.get("platform_id") or not route.get("group_id"):
                continue
            pair = (route["platform_id"], route["group_id"])
            sc_meta = self._supercore_identity_meta(
                route["platform_id"], owner
            )
            personal_by_pair.setdefault(pair, []).append({
                "owner_qq": owner,
                "notify_qq": route["notify_qq"],
                "claim_mode": route["claim_mode"],
                "pending_identity": bool(row.get("pending_identity")),
                "label": row.get("nickname") or owner,
                "avatar": row.get("avatar") or "",
                "team_id": row.get("team_id"),
                "team_name": (
                    (row.get("team_name") or "活动小队")
                    if row.get("team_id") is not None
                    else None
                ),
                "last_used_at": row.get("last_used_at"),
                "failure_notify": route["failure_notify"],
                "paid_checkin": bool(route.get("paid_checkin", False)),
                "reminder_windows": route.get("reminder_windows") or [],
                "workday_dnd": route.get("workday_dnd", False),
                "has_usable_credential": not row.get("invalid", False),
                "today_claim": today_claims.get(owner),
                **sc_meta,
            })
        for item in bindings:
            item["group_name"] = names.get((item["platform_id"], item["group_id"]))
            item["personal_members"] = personal_by_pair.get(
                (item["platform_id"], item["group_id"]), []
            )
        return json_response({
            "version": PLUGIN_VERSION, "now": now.isoformat(),
            "activity": {
                "start": settings["activity_start"], "end": settings["activity_end"],
                "active": self._activity_active(now, settings),
                "days_left": max(0, (end.date() - now.date()).days) if end else 0,
            },
            "schedule": {
                "reminder_times": settings["reminder_times"],
                "next_reminder": next_reminder.isoformat() if next_reminder else None,
                "claim_times": claim_times,
                "next_claim": next_claim.isoformat() if next_claim else None,
                "next_supercore_reward": (
                    target.isoformat() if (target := self._next_supercore_reward_time(now)) else None
                ),
                "next_fallback_claim": (
                    target.isoformat() if (target := self._next_fallback_claim(now)) else None
                ),
            },
            "settings": settings, "bindings": bindings, "teams": teams,
            "unregistered_teams": (
                self._unregistered_teams(credential_rows, routing)
                if self._activity_active(now, settings) else []
            ),
            # 按所有者汇总的今日签到状态，供凭证页展示。
            "silent_claims": self.store.owner_claims_today(today),
            "fallback_claims": self.store.last_fallback_claims(),
            "claim_tasks": [
                {
                    "id": task["id"],
                    "label": task["label"],
                    "note": task["note"],
                    "default": task["id"] in DEFAULT_PANEL_TASKS,
                    "supercore_only": task["id"] in SUPERCORE_REWARD_TASK_IDS,
                }
                for task in PANEL_TASKS
            ],
        })

    async def panel_bots(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        bots = []
        for platform_id, inst in self._platforms().items():
            row = {"platform_id": platform_id, "status": str(inst.status.value),
                   "self_id": None, "nickname": None}
            info = await self._panel_onebot_action(platform_id, "get_login_info")
            if info:
                row["self_id"] = str(info["user_id"]) if info.get("user_id") is not None else None
                row["nickname"] = str(info["nickname"]) if info.get("nickname") is not None else None
            bots.append(row)
        return json_response({"bots": bots})

    async def panel_groups(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        platform_id = request.query.get("platform_id", "")
        inst = self._platforms().get(platform_id)
        if inst is None:
            return error_response("Bot 不存在", status_code=404)
        try:
            groups = await self._panel_onebot_action(platform_id, "get_group_list")
            if not isinstance(groups, list):
                raise ValueError("invalid group list")
            rows = [
                {"group_id": str(group["group_id"]), "group_name": str(group.get("group_name") or ""),
                 "member_count": int(group["member_count"]) if group.get("member_count") is not None else None}
                for group in groups
            ]
        except Exception:
            return error_response("无法获取群列表", status_code=502)
        return json_response({"groups": rows})

    async def panel_bindings(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        payload = await request.json(default={})
        if not isinstance(payload, dict) or not isinstance(payload.get("bindings"), list):
            return error_response("绑定必须是列表", status_code=400)
        platforms = self._platforms()
        for item in payload["bindings"]:
            if not isinstance(item, dict) or not isinstance(item.get("platform_id"), str):
                return error_response("绑定格式无效", status_code=400)
            if item["platform_id"] not in platforms:
                return error_response("Bot 不存在", status_code=400)
        before = [
            (item["platform_id"], item["group_id"])
            for item in self.store.settings_snapshot()["bindings"]
        ]
        try:
            validated = self.store.update_settings({"bindings": payload["bindings"]})
        except SettingsError as exc:
            return error_response(str(exc), status_code=400)
        after = [
            (item["platform_id"], item["group_id"])
            for item in validated["bindings"]
        ]
        before_set = set(before)
        after_set = set(after)
        removed = before_set - after_set
        if before_set != after_set:
            self._panel_query_cache.clear()
        logins = list(self._login_sessions.items())
        for key in list(self._delete_sessions):
            if key[:2] in removed:
                self._cancel_delete(key)
        for platform_id, group_id in after:
            if (platform_id, group_id) not in before_set:
                self._bind_group(platform_id, group_id)
        for platform_id, group_id in before:
            if (platform_id, group_id) in removed:
                self._unbind_group(platform_id, group_id)
        for owner, session in logins:
            pair = (session.get("platform_id"), session.get("group_id"))
            if pair in removed and self._login_sessions.get(owner) is session:
                await self._cancel_login(owner)
        return json_response({"bindings": self._binding_rows()})
    async def panel_save_settings(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象", status_code=400)
        payload = {key: value for key, value in payload.items() if key != "bindings"}
        # 本期活动作用域只能由活动页解析写入（清空走 clear-activity）：地址决定
        # Referer/Origin，actId 决定 via_source，编号决定白名单。设置接口改其中
        # 任何一项都会造成「新地址 + 旧编号」或塞进任意 flowId。
        parsed_keys = sorted(PARSED_ACTIVITY_KEYS & payload.keys())
        if parsed_keys:
            return error_response(
                "活动地址与流程编号由活动页解析写入，请使用「保存并解析」更新", status_code=400
            )
        try:
            settings = self.store.update_settings(payload)
        except SettingsError as exc:
            return error_response(str(exc), status_code=400)
        await self._cancel_disabled_credential_sessions(settings)
        schedules = {
            "reminder": {"reminder_times"},
            "daily_claim": {"daily_claim_enabled", "claim_time_source", "claim_times", "claim_before_minutes", "reminder_times"},
            "paid_checkin": {"daily_claim_enabled", "claim_time_source", "claim_times", "claim_before_minutes", "reminder_times", "fallback_claim_time"},
            "supercore_rewards": {"supercore_rewards_enabled", "supercore_time_source", "supercore_before_minutes", "supercore_times", "reminder_times", "supercore_reward_default_time"},
            "fallback_claim": {"fallback_claim_time", "fallback_daily_enabled", "fallback_supercore_enabled", "daily_claim_enabled", "supercore_rewards_enabled"},
            "month_end_reset": {"month_end_reset_time"},
            "credential_check": {"credential_check_enabled", "credential_check_interval_minutes", "credential_check_jitter_minutes"},
            "activity_link_check": {"activity_link_check_times"},
        }
        self._scheduler.reschedule({name for name, keys in schedules.items() if keys & payload.keys()})
        settings.pop("bindings", None)
        return json_response({"settings": settings})

    async def panel_clear_activity(self):
        """清空活动地址与本期流程编号，回到「未配置」状态。

        编号只能由解析写入，所以清空也必须走这里，不能从设置接口改。
        """
        denied = self._panel_denied()
        if denied is not None:
            return denied
        self.store.clear_activity_url()
        await self._scheduler.restart()
        return json_response({"cleared": True})

    async def panel_parse_activity(self):
        """解析活动页。apply=false 只预览，apply=true 才写入设置。"""
        denied = self._panel_denied()
        if denied is not None:
            return denied
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象", status_code=400)
        url = payload.get("activity_url")
        if not isinstance(url, str) or not url.strip():
            return error_response("请提供活动页地址", status_code=400)
        apply_changes = payload.get("apply") is True
        if apply_changes:
            parsed, parse_error = await self._parse_and_apply_activity_url(url)
            if parse_error:
                return error_response(
                    "活动页解析失败，请检查链接或稍后重试", status_code=502
                )
            await self._scheduler.restart()
            return json_response({"applied": True, "parsed": parsed})
        # 预览同样先规范化，非法链接在这里就被拒，不去请求页面。
        try:
            normalized = self.store.normalize_activity_url(url)
        except SettingsError as exc:
            return error_response(str(exc), status_code=400)
        try:
            parsed = await parse_activity_page(normalized)
        except Exception as exc:
            logger.warning(
                "[超核签到] 面板活动页解析失败：%s: %s", type(exc).__name__, exc
            )
            return error_response(
                "活动页解析失败，请检查链接或稍后重试", status_code=502
            )
        return json_response({"applied": False, "parsed": parsed})

    async def panel_delete_team(self, team_id: str):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        if not self.store.delete_team(team_id):
            return error_response("小队不存在", status_code=404)
        return json_response({"deleted": team_id})

    async def panel_register_team(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象", status_code=400)
        server_id, platform_id, group_id = (
            payload.get("server_team_id"), payload.get("platform_id"), payload.get("group_id")
        )
        if not (
            isinstance(server_id, str) and re.fullmatch(r"[0-9]{1,40}", server_id)
            and isinstance(platform_id, str) and platform_id
            and isinstance(group_id, str) and re.fullmatch(r"[1-9][0-9]{0,18}", group_id)
        ):
            return error_response("请选择官方小队、Bot 和已绑定群", status_code=400)
        return await self._register_panel_team(server_id, platform_id, group_id)

    @_onebot_query_batch
    @silent_batch
    @claim_batch
    async def _register_panel_team(self, server_id: str, platform_id: str, group_id: str):
        if not self._activity_active(timeutil.now(), self.store.settings_snapshot()):
            return error_response("本期活动未开启，无法登记小队", status_code=409)
        if not self.store.is_bound(platform_id, group_id):
            return error_response("目标群未在所选 Bot 下绑定", status_code=400)
        if server_id in self.store.registered_server_team_ids():
            return error_response("这个官方小队已登记，请刷新后重试", status_code=409)
        rows = [
            row for row in self.credentials.rows()
            if self._registration_server_team_id(row) == server_id
            and row.get("origin_platform_id") in {None, platform_id}
        ]
        routing = await self._resolve_credential_routing(rows)
        stale = "小队或凭证状态已变更，请刷新后重试"
        route_fields = ("initiator_qq", "origin_platform_id", "origin_group_id")
        for row in rows:
            owner = str(row["owner_qq"])
            source_group = self._registration_group(routing, owner, platform_id)
            if not source_group:
                continue
            record = self.credentials.usable(owner)
            if (
                record and self._registration_server_team_id(record) == server_id
                and all(record.get(key) == row.get(key) for key in route_fields)
            ):
                break
        else:
            return error_response("所选 Bot 下没有可用于核验的小队凭证，请刷新后重试", status_code=409)

        try:
            self.activity._require_claim_batch()
            if server_id in self.store.registered_server_team_ids():
                return error_response("这个官方小队已登记，请刷新后重试", status_code=409)
            if not self.store.is_bound(platform_id, group_id):
                return error_response("目标群未在所选 Bot 下绑定", status_code=400)
            snapshot = await self.activity.discover_team(owner, expected_team_id=server_id)
            if snapshot is None or snapshot["server_team_id"] != server_id:
                return error_response(stale, status_code=409)

            registered_members, self_id = await asyncio.gather(
                group_members(self.context, platform_id, group_id),
                bot_self_id(self.context, platform_id),
            )
            if registered_members is None or self_id is None:
                return error_response("无法确认当前 Bot 是否在目标群，请稍后重试", status_code=502)
            if not any(str(member.get("user_id")) == self_id for member in registered_members):
                return error_response("当前 Bot 不在目标群", status_code=400)

            def mapping_groups():
                return {
                    item["group_id"] for item in self.store.settings_snapshot()["bindings"]
                    if item["platform_id"] == platform_id
                }

            groups = mapping_groups()
            members = await self._mapping_candidates(
                {"platform_id": platform_id, "group_id": group_id},
                registered_members=registered_members,
            )
            current_routing = await self._resolve_credential_routing([row])
            self.activity._require_claim_batch()
            current = self.credentials.usable(owner)
            if (
                not current or self._registration_server_team_id(current) != server_id
                or current["authorization_id"] != record["authorization_id"]
                or any(current.get(key) != record.get(key) for key in route_fields)
                or self._registration_group(current_routing, owner, platform_id) != source_group
                or mapping_groups() != groups
            ):
                return error_response(stale, status_code=409)

            uids = {member["uid"] for member in snapshot["activity_members"].values()}
            registrant = str(current.get("initiator_qq") or owner)
            links = self.store.member_links()
            identities = {owner, registrant}
            identities.update(
                str(links[uid]["qq"]) for uid in uids
                if uid in links and links[uid]["platform_id"] == platform_id and links[uid].get("qq")
            )
            if owner not in uids or not any(str(member["user_id"]) in identities for member in members):
                return error_response("无法在当前 Bot 的已绑定群中确认小队身份", status_code=409)
            mappings = {
                str(item["owner_qq"]): str(item.get("initiator_qq") or item["owner_qq"])
                for item in self._usable_credential_rows()
                if str(item["owner_qq"]) in uids and not item.get("pending_identity")
                and item.get("origin_platform_id") in {None, platform_id}
            }
            team = self.store.register_discovered_team(
                snapshot, platform_id=platform_id, group_id=group_id, registrant=registrant,
                group_members=members, initial_mappings=mappings, explicit_source_group=source_group,
            )
        except ActivityError as exc:
            if exc.code in {"claim_deadline", "no_credential", "invalid_credential", "team_mismatch"}:
                return error_response(stale, status_code=409)
            return error_response(str(exc), status_code=502)
        except TeamRouteConflict as exc:
            return error_response(str(exc), status_code=409)
        except TeamError as exc:
            return error_response(str(exc), status_code=400)
        except (CredentialError, OSError):
            return error_response("小队或凭证数据保存失败，请稍后重试", status_code=503)
        return json_response({"registered": True, "team_id": team["team_id"]})

    async def panel_move_team_group(self, team_id: str):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        team = self.store.get_team(team_id)
        if team is None:
            return error_response("小队不存在", status_code=404)
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象", status_code=400)
        from_group_id, group_id = payload.get("from_group_id"), payload.get("group_id")
        if not all(
            isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value)
            for value in (from_group_id, group_id)
        ):
            return error_response("当前群和目标群的群号必须是 1 到 19 位的正整数数字字符串", status_code=400)
        if team["group_id"] != from_group_id:
            return error_response("小队登记群已变更，请刷新后重试", status_code=409)
        if group_id == from_group_id:
            return error_response("目标群不能与当前登记群相同", status_code=400)
        platform_id = team["platform_id"]
        if not self.store.is_bound(platform_id, group_id):
            return error_response("目标群未在当前 Bot 下绑定", status_code=400)
        members, self_id = await asyncio.gather(
            group_members(self.context, platform_id, group_id),
            bot_self_id(self.context, platform_id),
        )
        if members is None or self_id is None:
            return error_response("无法确认当前 Bot 是否在目标群，请稍后重试", status_code=502)
        if not any(str(member.get("user_id")) == self_id for member in members):
            return error_response("当前 Bot 不在目标群", status_code=400)
        try:
            moved = self.store.move_team_group(
                team_id, platform_id=platform_id, from_group_id=from_group_id, group_id=group_id,
            )
        except TeamRouteConflict as exc:
            return error_response(str(exc), status_code=409)
        except TeamError as exc:
            return error_response(str(exc), status_code=400)
        if not moved:
            return error_response("小队不存在", status_code=404)
        return json_response({"moved": True})

    async def panel_sync_points(self, team_id: str):
        """服务器小队只读刷新；旧手动小队仍支持数字校准。"""
        denied = self._panel_denied()
        if denied is not None:
            return denied
        team = self.store.get_team(team_id)
        if team is None:
            return error_response("小队不存在", status_code=404)
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象", status_code=400)
        if "points" in payload:
            if team.get("server_team_id") is not None:
                return error_response(
                    "服务器小队不接受手动积分，请从活动服务器刷新", status_code=400
                )
            points = payload["points"]
            if type(points) is not int or not 0 <= points <= 10000:
                return error_response("积分必须是 0 到 10000 的整数", status_code=400)
            team = self.store.calibrate(team_id, points)
            return json_response(
                {"points": self.store.points(team), "synced": team["calibrate"]}
            )
        if not self.store.is_bound(team["platform_id"], team["group_id"]):
            return error_response("该群未绑定", status_code=400)
        members = await group_members(
            self.context, team["platform_id"], team["group_id"]
        )
        team, error = await self._refresh_team(team, members)
        if error:
            return error_response(error, status_code=502)
        team = await self._refresh_gifts(team)
        return json_response(
            {
                "points": self.store.points(team),
                "synced": {"points": team["server_points"], "at": team["synced_at"]},
            }
        )

    async def panel_map_member(self, team_id: str):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        team = self.store.get_team(team_id)
        if team is None:
            return error_response("小队不存在", status_code=404)
        if not self.store.is_bound(team["platform_id"], team["group_id"]):
            return error_response("该群未绑定", status_code=400)
        payload = await request.json(default={})
        if not isinstance(payload, dict) or not all(
            isinstance(payload.get(key), str) for key in ("member_id", "qq")
        ):
            return error_response("请指定活动成员并填写群内提醒 QQ 号", status_code=400)
        qq = payload["qq"].strip()
        if not re.fullmatch(r"[1-9]\d{4,11}", qq):
            return error_response("请填写 5 到 12 位的群内提醒 QQ 号", status_code=400)
        members = await self._mapping_candidates(team)
        if members is None:
            return error_response("群成员读取失败，未修改对应关系", status_code=502)
        try:
            self.store.map_member(team_id, payload["member_id"], qq, members)
        except TeamError as exc:
            return error_response(str(exc), status_code=400)
        return json_response({"mapped": True})

    async def panel_unmap_member(self, team_id: str):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        team = self.store.get_team(team_id)
        if team is None:
            return error_response("小队不存在", status_code=404)
        if not self.store.is_bound(team["platform_id"], team["group_id"]):
            return error_response("该群未绑定", status_code=400)
        payload = await request.json(default={})
        if not isinstance(payload, dict) or not all(
            isinstance(payload.get(key), str) and payload[key].strip()
            for key in ("member_id", "qq")
        ):
            return error_response("请指定活动队员及确认的群成员对应关系", status_code=400)
        try:
            self.store.unmap_member(
                team_id, payload["member_id"], expected_qq=payload["qq"]
            )
        except TeamError as exc:
            return error_response(str(exc), status_code=400)
        return json_response({"unmapped": True})

    async def panel_set_goal(self, team_id: str):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        team = self.store.get_team(team_id)
        if team is None:
            return error_response("小队不存在", status_code=404)
        payload = await request.json(default={})
        if not isinstance(payload, dict) or type(payload.get("goal_points")) is not int:
            return error_response("目标积分只能是 10、50、100、200 或 300", status_code=400)
        try:
            updated = self.store.set_goal(team_id, payload["goal_points"])
        except TeamError as exc:
            return error_response(str(exc), status_code=400)
        points = self.store.points(updated)
        return json_response(
            {
                "goal_points": updated["goal_points"],
                "goal_reached": points is not None and points >= updated["goal_points"],
            }
        )

    async def panel_checkin_member(self, team_id: str):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        team = self.store.get_team(team_id)
        if team is None:
            return error_response("小队不存在", status_code=404)
        payload = await request.json(default={})
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("member_id"), str)
            or not payload["member_id"].strip()
            or type(payload.get("done")) is not bool
        ):
            return error_response("请指定活动成员并选择标记或撤销", status_code=400)
        if team.get("server_team_id") is None:
            return error_response("仅支持已绑定活动服务器的小队", status_code=400)
        member_id = payload["member_id"].strip()
        mate = (team.get("activity_members") or {}).get(member_id)
        if mate is None:
            return error_response("活动队员不存在", status_code=404)
        qq = mate.get("reminder_qq")
        if not qq:
            return error_response("未对应群成员的队员无需标记签到", status_code=400)
        uid = mate.get("uid") or ""
        try:
            record = self.credentials.usable(uid) if uid else None
        except CredentialError:
            record = None
        if record and str(record.get("team_id")) == str(team.get("server_team_id")):
            return error_response("有可用本人凭证的队员状态以活动服务器为准", status_code=400)
        try:
            if payload["done"]:
                self.store.mark_done(team_id, qq, "admin")
                return json_response({"done": True, "source": "admin"})
            return json_response({"done": False, "unmarked": self.store.unmark_done(team_id, qq)})
        except TeamError as exc:
            return error_response(str(exc), status_code=400)

    async def panel_user_settings(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象", status_code=400)
        qq = str(payload.get("qq") or payload.get("owner_qq") or "").strip()
        if not store_module._valid_user_id(qq):
            return error_response("请填写有效的 QQ 号", status_code=400)
        platform_id = str(payload.get("platform_id") or "").strip()
        if not platform_id:
            bindings = self.store.settings_snapshot().get("bindings") or []
            if bindings:
                platform_id = str(bindings[0]["platform_id"])
            else:
                platforms = sorted(self._platforms())
                platform_id = platforms[0] if platforms else "aiocqhttp"
        return await self._apply_panel_user_settings(
            platform_id=platform_id,
            qq=qq,
            payload=payload,
            log_context=f"user={qq}",
        )

    async def _group_membership_error(
        self, platform_id: str, group_id: str, qq: str
    ) -> Any | None:
        """校验 `qq` 确实在 `platform_id` 的 `group_id` 群里；通过返回 None。

        #43：只校验「群已绑定」不够——那回答的是「这个群是不是我们绑的」，
        没回答「这个人在不在这个群里」。存下一条群内无人的订阅只会让面板
        显示「会被 @"，实际永远收不到。名单读不到时不能放行，也不能拒绝：
        放行会写入无效配置，拒绝会让 OneBot 临时故障期间无法调整设置，
        所以返回 None 放行并记日志，由面板的 `members_known` 如实告知。
        """
        members = await group_members(self.context, platform_id, group_id)
        if members is None:
            logger.info(
                "[超核签到] panel_notify_group_membership_unknown platform=%s group=%s qq=%s",
                platform_id,
                group_id,
                qq,
            )
            return None
        ids = {
            str(member["user_id"])
            for member in members
            if isinstance(member, dict) and member.get("user_id") is not None
        }
        if qq in ids:
            return None
        return error_response(
            f"{qq} 不在群 {group_id} 里，无法在那里 @ 他", status_code=400
        )

    async def _apply_panel_user_settings(
        self,
        *,
        platform_id: str,
        qq: str,
        payload: dict[str, Any],
        log_context: str,
    ):
        kwargs: dict[str, Any] = {}
        if "reminder_windows" in payload:
            raw_win = payload["reminder_windows"]
            if not isinstance(raw_win, (str, list)):
                return error_response(
                    "时段格式应为 HH:MM-HH:MM（如 18:00-24:00），多个时段用英文逗号分隔",
                    status_code=400,
                )
            kwargs["reminder_windows"] = raw_win
        if "workday_dnd" in payload:
            if type(payload["workday_dnd"]) is not bool:
                return error_response("工作时间免打扰开关必须是布尔值", status_code=400)
            kwargs["workday_dnd"] = payload["workday_dnd"]
        if "failure_notify" in payload:
            if type(payload["failure_notify"]) is not bool:
                return error_response("失败提醒开关必须是布尔值", status_code=400)
            kwargs["failure_notify"] = payload["failure_notify"]
        if "notify_kinds" in payload:
            kwargs["notify_kinds"] = payload["notify_kinds"]
        if "paid_checkin" in payload:
            if type(payload["paid_checkin"]) is not bool:
                return error_response("消费签到开关必须是布尔值", status_code=400)
            kwargs["paid_checkin_account"] = payload["paid_checkin"]
        if "notify_groups" in payload:
            raw_groups = payload["notify_groups"]
            if raw_groups is not None and not isinstance(raw_groups, list):
                return error_response("通知群必须是平台与群号对象列表", status_code=400)
            if isinstance(raw_groups, list):
                allowed = {
                    (str(item["platform_id"]), str(item["group_id"]))
                    for item in self.store.settings_snapshot().get("bindings") or []
                }
                # #43：只校验「这次新加进来的群」，已存在的订阅原样放行。
                # 否则人退群后残留的旧订阅会让整份设置（含时段、免打扰）都改不动，
                # 管理员也就没法通过重新保存来顺手清掉它。
                existing = {
                    (pair["platform_id"], pair["group_id"])
                    for pair in notify.clean_groups(
                        self.store.notify_groups(platform_id, qq)
                    )
                    or []
                }
                for item in raw_groups:
                    if not isinstance(item, dict):
                        return error_response(
                            "通知群必须是平台与群号对象列表", status_code=400
                        )
                    pair = (
                        str(item.get("platform_id") or ""),
                        str(item.get("group_id") or ""),
                    )
                    if pair not in allowed:
                        return error_response(
                            "通知群必须来自已绑定的群", status_code=400
                        )
                    if pair in existing:
                        continue
                    # #43：订阅的是「在本群 @ 他」，人在群里才有意义。
                    denied = await self._group_membership_error(pair[0], pair[1], qq)
                    if denied is not None:
                        return denied
            kwargs["notify_groups"] = raw_groups
        if "notify_card" in payload:
            if type(payload["notify_card"]) is not bool:
                return error_response("通知卡片开关必须是布尔值", status_code=400)
            kwargs["notify_card"] = payload["notify_card"]
        if "supercore_reward_times" in payload:
            raw_sc_times = payload["supercore_reward_times"]
            if not isinstance(raw_sc_times, dict) or not raw_sc_times:
                return error_response("请提供要修改的超核奖励时刻", status_code=400)
            try:
                self.store.set_supercore_reward_times(
                    platform_id, qq, raw_sc_times
                )
            except SettingsError as exc:
                return error_response(str(exc), status_code=400)
            if not kwargs:
                self._scheduler.reschedule({"supercore_rewards", "fallback_claim"})
                updated = self.store.user_settings(platform_id, qq)
                sc_meta = self._supercore_identity_meta(platform_id, qq)
                return json_response(
                    {
                        "platform_id": platform_id,
                        "qq": qq,
                        "supercore_reward_times": self.store.supercore_reward_times(
                            platform_id, qq
                        ),
                        **sc_meta,
                    }
                )
        if not kwargs:
            return error_response("请提供要修改的个人提醒设置", status_code=400)
        try:
            updated = self.store.update_user_settings(platform_id, qq, **kwargs)
        except SettingsError as exc:
            return error_response(str(exc), status_code=400)
        if "supercore_reward_times" in payload:
            self._scheduler.reschedule({"supercore_rewards", "fallback_claim"})
        logger.info(
            "[超核签到] 面板修改队员个人设置 source=panel platform=%s qq=%s %s reminder_windows=%s workday_dnd=%s failure_notify=%s notify_groups=%s notify_card=%s",
            platform_id,
            qq,
            log_context,
            ",".join(updated.get("reminder_windows") or []) or "all_day",
            str(bool(updated.get("workday_dnd"))).lower(),
            str(bool(updated.get("failure_notify"))).lower(),
            len(updated.get("notify_groups") or [])
            if updated.get("notify_groups") is not None
            else "default",
            str(bool(updated.get("notify_card"))).lower(),
        )
        resp_data: dict[str, Any] = {
            "platform_id": platform_id,
            "qq": qq,
            "reminder_windows": list(updated.get("reminder_windows") or []),
            "workday_dnd": bool(updated.get("workday_dnd", False)),
            "failure_notify": bool(updated.get("failure_notify", True)),
            "notify_kinds": updated["notify_kinds"],
            "paid_checkin": self.store.paid_checkin_enabled(platform_id, qq),
            "notify_groups": updated.get("notify_groups"),
            "notify_card": bool(updated.get("notify_card", False)),
        }
        if "supercore_reward_times" in payload:
            resp_data["supercore_reward_times"] = self.store.supercore_reward_times(
                platform_id, qq
            )
        return json_response(resp_data)

    # ------------------------------------------------ 通知页签（#40）

    async def panel_notifications(self):
        """「通知」页签的只读快照：全局开关、按群成员订阅状态、按人设置。"""
        denied = self._panel_denied()
        if denied is not None:
            return denied
        now = timeutil.now()
        settings = self._activity_settings(now)
        claim_times = self._claim_times()
        next_reminder = timeutil.next_fire(now, settings["reminder_times"])
        next_claim = self._next_daily_claim(now)
        bindings = self._binding_rows()
        all_teams = self.store.teams()
        stored = {
            (row["platform_id"], row["qq"]): row
            for row in self.store.all_user_settings()
        }
        bound_pairs = {
            (str(item["platform_id"]), str(item["group_id"])) for item in bindings
        }
        names = await self._group_names(bound_pairs)
        # #43：群视图只列「真的在这个群里」的人，所以必须先读一次真实成员名单。
        # 读取失败的群记为 None（未知），不能当成空群，也不能当成「谁都在」。
        # 同一份名单也给出群名片，供按成员搜索使用；不额外发请求。
        member_ids, member_labels = await self._group_member_index(bound_pairs)
        member_lists = sorted(member_ids.items())
        # 同一个人可能在多个群，显示名按平台 + QQ 压平后统一取一个。
        person_labels = self._flatten_member_labels(member_labels)

        # 按「小队 + 队员」收集提醒队列语境：in_queue 与 opted_out 都要能一眼看出。
        team_context: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for team in all_teams:
            platform_id = str(team["platform_id"])
            group_name = names.get((platform_id, str(team["group_id"]))) or ""
            registered = list(team.get("members") or [])
            opted_out = {str(qq) for qq in team.get("opted_out") or []}
            for qq in notify.team_people(team):
                if not qq:
                    continue
                team_context.setdefault((platform_id, qq), []).append(
                    {
                        "team_id": team["team_id"],
                        "name": team.get("name") or "小队",
                        "group_id": str(team["group_id"]),
                        "group_name": group_name,
                        "bound": self.store.is_bound(platform_id, str(team["group_id"])),
                        "in_queue": qq in self._reminder_queue(team),
                        "opted_out": qq in opted_out,
                    }
                )
        # 个人路径（只有凭证、没有登记小队）也需要出现在通知页。
        personal_owners: dict[tuple[str, str], str] = {}
        personal_defaults: dict[tuple[str, str], list[dict[str, str]]] = {}
        credential_rows = self._usable_credential_rows()
        routing = await self._resolve_credential_routing(credential_rows, panel=True)
        # 凭证里的昵称作为群名片读不到时的备用显示名。
        personal_labels: dict[str, str] = {}
        for row in credential_rows:
            owner = str(row.get("owner_qq") or "")
            if not owner:
                continue
            if (routing.get(owner) or {}).get("claim_mode") == "team":
                continue
            notify_qq = str(row.get("initiator_qq") or owner).strip()
            if not re.fullmatch(r"[1-9]\d{4,11}", notify_qq):
                continue
            nickname = str(row.get("nickname") or "").strip()
            if nickname:
                personal_labels.setdefault(notify_qq, nickname)
            route = routing.get(owner) or {}
            if route.get("claim_mode") == "personal" and route.get("platform_id") and route.get("group_id"):
                route_platform = str(route["platform_id"])
                route_qq = str(route.get("notify_qq") or notify_qq)
                pair = {"platform_id": route_platform, "group_id": str(route["group_id"])}
                defaults = personal_defaults.setdefault((route_platform, route_qq), [])
                if pair not in defaults:
                    defaults.append(pair)
            for platform_id, _ in (
                (item["platform_id"], item["group_id"]) for item in bindings
            ):
                if (platform_id, notify_qq) in team_context:
                    continue
                personal_owners.setdefault((platform_id, notify_qq), "personal")
        people: list[dict[str, Any]] = []
        for key in sorted(set(team_context) | set(stored) | set(personal_owners)):
            platform_id, qq = key
            entry = stored.get(key) or self.store.user_settings(platform_id, qq)
            teams = team_context.get(key) or []
            subscribed = notify.clean_groups(entry.get("notify_groups"))
            if subscribed is None:
                # 未显式设置时按 default_groups 计算：仍在队列里才默认订阅登记群。
                effective: list[dict[str, str]] = []
                for item in teams:
                    if not item["in_queue"]:
                        continue
                    pair = {"platform_id": platform_id, "group_id": item["group_id"]}
                    if pair not in effective:
                        effective.append(pair)
                for pair in personal_defaults.get(key, []):
                    if pair not in effective:
                        effective.append(pair)
            else:
                effective = subscribed
            source = (
                "team"
                if teams
                else "personal"
                if key in personal_owners
                else "settings-only"
            )
            people.append(
                {
                    "platform_id": platform_id,
                    "qq": qq,
                    "source": source,
                    # 按成员搜索用的显示名：优先群名片/昵称，其次凭证里的昵称。
                    "label": self._person_label(
                        platform_id, qq, person_labels, personal_labels
                    ),
                    "teams": teams,
                    # 个人通知类型预览只使用已确认在群的绑定群；未知名单不猜测。
                    "member_group_ids": [
                        group_id
                        for (group_platform, group_id), present in member_lists
                        if group_platform == platform_id and present is not None and qq in present
                    ],
                    "notify_groups": subscribed,
                    "effective_groups": effective,
                    "notify_card": bool(entry.get("notify_card", False)),
                    "reminder_windows": list(entry.get("reminder_windows") or []),
                    "workday_dnd": bool(entry.get("workday_dnd", False)),
                    "failure_notify": bool(entry.get("failure_notify", True)),
                    "notify_kinds": entry["notify_kinds"],
                }
            )

        groups = []
        for item in bindings:
            platform_id = str(item["platform_id"])
            group_id = str(item["group_id"])
            registered_teams = [
                team
                for team in all_teams
                if str(team["platform_id"]) == platform_id
                and str(team["group_id"]) == group_id
            ]
            subscribers = [
                person
                for person in people
                if person["source"] != "settings-only"
                and person["platform_id"] == platform_id
                and any(
                    (pair["platform_id"], pair["group_id"]) == (platform_id, group_id)
                    for pair in person["effective_groups"]
                )
            ]
            # #43：订阅数只算「真的在本群里」的人，否则面板会报一个永远收不到的订阅数。
            # 名单读不到时无法判断，退回旧口径并标 members_known=false，让页面如实说明。
            present = member_ids.get((platform_id, group_id))
            if present is None:
                subscriber_rows = subscribers
                stale_subscribers: list[str] = []
            else:
                subscriber_rows = [
                    person for person in subscribers if person["qq"] in present
                ]
                # 老数据里可能存着跨群订阅，投递侧本来就会过滤；这里只标出来便于清理。
                stale_subscribers = [
                    person["qq"] for person in subscribers if person["qq"] not in present
                ]
            # 群视图要能直接勾选「谁在这个群被 @」，所以把候选人一并列出来：
            # 订阅了本群的（已勾选）与在同一 Bot 下、真的在这个群里的（未勾选）。
            # #43：候选人必须是「同一平台 + 该群真实成员」。以前只跳过 settings-only，
            # 于是 A 群的人会出现在 B 群的列表里，面板还会说他「会被 @」。
            members = []
            for person in people:
                if person["source"] == "settings-only":
                    continue
                if person["platform_id"] != platform_id:
                    continue
                # 名单读不到（None）时无法判断谁在群里，不猜也不把所有人列出来。
                if present is None or person["qq"] not in present:
                    continue
                members.append(
                    {
                        "qq": person["qq"],
                        "source": person["source"],
                        "subscribed": any(
                            (pair["platform_id"], pair["group_id"])
                            == (platform_id, group_id)
                            for pair in person["effective_groups"]
                        ),
                        # 提醒队列是「按人」的：任一在队小队即可被 @。
                        "in_queue": not person["teams"] or any(
                            team["in_queue"] for team in person["teams"]
                        ),
                        "notify_card": person["notify_card"],
                        "reminder_windows": person["reminder_windows"],
                        "workday_dnd": person["workday_dnd"],
                        "failure_notify": person["failure_notify"],
                        "notify_kinds": person["notify_kinds"],
                    }
                )
            groups.append(
                {
                    **item,
                    "group_name": names.get((platform_id, group_id)),
                    "full_delivery": bool(registered_teams),
                    "team_count": len(registered_teams),
                    "subscriber_count": len(subscriber_rows),
                    "card_count": sum(
                        1 for person in subscriber_rows if person["notify_card"]
                    ),
                    # #41 群级签到提醒开关：默认开启，只有显式关闭才为 True。
                    "checkin_muted": self.store.checkin_muted(platform_id, group_id),
                    "disabled": [kind["id"] for kind in notify.NOTIFY_KINDS
                                 if kind["id"] in notify.GROUP_NOTIFY_KINDS
                                 and self.store.notify_muted(platform_id, group_id, kind["id"])],
                    # #43：成员名单读不到时页面要说明「无法确认谁在群里」，
                    # 而不是显示一个空列表让人以为群里真没人。
                    "members_known": present is not None,
                    "stale_subscribers": stale_subscribers,
                    "members": members,
                }
            )

        return json_response(
            {
                "version": PLUGIN_VERSION,
                "now": now.isoformat(),
                "schedule": {
                    "reminder_times": settings["reminder_times"],
                    "next_reminder": next_reminder.isoformat() if next_reminder else None,
                    "claim_times": claim_times,
                    "next_claim": next_claim.isoformat() if next_claim else None,
                    "month_end_reset_time": settings.get("month_end_reset_time") or "",
                    "activity_link_check_times": settings.get(
                        "activity_link_check_times"
                    )
                    or [],
                    "card_theme": settings.get("card_theme") or "light",
                    "activity_url_set": bool(settings.get("activity_url")),
                    "activity_active": self._activity_active(now, settings),
                },
                "switches": {
                    "notify_link_missing": bool(settings.get("notify_link_missing", True)),
                },
                "kinds": [dict(item) for item in notify.NOTIFY_KINDS],
                "person_groups": [
                    {**group} for group in notify.NOTIFY_PERSON_GROUPS
                ],
                # #41 定时页要提示「哪些群关了签到提醒」，这里直接给出关闭清单。
                "muted_checkin_groups": [
                    {
                        "platform_id": item["platform_id"],
                        "group_id": item["group_id"],
                        "group_name": names.get(
                            (item["platform_id"], item["group_id"])
                        ),
                    }
                    for item in settings.get("group_notify") or []
                    if "checkin" in item["disabled"]
                ],
                "groups": groups,
                "people": people,
            }
        )

    async def panel_group_checkin(self):
        """旧接口兼容：未指定 kind 时只切换签到提醒。"""
        return await self.panel_group_notify()

    async def panel_group_notify(self):
        """切换已绑定群的一类通知。"""
        denied = self._panel_denied()
        if denied is not None:
            return denied
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象", status_code=400)
        platform_id = str(payload.get("platform_id") or "").strip()
        group_id = str(payload.get("group_id") or "").strip()
        muted = payload.get("muted")
        kind = payload.get("kind", "checkin")
        if not isinstance(kind, str) or kind not in notify.GROUP_NOTIFY_KINDS:
            return error_response("未知的群通知类型", status_code=400)
        if not platform_id or not group_id:
            return error_response("请指定群", status_code=400)
        if type(muted) is not bool:
            return error_response("muted 必须是布尔值", status_code=400)
        try:
            self.store.set_notify_muted(platform_id, group_id, kind, muted)
        except SettingsError as exc:
            return error_response(str(exc), status_code=400)
        logger.info(
            "[超核签到] 面板切换群签到提醒 source=panel platform=%s group=%s muted=%s",
            platform_id,
            group_id,
            str(muted).lower(),
        )
        return json_response(
            {
                "platform_id": platform_id,
                "group_id": group_id,
                "kind": kind,
                "muted": muted,
                "checkin_muted": self.store.checkin_muted(platform_id, group_id),
            }
        )

    async def panel_notification_queue(self):
        """写提醒队列，或改某人在某个群的通知订阅。

        `target` 区分两种语义：
        - `team`（默认）：加入或退出某支小队的提醒队列，与「超核小队 加入 / 超核通知 退出队列」同一份存储。
        - `group`：把某个群加入或移出某人的通知群，与「超核通知 本群开 / 本群关」同一份存储。
        """
        denied = self._panel_denied()
        if denied is not None:
            return denied
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象", status_code=400)
        qq = str(payload.get("qq") or "").strip()
        action = str(payload.get("action") or "").strip()
        target = str(payload.get("target") or "team").strip() or "team"
        if not qq.isascii() or not qq.isdecimal():
            return error_response("请填写有效的 QQ 号", status_code=400)
        if action not in {"join", "leave"}:
            return error_response("action 只能是 join 或 leave", status_code=400)
        if target not in {"team", "group"}:
            return error_response("target 只能是 team 或 group", status_code=400)
        if target == "group":
            return await self._toggle_notify_group(
                platform_id=str(payload.get("platform_id") or "").strip(),
                group_id=str(payload.get("group_id") or "").strip(),
                qq=qq,
                join=action == "join",
            )
        team_id = str(payload.get("team_id") or "").strip()
        if not team_id:
            return error_response("请指定小队", status_code=400)
        team = self.store.get_team(team_id)
        if team is None:
            return error_response("小队不存在", status_code=404)
        try:
            if action == "join":
                self.store.join_team(team_id, qq)
            else:
                self.store.leave_team(team_id, qq)
        except TeamError as exc:
            return error_response(str(exc), status_code=400)
        updated = self.store.get_team(team_id) or team
        opted_out = {str(item) for item in updated.get("opted_out") or []}
        logger.info(
            "[超核签到] 面板修改提醒队列 source=panel team=%s qq=%s action=%s",
            team_id,
            qq,
            action,
        )
        return json_response(
            {
                "team_id": team_id,
                "qq": qq,
                "in_queue": qq in (updated.get("members") or []),
                "opted_out": qq in opted_out,
            }
        )

    async def _toggle_notify_group(
        self, *, platform_id: str, group_id: str, qq: str, join: bool
    ):
        """把群加入或移出某人的通知群，与群命令写同一份 users.json。"""
        if not platform_id or not group_id:
            return error_response("请指定群", status_code=400)
        allowed = {
            (str(item["platform_id"]), str(item["group_id"]))
            for item in self.store.settings_snapshot().get("bindings") or []
        }
        if (platform_id, group_id) not in allowed:
            return error_response("通知群必须来自已绑定的群", status_code=400)
        # #43：只允许给「真的在这个群里」的人加订阅。移出不受限制，
        # 否则人已经退群后就再也清不掉那条订阅了。
        if join:
            denied = await self._group_membership_error(platform_id, group_id, qq)
            if denied is not None:
                return denied
        # 未显式设置时先按默认值展开，避免「勾一个群」把默认订阅整个覆盖掉。
        stored = notify.clean_groups(self.store.notify_groups(platform_id, qq))
        if stored is None:
            current = self._default_notify_groups(platform_id, qq)
        else:
            current = stored
        pair = (platform_id, group_id)
        if join:
            if all((item["platform_id"], item["group_id"]) != pair for item in current):
                current = [
                    *current,
                    {"platform_id": platform_id, "group_id": group_id},
                ]
        else:
            current = [
                item
                for item in current
                if (item["platform_id"], item["group_id"]) != pair
            ]
        try:
            self.store.update_user_settings(
                platform_id, qq, notify_groups=current
            )
        except SettingsError as exc:
            return error_response(str(exc), status_code=400)
        logger.info(
            "[超核签到] 面板修改通知群 source=panel platform=%s qq=%s group=%s join=%s total=%s",
            platform_id,
            qq,
            group_id,
            str(join).lower(),
            len(current),
        )
        return json_response(
            {
                "platform_id": platform_id,
                "group_id": group_id,
                "qq": qq,
                "subscribed": join,
                "notify_groups": current,
            }
        )

    def _default_notify_groups(self, platform_id: str, qq: str) -> list[dict[str, str]]:
        """未显式设置时按 default_groups 计算的订阅，与投递逻辑一致。"""
        groups: list[dict[str, str]] = []
        for team in self.store.teams():
            if str(team["platform_id"]) != platform_id:
                continue
            if qq not in notify.team_people(team):
                continue
            if qq in {str(item) for item in team.get("opted_out") or []}:
                continue
            pair = {
                "platform_id": platform_id,
                "group_id": str(team["group_id"]),
            }
            if pair not in groups:
                groups.append(pair)
        return groups


    def _begin_panel_progress(
        self, key: str, tasks: list[str], *, owner_uid: str = "", **identity
    ):
        self._claim_progress[key] = {
            **identity, "tasks": list(tasks), "current": tasks[0], "results": [],
        }
        target_owner = str(owner_uid or identity.get("owner_qq") or "")

        def report(task: str, status: str | None) -> None:
            row = self._claim_progress.get(key)
            if row is None:
                return
            if status is None:
                row["current"] = task
            else:
                row["results"].append({
                    "task": task, "status": status,
                    "message": panel_task_message(
                        task,
                        status,
                        channel_appid_rejected=self._channel_appid_rejection_active(
                            target_owner, timeutil.today()
                        ),
                    ),
                })
                row["current"] = ""
        return report

    async def panel_claim_personal(self, owner_qq: str):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        rows = [row for row in self.credentials.rows() if row["owner_qq"] == owner_qq]
        route = (await self._resolve_credential_routing(rows)).get(owner_qq, {})
        if route.get("claim_mode") not in {"personal", "no_team"} or not route.get("platform_id") or not route.get("group_id"):
            return error_response("独立成员不存在或投递群已解绑", status_code=404)
        if not self.credentials.usable(owner_qq):
            return error_response(CLAIM_MESSAGES["no_credential"], status_code=400)
        payload = await request.json(default={})
        tasks = self._panel_tasks(payload.get("tasks")) if isinstance(payload, dict) else None
        if tasks is None:
            return error_response("请选择签到任务", status_code=400)
        if self.activity._lock(f"owner:{owner_qq}").locked():
            return error_response("该成员正在领取，请稍后再试", status_code=409)
        now = timeutil.now()
        today = timeutil.today(now)
        minute = now.strftime("%H:%M")
        slot = minute if minute in self._claim_times() else f"panel:{now.isoformat()}"
        if not self.store.begin_owner_claim(owner_qq, slot, day=today):
            return error_response("该领取时刻已执行，请稍后再试", status_code=409)
        key = f"personal:{owner_qq}"
        report = self._begin_panel_progress(key, tasks, owner_qq=owner_qq)
        try:
            result = await self.activity.claim_one_owner(
                owner_qq,
                tasks=tasks,
                points_cache={},
                on_progress=report,
                manual=True,
            )
            self.store.finish_owner_claim(
                owner_qq, slot, str(result["status"]), day=today,
                tasks=result.get("tasks"), rewards=result.get("rewards"),
            )
        except ActivityError:
            self.store.finish_owner_claim(owner_qq, slot, "failed", day=today)
            return error_response("签到执行失败，请稍后重试", status_code=502)
        finally:
            self._claim_progress.pop(key, None)
        if str(result.get("status")) == "invalid_credential":
            await self._notify_pending_invalid_personal_credentials(
                now, daytime_only=True
            )
        rejected_active = self._channel_appid_rejection_active(
            str(result.get("owner_qq") or owner_qq), today
        )
        return json_response({"results": [
            {"task": row["task"], "status": row["status"],
             "message": panel_task_message(
                 row["task"], row["status"], channel_appid_rejected=rejected_active
             )}
            for row in result.get("tasks", [])
        ]})

    async def panel_claim_member(self, team_id: str):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        team = self.store.get_team(team_id)
        if team is None:
            return error_response("小队不存在", status_code=404)
        payload = await request.json(default={})
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("member_id"), str)
            or not payload["member_id"].strip()
        ):
            return error_response("请指定活动成员", status_code=400)
        if team.get("server_team_id") is None:
            return error_response("仅支持已绑定活动服务器的小队", status_code=400)
        tasks = self._panel_tasks(payload.get("tasks"))
        if tasks is None:
            return error_response("请选择签到任务", status_code=400)
        member_id = payload["member_id"].strip()
        mate = (team.get("activity_members") or {}).get(member_id)
        if mate is None:
            return error_response("活动队员不存在", status_code=404)
        uid = mate.get("uid") or ""
        try:
            record = self.credentials.usable(uid) if uid else None
        except CredentialError:
            record = None
        if not record or str(record.get("team_id")) != str(team.get("server_team_id")):
            return error_response(CLAIM_MESSAGES["no_credential"], status_code=400)
        if self.activity._lock(team_id).locked():
            return error_response("该小队正在执行签到，请稍后再试", status_code=409)
        logger.info(
            "[超核签到] command_received command=panel_claim team=%s member=%s tasks=%s",
            team_id,
            member_id,
            ",".join(tasks),
        )
        progress_key = f"{team_id}:{member_id}"
        report = self._begin_panel_progress(
            progress_key, tasks, owner_uid=uid, team_id=team_id, member_id=member_id
        )

        try:
            results = await self.activity.run_panel_tasks(
                team_id, target_qq=uid, tasks=tasks, on_progress=report
            )
        except (ActivityError, TeamError) as error:
            code = error.code if isinstance(error, ActivityError) else "team_conflict"
            logger.info(
                "[超核签到] panel_claim_failed team=%s member=%s code=%s",
                team_id,
                member_id,
                code,
            )
            return error_response("签到执行失败，请稍后重试", status_code=502)
        finally:
            # 任何退出路径都清掉进度，前端不会读到残留的 running 记录。
            self._claim_progress.pop(progress_key, None)
        if any(
            result["task"] in {"daily_checkin", "paid_checkin"}
            and result["status"] == "claimed"
            for result in results
        ):
            # Only daily_checkin (+1) and paid_checkin (+2) change team points.
            await self._refresh_after_claim(team)
        rejected_active = self._channel_appid_rejection_active(uid, timeutil.today())
        return json_response(
            {
                "results": [
                    {
                        "task": result["task"],
                        "status": result["status"],
                        "message": panel_task_message(
                            str(result["task"]),
                            str(result["status"]),
                            channel_appid_rejected=rejected_active,
                        ),
                    }
                    for result in results
                ]
            }
        )

    async def panel_claim_progress(self):
        """返回面板代领的逐项进度；前端轮询本接口刷新任务状态。

        只读内存中的进度表，不做任何活动请求，因此可以高频轮询。
        """
        denied = self._panel_denied()
        if denied is not None:
            return denied
        team_id = str(request.query.get("team_id", "") or "")
        member_id = str(request.query.get("member_id", "") or "")
        owner_qq = str(request.query.get("owner_qq", "") or "")
        if not owner_qq and (not team_id or not member_id):
            return error_response("请指定小队成员或独立成员", status_code=400)
        key = f"personal:{owner_qq}" if owner_qq else f"{team_id}:{member_id}"
        row = self._claim_progress.get(key)
        if row is None:
            return json_response({"running": False})
        return json_response(
            {
                "running": True,
                **{key: row[key] for key in ("team_id", "member_id", "owner_qq") if key in row},
                "tasks": row["tasks"],
                "current": row["current"],
                "results": list(row["results"]),
            }
        )

    @staticmethod
    def _panel_tasks(raw: object) -> list[str] | None:
        """Accept an ordered task array; drop repeats but keep the first position."""
        if not isinstance(raw, list) or not raw or len(raw) > len(PANEL_TASK_IDS):
            return None
        tasks: list[str] = []
        for item in raw:
            if not isinstance(item, str) or item not in PANEL_TASK_IDS:
                return None
            if item not in tasks:
                tasks.append(item)
        return tasks

    async def _refresh_after_claim(self, team: dict) -> None:
        """Refresh team points and gift states after a panel run that changed points."""
        members = await group_members(
            self.context, team["platform_id"], team["group_id"]
        )
        refreshed, _ = await self._refresh_team(team, members)
        await self._refresh_gifts(refreshed, reuse_today_claim=True)
    async def panel_logs(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        raw_limit = request.query.get("limit", "500")
        try:
            limit = max(1, min(int(raw_limit), 500))
        except (TypeError, ValueError):
            limit = 500
        level = str(request.query.get("level", "") or "").upper()
        if level not in {"", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            level = ""
        return json_response({
            "logs": self._log_buffer.snapshot(level=level, limit=limit),
            "limit": limit,
            "level": level,
        })
    @staticmethod
    def _log_manager():
        try:
            from astrbot.core.log import LogManager
        except Exception:
            return None
        if not callable(getattr(LogManager, "get_plugin_log_level", None)) or not callable(
            getattr(LogManager, "set_plugin_log_level", None)
        ):
            return None
        return LogManager

    async def panel_log_level(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        manager = self._log_manager()
        if manager is None:
            return error_response("请在 AstrBot 插件配置中修改", status_code=501)
        try:
            level = manager.get_plugin_log_level(PLUGIN_NAME)
        except Exception:
            return error_response("请在 AstrBot 插件配置中修改", status_code=501)
        return json_response({"log_level": level if isinstance(level, str) else ""})

    async def panel_set_log_level(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        payload = await request.json(default={})
        if not isinstance(payload, dict) or "log_level" not in payload:
            return error_response("请求体必须包含 log_level", status_code=400)
        raw_level = payload.get("log_level")
        if raw_level in (None, ""):
            normalized: str | None = None
        elif isinstance(raw_level, str) and raw_level.upper() in {
            "DEBUG",
            "INFO",
            "WARNING",
            "ERROR",
        }:
            normalized = raw_level.upper()
        else:
            return error_response("日志级别无效", status_code=400)
        manager = self._log_manager()
        if manager is None:
            return error_response("请在 AstrBot 插件配置中修改", status_code=501)
        try:
            manager.set_plugin_log_level(PLUGIN_NAME, normalized)
            current = manager.get_plugin_log_level(PLUGIN_NAME)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        except Exception:
            return error_response("请在 AstrBot 插件配置中修改", status_code=501)
        return json_response({"log_level": current if isinstance(current, str) else ""})


    async def panel_credentials(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        try:
            raw_rows = self.credentials.rows()
        except CredentialError:
            return error_response("凭证存储不可用", status_code=503)
        all_teams = self.store.teams()
        bindings = self.store.settings_snapshot().get("bindings") or []
        pairs = ({(item["platform_id"], item["group_id"]) for item in bindings} | {
            (team["platform_id"], team["group_id"]) for team in all_teams
        }) if raw_rows else set()
        group_names = await self._group_names(pairs)
        labels_by_pair: dict[tuple[str, str], dict[str, str]] = {}
        member_ids_by_pair: dict[tuple[str, str], set[str]] = {}
        for pair in sorted(pairs):
            members = await self._panel_group_members(*pair)
            labels_by_pair[pair] = {
                str(member["user_id"]): str(member.get("card") or member.get("nickname") or "").strip()
                for member in members or []
                if member.get("user_id") is not None
                and str(member.get("card") or member.get("nickname") or "").strip()
            }
            member_ids_by_pair[pair] = {
                str(member["user_id"])
                for member in members or []
                if isinstance(member, dict) and member.get("user_id") is not None
            }
        routing = await self._resolve_credential_routing(
            raw_rows, member_ids_by_pair=member_ids_by_pair
        )
        today_claims = self.store.owner_claims_today(timeutil.today(timeutil.now()))
        rows = []
        for row in raw_rows:
            owner_qq = str(row.get("owner_qq") or "")
            initiator_qq = str(row.get("initiator_qq") or owner_qq)
            team_id_str = (
                str(row["team_id"]) if row.get("team_id") is not None else None
            )
            matched_team = next(
                (
                    team
                    for team in all_teams
                    if team.get("server_team_id") is not None
                    and str(team.get("server_team_id")) == team_id_str
                ),
                None,
            ) if team_id_str is not None else None
            mate = next(
                (
                    item
                    for item in (matched_team or {}).get("activity_members", {}).values()
                    if item.get("uid") == owner_qq
                ),
                None,
            )
            nickname = str(row.get("nickname") or (mate or {}).get("name") or "").strip()
            avatar = str(row.get("avatar") or (mate or {}).get("avatar") or "").strip()
            initiator_label = ""
            if matched_team is not None:
                pair = (matched_team["platform_id"], matched_team["group_id"])
                initiator_label = labels_by_pair.get(pair, {}).get(initiator_qq, "")
            if not initiator_label:
                for pair in sorted(pairs):
                    initiator_label = labels_by_pair.get(pair, {}).get(initiator_qq, "")
                    if initiator_label:
                        break
            route_info = routing.get(owner_qq) or {
                "claim_mode": "inactive",
                "platform_id": None,
                "group_id": None,
                "notify_qq": initiator_qq,
                "failure_notify": False,
            }
            delivery_pair = (
                (str(route_info["platform_id"]), str(route_info["group_id"]))
                if route_info.get("platform_id") and route_info.get("group_id")
                else None
            )
            cred_platform = self._owner_platform(
                owner_qq,
                preferred_platform=route_info.get("platform_id") or (
                    str(matched_team["platform_id"])
                    if matched_team and route_info.get("claim_mode") == "team" else None
                ),
            )
            sc_meta = self._supercore_identity_meta(cred_platform, owner_qq)
            rows.append(
                {
                    **row,
                    "platform_id": cred_platform,
                    "nickname": nickname or owner_qq,
                    "avatar": avatar,
                    "initiator_qq": initiator_qq,
                    "initiator_label": initiator_label or initiator_qq,
                    "initiator_avatar": (
                        f"https://q1.qlogo.cn/g?b=qq&nk={initiator_qq}&s=100"
                        if initiator_qq
                        else ""
                    ),
                    "claim_mode": route_info["claim_mode"],
                    "delivery_platform_id": route_info["platform_id"],
                    "delivery_group_id": route_info["group_id"],
                    "delivery_group_name": (
                        group_names.get(delivery_pair) if delivery_pair else None
                    ),
                    "failure_notify": bool(route_info.get("failure_notify", True)),
                    "paid_checkin": self._member_paid_checkin_enabled(
                        cred_platform, owner_qq, str(route_info.get("notify_qq") or initiator_qq)
                    ),
                    "reminder_windows": list(
                        route_info.get("reminder_windows") or []
                    ),
                    "workday_dnd": bool(route_info.get("workday_dnd", False)),
                    "today_claim": today_claims.get(owner_qq),
                    "supercore_reward_times": self.store.supercore_reward_times(
                        cred_platform, owner_qq
                    ),
                    **sc_meta,
                }
            )
        default_sc_times = self.store.supercore_schedule_times()
        return json_response(
            {
                "credentials": rows,
                "consent_text": CONSENT_TEXT,
                "supercore_reward_tasks": [
                    {
                        "id": task["id"],
                        "label": task["label"],
                        "default_time": "global" if task["default_time"] else "",
                        "default_times": list(default_sc_times) if task["default_time"] else [],
                    }
                    for task in SUPERCORE_REWARD_TASKS
                ],
            }
        )

    async def panel_check_credentials(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        try:
            return json_response(await self._check_credentials(force=True))
        except ActivityError as error:
            return error_response(str(error), status_code=409)
        except CredentialError:
            return error_response("凭证存储不可用", status_code=503)

    async def panel_credential_login(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        try:
            payload = await request.json(default={})
            if not isinstance(payload, dict):
                return error_response("登录请求格式无效", status_code=400)
            username = request.username
            action = payload.get("action")
            if action == "prepare":
                owner = payload.get("owner_qq")
                if not isinstance(owner, str):
                    return error_response("请选择凭证账号", status_code=400)
                result = self._panel_login.prepare(username, owner, self._owner_platform(owner))
            elif action == "start":
                result = self._panel_login.start(
                    username, payload.get("session_id"), payload.get("channel"), payload.get("confirmed")
                )
            elif action == "refresh":
                result = await self._panel_login.restart(username, payload.get("session_id"))
            elif action == "cancel":
                result = await self._panel_login.cancel(username, payload.get("session_id"))
            else:
                return error_response("未知的登录操作", status_code=400)
            return json_response(result)
        except PanelLoginError as exc:
            return error_response(str(exc), status_code=exc.status)
        except ActivityNotConfigured as exc:
            return error_response(str(exc), status_code=409)
        except CredentialError:
            return error_response("凭证存储不可用", status_code=503)
        except Exception:
            return error_response("无法处理登录请求，请刷新列表后重试", status_code=502)

    async def panel_credential_login_status(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        try:
            session = self._panel_login.get(request.username, request.query.get("session_id"))
            return json_response(self._panel_login.public(session))
        except PanelLoginError as exc:
            return error_response(str(exc), status_code=exc.status)

    async def panel_save_credential(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        try:
            payload = await request.json(default={})
            if not isinstance(payload, dict) or payload.get("confirmed") is not True:
                return error_response("请先阅读影响范围并勾选确认", status_code=400)
            owner, content = payload.get("owner_qq"), payload.get("content")
            if not isinstance(owner, str) or not owner.isascii() or not owner.isdigit() or not 5 <= len(owner) <= 12:
                return error_response("请填写有效的所有者 QQ", status_code=400)
            headers = parse_headers(content)
            metadata = await verify_owner(headers, owner, scope=self._activity_scope())
            await self._panel_login.cancel_owner(owner)
            await self._cancel_login(owner)
            self.credentials.save(owner, headers, consent_at=timeutil.now().isoformat(), **metadata)
            headers.clear()
            await self._refresh_after_login(owner)
            return json_response({"saved": True})
        except ActivityNotConfigured as exc:
            return error_response(str(exc), status_code=409)
        except CredentialError as exc:
            return error_response(str(exc), status_code=400)
        except Exception:
            return error_response("凭证录入失败，请稍后重试", status_code=502)

    async def panel_delete_credential(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        try:
            payload = await request.json(default={})
            owner = payload.get("owner_qq") if isinstance(payload, dict) else None
            if not isinstance(owner, str):
                return error_response("请填写所有者 QQ", status_code=400)
            await self._panel_login.cancel_owner(owner)
            return json_response({"deleted": await self._delete_credential(owner)})
        except CredentialError:
            return error_response("凭证删除失败", status_code=503)
def _validate_command_specs() -> None:
    registered = SupercoreCheckin.registered_subcommands()
    spec_map = {f"{spec['group']} {spec['name']}": spec["handler"] for spec in SUPERCORE_COMMAND_SPECS}
    if len(spec_map) != len(SUPERCORE_COMMAND_SPECS):
        raise RuntimeError("Duplicate command names in SUPERCORE_COMMAND_SPECS")
    if registered != spec_map:
        raise RuntimeError(
            f"Command spec mismatch: registered={sorted(registered)} specs={sorted(spec_map)}"
        )


_validate_command_specs()
