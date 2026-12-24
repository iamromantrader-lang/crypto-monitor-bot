"""User-scoped, transactional SQLite repositories."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, localcontext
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
    if (not isinstance(value, Decimal) or not value.is_finite()
            or len(value.as_tuple().digits) > 38
            or (value != 0 and not -24 <= value.adjusted() <= 24)
            or (value <= 0 if positive else value < 0)):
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
                with localcontext(prec=128):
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


class AlertLimitError(ValueError):
    pass


@dataclass(frozen=True)
class PriceAlert:
    id: int
    user_id: int
    coin_id: str
    target_price: Decimal
    currency: str
    condition: str
    status: str
    created_at: datetime
    triggered_at: datetime | None
    trigger_price: Decimal | None
    delivery_status: str
    delivery_attempts: int
    random_id: int | None
    next_delivery_at: datetime | None


def _alert(row) -> PriceAlert:
    return PriceAlert(
        row['id'], row['vk_user_id'], row['coin_id'], Decimal(row['target_price']),
        row['currency'], row['condition'], row['status'],
        datetime.fromisoformat(row['created_at']),
        datetime.fromisoformat(row['triggered_at']) if row['triggered_at'] else None,
        Decimal(row['trigger_price']) if row['trigger_price'] is not None else None,
        row['delivery_status'], row['delivery_attempts'], row['random_id'],
        datetime.fromisoformat(row['next_delivery_at']) if row['next_delivery_at'] else None,
    )


def _validate_alert(currency: str, condition: str) -> tuple[str, str]:
    if not isinstance(currency, str) or currency.upper() not in ('USD', 'RUB'):
        raise ValueError('Currency must be USD or RUB')
    if condition not in ('ABOVE_OR_EQUAL', 'BELOW_OR_EQUAL'):
        raise ValueError('Invalid alert condition')
    return currency.upper(), condition


async def _create_alert(self: Repository, user_id: int, coin_id: str, target_price: Decimal,
                        currency: str, condition: str, created_at: datetime | None = None) -> PriceAlert:
    import re
    user_id, coin_id = _user_id(user_id), _coin_id(coin_id)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", coin_id):
        raise ValueError("Invalid CoinGecko ID")
    _decimal(target_price, positive=True)
    currency, condition = _validate_alert(currency, condition)
    stamp = _time(created_at)
    async with self.db.connect() as db:
        await db.execute('BEGIN IMMEDIATE')
        try:
            await self._ensure_user(db, user_id)
            count = await (await db.execute(
                "SELECT COUNT(*) FROM price_alerts WHERE vk_user_id=? AND status='ACTIVE'", (user_id,)
            )).fetchone()
            if count[0] >= 20:
                raise AlertLimitError('Maximum 20 active alerts per user')
            cursor = await db.execute('''INSERT INTO price_alerts
                (vk_user_id,coin_id,target_price,currency,condition,created_at)
                VALUES (?,?,?,?,?,?)''',
                (user_id, coin_id, str(target_price), currency, condition, stamp.isoformat()))
            row = await (await db.execute('SELECT * FROM price_alerts WHERE id=?', (cursor.lastrowid,))).fetchone()
            await db.commit()
            return _alert(row)
        except BaseException:
            await db.rollback()
            raise


async def _active_alerts(self: Repository, user_id: int | None = None) -> tuple[PriceAlert, ...]:
    query = "SELECT * FROM price_alerts WHERE status='ACTIVE'"
    params = ()
    if user_id is not None:
        query += ' AND vk_user_id=?'
        params = (_user_id(user_id),)
    query += ' ORDER BY id'
    async with self.db.connect() as db:
        return tuple(_alert(row) for row in await (await db.execute(query, params)).fetchall())


async def _alert_history(self: Repository, user_id: int) -> tuple[PriceAlert, ...]:
    async with self.db.connect() as db:
        rows = await (await db.execute(
            "SELECT * FROM price_alerts WHERE vk_user_id=? AND status='TRIGGERED' ORDER BY id DESC",
            (_user_id(user_id),),
        )).fetchall()
        return tuple(_alert(row) for row in rows)


async def _cancel_alert(self: Repository, user_id: int, alert_id: int) -> bool:
    async with self.db.connect() as db:
        cursor = await db.execute(
            "UPDATE price_alerts SET status='CANCELLED' WHERE id=? AND vk_user_id=? AND status='ACTIVE'",
            (alert_id, _user_id(user_id)),
        )
        await db.commit()
        return cursor.rowcount == 1


async def _trigger_alert(self: Repository, alert_id: int, trigger_price: Decimal,
                         triggered_at: datetime | None = None) -> PriceAlert | None:
    _decimal(trigger_price, positive=True)
    stamp = _time(triggered_at).isoformat()
    async with self.db.connect() as db:
        await db.execute('BEGIN IMMEDIATE')
        try:
            cursor = await db.execute('''UPDATE price_alerts SET status='TRIGGERED',
                triggered_at=?,trigger_price=?,delivery_status='PENDING',next_delivery_at=?,random_id=id
                WHERE id=? AND status='ACTIVE' ''',
                (stamp, str(trigger_price), stamp, alert_id))
            row = await (await db.execute('SELECT * FROM price_alerts WHERE id=?', (alert_id,))).fetchone()
            await db.commit()
            return _alert(row) if cursor.rowcount == 1 else None
        except BaseException:
            await db.rollback()
            raise


async def _pending_deliveries(self: Repository, now: datetime | None = None) -> tuple[PriceAlert, ...]:
    stamp = _time(now).isoformat()
    async with self.db.connect() as db:
        await db.execute("""UPDATE price_alerts SET delivery_status='FAILED',lease_until=NULL
            WHERE delivery_status='SENDING' AND lease_until<=? AND delivery_attempts>=3""", (stamp,))
        await db.commit()
        rows = await (await db.execute('''SELECT * FROM price_alerts WHERE
            ((delivery_status='PENDING' AND (next_delivery_at IS NULL OR next_delivery_at<=?))
            OR (delivery_status='SENDING' AND lease_until<=?)) AND delivery_attempts<3 ORDER BY id''', (stamp, stamp))).fetchall()
        return tuple(_alert(row) for row in rows)


async def _claim_delivery(self: Repository, alert_id: int, now: datetime | None = None,
                          lease_seconds: int = 60) -> PriceAlert | None:
    from datetime import timedelta
    if lease_seconds <= 0:
        raise ValueError('lease_seconds must be positive')
    stamp = _time(now)
    async with self.db.connect() as db:
        await db.execute('BEGIN IMMEDIATE')
        try:
            await db.execute('''UPDATE price_alerts SET delivery_status='FAILED',lease_until=NULL
                WHERE id=? AND delivery_status='SENDING' AND lease_until<=? AND delivery_attempts>=3''',
                (alert_id, stamp.isoformat()))
            cursor = await db.execute('''UPDATE price_alerts SET delivery_status='SENDING',
                delivery_attempts=delivery_attempts+1,lease_until=? WHERE id=? AND
                ((delivery_status='PENDING' AND (next_delivery_at IS NULL OR next_delivery_at<=?))
                OR (delivery_status='SENDING' AND lease_until<=?)) AND delivery_attempts<3''',
                ((stamp + timedelta(seconds=lease_seconds)).isoformat(), alert_id,
                 stamp.isoformat(), stamp.isoformat()))
            row = await (await db.execute('SELECT * FROM price_alerts WHERE id=?', (alert_id,))).fetchone()
            await db.commit()
            return _alert(row) if cursor.rowcount == 1 else None
        except BaseException:
            await db.rollback()
            raise


async def _mark_delivered(self: Repository, alert_id: int) -> bool:
    async with self.db.connect() as db:
        cursor = await db.execute('''UPDATE price_alerts SET delivery_status='SENT',lease_until=NULL,
            next_delivery_at=NULL WHERE id=? AND delivery_status='SENDING' ''', (alert_id,))
        await db.commit()
        return cursor.rowcount == 1


async def _mark_delivery_failure(self: Repository, alert_id: int, permanent: bool = False,
                                 retry_at: datetime | None = None) -> bool:
    if not permanent and retry_at is None:
        raise ValueError('retry_at required for temporary failure')
    status = 'FAILED' if permanent else 'PENDING'
    stamp = _time(retry_at).isoformat() if retry_at else None
    async with self.db.connect() as db:
        cursor = await db.execute('''UPDATE price_alerts SET delivery_status=?,next_delivery_at=?,
            lease_until=NULL WHERE id=? AND delivery_status='SENDING' ''', (status, stamp, alert_id))
        await db.commit()
        return cursor.rowcount == 1


Repository.create_alert = _create_alert
Repository.active_alerts = _active_alerts
Repository.alert_history = _alert_history
Repository.cancel_alert = _cancel_alert
Repository.trigger_alert = _trigger_alert
Repository.pending_deliveries = _pending_deliveries
Repository.claim_delivery = _claim_delivery
Repository.mark_delivered = _mark_delivered
Repository.mark_delivery_failure = _mark_delivery_failure
