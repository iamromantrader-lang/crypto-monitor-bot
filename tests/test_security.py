"""Bounded VK input, payload validation and fresh-only alert checks."""

from dataclasses import dataclass
from decimal import Decimal

import pytest

from crypto_monitor_bot.bot.controller import BotController
from crypto_monitor_bot.services.alerts import AlertService
from crypto_monitor_bot.services.market import Price
from crypto_monitor_bot.services.portfolio import _decimal


class FakeStore:
    async def get_currency(self, user_id):
        return "USD"


class FakeMarket:
    def __init__(self):
        self.calls = 0

    async def top10(self, currency):
        self.calls += 1
        return ()


@pytest.mark.asyncio
async def test_invalid_payload_and_large_input_do_not_call_market():
    market = FakeMarket()
    controller = BotController(market, None, FakeStore())
    assert "недействительна" in (await controller.handle(1, payload={"action": "evil"})).text
    assert "длинное" in (await controller.handle(1, "x" * 257)).text
    assert market.calls == 0


@pytest.mark.asyncio
async def test_user_request_limit():
    controller = BotController(FakeMarket(), None, FakeStore())
    for _ in range(30):
        await controller.handle(1, "/help")
    assert "много запросов" in (await controller.handle(1, "/help")).text
    assert "Помощь" in (await controller.handle(2, "/help")).text


def test_oversized_numeric_value_rejected():
    with pytest.raises(ValueError):
        _decimal("9" * 81, positive=True)


@dataclass
class Alert:
    id: int = 1
    coin_id: str = "bitcoin"
    currency: str = "USD"
    condition: str = "ABOVE_OR_EQUAL"
    target_price: Decimal = Decimal("100")


class AlertStore:
    def __init__(self):
        self.triggered = False

    async def active_alerts(self):
        return (Alert(),)

    async def trigger_alert(self, *args):
        self.triggered = True


class StaleMarket:
    async def prices_multi(self, ids, currencies):
        return {("bitcoin", "usd"): Price("bitcoin", "usd", 101, stale=True)}


@pytest.mark.asyncio
async def test_stale_price_cannot_trigger_alert():
    store = AlertStore()
    await AlertService(store, StaleMarket()).check_once()
    assert not store.triggered
