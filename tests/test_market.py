"""Market service checks with a fake CoinGecko client and no network calls."""

from datetime import datetime, timezone

import pytest

from crypto_monitor_bot.clients.coingecko import CoinGeckoHTTPError
from crypto_monitor_bot.services.market import MarketService, UnknownCoinError, MarketDataError


class FakeCoinGecko:
    def __init__(self):
        self.calls = []
        self.prices = {"bitcoin": {"usd": 100.0, "rub": 9000.0}, "ethereum": {"usd": 20.0, "rub": 1800.0}}
        self.market_rows = [{
            "id": "bitcoin", "name": "Bitcoin", "symbol": "btc", "market_cap_rank": 1,
            "current_price": 100.0, "market_cap": 1000.0, "total_volume": 50.0,
            "price_change_percentage_24h": 2.5, "high_24h": 110.0, "low_24h": 90.0,
            "last_updated": "2026-01-01T00:00:00.000Z",
        }]
        self.global_data = {
            "total_market_cap": {"usd": 10000.0, "rub": 900000.0},
            "total_volume": {"usd": 500.0, "rub": 45000.0},
            "market_cap_percentage": {"btc": 55.0, "eth": 15.0},
            "active_cryptocurrencies": 20000,
            "market_cap_change_percentage_24h_usd": 1.5,
        }
        now = 90 * 86400000
        self.chart = {
            "prices": [[0, 50.0], [60 * 86400000, 80.0], [83 * 86400000, 90.0], [89 * 86400000, 95.0], [now, 100.0]],
            "market_caps": [], "total_volumes": [],
        }
        self.error = None

    def _raise(self):
        if self.error:
            raise self.error

    async def simple_price(self, ids, vs_currencies):
        self.calls.append(("simple_price", tuple(ids), tuple(vs_currencies)))
        self._raise()
        return {key: self.prices[key] for key in ids if key in self.prices}

    async def markets(self, *, currency="usd", per_page=10, page=1, ids=None):
        self.calls.append(("markets", currency, per_page, page))
        self._raise()
        return self.market_rows

    async def global_market(self):
        self.calls.append(("global_market",))
        self._raise()
        return self.global_data

    async def market_chart(self, coin_id, *, currency="usd", days=90):
        self.calls.append(("market_chart", coin_id, currency, days))
        self._raise()
        return self.chart


@pytest.mark.asyncio
async def test_batch_prices_and_currencies():
    fake = FakeCoinGecko()
    service = MarketService(fake)
    usd = await service.prices(["bitcoin", "ethereum"], "usd")
    rub = await service.prices(["bitcoin"], "rub")
    assert usd[0].value == 100.0
    assert usd[1].value == 20.0
    assert rub[0].value == 9000.0
    assert fake.calls == [
        ("simple_price", ("bitcoin", "ethereum"), ("usd",)),
        ("simple_price", ("bitcoin",), ("rub",)),
    ]


@pytest.mark.asyncio
async def test_unknown_coin_and_missing_price():
    fake = FakeCoinGecko()
    service = MarketService(fake)
    with pytest.raises(UnknownCoinError):
        await service.prices(["unknown-coin"], "usd")
    fake.prices["bitcoin"] = {}
    with pytest.raises(MarketDataError):
        await service.prices(["bitcoin"], "usd")


@pytest.mark.asyncio
async def test_top10_and_global_overview():
    fake = FakeCoinGecko()
    service = MarketService(fake)
    top = await service.top10("usd")
    assert len(top) == 1
    assert top[0].name == "Bitcoin"
    assert top[0].symbol == "btc"
    assert top[0].rank == 1
    assert top[0].price == 100.0
    assert top[0].market_cap == 1000.0
    assert top[0].volume_24h == 50.0
    assert top[0].change_24h == 2.5
    assert fake.calls[0] == ("markets", "usd", 10, 1)

    overview = await service.global_overview("rub")
    assert overview.total_market_cap == 900000.0
    assert overview.total_volume_24h == 45000.0
    assert overview.btc_dominance == 55.0
    assert overview.eth_dominance == 15.0
    assert overview.active_cryptocurrencies == 20000
    assert overview.market_cap_change_24h == 1.5


@pytest.mark.asyncio
async def test_analysis_history_and_calculated_changes():
    fake = FakeCoinGecko()
    analysis = await MarketService(fake).coin_analysis("bitcoin", "usd", 90)
    assert analysis.price == 100.0
    assert analysis.market_cap == 1000.0
    assert analysis.volume_24h == 50.0
    assert analysis.high_24h == 110.0
    assert analysis.low_24h == 90.0
    assert analysis.change_24h == 2.5
    assert analysis.change_7d is not None and analysis.change_7d.calculated
    assert analysis.change_30d is not None and analysis.change_30d.calculated
    assert analysis.change_7d.value == pytest.approx((100 / 90 - 1) * 100)
    assert analysis.change_30d.value == pytest.approx(25.0)
    assert analysis.last_updated == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert len(analysis.history) == 5
    assert ("market_chart", "bitcoin", "usd", 90) in fake.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("days", [1, 7, 30, 90])
async def test_supported_history_periods(days):
    fake = FakeCoinGecko()
    await MarketService(fake).coin_analysis("bitcoin", "usd", days)
    assert ("market_chart", "bitcoin", "usd", days) in fake.calls


@pytest.mark.asyncio
async def test_missing_and_invalid_market_data():
    fake = FakeCoinGecko()
    fake.market_rows[0].pop("market_cap")
    top = await MarketService(fake).top10("usd")
    assert top[0].market_cap is None
    fake.market_rows = [{"id": "bitcoin", "current_price": "invalid"}]
    with pytest.raises(MarketDataError):
        await MarketService(fake).top10("usd")


@pytest.mark.asyncio
async def test_api_error_propagates():
    fake = FakeCoinGecko()
    fake.error = CoinGeckoHTTPError(503)
    with pytest.raises(CoinGeckoHTTPError):
        await MarketService(fake).global_overview("usd")

def test_extreme_api_number_is_unavailable():
    from crypto_monitor_bot.services.market import _number
    assert _number(10 ** 400) is None
