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
CREATE TABLE IF NOT EXISTS price_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vk_user_id INTEGER NOT NULL REFERENCES users(vk_user_id) ON DELETE CASCADE,
    coin_id TEXT NOT NULL,
    target_price TEXT NOT NULL,
    currency TEXT NOT NULL CHECK (currency IN ('USD', 'RUB')),
    condition TEXT NOT NULL CHECK (condition IN ('ABOVE_OR_EQUAL', 'BELOW_OR_EQUAL')),
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'TRIGGERED', 'CANCELLED')),
    created_at TEXT NOT NULL,
    triggered_at TEXT,
    trigger_price TEXT,
    delivery_status TEXT NOT NULL DEFAULT 'NONE'
        CHECK (delivery_status IN ('NONE', 'PENDING', 'SENDING', 'SENT', 'FAILED')),
    delivery_attempts INTEGER NOT NULL DEFAULT 0,
    next_delivery_at TEXT,
    lease_until TEXT,
    random_id INTEGER UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_alerts_active ON price_alerts(status, coin_id, currency);
CREATE INDEX IF NOT EXISTS idx_alerts_user ON price_alerts(vk_user_id, status, id);
CREATE INDEX IF NOT EXISTS idx_alerts_delivery ON price_alerts(delivery_status, next_delivery_at, lease_until);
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
