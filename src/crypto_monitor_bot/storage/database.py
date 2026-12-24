"""SQLite connection management and idempotent schema creation."""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import aiosqlite


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    vk_user_id INTEGER PRIMARY KEY CHECK (vk_user_id > 0)
);
CREATE TABLE IF NOT EXISTS user_settings (
    vk_user_id INTEGER PRIMARY KEY REFERENCES users(vk_user_id) ON DELETE CASCADE,
    display_currency TEXT NOT NULL DEFAULT 'USD'
        CHECK (display_currency IN ('USD', 'RUB'))
);
CREATE TABLE IF NOT EXISTS portfolio_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vk_user_id INTEGER NOT NULL REFERENCES users(vk_user_id) ON DELETE CASCADE,
    coin_id TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    quantity TEXT NOT NULL,
    price_usd TEXT NOT NULL,
    fee_usd TEXT NOT NULL,
    occurred_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_transactions_user_coin_time
    ON portfolio_transactions(vk_user_id, coin_id, occurred_at, id);
CREATE TABLE IF NOT EXISTS favorites (
    vk_user_id INTEGER NOT NULL REFERENCES users(vk_user_id) ON DELETE CASCADE,
    coin_id TEXT NOT NULL,
    PRIMARY KEY (vk_user_id, coin_id)
);
"""


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[aiosqlite.Connection]:
        db = await aiosqlite.connect(self.path, timeout=30)
        try:
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("PRAGMA busy_timeout = 30000")
            db.row_factory = aiosqlite.Row
            yield db
        finally:
            await db.close()

    async def initialize(self) -> None:
        async with self.connect() as db:
            await db.executescript(SCHEMA)
            await db.commit()
