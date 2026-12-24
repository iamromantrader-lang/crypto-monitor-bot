"""Bounded shared market cache with monotonic TTL and single-flight loading."""

import asyncio
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Hashable


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CacheEntry:
    value: Any
    fetched_at: float
    age_seconds: float
    stale: bool


class MarketCache:
    def __init__(self, *, max_size: int = 1024, stale_max_age: float = 3600,
                 clock: Callable[[], float] = time.monotonic):
        if max_size < 1 or stale_max_age < 0:
            raise ValueError("Invalid cache bounds")
        self.max_size, self.stale_max_age, self.clock = max_size, stale_max_age, clock
        self._data: OrderedDict[Hashable, tuple[Any, float, float]] = OrderedDict()
        self._flights: dict[Hashable, asyncio.Task] = {}
        self._lock = asyncio.Lock()
        self.hits = self.misses = 0

    def peek(self, key: Hashable, *, fresh_only: bool = True) -> CacheEntry | None:
        item = self._data.get(key)
        if item is None:
            self.misses += 1
            return None
        value, fetched_at, ttl = item
        age = max(0.0, self.clock() - fetched_at)
        if age > self.stale_max_age:
            self._data.pop(key, None)
            self.misses += 1
            return None
        stale = age >= ttl
        if stale and fresh_only:
            self.misses += 1
            return None
        self._data.move_to_end(key)
        self.hits += 1
        return CacheEntry(value, fetched_at, age, stale)

    def put(self, key: Hashable, value: Any, ttl: float) -> None:
        if ttl <= 0:
            raise ValueError("TTL must be positive")
        now = self.clock()
        for old_key, (_, fetched, _) in tuple(self._data.items()):
            if now - fetched > self.stale_max_age:
                self._data.pop(old_key, None)
        self._data[key] = (value, now, ttl)
        self._data.move_to_end(key)
        while len(self._data) > self.max_size:
            self._data.popitem(last=False)

    async def get_or_load(self, key: Hashable, ttl: float, loader: Callable[[], Awaitable[Any]]) -> CacheEntry:
        hit = self.peek(key)
        if hit is not None:
            log.debug("market_cache_hit")
            return hit
        log.debug("market_cache_miss")
        async with self._lock:
            hit = self.peek(key)
            if hit is not None:
                return hit
            task = self._flights.get(key)
            if task is None:
                async def run_loader():
                    value = await loader()
                    self.put(key, value, ttl)
                    return value
                task = asyncio.create_task(run_loader())
                self._flights[key] = task
                def cleanup(done: asyncio.Task) -> None:
                    if self._flights.get(key) is done:
                        self._flights.pop(key, None)
                    if not done.cancelled():
                        try:
                            done.exception()
                        except Exception:
                            pass
                task.add_done_callback(cleanup)
        value = await asyncio.shield(task)
        return self.peek(key, fresh_only=False) or CacheEntry(value, self.clock(), 0, False)
