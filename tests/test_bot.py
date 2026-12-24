"""VK dialogue tests without a VK token or live HTTP calls."""

from decimal import Decimal

import json

import pytest

from crypto_monitor_bot.bot.controller import BotController
from crypto_monitor_bot.services.market import Price, MarketCoin, GlobalOverview, CoinAnalysis, HistoryPoint, PriceChange
from crypto_monitor_bot.services.portfolio import PortfolioService
from crypto_monitor_bot.services.alerts import AlertService
from crypto_monitor_bot.storage.database import Database
from crypto_monitor_bot.storage.repositories import Repository
from crypto_monitor_bot.clients.coingecko import CoinGeckoRateLimitError


class FakeMarket:
    def __init__(self):
        self.calls = []
        self.error = None

    async def prices(self, ids, currency="usd"):
        self.calls.append(("prices", tuple(ids), currency))
        if self.error:
            raise self.error
        return tuple(Price(coin_id, currency, 100.0) for coin_id in ids)

    async def top10(self, currency="usd"):
        if self.error:
            raise self.error
        return (MarketCoin("bitcoin", "Bitcoin", "btc", 1, 100.0, 1000.0, 50.0, 2.0),)

    async def global_overview(self, currency="usd"):
        if self.error:
            raise self.error
        return GlobalOverview(currency, 1000.0, 50.0, 55.0, 15.0, 100, 2.0)

    async def coin_analysis(self, coin_id, currency="usd", history_days=30):
        self.calls.append(("analysis", coin_id, currency, history_days))
        if self.error:
            raise self.error
        coin = MarketCoin(coin_id, "Bitcoin", "btc", 1, 100.0, 1000.0, 50.0, 2.0)
        return CoinAnalysis(coin, 100.0, 1000.0, 50.0, 2.0, 105.0, 95.0,
                            PriceChange(3.0, True), PriceChange(4.0, True), history_days,
                            (HistoryPoint(1, 100.0),), None)


@pytest.fixture
async def app(tmp_path):
    db = Database(tmp_path / "bot.sqlite")
    await db.initialize()
    store = Repository(db)
    market = FakeMarket()
    portfolio = PortfolioService(store, market)
    return BotController(market, portfolio, store), market, store


@pytest.mark.asyncio
async def test_menu_commands_and_private_only(app):
    bot, _, _ = app
    for command in ("/start", "/menu", "Начать"):
        reply = await bot.handle(1, command)
        assert "Курсы" in reply.text
        assert reply.keyboard
    assert "Помощ" in (await bot.handle(1, "/help")).text
    assert "позднее" in (await bot.handle(1, payload={"action": "alerts"})).text.lower()
    assert "личн" in (await bot.handle(1, "/menu", is_private=False)).text.lower()
    assert "неизвест" in (await bot.handle(1, "/unknown")).text.lower()


@pytest.mark.asyncio
async def test_market_navigation_and_currency(app):
    bot, market, _ = app
    await bot.handle(1, "/price")
    reply = await bot.handle(1, "bitcoin")
    assert "Bitcoin" in reply.text or "bitcoin" in reply.text
    assert market.calls[-1] == ("prices", ("bitcoin",), "usd")
    await bot.handle(1, payload={"action": "currency_rub"})
    await bot.handle(1, "/price")
    await bot.handle(1, "ethereum")
    assert market.calls[-1] == ("prices", ("ethereum",), "rub")
    assert "Bitcoin" in (await bot.handle(1, "/top")).text
    assert "капитал" in (await bot.handle(1, "/market")).text.lower()
    await bot.handle(1, "/coin")
    await bot.handle(1, "bitcoin")
    await bot.handle(1, payload={"action": "days_7"})
    assert market.calls[-1] == ("analysis", "bitcoin", "rub", 7)


@pytest.mark.asyncio
async def test_buy_confirm_replay_cancel_and_user_isolation(app):
    bot, _, store = app
    await bot.handle(1, payload={"action": "buy"})
    await bot.handle(1, "bitcoin")
    await bot.handle(1, "2")
    await bot.handle(1, "10")
    preview = await bot.handle(1, "1")
    assert "подтверд" in preview.text.lower()
    assert await store.transactions(1) == ()
    assert await store.transactions(2) == ()
    token = json.loads(preview.keyboard)["buttons"][0][0]["action"]["payload"]["token"]
    await bot.handle(1, payload={"action": "confirm", "token": token}, event_id="evt-1")
    await bot.handle(1, payload={"action": "confirm", "token": token}, event_id="evt-1")
    assert len(await store.transactions(1)) == 1
    assert (await store.transactions(1))[0].fee == Decimal("1")
    await bot.handle(2, payload={"action": "buy"})
    await bot.handle(2, "bitcoin")
    await bot.handle(2, payload={"action": "cancel"})
    assert await store.transactions(2) == ()


