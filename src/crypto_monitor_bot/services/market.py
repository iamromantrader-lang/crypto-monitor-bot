"""Typed market analytics using the existing CoinGecko client."""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone, timedelta
from math import isfinite
from typing import Any, Protocol

from crypto_monitor_bot.cache import MarketCache, CacheEntry
from crypto_monitor_bot.clients.coingecko import CoinGeckoNetworkError, CoinGeckoHTTPError, CoinGeckoRateLimitError




class MarketDataError(ValueError):
    """Required market data is missing or malformed."""


class UnknownCoinError(MarketDataError):
    """CoinGecko ID was not found."""


@dataclass(frozen=True)
class Price:
    coin_id: str
    currency: str
    value: float
    stale: bool = False
    fetched_at: datetime | None = None
    age_seconds: float = 0


@dataclass(frozen=True)
class MarketCoin:
    coin_id: str
    name: str
    symbol: str
    rank: int | None
    price: float | None
    market_cap: float | None
    volume_24h: float | None
    change_24h: float | None
    stale: bool = False
    fetched_at: datetime | None = None
    age_seconds: float = 0


@dataclass(frozen=True)
class GlobalOverview:
    currency: str
    total_market_cap: float | None
    total_volume_24h: float | None
    btc_dominance: float | None
    eth_dominance: float | None
    active_cryptocurrencies: int | None
    market_cap_change_24h: float | None
    stale: bool = False
    fetched_at: datetime | None = None
    age_seconds: float = 0


@dataclass(frozen=True)
class HistoryPoint:
    timestamp_ms: int
    price: float


@dataclass(frozen=True)
class PriceChange:
    value: float
    calculated: bool


@dataclass(frozen=True)
class CoinAnalysis:
    coin: MarketCoin
    price: float | None
    market_cap: float | None
    volume_24h: float | None
    change_24h: float | None
    high_24h: float | None
    low_24h: float | None
    change_7d: PriceChange | None
    change_30d: PriceChange | None
    history_days: int
    history: tuple[HistoryPoint, ...]
    last_updated: datetime | None
    stale: bool = False
    fetched_at: datetime | None = None
    age_seconds: float = 0


class MarketClient(Protocol):
    async def simple_price(self, ids: Sequence[str], vs_currencies: Sequence[str]) -> dict[str, Any]: ...
    async def markets(self, *, currency: str = "usd", per_page: int = 10, page: int = 1, ids: Sequence[str] | None = None) -> list[dict[str, Any]]: ...
    async def global_market(self) -> dict[str, Any]: ...
    async def market_chart(self, coin_id: str, *, currency: str = "usd", days: int = 90) -> dict[str, Any]: ...


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except (OverflowError, ValueError):
        return None
    return result if isfinite(result) else None


