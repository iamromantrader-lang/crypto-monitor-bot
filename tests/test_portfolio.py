from datetime import datetime, timezone
from decimal import Decimal

import pytest

from crypto_monitor_bot.services.portfolio import PortfolioService
from crypto_monitor_bot.storage.database import Database
from crypto_monitor_bot.storage.repositories import Repository, InsufficientBalanceError


class FakeMarket:
    def __init__(self, values):
        self.values = values
        self.calls = []

    async def prices(self, ids, currency):
        self.calls.append((tuple(ids), currency))
        from crypto_monitor_bot.services.market import Price
        return tuple(Price(coin_id, currency, self.values[coin_id]) for coin_id in ids if coin_id in self.values)


@pytest.mark.asyncio
async def test_weighted_cost_sales_and_valuation(tmp_path):
    db = Database(tmp_path / "portfolio.sqlite")
    await db.initialize()
    market = FakeMarket({"bitcoin": 30.0})
    service = PortfolioService(Repository(db), market)
    await service.buy(1, "bitcoin", "1", "10", "1")
    await service.buy(1, "bitcoin", "1", "20", "1")
    await service.sell(1, "bitcoin", "0.5", "25", "0.5")
    summary = await service.overview(1)
    position = summary.positions[0]
    assert position.quantity == Decimal("1.5")
    assert position.average_cost_usd == Decimal("16")
    assert position.realized_pnl_usd == Decimal("4")
    assert position.market_value == Decimal("45")
    assert position.unrealized_pnl_usd == Decimal("21")
    assert position.unrealized_return_percent == Decimal("87.5")
    assert position.allocation_percent == Decimal("100")
    assert market.calls == [(('bitcoin',), 'usd')]
    await service.sell(1, "bitcoin", "1.5", "30")
    closed = await service.overview(1)
    assert closed.positions[0].quantity == 0
    assert closed.realized_pnl_usd == Decimal("25")


@pytest.mark.asyncio
async def test_missing_price_and_empty_portfolio(tmp_path):
    db = Database(tmp_path / "portfolio.sqlite")
    await db.initialize()
    service = PortfolioService(Repository(db), FakeMarket({}))
    assert (await service.overview(1)).total_market_value_usd == 0
    await service.buy(1, "ethereum", "1", "50")
    summary = await service.overview(1)
    assert not summary.valuation_complete
    assert summary.total_market_value_usd is None
    assert summary.positions[0].market_value is None


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["0", "-1", "NaN", "Infinity", "abc", True])
async def test_invalid_quantity(tmp_path, bad):
    db = Database(tmp_path / "portfolio.sqlite")
    await db.initialize()
    service = PortfolioService(Repository(db), FakeMarket({}))
    with pytest.raises(ValueError):
        await service.buy(1, "bitcoin", bad, "10")


@pytest.mark.asyncio
async def test_favorite_prices_batch(tmp_path):
    db = Database(tmp_path / "portfolio.sqlite")
    await db.initialize()
    store = Repository(db)
    await store.add_favorite(1, "bitcoin")
    await store.add_favorite(1, "ethereum")
    market = FakeMarket({"bitcoin": 10.0, "ethereum": 20.0})
    prices = await PortfolioService(store, market).favorite_prices(1, "rub")
    assert len(prices) == 2
    assert len(market.calls) == 1
    assert market.calls[0][1] == "rub"
