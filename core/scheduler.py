"""按北京时间触发的提醒调度器。"""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

from astrbot.api import logger

from . import timeutil


class ReminderScheduler:
    """在提醒时刻调用回调；每次循环按当前设置重新计算下一个时刻。"""

    def __init__(
        self,
        times_getter: Callable[[], list[str]],
        callback: Callable[[], Awaitable[None]],
        clock: Callable = timeutil.now,
        sleep: Callable = asyncio.sleep,
    ) -> None:
        self._times_getter = times_getter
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
                target = timeutil.next_fire(self._clock(), self._times_getter())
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
                logger.exception("[超核签到] 提醒任务执行失败")
                await self._sleep(30)
