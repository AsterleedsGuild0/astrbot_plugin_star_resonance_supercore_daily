"""按北京时间触发的提醒调度器。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Awaitable, Callable

from dataclasses import dataclass

from astrbot.api import logger

from . import timeutil


class ReminderScheduler:
    """用独立的下一时刻函数驱动回调，每次执行后重新计算。"""

    def __init__(
        self,
        next_time: Callable[[datetime], datetime | None],
        callback: Callable[[], Awaitable[None]],
        clock: Callable[[], datetime] = timeutil.now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        name: str = "reminder",
    ) -> None:
        self._name = name
        self._next_time = next_time
        self._callback = callback
        self._clock = clock
        self._sleep = sleep
        self._task: asyncio.Task | None = None
        self._waiting: asyncio.Task | None = None
        self._rescheduled = False

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(
                self.run(), name=f"supercore_checkin_{self._name}"
            )

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None or task.done():
            return
        self._rescheduled = False
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def reschedule(self) -> None:
        """只唤醒等待中的时刻计算，不打断正在执行的领取。"""
        if self._waiting is not None:
            self._rescheduled = True
            self._waiting.cancel()

    async def _wait(self, delay: float) -> bool:
        self._rescheduled = False
        self._waiting = asyncio.create_task(self._sleep(delay))
        try:
            await self._waiting
        except asyncio.CancelledError:
            if not self._rescheduled:
                raise
            return True
        finally:
            self._waiting = None
        return False

    async def run(self) -> None:
        while True:
            try:
                target = self._next_time(self._clock())
                if target is None:
                    await self._wait(300)
                    continue
                delay = (target - self._clock()).total_seconds()
                if delay > 0:
                    if await self._wait(delay + 0.5):
                        continue
                await self._callback()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 单次失败不应终止调度
                logger.exception("[超核签到] 调度任务执行失败")
                await self._wait(30)


@dataclass(frozen=True)
class ScheduledTask:
    """A named task with its own times; adding an API job needs no loop changes."""

    name: str
    next_time: Callable[[datetime], datetime | None]
    callback: Callable[[], Awaitable[None]]


class TaskScheduler:
    """Independent lifecycle and failure isolation for scheduled activity jobs."""

    def __init__(self, tasks: list[ScheduledTask], *, sleep=asyncio.sleep) -> None:
        self._runners = {
            task.name: ReminderScheduler(
                task.next_time,
                task.callback,
                sleep=sleep,
                name=task.name,
            )
            for task in tasks
        }

    def start(self) -> None:
        for runner in self._runners.values():
            runner.start()

    async def stop(self) -> None:
        await asyncio.gather(
            *(runner.stop() for runner in self._runners.values())
        )

    def reschedule(self, names: set[str] | None = None) -> None:
        for name, runner in self._runners.items():
            if names is None or name in names:
                runner.reschedule()

    async def restart(self) -> None:
        await self.stop()
        self.start()
