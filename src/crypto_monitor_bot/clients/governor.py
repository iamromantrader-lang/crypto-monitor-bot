"""Local application limits for outbound CoinGecko HTTP attempts."""

import asyncio
import logging
import time
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

logger = logging.getLogger(__name__)


class RequestBudgetExceeded(Exception):
    """The configured local request budget was reached."""


class RequestGovernor:
    """Persist actual attempt reservations across restarts in SQLite.

    This is an application policy, not a statement of CoinGecko plan limits.
    Instances sharing the same SQLite path share persistent minute, UTC-day and UTC-calendar-month budgets.
    Parallelism is limited within a single process.
    """

    def __init__(self, path: str | Path, *, requests_per_minute: int = 20,
                 daily_budget: int = 500, monthly_budget: int = 8000, max_parallel: int = 3):
        if min(requests_per_minute, daily_budget, monthly_budget, max_parallel) < 1:
            raise ValueError("Request limits must be positive")
        self.path = str(path)
        self.requests_per_minute = requests_per_minute
        self.daily_budget = daily_budget
        self.monthly_budget = monthly_budget
        self.semaphore = asyncio.Semaphore(max_parallel)
        self._lock = asyncio.Lock()

    async def initialize(self) -> None:
        async with aiosqlite.connect(self.path, timeout=30) as db:
            await db.execute("""CREATE TABLE IF NOT EXISTS coingecko_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, attempted_at REAL NOT NULL
            )""")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_coingecko_attempts_time ON coingecko_attempts(attempted_at)")
            await db.commit()

    async def reserve(self) -> None:
        """Reserve one attempt immediately before network I/O."""
        async with self._lock:
            async with aiosqlite.connect(self.path, timeout=30) as db:
                await db.execute("BEGIN IMMEDIATE")
                try:
                    now = time.time()
                    day_start = now - now % 86400
                    current = datetime.fromtimestamp(now, timezone.utc)
                    month_start = datetime(current.year, current.month, 1, tzinfo=timezone.utc).timestamp()
                    await db.execute("DELETE FROM coingecko_attempts WHERE attempted_at < ?", (month_start,))
                    minute = (await (await db.execute(
                        "SELECT COUNT(*) FROM coingecko_attempts WHERE attempted_at >= ?", (now - 60,)
                    )).fetchone())[0]
                    daily = (await (await db.execute(
                        "SELECT COUNT(*) FROM coingecko_attempts WHERE attempted_at >= ?", (day_start,)
                    )).fetchone())[0]
                    monthly = (await (await db.execute(
                        "SELECT COUNT(*) FROM coingecko_attempts WHERE attempted_at >= ?", (month_start,)
                    )).fetchone())[0]
                    if (minute >= self.requests_per_minute or daily >= self.daily_budget
                            or monthly >= self.monthly_budget):
                        raise RequestBudgetExceeded("Local CoinGecko request budget reached")
                    await db.execute("INSERT INTO coingecko_attempts(attempted_at) VALUES (?)", (now,))
                    await db.commit()
                    logger.info("coingecko_http_attempt", extra={"attempts_today": daily + 1, "attempts_month": monthly + 1})
                except BaseException:
                    await db.rollback()
                    raise

    @asynccontextmanager
    async def slot(self):
        async with self.semaphore:
            await self.reserve()
            yield

    async def attempts_today(self) -> int:
        now = time.time()
        day_start = now - now % 86400
        async with aiosqlite.connect(self.path) as db:
            row = await (await db.execute(
                "SELECT COUNT(*) FROM coingecko_attempts WHERE attempted_at >= ?", (day_start,)
            )).fetchone()
            return row[0]

    async def attempts_month(self) -> int:
        now = datetime.now(timezone.utc)
        month_start = datetime(now.year, now.month, 1, tzinfo=timezone.utc).timestamp()
        async with aiosqlite.connect(self.path) as db:
            row = await (await db.execute(
                "SELECT COUNT(*) FROM coingecko_attempts WHERE attempted_at >= ?", (month_start,)
            )).fetchone()
            return row[0]
