"""SQLite persistence and user isolation with temporary databases."""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from crypto_monitor_bot.storage.database import Database
from crypto_monitor_bot.storage.repositories import Repository


@pytest.mark.asyncio
async def test_schema_idempotent_and_persistent(tmp_path):
    path = tmp_path / "app.sqlite3"
    database = Database(path)
    await database.initialize()
    await database.initialize()
    repository = Repository(database)
    await repository.set_currency(101, "RUB")
    await repository.add_favorite(101, "bitcoin")
    await repository.add_transaction(101, "bitcoin", "buy", Decimal("0.123456789123456789"), Decimal("12345.67890123456789"), Decimal("0.00000000001"))

    reopened_db = Database(path)
    await reopened_db.initialize()
    reopened = Repository(reopened_db)
    assert await reopened.get_currency(101) == "RUB"
    assert await reopened.favorites(101) == ("bitcoin",)
    history = await reopened.transactions(101)
    assert len(history) == 1
    assert history[0].quantity == Decimal("0.123456789123456789")
    assert history[0].price == Decimal("12345.67890123456789")
    assert history[0].fee == Decimal("0.00000000001")


@pytest.mark.asyncio
async def test_defaults_favorites_and_user_isolation(tmp_path):
    db = Database(tmp_path / "users.sqlite3")
    await db.initialize()
    repository = Repository(db)
    assert await repository.get_currency(1) == "USD"
    assert await repository.favorites(1) == ()
    await repository.add_favorite(1, "bitcoin")
    await repository.add_favorite(1, "bitcoin")
    assert await repository.favorites(1) == ("bitcoin",)
    assert await repository.favorites(2) == ()
    await repository.set_currency(2, "RUB")
    assert await repository.get_currency(1) == "USD"
    assert await repository.get_currency(2) == "RUB"
    await repository.remove_favorite(1, "bitcoin")
    assert await repository.favorites(1) == ()
    with pytest.raises(ValueError):
        await repository.set_currency(1, "EUR")


@pytest.mark.asyncio
async def test_transaction_isolation_and_chronology(tmp_path):
    db = Database(tmp_path / "trades.sqlite3")
    await db.initialize()
    repository = Repository(db)
    later = datetime(2026, 2, 1, tzinfo=timezone.utc)
    earlier = datetime(2026, 1, 1, tzinfo=timezone.utc)
    await repository.add_transaction(1, "bitcoin", "buy", Decimal("2"), Decimal("100"), Decimal("1"), occurred_at=later)
    await repository.add_transaction(2, "bitcoin", "buy", Decimal("3"), Decimal("100"), Decimal("0"))
    assert len(await repository.transactions(1)) == 1
    assert len(await repository.transactions(2)) == 1
    with pytest.raises(ValueError):
        await repository.add_transaction(1, "bitcoin", "sell", Decimal("1"), Decimal("110"), Decimal("0"), occurred_at=earlier)
    assert len(await repository.transactions(1)) == 1


@pytest.mark.asyncio
async def test_concurrent_sales_cannot_oversell(tmp_path):
    db = Database(tmp_path / "concurrent.sqlite3")
    await db.initialize()
    repository = Repository(db)
    await repository.add_transaction(7, "ethereum", "buy", Decimal("1"), Decimal("100"), Decimal("0"))

    async def sell():
        return await repository.add_transaction(7, "ethereum", "sell", Decimal("0.75"), Decimal("120"), Decimal("0"))

    results = await asyncio.gather(sell(), sell(), return_exceptions=True)
    assert sum(not isinstance(result, Exception) for result in results) == 1
    assert sum(isinstance(result, Exception) for result in results) == 1
    assert len(await repository.transactions(7, "ethereum")) == 2
