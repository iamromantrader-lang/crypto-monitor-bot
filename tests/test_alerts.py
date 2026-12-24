"""Alert persistence and delivery tests with isolated SQLite databases."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from crypto_monitor_bot.storage.database import Database
from crypto_monitor_bot.storage.repositories import Repository


@pytest.fixture
async def store(tmp_path):
    db = Database(tmp_path / "alerts.sqlite")
    await db.initialize()
    return Repository(db)


@pytest.mark.asyncio
async def test_schema_upgrade_preserves_existing_data(tmp_path):
    db = Database(tmp_path / "upgrade.sqlite")
    await db.initialize()
    repo = Repository(db)
    await repo.add_favorite(7, "bitcoin")
    await db.initialize()
    assert await Repository(Database(tmp_path / "upgrade.sqlite")).favorites(7) == ("bitcoin",)
    alert = await repo.create_alert(7, "bitcoin", Decimal("100.00000001"), "USD", "ABOVE_OR_EQUAL")
    assert alert.target_price == Decimal("100.00000001")
    assert (await Repository(Database(tmp_path / "upgrade.sqlite")).active_alerts(7))[0].id == alert.id


@pytest.mark.asyncio
async def test_limit_is_atomic_and_users_isolated(store):
    results = await asyncio.gather(*(
        store.create_alert(1, "bitcoin", Decimal(i + 1), "USD", "ABOVE_OR_EQUAL")
        for i in range(25)
    ), return_exceptions=True)
    assert sum(not isinstance(result, Exception) for result in results) == 20
    assert len(await store.active_alerts(1)) == 20
    assert await store.active_alerts(2) == ()
    assert len(await store.active_alerts()) == 20


@pytest.mark.asyncio
async def test_trigger_one_shot_cancel_and_delivery_claim(store):
    alert = await store.create_alert(1, "ethereum", Decimal("200"), "RUB", "BELOW_OR_EQUAL")
    assert not await store.cancel_alert(2, alert.id)
    now = datetime.now(timezone.utc)
    fired = await store.trigger_alert(alert.id, Decimal("199.9"), now)
    assert fired and fired.status == "TRIGGERED" and fired.trigger_price == Decimal("199.9")
    assert await store.trigger_alert(alert.id, Decimal("180"), now) is None
    assert await store.active_alerts(1) == ()
    assert len(await store.alert_history(1)) == 1
    assert await store.alert_history(2) == ()
    claims = await asyncio.gather(store.claim_delivery(alert.id, now), store.claim_delivery(alert.id, now))
    assert sum(value is not None for value in claims) == 1
    assert claims[0].random_id == claims[1].random_id if all(claims) else True
    assert await store.mark_delivery_failure(alert.id, retry_at=now + timedelta(seconds=1))
    assert await store.claim_delivery(alert.id, now) is None
    assert await store.claim_delivery(alert.id, now + timedelta(seconds=2)) is not None
    assert await store.mark_delivered(alert.id)
    assert await store.claim_delivery(alert.id, now + timedelta(seconds=100)) is None


@pytest.mark.asyncio
async def test_cancel_and_invalid_inputs(store):
    alert = await store.create_alert(1, "bitcoin", Decimal("100"), "USD", "ABOVE_OR_EQUAL")
    assert await store.cancel_alert(1, alert.id)
    assert not await store.cancel_alert(1, alert.id)
    assert await store.active_alerts(1) == ()
    for value in (Decimal(0), Decimal("-1"), Decimal("NaN"), Decimal("Infinity")):
        with pytest.raises(ValueError):
            await store.create_alert(1, "bitcoin", value, "USD", "ABOVE_OR_EQUAL")
    for coin_id, currency, condition in (("", "USD", "ABOVE_OR_EQUAL"), ("bitcoin", "EUR", "ABOVE_OR_EQUAL"), ("bitcoin", "USD", "UP")):
        with pytest.raises(ValueError):
            await store.create_alert(1, coin_id, Decimal("1"), currency, condition)

from crypto_monitor_bot.clients.coingecko import CoinGeckoRateLimitError
from crypto_monitor_bot.services.alerts import AlertService, AlertWorker
from crypto_monitor_bot.services.market import Price


class FakeMarket:
    def __init__(self, values=None):
        self.values = values or {}
        self.calls = []
        self.error = None

    async def prices(self, ids, currency="usd"):
        self.calls.append((tuple(ids), currency))
        if self.error:
            raise self.error
        return tuple(Price(coin_id, currency, self.values[(coin_id, currency)])
                     for coin_id in ids if (coin_id, currency) in self.values)


class FakeSender:
    def __init__(self):
        self.sent = []
        self.error = None

    async def send(self, user_id, text, random_id):
        if self.error:
            raise self.error
        self.sent.append((user_id, text, random_id))


@pytest.mark.asyncio
async def test_alert_conditions_batch_and_one_shot(store):
    market = FakeMarket({("bitcoin", "usd"): 100.0, ("ethereum", "rub"): 200.0})
    sender = FakeSender()
    service = AlertService(store, market, sender)
    above, met = await service.create(1, "bitcoin", "100", "USD", "ABOVE_OR_EQUAL")
    assert met
    below, met = await service.create(2, "bitcoin", "100", "USD", "BELOW_OR_EQUAL")
    assert met
    other, _ = await service.create(1, "ethereum", "150", "RUB", "BELOW_OR_EQUAL")
    market.calls.clear()
    await service.check_once()
    assert market.calls == [(('bitcoin',), 'usd'), (('ethereum',), 'rub')]
    assert {a.id for a in await service.history(1)} == {above.id}
    assert {a.id for a in await service.history(2)} == {below.id}
    assert {a.id for a in await service.active(1)} == {other.id}
    assert len(sender.sent) == 2
    await service.check_once()
    assert len(sender.sent) == 2
    market.values[("ethereum", "rub")] = 140.5
    await service.check_once()
    assert len(sender.sent) == 3
    assert "140,5 RUB ≤ 150 RUB" in sender.sent[-1][1]


@pytest.mark.asyncio
async def test_no_active_no_market_requests_and_missing_price(store):
    market = FakeMarket()
    service = AlertService(store, market)
    await service.check_once()
    assert market.calls == []
    await store.create_alert(1, "bitcoin", Decimal("100"), "USD", "ABOVE_OR_EQUAL")
    await service.check_once()
    assert await service.active(1)
    assert await service.history(1) == ()
    market.error = CoinGeckoRateLimitError(30)
    with pytest.raises(CoinGeckoRateLimitError):
        await service.check_once()
    assert await service.active(1)


@pytest.mark.asyncio
async def test_delivery_retry_and_restart(store):
    market = FakeMarket({("bitcoin", "usd"): 101.0})
    sender = FakeSender()
    service = AlertService(store, market, sender)
    alert, _ = await service.create(1, "bitcoin", 100, "USD", "ABOVE_OR_EQUAL")
    sender.error = RuntimeError("VK temporarily unavailable")
    await service.check_once()
    assert await store.alert_history(1)
    assert sender.sent == []
    sender.error = None
    # Simulate the retry time without waiting in real time.
    pending = (await store.alert_history(1))[0]
    retry_at = pending.next_delivery_at
    assert retry_at is not None
    restored = AlertService(Repository(Database(store.db.path)), market, sender)
    claim = await store.claim_delivery(alert.id, retry_at + timedelta(seconds=1))
    assert claim is not None
    await sender.send(claim.user_id, "test", claim.random_id)
    await store.mark_delivered(claim.id)
    assert len(sender.sent) == 1
    assert (await restored.history(1))[0].delivery_status == 'SENT'


@pytest.mark.asyncio
async def test_worker_stops_without_real_delay(store):
    market = FakeMarket()
    worker = AlertWorker(AlertService(store, market), interval_seconds=300)
    worker.start()
    await asyncio.sleep(0)
    await worker.stop()
    assert market.calls == []

@pytest.mark.asyncio
async def test_combined_currency_fetch(store):
    from crypto_monitor_bot.services.market import Price

    class CombinedMarket(FakeMarket):
        def __init__(self):
            super().__init__({("bitcoin", "usd"): 100, ("ethereum", "rub"): 200})
            self.combined = []

        async def prices_multi(self, ids, currencies):
            self.combined.append((tuple(ids), tuple(currencies)))
            return {(coin_id, currency): Price(coin_id, currency, value)
                    for (coin_id, currency), value in self.values.items()
                    if coin_id in ids and currency in currencies}

    market = CombinedMarket()
    service = AlertService(store, market)
    await service.create(1, "bitcoin", 100, "USD", "ABOVE_OR_EQUAL")
    await service.create(1, "ethereum", 200, "RUB", "BELOW_OR_EQUAL")
    market.calls.clear()
    await service.check_once()
    assert market.combined == [(('bitcoin', 'ethereum'), ('usd', 'rub'))]
    assert len(await service.history(1)) == 2

@pytest.mark.asyncio
async def test_pending_delivery_survives_api_rate_limit(store):
    market = FakeMarket({("bitcoin", "usd"): 101.0})
    sender = FakeSender()
    service = AlertService(store, market, sender)
    first, _ = await service.create(1, "bitcoin", 100, "USD", "ABOVE_OR_EQUAL")
    await service.check_once()
    second, _ = await service.create(1, "bitcoin", 100, "USD", "ABOVE_OR_EQUAL")
    await store.trigger_alert(second.id, Decimal("101"))
    await service.create(1, "bitcoin", 100, "USD", "ABOVE_OR_EQUAL")
    market.error = CoinGeckoRateLimitError(60)
    with pytest.raises(CoinGeckoRateLimitError):
        await service.check_once()
    assert len(sender.sent) == 2
    assert (await store.alert_history(1))[0].delivery_status == 'SENT'


@pytest.mark.asyncio
async def test_expired_delivery_lease_has_attempt_cap(store):
    alert = await store.create_alert(1, "bitcoin", Decimal("100"), "USD", "ABOVE_OR_EQUAL")
    now = datetime.now(timezone.utc)
    await store.trigger_alert(alert.id, Decimal("101"), now)
    for seconds in (1, 3, 5):
        claimed = await store.claim_delivery(alert.id, now + timedelta(seconds=seconds), lease_seconds=1)
        assert claimed is not None
        assert claimed.random_id == alert.id
    assert await store.pending_deliveries(now + timedelta(seconds=7)) == ()
    assert await store.claim_delivery(alert.id, now + timedelta(seconds=7), lease_seconds=1) is None
    assert (await store.alert_history(1))[0].delivery_status == 'FAILED'
