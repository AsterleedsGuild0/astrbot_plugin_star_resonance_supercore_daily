import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from core import timeutil
from core.scheduler import ReminderScheduler, ScheduledTask, TaskScheduler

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
            if done.is_set():
                # 达到预期回调数后暂停虚拟时间，等待测试取消调度任务。
                await asyncio.Event().wait()
            clock.value = clock.value + timedelta(seconds=delay)
            await asyncio.sleep(0)

        async def callback():
            fired.append(clock.value.strftime("%H:%M"))
            if len(fired) >= 2:
                done.set()

        scheduler = ReminderScheduler(
            next_time=lambda now: timeutil.next_fire(now, ["10:00", "17:00"]),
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
            next_time=lambda now: None,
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
            next_time=lambda now: timeutil.next_fire(now, ["23:00"]),
            callback=callback,
            clock=FakeClock("2026-11-02 09:00"),
            sleep=slow_sleep,
        )
        scheduler.start()
        await asyncio.wait_for(started.wait(), timeout=5)
        await scheduler.stop()
        assert scheduler._task is None

    asyncio.run(main())


def test_next_time_receives_current_clock_after_each_callback():
    async def main():
        clock = FakeClock("2026-11-02 09:00")
        seen = []
        sleeps = []

        def next_time(now):
            seen.append(now)
            if len(seen) == 3:
                raise asyncio.CancelledError
            return now + timedelta(minutes=len(seen))

        async def fake_sleep(delay):
            sleeps.append(delay)
            clock.value += timedelta(seconds=delay)

        async def callback():
            clock.value += timedelta(seconds=10)

        scheduler = ReminderScheduler(next_time, callback, clock, fake_sleep)
        try:
            await scheduler.run()
        except asyncio.CancelledError:
            pass
        assert sleeps == [60.5, 120.5]
        assert seen[1] - seen[0] == timedelta(seconds=70.5)
        assert seen[2] - seen[1] == timedelta(seconds=130.5)

    asyncio.run(main())


def test_callback_failure_backs_off_and_reschedules():
    async def main():
        clock = FakeClock("2026-11-02 09:00")
        sleeps = []
        fired = []

        async def fake_sleep(delay):
            sleeps.append(delay)
            clock.value += timedelta(seconds=delay)

        async def callback():
            fired.append(clock.value)
            if len(fired) == 1:
                raise RuntimeError("callback failed")
            raise asyncio.CancelledError

        scheduler = ReminderScheduler(lambda now: now, callback, clock, fake_sleep)
        try:
            await scheduler.run()
        except asyncio.CancelledError:
            pass
        assert sleeps == [30]
        assert fired[1] - fired[0] == timedelta(seconds=30)

    asyncio.run(main())


def test_next_time_failure_backs_off_and_reschedules():
    async def main():
        clock = FakeClock("2026-11-02 09:00")
        seen = []
        sleeps = []

        def next_time(now):
            seen.append(now)
            if len(seen) == 1:
                raise RuntimeError("next time failed")
            return now

        async def fake_sleep(delay):
            sleeps.append(delay)
            clock.value += timedelta(seconds=delay)

        async def callback():
            raise asyncio.CancelledError

        scheduler = ReminderScheduler(next_time, callback, clock, fake_sleep)
        try:
            await scheduler.run()
        except asyncio.CancelledError:
            pass
        assert sleeps == [30]
        assert seen[1] - seen[0] == timedelta(seconds=30)

    asyncio.run(main())


def test_task_registry_restarts_independent_named_jobs():
    async def main():
        fired = []

        async def fake_sleep(delay):
            await asyncio.Event().wait()

        async def reminder():
            fired.append("reminder")

        async def claim():
            fired.append("claim")

        tasks = TaskScheduler([
            ScheduledTask("reminder", lambda now: None, reminder),
            ScheduledTask("daily_claim", lambda now: None, claim),
        ], sleep=fake_sleep)
        tasks.start()
        await asyncio.sleep(0)
        first = tasks._runners["daily_claim"]._task
        assert first.get_name() == "supercore_checkin_daily_claim"
        await tasks.restart()
        assert tasks._runners["daily_claim"]._task is not first
        assert fired == []
        await tasks.stop()

    asyncio.run(main())


def test_two_instances_start_idempotently_and_stop_independently():
    async def main():
        started = [asyncio.Event(), asyncio.Event()]
        release = asyncio.Event()
        fired = []

        def make_scheduler(index):
            async def sleep(delay):
                started[index].set()
                await release.wait()

            async def callback():
                fired.append(index)
                raise asyncio.CancelledError

            clock = FakeClock("2026-11-02 09:00")
            return ReminderScheduler(
                lambda now: now + timedelta(minutes=1), callback, clock, sleep
            )

        first, second = make_scheduler(0), make_scheduler(1)
        first.start()
        first_task = first._task
        first.start()
        assert first._task is first_task
        second.start()
        second_task = second._task
        try:
            await asyncio.wait_for(
                asyncio.gather(*(event.wait() for event in started)), timeout=5
            )
            await first.stop()
            await first.stop()
            assert first._task is None
            assert second._task is second_task
            assert not second_task.done()
            release.set()
            try:
                await second_task
            except asyncio.CancelledError:
                pass
            assert fired == [1]
        finally:
            await first.stop()
            await second.stop()

    asyncio.run(main())


def test_reschedule_wakes_only_selected_waiting_runner():
    async def main():
        seen = {"daily": 0, "supercore": 0}

        def next_time(name):
            def get(now):
                seen[name] += 1
                return None
            return get

        async def sleep(delay):
            await asyncio.Event().wait()

        async def callback():
            raise AssertionError("没有时刻不应执行")

        scheduler = TaskScheduler([
            ScheduledTask(name, next_time(name), callback)
            for name in seen
        ], sleep=sleep)
        scheduler.start()
        try:
            for _ in range(10):
                await asyncio.sleep(0)
            scheduler.reschedule({"supercore"})
            for _ in range(10):
                await asyncio.sleep(0)
            assert seen == {"daily": 1, "supercore": 2}
        finally:
            await scheduler.stop()
    asyncio.run(main())


def test_reschedule_does_not_cancel_running_callback():
    async def main():
        started, release, completed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = []

        async def callback():
            calls.append("start")
            started.set()
            await release.wait()
            calls.append("finish")
            completed.set()

        scheduler = TaskScheduler([
            ScheduledTask("daily", lambda now: now if not calls else None, callback),
        ])
        scheduler.start()
        try:
            await asyncio.wait_for(started.wait(), 5)
            task = scheduler._runners["daily"]._task
            scheduler.reschedule({"daily"})
            assert scheduler._runners["daily"]._task is task
            release.set()
            await asyncio.wait_for(completed.wait(), 5)
            assert calls == ["start", "finish"]
        finally:
            await scheduler.stop()
    asyncio.run(main())
