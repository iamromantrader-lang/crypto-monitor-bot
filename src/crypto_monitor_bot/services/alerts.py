"""One-shot price alerts, polling, and durable delivery."""

import asyncio
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from typing import Protocol

from crypto_monitor_bot.clients.coingecko import CoinGeckoError, CoinGeckoRateLimitError


class AlertMarket(Protocol):
    async def prices(self, ids, currency: str = "usd"): ...


class AlertSender(Protocol):
    async def send(self, user_id: int, text: str, random_id: int) -> None: ...


def _price(value: object) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("Invalid target price")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("Invalid target price") from None
    if not result.is_finite() or result <= 0:
        raise ValueError("Invalid target price")
    return result


class AlertService:
    def __init__(self, repository, market: AlertMarket, sender: AlertSender | None = None):
        self.repository, self.market, self.sender = repository, market, sender
        self._cycle_lock = asyncio.Lock()

    async def create(self, user_id: int, coin_id: str, target: object, currency: str, condition: str):
        if not isinstance(coin_id, str) or not coin_id or any(c.isspace() for c in coin_id):
            raise ValueError("Invalid CoinGecko ID")
        currency = currency.upper()
        if currency not in ("USD", "RUB") or condition not in ("ABOVE_OR_EQUAL", "BELOW_OR_EQUAL"):
            raise ValueError("Invalid alert currency or condition")
        target = _price(target)
        prices = await self.market.prices([coin_id], currency.lower())
        if not prices:
            raise ValueError("CoinGecko ID has no price")
        actual = _price(prices[0].value)
        alert = await self.repository.create_alert(user_id, coin_id, target, currency, condition)
        met = actual >= target if condition == "ABOVE_OR_EQUAL" else actual <= target
        return alert, met

    async def active(self, user_id: int):
        return await self.repository.active_alerts(user_id)

    async def history(self, user_id: int):
        return await self.repository.alert_history(user_id)

    async def cancel(self, user_id: int, alert_id: int):
        return await self.repository.cancel_alert(user_id, alert_id)

    async def check_once(self) -> None:
        if self._cycle_lock.locked():
            return
        async with self._cycle_lock:
            active = await self.repository.active_alerts()
            if active:
                unique_ids = list(dict.fromkeys(alert.coin_id for alert in active))
                currencies = list(dict.fromkeys(alert.currency.lower() for alert in active))
                for start in range(0, len(unique_ids), 100):
                    batch = unique_ids[start:start + 100]
                    try:
                        if hasattr(self.market, "prices_multi"):
                            fetched = await self.market.prices_multi(batch, currencies)
                            prices = {(coin_id, currency): _price(item.value)
                                      for (coin_id, currency), item in fetched.items() if item is not None}
                        else:
                            prices = {}
                            for currency in currencies:
                                currency_ids = list(dict.fromkeys(alert.coin_id for alert in active if alert.currency.lower() == currency and alert.coin_id in batch))
                                if not currency_ids:
                                    continue
                                result = await self.market.prices(currency_ids, currency)
                                for item in result:
                                    try:
                                        prices[(item.coin_id, currency)] = _price(item.value)
                                    except ValueError:
                                        continue
                    except CoinGeckoRateLimitError:
                        raise
                    except (CoinGeckoError, ValueError):
                        continue
                    for alert in active:
                        actual = prices.get((alert.coin_id, alert.currency.lower()))
                        if alert.coin_id not in batch or actual is None:
                            continue
                        met = actual >= alert.target_price if alert.condition == "ABOVE_OR_EQUAL" else actual <= alert.target_price
                        if met:
                            await self.repository.trigger_alert(alert.id, actual, datetime.now(timezone.utc))
            if self.sender:
                await self.deliver_pending()

    async def deliver_pending(self) -> None:
        if self.sender is None:
            return
        for alert in await self.repository.pending_deliveries():
            claimed = await self.repository.claim_delivery(alert.id)
            if claimed is None:
                continue
            relation = "≥" if claimed.condition == "ABOVE_OR_EQUAL" else "≤"
            text = (f"🔔 {claimed.coin_id}: {claimed.trigger_price} {claimed.currency} "
                    f"{relation} {claimed.target_price} {claimed.currency}. "
                    f"Проверено: {claimed.triggered_at:%d.%m.%Y %H:%M} UTC. Источник: CoinGecko.")
            try:
                await self.sender.send(claimed.user_id, text, claimed.random_id)
            except Exception as error:
                permanent = getattr(error, "permanent", False)
                permanent = permanent or claimed.delivery_attempts >= 3
                retry_at = None if permanent else datetime.now(timezone.utc) + timedelta(seconds=30 * 2 ** (claimed.delivery_attempts - 1))
                await self.repository.mark_delivery_failure(claimed.id, permanent=permanent, retry_at=retry_at)
            else:
                await self.repository.mark_delivered(claimed.id)


class AlertWorker:
    def __init__(self, service: AlertService, interval_seconds: float = 300):
        if interval_seconds <= 0:
            raise ValueError("Alert interval must be positive")
        self.service, self.interval_seconds = service, interval_seconds
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            await self._task
            self._task = None

    async def _run(self) -> None:
        while not self._stop.is_set():
            delay = self.interval_seconds
            try:
                await self.service.check_once()
            except CoinGeckoRateLimitError as error:
                delay = max(delay, error.retry_after or delay)
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
