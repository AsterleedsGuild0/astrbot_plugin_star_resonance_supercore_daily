"""北京时间相关的纯函数。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from astrbot.api import logger

from calendar import monthrange
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
DATETIME_FORMAT = "%Y-%m-%d %H:%M"
HOLIDAYS_DIR = Path(__file__).resolve().parent / "holidays"
WORKDAY_DND_START = (8, 0)
WORKDAY_DND_END = (18, 0)

_holiday_cache: dict[tuple[str, int], dict[str, bool] | None] = {}
_missing_year_warned: set[tuple[str, int, str]] = set()



def now() -> datetime:
    return datetime.now(TZ)


def today(now_dt: datetime | None = None) -> str:
    return (now_dt or now()).strftime("%Y-%m-%d")


def month_of(now_dt: datetime | None = None) -> str:
    return (now_dt or now()).strftime("%Y-%m")


def parse_hhmm(value: str) -> tuple[int, int] | None:
    text = (value or "").strip()
    if text.count(":") != 1:
        return None
    hour_text, minute_text = text.split(":")
    if not (hour_text.isdigit() and minute_text.isdigit()):
        return None
    hour, minute = int(hour_text), int(minute_text)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute

def within_claim_day(now_dt: datetime, day: str, reset_time: str) -> bool:
    """兜底不能跨日，也不能在月末解散后继续发送领取请求。"""
    local = now_dt.astimezone(TZ)
    if today(local) != day:
        return False
    reset = parse_hhmm(reset_time)
    return not (
        reset
        and local.day == monthrange(local.year, local.month)[1]
        and (local.hour, local.minute) >= reset
    )


def parse_window_point(value: str, *, allow_24: bool = False) -> tuple[int, int] | None:
    """解析时段端点 HH:MM；结束端点允许 24:00 表示当天结束。"""
    text = (value or "").strip()
    if text == "24:00":
        return (24, 0) if allow_24 else None
    return parse_hhmm(text)


def parse_reminder_windows(value: str | list[str]) -> list[str]:
    """解析并校验个人提醒时段（如 '12:00-13:00,19:00-24:00' 或列表）。

    两端均为北京时间，含开始、不含结束，24:00 表示当天结束；
    不接受跨午夜（开始 >= 结束）或格式错误的时段，非法输入抛 ValueError。
    """
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        parts = [part.strip() for part in text.split(",")]
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        if not value:
            return []
        parts = [item.strip() for item in value if item.strip()]
        if any(not item.strip() for item in value):
            raise ValueError(
                "时段格式应为 HH:MM-HH:MM（如 18:00-24:00），多个时段用英文逗号分隔"
            )
    else:
        raise ValueError(
            "时段格式应为 HH:MM-HH:MM（如 18:00-24:00），多个时段用英文逗号分隔"
        )
    if not parts or any(not part for part in parts):
        raise ValueError(
            "时段格式应为 HH:MM-HH:MM（如 18:00-24:00），多个时段用英文逗号分隔"
        )
    if len(parts) > 12:
        raise ValueError("最多设置 12 个提醒时段")
    parsed_ranges: list[tuple[tuple[int, int], tuple[int, int], str]] = []
    seen: set[str] = set()
    for part in parts:
        if part.count("-") != 1:
            raise ValueError(
                "时段格式应为 HH:MM-HH:MM（如 18:00-24:00），多个时段用英文逗号分隔"
            )
        raw_start, raw_end = part.split("-", 1)
        start = parse_window_point(raw_start, allow_24=False)
        end = parse_window_point(raw_end, allow_24=True)
        if start is None or end is None:
            if parse_window_point(raw_start, allow_24=True) == (24, 0):
                raise ValueError("开始时刻不能是 24:00，请填 00:00-24:00")
            raise ValueError(
                "时段格式应为 HH:MM-HH:MM（如 18:00-24:00），结束时刻可填 24:00"
            )
        start_minutes = start[0] * 60 + start[1]
        end_minutes = end[0] * 60 + end[1]
        if start_minutes >= end_minutes:
            if start_minutes > end_minutes:
                raise ValueError(
                    f"不支持跨午夜时段 {raw_start.strip()}-{raw_end.strip()}，请拆成两段（例如 {start[0]:02d}:{start[1]:02d}-24:00,00:00-{end[0]:02d}:{end[1]:02d}）"
                )
            raise ValueError("时段开始时刻必须早于结束时刻")
        normalized = f"{start[0]:02d}:{start[1]:02d}-{end[0]:02d}:{end[1]:02d}"
        if normalized not in seen:
            seen.add(normalized)
            parsed_ranges.append((start, end, normalized))
    parsed_ranges.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in parsed_ranges]


def _load_holiday_year(
    year: int, *, holidays_dir: Path | None = None
) -> dict[str, bool] | None:
    base_dir = Path(holidays_dir or HOLIDAYS_DIR).resolve()
    cache_key = (str(base_dir), int(year))
    if cache_key in _holiday_cache:
        return _holiday_cache[cache_key]
    path = base_dir / f"{int(year)}.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _holiday_cache[cache_key] = None
        return None
    days = raw.get("days") if isinstance(raw, dict) else None
    if not isinstance(days, list):
        _holiday_cache[cache_key] = None
        return None
    mapping: dict[str, bool] = {}
    for entry in days:
        if not isinstance(entry, dict):
            continue
        date_str = str(entry.get("date") or "").strip()
        off = entry.get("isOffDay")
        if date_str and isinstance(off, bool):
            mapping[date_str] = off
    _holiday_cache[cache_key] = mapping
    return mapping


def is_workday(
    now_dt: datetime, *, holidays_dir: Path | None = None
) -> bool:
    """按 holiday-cn 年度数据判定北京时间当天是否为工作日。

    - isOffDay=True 为休息日；
    - isOffDay=False 为调休上班日（工作日）；
    - 未列出日期周一到周五为工作日，周六、周日为休息日；
    - 某年数据缺失时按周一到周五判定，并以 WARNING 记录（每天最多一条）。
    """
    current = now_dt.astimezone(TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=TZ)
    date_str = current.strftime("%Y-%m-%d")
    year = current.year
    base_dir = Path(holidays_dir or HOLIDAYS_DIR).resolve()
    mapping = _load_holiday_year(year, holidays_dir=base_dir)
    if mapping is None:
        warn_key = (str(base_dir), year, date_str)
        if warn_key not in _missing_year_warned:
            _missing_year_warned.add(warn_key)
            logger.warning(
                "[超核签到] 缺少 %d 年节假日数据，工作时间免打扰按周一至周五判定",
                year,
            )
        return current.weekday() < 5
    if date_str in mapping:
        return not mapping[date_str]
    return current.weekday() < 5


def in_workday_hours(now_dt: datetime) -> bool:
    """工作时间固定为北京时间 08:00–18:00（含 08:00，不含 18:00）。"""
    current = now_dt.astimezone(TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=TZ)
    minutes = current.hour * 60 + current.minute
    start = WORKDAY_DND_START[0] * 60 + WORKDAY_DND_START[1]
    end = WORKDAY_DND_END[0] * 60 + WORKDAY_DND_END[1]
    return start <= minutes < end


def in_reminder_windows(now_dt: datetime, windows: list[str] | None) -> bool:
    """判断时刻是否在个人提醒时段内（未设置时段时全天为 True；含开始、不含结束）。"""
    if not windows:
        return True
    current = now_dt.astimezone(TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=TZ)
    minutes = current.hour * 60 + current.minute
    for window in windows:
        if not isinstance(window, str) or window.count("-") != 1:
            continue
        raw_start, raw_end = window.split("-", 1)
        start = parse_window_point(raw_start, allow_24=False)
        end = parse_window_point(raw_end, allow_24=True)
        if start is None or end is None:
            continue
        start_minutes = start[0] * 60 + start[1]
        end_minutes = end[0] * 60 + end[1]
        if start_minutes <= minutes < end_minutes:
            return True
    return False


def mention_block_reason(
    now_dt: datetime,
    user_prefs: dict[str, Any] | None,
    *,
    holidays_dir: Path | None = None,
) -> str:
    """返回当前时刻因个人时段或工作时间免打扰而不 @ 的原因标签；可 @ 时返回空字符串。

    优先级：不在提醒时段 > 工作时间免打扰。
    """
    if not isinstance(user_prefs, dict):
        return ""
    windows = user_prefs.get("reminder_windows")
    if isinstance(windows, list) and windows:
        if not in_reminder_windows(now_dt, windows):
            return "不在提醒时段"
    if bool(user_prefs.get("workday_dnd", False)):
        if is_workday(now_dt, holidays_dir=holidays_dir) and in_workday_hours(now_dt):
            return "工作时间免打扰"
    return ""


def can_mention_member(
    now_dt: datetime,
    user_prefs: dict[str, Any] | None,
    *,
    holidays_dir: Path | None = None,
) -> bool:
    """判断当前时刻是否可以对某队员发起非凭证失效类 @ 提醒。"""
    return not bool(
        mention_block_reason(now_dt, user_prefs, holidays_dir=holidays_dir)
    )

def parse_datetime(value: str) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, DATETIME_FORMAT).replace(tzinfo=TZ)
    except ValueError:
        return None


def derive_claim_times(
    reminder_times: list[str], before_minutes: int = 10
) -> list[str]:
    """按每个提醒时刻前的可配置分钟数计算自动签到时刻。"""
    if type(before_minutes) is not int or before_minutes < 0:
        return []
    derived: list[str] = []
    for item in reminder_times:
        parsed = parse_hhmm(item)
        if parsed is None:
            continue
        total = (parsed[0] * 60 + parsed[1] - before_minutes) % (24 * 60)
        derived.append(f"{total // 60:02d}:{total % 60:02d}")
    return sorted(set(derived))


def month_bounds(now_dt: datetime | None = None) -> tuple[datetime, datetime]:
    """Return the first minute and last minute of the current Beijing month."""
    current = (now_dt or now()).astimezone(TZ)
    last_day = monthrange(current.year, current.month)[1]
    start = current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = current.replace(day=last_day, hour=23, minute=59, second=0, microsecond=0)
    return start, end


def month_end_fire(now_dt: datetime, hhmm: str) -> datetime | None:
    """Return this month's end-day fire time, or the next month's equivalent."""
    parsed = parse_hhmm(hhmm)
    if parsed is None:
        return None
    _, end = month_bounds(now_dt)
    candidate = end.replace(hour=parsed[0], minute=parsed[1])
    if candidate > now_dt:
        return candidate
    next_month = (end.replace(day=28) + timedelta(days=4)).replace(day=1)
    next_last = monthrange(next_month.year, next_month.month)[1]
    return next_month.replace(day=next_last, hour=parsed[0], minute=parsed[1])

def next_fire(now_dt: datetime, times: list[str]) -> datetime | None:
    """返回严格晚于 now_dt 的下一个提醒时刻。"""
    candidates: list[datetime] = []
    for item in times:
        parsed = parse_hhmm(item)
        if parsed is None:
            continue
        hour, minute = parsed
        for day_offset in (0, 1):
            candidate = (now_dt + timedelta(days=day_offset)).replace(
                hour=hour, minute=minute, second=0, microsecond=0
            )
            if candidate > now_dt:
                candidates.append(candidate)
                break
    return min(candidates) if candidates else None


def is_active(now_dt: datetime, start_text: str, end_text: str) -> bool:
    """Activity bounds use minute precision, including the complete end minute."""
    start = parse_datetime(start_text)
    end = parse_datetime(end_text)
    if start and now_dt < start:
        return False
    if end and now_dt >= end + timedelta(minutes=1):
        return False
    return True
