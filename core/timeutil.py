"""北京时间相关的纯函数。"""

from __future__ import annotations

from calendar import monthrange
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
DATETIME_FORMAT = "%Y-%m-%d %H:%M"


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
    start = parse_datetime(start_text)
    end = parse_datetime(end_text)
    if start and now_dt < start:
        return False
    if end and now_dt > end:
        return False
    return True
