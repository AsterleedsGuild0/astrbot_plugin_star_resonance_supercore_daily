"""Activity snapshots, identity mapping and daily claim orchestration."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import AsyncExitStack
from contextvars import ContextVar
from datetime import datetime
from functools import wraps
from urllib.parse import urlsplit, urlunsplit

from astrbot.api import logger

from . import formation, timeutil
from .claims import (
    AUTOMATIC_REWARD_TASKS,
    CONDITIONAL_PANEL_TASKS,
    PANEL_TASKS,
    PANEL_TASK_IDS,
    SUPERCORE_EXCLUSIVE_FLOW_KEYS,
    SUPERCORE_REWARD_TASK_IDS,
    claim_outcome,
    is_appid_rejection_payload,
    supercore_identity_from_payload,
)
from .credentials import (
    ActivityNotConfigured, CredentialError, CredentialStore, _wx_uid,
    activity_scope, channel_fallback_role, is_unbound_team_member_role,
    refresh_wechat_token, request_activity, resolve_claim_role,
    role_from_member, verified_fallback_role,
)
from .store import MAX_TEAM_MEMBERS, Store, TeamError

_MESSAGES = {
    "no_credential": "请先私聊 Bot 发送「超核凭证 登录」，再刷新或建队。",
    "invalid_credential": "活动凭证已失效，请重新私聊 Bot 发送「超核凭证 登录」。",
    "format": "活动接口格式发生变化，已保留最近一次成功数据。",
    "network": "活动服务器暂时无法读取，已保留最近一次成功数据。",
    "activity": "活动服务器未返回成功结果，已保留最近一次成功数据。",
    "team_mismatch": "凭证所属队伍或账号与本小队不一致，未更新数据。",
    "no_team": "凭证所属账号尚无活动小队，未登记或更新小队。",
    "team_not_ready": "小队尚未确认可签到，请等待满员并由队长手动开队后再试。",
    "duplicate_team": "这个服务器队伍已登记，请联系群管理员。",
    "missing_team": "小队不存在。",
    "storage": "活动数据或凭证保存失败，请联系管理员。",
    "missing_role": "未找到本人游戏角色，请先登录游戏并刷新小队。",
    "recent_role_unavailable": "角色服务未返回绑定或最近登录的游戏角色，本次未发出领取请求。",
    "missing_member": "活动队员不存在。",
    "invalid_task": "签到任务无效。",
    "not_configured": "尚未设置本期活动链接，请先让管理员设置超核活动链接。",
    "claim_inactive": "凭证不在已绑定的自动领取范围内。",
    "claim_deadline": "领取批次已跨日或活动已失效。",
    "check_busy": "凭证检测正在进行，请稍后再试。",
}
# 小队积分档位礼包：points -> 语义键。编号由本期解析结果给出。
REWARD_POINT_KEYS: dict[int, str] = {
    10: "team_points_10",
    50: "team_points_50",
    100: "team_points_100",
    200: "team_points_200",
    300: "team_points_300",
}
# 成行礼每自然月 8 日才开放领取；开放前不发送任何写请求。
GIFT_OPEN_DAY = 8


def reward_targets(
    *,
    points: int,
    day: int,
    gift_flow: int | None,
    tier_flows: dict[int, int],
) -> list[tuple[str, int, int]]:
    """本次可尝试领取的流程，成行礼在前、档位从低到高。

    `tier_flows` 是 points -> 本期编号，缺失的档位直接不出现。小队积分没达到
    的档位不下发，避免用注定失败的条件去换一个 40006。
    """
    targets: list[tuple[str, int, int]] = []
    for task in AUTOMATIC_REWARD_TASKS:
        if task == "team_gift":
            if gift_flow and day >= GIFT_OPEN_DAY:
                targets.append(("gift", 0, gift_flow))
        elif task == "team_point_tiers":
            for tier in sorted(tier_flows):
                if points >= tier:
                    targets.append(("tier", tier, tier_flows[tier]))
    return targets


# 一名队员的多档结果压成一行时用的优先级：越靠前越需要被看到。
_REWARD_STATUS_ORDER = (
    "invalid_credential",
    "claimed",
    "unconfirmed",
    "not_supercore",
    "ineligible",
    "no_role",
    "recent_role_unavailable",
    "already",
    "failed",
)


def _rollup_reward_status(rewards: dict[str, str]) -> str:
    """把单名队员的多档结果汇总成一个状态，只用于日志与整体判断。"""
    statuses = [value for value in rewards.values() if value != "already"]
    if not statuses:
        return "already" if rewards else "failed"
    for kind in _REWARD_STATUS_ORDER:
        if kind in statuses:
            return kind
    return "failed"


# Panel task id -> 语义键；编号由本期解析结果给出，代码里不写死。
_TASK_KEYS = {task["id"]: task["keys"] for task in PANEL_TASKS}


class ActivityError(Exception):
    """Only fixed, safe error codes/messages cross the service boundary."""

    def __init__(self, code: str) -> None:
        self.code = code if code in _MESSAGES else "activity"
        super().__init__(_MESSAGES[self.code])


def _integer(value: object) -> int:
    if type(value) is int and value >= 0:
        return value
    if type(value) is str and re.fullmatch(r"[0-9]{1,40}", value):
        return int(value)
    raise ActivityError("format")


def _identifier(value: object) -> str:
    _integer(value)
    return str(value)


def _success(value: object) -> bool:
    return type(value) in (str, int) and str(value) == "0"


def _business(payload: object, flow_id: int, *, team_flows: frozenset[int] = frozenset()) -> dict:
    """校验业务响应。team_flows 为本期团队级流程编号，需带 status 字段。"""
    if not isinstance(payload, dict):
        raise ActivityError("format")
    if type(payload.get("ret")) in (str, int) and str(payload["ret"]) == "7001":
        raise ActivityError("invalid_credential")
    if not _success(payload.get("ret")):
        raise ActivityError("activity")
    business = payload.get("data")
    if isinstance(business, str):
        try:
            business = json.loads(business)
        except (ValueError, TypeError):
            raise ActivityError("format") from None
    if not isinstance(business, dict):
        raise ActivityError("format")
    for field in ("ret", "status", "errCode"):
        if type(business.get(field)) in (str, int) and str(business[field]) == "7001":
            raise ActivityError("invalid_credential")
    if not _success(business.get("ret")):
        raise ActivityError("activity")
    if flow_id in team_flows and "status" not in business:
        raise ActivityError("format")
    for field in ("status", "errCode"):
        if field in business and not _success(business[field]):
            raise ActivityError("activity")
    return business



def _display_text(
    value: object,
    headers: dict,
    *,
    maximum: int = 512,
    check_openid: bool = True,
) -> str:
    if not isinstance(value, str) or len(value) > maximum:
        raise ActivityError("format")
    secrets = (
        (headers["T-OPENID"], headers["T-ACCESS-TOKEN"])
        if check_openid
        else (headers["T-ACCESS-TOKEN"],)
    )
    if any(secret in value for secret in secrets):
        raise ActivityError("format")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ActivityError("format")
    return value


def _avatar(value: object, headers: dict) -> str:
    # Signed URLs and arbitrary queries are never written to the state file.
    text = _display_text(value, headers, maximum=4096)
    try:
        parsed = urlsplit(text)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 80, 443)
        ):
            return ""
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    except ValueError:
        return ""


def _team_snapshot(business: dict, record: dict) -> dict:
    team = business.get("data")
    if not isinstance(team, dict) or type(team.get("exist")) is not int:
        raise ActivityError("format")
    if team["exist"] == 0:
        raise ActivityError("no_team")
    if team["exist"] != 1:
        raise ActivityError("format")
    server_id = _identifier(team.get("team_id"))
    if record.get("team_id") is not None and str(record.get("team_id")) != server_id:
        raise ActivityError("team_mismatch")
    raw_members = team.get("team_mates")
    if (
        not isinstance(raw_members, list)
        or not 1 <= len(raw_members) <= MAX_TEAM_MEMBERS
    ):
        raise ActivityError("format")
    members, order, uids, selves = {}, [], set(), []
    identity = None
    for raw in raw_members:
        if not isinstance(raw, dict):
            raise ActivityError("format")
        member_id = _identifier(raw.get("Member_id"))
        uid = _display_text(
            raw.get("uid"),
            record["headers"],
            maximum=128,
            check_openid=record["headers"].get("T-ACCOUNT-TYPE") != "wx",
        )
        if not uid or member_id in members or uid in uids:
            raise ActivityError("format")
        if any(
            type(raw.get(flag)) is not int or raw[flag] not in (0, 1)
            for flag in ("leader", "self")
        ):
            raise ActivityError("format")
        created_at = raw.get("created_at")
        if not isinstance(created_at, str):
            raise ActivityError("format")
        try:
            stamp = datetime.fromisoformat(created_at)
            if stamp.tzinfo is None:
                raise ValueError
            stamp = stamp.astimezone(timeutil.TZ)
        except (ValueError, OverflowError):
            raise ActivityError("format") from None
        member = {
            "member_id": member_id,
            "uid": uid,
            "name": _display_text(raw.get("name"), record["headers"]),
            "avatar": _avatar(raw.get("avatar"), record["headers"]),
            "leader": raw["leader"] == 1,
            "created_at": stamp.isoformat(timespec="seconds"),
            "reminder_qq": None,
            "mapping_source": None,
        }
        if raw["self"]:
            selves.append(uid)
            try:
                member_role = role_from_member(raw)
            except CredentialError as error:
                if error.reason == "missing_role" and is_unbound_team_member_role(raw):
                    member_role = {}
                else:
                    # Team-wide reads retain their previous compatibility; personal flows
                    # report a missing role instead of sending a request without identity.
                    member_role = None
            if member_role is not None:
                identity = {
                    "team_id": team.get("team_id"),
                    "team_name": team.get("team_name"),
                    "role": member_role,
                    "nickname": raw["name"],
                    "avatar": raw["avatar"],
                }
            else:
                identity = None
        members[member_id] = member
        order.append(member_id)
        uids.add(uid)
    is_wx_pending = (
        record["headers"].get("T-ACCOUNT-TYPE") == "wx"
        and bool(record.get("pending_identity"))
    )
    if is_wx_pending:
        if len(selves) != 1 or not _wx_uid(selves[0]):
            raise ActivityError("team_mismatch")
        if identity is not None and selves[0] != record["owner_qq"]:
            identity["new_owner_qq"] = selves[0]
    elif selves != [record["owner_qq"]]:
        raise ActivityError("team_mismatch")
    if sum(member["leader"] for member in members.values()) != 1:
        raise ActivityError("format")
    # Persist only explicitly selected fields, never the server response itself.
    return {
        "server_team_id": server_id,
        "activity_members": members,
        "activity_order": order,
        **formation.snapshot(team, len(members), MAX_TEAM_MEMBERS),
        "identity": identity,
    }


def _point_values(business: dict, member_count: int) -> tuple[int, list[int] | None]:
    if "no_total" in business:
        return _integer(business["no_total"]), None
    points = business.get("points")
    if not isinstance(points, str):
        raise ActivityError("format")
    parts = points.split(",")
    if len(parts) != member_count:
        raise ActivityError("format")
    values = [_integer(part) for part in parts]
    return _integer(business.get("totalPoint")), values


def _attach_points(snapshot: dict, business: dict, at: datetime) -> None:
    total, values = _point_values(business, len(snapshot["activity_order"]))
    if values is None:
        for member in snapshot["activity_members"].values():
            member.pop("points", None)
    else:
        for member_id, value in zip(snapshot["activity_order"], values):
            snapshot["activity_members"][member_id]["points"] = value
    snapshot["server_points"] = total
    snapshot["synced_at"] = at.astimezone(timeutil.TZ).isoformat(timespec="seconds")


def _hold_remain(business: dict, flow_id: int) -> int | None:
    """Read one flow's remaining quota; None means the field is absent or unusable."""
    holds = business.get("holdList")
    if not isinstance(holds, dict):
        raise ActivityError("format")
    quota = holds.get(str(flow_id))
    if not isinstance(quota, dict) or "remain" not in quota:
        return None
    try:
        return _integer(quota["remain"])
    except ActivityError:
        return None


def _hold_qualified(business: dict, flow_id: int) -> bool:
    """`giftQualified` false is the only explicit disqualification we trust."""
    holds = business.get("holdList")
    if not isinstance(holds, dict):
        raise ActivityError("format")
    quota = holds.get(str(flow_id))
    return not (isinstance(quota, dict) and quota.get("giftQualified") in (0, "0", False))


