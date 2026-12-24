"""Virtual USD portfolio accounting and market valuation."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
from typing import Protocol

from crypto_monitor_bot.services.market import MarketService, UnknownCoinError


def _decimal(value: object, *, positive: bool) -> Decimal:
    if isinstance(value, bool) or len(str(value)) > 80:
        raise ValueError("Invalid decimal")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("Invalid decimal") from None
    if (not number.is_finite() or len(number.as_tuple().digits) > 38
            or (number != 0 and not -24 <= number.adjusted() <= 24)
            or (number <= 0 if positive else number < 0)):
        raise ValueError("Invalid decimal")
    return number


@dataclass(frozen=True)
class Position:
    coin_id: str
    quantity: Decimal
    average_cost_usd: Decimal | None
    remaining_cost_usd: Decimal
    realized_pnl_usd: Decimal
    market_price: Decimal | None
    market_value: Decimal | None
    unrealized_pnl_usd: Decimal | None
    unrealized_return_percent: Decimal | None
    allocation_percent: Decimal | None


@dataclass(frozen=True)
class Portfolio:
    positions: tuple[Position, ...]
    realized_pnl_usd: Decimal
    total_market_value_usd: Decimal | None
    valuation_complete: bool
    valuation_stale: bool = False
    valuation_age_seconds: float = 0


class TransactionStore(Protocol):
    async def add_transaction(self, user_id: int, coin_id: str, side: str, quantity: Decimal,
                                 price: Decimal, fee: Decimal, occurred_at: datetime): ...
    async def transactions(self, user_id: int, coin_id: str | None = None): ...
    async def add_favorite(self, user_id: int, coin_id: str) -> bool: ...
    async def remove_favorite(self, user_id: int, coin_id: str) -> bool: ...
    async def favorites(self, user_id: int) -> tuple[str, ...]: ...
    async def get_currency(self, user_id: int) -> str: ...
    async def set_currency(self, user_id: int, currency: str) -> None: ...


class PortfolioService:
    def __init__(self, store: TransactionStore, market: MarketService) -> None:
        self.store = store
        self.market = market

    async def buy(self, user_id: int, coin_id: str, quantity: object, price_usd: object,
                  fee: object = 0, occurred_at: datetime | None = None):
        return await self.store.add_transaction(user_id, coin_id, "buy", _decimal(quantity, positive=True),
                                                   _decimal(price_usd, positive=True), _decimal(fee, positive=False),
                                                   occurred_at or datetime.now(timezone.utc))

    async def sell(self, user_id: int, coin_id: str, quantity: object, price_usd: object,
                   fee: object = 0, occurred_at: datetime | None = None):
        return await self.store.add_transaction(user_id, coin_id, "sell", _decimal(quantity, positive=True),
                                                   _decimal(price_usd, positive=True), _decimal(fee, positive=False),
                                                   occurred_at or datetime.now(timezone.utc))

    async def history(self, user_id: int, coin_id: str | None = None):
        return await self.store.transactions(user_id, coin_id)

    async def overview(self, user_id: int) -> Portfolio:
        with localcontext(prec=128):
            return await self._overview_exact(user_id)

    async def _overview_exact(self, user_id: int) -> Portfolio:
        transactions = await self.store.transactions(user_id)
        state: dict[str, tuple[Decimal, Decimal, Decimal]] = {}
        for tx in transactions:
            quantity, cost, realized = state.get(tx.coin_id, (Decimal(0), Decimal(0), Decimal(0)))
            if tx.side == "buy":
                quantity += tx.quantity
                cost += tx.quantity * tx.price + tx.fee
            else:
                sold_cost = cost * tx.quantity / quantity
                quantity -= tx.quantity
                cost = cost - sold_cost if quantity else Decimal(0)
                realized += tx.quantity * tx.price - tx.fee - sold_cost
            state[tx.coin_id] = (quantity, cost, realized)
        active = [coin_id for coin_id, (quantity, _, _) in state.items() if quantity > 0]
        prices = {}
        stale = False
        stale_age = 0.0
        if active:
            from crypto_monitor_bot.services.market import MarketService
            if isinstance(self.market, MarketService):
                quotes = tuple((await self.market.prices_multi(active, ("usd",), allow_stale=True)).values())
            else:
                try:
                    quotes = await self.market.prices(active, "usd")
                except UnknownCoinError:
                    quotes = []
                    for coin_id in active:
                        try:
                            quotes.extend(await self.market.prices([coin_id], "usd"))
                        except UnknownCoinError:
                            continue
            stale = any(getattr(p, "stale", False) for p in quotes)
            stale_age = max((getattr(p, "age_seconds", 0) for p in quotes), default=0)
            prices = {p.coin_id: _decimal(p.value, positive=True) for p in quotes}
        values = {coin_id: state[coin_id][0] * prices[coin_id] for coin_id in active if coin_id in prices}
        complete = len(values) == len(active)
        total = sum(values.values(), Decimal(0)) if complete else None
        positions = []
        for coin_id, (quantity, cost, realized) in state.items():
            if not quantity and not realized:
                continue
            value = values.get(coin_id)
            positions.append(Position(
                coin_id, quantity, cost / quantity if quantity else None, cost, realized,
                prices.get(coin_id), value, value - cost if value is not None else None,
                (value - cost) / cost * 100 if value is not None and cost > 0 else None,
                value / total * 100 if value is not None and total else None,
            ))
        return Portfolio(tuple(positions), sum((x[2] for x in state.values()), Decimal(0)), total, complete, stale, stale_age)

    async def favorite_prices(self, user_id: int, currency: str = "usd"):
        ids = await self.store.favorites(user_id)
        if not ids:
            return ()
        from crypto_monitor_bot.services.market import MarketService
        return (await self.market.prices(ids, currency, allow_stale=True) if isinstance(self.market, MarketService)
                else await self.market.prices(ids, currency))
