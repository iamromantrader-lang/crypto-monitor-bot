import httpx
import pytest

from crypto_monitor_bot.clients.coingecko import (
    CoinGeckoClient, CoinGeckoHTTPError, CoinGeckoNetworkError,
    CoinGeckoRateLimitError, CoinGeckoResponseError,
)


@pytest.mark.asyncio
async def test_endpoints_and_auth():
    seen = []

    def reply(request):
        seen.append(request)
        assert request.headers["x-cg-demo-api-key"] == "test-secret"
        path = request.url.path
        if path.endswith("/ping"):
            return httpx.Response(200, json={"gecko_says": "ok"})
        if path.endswith("/simple/price"):
            return httpx.Response(200, json={"bitcoin": {"usd": 1, "rub": 2}})
        if path.endswith("/coins/markets"):
            return httpx.Response(200, json=[{"id": "bitcoin"}])
        if path.endswith("/global"):
            return httpx.Response(200, json={"data": {"markets": 1}})
        return httpx.Response(200, json={"prices": [], "market_caps": [], "total_volumes": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        async with CoinGeckoClient("test-secret", http_client=http) as api:
            assert (await api.ping())["gecko_says"] == "ok"
            assert (await api.simple_price(["bitcoin"], ["usd", "rub"]))["bitcoin"]["rub"] == 2
            assert (await api.markets())[0]["id"] == "bitcoin"
            assert (await api.global_market())["markets"] == 1
            assert (await api.market_chart("bitcoin"))["prices"] == []
        assert not http.is_closed
    assert len(seen) == 5
    assert seen[1].url.params["ids"] == "bitcoin"
    assert seen[1].url.params["vs_currencies"] == "usd,rub"
    assert seen[2].url.params["per_page"] == "10"
    assert seen[4].url.params["days"] == "90"


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body,headers,error", [
    (429, {}, {"Retry-After": "12"}, CoinGeckoRateLimitError),
    (403, {}, {}, CoinGeckoHTTPError),
    (200, "broken", {}, CoinGeckoResponseError),
    (200, [], {}, CoinGeckoResponseError),
])
async def test_errors_hide_credentials(status, body, headers, error):
    response = httpx.Response(status, json=body, headers=headers) if body != "broken" else httpx.Response(200, content=b"broken")
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as http:
        async with CoinGeckoClient("test-secret", http_client=http) as api:
            with pytest.raises(error) as caught:
                await api.ping()
    assert "test-secret" not in str(caught.value)
    if status == 429:
        assert caught.value.retry_after == 12


@pytest.mark.asyncio
async def test_network_error():
    def fail(request):
        raise httpx.ConnectError("private failure", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as http:
        async with CoinGeckoClient("test-secret", http_client=http) as api:
            with pytest.raises(CoinGeckoNetworkError, match="network request failed"):
                await api.ping()
