from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from core import timeutil

TZ = ZoneInfo("Asia/Shanghai")


def dt(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)


def test_next_fire_picks_same_day_later_slot():
    assert timeutil.next_fire(dt("2026-11-02 09:00"), ["10:00", "17:00"]) == dt("2026-11-02 10:00")


def test_next_fire_rolls_to_next_day():
    assert timeutil.next_fire(dt("2026-11-02 21:30"), ["10:00", "17:00"]) == dt("2026-11-03 10:00")


def test_next_fire_ignores_invalid_slots():
    assert timeutil.next_fire(dt("2026-11-02 09:00"), ["bad", "25:00", "10:00"]) == dt("2026-11-02 10:00")
    assert timeutil.next_fire(dt("2026-11-02 09:00"), ["bad"]) is None


def test_next_fire_is_strictly_future():
    assert timeutil.next_fire(dt("2026-11-02 10:00"), ["10:00"]) == dt("2026-11-03 10:00")


@pytest.mark.parametrize(
    ("now_text", "expected"),
    [
        ("2026-10-31 23:59", False),
        ("2026-11-01 00:00", True),
        ("2026-11-30 23:59", True),
        ("2026-12-01 00:00", False),
    ],
)
def test_is_active_window(now_text, expected):
    assert timeutil.is_active(dt(now_text), "2026-11-01 00:00", "2026-11-30 23:59") is expected


def test_is_active_with_empty_bounds():
    assert timeutil.is_active(dt("2026-11-02 12:00"), "", "") is True


def test_parse_hhmm_rejects_bad_values():
    assert timeutil.parse_hhmm("9:05") == (9, 5)
    assert timeutil.parse_hhmm("24:00") is None
    assert timeutil.parse_hhmm("10:60") is None
    assert timeutil.parse_hhmm("1000") is None
