import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from core.scheduler import ReminderScheduler

TZ = ZoneInfo("Asia/Shanghai")


class FakeClock:
    def __init__(self, text: str) -> None:
        self.value = datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)

    def __call__(self) -> datetime:
        return self.value


def test_scheduler_fires_at_each_slot():
    async def main():
        clock = FakeClock("2026-11-02 09:59")
        fired: list[str] = []
        done = asyncio.Event()

        async def fake_sleep(delay):
            clock.value = clock.value + timedelta(seconds=delay)
            await asyncio.sleep(0)

        async def callback():
            fired.append(clock.value.strftime("%H:%M"))
            if len(fired) >= 2:
                done.set()

        scheduler = ReminderScheduler(
            times_getter=lambda: ["10:00", "17:00"],
            callback=callback,
            clock=clock,
            sleep=fake_sleep,
        )
        scheduler.start()
        await asyncio.wait_for(done.wait(), timeout=5)
        await scheduler.stop()
        return fired

    assert asyncio.run(main()) == ["10:00", "17:00"]


def test_scheduler_without_valid_times_does_not_fire():
    async def main():
        clock = FakeClock("2026-11-02 09:59")
        fired = []
        sleeps = []

        async def fake_sleep(delay):
            sleeps.append(delay)
            if len(sleeps) >= 2:
                raise asyncio.CancelledError

        async def callback():
            fired.append(True)

        scheduler = ReminderScheduler(
            times_getter=lambda: ["bad"],
            callback=callback,
            clock=clock,
            sleep=fake_sleep,
        )
        with_context = asyncio.create_task(scheduler.run())
        try:
            await with_context
        except asyncio.CancelledError:
            pass
        return fired, sleeps

    fired, sleeps = asyncio.run(main())
    assert fired == []
    assert sleeps == [300, 300]


def test_stop_cancels_running_task():
    async def main():
        started = asyncio.Event()

        async def slow_sleep(delay):
            started.set()
            await asyncio.sleep(3600)

        async def callback():
            raise AssertionError("不应触发")

        scheduler = ReminderScheduler(
            times_getter=lambda: ["23:00"],
            callback=callback,
            clock=FakeClock("2026-11-02 09:00"),
            sleep=slow_sleep,
        )
        scheduler.start()
        await asyncio.wait_for(started.wait(), timeout=5)
        await scheduler.stop()
        assert scheduler._task is None

    asyncio.run(main())
