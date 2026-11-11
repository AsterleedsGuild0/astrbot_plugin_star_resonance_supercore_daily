"""只读查询缓存的过期、并发合并与取消隔离。"""

import asyncio

import pytest

from core.onebot import OneBotQueryCache


def test_ttl_failure_cooldown_and_empty_list(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("core.onebot.time.monotonic", lambda: clock[0])
    cache = OneBotQueryCache(ttl=60)
    calls = []

    async def load(value):
        calls.append(value)
        return value

    async def scenario():
        assert await cache.get(("members",), lambda: load([])) == []
        clock[0] += 59
        assert await cache.get(("members",), lambda: load([1])) == []
        clock[0] += 1
        assert await cache.get(("members",), lambda: load([1])) == [1]
        assert await cache.get(("failed",), lambda: load(None)) is None
        clock[0] += 4
        assert await cache.get(("failed",), lambda: load([2])) is None
        clock[0] += 1
        assert await cache.get(("failed",), lambda: load([2])) == [2]
        assert calls == [[], [1], None, [2]]
        await cache.close()

    asyncio.run(scenario())


def test_concurrent_queries_share_one_call_and_copy_results():
    cache = OneBotQueryCache(ttl=60)
    calls = []

    async def load():
        calls.append(1)
        await asyncio.sleep(0)
        return [{"user_id": 1}]

    async def scenario():
        results = await asyncio.gather(*(cache.get(("members",), load) for _ in range(20)))
        assert len(calls) == 1
        results[0][0]["user_id"] = 9
        assert results[1] == [{"user_id": 1}]
        assert await cache.get(("members",), load) == [{"user_id": 1}]
        await asyncio.gather(*(cache.get(("members",), load, refresh=True) for _ in range(20)))
        assert len(calls) == 2
        await cache.close()

    asyncio.run(scenario())


def test_cancelled_waiter_does_not_cancel_shared_query():
    cache = OneBotQueryCache(ttl=60)

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def load():
            calls.append(1)
            started.set()
            await release.wait()
            return [1]

        first = asyncio.create_task(cache.get(("members",), load))
        await started.wait()
        second = asyncio.create_task(cache.get(("members",), load))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        assert await second == [1]
        assert len(calls) == 1
        await cache.close()

    asyncio.run(scenario())


def test_clear_does_not_allow_inflight_result_to_repopulate_cache():
    cache = OneBotQueryCache(ttl=60)

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()

        async def old():
            started.set()
            await release.wait()
            return ["old"]

        async def new():
            return ["new"]

        first = asyncio.create_task(cache.get(("members",), old))
        await started.wait()
        cache.clear()
        assert await cache.get(("members",), new) == ["new"]
        release.set()
        assert await first == ["old"]
        assert await cache.get(("members",), old) == ["new"]
        await cache.close()

    asyncio.run(scenario())


def test_batch_caches_unknown_and_exceptions_are_retryable():
    cache = OneBotQueryCache()
    calls = []

    async def load():
        calls.append(1)
        return None

    async def fail():
        raise RuntimeError("fake failure")

    async def scenario():
        assert await cache.get(("members",), load) is None
        assert await cache.get(("members",), load) is None
        assert len(calls) == 1
        with pytest.raises(RuntimeError):
            await cache.get(("error",), fail)
        assert await cache.get(("error",), load) is None
        assert len(calls) == 2
        await cache.close()

    asyncio.run(scenario())


def test_close_cancels_pending_queries():
    cache = OneBotQueryCache(ttl=60)

    async def scenario():
        started = asyncio.Event()

        async def load():
            started.set()
            await asyncio.Event().wait()

        waiter = asyncio.create_task(cache.get(("members",), load))
        await started.wait()
        await cache.close()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert not cache._pending
        assert not cache._values

    asyncio.run(scenario())
