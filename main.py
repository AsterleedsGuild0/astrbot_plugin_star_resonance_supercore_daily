from __future__ import annotations

import asyncio
import re
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

import astrbot.api.message_components as Comp
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, register
from astrbot.api.web import error_response, json_response, request
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

from .core import avatars, binding, cards, permissions, reminder, rewards, timeutil
from .core.activity import ActivityError, ActivityService
from .core.binding import BoundGroupFilter, CredentialMessageFilter
from .core.credentials import CONSENT_SECTIONS, CONSENT_TEXT, CredentialError, CredentialStore, parse_headers, verify_owner
from .core.qr_login import QRLogin
from .core.onebot import bot_self_id, group_members, membership_check
from .core.scheduler import ReminderScheduler
from .core.store import SettingsError, Store, TeamError

PLUGIN_NAME = "astrbot_plugin_star_resonance_supercore_checkin"
PLUGIN_VERSION = "v0.5.0"
COMMAND_GROUP = "超核"
# 提前执行命令与被动回复；扫码轮询独立任务，不阻塞高优先级事件处理。
# 凭证交互停止后续传播，防止同意回复被 LLM 或其他插件继续处理。
HANDLER_PRIORITY = 100_000


def _base_url(url: str) -> str:
    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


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
        self.credentials = CredentialStore(data_dir)
        self.activity = ActivityService(self.store, self.credentials)
        self._reminder_locks: dict[str, asyncio.Lock] = {}
        self._login_sessions: dict[str, dict[str, Any]] = {}
        self._member_cache: dict[tuple[str, str], tuple[float, set[str]]] = {}
        binding.consent_pending = self._consent_pending
        self._scheduler = ReminderScheduler(
            lambda now: timeutil.next_fire(now, self._reminder_times()), self._run_reminders
        )
        self._congrats_scheduler = ReminderScheduler(self._next_end, self._run_congrats)
        for route, handler, method in (
            ("overview", self.panel_overview, "GET"),
            ("bots", self.panel_bots, "GET"),
            ("groups", self.panel_groups, "GET"),
            ("bindings", self.panel_bindings, "POST"),
            ("groups/toggle", self.panel_toggle_group, "POST"),
            ("settings", self.panel_save_settings, "POST"),
            ("teams/<team_id>/delete", self.panel_delete_team, "POST"),
            ("teams/<team_id>/points", self.panel_sync_points, "POST"),
            ("teams/<team_id>/members", self.panel_team_members, "GET"),
            ("teams/<team_id>/mapping", self.panel_map_member, "POST"),
            ("credentials", self.panel_credentials, "GET"),
            ("credentials", self.panel_save_credential, "POST"),
            ("credentials/delete", self.panel_delete_credential, "POST"),
        ):
            context.register_web_api(
                f"/{PLUGIN_NAME}/panel/{route}", handler, [method], "超核签到管理"
            )

    async def initialize(self) -> None:
        self._scheduler.start()
        self._congrats_scheduler.start()
        logger.info("[超核签到] 插件已启动")

    async def terminate(self) -> None:
        await self._scheduler.stop()
        await self._congrats_scheduler.stop()
        for owner in list(self._login_sessions):
            await self._cancel_login(owner)
        self._member_cache.clear()
        binding.consent_pending = lambda platform, sender: False

    # ---------------------------------------------------------------- 通用

    def _reminder_times(self) -> list[str]:
        return list(self.store.settings_snapshot().get("reminder_times") or [])

    def _next_end(self, now):
        end = timeutil.parse_datetime(self.store.settings_snapshot()["activity_end"])
        return end if end and end > now else None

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
        return f"{self._wake_prefix(umo)}{COMMAND_GROUP} {sub}"

    def _event_ids(self, event: AstrMessageEvent) -> tuple[str, str, str, str]:
        # AstrBot 开启 unique_session 时群消息的 UMO 会按发送者拆分，小队数据统一用群级 UMO。
        platform_id = str(event.get_platform_id() or "")
        group_id = str(event.get_group_id() or "")
        umo = f"{platform_id}:GroupMessage:{group_id}" if group_id else event.unified_msg_origin
        return umo, platform_id, group_id, str(event.get_sender_id() or "")

    def _enabled(self, umo: str) -> bool:
        return self.store.is_group_enabled(umo)

    def _team_for(self, umo: str, qq: str) -> dict[str, Any] | None:
        return self.store.team_of_member(umo, qq)

    def _validate_link(self, link: str) -> str | None:
        settings = self.store.settings_snapshot()
        expected = settings.get("activity_url") or ""
        if not link.lower().startswith(("http://", "https://")):
            return "小队链接必须以 http:// 或 https:// 开头"
        if expected and _base_url(link) != _base_url(expected):
            return "小队链接必须指向本期活动页"
        parts = urlsplit(link)
        query = parse_qs(parts.query, keep_blank_values=True)
        codes = query.get("team_inv_code", [])
        if len(codes) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", codes[0]):
            return "小队链接必须带有效的 team_inv_code"
        if set(query) != {"team_inv_code"} or parts.fragment:
            return "请使用只含 team_inv_code 的公开小队链接，不要携带其他查询参数。"
        return None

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
        try:
            refreshed = await self.activity.refresh(
                team["team_id"], members, owner_qq=owner_qq, slot=slot
            )
            return refreshed, None
        except (ActivityError, TeamError) as exc:
            code = exc.code if isinstance(exc, ActivityError) else "team_conflict"
            logger.info("[超核签到] stage=team_refresh code=%s success=false", code)
            return self.store.get_team(team["team_id"]) or team, str(exc)

    async def _refresh_gifts(self, team):
        try:
            return await self.activity.refresh_gifts(team["team_id"])
        except (ActivityError, TeamError) as exc:
            code = exc.code if isinstance(exc, ActivityError) else "team_conflict"
            logger.info("[超核签到] stage=gift_refresh code=%s success=false", code)
            current = self.store.get_team(team["team_id"]) or team
            return {**current, "gift_states": {}}

    async def _refresh_after_login(
        self, owner: str, platform_id: str | None = None
    ) -> None:
        team = next(
            (
                candidate
                for candidate in self.store.teams()
                if (
                    any(
                        mate.get("uid") == owner
                        for mate in candidate.get("activity_members", {}).values()
                    )
                    if candidate.get("server_team_id") is not None
                    else owner in candidate.get("members", [])
                )
                and (platform_id is None or candidate["platform_id"] == platform_id)
            ),
            None,
        )
        if not team:
            return
        if not self.store.is_bound(team["platform_id"], team["group_id"]):
            return
        members = await group_members(
            self.context, team["platform_id"], team["group_id"]
        )
        if members is None or owner not in {
            str(item.get("user_id")) for item in members
        }:
            return
        team, _ = await self._refresh_team(team, members, owner_qq=owner)
        await self._refresh_gifts(team)

    # ---------------------------------------------------------------- 指令：群管理

    def _consent_pending(self, platform_id: str, owner: str) -> bool:
        session = self._login_sessions.get(owner)
        return bool(
            session and session["platform_id"] == platform_id
            and session["notice_ready"] and session["task"] is None
            and session["expires"] > time.monotonic()
        )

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
        bound = {(item["platform_id"], item["group_id"])
                 for item in self.store.settings_snapshot()["bindings"]}
        self._member_cache = {key: value for key, value in self._member_cache.items() if key in bound}
        for pair in sorted(pairs):
            cached = self._member_cache.get(pair)
            if cached and cached[0] > time.monotonic() and owner in cached[1]:
                return True
            # 缓存过期、首次请求或名单未命中，都只重拉一次。
            members = await group_members(self.context, *pair)
            if members is None:
                self._member_cache.pop(pair, None)
                return False
            ids = {str(item["user_id"]) for item in members if item.get("user_id") is not None}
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

    @filter.custom_filter(CredentialMessageFilter, False)
    @filter.event_message_type(filter.EventMessageType.ALL, priority=HANDLER_PRIORITY)
    async def credential_message(self, event: AstrMessageEvent):
        """拦截群内凭证，或接收本次私聊登录的明确同意。"""
        if event.get_group_id():
            if binding.suspected_credential(event.get_message_str()):
                event.stop_event()
                yield event.plain_result("疑似账号凭证，请发送者立即撤回。群内不接收、不保存凭证，请使用私聊扫码或管理页面。")
            return
        owner = str(event.get_sender_id() or "")
        platform_id = str(event.get_platform_id() or "")
        if event.get_message_str().strip() != "同意" or not self._consent_pending(platform_id, owner):
            return
        event.stop_event()
        if not await self._login_allowed(event):
            await self._cancel_login(owner)
            return
        # 成员查询期间可能收到第二个同意或删除请求，再核对会话。
        if not self._consent_pending(platform_id, owner):
            return
        session = self._login_sessions[owner]
        session["consent_at"] = timeutil.now().isoformat()
        session["expiry"].cancel()
        session["task"] = asyncio.create_task(self._complete_login(event, owner, session))

    async def _complete_login(self, event, owner: str, session: dict[str, Any]) -> None:
        async def exchange():
            async with QRLogin() as login:
                png = await login.start()
                # OneBot 的内存 base64 图片，不经过渲染、临时文件或主动投递入口。
                await event.send(event.chain_result([Comp.Image.fromBytes(png)]))
                del png
                headers, metadata = await login.finish(owner)
                self.credentials.save(
                    owner, headers, consent_at=session["consent_at"], **metadata
                )
                headers.clear()
            await self._refresh_after_login(owner, session["platform_id"])
            await event.send(event.plain_result("凭证已加密保存，身份已核对。可私聊发送 超核 删除凭证 删除；取消授权请到 QQ 授权管理。"))

        try:
            await asyncio.wait_for(exchange(), timeout=600)
        except CredentialError as exc:
            logger.info(
                "[超核签到] credential_stage=%s status=%s success=false",
                exc.stage,
                exc.status,
            )
            await self._login_reply(event, str(exc))
        except asyncio.TimeoutError:
            await self._login_reply(event, "扫码等待超时，请重新发送 超核 登录；也可改用管理面板录入。")
        except Exception:
            logger.info("[超核签到] credential_stage=delivery success=false")
            await self._login_reply(event, "登录流程未完成，请重新发送 超核 登录，或改用管理面板录入。")
        finally:
            if self._login_sessions.get(owner) is session:
                self._login_sessions.pop(owner, None)

    @staticmethod
    async def _login_reply(event, message: str) -> None:
        try:
            await event.send(event.plain_result(message))
        except Exception:
            logger.info("[超核签到] credential_stage=delivery success=false")

    @filter.custom_filter(BoundGroupFilter, False)
    @filter.command_group(COMMAND_GROUP)
    def supercore(self):
        """超核小队签到"""

    @supercore.command("登录", priority=HANDLER_PRIORITY)
    async def cmd_login(self, event: AstrMessageEvent):
        """仅在已绑定 Bot 的群成员主动私聊时开始登录。"""
        membership_started = time.monotonic()
        if not await self._login_allowed(event):
            return
        membership_elapsed = time.monotonic() - membership_started
        logger.info(
            "[超核签到] stage=consent_membership success=true over_2s=%s over_10s=%s",
            str(membership_elapsed > 2).lower(),
            str(membership_elapsed > 10).lower(),
        )
        event.stop_event()
        owner = str(event.get_sender_id())
        if owner in self._login_sessions:
            yield event.plain_result("已有进行中的登录，请在原私聊完成同意或扫码；也可发送 超核 删除凭证 取消。")
            return
        session = {
            "platform_id": str(event.get_platform_id()),
            "expires": time.monotonic() + 600, "task": None, "notice_ready": False,
        }
        self._login_sessions[owner] = session

        def expire_consent():
            if self._login_sessions.get(owner) is session and session["task"] is None:
                self._login_sessions.pop(owner, None)

        session["expiry"] = asyncio.get_running_loop().call_later(600, expire_consent)
        theme = self.store.settings_snapshot().get("card_theme", "light")
        template = cards.CONSENT_TEMPLATES.get(theme, cards.CONSENT_TEMPLATES["light"])
        render_started = time.monotonic()
        card = await self._render_card((template, {"sections": CONSENT_SECTIONS}))
        render_elapsed = time.monotonic() - render_started
        logger.info(
            "[超核签到] stage=consent_render success=%s over_2s=%s over_10s=%s",
            str(bool(card)).lower(),
            str(render_elapsed > 2).lower(),
            str(render_elapsed > 10).lower(),
        )
        if self._login_sessions.get(owner) is not session:
            return
        instruction = "愿意提交的话，请在 10 分钟内回复「同意」，再用当前 QQ 扫码。"
        # 停止传播后框架可能不再恢复生成器；发布回复前必须提交待确认状态。
        session["notice_ready"] = True
        if card:
            image = Comp.Image.fromURL(card) if card.startswith("http") else Comp.Image.fromFileSystem(card)
            yield event.chain_result([image, Comp.Plain(instruction)])
        else:
            yield event.plain_result(CONSENT_TEXT + "\n\n" + instruction)

    async def _delete_credential(self, owner: str) -> bool:
        await self._cancel_login(owner)
        deleted = self.credentials.delete(owner)
        for team in self.store.teams():
            self.store.clear_owner_observations(team["team_id"], owner)
        return deleted

    @supercore.command("删除凭证", priority=HANDLER_PRIORITY)
    async def cmd_delete_credential(self, event: AstrMessageEvent):
        if event.get_group_id() or str(event.get_platform_id()) not in self._platforms():
            return
        # 删除是所有者的撤回权，不因离群或解绑而剥夺。
        event.stop_event()
        owner = str(event.get_sender_id())
        try:
            await self._delete_credential(owner)
        except CredentialError:
            yield event.plain_result("凭证删除失败，请联系管理员。")
            return
        yield event.plain_result("已删除本人的插件凭证并取消进行中的登录。要撤销应用授权，请在 QQ 授权管理中取消对应用 101813972 的授权。")

    @supercore.command("开启", priority=HANDLER_PRIORITY)
    async def cmd_enable(self, event: AstrMessageEvent):
        umo, platform_id, group_id, _ = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not await permissions.can_manage_group(event):
            yield event.plain_result("需要群主、群管理员或 Bot 管理员才能开启")
            return
        self.store.set_group(umo, platform_id, group_id, True)
        yield event.plain_result(
            f"已开启超核签到提醒。队员先私聊 Bot 登录，再发送 {self._cmd(umo, '建队 <小队链接>')} 登记小队"
        )

    @supercore.command("关闭", priority=HANDLER_PRIORITY)
    async def cmd_disable(self, event: AstrMessageEvent):
        umo, _, group_id, _ = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        if not await permissions.can_manage_group(event):
            yield event.plain_result("需要群主、群管理员或 Bot 管理员才能关闭")
            return
        self.store.set_group(umo, "", group_id, False)
        yield event.plain_result("已关闭本群超核签到提醒，小队记录保留")

    @supercore.command("删除小队", priority=HANDLER_PRIORITY)
    async def cmd_delete_team(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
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
        yield event.plain_result(f"已删除小队 {team.get('name') or team['team_id']}")

    # ---------------------------------------------------------------- 指令：小队

    @supercore.command("建队", priority=HANDLER_PRIORITY)
    async def cmd_create_team(self, event: AstrMessageEvent, link: str = ""):
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        if not link:
            yield event.plain_result(f"用法：{self._cmd(umo, '建队 <小队链接>')}")
            return
        error = self._validate_link(link)
        if error:
            yield event.plain_result(error)
            return
        credential = self.credentials.get(sender)
        if not credential or credential["invalid"] or not credential["verified"]:
            yield event.plain_result("先私聊 Bot 发送 超核 登录")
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
                name=f"{event.get_sender_name() or '超核队员'} 的小队",
                link=link,
                group_members=members,
            )
        except (TeamError, ActivityError) as exc:
            yield event.plain_result(str(exc))
            return
        yield event.plain_result(
            f"已绑定活动服务器小队，小队积分 {self.store.points(team)} 分。"
            f"已自动加入 {len(team['members'])} 名对应队员。"
            f"未对应的活动队员可先查看 {self._cmd(umo, '状态')}，"
            f"再发送 {self._cmd(umo, '对应 <序号> @某人')}。"
        )

    @supercore.command("链接", priority=HANDLER_PRIORITY)
    async def cmd_set_link(self, event: AstrMessageEvent, link: str = ""):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        error = self._validate_link(link)
        if error:
            yield event.plain_result(error)
            return
        self.store.update_team(team["team_id"], link=link)
        yield event.plain_result("已更新小队链接")

    @supercore.command("同步", priority=HANDLER_PRIORITY)
    async def cmd_sync(self, event: AstrMessageEvent, points: int = -1):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        if points != -1:
            if team.get("server_team_id") is not None:
                yield event.plain_result(
                    "服务器小队不接受手动积分，请发送 超核 同步 从活动服务器刷新。"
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
        team = await self._refresh_gifts(team)
        yield event.plain_result(
            f"已从活动服务器刷新，小队积分 {self.store.points(team)} 分。"
        )

    @supercore.command("对应", priority=HANDLER_PRIORITY)
    async def cmd_map_member(self, event: AstrMessageEvent, number: int = 0):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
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
                "先查看 超核 状态 中的序号，再发送 超核 对应 <序号> @某人"
            )
            return
        members = await group_members(
            self.context, team["platform_id"], team["group_id"]
        )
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

    @supercore.command("加入", priority=HANDLER_PRIORITY)
    async def cmd_join(self, event: AstrMessageEvent, text: str = ""):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        teams = self.store.teams(umo)
        if not teams:
            yield event.plain_result(f"本群还没有小队，先发送 {self._cmd(umo, '建队 <小队链接>')}")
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
            yield event.plain_result("没有唯一对应的小队，请先由队员使用 超核 对应 <序号> @某人。")
            return
        try:
            self.store.join_team(candidates[0]["team_id"], sender)
        except TeamError as exc:
            yield event.plain_result(str(exc))
            return
        yield event.plain_result(f"已加入 {candidates[0].get('name') or '小队'}")


    @supercore.command("退出提醒队列", priority=HANDLER_PRIORITY)
    async def cmd_leave(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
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

    @supercore.command("解散", priority=HANDLER_PRIORITY)
    async def cmd_dissolve(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        self.store.delete_team(team["team_id"])
        yield event.plain_result("已解散小队")

    # ---------------------------------------------------------------- 指令：签到

    async def _confirm_checkin(self, team, sender):
        if team.get("server_team_id") is None:
            self.store.mark_done(team["team_id"], sender, "manual")
            return "已记录：今天已签到"
        members = await group_members(
            self.context, team["platform_id"], team["group_id"]
        )
        team, _ = await self._refresh_team(team, members)
        team = await self._refresh_gifts(team)
        rows = reminder.member_rows(team, {}, today=timeutil.today())
        row = next((row for row in rows if row.get("qq") == sender), {})
        return {
            "done": "活动服务器已确认：今天已签到。",
            "pending": "活动服务器显示今天尚未签到，请先在活动页完成签到。",
            "unknown": "今天的活动签到状态未知，请本人登录后重试刷新。",
        }[row.get("checkin_status", "unknown")]

    @supercore.command("已签", priority=HANDLER_PRIORITY)
    async def cmd_mark(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        yield event.plain_result(await self._confirm_checkin(team, sender))

    @supercore.command("撤销", priority=HANDLER_PRIORITY)
    async def cmd_unmark(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        if team.get("server_team_id") is not None:
            yield event.plain_result("服务器签到状态不能手动撤销，请刷新活动状态。")
            return
        if not self.store.unmark_done(team["team_id"], sender):
            yield event.plain_result("今天没有可撤销的手动标记")
            return
        yield event.plain_result("已撤销今天的手动标记")

    @supercore.command("状态", priority=HANDLER_PRIORITY)
    async def cmd_status(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not self._bound_event(event):
            return
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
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
        rows = reminder.member_rows(team, day["done"], today=today)
        points = self.store.points(team)
        html = reminder.compose_status_card(
            team=team,
            now=now_dt,
            rows=rows,
            points=points,
            settings=settings,
            notes=[],
            member_labels=self._member_labels(members),
        )
        card = await self._render_card(html)
        if card:
            yield event.chain_result(
                [Comp.Image.fromURL(card) if card.startswith("http") else Comp.Image.fromFileSystem(card)]
            )
            return
        done = sum(row["done"] for row in rows)
        yield event.plain_result(
            f"{team.get('name') or '小队'} 今日已签 {done}/{len(rows)} 人 · 小队 {points} 分"
        )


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
        if not group_id or not self._enabled(umo):
            return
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

    async def _run_reminders(self) -> None:
        now_dt = timeutil.now()
        settings = self.store.settings_snapshot()
        if not timeutil.is_active(now_dt, settings.get("activity_start") or "", settings.get("activity_end") or ""):
            return
        for group in self.store.enabled_groups():
            if not self.store.is_bound(group["platform_id"], group["group_id"]):
                continue
            members = await group_members(self.context, group.get("platform_id", ""), group.get("group_id", ""))
            self_id = await bot_self_id(self.context, group.get("platform_id", ""))
            for team in self.store.teams(group["umo"]):
                await self._remind_team(team, members, self_id, now_dt, settings)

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
            if current is not None:
                await self._send_team_reminder(
                    current, members, self_id, now_dt, settings
                )

    async def _send_team_reminder(self, team, members, self_id, now_dt, settings) -> None:
        if not self.store.is_bound(team["platform_id"], team["group_id"]) or not self._enabled(team["umo"]):
            return
        ok, present, reason = membership_check(members, self_id, team)
        if not ok:
            logger.info("[超核签到] stage=reminder_preflight reason=%s", reason)
            return
        today = timeutil.today(now_dt)
        if team.get("server_team_id") is not None:
            team, _ = await self._refresh_team(
                team, members, slot=now_dt.isoformat(timespec="minutes")
            )
            team = await self._refresh_gifts(team)
        day = self.store.day_record(team["team_id"], today)
        invalid_owners = list(team.get("pending_invalid_owners") or [])
        present_ids = {str(item.get("user_id")) for item in members or []}
        rows = reminder.member_rows(team, day["done"], today=today)
        pending = [qq for qq in reminder.pending_members(rows) if qq in present_ids]
        points = self.store.points(team)
        reward_notices = []
        if team.get("server_team_id") is not None:
            for member_id, mate in team.get("activity_members", {}).items():
                qq = mate.get("reminder_qq")
                if (
                    qq not in present_ids
                    or qq not in team["members"]
                    or qq in team.get("opted_out", [])
                ):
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
                eligible = []
                if now_dt.day >= 8 and state.get("status") == "pending":
                    eligible.append("成行礼")
                for tier in rewards.TIER_VALUES:
                    if (
                        points >= tier
                        and state.get("rewards", {}).get(str(tier)) == "unclaimed"
                    ):
                        eligible.append(f"{tier} 分档礼包")
                if eligible:
                    reward_notices.append((qq, eligible))
        all_done = bool(rows) and all(row["done"] for row in rows)
        if (
            day["all_done_sent"]
            and all_done
            and not invalid_owners
            and not reward_notices
        ):
            return
        card_url = await self._render_card(
            reminder.compose_status_card(
                team=team,
                now=now_dt,
                rows=rows,
                points=points,
                settings=settings,
                notes=[],
                member_labels=self._member_labels(members),
            )
        )
        chain: list[Any] = []
        if all_done and not day["all_done_sent"]:
            chain.append(
                Comp.Plain(
                    reminder.all_done_text(
                        team.get("name") or "小队",
                        self.store.monthly_checkins(team["team_id"]),
                        len(rows),
                        verified=team.get("server_team_id") is not None,
                    )
                )
            )
        elif pending:
            chain.append(
                Comp.Plain(
                    f"{reminder.REMINDER_MARKER}{team.get('name') or '小队'} 今天尚未签到："
                )
            )
            chain.extend(Comp.At(qq=qq) for qq in pending)
            chain.append(
                Comp.Plain(
                    "\n完成后发送 " + self._cmd(team["umo"], "已签") + " 刷新状态。"
                )
            )
        elif not all_done:
            chain.append(
                Comp.Plain(
                    f"{reminder.REMINDER_MARKER}小队签到状态：未对应或退出提醒的队员不会被 @。"
                )
            )
        for qq, eligible in reward_notices:
            chain.append(Comp.Plain("\n"))
            chain.append(Comp.At(qq=qq))
            chain.append(Comp.Plain(" " + "、".join(eligible) + "已满足条件且尚未领取，请前往活动页领取。"))
        if invalid_owners:
            targets = dict.fromkeys(
                [
                    *invalid_owners,
                    team.get("captain_qq"),
                    team.get("registrant"),
                ]
            )
            chain.append(
                Comp.Plain(
                    "\n活动凭证已失效，请凭证所有者重新私聊 Bot 发送 超核 登录。"
                )
            )
            chain.extend(Comp.At(qq=qq) for qq in targets if qq in present_ids)
        if card_url:
            chain.append(
                Comp.Image.fromURL(card_url)
                if card_url.startswith("http")
                else Comp.Image.fromFileSystem(card_url)
            )
        if team.get("link"):
            chain.append(Comp.Plain("\n" + team["link"]))
        if await self._send_chain(team["umo"], chain):
            self.store.mark_reminder_sent(team["team_id"], today)
            if all_done:
                self.store.mark_all_done_sent(team["team_id"])
            if invalid_owners:
                self.store.acknowledge_invalid_owners(team["team_id"], invalid_owners)

    async def _run_congrats(self) -> None:
        for team in self.store.teams():
            if not self.store.is_bound(team["platform_id"], team["group_id"]) or not self._enabled(team["umo"]):
                continue
            points = self.store.points(team)
            if team.get("congrats_sent") or points < 100:
                continue
            members = await group_members(self.context, team["platform_id"], team["group_id"])
            self_id = await bot_self_id(self.context, team["platform_id"])
            if not membership_check(members, self_id, team)[0]:
                continue
            if team.get("server_team_id") is not None:
                team = await self._refresh_gifts(team)
            card = await self._render_card(reminder.compose_congrats_card(
                team=team, today=timeutil.today(), points=points,
                member_days=self.store.member_checkin_days(team["team_id"]),
                member_labels=self._member_labels(members),
                settings=self.store.settings_snapshot(),
            ))
            chain = [Comp.Plain(f"【超核签到】{team.get('name') or '小队'} 本月集结助力达到 {points} 分")]
            if card:
                chain.append(Comp.Image.fromURL(card) if card.startswith("http") else Comp.Image.fromFileSystem(card))
            if await self._send_chain(team["umo"], chain):
                self.store.update_team(team["team_id"], congrats_sent=True)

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
        enabled = {(g["platform_id"], g["group_id"]) for g in self.store.enabled_groups()}
        return [
            {
                **item,
                "enabled": (item["platform_id"], item["group_id"]) in enabled,
                "team_count": sum(
                    team["platform_id"] == item["platform_id"] and team["group_id"] == item["group_id"]
                    for team in teams
                ),
            }
            for item in self.store.settings_snapshot()["bindings"]
        ]

    async def _group_names(self, pairs: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
        """先按平台调 get_group_list，未拿到群名的群再单独调 get_group_info。"""
        names: dict[tuple[str, str], str] = {}
        platforms = self._platforms()
        for platform_id in sorted({platform_id for platform_id, _ in pairs}):
            inst = platforms.get(platform_id)
            if inst is None:
                continue
            try:
                groups = await asyncio.wait_for(inst.bot.call_action("get_group_list"), timeout=10)
            except Exception:
                logger.debug("[超核签到] panel_group_names_failed")
                continue
            if isinstance(groups, dict):
                groups = groups.get("data")
            for group in groups if isinstance(groups, list) else []:
                if isinstance(group, dict) and group.get("group_id") is not None:
                    name = str(group.get("group_name") or "").strip()
                    if name:
                        names[(platform_id, str(group["group_id"]))] = name
        for platform_id, group_id in sorted(pairs):
            if names.get((platform_id, group_id)) or platform_id not in platforms:
                continue
            try:
                info = await asyncio.wait_for(
                    platforms[platform_id].bot.call_action("get_group_info", group_id=int(group_id)),
                    timeout=5,
                )
            except Exception:
                continue
            if isinstance(info, dict) and "data" in info:
                info = info.get("data")
            if isinstance(info, dict):
                name = str(info.get("group_name") or "").strip()
                if name:
                    names[(platform_id, group_id)] = name
        return names

    async def panel_overview(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        now = timeutil.now()
        today = timeutil.today(now)
        settings = self.store.settings_snapshot()
        settings.pop("bindings", None)
        end = timeutil.parse_datetime(settings["activity_end"])
        next_reminder = timeutil.next_fire(now, settings["reminder_times"])
        all_teams = self.store.teams()
        bindings = self._binding_rows()
        names = await self._group_names(
            {(item["platform_id"], item["group_id"]) for item in bindings}
            | {(team["platform_id"], team["group_id"]) for team in all_teams}
        )
        labels: dict[tuple[str, str], dict[str, str]] = {}
        for pair in {(team["platform_id"], team["group_id"]) for team in all_teams}:
            labels[pair] = self._member_labels(await group_members(self.context, *pair))
        teams = []
        for team in all_teams:
            if team.get("server_team_id") is not None and self.store.is_bound(
                team["platform_id"], team["group_id"]
            ):
                team = await self._refresh_gifts(team)
            pair = (team["platform_id"], team["group_id"])
            day = self.store.day_record(team["team_id"], today)
            points = self.store.points(team)
            members = reminder.member_rows(team, day["done"], today=today)
            for member in members:
                qq = member.get("qq")
                group_label = labels.get(pair, {}).get(qq) or "群成员"
                member["group_label"] = group_label
                member["group_avatar"] = (
                    f"https://q1.qlogo.cn/g?b=qq&nk={qq}&s=100" if qq else ""
                )
                if team.get("server_team_id") is None:
                    member["label"] = group_label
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
                            "link",
                            "formed_on",
                            "server_team_id",
                        )
                    },
                    "group_name": names.get(pair),
                    "bound": self.store.is_bound(*pair),
                    "enabled": self._enabled(team["umo"]),
                    "day_index": reminder.day_index(team.get("formed_on", ""), today),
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
                    "rewards": rewards.tier_metadata(points, embedded=True),
                    "tiers_reached": reminder.tiers_reached(points),
                    "next_tier": next(
                        (tier for tier in rewards.TIER_VALUES if points < tier), None
                    ),
                    "members": members,
                    "done_today": sum(member["done"] for member in members),
                    "member_count": len(members),
                    "congrats_sent": bool(team.get("congrats_sent")),
                }
            )
        for item in bindings:
            item["group_name"] = names.get((item["platform_id"], item["group_id"]))
        return json_response({
            "version": PLUGIN_VERSION, "now": now.isoformat(),
            "activity": {
                "start": settings["activity_start"], "end": settings["activity_end"],
                "active": timeutil.is_active(now, settings["activity_start"], settings["activity_end"]),
                "days_left": max(0, (end.date() - now.date()).days) if end else 0,
            },
            "schedule": {"reminder_times": settings["reminder_times"],
                         "next_reminder": next_reminder.isoformat() if next_reminder else None},
            "settings": settings, "bindings": bindings, "teams": teams,
        })

    async def panel_bots(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        bots = []
        for platform_id, inst in self._platforms().items():
            row = {"platform_id": platform_id, "status": str(inst.status.value),
                   "self_id": None, "nickname": None}
            try:
                info = await asyncio.wait_for(inst.bot.call_action("get_login_info"), timeout=5)
                if isinstance(info, dict) and "data" in info:
                    info = info["data"]
                if isinstance(info, dict):
                    row["self_id"] = str(info["user_id"]) if info.get("user_id") is not None else None
                    row["nickname"] = str(info["nickname"]) if info.get("nickname") is not None else None
            except Exception:
                logger.debug("[超核签到] panel_login_info_failed")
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
            groups = await asyncio.wait_for(inst.bot.call_action("get_group_list"), timeout=10)
            if isinstance(groups, dict):
                groups = groups.get("data")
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
        try:
            self.store.update_settings({"bindings": payload["bindings"]})
        except SettingsError as exc:
            return error_response(str(exc), status_code=400)
        return json_response({"bindings": self._binding_rows()})

    async def panel_toggle_group(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象", status_code=400)
        platform_id, group_id = payload.get("platform_id"), payload.get("group_id")
        if not self.store.is_bound(platform_id, group_id):
            return error_response("该群未绑定", status_code=400)
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            return error_response("enabled 必须是布尔值", status_code=400)
        self.store.set_group(f"{platform_id}:GroupMessage:{group_id}", platform_id, group_id, enabled)
        return json_response({"enabled": enabled})

    async def panel_save_settings(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象", status_code=400)
        payload = {key: value for key, value in payload.items() if key != "bindings"}
        try:
            settings = self.store.update_settings(payload)
        except SettingsError as exc:
            return error_response(str(exc), status_code=400)
        await self._scheduler.stop()
        await self._congrats_scheduler.stop()
        self._scheduler.start()
        self._congrats_scheduler.start()
        settings.pop("bindings", None)
        return json_response({"settings": settings})

    async def panel_delete_team(self, team_id: str):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        if not self.store.delete_team(team_id):
            return error_response("小队不存在", status_code=404)
        return json_response({"deleted": team_id})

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

    async def panel_team_members(self, team_id: str):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        team = self.store.get_team(team_id)
        if team is None:
            return error_response("小队不存在", status_code=404)
        if not self.store.is_bound(team["platform_id"], team["group_id"]):
            return error_response("该群未绑定", status_code=400)
        members = await group_members(
            self.context, team["platform_id"], team["group_id"]
        )
        if members is None:
            return error_response("群成员读取失败", status_code=502)
        labels = self._member_labels(members)
        return json_response(
            {
                "members": [
                    {"qq": qq, "label": label if label != qq else "群成员"}
                    for qq, label in labels.items()
                ]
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
            return error_response("请指定活动成员和群成员", status_code=400)
        members = await group_members(
            self.context, team["platform_id"], team["group_id"]
        )
        if members is None:
            return error_response("群成员读取失败，未修改对应关系", status_code=502)
        try:
            self.store.map_member(team_id, payload["member_id"], payload["qq"], members)
        except TeamError as exc:
            return error_response(str(exc), status_code=400)
        return json_response({"mapped": True})

    async def panel_credentials(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        try:
            return json_response({"credentials": self.credentials.rows(), "consent_text": CONSENT_TEXT})
        except CredentialError:
            return error_response("凭证存储不可用", status_code=503)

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
            metadata = await verify_owner(headers, owner)
            await self._cancel_login(owner)
            self.credentials.save(owner, headers, consent_at=timeutil.now().isoformat(), **metadata)
            headers.clear()
            await self._refresh_after_login(owner)
            return json_response({"saved": True})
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
            return json_response({"deleted": await self._delete_credential(owner)})
        except CredentialError:
            return error_response("凭证删除失败", status_code=503)
