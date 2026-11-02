from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

import astrbot.api.message_components as Comp
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, register
from astrbot.api.web import error_response, json_response, request
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

from .core import permissions, reminder, timeutil
from .core.onebot import bot_self_id, group_members, membership_check
from .core.scheduler import ReminderScheduler
from .core.store import MAX_TEAM_MEMBERS, SettingsError, Store, TeamError

PLUGIN_NAME = "astrbot_plugin_star_resonance_supercore_checkin"
COMMAND_GROUP = "超核"


def _base_url(url: str) -> str:
    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


@register(
    PLUGIN_NAME,
    "AsterleedsGuild0",
    "星痕共鸣超核小队签到提醒",
    "0.1.0",
)
class SupercoreCheckin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        data_dir = Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME
        self.store = Store(data_dir)
        self._scheduler = ReminderScheduler(
            self._reminder_times, self._run_reminders
        )
        context.register_web_api(
            f"/{PLUGIN_NAME}/panel/state",
            self.panel_state,
            ["GET"],
            "超核签到管理页面数据",
        )
        context.register_web_api(
            f"/{PLUGIN_NAME}/panel/settings",
            self.panel_save_settings,
            ["POST"],
            "保存超核签到设置",
        )
        context.register_web_api(
            f"/{PLUGIN_NAME}/panel/teams/<team_id>/delete",
            self.panel_delete_team,
            ["POST"],
            "删除超核小队",
        )

    async def initialize(self) -> None:
        self._scheduler.start()
        logger.info("[超核签到] 插件已启动")

    async def terminate(self) -> None:
        await self._scheduler.stop()

    # ---------------------------------------------------------------- 通用

    def _reminder_times(self) -> list[str]:
        return list(self.store.settings_snapshot().get("reminder_times") or [])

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

    def _wake_prefix(self, umo: str) -> str:
        try:
            config = self.context.get_config(umo)
            prefix = config["wake_prefix"][0] if config.get("wake_prefix") else ""
        except Exception:  # noqa: BLE001 - 配置异常时使用占位符
            return "<唤醒词>"
        if not isinstance(prefix, str):
            return "<唤醒词>"
        return prefix

    def _cmd(self, umo: str, sub: str) -> str:
        return f"{self._wake_prefix(umo)}{COMMAND_GROUP} {sub}"

    def _event_ids(self, event: AstrMessageEvent) -> tuple[str, str, str, str]:
        umo = event.unified_msg_origin
        platform_id = str(event.get_platform_id() or "")
        group_id = str(event.get_group_id() or "")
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
        if "team_inv_code" not in parse_qs(urlsplit(link).query):
            return "小队链接必须带 team_inv_code"
        return None

    async def _render_card(self, html: str) -> str | None:
        try:
            return await self.html_render(
                html, {}, options={"full_page": True, "type": "png"}
            )
        except Exception:  # noqa: BLE001 - 渲染失败时降级为纯文本
            logger.exception("[超核签到] 卡片渲染失败")
            return None

    async def _send_chain(self, umo: str, chain: list[Any]) -> None:
        try:
            await self.context.send_message(umo, MessageChain(chain=chain))
        except Exception:  # noqa: BLE001 - 发送失败只记录
            logger.exception(f"[超核签到] 消息发送失败 umo={umo}")

    # ---------------------------------------------------------------- 指令：群管理

    @filter.command_group(COMMAND_GROUP)
    def supercore(self):
        """超核小队签到"""

    @supercore.command("开启")
    async def cmd_enable(self, event: AstrMessageEvent):
        umo, platform_id, group_id, _ = self._event_ids(event)
        if not group_id:
            yield event.plain_result("请在群聊中使用")
            return
        if not await permissions.can_manage_group(event):
            yield event.plain_result("需要群主、群管理员或 Bot 管理员才能开启")
            return
        others = [g for g in self.store.enabled_groups() if g["umo"] != umo]
        if others and not permissions.is_astrbot_admin(event):
            yield event.plain_result(
                f"已在群 {others[0].get('group_id')} 开启，请先在那里关闭，或由 Bot 管理员迁移"
            )
            return
        for group in others:
            self.store.set_group(group["umo"], group.get("platform_id", ""), group.get("group_id", ""), False)
        self.store.set_group(umo, platform_id, group_id, True)
        yield event.plain_result(
            f"已开启超核签到提醒。队员先发送 {self._cmd(umo, '建队 <小队链接>')} 登记小队"
        )

    @supercore.command("关闭")
    async def cmd_disable(self, event: AstrMessageEvent):
        umo, _, group_id, _ = self._event_ids(event)
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        if not await permissions.can_manage_group(event):
            yield event.plain_result("需要群主、群管理员或 Bot 管理员才能关闭")
            return
        self.store.set_group(umo, "", group_id, False)
        yield event.plain_result("已关闭本群超核签到提醒，小队记录保留")

    @supercore.command("删除小队")
    async def cmd_delete_team(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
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

    @supercore.command("建队")
    async def cmd_create_team(self, event: AstrMessageEvent, link: str = "", points: int = 0):
        umo, platform_id, group_id, sender = self._event_ids(event)
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        if not link:
            yield event.plain_result(f"用法：{self._cmd(umo, '建队 <小队链接> [当前积分]')}")
            return
        error = self._validate_link(link)
        if error:
            yield event.plain_result(error)
            return
        if points < 0:
            yield event.plain_result("当前积分不能为负数")
            return
        try:
            team = self.store.create_team(
                umo=umo,
                platform_id=platform_id,
                group_id=group_id,
                registrant=sender,
                name=f"{event.get_sender_name() or sender} 的小队",
                link=link,
                points=points,
            )
        except TeamError as exc:
            yield event.plain_result(str(exc))
            return
        yield event.plain_result(
            f"已建队。其他队员发送 {self._cmd(umo, '加入')}，"
            f"或由队员 {self._cmd(umo, '加入 @某人')} 代加"
        )

    @supercore.command("链接")
    async def cmd_set_link(self, event: AstrMessageEvent, link: str = ""):
        umo, _, group_id, sender = self._event_ids(event)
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

    @supercore.command("校准")
    async def cmd_calibrate(self, event: AstrMessageEvent, points: int = -1):
        umo, _, group_id, sender = self._event_ids(event)
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        if points < 0:
            yield event.plain_result(f"用法：{self._cmd(umo, '校准 <积分>')}")
            return
        self.store.calibrate(team["team_id"], points)
        yield event.plain_result(f"已把小队积分校准为 {points} 分")

    @supercore.command("加入")
    async def cmd_join(self, event: AstrMessageEvent, text: str = ""):
        umo, _, group_id, sender = self._event_ids(event)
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
            lines = []
            if added:
                lines.append("已加入：" + "、".join(added))
            if skipped:
                lines.append("已在其他小队，跳过：" + "、".join(skipped))
            yield event.plain_result("\n".join(lines) or "没有可加入的队员")
            return
        if len(teams) > 1:
            yield event.plain_result(
                f"本群有 {len(teams)} 个小队，请发送 {self._cmd(umo, '加入 @任一队员')}"
            )
            return
        try:
            self.store.join_team(teams[0]["team_id"], sender)
        except TeamError as exc:
            yield event.plain_result(str(exc))
            return
        yield event.plain_result(f"已加入 {teams[0].get('name') or '小队'}")

    @supercore.command("对应")
    async def cmd_bind(self, event: AstrMessageEvent, index: int = 0):
        umo, _, group_id, sender = self._event_ids(event)
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        targets = self._at_targets(event)
        game_members = team.get("game_members") or []
        if not targets or index < 1 or index > len(game_members):
            yield event.plain_result(
                f"用法：{self._cmd(umo, '对应 <序号> @某人')}；序号见状态卡片，接入活动数据后才可用"
            )
            return
        member = game_members[index - 1]
        mapping = dict(team.get("member_map") or {})
        mapping[str(member)] = targets[0]
        labels = dict(team.get("member_labels") or {})
        labels[targets[0]] = str(member)
        self.store.update_team(team["team_id"], member_map=mapping, member_labels=labels)
        yield event.plain_result(f"已把 {member} 对应到 {targets[0]}")

    @supercore.command("退出提醒队列")
    async def cmd_leave(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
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

    @supercore.command("解散")
    async def cmd_dissolve(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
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

    @supercore.command("已签")
    async def cmd_mark(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        self.store.mark_done(team["team_id"], sender, "manual")
        yield event.plain_result("已记录：今天已签到")

    @supercore.command("撤销")
    async def cmd_unmark(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        if not self.store.unmark_done(team["team_id"], sender):
            yield event.plain_result("今天没有可撤销的手动标记")
            return
        yield event.plain_result("已撤销今天的手动标记")

    @supercore.command("状态")
    async def cmd_status(self, event: AstrMessageEvent):
        umo, _, group_id, sender = self._event_ids(event)
        if not group_id or not self._enabled(umo):
            yield event.plain_result("本群未开启超核签到")
            return
        team = self._team_for(umo, sender)
        if team is None:
            yield event.plain_result("仅超核小队成员可用")
            return
        settings = self.store.settings_snapshot()
        today = timeutil.today()
        day = self.store.day_record(team["team_id"], today)
        rows = reminder.member_rows(team, day["done"])
        points = self.store.manual_points(team)
        hint = reminder.tier_hint(points)
        html = reminder.compose_status_card(
            team=team,
            today=today,
            rows=rows,
            points=points,
            settings=settings,
            source_label="手动记录",
            notes=[hint] if hint else [],
        )
        card = await self._render_card(html)
        chain: list[Any] = [Comp.Plain(f"{team.get('name') or '小队'} 今日状态")]
        if card:
            chain.append(Comp.Image.fromURL(card) if card.startswith("http") else Comp.Image.fromFileSystem(card))
        chain.append(Comp.Plain(f"已签到 {len(rows) - len(reminder.pending_members(rows))}/{len(rows)} 人 · 小队 {points} 分"))
        yield event.chain_result(chain)

    @supercore.command("签到")
    async def cmd_auto_checkin(self, event: AstrMessageEvent):
        yield event.plain_result("自动领取尚未启用")

    # ---------------------------------------------------------------- 回复提醒录入

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    async def on_group_message(self, event: AstrMessageEvent):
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
        self.store.mark_done(team["team_id"], sender, "manual")
        event.stop_event()
        yield event.plain_result("已记录：今天已签到")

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
        today = timeutil.today(now_dt)
        for group in self.store.enabled_groups():
            members = await group_members(self.context, group.get("platform_id", ""), group.get("group_id", ""))
            self_id = await bot_self_id(self.context, group.get("platform_id", ""))
            for team in self.store.teams(group["umo"]):
                await self._remind_team(team, members, self_id, today, settings)

    async def _remind_team(
        self,
        team: dict[str, Any],
        members: list[dict[str, Any]] | None,
        self_id: str | None,
        today: str,
        settings: dict[str, Any],
    ) -> None:
        ok, present, reason = membership_check(members, self_id, team)
        if not ok:
            logger.info(
                f"[超核签到] 跳过小队 {team['team_id']} umo={team.get('umo')} reason={reason}"
            )
            return
        day = self.store.day_record(team["team_id"], today)
        if day["all_done_sent"]:
            return
        rows = [row for row in reminder.member_rows(team, day["done"]) if row["qq"] in present]
        pending = reminder.pending_members(rows)
        points = self.store.manual_points(team)
        hint = reminder.tier_hint(points)
        link = team.get("link") or ""
        card_url = await self._render_card(
            reminder.compose_status_card(
                team=team,
                today=today,
                rows=rows,
                points=points,
                settings=settings,
                source_label="手动记录",
                notes=[hint] if hint else [],
            )
        )
        chain: list[Any] = []
        if not pending:
            chain.append(
                Comp.Plain(
                    reminder.all_done_text(
                        team.get("name") or "小队",
                        len(day["done"]),
                        len(team.get("members", [])),
                    )
                )
            )
            self.store.mark_all_done_sent(team["team_id"])
        else:
            command = self._cmd(team["umo"], "已签")
            head = f"{reminder.REMINDER_MARKER}{team.get('name') or '小队'} 今天还没签到："
            chain.append(Comp.Plain(head))
            for qq in pending:
                chain.append(Comp.At(qq=qq))
            tail = "\n领完发送 " + command
            if hint:
                tail += "\n" + hint
            chain.append(Comp.Plain(tail))
        if card_url:
            chain.append(
                Comp.Image.fromURL(card_url)
                if card_url.startswith("http")
                else Comp.Image.fromFileSystem(card_url)
            )
        if link:
            chain.append(Comp.Plain("\n" + link))
        await self._send_chain(team["umo"], chain)

    # ---------------------------------------------------------------- 管理面板

    @staticmethod
    def _panel_denied():
        if not getattr(request, "username", None):
            return error_response("未登录 Dashboard")
        return None

    async def panel_state(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        snapshot = self.store.snapshot()
        teams = []
        for team_id, team in snapshot["teams"].items():
            day = snapshot["days"].get(timeutil.today(), {}).get(team_id, {})
            teams.append(
                {
                    "team_id": team_id,
                    "group_id": team.get("group_id"),
                    "umo": team.get("umo"),
                    "name": team.get("name"),
                    "registrant": team.get("registrant"),
                    "members": team.get("members", []),
                    "link": team.get("link"),
                    "formed_on": team.get("formed_on"),
                    "points": self.store.manual_points({"team_id": team_id}),
                    "today_done": sorted(day.get("done", {}).keys()),
                }
            )
        return json_response(
            {
                "settings": self.store.settings_snapshot(),
                "groups": [g["umo"] for g in self.store.enabled_groups()],
                "teams": teams,
                "platform": "aiocqhttp",
                "max_members": MAX_TEAM_MEMBERS,
            }
        )

    async def panel_save_settings(self):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象")
        try:
            settings = self.store.update_settings(payload)
        except SettingsError as exc:
            return error_response(str(exc))
        await self._scheduler.stop()
        self._scheduler.start()
        return json_response({"settings": settings})

    async def panel_delete_team(self, team_id: str):
        denied = self._panel_denied()
        if denied is not None:
            return denied
        if not self.store.delete_team(team_id):
            return error_response("小队不存在")
        return json_response({"deleted": team_id})