def _integer(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _market_coin(row: Mapping[str, Any]) -> MarketCoin:
    coin_id, name, symbol = (row.get(k) for k in ("id", "name", "symbol"))
    if not all(isinstance(v, str) and v for v in (coin_id, name, symbol)):
        raise MarketDataError("CoinGecko market identity is missing")
    return MarketCoin(
        coin_id, name, symbol, _integer(row.get("market_cap_rank")),
        _number(row.get("current_price")), _number(row.get("market_cap")),
        _number(row.get("total_volume")), _number(row.get("price_change_percentage_24h")),
    )


def _history(chart: Mapping[str, Any]) -> tuple[HistoryPoint, ...]:
    raw = chart.get("prices")
    if not isinstance(raw, list):
        raise MarketDataError("CoinGecko history is missing")
    points = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise MarketDataError("CoinGecko history point is malformed")
        stamp, price = item
        if not isinstance(stamp, int) or isinstance(stamp, bool) or stamp < 0 or _number(price) is None:
            raise MarketDataError("CoinGecko history point is malformed")
        points.append(HistoryPoint(stamp, float(price)))
    if any(a.timestamp_ms >= b.timestamp_ms for a, b in zip(points, points[1:])):
        raise MarketDataError("CoinGecko history timestamps are unordered")
    return tuple(points)


def _historical_change(points: tuple[HistoryPoint, ...], days: int) -> PriceChange | None:
    if len(points) < 2:
        return None
    target = points[-1].timestamp_ms - days * 86_400_000
    nearest = min(points[:-1], key=lambda p: abs(p.timestamp_ms - target))
    # Hourly history can support a one-hour tolerance. Wider gaps are not precise enough.
    if abs(nearest.timestamp_ms - target) > 3_600_000 or nearest.price <= 0:
        return None
    return PriceChange((points[-1].price / nearest.price - 1) * 100, calculated=True)


class MarketService:
    """Shared, user-independent market data with optional bounded cache."""

    PRICE_TTL = 120
    TOP_TTL = 300
    GLOBAL_TTL = 600
    ANALYSIS_TTL = 300
    HISTORY_TTL = {1: 300, 7: 900, 30: 1800, 90: 3600}

    def __init__(self, client: MarketClient, cache: MarketCache | None = None) -> None:
        self._client = client
        self.cache = cache
        self._price_lock = asyncio.Lock()

    @staticmethod
    def _currency(currency: str) -> str:
        value = currency.lower()
        if value not in ("usd", "rub"):
            raise ValueError("currency must be USD or RUB")
        return value

    @staticmethod
    def _stamp(record: CacheEntry):
        return dict(stale=record.stale, fetched_at=datetime.now(timezone.utc) - timedelta(seconds=record.age_seconds),
                    age_seconds=record.age_seconds)

    @staticmethod
    def _transient(error: Exception) -> bool:
        return isinstance(error, (CoinGeckoNetworkError, CoinGeckoRateLimitError)) or (
            isinstance(error, CoinGeckoHTTPError) and error.status_code >= 500)

    async def _cached(self, key, ttl, loader, allow_stale=False):
        if self.cache is None:
            return await loader(), None
        try:
            record = await self.cache.get_or_load(key, ttl, loader, allow_stale=False)
        except Exception as error:
            if not allow_stale or not self._transient(error):
                raise
            record = self.cache.peek(key, fresh_only=False)
            if record is None:
                raise
        return record.value, record

    async def prices(self, ids: Sequence[str], currency: str = "usd", *, allow_stale: bool = False) -> tuple[Price, ...]:
        currency = self._currency(currency)
        unique = tuple(dict.fromkeys(ids))
        if not unique or any(not isinstance(coin_id, str) or not coin_id for coin_id in unique):
            raise ValueError("CoinGecko IDs must be nonempty strings")
        result = await self.prices_multi(unique, (currency,), allow_stale=allow_stale, strict=True)
        output = []
        for coin_id in unique:
            item = result.get((coin_id, currency))
            if item is None:
                raise UnknownCoinError(f"Unknown CoinGecko ID or price unavailable: {coin_id}")
            output.append(item)
        return tuple(output)

    @staticmethod
    def _unknown(coin_id: str):
        raise UnknownCoinError(f"Unknown CoinGecko ID: {coin_id}")

    async def prices_multi(self, ids: Sequence[str], currencies: Sequence[str], *,
                           allow_stale: bool = False, strict: bool = False) -> dict[tuple[str, str], Price]:
        unique_ids = tuple(dict.fromkeys(ids))
        unique_currencies = tuple(dict.fromkeys(self._currency(c) for c in currencies))
        if not unique_ids or not unique_currencies:
            return {}
        if any(not isinstance(coin_id, str) or not coin_id for coin_id in unique_ids):
            raise ValueError("CoinGecko IDs must be nonempty strings")
        result: dict[tuple[str, str], Price] = {}
        if self.cache is None:
            missing = [(coin_id, currency) for coin_id in unique_ids for currency in unique_currencies]
        else:
            missing = []
            for coin_id in unique_ids:
                for currency in unique_currencies:
                    hit = self.cache.peek(("price", coin_id, currency))
                    if hit:
                        result[(coin_id, currency)] = replace(hit.value, **self._stamp(hit))
                    else:
                        missing.append((coin_id, currency))
        if not missing:
            return result
        async with self._price_lock:
            if self.cache:
                remaining = []
                for coin_id, currency in missing:
                    hit = self.cache.peek(("price", coin_id, currency))
                    if hit:
                        result[(coin_id, currency)] = replace(hit.value, **self._stamp(hit))
                    else:
                        remaining.append((coin_id, currency))
                missing = remaining
            if missing:
                fetch_ids = tuple(dict.fromkeys(coin_id for coin_id, _ in missing))
                fetch_currencies = tuple(dict.fromkeys(currency for _, currency in missing))
                try:
                    data = await self._client.simple_price(fetch_ids, fetch_currencies)
                except Exception as error:
                    if not allow_stale or not self._transient(error) or self.cache is None:
                        raise
                    data = {}
                    found_stale = False
                    for coin_id, currency in missing:
                        hit = self.cache.peek(("price", coin_id, currency), fresh_only=False)
                        if hit:
                            found_stale = True
                            result[(coin_id, currency)] = replace(hit.value, **self._stamp(hit))
                    if not found_stale:
                        raise
                for coin_id, currency in missing:
                    row = data.get(coin_id)
                    if not isinstance(row, dict):
                        continue
                    value = _number(row.get(currency))
                    if value is None:
                        if strict and row is not None:
                            raise MarketDataError(f"Price unavailable for {coin_id}")
                        continue
                    price = Price(coin_id, currency, value)
                    if self.cache:
                        self.cache.put(("price", coin_id, currency), price, self.PRICE_TTL)
                        hit = self.cache.peek(("price", coin_id, currency))
                        price = replace(price, **self._stamp(hit))
                    result[(coin_id, currency)] = price
        return result

    async def top10(self, currency: str = "usd", *, allow_stale: bool = False) -> tuple[MarketCoin, ...]:
        currency = self._currency(currency)
        async def load():
            rows = await self._client.markets(currency=currency, per_page=10, page=1)
            if not rows:
                raise MarketDataError("CoinGecko markets are empty")
            return tuple(_market_coin(row) for row in rows[:10])
        rows, record = await self._cached(("top10", currency), self.TOP_TTL, load, allow_stale)
        return tuple(replace(row, **self._stamp(record)) for row in rows) if record else rows

    async def global_overview(self, currency: str = "usd", *, allow_stale: bool = False) -> GlobalOverview:
        currency = self._currency(currency)
        async def load():
            data = await self._client.global_market()
            if not isinstance(data, dict) or not data:
                raise MarketDataError("CoinGecko global data is empty")
            cap, volume, dominance = (data.get(k) for k in ("total_market_cap", "total_volume", "market_cap_percentage"))
            return GlobalOverview(currency,
                _number(cap.get(currency)) if isinstance(cap, dict) else None,
                _number(volume.get(currency)) if isinstance(volume, dict) else None,
                _number(dominance.get("btc")) if isinstance(dominance, dict) else None,
                _number(dominance.get("eth")) if isinstance(dominance, dict) else None,
                _integer(data.get("active_cryptocurrencies")),
                _number(data.get("market_cap_change_percentage_24h_usd")))
        value, record = await self._cached(("global", currency), self.GLOBAL_TTL, load, allow_stale)
        return replace(value, **self._stamp(record)) if record else value

    async def coin_analysis(self, coin_id: str, currency: str = "usd", history_days: int = 30,
                            *, allow_stale: bool = False) -> CoinAnalysis:
        currency = self._currency(currency)
        if not coin_id or history_days not in self.HISTORY_TTL:
            raise ValueError("Invalid coin ID or history period")
        async def load():
            rows = await self._client.markets(currency=currency, per_page=1, page=1, ids=[coin_id])
            row = next((r for r in rows if isinstance(r, dict) and r.get("id") == coin_id), None)
            if row is None:
                raise UnknownCoinError(f"CoinGecko ID not found in fetched markets: {coin_id}")
            coin = _market_coin(row)
            async def load_chart():
                return _history(await self._client.market_chart(coin_id, currency=currency, days=history_days))
            points, chart_record = await self._cached(("history", coin_id, currency, history_days),
                self.HISTORY_TTL[history_days], load_chart, allow_stale)
            updated = row.get("last_updated")
            try:
                last_updated = datetime.fromisoformat(updated.replace("Z", "+00:00")) if isinstance(updated, str) else None
            except ValueError:
                last_updated = None
            result = CoinAnalysis(coin, coin.price, coin.market_cap, coin.volume_24h, coin.change_24h,
                _number(row.get("high_24h")), _number(row.get("low_24h")),
                _historical_change(points, 7) if history_days >= 7 else None,
                _historical_change(points, 30) if history_days >= 30 else None,
                history_days, points, last_updated)
            return replace(result, stale=True, **{k:v for k,v in self._stamp(chart_record).items() if k != "stale"}) if chart_record and chart_record.stale else result
        value, record = await self._cached(("analysis", coin_id, currency, history_days), self.ANALYSIS_TTL, load, allow_stale)
        if record:
            stamp = self._stamp(record)
            stamp["stale"] = stamp["stale"] or value.stale
            return replace(value, **stamp)
        return value