def _personal_quota_state(
    business: dict,
    at: datetime,
    revision: str | None,
    *,
    daily_flow: int,
    gift_flow: int | None,
    reward_flows: dict[str, int],
) -> tuple[dict, int | None, bool]:
    """holdList 的 key 是接口自己的编号，换期后必须传入本期编号。

    daily_flow 是每日签到积分，gift_flow 是成行礼，reward_flows 是积分档位
    礼包：全部从本期解析结果取，这里不保留任何默认编号。

    gift_flow 与 reward_flows 属于附加信息：本期解析结果里没有对应编号时
    传 None 或留空即可，成行礼与档位礼包保持 unknown，不影响每日签到这条
    主路径。这样解析器以后新增语义键、或旧版本映射缺少新键时，签到本身
    不会因为一个可选的编号缺失而整体失败。
    """
    holds = business.get("holdList")
    if not isinstance(holds, dict):
        raise ActivityError("format")
    daily = holds.get(str(daily_flow))
    remaining = None
    qualified = True
    if isinstance(daily, dict) and daily.get("giftQualified") in (0, "0", False):
        qualified = False
    if isinstance(daily, dict) and "remain" in daily:
        try:
            remaining = _integer(daily["remain"])
        except ActivityError:
            pass
    state = {
        "status": "unopened" if at.day < 8 else "unknown",
        "checked_at": at.isoformat(timespec="seconds"),
        "month": timeutil.month_of(at),
        "credential_revision": revision,
        "rewards": {str(points): "unknown" for points in REWARD_POINT_KEYS},
        "checkin": (
            "unknown" if remaining is None else "done" if remaining == 0 else "pending"
        ),
    }
    gift = holds.get(str(gift_flow)) if gift_flow else None
    if at.day >= 8 and isinstance(gift, dict) and "remain" in gift:
        try:
            state["status"] = "claimed" if _integer(gift["remain"]) == 0 else "pending"
        except ActivityError:
            pass
    for points, key in REWARD_POINT_KEYS.items():
        flow = reward_flows.get(key)
        if not flow:
            continue
        quota = holds.get(str(flow))
        if isinstance(quota, dict) and "remain" in quota:
            try:
                state["rewards"][str(points)] = (
                    "claimed" if _integer(quota["remain"]) == 0 else "unclaimed"
                )
            except ActivityError:
                pass
    return state, remaining, qualified



def _confirm_daily_status(status: str, *, done: bool) -> str:
    """写请求返回 claimed/already 但复查 521971 仍未归零时，统一改记为 unconfirmed。"""
    return status if done else "unconfirmed"


def _unreachable_login_streak(payload: object, flow_id: int, scope: dict, at: datetime) -> bool:
    """Only cache a shortfall that cannot be reached within the activity today."""
    if not isinstance(payload, dict):
        return False
    business = payload.get("data")
    if isinstance(business, str):
        try:
            business = json.loads(business)
        except (TypeError, ValueError):
            return False
    if not isinstance(business, dict) or "天数不足" not in str(business.get("msg") or ""):
        return False
    start = timeutil.parse_datetime(str(scope.get("activity_start") or ""))
    if start is None:
        return False
    possible_days = (at.astimezone(timeutil.TZ).date() - start.date()).days + 1
    return any(
        scope["allowed"].get(f"login_streak_{days}") == flow_id and possible_days < days
        for days in (7, 15, 28)
    )


def claim_batch(method):
    """Keep one date and activity scope across a scheduled or manual batch."""
    @wraps(method)
    async def wrapped(self, *args, **kwargs):
        service = getattr(self, "activity", self)
        if service._claim_batch.get() is not None:
            return await method(self, *args, **kwargs)
        at = service.clock().astimezone(timeutil.TZ)
        try:
            scope = service.scope()
        except ActivityError:
            scope = None
        token = service._claim_batch.set((at, scope))
        try:
            return await method(self, *args, **kwargs)
        finally:
            service._claim_batch.reset(token)
    return wrapped

def silent_batch(method):
    """Background reads/claims record invalidation without opening a message outlet."""
    @wraps(method)
    async def wrapped(self, *args, **kwargs):
        service = getattr(self, "activity", self)
        token = service._silent_notifications.set(True)
        try:
            return await method(self, *args, **kwargs)
        finally:
            service._silent_notifications.reset(token)
    return wrapped



