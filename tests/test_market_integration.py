"""Bot market journeys with real services and mock CoinGecko HTTP."""

from decimal import Decimal

import httpx
import pytest

from crypto_monitor_bot.bot.controller import BotController
from crypto_monitor_bot.cache import MarketCache
from crypto_monitor_bot.clients.coingecko import CoinGeckoClient
from crypto_monitor_bot.services.alerts import AlertService
from crypto_monitor_bot.services.market import MarketService
from crypto_monitor_bot.services.portfolio import PortfolioService
from crypto_monitor_bot.storage.database import Database
from crypto_monitor_bot.storage.repositories import Repository


@pytest.fixture
async def app(tmp_path):
    state = {"mode": "ok", "calls": []}
    clock = [0.0]

    def reply(request):
        path = request.url.path
        state["calls"].append(path)
        if state["mode"] == "network":
            raise httpx.ConnectError("offline", request=request)
        if state["mode"] == "rate":
            return httpx.Response(429)
        if state["mode"] == "server":
            return httpx.Response(503)
        if state["mode"] == "invalid":
            return httpx.Response(200, content=b"invalid json")
        if path.endswith("/simple/price"):
            return httpx.Response(200, json={"bitcoin": {"usd": 100.0}})
        if path.endswith("/coins/markets"):
            return httpx.Response(200, json=[{
                "id": "bitcoin", "name": "Bitcoin", "symbol": "btc", "market_cap_rank": 1,
                "current_price": 100.0, "market_cap": 1000.0, "total_volume": 50.0,
                "price_change_percentage_24h": 2.5, "high_24h": 110.0, "low_24h": 90.0,
            }])
        if path.endswith("/global"):
            return httpx.Response(200, json={"data": {
                "total_market_cap": {"usd": 10000.0}, "total_volume": {"usd": 500.0},
                "market_cap_percentage": {"btc": 55.0, "eth": 15.0},
                "active_cryptocurrencies": 20000,
            }})
        if path.endswith("/market_chart"):
            return httpx.Response(200, json={
                "prices": [[0, 90.0], [86400000, 100.0]], "market_caps": [], "total_volumes": [],
            })
        raise AssertionError(f"Unexpected CoinGecko path: {path}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        async with CoinGeckoClient("test-key", http_client=http) as client:
            db = Database(tmp_path / "bot.sqlite")
            await db.initialize()
            store = Repository(db)
            cache = MarketCache(clock=lambda: clock[0])
            market = MarketService(client, cache)
            alerts = AlertService(store, market)
            bot = BotController(market, PortfolioService(store, market), store, alerts)
            yield bot, state, clock, alerts, store


async def market_reply(bot, route):
    if route == "top":
        return await bot.handle(1, "/top")
    if route == "market":
        return await bot.handle(1, "/market")
    if route == "price":
        await bot.handle(1, "/price")
        return await bot.handle(1, "bitcoin")
    await bot.handle(1, "/coin")
    await bot.handle(1, "bitcoin")
    return await bot.handle(1, payload={"action": "days_30"})


@pytest.mark.asyncio
async def test_market_journeys_reuse_cache(app):
    bot, state, _, _, _ = app
    for route, expected in (("top", "Топ-10"), ("market", "Капитализация"),
                            ("analysis", "История: 30"), ("price", "bitcoin: 100")):
        first = await market_reply(bot, route)
        assert expected in first.text
        count = len(state["calls"])
        second = await market_reply(bot, route)
        assert expected in second.text
        assert len(state["calls"]) == count
    assert state["calls"].count("/api/v3/coins/markets") == 2
    assert state["calls"].count("/api/v3/global") == 1
    assert state["calls"].count("/api/v3/coins/bitcoin/market_chart") == 1
    assert state["calls"].count("/api/v3/simple/price") == 1


@pytest.mark.asyncio
async def test_transient_outage_marks_cached_data_stale(app):
    bot, state, clock, _, _ = app
    for route in ("top", "market", "analysis", "price"):
        assert "CoinGecko" in (await market_reply(bot, route)).text
    clock[0] = 601.0
    state["mode"] = "network"
    for route in ("top", "market", "analysis", "price"):
        response = await market_reply(bot, route)
        assert "Устаревшие данные" in response.text
        assert response.keyboard


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["top", "market", "analysis", "price"])
@pytest.mark.parametrize("mode", ["network", "rate", "server", "invalid"])
async def test_api_errors_always_answer_user(app, route, mode):
    bot, state, _, _, _ = app
    state["mode"] = mode
    response = await market_reply(bot, route)
    assert "позже" in response.text.lower()
    assert response.keyboard


@pytest.mark.asyncio
async def test_stale_price_cannot_trigger_alert(app):
    bot, state, clock, alerts, store = app
    assert "bitcoin: 100" in (await market_reply(bot, "price")).text
    await store.create_alert(1, "bitcoin", Decimal("90"), "USD", "ABOVE_OR_EQUAL")
    clock[0] = 121.0
    state["mode"] = "network"
    await alerts.check_once()
    assert len(await store.active_alerts(1)) == 1
    assert await store.alert_history(1) == ()
