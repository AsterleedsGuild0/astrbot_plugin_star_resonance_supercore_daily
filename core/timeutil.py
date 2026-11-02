"""北京时间相关的纯函数。"""

from __future__ import annotations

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
