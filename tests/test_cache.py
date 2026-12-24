import asyncio

import pytest

from crypto_monitor_bot.cache import MarketCache
from crypto_monitor_bot.services.market import MarketService
from crypto_monitor_bot.clients.coingecko import CoinGeckoNetworkError


class FakeClient:
    def __init__(self):
        self.calls = []
        self.error = None

    async def simple_price(self, ids, vs_currencies):
        self.calls.append((tuple(ids), tuple(vs_currencies)))
        if self.error:
            raise self.error
        await asyncio.sleep(0)
        return {coin: {currency: 1.5 for currency in vs_currencies} for coin in ids}


@pytest.mark.asyncio
async def test_batch_cache_ttl_stale_and_currency():
    now = [0.0]
    cache = MarketCache(clock=lambda: now[0], stale_max_age=300)
    client = FakeClient()
    market = MarketService(client, cache)
    assert len(await market.prices(['bitcoin', 'ethereum'])) == 2
    assert client.calls == [(('bitcoin', 'ethereum'), ('usd',))]
    assert not (await market.prices(['bitcoin']))[0].stale
    assert len(client.calls) == 1
    await market.prices(['bitcoin'], 'rub')
    assert len(client.calls) == 2
    now[0] = 121
    client.error = CoinGeckoNetworkError('network')
    stale = (await market.prices(['bitcoin'], allow_stale=True))[0]
    assert stale.stale and stale.age_seconds == 121
    with pytest.raises(CoinGeckoNetworkError):
        await market.prices(['bitcoin'])
    now[0] = 301
    with pytest.raises(CoinGeckoNetworkError):
        await market.prices(['bitcoin'], allow_stale=True)


@pytest.mark.asyncio
async def test_singleflight_and_cancel():
    cache = MarketCache()
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def load():
        calls.append(1)
        started.set()
        await release.wait()
        return 'ready'

    first = asyncio.create_task(cache.get_or_load('x', 30, load))
    await started.wait()
    second = asyncio.create_task(cache.get_or_load('x', 30, load))
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    assert (await second).value == 'ready'
    assert len(calls) == 1
    assert len(cache._flights) == 0


def test_cache_bound():
    cache = MarketCache(max_size=2)
    cache.put('a', 1, 10)
    cache.put('b', 2, 10)
    cache.put('c', 3, 10)
    assert cache.peek('a') is None
    assert len(cache._data) == 2
