"""User-scoped, transactional SQLite repositories."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from .database import Database


class InsufficientBalanceError(ValueError):
    pass


class ChronologyError(ValueError):
    pass


@dataclass(frozen=True)
class Transaction:
    id: int
    user_id: int
    coin_id: str
    side: Literal['buy', 'sell']
    quantity: Decimal
    price: Decimal
    fee: Decimal
    occurred_at: datetime


def _user_id(user_id: int) -> int:
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError('VK user ID must be a positive integer')
    return user_id


def _coin_id(coin_id: str) -> str:
    if not isinstance(coin_id, str) or not coin_id.strip() or coin_id != coin_id.strip():
        raise ValueError('CoinGecko ID must be a nonempty string')
    return coin_id


def _decimal(value: Decimal, *, positive: bool) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or (value <= 0 if positive else value < 0):
        raise ValueError('Invalid decimal amount')
    return value


def _time(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('Time must have a timezone')
    return value.astimezone(timezone.utc)


def _transaction(row) -> Transaction:
    return Transaction(row['id'], row['vk_user_id'], row['coin_id'], row['side'],
                       Decimal(row['quantity']), Decimal(row['price_usd']), Decimal(row['fee_usd']),
                       datetime.fromisoformat(row['occurred_at']))


class Repository:
    def __init__(self, database: Database):
        self.db = database

    async def _ensure_user(self, db, user_id: int) -> None:
        await db.execute('INSERT OR IGNORE INTO users(vk_user_id) VALUES (?)', (user_id,))

    async def add_transaction(self, user_id: int, coin_id: str, side: Literal['buy', 'sell'],
                              quantity: Decimal, price: Decimal, fee: Decimal,
                              occurred_at: datetime | None = None) -> Transaction:
        user_id, coin_id = _user_id(user_id), _coin_id(coin_id)
        if side not in ('buy', 'sell'):
            raise ValueError('Invalid transaction side')
        _decimal(quantity, positive=True)
        _decimal(price, positive=True)
        _decimal(fee, positive=False)
        stamp = _time(occurred_at)
        async with self.db.connect() as db:
            await db.execute('BEGIN IMMEDIATE')
            try:
                await self._ensure_user(db, user_id)
                cursor = await db.execute('''
                    SELECT * FROM portfolio_transactions
                    WHERE vk_user_id = ? AND coin_id = ? ORDER BY occurred_at, id
                ''', (user_id, coin_id))
                rows = await cursor.fetchall()
                if rows and stamp < datetime.fromisoformat(rows[-1]['occurred_at']):
                    raise ChronologyError('Transaction precedes existing history')
                balance = sum((Decimal(row['quantity']) * (1 if row['side'] == 'buy' else -1)
                               for row in rows), Decimal(0))
                if side == 'sell' and quantity > balance:
                    raise InsufficientBalanceError('Sale exceeds available balance')
                cursor = await db.execute('''
                    INSERT INTO portfolio_transactions
                    (vk_user_id, coin_id, side, quantity, price_usd, fee_usd, occurred_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                ''', (user_id, coin_id, side, str(quantity), str(price), str(fee), stamp.isoformat()))
                await db.commit()
                return Transaction(cursor.lastrowid, user_id, coin_id, side, quantity, price, fee, stamp)
            except BaseException:
                await db.rollback()
                raise

    async def transactions(self, user_id: int, coin_id: str | None = None) -> tuple[Transaction, ...]:
        user_id = _user_id(user_id)
        query = 'SELECT * FROM portfolio_transactions WHERE vk_user_id = ?'
        params: tuple = (user_id,)
        if coin_id is not None:
            query += ' AND coin_id = ?'
            params += (_coin_id(coin_id),)
        query += ' ORDER BY occurred_at, id'
        async with self.db.connect() as db:
            cursor = await db.execute(query, params)
            return tuple(_transaction(row) for row in await cursor.fetchall())

    async def add_favorite(self, user_id: int, coin_id: str) -> bool:
        user_id, coin_id = _user_id(user_id), _coin_id(coin_id)
        async with self.db.connect() as db:
            await db.execute('BEGIN IMMEDIATE')
            try:
                await self._ensure_user(db, user_id)
                cursor = await db.execute('INSERT OR IGNORE INTO favorites(vk_user_id, coin_id) VALUES (?, ?)',
                                          (user_id, coin_id))
                await db.commit()
                return cursor.rowcount == 1
            except BaseException:
                await db.rollback()
                raise

    async def remove_favorite(self, user_id: int, coin_id: str) -> bool:
        user_id, coin_id = _user_id(user_id), _coin_id(coin_id)
        async with self.db.connect() as db:
            cursor = await db.execute('DELETE FROM favorites WHERE vk_user_id = ? AND coin_id = ?',
                                      (user_id, coin_id))
            await db.commit()
            return cursor.rowcount == 1

    async def favorites(self, user_id: int) -> tuple[str, ...]:
        async with self.db.connect() as db:
            cursor = await db.execute('SELECT coin_id FROM favorites WHERE vk_user_id = ? ORDER BY coin_id',
                                      (_user_id(user_id),))
            return tuple(row['coin_id'] for row in await cursor.fetchall())

    async def get_currency(self, user_id: int) -> str:
        async with self.db.connect() as db:
            cursor = await db.execute('SELECT display_currency FROM user_settings WHERE vk_user_id = ?',
                                      (_user_id(user_id),))
            row = await cursor.fetchone()
            return row['display_currency'] if row else 'USD'

    async def set_currency(self, user_id: int, currency: str) -> str:
        user_id = _user_id(user_id)
        currency = currency.upper()
        if currency not in ('USD', 'RUB'):
            raise ValueError('Currency must be USD or RUB')
        async with self.db.connect() as db:
            await db.execute('BEGIN IMMEDIATE')
            try:
                await self._ensure_user(db, user_id)
                await db.execute('''INSERT INTO user_settings(vk_user_id, display_currency) VALUES (?, ?)
                    ON CONFLICT(vk_user_id) DO UPDATE SET display_currency = excluded.display_currency''',
                    (user_id, currency))
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return currency