@pytest.mark.asyncio
async def test_invalid_input_sale_and_navigation(app):
    bot, _, store = app
    await bot.handle(1, payload={"action": "sell"})
    await bot.handle(1, "bitcoin")
    invalid = await bot.handle(1, "NaN")
    assert "колич" in invalid.text.lower()
    await bot.handle(1, "1")
    await bot.handle(1, "10")
    preview = await bot.handle(1, "0")
    token = json.loads(preview.keyboard)["buttons"][0][0]["action"]["payload"]["token"]
    failed = await bot.handle(1, payload={"action": "confirm", "token": token})
    assert "остат" in failed.text.lower()
    assert await store.transactions(1) == ()
    assert "Курсы" in (await bot.handle(1, payload={"action": "menu"})).text


@pytest.mark.asyncio
async def test_favorites_settings_and_api_error(app):
    bot, market, store = app
    await bot.handle(1, payload={"action": "favorite_add"})
    await bot.handle(1, "bitcoin")
    assert await store.favorites(1) == ("bitcoin",)
    assert await store.favorites(2) == ()
    assert "bitcoin" in (await bot.handle(1, "/favorites")).text.lower()
    await bot.handle(1, payload={"action": "favorite_remove"})
    await bot.handle(1, "bitcoin")
    assert await store.favorites(1) == ()
    await bot.handle(1, payload={"action": "currency_rub"})
    assert await store.get_currency(1) == "RUB"
    market.error = CoinGeckoRateLimitError(5)
    reply = await bot.handle(1, "/top")
    assert "лимит" in reply.text.lower() or "позже" in reply.text.lower()
    assert "CoinGecko HTTP" not in reply.text


@pytest.mark.asyncio
async def test_market_messages_use_consistent_money_and_percent(app):
    bot, _, _ = app
    top = await bot.handle(1, "/top")
    assert "Цена: 100 USD · 24 ч: 2 %" in top.text
    assert "Капитализация: 1 000 USD" in top.text
    assert "\n\n1. Bitcoin" in top.text
    overview = await bot.handle(1, "/market")
    assert "Капитализация: 1 000 USD" in overview.text
    assert "BTC: 55 % · ETH: 15 %" in overview.text
    await bot.handle(1, "/coin")
    await bot.handle(1, "bitcoin")
    analysis = await bot.handle(1, payload={"action": "days_30"})
    assert "Цена: 100 USD" in analysis.text
    assert "7 дн.: 3 % (расчёт по истории)" in analysis.text


@pytest.mark.asyncio
async def test_portfolio_views_and_history_labels(app):
    bot, market, _ = app
    await bot.portfolio.buy(1, "bitcoin", Decimal("2"), Decimal("1234.5"), Decimal("1.25"))
    await bot.portfolio.sell(1, "bitcoin", Decimal("1"), Decimal("1500.25"), Decimal("0.5"))
    calls = len(market.calls)
    history = (await bot.handle(1, payload={"action": "history"})).text
    assert len(market.calls) == calls
    assert "Покупка" in history and "Продажа" in history
    assert "buy" not in history and "sell" not in history
    assert "1 234,5 USD" in history and "1,25 USD" in history
    allocation = (await bot.handle(1, payload={"action": "allocation"})).text
    pnl = (await bot.handle(1, payload={"action": "pnl"})).text
    assert "Структура портфеля" in allocation and "Доля:" in allocation
    assert "Реализовано:" not in allocation
    assert "Прибыль и убыток" in pnl and "Реализовано:" in pnl
    assert "Доля:" not in pnl


@pytest.mark.asyncio
async def test_trade_and_alert_previews_use_russian_labels(app):
    bot, market, store = app
    for action, label in (("buy", "Покупка"), ("sell", "Продажа")):
        await bot.handle(1, payload={"action": action})
        await bot.handle(1, "bitcoin")
        await bot.handle(1, "2")
        await bot.handle(1, "1234.5")
        preview = await bot.handle(1, "1.25")
        assert label in preview.text and "1 234,5 USD" in preview.text
        assert action not in preview.text
    bot.alerts = AlertService(store, market)
    await store.create_alert(1, "bitcoin", Decimal("1234.5"), "USD", "ABOVE_OR_EQUAL")
    await store.create_alert(1, "bitcoin", Decimal("50"), "USD", "BELOW_OR_EQUAL")
    active = (await bot.handle(1, payload={"action": "alert_active"})).text
    assert "выше или равна 1 234,5 USD" in active
    assert "ниже или равна 50 USD" in active
    assert "ABOVE_OR_EQUAL" not in active and "BELOW_OR_EQUAL" not in active