class ActivityService:
    def __init__(
        self,
        store: Store,
        credentials: CredentialStore,
        *,
        client=None,
        clock=timeutil.now,
        sleep=asyncio.sleep,
        on_credential_invalid=None,
    ):
        self.on_credential_invalid = on_credential_invalid
        self.store = store
        self.credentials = credentials
        self.client = client
        self.credentials._on_verified_save = self.store.clear_invalid_owner
        self.clock = clock
        self._sleep = sleep
        self._locks: dict[str, asyncio.Lock] = {}
        self._slots: dict[str, tuple[str, dict[str, str | None]]] = {}
        self._claim_batch: ContextVar = ContextVar("activity_claim_batch", default=None)
        self._silent_notifications: ContextVar = ContextVar("activity_silent_notifications", default=False)

    def scope(self) -> dict:
        """本期请求作用域：actId、白名单、Referer 均由设置推导。

        每次调用都重读设置，换月重新解析链接后无需重启插件。
        未设置活动地址时抛 ActivityError("not_configured")，让所有调用点
        走已有的错误展示路径，而不是把内部异常直接抛给用户。
        """
        try:
            return activity_scope(self.store.settings_snapshot(), now=self.clock())
        except ActivityNotConfigured:
            raise ActivityError("not_configured") from None

    def _require_claim_batch(self) -> None:
        batch = self._claim_batch.get()
        if batch is None:
            return
        at, expected_scope = batch
        settings = self.store.settings_snapshot()
        if not timeutil.within_claim_day(
            self.clock(), timeutil.today(at), settings.get("month_end_reset_time") or ""
        ):
            raise ActivityError("claim_deadline")
        try:
            current_scope = self.scope()
        except ActivityError:
            raise ActivityError("claim_deadline") from None
        if expected_scope is None or current_scope != expected_scope:
            raise ActivityError("claim_deadline")

    def _claim_batch_valid(self) -> bool:
        try:
            self._require_claim_batch()
            return True
        except ActivityError as error:
            if error.code != "claim_deadline":
                raise
            return False

    def _claim_batch_time(self) -> datetime:
        batch = self._claim_batch.get()
        return batch[0] if batch is not None else self.clock().astimezone(timeutil.TZ)


    def flow(self, key: str) -> int:
        """按语义键取本期编号。未解析到该项时报未配置，不回退默认值。"""
        value = self.scope()["allowed"].get(key)
        if not value:
            raise ActivityError("not_configured")
        return int(value)

    def optional_flow(self, key: str) -> int | None:
        """取附加项的编号，缺失时返回 None 而不是抛错。

        成行礼、积分档位礼包这类「有就一起查、没有就跳过」的编号用它取，
        避免旧映射缺少新键时把每日签到这条主路径一起拖垮。
        """
        value = self.scope()["allowed"].get(key)
        return int(value) if value else None

    def reward_flows(self) -> dict[str, int]:
        """本期积分档位礼包编号；缺失的键直接不出现，由调用方跳过。"""
        allowed = self.scope()["allowed"]
        return {
            key: allowed[key] for key in REWARD_POINT_KEYS.values() if key in allowed
        }

    def tier_flows(self) -> dict[int, int]:
        """本期积分档位礼包编号，按积分升序；未解析到的档位不出现。"""
        allowed = self.scope()["allowed"]
        return {
            points: allowed[key]
            for points, key in REWARD_POINT_KEYS.items()
            if key in allowed
        }

    def _lock(self, team_id: str) -> asyncio.Lock:
        return self._locks.setdefault(team_id, asyncio.Lock())

    def _team(self, team_id: str) -> dict:
        team = self.store.get_team(team_id)
        if team is None:
            raise ActivityError("missing_team")
        return team

    def _credential(self, owner_qq: str) -> dict:
        record = self.credentials.usable(owner_qq)
        if record is None or record.get("team_id") is None:
            record = self.credentials.usable_for_initiator(owner_qq)
        if record is None or record.get("team_id") is None:
            raise ActivityError("no_credential")
        return record

    def _select(self, team: dict, owner_qq: str | None) -> dict:
        members = team.get("activity_members", {})
        if owner_qq is not None:
            record = self.credentials.usable(owner_qq)
            if team.get("server_team_id") is not None:
                if record is None or str(record.get("team_id")) != team["server_team_id"]:
                    mapped_mate = next(
                        (
                            member
                            for member in members.values()
                            if member.get("reminder_qq") == owner_qq
                            or member.get("uid") == owner_qq
                        ),
                        None,
                    )
                    record = (
                        self.credentials.usable(mapped_mate["uid"])
                        if mapped_mate
                        else None
                    )
                if record is None or record.get("team_id") is None:
                    raise ActivityError("no_credential")
                if str(record["team_id"]) != team["server_team_id"] or not any(
                    member["uid"] == record["owner_qq"] for member in members.values()
                ):
                    raise ActivityError("team_mismatch")
                return record
            record = self._credential(owner_qq)
            if (
                owner_qq not in team["members"]
                and record.get("initiator_qq") not in team["members"]
            ):
                raise ActivityError("team_mismatch")
            return record
        if team.get("server_team_id") is not None:
            ordered = sorted(members.values(), key=lambda member: not member["leader"])
            for member in ordered:
                record = self.credentials.usable(member["uid"])
                if record and str(record["team_id"]) == team["server_team_id"]:
                    return record
        else:
            for qq in team["members"]:
                record = self.credentials.usable(qq)
                if record is None or record.get("team_id") is None:
                    record = self.credentials.usable_for_initiator(qq)
                if record and record.get("team_id") is not None:
                    return record
        raise ActivityError("no_credential")
    def _require_current_credential(self, record: dict) -> None:
        if not self.credentials.is_current(record):
            fresh = self.credentials.usable(str(record.get("owner_qq") or ""))
            if fresh and fresh["authorization_id"] == record.get("authorization_id"):
                self._sync_refreshed_record(record, fresh)
        if not self.credentials.is_current(record):
            raise ActivityError("no_credential")

    def _require_same_authorization(self, record: dict) -> None:
        if not self.credentials.authorization_matches(record):
            raise ActivityError("no_credential")

    def _team_authorizations(self, team: dict) -> dict[str, str | None]:
        return {
            str(mate.get("uid") or ""): self.credentials.authorization_id(str(mate.get("uid") or ""))
            for mate in (team.get("activity_members") or {}).values()
        }

    def _sync_refreshed_record(self, record: dict, fresh: dict) -> None:
        record["headers"] = fresh["headers"]
        if "revision" in fresh:
            record["revision"] = fresh["revision"]
        if "refresh_token" in fresh:
            record["refresh_token"] = fresh["refresh_token"]

    async def _try_refresh_credential(self, record: dict) -> bool:
        """Attempt a single official WeChat refresh_token renewal when 7001 occurs.

        - Network errors, timeouts, or 5xx responses from WeChat raise CredentialError("network")
          so callers treat the failure as a transient network error and keep the credential.
        - Concurrent refresh: if another request has already updated the credential's revision
          (or headers), adopt the fresh credential and return True without calling WeChat again.
        - Only explicit errcode/invalid token responses return False so the caller marks invalid.
        """
        owner = record.get("owner_qq")
        current = self.credentials.get(owner) if owner else None
        if not current or not self.credentials.authorization_matches(record):
            raise ActivityError("no_credential")
        if current.get("invalid"):
            return False
        if current.get("headers", {}).get("T-ACCOUNT-TYPE") != "wx":
            return False
        if (
            (record.get("revision") and current.get("revision") != record.get("revision"))
            or current.get("headers") != record.get("headers")
        ):
            self._sync_refreshed_record(record, current)
            return True
        if not current.get("refresh_token"):
            return False
        try:
            new_access, new_refresh = await refresh_wechat_token(
                current["headers"],
                current["refresh_token"],
                client=self.client,
            )
        except CredentialError as error:
            self._require_same_authorization(record)
            if error.category == "network":
                raise
            return False
        updated = self.credentials.update_tokens(
            owner,
            expected_headers=current["headers"],
            expected_authorization_id=record["authorization_id"],
            access_token=new_access,
            refresh_token=new_refresh,
        )
        fresh = self.credentials.get(owner)
        self._require_same_authorization(record)
        if not fresh or fresh.get("invalid"):
            return False
        if not updated and fresh.get("headers") == current.get("headers"):
            return False
        self._sync_refreshed_record(record, fresh)
        logger.debug("[超核签到] 微信凭证已自动续期 owner=%s", owner)
        return True

    def _owner_platforms(
        self, record: dict, team_id: str | None = None
    ) -> list[str]:
        """查找该凭证所有者所属的平台实例列表，用于写入 users.json。"""
        owner = str(record.get("owner_qq") or "").strip()
        initiator = str(record.get("initiator_qq") or owner).strip()
        platforms: set[str] = set()
        if team_id is not None:
            team = self.store.get_team(team_id)
            if team and team.get("platform_id"):
                platforms.add(str(team["platform_id"]))
        origin_plat = record.get("origin_platform_id")
        if isinstance(origin_plat, str) and origin_plat.strip():
            platforms.add(origin_plat.strip())
        for team in self.store.teams():
            if team.get("server_team_id") is not None and str(
                team.get("server_team_id")
            ) == str(record.get("team_id")):
                platforms.add(str(team["platform_id"]))
                continue
            for mate in (team.get("activity_members") or {}).values():
                if mate.get("uid") == owner or mate.get("reminder_qq") in {
                    owner,
                    initiator,
                }:
                    platforms.add(str(team["platform_id"]))
                    break
        for binding in self.store.settings_snapshot().get("bindings") or []:
            if binding.get("platform_id"):
                platforms.add(str(binding["platform_id"]))
        for plat in (self.store.users.get("users") or {}):
            if isinstance(plat, str) and plat.strip():
                platforms.add(plat.strip())
        if not platforms:
            platforms.add("aiocqhttp")
        return sorted(platforms)

    def _record_supercore_identity_from_payload(
        self,
        record: dict,
        flow_id: int,
        payload: object,
        *,
        scope: dict,
        team_id: str | None = None,
    ) -> str | None:
        allowed = scope.get("allowed") or {}
        flow_key = next(
            (
                key
                for key, fid in allowed.items()
                if int(fid) == int(flow_id) and key in SUPERCORE_EXCLUSIVE_FLOW_KEYS
            ),
            None,
        )
        if flow_key is None:
            return None
        verdict = supercore_identity_from_payload(payload)
        if verdict is None:
            return None
        owner = str(record.get("owner_qq") or "").strip()
        if not owner:
            return None
        now_dt = self.clock().astimezone(timeutil.TZ)
        for plat in self._owner_platforms(record, team_id):
            self.store.record_supercore_identity(
                plat,
                owner,
                verdict,
                flow_id=int(flow_id),
                flow_key=flow_key,
                at=now_dt,
            )
        return verdict

    async def _write_outcome(
        self,
        record: dict,
        flow_id: int,
        *,
        daily_flow_id: int | None = None,
        team_id: str | None = None,
        fallback_day: str | None = None,
        claim_guard=None,
    ) -> str:
        async def check_deadline() -> None:
            if claim_guard is not None:
                await claim_guard(record)
            self._require_claim_batch()
            self._require_current_credential(record)
            allowed = self.scope()["allowed"]
            if flow_id in {
                allowed.get(key)
                for key in ("daily_checkin", "paid_checkin", "team_gift", *REWARD_POINT_KEYS.values())
            }:
                registered = self.store.get_team(team_id) if team_id else next((
                    team for team in self.store.teams()
                    if str(team.get("server_team_id")) == str(record.get("team_id"))
                ), None)
                if registered is not None and not formation.ready(registered):
                    raise ActivityError("team_not_ready")
            if fallback_day is not None and not timeutil.within_claim_day(
                self.clock(), fallback_day,
                self.store.settings_snapshot().get("month_end_reset_time") or "",
            ):
                raise ActivityError("claim_deadline")

        await check_deadline()
        claim_day = timeutil.today(self.clock())
        constant_channel = record.get("_channel_constant_fallback")
        owner_key = str(record["owner_qq"])
        if constant_channel and self.store.channel_appid_rejected(owner_key, claim_day):
            raise ActivityError("recent_role_unavailable")
        scope = self.scope()
        payload = await request_activity(
            record["headers"],
            flow_id,
            client=self.client,
            role=record["role"],
            nickname=record.get("nickname", ""),
            avatar=record.get("avatar", ""),
            scope=scope,
        )
        self._require_same_authorization(record)
        status = claim_outcome(
            payload, flow_id=flow_id, daily_flow_id=daily_flow_id
        )
        if status == "invalid_credential":
            if await self._try_refresh_credential(record):
                await check_deadline()
                payload = await request_activity(
                    record["headers"],
                    flow_id,
                    client=self.client,
                    role=record["role"],
                    nickname=record.get("nickname", ""),
                    avatar=record.get("avatar", ""),
                    scope=scope,
                )
                self._require_same_authorization(record)
                status = claim_outcome(
                    payload, flow_id=flow_id, daily_flow_id=daily_flow_id
                )
        if status == "invalid_credential":
            await self._invalidate_credential(record, team_id)
        elif constant_channel and is_appid_rejection_payload(payload):
            self.store.record_channel_appid_rejected(owner_key, claim_day)
            if status not in {"failed", "no_role", "recent_role_unavailable"}:
                status = "failed"
            logger.info(
                "[超核签到] 渠道常量回退领取被拒，当天停止常量重试 owner=%s channel=%s flow=%s status=%s",
                owner_key,
                constant_channel,
                flow_id,
                status,
            )
        self._record_supercore_identity_from_payload(
            record, flow_id, payload, scope=scope, team_id=team_id
        )
        if status == "not_supercore":
            self.store.record_flow_ineligible(owner_key, int(flow_id), claim_day, status)
        elif status == "ineligible" and _unreachable_login_streak(
            payload, flow_id, scope, self.clock()
        ):
            self.store.record_flow_ineligible(owner_key, int(flow_id), claim_day, "unreachable")
        return status

    async def _invalidate_credential(
        self, record: dict, team_id: str | None = None
    ) -> bool:
        owner = record["owner_qq"]
        if not self.credentials.authorization_matches(record):
            return False
        try:
            current = self.credentials.get(owner)
            if not (current and current.get("invalid") and current["headers"] == record["headers"]):
                invalidated = self.credentials.mark_invalid(
                    owner, expected_headers=record["headers"],
                    expected_authorization_id=record["authorization_id"],
                )
                if not invalidated:
                    return False
                for team in self.store.teams():
                    if team["team_id"] == team_id or any(
                        mate.get("uid") == owner
                        for mate in (team.get("activity_members") or {}).values()
                    ):
                        self.store.mark_credential_invalid(team["team_id"], owner)
        except (CredentialError, OSError, TeamError):
            raise ActivityError("storage") from None
        # 已失效时只重试待投递通知，不重新创建已确认发送的小队待通知记录。
        if not self._silent_notifications.get() and callable(self.on_credential_invalid):
            try:
                await self.on_credential_invalid(owner)
            except Exception:
                # 通知不可用不改变接口结果，待通知记录保留给定时逻辑补发。
                logger.info("[超核签到] stage=invalid_credential_notice success=false")
        return True

    async def _claim_role_info(
        self,
        record: dict,
        role: dict | None = None,
        team_id: str | None = None,
        *,
        has_team_self: bool = False,
        claim_day: str | None = None,
        fallback_source_record: dict | None = None,
    ) -> tuple[dict, str | None]:
        self._require_current_credential(record)
        source_record = (
            fallback_source_record if fallback_source_record is not None else record
        )
        owner = str(
            record.get("owner_qq") or source_record.get("owner_qq") or ""
        ).strip()
        day = claim_day or timeutil.today(self.clock())
        fallback_role: dict | None = None
        constant_channel: str | None = None
        has_role_candidate = bool(role)
        require_unique_role = bool(has_team_self and not has_role_candidate)
        if has_team_self and has_role_candidate:
            fallback_role = verified_fallback_role(source_record, role)
            if fallback_role is None and (
                not owner or not self.store.channel_appid_rejected(owner, day)
            ):
                channel_fallback = channel_fallback_role(source_record, role)
                if channel_fallback is not None:
                    fallback_role, constant_channel = channel_fallback
        used_fallback = False

        def mark_fallback() -> None:
            nonlocal used_fallback
            used_fallback = True

        try:
            resolved = await resolve_claim_role(
                record["headers"],
                role,
                client=self.client,
                scope=self.scope(),
                fallback_role=fallback_role,
                on_fallback=mark_fallback,
                require_unique_role=require_unique_role,
            )
        except CredentialError as error:
            self._require_same_authorization(record)
            if error.reason == "invalid_credential":
                try:
                    if await self._try_refresh_credential(record):
                        used_fallback = False
                        resolved = await resolve_claim_role(
                            record["headers"],
                            role,
                            client=self.client,
                            scope=self.scope(),
                            fallback_role=fallback_role,
                            on_fallback=mark_fallback,
                            require_unique_role=require_unique_role,
                        )
                    else:
                        raise error
                except CredentialError as retry_error:
                    error = retry_error
                else:
                    error = None
            if error is not None:
                if error.reason == "invalid_credential":
                    try:
                        await self._invalidate_credential(record, team_id)
                    except (CredentialError, OSError, TeamError):
                        raise ActivityError("storage") from None
                    raise ActivityError("invalid_credential") from None
                if error.reason == "recent_role_unavailable":
                    raise ActivityError("recent_role_unavailable") from None
                if error.category == "identity":
                    raise ActivityError("missing_role") from None
                raise ActivityError(
                    "network" if error.category == "network" else "activity"
                ) from None
        self._require_same_authorization(record)
        if used_fallback and constant_channel is not None:
            logger.info(
                "[超核签到] 角色列表返回 300015，使用游戏渠道常量回退 owner=%s channel=%s fallback=channel_constant",
                owner,
                constant_channel,
            )
            return resolved, constant_channel
        return resolved, None

    async def _claim_role(
        self,
        record: dict,
        role: dict | None = None,
        team_id: str | None = None,
        *,
        has_team_self: bool = False,
    ) -> dict:
        resolved, _ = await self._claim_role_info(
            record, role, team_id, has_team_self=has_team_self
        )
        return resolved

    async def check_credential(self, owner_qq: str, *, force: bool = False) -> bool:
        """只读检测；强制模式也检查失效或未核对凭证，不授予新的身份权限。"""
        record = (
            self.credentials.get(owner_qq) if force
            else self.credentials.usable(owner_qq)
        )
        if record is None:
            return False
        await self._query(record, "team_info", credential_check=force)
        if record.get("invalid"):
            try:
                restored = self.credentials.update_tokens(
                    owner_qq, expected_headers=record["headers"],
                    expected_authorization_id=record["authorization_id"],
                    access_token=record["headers"]["T-ACCESS-TOKEN"],
                )
            except CredentialError:
                raise ActivityError("storage") from None
            if not restored:
                raise ActivityError("no_credential")
        else:
            self._used(record)
        return True

    async def _query(
        self,
        record: dict,
        key: str,
        team_id: str | None = None,
        *,
        credential_check: bool = False,
    ) -> dict:
        """按语义键读一次流程。

        编号随期次变化，所以请求侧只认语义键；响应里的 holdList 仍按
        接口自己的编号索引，读取时用 self.flow(key) 换算。
        """
        if credential_check:
            self._require_same_authorization(record)
        else:
            self._require_current_credential(record)
        self._require_claim_batch()
        scope = self.scope()
        flow_id = scope["allowed"].get(key)
        if not flow_id:
            raise ActivityError("not_configured")
        flow_id = int(flow_id)
        try:
            payload = await request_activity(
                record["headers"],
                flow_id,
                client=self.client,
                # 团队级流程不携带角色；按本期编号判断，避免换期后错传。
                role={} if flow_id in scope["team_ids"] else record.get("role"),
                nickname=record.get("nickname", ""),
                avatar=record.get("avatar", ""),
                scope=scope,
            )
            self._require_same_authorization(record)
            self._require_claim_batch()
            return _business(payload, flow_id, team_flows=scope["team_ids"])
        except CredentialError as error:
            if error.reason == "missing_role":
                raise ActivityError("missing_role") from None
            raise ActivityError(
                "network" if error.category == "network" else "format"
            ) from None
        except ActivityError as error:
            if error.code == "invalid_credential":
                try:
                    if await self._try_refresh_credential(record):
                        if credential_check:
                            self._require_same_authorization(record)
                        else:
                            self._require_current_credential(record)
                        self._require_claim_batch()
                        payload = await request_activity(
                            record["headers"],
                            flow_id,
                            client=self.client,
                            role={} if flow_id in scope["team_ids"] else record.get("role"),
                            nickname=record.get("nickname", ""),
                            avatar=record.get("avatar", ""),
                            scope=scope,
                        )
                        self._require_same_authorization(record)
                        self._require_claim_batch()
                        return _business(payload, flow_id, team_flows=scope["team_ids"])
                except CredentialError as retry_cred_error:
                    if retry_cred_error.reason == "missing_role":
                        raise ActivityError("missing_role") from None
                    raise ActivityError(
                        "network" if retry_cred_error.category == "network" else "format"
                    ) from None
                except ActivityError as retry_error:
                    error = retry_error
                if error.code == "invalid_credential":
                    try:
                        await self._invalidate_credential(record, team_id)
                    except (CredentialError, OSError):
                        raise ActivityError("storage") from None
            raise error
    @claim_batch
    async def run_reward_flows(
        self, team_id: str, flow_ids: list[int]
    ) -> list[dict[str, object]]:
        """Execute configured reward flows once per usable activity member."""
        async with self._lock(team_id):
            team = self._team(team_id)
            if team.get("server_team_id") is None:
                return []
            results: list[dict[str, object]] = []
            authorizations = self._team_authorizations(team)
            for member_id in team.get("activity_order", []):
                member = team.get("activity_members", {}).get(member_id, {})
                owner = member.get("uid")
                record = self.credentials.usable(owner) if owner else None
                if record and record["authorization_id"] != authorizations.get(str(owner)):
                    record = None
                # 522109 的 gameGopenid 会覆盖已校正的 game_app_id，写请求前每人重新校正一次。
                role_checked = False
                invalidated_here = False
                for flow_id in flow_ids:
                    result: dict[str, object] = {
                        "team_id": team_id,
                        "member_id": member_id,
                        "owner_qq": owner,
                        "flow_id": flow_id,
                        "status": (
                            "invalid_credential"
                            if invalidated_here
                            else ("no_credential" if not record else "failed")
                        ),
                        "msg": "",
                    }
                    if not record:
                        results.append(result)
                        continue
                    try:
                        if not role_checked:
                            business = await self._query(
                                record, "team_info", team_id
                            )
                            identity = _team_snapshot(business, record)["identity"]
                            if identity is None:
                                raise ActivityError("missing_role")
                            resolved_role, constant_channel = await self._claim_role_info(
                                record, identity["role"], team_id, has_team_self=True
                            )
                            if constant_channel is None:
                                identity["role"] = resolved_role
                                updated = self.credentials.update_identity(
                                    owner,
                                    expected_headers=record["headers"],
                                    expected_authorization_id=record["authorization_id"],
                                    role_app_id_verified=True,
                                    **identity,
                                )
                                record = self.credentials.usable(owner) if updated else None
                            else:
                                fresh = self.credentials.usable(owner)
                                record = (
                                    {
                                        **fresh,
                                        "role": resolved_role,
                                        "nickname": identity["nickname"],
                                        "avatar": identity["avatar"],
                                        "_channel_constant_fallback": constant_channel,
                                    }
                                    if fresh is not None
                                    else None
                                )
                            role_checked = True
                        if not record or record["authorization_id"] != authorizations.get(str(owner)):
                            raise ActivityError("no_credential")
                        if not record.get("role"):
                            raise ActivityError("missing_role")
                        status = await self._write_outcome(
                            record,
                            flow_id,
                            daily_flow_id=self.scope()["allowed"].get("daily_checkin"),
                            team_id=team_id,
                        )
                        if status == "invalid_credential":
                            raise ActivityError("invalid_credential")
                        result["status"] = status
                        self._used(record)
                    except ActivityError as error:
                        if error.code == "no_credential":
                            record = None
                        if error.code == "invalid_credential" and record:
                            invalidated_here = True
                            try:
                                await self._invalidate_credential(record, team_id)
                            except (CredentialError, OSError, TeamError):
                                record = None
                                result["status"] = "storage"
                                results.append(result)
                                continue
                            record = None
                        result["status"] = error.code
                    except CredentialError as error:
                        result["status"] = (
                            "network" if error.category == "network" else "failed"
                        )
                    results.append(result)
            return results


    def _apply_identity_update(
        self,
        owner: str,
        record: dict,
        identity: dict,
        *,
        role_app_id_verified: bool | None = None,
    ) -> str:
        new_owner = identity.get("new_owner_qq")
        updated = self.credentials.update_identity(
            owner,
            expected_headers=record["headers"],
            expected_authorization_id=record["authorization_id"],
            role_app_id_verified=role_app_id_verified,
            **identity,
        )
        if not updated:
            raise ActivityError("no_credential")
        target_owner = str(new_owner or owner).strip()
        if target_owner != owner:
            self.store.migrate_owner_state(owner, target_owner)
            logger.info(
                "[超核签到] 微信凭证已确认活动身份并迁移 old_owner=%s new_owner=%s team_id=%s",
                owner,
                target_owner,
                identity.get("team_id"),
            )
        return target_owner

    @silent_batch
    @claim_batch
    async def discover_team(
        self, owner_qq: str, *, points_cache: dict | None = None,
        expected_team_id: str | None = None,
    ) -> dict | None:
        """本期身份发现不比较上期缓存的队伍 ID，但仍严格核对唯一本人项。"""
        record = self.credentials.usable(owner_qq)
        if record is None:
            raise ActivityError("no_credential")
        authorization = record["authorization_id"]
        async with self._lock(f"owner:{owner_qq}"):
            record = self.credentials.usable(owner_qq)
            if record is None or record["authorization_id"] != authorization:
                raise ActivityError("no_credential")
            if expected_team_id is not None and (
                record.get("pending_identity") or str(record.get("team_id")) != expected_team_id
            ):
                raise ActivityError("team_mismatch")
            business = await self._query(record, "team_info")
            try:
                snapshot = _team_snapshot(business, {**record, "team_id": None})
            except ActivityError as error:
                if error.code != "no_team":
                    raise
                self._apply_identity_update(owner_qq, record, {
                    "team_id": None, "team_name": None, "role": record.get("role") or {},
                    "nickname": record.get("nickname", ""), "avatar": record.get("avatar", ""),
                })
                if expected_team_id is None:
                    self.store.record_no_team(owner_qq)
                return None
            identity = snapshot.pop("identity")
            if identity is None:
                uid = next(item["uid"] for item in business["data"]["team_mates"] if item["self"] == 1)
                member = next(mate for mate in snapshot["activity_members"].values() if mate["uid"] == uid)
                identity = {
                    "team_id": snapshot["server_team_id"], "team_name": None,
                    "role": record.get("role") or {}, "nickname": member["name"],
                    "avatar": member["avatar"],
                }
                if uid != owner_qq:
                    identity["new_owner_qq"] = uid
            if not identity.get("role") and record.get("role"):
                identity = {**identity, "role": record["role"]}
            if expected_team_id is not None and snapshot["server_team_id"] != expected_team_id:
                self._apply_identity_update(owner_qq, record, identity)
                raise ActivityError("team_mismatch")
            await self._read_snapshot_points(record, snapshot, points_cache=points_cache)
            self._apply_identity_update(owner_qq, record, identity)
            return snapshot

    async def _read_snapshot_points(
        self, record: dict, snapshot: dict, team_id: str | None = None,
        *, points_cache: dict | None = None,
    ) -> None:
        snapshot["points_updated"] = False
        snapshot["points_error"] = None
        if not formation.ready(snapshot):
            return
        # 积分按名单位置返回；换人或重排后不能复用旧位置的分数。
        key = (
            snapshot["server_team_id"],
            tuple(snapshot["activity_members"][mid]["uid"] for mid in snapshot["activity_order"]),
        ) if points_cache is not None else None
        try:
            points = points_cache.get(key) if points_cache is not None else None
            if points is None:
                points = await self._query(record, "team_points", team_id)
                if points_cache is not None:
                    points_cache[key] = points
            _attach_points(snapshot, points, self.clock())
            snapshot["points_updated"] = True
        except ActivityError as error:
            if error.code not in {"network", "format", "activity"}:
                raise
            # 名单与开队状态已经核验；积分暂不可读不能让整支队伍消失。
            snapshot["points_error"] = error.code

    async def check_no_team_credential(self, owner_qq: str) -> dict | None:
        """对「无小队」凭证读一次 522109；若已加入小队则更新身份（微信同步迁移所有者）并返回新记录。"""
        record = self.credentials.usable(owner_qq)
        if record is None or not record.get("verified") or record.get("team_id") is not None:
            return record
        actual_owner = str(record["owner_qq"])
        authorization_id = record["authorization_id"]
        async with self._lock(f"owner:{actual_owner}"):
            record = self.credentials.usable(actual_owner)
            if record is not None and record["authorization_id"] != authorization_id:
                return None
            if record is None or record.get("team_id") is not None:
                return record
            try:
                business = await self._query(record, "team_info", None)
                snapshot = _team_snapshot(business, record)
                identity = snapshot["identity"]
                if identity is None:
                    raise ActivityError("missing_role")
                role_verified: bool | None = None
                try:
                    resolved_role, constant_channel = await self._claim_role_info(
                        record, identity["role"], None, has_team_self=True
                    )
                    if constant_channel is None:
                        identity["role"] = resolved_role
                        role_verified = True
                except ActivityError:
                    pass
                target_owner = self._apply_identity_update(
                    actual_owner,
                    record,
                    identity,
                    role_app_id_verified=role_verified,
                )
                fresh = self.credentials.usable(target_owner)
                if fresh is not None:
                    self._used(fresh)
                return fresh
            except ActivityError as error:
                if error.code == "no_team":
                    self._used(record)
                return self.credentials.usable(actual_owner)
            except CredentialError:
                return self.credentials.usable(actual_owner)

    @claim_batch
    async def probe_supercore_identity(
        self, owner_qq: str, *, platform_id: str | None = None, claim_guard=None
    ) -> str:
        """用本人凭证请求一次累登礼 7 天档（login_streak_7，本期 521976）探测超核身份。

        返回判定后的身份状态：'supercore' / 'non_supercore' / 'unknown'。
        探测结果写 INFO 日志：所有者、流程、判定结果，不写响应原文。
        """
        record = self.credentials.usable(owner_qq)
        if record is None or not record.get("verified"):
            return "unknown"
        actual_owner = str(record["owner_qq"])
        authorization_id = record["authorization_id"]
        try:
            scope = self.scope()
        except ActivityError:
            return "unknown"
        flow_id = scope["allowed"].get("login_streak_7")
        if not flow_id:
            return "unknown"
        flow_id = int(flow_id)
        verdict = "unknown"
        async with self._lock(f"owner:{actual_owner}"):
            try:
                record = self.credentials.usable(actual_owner)
                if record is None or record["authorization_id"] != authorization_id:
                    return "unknown"
                prior_record = dict(record)
                role = record.get("role") or {}
                has_team_self = False
                if not role and record.get("team_id") is not None:
                    business = await self._query(record, "team_info", None)
                    identity = _team_snapshot(business, record)["identity"]
                    if identity is None:
                        raise ActivityError("missing_role")
                    role = identity["role"]
                    has_team_self = True
                    if role:
                        actual_owner = self._apply_identity_update(
                            actual_owner, record, identity
                        )
                        record = self.credentials.usable(actual_owner) or record
                corrected_role, constant_channel = await self._claim_role_info(
                    record,
                    role,
                    None,
                    has_team_self=has_team_self,
                    fallback_source_record=prior_record,
                )
                if constant_channel is None:
                    if (
                        corrected_role != role
                        or record.get("role_app_id_verified") is not True
                    ):
                        self.credentials.update_identity(
                            actual_owner,
                            expected_headers=record["headers"],
                            expected_authorization_id=record["authorization_id"],
                            team_id=record.get("team_id"),
                            team_name=record.get("team_name"),
                            role=corrected_role,
                            nickname=record.get("nickname", ""),
                            avatar=record.get("avatar", ""),
                            role_app_id_verified=True,
                        )
                    fresh = self.credentials.usable(actual_owner)
                    if fresh is None:
                        return "unknown"
                    record = fresh
                else:
                    fresh = self.credentials.usable(actual_owner)
                    if fresh is None:
                        return "unknown"
                    record = {
                        **fresh,
                        "role": corrected_role,
                        "_channel_constant_fallback": constant_channel,
                    }
                status = await self._write_outcome(record, flow_id, claim_guard=claim_guard)
                if status == "invalid_credential":
                    try:
                        await self._invalidate_credential(record)
                    except (CredentialError, OSError):
                        raise ActivityError("storage") from None
                    raise ActivityError("invalid_credential")
                self._used(record)
            except CredentialError as error:
                if error.reason == "invalid_credential":
                    logger.info(
                        "[超核签到] 超核身份探测 owner=%s 凭证已失效",
                        actual_owner,
                    )
                else:
                    logger.info(
                        "[超核签到] 超核身份探测失败 owner=%s code=%s",
                        actual_owner,
                        error.reason or error.category,
                    )
            except ActivityError as error:
                if error.code == "invalid_credential":
                    logger.info(
                        "[超核签到] 超核身份探测 owner=%s 凭证已失效",
                        actual_owner,
                    )
                else:
                    logger.info(
                        "[超核签到] 超核身份探测失败 owner=%s code=%s",
                        actual_owner,
                        error.code,
                    )
        platforms = self._owner_platforms(record)
        if platform_id and platform_id.strip():
            platforms = [platform_id.strip()]
        for plat in platforms:
            status = self.store.supercore_identity(plat, actual_owner)["status"]
            if status in ("supercore", "non_supercore"):
                verdict = status
                break
        logger.info(
            "[超核签到] 超核身份探测 owner=%s flow=%s result=%s",
            actual_owner,
            flow_id,
            verdict,
        )
        return verdict
    async def _snapshot(self, record: dict, team_id: str | None = None) -> dict:
        # The two calls share one chosen owner; errors never retry another owner.
        business = await self._query(record, "team_info", team_id)
        snapshot = _team_snapshot(business, record)
        if team_id is not None:
            current = self._team(team_id)
            if current.get("server_team_id") not in (None, snapshot["server_team_id"]):
                raise ActivityError("team_mismatch")
        await self._read_snapshot_points(record, snapshot, team_id)
        identity = snapshot.pop("identity")
        if identity is not None:
            if not identity.get("role") and record.get("role"):
                identity = {**identity, "role": record["role"]}
            try:
                new_owner = self._apply_identity_update(
                    record["owner_qq"], record, identity
                )
                record["owner_qq"] = new_owner
            except CredentialError:
                raise ActivityError("storage") from None
        return snapshot

    def _used(self, record: dict) -> None:
        try:
            self.credentials.mark_used(
                record["owner_qq"], expected_headers=record["headers"],
                expected_authorization_id=record["authorization_id"],
            )
        except CredentialError:
            raise ActivityError("storage") from None

    def _unique(self, snapshot: dict, team_id: str | None = None) -> None:
        if any(
            team["team_id"] != team_id
            and team.get("server_team_id") == snapshot["server_team_id"]
            for team in self.store.teams()
        ):
            raise ActivityError("duplicate_team")

    async def create_team(
        self,
        *,
        umo: str,
        platform_id: str,
        group_id: str,
        registrant: str,
        name: str = "",
        group_members: list[dict],
    ) -> dict:
        record = self.credentials.usable(registrant)
        if record is None or (
            record.get("team_id") is None
            and self.credentials.usable_for_initiator(registrant) is not None
        ):
            alt = self.credentials.usable_for_initiator(registrant)
            if alt is not None:
                record = alt
        if record is None:
            raise ActivityError("no_credential")
        snapshot = await self._snapshot(record)
        fresh = self.credentials.usable(record["owner_qq"]) or record
        self._used(fresh)
        existing = next((
            team for team in self.store.teams()
            if team.get("server_team_id") == snapshot["server_team_id"]
        ), None)
        if (
            existing and existing.get("auto_registered")
            and (existing["platform_id"], existing["group_id"]) == (platform_id, group_id)
        ):
            try:
                self.store.bind_activity(existing["team_id"], snapshot, group_members)
                member_id = next(
                    key for key, mate in snapshot["activity_members"].items()
                    if mate["uid"] == fresh["owner_qq"]
                )
                return self.store.map_member(
                    existing["team_id"], member_id, registrant, group_members
                )
            except OSError:
                raise ActivityError("storage") from None
        self._unique(snapshot)
        initial_mappings = (
            {fresh["owner_qq"]: registrant}
            if fresh["owner_qq"] != registrant
            else None
        )
        try:
            return self.store.create_team(
                umo=umo,
                platform_id=platform_id,
                group_id=group_id,
                registrant=registrant,
                name=name,
                activity=snapshot,
                group_members=group_members,
                initial_mappings=initial_mappings,
            )
        except OSError:
            raise ActivityError("storage") from None
    async def refresh(
        self, team_id: str, group_members: list[dict], *, owner_qq=None, slot=None
    ) -> dict:
        async with self._lock(team_id):
            team = self._team(team_id)
            attempts = None
            key = str(slot)
            if slot is not None:
                day = timeutil.today(self.clock())
                if self._slots.get(team_id, (None,))[0] != day:
                    self._slots[team_id] = (day, {})
                attempts = self._slots[team_id][1]
                if key in attempts:
                    if attempts[key] is not None:
                        raise ActivityError(attempts[key])
                    return team
                # Interrupted requests also count; a cancelled read must not double the slot budget.
                attempts[key] = "network"
            try:
                record = self._select(team, owner_qq)
                snapshot = await self._snapshot(record, team_id)
                self._unique(snapshot, team_id)
                self._used(record)
                initiator = record.get("initiator_qq")
                initial_mappings = (
                    {record["owner_qq"]: initiator}
                    if initiator and initiator != record["owner_qq"]
                    else None
                )
                result = self.store.bind_activity(
                    team_id,
                    snapshot,
                    group_members,
                    initial_mappings=initial_mappings,
                )
            except ActivityError as error:
                if attempts is not None:
                    attempts[key] = error.code
                raise
            except OSError:
                if attempts is not None:
                    attempts[key] = "storage"
                raise ActivityError("storage") from None
            if attempts is not None:
                attempts[key] = None
            return result

    async def refresh_baseline(self, team_id: str) -> dict:
        """Read team_points with one usable team credential and record today's baseline."""
        async with self._lock(team_id):
            team = self._team(team_id)
            if team.get("server_team_id") is None:
                return team
            record = self._select(team, None)
            business = await self._query(
                record, "team_points", team_id
            )
            order = list(team.get("activity_order", []))
            total, values = _point_values(business, len(order))
            self._used(record)
            points_map = dict(zip(order, values)) if values is not None else None
            at = self.clock().astimezone(timeutil.TZ)
            try:
                if points_map is None or (at.hour, at.minute) == (23, 59):
                    return self.store.record_points_only(
                        team_id,
                        points_map,
                        total_points=total,
                        at=at,
                    )
                return self.store.record_daily_baseline(
                    team_id,
                    points_map,
                    total_points=total,
                    at=at,
                )
            except OSError:
                raise ActivityError("storage") from None

    async def refresh_gifts(
        self, team_id: str, *, reuse_today_claim: bool = False
    ) -> dict:
        """Read each member's own daily status and reward quotas afresh."""
        async with self._lock(team_id):
            team = self._team(team_id)
            if team.get("server_team_id") is None:
                return team
            if not formation.ready(team):
                return team
            at = self.clock().astimezone(timeutil.TZ)
            today = timeutil.today(at)
            month = timeutil.month_of(at)
            states = dict(team.get("gift_states", {}))
            for member_id in team["activity_order"]:
                member = team["activity_members"][member_id]
                existing_record = self.credentials.get(member["uid"])
                if (
                    existing_record
                    and not existing_record.get("verified")
                ) or (
                    existing_record
                    and str(existing_record.get("team_id")) != team["server_team_id"]
                ):
                    existing_record = None
                record = (
                    existing_record
                    if existing_record and not existing_record.get("invalid")
                    else None
                )
                revision = record["revision"] if record else None
                prev = states.get(member_id)
                prev_same_month = (
                    isinstance(prev, dict) and prev.get("month") == month
                )
                if (
                    record
                    and reuse_today_claim
                    and prev_same_month
                    and str(prev.get("claim_at") or "")[:10] == today
                    and str(prev.get("checked_at") or "")[:10] == today
                    and prev.get("credential_revision") == revision
                    and prev.get("checkin") == "done"
                ):
                    state = dict(prev)
                elif record:
                    try:
                        business = await self._query(
                            record, "quota", team_id
                        )
                        state, _, _ = _personal_quota_state(
                            business,
                            at,
                            revision,
                            daily_flow=self.flow("daily_checkin"),
                            gift_flow=self.optional_flow("team_gift"),
                            reward_flows=self.reward_flows(),
                        )
                        if (
                            reuse_today_claim
                            and prev_same_month
                            and str(prev.get("claim_at") or "")[:10] == today
                            and prev.get("credential_revision") == revision
                        ):
                            state.update({
                                key: prev[key]
                                for key in ("claim_status", "claim_at")
                                if key in prev
                            })
                        self._used(record)
                    except ActivityError as error:
                        logger.warning(f"[超核签到] 成行礼读取失败 code={error.code}")
                        keep_prev = (
                            prev_same_month and error.code == "invalid_credential"
                        )
                        state = {
                            "status": (
                                "unopened"
                                if at.day < 8
                                else (
                                    prev.get("status", "unknown")
                                    if keep_prev
                                    and prev.get("status") in {"claimed", "pending"}
                                    else "unknown"
                                )
                            ),
                            "checked_at": (
                                prev.get("checked_at")
                                if keep_prev
                                else at.isoformat(timespec="seconds")
                            ),
                            "month": month,
                            "credential_revision": (
                                None if error.code == "invalid_credential" else revision
                            ),
                            "rewards": (
                                dict(prev.get("rewards") or {})
                                if keep_prev
                                else {str(points): "unknown" for points in REWARD_POINT_KEYS}
                            ),
                            "checkin": "unknown",
                        }
                elif existing_record and prev_same_month:
                    state = {
                        **prev,
                        "status": (
                            "unopened"
                            if at.day < 8
                            else (
                                "unknown"
                                if prev.get("status") == "unopened"
                                else prev.get("status", "unknown")
                            )
                        ),
                        "checkin": "unknown",
                        "credential_revision": None,
                    }
                else:
                    state = {
                        "status": "unopened" if at.day < 8 else "unknown",
                        "checked_at": at.isoformat(timespec="seconds"),
                        "month": month,
                        "credential_revision": None,
                        "rewards": {str(points): "unknown" for points in REWARD_POINT_KEYS},
                        "checkin": "unknown",
                    }
                states[member_id] = state
            inferred_checkins: dict[str, str] = {}
            baseline, _ = self.store.baseline_for_day(team_id, today)
            dropped = set(
                self.store.day_record(team_id, today).get("points_dropped") or []
            )
            synced_today = str(team.get("synced_at") or "")[:10] == today
            if baseline is not None and synced_today:
                for member_id, member in (team.get("activity_members") or {}).items():
                    st = states.get(member_id, {})
                    if (
                        str(st.get("checked_at") or "")[:10] == today
                        and st.get("checkin") in {"done", "pending"}
                    ):
                        continue
                    if (
                        member_id in baseline
                        and str(member_id) not in dropped
                        and member.get("points") is not None
                    ):
                        delta = int(member["points"]) - int(baseline[member_id])
                        if delta in {0, 1, 2, 3}:
                            inferred_checkins[member_id] = (
                                "done" if delta in {1, 3} else "pending"
                            )
            try:
                return self.store.record_activity_observations(
                    team_id,
                    states,
                    at=at,
                    inferred_checkins=inferred_checkins,
                )
            except OSError:
                raise ActivityError("storage") from None

    @claim_batch
    async def claim_daily(
        self,
        team_id: str,
        *,
        target_qq: str | None = None,
        slot: str | None = None,
        day: str | None = None,
        claim_guard=None,
    ) -> list[dict]:
        """Refresh each owner's role, then claim at most once per owner per run."""
        async with self._lock(team_id):
            results = []
            team = self._team(team_id)
            if team.get("server_team_id") is None:
                return results
            if not formation.ready(team):
                return results
            states = dict(team.get("gift_states", {}))
            at = self._claim_batch_time()
            claim_day = day or timeutil.today(at)
            month = timeutil.month_of(at)
            order = list(team.get("activity_order", []))
            if target_qq is not None:
                order = [
                    member_id
                    for member_id in order
                    if team.get("activity_members", {}).get(member_id, {}).get("reminder_qq")
                    == target_qq
                    or team.get("activity_members", {}).get(member_id, {}).get("uid")
                    == target_qq
                ]
                if not order:
                    return results
            authorizations = self._team_authorizations(team)
            for member_id in order:
                # A prior member's invalidation clears only that member's observations.
                team = self._team(team_id)
                member = team.get("activity_members", {}).get(member_id, {})
                if slot is not None and member.get("notification_mode") == "personal":
                    continue
                owner = member.get("uid")
                result = {
                    "team_id": team_id,
                    "member_id": member_id,
                    "owner_qq": owner,
                    "reminder_qq": member.get("reminder_qq"),
                    "status": "failed",
                    "at": at.isoformat(timespec="seconds"),
                }
                existing_record = self.credentials.get(owner)
                if (
                    existing_record
                    and not existing_record.get("verified")
                ) or (
                    existing_record
                    and str(existing_record.get("team_id")) != team["server_team_id"]
                ):
                    existing_record = None
                record = (
                    existing_record
                    if existing_record and not existing_record.get("invalid")
                    else None
                )
                if record and record["authorization_id"] != authorizations.get(str(owner)):
                    record = None
                prev = states.get(member_id)
                prev_same_month = (
                    isinstance(prev, dict) and prev.get("month") == month
                )
                state = {
                    "status": (
                        "unopened"
                        if at.day < 8
                        else (
                            prev.get("status", "unknown")
                            if existing_record
                            and prev_same_month
                            and prev.get("status") in {"claimed", "pending"}
                            else "unknown"
                        )
                    ),
                    "checked_at": result["at"],
                    "month": month,
                    "credential_revision": record["revision"] if record else None,
                    "rewards": (
                        dict(prev.get("rewards") or {})
                        if existing_record and prev_same_month and prev.get("rewards")
                        else {str(points): "unknown" for points in REWARD_POINT_KEYS}
                    ),
                    "checkin": "unknown",
                }
                if not record:
                    result["status"] = "no_credential"
                elif slot is not None and not self.store.begin_owner_claim(
                    owner, slot, day=claim_day
                ):
                    existing = self.store.owner_claim(owner, slot, day=claim_day) or {}
                    prior = str(existing.get("status") or "already")
                    result["status"] = (
                        "already"
                        if prior in {"claimed", "already", "pending"}
                        else prior
                    )
                    if result["status"] == "already":
                        state["checkin"] = "done"
                else:
                    async with self._lock(f"owner:{owner}"):
                        try:
                            record = self.credentials.usable(owner)
                            if record is None or record["authorization_id"] != authorizations.get(str(owner)):
                                raise ActivityError("no_credential")
                            # Refresh identity first, including legacy records without a role.
                            business = await self._query(
                                record, "team_info", team_id
                            )
                            snapshot = _team_snapshot(business, record)
                            self.store.record_team_formation(team_id, snapshot)
                            if not formation.ready(snapshot):
                                raise ActivityError("team_not_ready")
                            identity = snapshot["identity"]
                            if identity is None:
                                raise ActivityError("missing_role")
                            resolved_role, constant_channel = await self._claim_role_info(
                                record,
                                identity["role"],
                                team_id,
                                has_team_self=True,
                                claim_day=claim_day,
                            )
                            if constant_channel is None:
                                identity["role"] = resolved_role
                                updated = self.credentials.update_identity(
                                    owner,
                                    expected_headers=record["headers"],
                                    expected_authorization_id=record["authorization_id"],
                                    role_app_id_verified=True,
                                    **identity,
                                )
                                fresh_record = (
                                    self.credentials.usable(owner) if updated else None
                                )
                            else:
                                fresh_stored = self.credentials.usable(owner)
                                fresh_record = (
                                    {
                                        **fresh_stored,
                                        "role": resolved_role,
                                        "nickname": identity["nickname"],
                                        "avatar": identity["avatar"],
                                        "_channel_constant_fallback": constant_channel,
                                    }
                                    if fresh_stored is not None
                                    else None
                                )
                            if fresh_record is None:
                                result["status"] = "no_credential"
                            else:
                                record = fresh_record
                                quota = await self._query(
                                    record, "quota", team_id
                                )
                                state, remaining, qualified = _personal_quota_state(
                                    quota,
                                    at,
                                    record["revision"],
                                    daily_flow=self.flow("daily_checkin"),
                                    gift_flow=self.optional_flow("team_gift"),
                                    reward_flows=self.reward_flows(),
                                )
                                if remaining is None:
                                    result["status"] = "failed"
                                elif remaining == 0:
                                    result["status"] = "already"
                                    self.store.record_flow_ineligible(
                                        str(owner),
                                        int(self.flow("daily_checkin")),
                                        claim_day,
                                        "already",
                                    )
                                elif not qualified:
                                    result["status"] = "not_logged_in"
                                else:
                                    daily_flow = self.flow("daily_checkin")
                                    result["status"] = await self._write_outcome(
                                        record,
                                        daily_flow,
                                        daily_flow_id=daily_flow,
                                        claim_guard=claim_guard,
                                    )
                                    if result["status"] == "invalid_credential":
                                        try:
                                            await self._invalidate_credential(record, team_id)
                                        except (CredentialError, OSError, TeamError):
                                            raise ActivityError("storage") from None
                                        raise ActivityError("invalid_credential")
                                    if result["status"] in {"claimed", "already"}:
                                        # A write response is not proof of the resulting state.
                                        # Re-read once and report unconfirmed instead of success.
                                        confirmed = await self._query(
                                            record, "quota", team_id
                                        )
                                        state, _, _ = _personal_quota_state(
                                            confirmed,
                                            at,
                                            record["revision"],
                                            daily_flow=self.flow("daily_checkin"),
                                            gift_flow=self.optional_flow("team_gift"),
                                            reward_flows=self.reward_flows(),
                                        )
                                        result["status"] = _confirm_daily_status(
                                            result["status"],
                                            done=state["checkin"] == "done",
                                        )
                                        if result["status"] in {"claimed", "already"}:
                                            self.store.record_flow_ineligible(
                                                str(owner),
                                                int(daily_flow),
                                                claim_day,
                                                result["status"],
                                            )
                                self._used(record)
                        except CredentialError as error:
                            if error.category == "network":
                                result["status"] = "failed"
                            else:
                                raise ActivityError("storage") from None
                        except ActivityError as error:
                            if error.code == "team_not_ready":
                                result["status"] = "team_not_ready"
                                state["checkin"] = "unknown"
                            elif error.code == "missing_role":
                                result["status"] = "no_role"
                            elif error.code == "recent_role_unavailable":
                                result["status"] = "recent_role_unavailable"
                            elif error.code == "no_credential":
                                result["status"] = (
                                    "unconfirmed" if result["status"] in {"claimed", "already"} else "no_credential"
                                )
                                state["checkin"] = "unknown"
                                state["credential_revision"] = None
                            elif error.code == "invalid_credential":
                                result["status"] = "invalid_credential"
                                state["checkin"] = "unknown"
                                state["credential_revision"] = None
                            elif error.code == "claim_deadline" or not self._claim_batch_valid():
                                result["status"] = (
                                    "unconfirmed" if result["status"] in {"claimed", "already"} else "failed"
                                )
                                state["checkin"] = "unknown"
                            else:
                                result["status"] = "failed"
                        finally:
                            if slot is not None:
                                self.store.finish_owner_claim(
                                    owner, slot, result["status"], day=claim_day
                                )
                result["checkin"] = state["checkin"]
                states[member_id] = {
                    **state,
                    "claim_status": result["status"],
                    "claim_at": result["at"],
                }
                if not self._claim_batch_valid():
                    result["checkin"] = "unknown"
                    results.append(result)
                    return results
                try:
                    self.store.record_claim_result(team_id, member_id, result)
                except (OSError, TeamError):
                    raise ActivityError("storage") from None
                results.append(result)
            try:
                self.store.record_activity_observations(team_id, states, at=at)
            except (OSError, TeamError):
                raise ActivityError("storage") from None
            return results

    @claim_batch
    async def claim_one_owner(
        self,
        owner_qq: str,
        *,
        tasks: list[str] | tuple[str, ...] | None = None,
        points_cache: dict[str, int] | None = None,
        interval: float = 1.0,
        sleep=None,
        on_progress=None,
        team_id: str | None = None,
        fallback: bool = False,
        manual: bool = False,
        silent: bool = False,
        claim_guard=None,
    ) -> dict:
        """Run selected panel tasks with the owner's own credential and owner lock.

        The command default remains daily-only. Callers share a fresh points cache
        per scheduling invocation, keyed by real server team id, never local team.
        Returned task/reward statuses contain no server messages; callers own the
        owner ledger and notification delivery.
        """
        selected = ["daily_checkin"] if tasks is None else list(tasks)
        if not selected or any(task not in PANEL_TASK_IDS for task in selected):
            raise ActivityError("invalid_task")
        allowed = self.scope()["allowed"]
        if any(not allowed.get(key) for task in selected for key in _TASK_KEYS[task]):
            raise ActivityError("not_configured")
        at = self._claim_batch_time()
        result = {
            "owner_qq": owner_qq,
            "status": "no_credential",
            "checkin": "unknown",
            "at": at.isoformat(timespec="seconds"),
            "tasks": [],
            "rewards": {},
        }

        def finish(task: str, status: str) -> None:
            result["tasks"].append({
                "owner_qq": result["owner_qq"], "task": task,
                "status": status, "at": result["at"],
            })
            if on_progress is not None:
                on_progress(task, status)

        def failure(error: Exception) -> str:
            if isinstance(error, CredentialError):
                if error.category not in {"network", "activity"}:
                    raise ActivityError("storage") from None
                return "failed"
            if error.code == "storage":
                raise error
            return {
                "no_credential": "no_credential",
                "team_not_ready": "team_not_ready",
                "missing_role": "no_role",
                "recent_role_unavailable": "recent_role_unavailable",
                "invalid_credential": "invalid_credential",
            }.get(error.code, "failed")

        team_only = all(task in formation.TEAM_TASKS for task in selected)
        record = self.credentials.usable(owner_qq)
        if record is None or (team_only and record.get("team_id") is None):
            alt = self.credentials.usable_for_initiator(owner_qq)
            if alt is not None and (not team_only or alt.get("team_id") is not None):
                record = alt
        if record is None or (team_only and record.get("team_id") is None):
            for task in selected:
                finish(task, "no_credential")
            return result
        actual_owner = str(record["owner_qq"])
        authorization_id = record["authorization_id"]
        result["owner_qq"] = actual_owner
        wait = self._sleep if sleep is None else sleep
        cache = {} if points_cache is None else points_cache
        async with AsyncExitStack() as locks:
            if team_id is not None:
                await locks.enter_async_context(self._lock(team_id))
            await locks.enter_async_context(self._lock(f"owner:{actual_owner}"))
            member_id = None
            if team_id is not None:
                team = self._team(team_id)
                member_id = next(
                    (
                        key for key, mate in (team.get("activity_members") or {}).items()
                        if mate.get("uid") == actual_owner
                    ),
                    None,
                )
                if (
                    member_id is None
                    or str(record["team_id"]) != str(team.get("server_team_id"))
                ):
                    raise ActivityError("team_mismatch")
            try:
                # Re-read after waiting: another run may have invalidated it.
                record = self.credentials.usable(actual_owner)
                if record is None or record["authorization_id"] != authorization_id:
                    raise ActivityError("no_credential")
                record, quota = await self._panel_prepare(
                    record, team_id, require_team=team_only
                )
                actual_owner = str(record["owner_qq"])
                result["owner_qq"] = actual_owner
                if not isinstance(quota.get("holdList"), dict):
                    raise ActivityError("format")
            except (CredentialError, ActivityError) as error:
                result["status"] = failure(error)
                for task in selected:
                    finish(task, result["status"])
                if member_id is not None:
                    self._panel_persist(team_id, member_id, result["tasks"], None, record, at)
                return result
            initial_quota = quota
            wrote = False

            async def send_write(active_record, flow, *, daily_flow_id=None):
                nonlocal wrote
                self._require_claim_batch()
                if not manual and daily_flow_id is None:
                    conclusion = self.store.flow_conclusion(
                        actual_owner, int(flow), timeutil.today(at)
                    )
                    if conclusion is not None:
                        return (
                            "already"
                            if conclusion in {"claimed", "already"}
                            else conclusion
                        )
                if wrote:
                    await wait(interval)
                if fallback and flow in {allowed.get(key) for key in SUPERCORE_EXCLUSIVE_FLOW_KEYS}:
                    if any(
                        self.store.supercore_identity(plat, actual_owner)["status"] == "non_supercore"
                        for plat in self._owner_platforms(active_record, team_id)
                    ):
                        return "not_supercore"
                wrote = True
                return await self._write_outcome(
                    active_record, flow, daily_flow_id=daily_flow_id, team_id=team_id,
                    fallback_day=timeutil.today(at) if fallback else None,
                    claim_guard=claim_guard,
                )
            for index, task in enumerate(selected):
                if not self._claim_batch_valid():
                    for rest in selected[index:]:
                        finish(rest, "failed")
                    break
                if record.get("_channel_constant_fallback") and self.store.channel_appid_rejected(
                    actual_owner, timeutil.today(at)
                ):
                    for rest in selected[index:]:
                        if on_progress is not None:
                            on_progress(rest, None)
                        finish(rest, "recent_role_unavailable")
                    break
                if fallback and not timeutil.within_claim_day(
                    self.clock(), timeutil.today(at),
                    self.store.settings_snapshot().get("month_end_reset_time") or "",
                ):
                    for rest in selected[index:]:
                        finish(rest, "failed")
                    break
                if on_progress is not None:
                    on_progress(task, None)
                try:
                    if task in formation.TEAM_TASKS and not record.get("_team_ready", False):
                        finish(task, "team_not_ready")
                        continue
                    flows = [int(allowed[key]) for key in _TASK_KEYS[task]]
                    if task in CONDITIONAL_PANEL_TASKS:
                        points = 0
                        if task == "team_point_tiers":
                            server_id = str(record["team_id"])
                            async with self._lock(f"points:{server_id}"):
                                if server_id not in cache:
                                    business = await self._query(record, "team_points")
                                    cache[server_id] = _integer(business.get("totalPoint"))
                                points = cache[server_id]
                        targets = reward_targets(
                            points=points, day=at.day,
                            gift_flow=self.optional_flow("team_gift")
                            if task == "team_gift" else None,
                            tier_flows=self.tier_flows()
                            if task == "team_point_tiers" else {},
                        )
                        flows = [flow for _, _, flow in targets]
                    if not flows:
                        status = "ineligible"
                    elif task == "daily_checkin":
                        status, quota = await self._panel_daily(
                            record, quota, team_id, send_write
                        )
                    elif task == "daily_task":
                        status, quota = await self._panel_share(
                            record, quota, team_id, flows, send_write
                        )
                    else:
                        details = {}
                        try:
                            status, quota = await self._panel_rewards(
                                record, quota, team_id, flows, send_write,
                                details=details,
                                respect_day_conclusion=not manual,
                            )
                        finally:
                            if task in CONDITIONAL_PANEL_TASKS:
                                result["rewards"].update({
                                    "gift" if kind == "gift" else str(tier): details.get(flow, "failed")
                                    for kind, tier, flow in targets
                                })
                except (CredentialError, ActivityError) as error:
                    status = failure(error)
                    if isinstance(error, ActivityError) and error.code in {"claim_inactive", "claim_deadline"}:
                        finish(task, status)
                        for rest in selected[index + 1:]:
                            finish(rest, status)
                        break
                finish(task, status)
                if status in {"invalid_credential", "no_credential"}:
                    for rest in selected[index + 1:]:
                        finish(rest, status)
                    break
            daily = next(
                (row for row in result["tasks"] if row["task"] == "daily_checkin"), None
            )
            if any(row["status"] == "invalid_credential" for row in result["tasks"]):
                result["status"] = "invalid_credential"
            else:
                result["status"] = daily["status"] if daily else _rollup_reward_status({
                    row["task"]: row["status"] for row in result["tasks"]
                })
                if not self._claim_batch_valid():
                    return result
                remaining = _hold_remain(quota, self.flow("daily_checkin"))
                result["checkin"] = (
                    "unknown" if remaining is None else "done" if remaining == 0 else "pending"
                )
                self._used(record)
            if member_id is not None:
                self._panel_persist(
                    team_id, member_id, result["tasks"], quota, record, at,
                    initial_quota=initial_quota, notify_receipts=not (fallback or silent),
                )
            return result

    @claim_batch
    async def claim_team_rewards(
        self,
        team_id: str,
        *,
        at: datetime | None = None,
        interval: float = 1.0,
        sleep=None,
        claim_guard=None,
    ) -> list[dict[str, object]]:
        """领取小队成行礼与已达成档位的积分礼包。

        顺序沿用 `claim_daily`：522109 刷新本人角色 → 521971 读 holdList →
        待领时才发写请求 → 再读一次 521971 确认 remain 归零。

        - 成行礼每自然月 8 日才开放，`GIFT_OPEN_DAY` 之前不发任何请求。
        - 档位礼包只领小队总积分已达成的档位，未达成的档位不下发，
          避免拿注定失败的条件换一个 40006。
        - 两个 `remain` 都为 0 的流程不再重复领取，也不写状态。
        - 每次写请求之间至少间隔 `interval` 秒，与面板代领保持一致。

        只返回固定状态码，绝不回传服务端原文。
        """
        wait = self._sleep if sleep is None else sleep
        moment = (at or self.clock()).astimezone(timeutil.TZ)
        async with self._lock(team_id):
            team = self._team(team_id)
            if team.get("server_team_id") is None:
                return []
            if not formation.ready(team):
                return []
            authorizations = self._team_authorizations(team)
            targets = reward_targets(
                points=self.store.points(team) or 0,
                day=moment.day,
                gift_flow=self.optional_flow("team_gift"),
                tier_flows=self.tier_flows(),
            )
            if not targets:
                return []
            results: list[dict[str, object]] = []
            # 全队共用：任意两次写请求之间都至少间隔 interval 秒，而不是按队员
            # 各自计算。5 人小队最多 6 次写请求时也不会连续打服务器。
            wrote = False

            async def send_write(active_record, flow):
                nonlocal wrote
                if wrote:
                    await wait(interval)
                wrote = True
                return await self._write_outcome(active_record, flow, claim_guard=claim_guard)

            for member_id in team.get("activity_order", []):
                member = (team.get("activity_members") or {}).get(member_id, {})
                if claim_guard is not None and member.get("notification_mode") == "personal":
                    continue
                owner = member.get("uid")
                record = self._panel_record(team, owner or "")
                if record and record["authorization_id"] != authorizations.get(str(owner)):
                    record = None
                row: dict[str, object] = {
                    "team_id": team_id,
                    "member_id": member_id,
                    "owner_qq": owner,
                    "status": "no_credential" if record is None else "failed",
                    "rewards": {},
                }
                if record is not None:
                    try:
                        record, quota = await self._panel_prepare(record, team_id)
                        outcomes, quota, _ = await self._claim_reward_flows(
                            record, quota, team_id,
                            [flow for _, _, flow in targets], send_write,
                            confirm_already=False,
                            respect_day_conclusion=True,
                        )
                        claimed = {
                            "gift" if kind == "gift" else str(tier): outcomes[flow]
                            for kind, tier, flow in targets
                        }
                        row["rewards"] = claimed
                        row["status"] = _rollup_reward_status(claimed)
                        self._used(record)
                        self._panel_persist(
                            team_id, member_id, [], quota, record, moment,
                            notify_receipts=False,
                        )
                    except CredentialError as error:
                        if error.category == "network":
                            row["status"] = "failed"
                        else:
                            raise ActivityError("storage") from None
                    except ActivityError as error:
                        if error.code == "storage":
                            raise
                        row["status"] = (
                            "no_credential"
                            if error.code == "no_credential"
                            else "no_role"
                            if error.code == "missing_role"
                            else "recent_role_unavailable"
                            if error.code == "recent_role_unavailable"
                            else "invalid_credential"
                            if error.code == "invalid_credential"
                            else "failed"
                        )
                results.append(row)
            return results

    def _panel_owner(self, team_id: str, target_qq: str) -> str:
        team = self._team(team_id)
        owner = next(
            (
                mate.get("uid")
                for mate in (team.get("activity_members") or {}).values()
                if mate.get("reminder_qq") == target_qq or mate.get("uid") == target_qq
            ),
            target_qq,
        )
        return str(owner)

    @claim_batch
    async def run_panel_tasks(
        self,
        team_id: str,
        *,
        target_qq: str,
        tasks: list[str],
        interval: float = 1.0,
        sleep=None,
        on_progress=None,
    ) -> list[dict[str, object]]:
        """Run the selected panel tasks for one member, in the given order.

        The whole run holds one team lock, so the per-task helpers below never
        take it themselves. Role correction and the first quota read are shared;
        each task re-reads quota only after it sent a write request.

        ``on_progress`` is called as ``on_progress(task, None)`` when a task
        starts and ``on_progress(task, status)`` when it finishes, so the panel
        can show per-task progress while one request is still in flight.
        """
        if not tasks or any(task not in PANEL_TASK_IDS for task in tasks):
            raise ActivityError("invalid_task")
        wait = self._sleep if sleep is None else sleep
        owner = self._panel_owner(team_id, target_qq)
        authorization_id = self.credentials.authorization_id(owner)
        async with self._lock(team_id), self._lock(f"owner:{owner}"):
            team = self._team(team_id)
            if team.get("server_team_id") is None:
                raise ActivityError("missing_team")
            found = next(
                (
                    (member_id, mate)
                    for member_id, mate in (team.get("activity_members") or {}).items()
                    if mate.get("reminder_qq") == target_qq or mate.get("uid") == target_qq
                ),
                None,
            )
            if found is None:
                raise ActivityError("missing_member")
            member_id, mate = found
            # 编号来自本期解析结果；缺项直接报未配置，不回退内置编号。
            allowed = self.scope()["allowed"]
            at = self._claim_batch_time()
            plan = []
            # 当前没有可领项的附加任务：不进入执行计划，但要如实回报，
            # 不能让用户以为点了没反应。
            skipped: list[str] = []
            for task in tasks:
                keys = _TASK_KEYS[task]
                missing = [key for key in keys if not allowed.get(key)]
                if missing:
                    raise ActivityError("not_configured")
                if task in CONDITIONAL_PANEL_TASKS:
                    # 成行礼与档位礼包要按本期小队的开放日和已达档位再筛一遍：
                    # 编号齐全也不等于能发写请求，未开放或未达成的档位一律不下发。
                    flows = self._conditional_flows(task, team, at)
                    if not flows:
                        skipped.append(task)
                        continue
                    plan.append((task, flows))
                else:
                    plan.append((task, [int(allowed[key]) for key in keys]))
            if not plan:
                # 选中的任务当前都不可领（未开放 / 未达档 / 编号缺项已在上方抛错）：
                # 不发任何请求，如实回报，避免用户以为点了没反应。
                return [
                    self._panel_result(member_id, task, "ineligible", at)
                    for task in skipped
                ]
            record = self._panel_record(team, mate.get("uid") or "")
            if record is None or record["authorization_id"] != authorization_id:
                return self._panel_abort(
                    member_id, plan, "no_credential", at, skipped=skipped
                )
            try:
                record, quota = await self._panel_prepare(record, team_id, require_team=False)
            except CredentialError as error:
                if error.category in {"network", "activity"}:
                    return self._panel_abort(
                        member_id, plan, "failed", at, skipped=skipped
                    )
                raise ActivityError("storage") from None
            except ActivityError as error:
                if error.code == "storage":
                    raise
                status = (
                    "no_credential"
                    if error.code == "no_credential"
                    else "no_role"
                    if error.code == "missing_role"
                    else "recent_role_unavailable"
                    if error.code == "recent_role_unavailable"
                    else "invalid_credential"
                    if error.code == "invalid_credential"
                    else "failed"
                )
                return self._panel_abort(
                    member_id, plan, status, at, skipped=skipped
                )
            initial_quota = quota
            results: list[dict[str, object]] = []
            wrote = False
            current_task_waited = False

            async def send_write(
                active_record: dict, flow: int, *, daily_flow_id: int | None = None
            ) -> str:
                nonlocal wrote, current_task_waited
                if wrote and not current_task_waited:
                    await wait(interval)
                    current_task_waited = True
                wrote = True
                current_task_waited = True
                return await self._write_outcome(
                    active_record, flow, daily_flow_id=daily_flow_id
                )

            for index, (task, flow_ids) in enumerate(plan):
                if task in formation.TEAM_TASKS and not record.get("_team_ready", False):
                    results.append(self._panel_result(member_id, task, "team_not_ready", at))
                    if on_progress is not None:
                        on_progress(task, "team_not_ready")
                    continue
                if not self._claim_batch_valid():
                    results.extend(
                        self._panel_result(member_id, rest, "failed", at)
                        for rest, _ in plan[index:]
                    )
                    break
                if record.get("_channel_constant_fallback") and self.store.channel_appid_rejected(
                    str(record["owner_qq"]), timeutil.today(at)
                ):
                    for rest, _ in plan[index:]:
                        if on_progress is not None:
                            on_progress(rest, None)
                        results.append(
                            self._panel_result(
                                member_id, rest, "recent_role_unavailable", at
                            )
                        )
                        if on_progress is not None:
                            on_progress(rest, "recent_role_unavailable")
                    break
                current_task_waited = False
                status = "failed"
                if on_progress is not None:
                    on_progress(task, None)
                try:
                    if task == "daily_checkin":
                        status, quota = await self._panel_daily(
                            record, quota, team_id, send_write
                        )
                    elif task == "daily_task":
                        status, quota = await self._panel_share(
                            record, quota, team_id, flow_ids, send_write
                        )
                    else:
                        status, quota = await self._panel_rewards(
                            record, quota, team_id, flow_ids, send_write
                        )
                except CredentialError as error:
                    if error.category in {"network", "activity"}:
                        status = "failed"
                    else:
                        raise ActivityError("storage") from None
                except ActivityError as error:
                    if error.code == "storage":
                        raise
                    status = (
                        "no_credential"
                        if error.code == "no_credential"
                        else "invalid_credential"
                        if error.code == "invalid_credential"
                        else "no_role"
                        if error.code == "missing_role"
                        else "recent_role_unavailable"
                        if error.code == "recent_role_unavailable"
                        else "failed"
                    )
                results.append(self._panel_result(member_id, task, status, at))
                if on_progress is not None:
                    on_progress(task, status)
                if status in {"invalid_credential", "no_credential"}:
                    # A revoked or rejected authorization cannot serve later tasks.
                    results.extend(
                        self._panel_result(member_id, rest, status, at)
                        for rest, _ in plan[index + 1:]
                    )
                    break
            self._panel_persist(
                team_id,
                member_id,
                results,
                quota,
                record,
                at,
                initial_quota=initial_quota,
            )
            # 被跳过的附加任务排在后面：它们没发请求，也不参与台账写入。
            results.extend(
                self._panel_result(member_id, task, "ineligible", at)
                for task in skipped
            )
            return results

    def _conditional_flows(self, task: str, team: dict, at: datetime) -> list[int]:
        """按本期小队的开放日与已达档位，取这次真正该尝试的流程编号。

        面板手动执行与定时任务共用同一套筛选（`reward_targets`）：
        成行礼 8 日前、积分未达成的档位都不下发，避免用注定失败的
        条件去换一个 40006。返回空列表表示当前没有可领取项。
        """
        targets = reward_targets(
            points=self.store.points(team) or 0,
            day=at.day,
            gift_flow=self.optional_flow("team_gift") if task == "team_gift" else None,
            tier_flows=self.tier_flows() if task == "team_point_tiers" else {},
        )
        return [flow for _, _, flow in targets]

    def _panel_record(self, team: dict, owner: str) -> dict | None:
        existing = self.credentials.get(owner) if owner else None
        if existing and (
            not existing.get("verified")
            or str(existing.get("team_id")) != team["server_team_id"]
        ):
            existing = None
        return existing if existing and not existing.get("invalid") else None

    async def _panel_prepare(
        self, record: dict, team_id: str | None, *, require_team: bool = True
    ) -> tuple[dict, dict]:
        """Correct the role once, then read the shared quota table once."""
        owner = str(record["owner_qq"])
        if record.get("team_id") is None and not require_team:
            role = await self._claim_role(
                record, record.get("role") or {}, team_id, has_team_self=False
            )
            updated = self.credentials.update_identity(
                owner,
                expected_headers=record["headers"],
                expected_authorization_id=record["authorization_id"],
                team_id=None,
                team_name=None,
                role=role,
                nickname=record.get("nickname", ""),
                avatar=record.get("avatar", ""),
                role_app_id_verified=True,
            )
            fresh = self.credentials.usable(owner)
            if not updated or fresh is None:
                raise ActivityError("no_credential")
            fresh["_team_ready"] = False
            quota = await self._query(fresh, "quota", team_id)
            return fresh, quota
        business = await self._query(record, "team_info", team_id)
        snapshot = _team_snapshot(business, record)
        registered_id = team_id
        if registered_id is None:
            registered_id = next((
                team["team_id"] for team in self.store.teams()
                if team.get("server_team_id") == snapshot["server_team_id"]
            ), None)
        if registered_id is not None:
            self.store.record_team_formation(registered_id, snapshot)
        if require_team and not formation.ready(snapshot):
            raise ActivityError("team_not_ready")
        identity = snapshot["identity"]
        has_team_self = identity is not None
        if identity is None:
            if require_team or formation.ready(snapshot):
                raise ActivityError("missing_role")
            identity = {
                "team_id": record.get("team_id"), "team_name": record.get("team_name"),
                "role": record.get("role") or {}, "nickname": record.get("nickname", ""),
                "avatar": record.get("avatar", ""),
            }
        resolved_role, constant_channel = await self._claim_role_info(
            record, identity["role"], team_id, has_team_self=has_team_self
        )
        if constant_channel is None:
            identity["role"] = resolved_role
            target_owner = self._apply_identity_update(
                owner, record, identity, role_app_id_verified=True
            )
            fresh = self.credentials.usable(target_owner)
            if fresh is None:
                raise ActivityError("no_credential")
        else:
            fresh_stored = self.credentials.usable(owner)
            if fresh_stored is None:
                raise ActivityError("no_credential")
            fresh = {
                **fresh_stored,
                "role": resolved_role,
                "nickname": identity["nickname"],
                "avatar": identity["avatar"],
                "_channel_constant_fallback": constant_channel,
            }
        fresh["_team_ready"] = formation.ready(snapshot)
        quota = await self._query(fresh, "quota", team_id)
        if team_id is not None:
            self._used(fresh)
        return fresh, quota

    async def _panel_daily(
        self, record: dict, quota: dict, team_id: str | None, send_write
    ) -> tuple[str, dict]:
        """daily_checkin keeps the command path's pre-check and post-check semantics."""
        self._require_claim_batch()
        flow = self.flow("daily_checkin")
        claim_day = timeutil.today(self.clock())
        owner = str(record["owner_qq"])
        remaining = _hold_remain(quota, flow)
        if remaining is None:
            return "failed", quota
        if remaining == 0:
            self.store.record_flow_ineligible(owner, int(flow), claim_day, "already")
            return "already", quota
        if not _hold_qualified(quota, flow):
            return "not_logged_in", quota
        status = await send_write(record, flow, daily_flow_id=flow)
        if status == "invalid_credential":
            await self._invalidate_credential(record, team_id)
            raise ActivityError("invalid_credential")
        if status not in {"claimed", "already"}:
            return status, quota
        try:
            confirmed = await self._query(record, "quota", team_id)
        except ActivityError as error:
            if error.code == "claim_deadline" or not self._claim_batch_valid():
                return "unconfirmed", quota
            raise
        final_status = _confirm_daily_status(
            status, done=_hold_remain(confirmed, flow) == 0
        )
        if final_status in {"claimed", "already"}:
            self.store.record_flow_ineligible(owner, int(flow), claim_day, final_status)
        return final_status, confirmed

    async def _panel_share(
        self, record: dict, quota: dict, team_id: str | None, flow_ids: list[int], send_write
    ) -> tuple[str, dict]:
        """Share precondition, then the daily task gift.

        claim_daily_task reads remain=0 both before the share and after the gift
        is taken, so only a spent share_daily_task together with a zero
        claim_daily_task means "already". A rejected share stops before the gift
        is requested.
        """
        self._require_claim_batch()
        share_flow, claim_flow = flow_ids
        claim_day = timeutil.today(self.clock())
        owner = str(record["owner_qq"])
        share_left = _hold_remain(quota, share_flow)
        claim_left = _hold_remain(quota, claim_flow)
        if share_left is None or claim_left is None:
            return "failed", quota
        if share_left == 0 and claim_left == 0:
            self.store.record_flow_ineligible(owner, int(share_flow), claim_day, "already")
            self.store.record_flow_ineligible(owner, int(claim_flow), claim_day, "already")
            return "already", quota
        if share_left > 0:
            outcome = await send_write(record, share_flow)
            if outcome == "invalid_credential":
                await self._invalidate_credential(record, team_id)
                raise ActivityError("invalid_credential")
            if outcome not in {"claimed", "already"}:
                return outcome, quota
        outcome = await send_write(record, claim_flow)
        if outcome == "invalid_credential":
            await self._invalidate_credential(record, team_id)
            raise ActivityError("invalid_credential")
        if outcome not in {"claimed", "already"}:
            return outcome, quota
        try:
            confirmed = await self._query(record, "quota", team_id)
        except ActivityError as error:
            if error.code == "claim_deadline" or not self._claim_batch_valid():
                return "unconfirmed", quota
            raise
        if (outcome == "claimed" or team_id is None) and _hold_remain(confirmed, claim_flow) != 0:
            return "unconfirmed", confirmed
        self.store.record_flow_ineligible(owner, int(share_flow), claim_day, outcome)
        self.store.record_flow_ineligible(owner, int(claim_flow), claim_day, outcome)
        return outcome, confirmed

    async def _claim_reward_flows(
        self,
        record: dict,
        quota: dict,
        team_id: str | None,
        flow_ids: list[int],
        send_write,
        *,
        details: dict[int, str] | None = None,
        confirm_already: bool = True,
        respect_day_conclusion: bool = False,
    ) -> tuple[dict[int, str], dict, list[int]]:
        """Shared qualification, safe write classification and quota confirmation."""
        outcomes = {} if details is None else details
        sent = []
        claim_day = timeutil.today(self.clock())
        owner = str(record["owner_qq"])
        receipt_statuses = {"claimed", "already"} if team_id is None else {"claimed"}

        def interrupted():
            for previous in sent:
                if outcomes[previous] in receipt_statuses:
                    outcomes[previous] = "unconfirmed"
            for remaining_flow in flow_ids:
                outcomes.setdefault(remaining_flow, "failed")
            return outcomes, quota, sent

        for index, flow in enumerate(flow_ids):
            if not self._claim_batch_valid():
                return interrupted()
            remaining = _hold_remain(quota, flow)
            if remaining is None:
                outcomes[flow] = "failed"
            elif remaining == 0:
                outcomes[flow] = "already"
                self.store.record_flow_ineligible(owner, int(flow), claim_day, "already")
            elif not _hold_qualified(quota, flow):
                outcomes[flow] = "ineligible"
            elif (
                respect_day_conclusion
                and (
                    conclusion := self.store.flow_conclusion(
                        owner, int(flow), claim_day
                    )
                )
                is not None
            ):
                outcomes[flow] = (
                    "already"
                    if conclusion in {"claimed", "already"}
                    else conclusion
                )
            else:
                sent.append(flow)
                outcomes[flow] = "failed"
                try:
                    outcomes[flow] = await send_write(record, flow)
                    if outcomes[flow] == "invalid_credential":
                        await self._invalidate_credential(record, team_id)
                        raise ActivityError("invalid_credential")
                    if record.get("_channel_constant_fallback") and self.store.channel_appid_rejected(
                        owner, claim_day
                    ):
                        for rest_flow in flow_ids[index + 1:]:
                            outcomes[rest_flow] = "recent_role_unavailable"
                        break
                except (ActivityError, CredentialError) as error:
                    if isinstance(error, ActivityError) and error.code == "claim_deadline":
                        return interrupted()
                    for previous in sent:
                        if outcomes[previous] in receipt_statuses:
                            outcomes[previous] = "unconfirmed"
                    raise
        confirmed_statuses = {"claimed", "already"} if confirm_already else {"claimed"}
        if any(outcomes[flow] in confirmed_statuses for flow in sent):
            awaiting_receipt = {
                flow: outcomes[flow] for flow in sent if outcomes[flow] in receipt_statuses
            }
            # Until a readable receipt arrives, no successful write is confirmed.
            for flow in awaiting_receipt:
                outcomes[flow] = "unconfirmed"
            try:
                quota = await self._query(record, "quota", team_id)
            except ActivityError as error:
                if error.code == "claim_deadline" or not self._claim_batch_valid():
                    return interrupted()
                raise
            for flow, status in awaiting_receipt.items():
                outcomes[flow] = _confirm_daily_status(
                    status, done=_hold_remain(quota, flow) == 0
                )
        for flow, status in outcomes.items():
            if status in {"claimed", "already"}:
                self.store.record_flow_ineligible(owner, int(flow), claim_day, status)
        return outcomes, quota, sent

    async def _panel_rewards(
        self,
        record: dict,
        quota: dict,
        team_id: str | None,
        flow_ids: list[int],
        send_write,
        *,
        details: dict[int, str] | None = None,
        respect_day_conclusion: bool = False,
    ) -> tuple[str, dict]:
        """Keep panel rollups while sharing per-flow outcomes with automatic claims."""
        outcomes, quota, sent = await self._claim_reward_flows(
            record,
            quota,
            team_id,
            flow_ids,
            send_write,
            details=details,
            respect_day_conclusion=respect_day_conclusion,
        )
        if not sent:
            statuses = set(outcomes.values())
            if "claimed" in statuses:
                return "claimed", quota
            if statuses and statuses <= {"already"}:
                return "already", quota
            if "ineligible" in statuses:
                return "ineligible", quota
            if "not_supercore" in statuses:
                return "not_supercore", quota
            if "no_role" in statuses:
                return "no_role", quota
            if "recent_role_unavailable" in statuses:
                return "recent_role_unavailable", quota
            return "already" if "already" in statuses else "failed", quota
        statuses = [outcomes[flow] for flow in sent]
        # Higher tiers rejected as ineligible do not downgrade a confirmed tier.
        if "unconfirmed" in statuses:
            return "unconfirmed", quota
        if "claimed" in statuses:
            return "claimed", quota
        if all(status == "already" for status in statuses):
            return "already", quota
        for kind in ("not_supercore", "no_role", "failed", "recent_role_unavailable"):
            if kind in statuses:
                return kind, quota
        return next(status for status in statuses if status != "already"), quota

    def _panel_claimed_receipts(
        self,
        team: dict,
        member_id: str,
        results: list[dict[str, object]],
        state: dict,
        initial_quota: dict | None = None,
    ) -> dict[str, list[str]]:
        """面板代领成功后要记的档位回执；键与提醒的 reward_notices 一致。

        只记录本次运行前 remain > 0、运行后归零的档位，避免把往日已领的
        历史档位误写入今日 auto_claimed 台账。
        """
        claimed_tasks = {
            str(row["task"])
            for row in results
            if row.get("status") == "claimed"
        }
        if not claimed_tasks & CONDITIONAL_PANEL_TASKS:
            return {}
        mate = (team.get("activity_members") or {}).get(str(member_id), {})
        qq = mate.get("reminder_qq")
        if not qq:
            return {}
        receipts: dict[str, list[str]] = {}
        if "team_gift" in claimed_tasks and state.get("status") == "claimed":
            gift_flow = self.optional_flow("team_gift")
            if (
                initial_quota is None
                or gift_flow is None
                or _hold_remain(initial_quota, gift_flow) != 0
            ):
                receipts["gift"] = [str(qq)]
        if "team_point_tiers" in claimed_tasks:
            for tier, flow_key in REWARD_POINT_KEYS.items():
                if (state.get("rewards") or {}).get(str(tier)) != "claimed":
                    continue
                flow = self.optional_flow(flow_key)
                if (
                    initial_quota is None
                    or flow is None
                    or _hold_remain(initial_quota, flow) != 0
                ):
                    receipts[str(tier)] = [str(qq)]
        return receipts

    def _panel_abort(
        self,
        member_id: str,
        plan: list[tuple[str, list[int]]],
        status: str,
        at: datetime,
        *,
        skipped: list[str] | None = None,
    ) -> list[dict[str, object]]:
        """Report one fixed status for every selected task without any request.

        Nothing was sent, so no claim observation is written: the member's stored
        state must keep whatever the last real read produced.

        `skipped` 是本来就没进计划的附加任务（未开放 / 未达档），它们同样要有
        结果，否则混合勾选时用户只看到一半反馈。
        """
        rows = [self._panel_result(member_id, task, status, at) for task, _ in plan]
        rows.extend(
            self._panel_result(member_id, task, "ineligible", at)
            for task in (skipped or [])
        )
        return rows

    def _panel_persist(
        self,
        team_id: str,
        member_id: str,
        results: list[dict[str, object]],
        quota: dict | None,
        record: dict | None,
        at: datetime,
        *,
        initial_quota: dict | None = None,
        notify_receipts: bool = True,
    ) -> None:
        """Persist the run once; only the daily sign-in result is a claim record.

        `claims` is the per-day sign-in ledger the roster and reminders read, so a
        reward-only run must not write into it. Per-task detail stays in the panel
        response instead of being written N times.
        """
        if not self._claim_batch_valid():
            return
        team = self._team(team_id)
        states = dict(team.get("gift_states", {}))
        daily = next(
            (row for row in results if row["task"] == "daily_checkin"), None
        )
        previous = dict(states.get(member_id) or {})
        month = timeutil.month_of(at)
        invalidated = any(
            row["status"] == "invalid_credential" for row in results
        )
        if invalidated:
            if previous.get("month") == month:
                state = {
                    **previous,
                    "status": (
                        "unopened"
                        if at.day < 8
                        else (
                            "unknown"
                            if previous.get("status") == "unopened"
                            else previous.get("status", "unknown")
                        )
                    ),
                    "checkin": "unknown",
                    "credential_revision": None,
                }
            else:
                state = {
                    "status": "unopened" if at.day < 8 else "unknown",
                    "checked_at": at.isoformat(timespec="seconds"),
                    "month": month,
                    "credential_revision": None,
                    "rewards": {str(points): "unknown" for points in REWARD_POINT_KEYS},
                    "checkin": "unknown",
                }
        elif quota is not None and record is not None:
            state = _personal_quota_state(
                quota,
                at,
                record["revision"],
                daily_flow=self.flow("daily_checkin"),
                gift_flow=self.optional_flow("team_gift"),
                reward_flows=self.reward_flows(),
            )[0]
        else:
            state = previous
        if not formation.ready(team):
            state["checkin"] = "unknown"
        # 面板代领成功后，按档位写当天台账：随后的提醒才能回执「已代为领取」。
        # 只认 claimed，与定时任务同一口径。用刚算出的 state，不读旧快照。
        panel_claimed = self._panel_claimed_receipts(
            team, member_id, results, state, initial_quota
        )
        if panel_claimed and notify_receipts:
            try:
                self.store.mark_auto_claimed(
                    team_id, panel_claimed, timeutil.today(at)
                )
            except (OSError, TeamError):
                raise ActivityError("storage") from None
        if daily is not None:
            states[member_id] = {
                **state,
                "claim_status": daily["status"],
                "claim_at": daily["at"],
            }
            try:
                self.store.record_claim_result(team_id, member_id, dict(daily))
            except (OSError, TeamError):
                raise ActivityError("storage") from None
        else:
            # Keep whatever the last sign-in attempt reported.
            states[member_id] = {
                **state,
                **{
                    key: previous[key]
                    for key in ("claim_status", "claim_at")
                    if key in previous
                },
            }
        try:
            self.store.record_activity_observations(team_id, states, at=at)
        except (OSError, TeamError):
            raise ActivityError("storage") from None

    @staticmethod
    def _panel_result(
        member_id: str, task: str, status: str, at: datetime
    ) -> dict[str, object]:
        return {
            "member_id": member_id,
            "task": task,
            "status": status,
            "at": at.isoformat(timespec="seconds"),
        }
