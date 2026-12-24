"""Typed market analytics using the existing CoinGecko client."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Any, Protocol




class MarketDataError(ValueError):
    """Required market data is missing or malformed."""


class UnknownCoinError(MarketDataError):
    """CoinGecko ID was not found."""


@dataclass(frozen=True)
class Price:
    coin_id: str
    currency: str
    value: float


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


@dataclass(frozen=True)
class GlobalOverview:
    currency: str
    total_market_cap: float | None
    total_volume_24h: float | None
    btc_dominance: float | None
    eth_dominance: float | None
    active_cryptocurrencies: int | None
    market_cap_change_24h: float | None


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


class MarketClient(Protocol):
    async def simple_price(self, ids: Sequence[str], vs_currencies: Sequence[str]) -> dict[str, Any]: ...
    async def markets(self, *, currency: str = "usd", per_page: int = 10, page: int = 1, ids: Sequence[str] | None = None) -> list[dict[str, Any]]: ...
    async def global_market(self) -> dict[str, Any]: ...
    async def market_chart(self, coin_id: str, *, currency: str = "usd", days: int = 90) -> dict[str, Any]: ...


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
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
    """Stateless service; callers may wrap methods with a shared cache later."""

    def __init__(self, client: MarketClient) -> None:
        self._client = client

    @staticmethod
    def _currency(currency: str) -> str:
        value = currency.lower()
        if value not in ("usd", "rub"):
            raise ValueError("currency must be USD or RUB")
        return value

    async def prices(self, ids: Sequence[str], currency: str = "usd") -> tuple[Price, ...]:
        currency = self._currency(currency)
        unique = tuple(dict.fromkeys(ids))
        if not unique or any(not isinstance(coin_id, str) or not coin_id for coin_id in unique):
            raise ValueError("CoinGecko IDs must be nonempty strings")
        data = await self._client.simple_price(unique, [currency])
        result = []
        for coin_id in unique:
            row = data.get(coin_id)
            if row is None:
                raise UnknownCoinError(f"Unknown CoinGecko ID: {coin_id}")
            if not isinstance(row, dict) or _number(row.get(currency)) is None:
                raise MarketDataError(f"Price unavailable for {coin_id}")
            result.append(Price(coin_id, currency, float(row[currency])))
        return tuple(result)

    async def prices_multi(self, ids: Sequence[str], currencies: Sequence[str]) -> dict[tuple[str, str], Price]:
        """Fetch requested CoinGecko IDs and currencies in one API call."""
        unique_ids = tuple(dict.fromkeys(ids))
        unique_currencies = tuple(dict.fromkeys(self._currency(c) for c in currencies))
        if not unique_ids or not unique_currencies:
            return {}
        data = await self._client.simple_price(unique_ids, unique_currencies)
        result = {}
        for coin_id in unique_ids:
            row = data.get(coin_id)
            if not isinstance(row, dict):
                continue
            for currency in unique_currencies:
                value = _number(row.get(currency))
                if value is not None:
                    result[(coin_id, currency)] = Price(coin_id, currency, value)
        return result

    async def top10(self, currency: str = "usd") -> tuple[MarketCoin, ...]:
        rows = await self._client.markets(currency=self._currency(currency), per_page=10, page=1)
        if not rows:
            raise MarketDataError("CoinGecko markets are empty")
        return tuple(_market_coin(row) for row in rows[:10])

    async def global_overview(self, currency: str = "usd") -> GlobalOverview:
        currency = self._currency(currency)
        data = await self._client.global_market()
        if not isinstance(data, dict) or not data:
            raise MarketDataError("CoinGecko global data is empty")
        cap, volume, dominance = (data.get(k) for k in ("total_market_cap", "total_volume", "market_cap_percentage"))
        return GlobalOverview(
            currency, _number(cap.get(currency)) if isinstance(cap, dict) else None,
            _number(volume.get(currency)) if isinstance(volume, dict) else None,
            _number(dominance.get("btc")) if isinstance(dominance, dict) else None,
            _number(dominance.get("eth")) if isinstance(dominance, dict) else None,
            _integer(data.get("active_cryptocurrencies")),
            _number(data.get("market_cap_change_percentage_24h_usd")),
        )

    async def coin_analysis(self, coin_id: str, currency: str = "usd", history_days: int = 30) -> CoinAnalysis:
        currency = self._currency(currency)
        if not coin_id:
            raise ValueError("CoinGecko ID is required")
        if history_days not in (1, 7, 30, 90):
            raise ValueError("history_days must be 1, 7, 30, or 90")
        rows = await self._client.markets(currency=currency, per_page=1, page=1, ids=[coin_id])
        row = next((r for r in rows if isinstance(r, dict) and r.get("id") == coin_id), None)
        if row is None:
            raise UnknownCoinError(f"CoinGecko ID not found in fetched markets: {coin_id}")
        coin = _market_coin(row)
        chart = await self._client.market_chart(coin_id, currency=currency, days=history_days)
        points = _history(chart)
        updated = row.get("last_updated")
        try:
            last_updated = datetime.fromisoformat(updated.replace("Z", "+00:00")) if isinstance(updated, str) else None
        except ValueError:
            last_updated = None
        return CoinAnalysis(
            coin, coin.price, coin.market_cap, coin.volume_24h, coin.change_24h,
            _number(row.get("high_24h")), _number(row.get("low_24h")),
            _historical_change(points, 7) if history_days >= 7 else None,
            _historical_change(points, 30) if history_days >= 30 else None,
            history_days, points, last_updated,
        )
