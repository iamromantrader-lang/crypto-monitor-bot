import asyncio

import httpx
import pytest

from crypto_monitor_bot.clients.coingecko import CoinGeckoClient, CoinGeckoRateLimitError, CoinGeckoBudgetError
from crypto_monitor_bot.clients.governor import RequestBudgetExceeded, RequestGovernor


@pytest.mark.asyncio
async def test_budget_persists_and_counts_retries(tmp_path):
    path = tmp_path / 'budget.sqlite'
    governor = RequestGovernor(path, requests_per_minute=10, daily_budget=2)
    await governor.initialize()
    count = 0

    def reply(_):
        nonlocal count
        count += 1
        return httpx.Response(429, headers={'Retry-After': '0'}) if count == 1 else httpx.Response(200, json={'gecko_says': 'ok'})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        async with CoinGeckoClient('fake-secret', http_client=http, governor=governor, max_retries=1) as api:
            assert (await api.ping())['gecko_says'] == 'ok'
            with pytest.raises(CoinGeckoBudgetError):
                await api.ping()
    restored = RequestGovernor(path, requests_per_minute=10, daily_budget=2)
    await restored.initialize()
    assert await restored.attempts_today() == 2
    with pytest.raises(RequestBudgetExceeded):
        await restored.reserve()
    assert count == 2


@pytest.mark.asyncio
async def test_parallel_limit(tmp_path):
    governor = RequestGovernor(tmp_path / 'parallel.sqlite', max_parallel=1)
    await governor.initialize()
    current = maximum = 0

    async def reply(_):
        nonlocal current, maximum
        current += 1
        maximum = max(maximum, current)
        await asyncio.sleep(0.01)
        current -= 1
        return httpx.Response(200, json={'gecko_says': 'ok'})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        async with CoinGeckoClient('fake-secret', http_client=http, governor=governor) as api:
            await asyncio.gather(*(api.ping() for _ in range(4)))
    assert maximum == 1
    assert await governor.attempts_today() == 4


@pytest.mark.asyncio
async def test_retry_after_is_bounded(tmp_path):
    governor = RequestGovernor(tmp_path / 'limit.sqlite')
    await governor.initialize()
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(429, headers={'Retry-After': '60'})
    )) as http:
        async with CoinGeckoClient('fake-secret', http_client=http, governor=governor, max_retries=1) as api:
            with pytest.raises(CoinGeckoRateLimitError) as caught:
                await api.ping()
    assert caught.value.retry_after == 60
    assert await governor.attempts_today() == 1
