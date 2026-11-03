"""设置、小队与签到状态的持久化。"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

from . import timeutil

STATE_SCHEMA_VERSION = 1

DEFAULT_SETTINGS: dict[str, Any] = {
    "bindings": [],
    "reminder_times": ["10:00", "17:00", "21:00"],
    "activity_start": "2026-11-01 00:00",
    "activity_end": "2026-11-30 23:59",
    "activity_url": "https://act.supercore.qq.com/supercore/act/ab0922188bc984de4a956f78c6bcd7ce4/index.html",
    "act_id": 31015,
    "flow_team_info": 522109,
    "flow_team_points": 522121,
    "flow_quota": 521971,
    "panel_theme": "auto",
    "card_theme": "light",
}

PANEL_THEMES = ("auto", "light", "dark")
CARD_THEMES = ("light", "dark")

MAX_TEAM_MEMBERS = 5
MAX_BINDINGS = 50


class SettingsError(ValueError):
    pass


class TeamError(ValueError):
    pass


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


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
        "groups": {},
        "teams": {},
        "days": {},
    }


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
        pair = (platform_id, group_id)
        if pair not in seen:
            seen.add(pair)
            normalized.append({"platform_id": platform_id, "group_id": group_id})
    if len(normalized) > MAX_BINDINGS:
        raise SettingsError(f"最多绑定 {MAX_BINDINGS} 个群")
    merged["bindings"] = normalized

    times = merged.get("reminder_times")
    if not isinstance(times, list) or not all(isinstance(item, str) for item in times):
        raise SettingsError("提醒时刻必须是时间字符串列表")
    valid_times = [item.strip() for item in times if timeutil.parse_hhmm(item)]
    if len(valid_times) != len(times):
        raise SettingsError("提醒时刻格式应为 HH:MM")
    merged["reminder_times"] = valid_times

    for key in ("activity_start", "activity_end"):
        value = merged.get(key) or ""
        if not isinstance(value, str) or (value and timeutil.parse_datetime(value) is None):
            raise SettingsError(f"{key} 格式应为 YYYY-MM-DD HH:MM，留空表示不限制")
        merged[key] = value

    start = timeutil.parse_datetime(merged.get("activity_start") or "")
    end = timeutil.parse_datetime(merged.get("activity_end") or "")
    if start and end and start >= end:
        raise SettingsError("活动开始时间必须早于结束时间")

    url = merged.get("activity_url") or ""
    if not isinstance(url, str):
        raise SettingsError("活动页地址必须是字符串")
    url = url.strip()
    if url and not url.lower().startswith(("http://", "https://")):
        raise SettingsError("活动页地址必须以 http:// 或 https:// 开头")
    merged["activity_url"] = url

    for key in ("act_id", "flow_team_info", "flow_team_points", "flow_quota"):
        try:
            merged[key] = int(merged.get(key) or 0)
        except (TypeError, ValueError) as exc:
            raise SettingsError(f"{key} 必须是整数") from exc
        if merged[key] <= 0:
            raise SettingsError(f"{key} 必须是正整数")

    if merged.get("panel_theme") not in PANEL_THEMES:
        raise SettingsError("管理页面主题只能是 auto、light 或 dark")
    if merged.get("card_theme") not in CARD_THEMES:
        raise SettingsError("群卡片配色只能是 light 或 dark")
    return merged


class Store:
    def __init__(self, data_dir: str | Path, clock: Callable[[], datetime] = timeutil.now):
        self.data_dir = Path(data_dir)
        self._clock = clock
        self._lock = threading.RLock()
        self.settings_path = self.data_dir / "settings.json"
        self.state_path = self.data_dir / "state.json"

        loaded_settings = _read_json(self.settings_path) or {}
        self.settings = validate_settings(loaded_settings, copy.deepcopy(DEFAULT_SETTINGS))

        self.state = _read_json(self.state_path) or _empty_state(self._month())
        self.state.setdefault("groups", {})
        self.state.setdefault("teams", {})
        self.state.setdefault("days", {})
        with self._locked():
            changed = False
            for team in self.state["teams"].values():
                if "congrats_sent" not in team:
                    team["congrats_sent"] = False
                    changed = True
                calibrate = team.get("calibrate") or {}
                if "date" in calibrate and "at" not in calibrate:
                    # v0.2 只记日期，当天所有标记都计入；换成当天零点保持原口径。
                    team["calibrate"] = {
                        "points": int(calibrate.get("points") or 0),
                        "at": f"{calibrate['date']}T00:00:00+08:00",
                    }
                    changed = True
            if changed:
                self._save_state()

    # ---- 基础 ----

    def _month(self) -> str:
        return timeutil.month_of(self._clock())

    def _save_state(self) -> None:
        _write_json(self.state_path, self.state)

    def _save_settings(self) -> None:
        _write_json(self.settings_path, self.settings)

    def _roll_month(self) -> None:
        month = self._month()
        if (
            self.state.get("month") == month
            and self.state.get("schema_version") == STATE_SCHEMA_VERSION
        ):
            return
        groups = self.state.get("groups", {})
        self.state = _empty_state(month)
        self.state["groups"] = groups
        self._save_state()

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with self._lock:
            self._roll_month()
            yield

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
            self.settings = merged
            self._save_settings()
            return copy.deepcopy(merged)

    def is_bound(self, platform_id: str, group_id: str) -> bool:
        with self._locked():
            return any(
                binding["platform_id"] == platform_id and binding["group_id"] == group_id
                for binding in self.settings["bindings"]
            )

    # ---- 群 ----

    def set_group(self, umo: str, platform_id: str, group_id: str, enabled: bool) -> None:
        with self._locked():
            if enabled:
                self.state["groups"][umo] = {
                    "platform_id": platform_id,
                    "group_id": group_id,
                }
            else:
                self.state["groups"].pop(umo, None)
            self._save_state()

    def is_group_enabled(self, umo: str) -> bool:
        with self._locked():
            return umo in self.state["groups"]

    def enabled_groups(self) -> list[dict[str, Any]]:
        with self._locked():
            return [
                {"umo": umo, **copy.deepcopy(value)}
                for umo, value in self.state["groups"].items()
            ]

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

    def get_team(self, team_id: str) -> dict[str, Any] | None:
        with self._locked():
            team = self.state["teams"].get(team_id)
            return {"team_id": team_id, **copy.deepcopy(team)} if team else None

    def team_of_member(self, umo: str, qq: str) -> dict[str, Any] | None:
        with self._locked():
            for team_id, team in self.state["teams"].items():
                if team.get("umo") == umo and qq in team.get("members", []):
                    return {"team_id": team_id, **copy.deepcopy(team)}
        return None

    def team_with_member(self, qq: str) -> dict[str, Any] | None:
        """跨群查找某个 QQ 所在的小队。"""
        with self._locked():
            for team_id, team in self.state["teams"].items():
                if qq in team.get("members", []):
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
        link: str,
        points: int = 0,
    ) -> dict[str, Any]:
        with self._locked():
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
                "link": link,
                "formed_on": timeutil.today(now_dt),
                "calibrate": {"points": max(0, int(points)), "at": now_dt.isoformat(timespec="seconds")},
                "captain_qq": None,
                "server_team_id": None,
                "opted_out": [],
                "congrats_sent": False,
                "created_at": now_dt.isoformat(timespec="seconds"),
            }
            self.state["teams"][team_id] = team
            self._save_state()
            return {"team_id": team_id, **copy.deepcopy(team)}

    def delete_team(self, team_id: str) -> bool:
        with self._locked():
            removed = self.state["teams"].pop(team_id, None) is not None
            if removed:
                for day in self.state["days"].values():
                    day.pop(team_id, None)
                self._save_state()
            return removed

    def join_team(self, team_id: str, qq: str) -> None:
        with self._locked():
            team = self.state["teams"].get(team_id)
            if team is None:
                raise TeamError("小队不存在")
            if qq in team["members"]:
                return
            existing = self.team_with_member(qq)
            if existing and existing["team_id"] != team_id:
                raise TeamError("这个 QQ 已在其他小队中")
            if len(team["members"]) >= MAX_TEAM_MEMBERS:
                raise TeamError(f"小队已满（最多 {MAX_TEAM_MEMBERS} 人）")
            if qq in team.get("opted_out", []):
                team["opted_out"].remove(qq)
            team["members"].append(qq)
            self._save_state()

    def leave_team(self, team_id: str, qq: str) -> None:
        with self._locked():
            team = self.state["teams"].get(team_id)
            if team is None:
                raise TeamError("小队不存在")
            if qq not in team["members"]:
                raise TeamError("你不在这个小队中")
            if len(team["members"]) <= 1:
                raise TeamError("最后一名队员请使用“解散”删除小队")
            team["members"].remove(qq)
            team["opted_out"] = sorted(set(team.get("opted_out", [])) | {qq})
            today_bucket = self.state["days"].get(timeutil.today(self._clock()), {})
            if team_id in today_bucket:
                today_bucket[team_id].get("done", {}).pop(qq, None)
            self._save_state()

    def update_team(self, team_id: str, **changes: Any) -> dict[str, Any]:
        with self._locked():
            team = self.state["teams"].get(team_id)
            if team is None:
                raise TeamError("小队不存在")
            for key, value in changes.items():
                if key in {"members", "umo", "created_at"}:
                    raise TeamError(f"不允许修改 {key}")
                team[key] = value
            self._save_state()
            return {"team_id": team_id, **copy.deepcopy(team)}

    def calibrate(self, team_id: str, points: int) -> dict[str, Any]:
        """把小队积分同步为活动页上的数字；此后记录到的签到在此基础上累加。"""
        with self._locked():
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

    def mark_done(self, team_id: str, qq: str, source: str = "manual") -> None:
        with self._locked():
            team = self.state["teams"].get(team_id)
            if team is None:
                raise TeamError("小队不存在")
            bucket = self._day_bucket(team_id)
            bucket["done"][qq] = {
                "source": source,
                "at": self._clock().isoformat(timespec="seconds"),
            }
            self._save_state()

    def unmark_done(self, team_id: str, qq: str) -> bool:
        with self._locked():
            bucket = self._day_bucket(team_id)
            entry = bucket["done"].get(qq)
            if not entry or entry.get("source") != "manual":
                return False
            bucket["done"].pop(qq, None)
            self._save_state()
            return True

    def mark_all_done_sent(self, team_id: str) -> None:
        with self._locked():
            bucket = self._day_bucket(team_id)
            bucket["all_done_sent"] = True
            self._save_state()

    def member_checkin_days(self, team_id: str) -> dict[str, int]:
        """本月每个 QQ 在该小队的签到天数，含已退出的队员；不受积分校准影响。"""
        with self._locked():
            month = self.state["month"]
            days: dict[str, int] = {}
            for day, teams in self.state["days"].items():
                if not day.startswith(f"{month}-"):
                    continue
                for qq in teams.get(team_id, {}).get("done", {}):
                    days[qq] = days.get(qq, 0) + 1
            return days

    def monthly_checkins(self, team_id: str) -> int:
        """本月累计签到人次。"""
        return sum(self.member_checkin_days(team_id).values())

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
