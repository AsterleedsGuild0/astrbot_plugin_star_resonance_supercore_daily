"""Activity snapshots, identity mapping and daily claim orchestration."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit

from astrbot.api import logger

from . import timeutil
from .claims import claim_outcome
from .credentials import (
    CredentialError, CredentialStore, ROLE_FLOW_IDS, request_activity,
    resolve_claim_role, role_from_member,
)
from .store import MAX_TEAM_MEMBERS, Store, TeamError

_MESSAGES = {
    "no_credential": "请先私聊 Bot 发送「超核 登录」，再刷新或建队。",
    "invalid_credential": "活动凭证已失效，请重新私聊 Bot 发送「超核 登录」。",
    "format": "活动接口格式发生变化，已保留最近一次成功数据。",
    "network": "活动服务器暂时无法读取，已保留最近一次成功数据。",
    "activity": "活动服务器未返回成功结果，已保留最近一次成功数据。",
    "team_mismatch": "凭证所属队伍或账号与本小队不一致，未更新数据。",
    "no_team": "凭证所属账号尚无活动小队，未登记或更新小队。",
    "duplicate_team": "这个服务器队伍已登记，请联系群管理员。",
    "missing_team": "小队不存在。",
    "storage": "活动数据或凭证保存失败，请联系管理员。",
    "missing_role": "未找到本人游戏角色，请先登录游戏并刷新小队。",
}
_REWARD_FLOWS = {
    str(points): str(flow)
    for points, flow in zip((10, 50, 100, 200, 300), range(522116, 522121))
}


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


def _business(payload: object, flow_id: int) -> dict:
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
    if flow_id in (522109, 522121) and "status" not in business:
        raise ActivityError("format")
    for field in ("status", "errCode"):
        if field in business and not _success(business[field]):
            raise ActivityError("activity")
    return business


def _action_message(payload: object) -> str:
    """Extract the business msg used by reward endpoints without echoing secrets."""
    if not isinstance(payload, dict):
        raise ActivityError("format")
    if type(payload.get("ret")) in (str, int) and str(payload["ret"]) == "7001":
        raise ActivityError("invalid_credential")
    business = payload.get("data")
    if isinstance(business, str):
        try:
            business = json.loads(business)
        except (ValueError, TypeError):
            business = None
    if not isinstance(business, dict):
        business = payload
    for value in (business.get("ret"), business.get("errCode")):
        if type(value) in (str, int) and str(value) == "7001":
            raise ActivityError("invalid_credential")
    message = business.get("msg", payload.get("msg", ""))
    if not isinstance(message, str) or len(message) > 256:
        raise ActivityError("format")
    if any(ord(char) < 32 or ord(char) == 127 for char in message):
        raise ActivityError("format")
    return message.strip()


def _display_text(value: object, headers: dict, *, maximum: int = 512) -> str:
    if not isinstance(value, str) or len(value) > maximum:
        raise ActivityError("format")
    if any(
        secret in value for secret in (headers["T-OPENID"], headers["T-ACCESS-TOKEN"])
    ):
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
    if str(record.get("team_id")) != server_id:
        raise ActivityError("team_mismatch")
    raw_members = team.get("team_mates")
    if (
        not isinstance(raw_members, list)
        or not 1 <= len(raw_members) <= MAX_TEAM_MEMBERS
    ):
        raise ActivityError("format")
    members, order, uids, dates, selves = {}, [], set(), [], []
    identity = None
    for raw in raw_members:
        if not isinstance(raw, dict):
            raise ActivityError("format")
        member_id = _identifier(raw.get("Member_id"))
        uid = _display_text(raw.get("uid"), record["headers"], maximum=128)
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
                identity = {
                    "team_id": team.get("team_id"),
                    "team_name": team.get("team_name"),
                    "role": role_from_member(raw),
                    "nickname": raw["name"],
                    "avatar": raw["avatar"],
                }
            except CredentialError:
                # Team-wide reads retain their previous compatibility; personal flows
                # report a missing role instead of sending a request without identity.
                identity = None
        members[member_id] = member
        order.append(member_id)
        uids.add(uid)
        dates.append(stamp)
    if selves != [record["owner_qq"]]:
        raise ActivityError("team_mismatch")
    if sum(member["leader"] for member in members.values()) != 1:
        raise ActivityError("format")
    # Persist only explicitly selected fields, never the server response itself.
    return {
        "server_team_id": server_id,
        "activity_members": members,
        "activity_order": order,
        "formed_on": timeutil.today(min(dates)),
        "identity": identity,
    }


def _attach_points(snapshot: dict, business: dict, at: datetime) -> None:
    points = business.get("points")
    if not isinstance(points, str):
        raise ActivityError("format")
    parts = points.split(",")
    if len(parts) != len(snapshot["activity_order"]):
        raise ActivityError("format")
    values = [_integer(part) for part in parts]
    total = _integer(business.get("totalPoint"))
    for member_id, value in zip(snapshot["activity_order"], values):
        snapshot["activity_members"][member_id]["points"] = value
    snapshot["server_points"] = total
    snapshot["synced_at"] = at.astimezone(timeutil.TZ).isoformat(timespec="seconds")


def _personal_quota_state(
    business: dict, at: datetime, revision: str | None
) -> tuple[dict, int | None, bool]:
    holds = business.get("holdList")
    if not isinstance(holds, dict):
        raise ActivityError("format")
    daily = holds.get("522114")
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
        "rewards": {points: "unknown" for points in _REWARD_FLOWS},
        "checkin": (
            "unknown" if remaining is None else "done" if remaining == 0 else "pending"
        ),
    }
    gift = holds.get("522113")
    if at.day >= 8 and isinstance(gift, dict) and "remain" in gift:
        try:
            state["status"] = "claimed" if _integer(gift["remain"]) == 0 else "pending"
        except ActivityError:
            pass
    for points, flow in _REWARD_FLOWS.items():
        quota = holds.get(flow)
        if isinstance(quota, dict) and "remain" in quota:
            try:
                state["rewards"][points] = (
                    "claimed" if _integer(quota["remain"]) == 0 else "unclaimed"
                )
            except ActivityError:
                pass
    return state, remaining, qualified


class ActivityService:
    def __init__(
        self,
        store: Store,
        credentials: CredentialStore,
        *,
        client=None,
        clock=timeutil.now,
    ):
        self.store = store
        self.credentials = credentials
        self.client = client
        self.clock = clock
        self._locks: dict[str, asyncio.Lock] = {}
        self._slots: dict[str, tuple[str, dict[str, str | None]]] = {}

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
    async def _claim_role(self, record: dict, role: dict, team_id: str) -> dict:
        try:
            return await resolve_claim_role(record["headers"], role, client=self.client)
        except CredentialError as error:
            if error.reason == "invalid_credential":
                try:
                    invalidated = self.credentials.mark_invalid(
                        record["owner_qq"], expected_headers=record["headers"]
                    )
                    if invalidated:
                        self.store.mark_credential_invalid(team_id, record["owner_qq"])
                except (CredentialError, OSError, TeamError):
                    raise ActivityError("storage") from None
                raise ActivityError("invalid_credential") from None
            if error.category == "identity":
                raise ActivityError("missing_role") from None
            raise ActivityError(
                "network" if error.category == "network" else "activity"
            ) from None

    async def _query(
        self, record: dict, flow_id: int, team_id: str | None = None
    ) -> dict:
        try:
            payload = await request_activity(
                record["headers"],
                flow_id,
                client=self.client,
                role=record.get("role") if flow_id in ROLE_FLOW_IDS else {},
                nickname=record.get("nickname", ""),
                avatar=record.get("avatar", ""),
            )
            return _business(payload, flow_id)
        except CredentialError as error:
            if error.reason == "missing_role":
                raise ActivityError("missing_role") from None
            raise ActivityError(
                "network" if error.category == "network" else "format"
            ) from None
        except ActivityError as error:
            if error.code == "invalid_credential":
                try:
                    invalidated = self.credentials.mark_invalid(
                        record["owner_qq"], expected_headers=record["headers"]
                    )
                    if invalidated and team_id is not None:
                        self.store.mark_credential_invalid(team_id, record["owner_qq"])
                except (CredentialError, OSError):
                    raise ActivityError("storage") from None
            raise

    async def run_reward_flows(
        self, team_id: str, flow_ids: list[int]
    ) -> list[dict[str, object]]:
        """Execute configured reward flows once per usable activity member."""
        async with self._lock(team_id):
            team = self._team(team_id)
            if team.get("server_team_id") is None:
                return []
            results: list[dict[str, object]] = []
            for member_id in team.get("activity_order", []):
                member = team.get("activity_members", {}).get(member_id, {})
                owner = member.get("uid")
                record = self.credentials.usable(owner) if owner else None
                # 522109 的 gameGopenid 会覆盖已校正的 game_app_id，写请求前每人重新校正一次。
                role_checked = False
                for flow_id in flow_ids:
                    result: dict[str, object] = {
                        "team_id": team_id,
                        "member_id": member_id,
                        "owner_qq": owner,
                        "flow_id": flow_id,
                        "status": "no_credential" if not record else "failed",
                        "msg": "",
                    }
                    if not record:
                        results.append(result)
                        continue
                    try:
                        if not role_checked:
                            business = await self._query(record, 522109, team_id)
                            identity = _team_snapshot(business, record)["identity"]
                            if identity is None:
                                raise ActivityError("missing_role")
                            identity["role"] = await self._claim_role(
                                record, identity["role"], team_id
                            )
                            self.credentials.update_identity(
                                owner, expected_headers=record["headers"], **identity
                            )
                            record = self.credentials.usable(owner)
                            role_checked = True
                        if not record or not record.get("role"):
                            raise ActivityError("missing_role")
                        payload = await request_activity(
                            record["headers"],
                            flow_id,
                            client=self.client,
                            role=record["role"],
                            nickname=record.get("nickname", ""),
                            avatar=record.get("avatar", ""),
                        )
                        message = _action_message(payload)
                        result["msg"] = message
                        result["status"] = "ok" if message else "failed"
                        self._used(record)
                    except ActivityError as error:
                        if error.code == "invalid_credential" and record:
                            try:
                                invalidated = self.credentials.mark_invalid(
                                    record["owner_qq"], expected_headers=record["headers"]
                                )
                                if invalidated:
                                    self.store.mark_credential_invalid(team_id, record["owner_qq"])
                            except (CredentialError, OSError, TeamError):
                                result["status"] = "storage"
                                results.append(result)
                                continue
                        result["status"] = error.code
                    except CredentialError as error:
                        result["status"] = (
                            "network" if error.category == "network" else "failed"
                        )
                    results.append(result)
            return results

    async def _snapshot(self, record: dict, team_id: str | None = None) -> dict:
        # The two calls share one chosen owner; errors never retry another owner.
        business = await self._query(record, 522109, team_id)
        snapshot = _team_snapshot(business, record)
        if team_id is not None:
            current = self._team(team_id)
            if current.get("server_team_id") not in (None, snapshot["server_team_id"]):
                raise ActivityError("team_mismatch")
        business = await self._query(record, 522121, team_id)
        _attach_points(snapshot, business, self.clock())
        identity = snapshot.pop("identity")
        if identity is not None:
            try:
                self.credentials.update_identity(
                    record["owner_qq"],
                    expected_headers=record["headers"],
                    **identity,
                )
            except CredentialError:
                raise ActivityError("storage") from None
        return snapshot

    def _used(self, record: dict) -> None:
        try:
            self.credentials.mark_used(
                record["owner_qq"], expected_headers=record["headers"]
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
        record = self._credential(registrant)
        snapshot = await self._snapshot(record)
        self._unique(snapshot)
        self._used(record)
        initial_mappings = (
            {record["owner_qq"]: registrant}
            if record["owner_qq"] != registrant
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
        """Read 522121 with one usable team credential and record today's baseline."""
        async with self._lock(team_id):
            team = self._team(team_id)
            if team.get("server_team_id") is None:
                return team
            record = self._select(team, None)
            business = await self._query(record, 522121, team_id)
            order = list(team.get("activity_order", []))
            raw_points = business.get("points")
            if not isinstance(raw_points, str):
                raise ActivityError("format")
            parts = raw_points.split(",")
            if len(parts) != len(order):
                raise ActivityError("format")
            values = [_integer(part) for part in parts]
            total = _integer(business.get("totalPoint"))
            self._used(record)
            points_map = dict(zip(order, values))
            at = self.clock().astimezone(timeutil.TZ)
            try:
                if (at.hour, at.minute) == (23, 59):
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
                    and prev.get("checkin") in {"done", "pending"}
                ):
                    state = dict(prev)
                elif record:
                    try:
                        business = await self._query(record, 521971, team_id)
                        state, _, _ = _personal_quota_state(business, at, revision)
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
                                else {points: "unknown" for points in _REWARD_FLOWS}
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
                        "rewards": {points: "unknown" for points in _REWARD_FLOWS},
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
                        if delta in {0, 1, 3}:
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

    async def claim_daily(
        self, team_id: str, *, target_qq: str | None = None
    ) -> list[dict]:
        """Refresh each owner's role, then claim at most once per owner per run."""
        async with self._lock(team_id):
            results = []
            team = self._team(team_id)
            if team.get("server_team_id") is None:
                return results
            states = dict(team.get("gift_states", {}))
            at = self.clock().astimezone(timeutil.TZ)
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
            for member_id in order:
                # A prior member's invalidation clears only that member's observations.
                team = self._team(team_id)
                member = team.get("activity_members", {}).get(member_id, {})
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
                        else {points: "unknown" for points in _REWARD_FLOWS}
                    ),
                    "checkin": "unknown",
                }
                if not record:
                    result["status"] = "no_credential"
                else:
                    try:
                        # Refresh identity first, including legacy records without a role.
                        business = await self._query(record, 522109, team_id)
                        identity = _team_snapshot(business, record)["identity"]
                        if identity is None:
                            raise ActivityError("missing_role")
                        identity["role"] = await self._claim_role(
                            record, identity["role"], team_id
                        )
                        updated = self.credentials.update_identity(
                            owner, expected_headers=record["headers"], **identity
                        )
                        fresh_record = self.credentials.usable(owner)
                        if not updated or fresh_record is None:
                            result["status"] = "no_credential"
                        else:
                            record = fresh_record
                            quota = await self._query(record, 521971, team_id)
                            state, remaining, qualified = _personal_quota_state(
                                quota, at, record["revision"]
                            )
                            if remaining is None:
                                result["status"] = "failed"
                            elif remaining == 0:
                                result["status"] = "already"
                            elif not qualified:
                                result["status"] = "not_logged_in"
                            else:
                                payload = await request_activity(
                                    record["headers"],
                                    522114,
                                    client=self.client,
                                    role=record["role"],
                                    nickname=record.get("nickname", ""),
                                    avatar=record.get("avatar", ""),
                                )
                                result["status"] = claim_outcome(payload)
                                if result["status"] == "invalid_credential":
                                    try:
                                        invalidated = self.credentials.mark_invalid(
                                            owner, expected_headers=record["headers"]
                                        )
                                        if invalidated:
                                            self.store.mark_credential_invalid(team_id, owner)
                                    except (CredentialError, OSError, TeamError):
                                        raise ActivityError("storage") from None
                                    raise ActivityError("invalid_credential")
                                if result["status"] in {"claimed", "already"}:
                                    # A write response is not proof of the resulting state.
                                    # Re-read once and report unconfirmed instead of success.
                                    confirmed = await self._query(record, 521971, team_id)
                                    state, _, _ = _personal_quota_state(
                                        confirmed, at, record["revision"]
                                    )
                                    if state["checkin"] != "done":
                                        if result["status"] == "claimed":
                                            result["status"] = "unconfirmed"
                                        else:
                                            result["status"] = "already"
                            self._used(record)
                    except CredentialError as error:
                        if error.category == "network":
                            result["status"] = "failed"
                        else:
                            raise ActivityError("storage") from None
                    except ActivityError as error:
                        if error.code == "missing_role":
                            result["status"] = "no_role"
                        elif error.code == "invalid_credential":
                            result["status"] = "invalid_credential"
                        else:
                            result["status"] = "failed"
                result["checkin"] = state["checkin"]
                states[member_id] = {
                    **state,
                    "claim_status": result["status"],
                    "claim_at": result["at"],
                }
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
