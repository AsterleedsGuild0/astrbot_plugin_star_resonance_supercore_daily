"""按北京时间触发的提醒调度器。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Awaitable, Callable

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
    ) -> None:
        self._next_time = next_time
        self._callback = callback
        self._clock = clock
        self._sleep = sleep
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run(), name="supercore_checkin_scheduler")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def run(self) -> None:
        while True:
            try:
                target = self._next_time(self._clock())
                if target is None:
                    await self._sleep(300)
                    continue
                delay = (target - self._clock()).total_seconds()
                if delay > 0:
                    await self._sleep(delay + 0.5)
                await self._callback()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 单次失败不应终止调度
                logger.exception("[超核签到] 调度任务执行失败")
                await self._sleep(30)
