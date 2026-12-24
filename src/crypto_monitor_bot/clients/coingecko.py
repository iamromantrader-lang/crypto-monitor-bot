"""Asynchronous CoinGecko Demo API client."""

from collections.abc import Mapping, Sequence
import asyncio
import logging
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote

import httpx

from .governor import RequestGovernor, RequestBudgetExceeded

logger = logging.getLogger(__name__)


class CoinGeckoError(Exception):
    """Base API error. Messages never include request headers or URLs."""


class CoinGeckoBudgetError(CoinGeckoError):
    """Local application request budget exhausted."""


class CoinGeckoHTTPError(CoinGeckoError):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"CoinGecko HTTP {status_code}")


class CoinGeckoRateLimitError(CoinGeckoHTTPError):
    def __init__(self, retry_after: float | None):
        self.retry_after = retry_after
        super().__init__(429)


class CoinGeckoNetworkError(CoinGeckoError):
    pass


class CoinGeckoResponseError(CoinGeckoError):
    pass


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            return max(0.0, (date - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


class CoinGeckoClient:
    BASE_URL = "https://api.coingecko.com"

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = 10.0,
        http_client: httpx.AsyncClient | None = None,
        governor: RequestGovernor | None = None,
        max_retries: int = 0,
    ) -> None:
        if not api_key:
            raise ValueError("CoinGecko API key is required")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self._http = http_client or httpx.AsyncClient(base_url=self.BASE_URL, timeout=timeout)
        self._owns_http = http_client is None
        if max_retries < 0 or max_retries > 3:
            raise ValueError("max_retries must be between 0 and 3")
        self._api_key = api_key
        self._governor = governor
        self._max_retries = max_retries

    async def __aenter__(self) -> "CoinGeckoClient":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def _get(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        for attempt in range(self._max_retries + 1):
            try:
                if self._governor is None:
                    response = await self._http.get(
                        self.BASE_URL + path, params=params,
                        headers={"x-cg-demo-api-key": self._api_key},
                    )
                else:
                    async with self._governor.slot():
                        response = await self._http.get(
                            self.BASE_URL + path, params=params,
                            headers={"x-cg-demo-api-key": self._api_key},
                        )
            except RequestBudgetExceeded:
                raise CoinGeckoBudgetError("Local CoinGecko request budget reached") from None
            except httpx.RequestError:
                if attempt < self._max_retries:
                    await asyncio.sleep(min(2 ** attempt, 4))
                    continue
                raise CoinGeckoNetworkError("CoinGecko network request failed") from None
            if response.status_code == 429:
                delay = _retry_after(response.headers.get("Retry-After"))
                logger.warning("coingecko_rate_limited")
                if attempt < self._max_retries and delay is not None and delay <= 5:
                    await asyncio.sleep(delay)
                    continue
                raise CoinGeckoRateLimitError(delay)
            if response.status_code in (500, 502, 503, 504) and attempt < self._max_retries:
                await asyncio.sleep(min(2 ** attempt, 4))
                continue
            if response.is_error:
                raise CoinGeckoHTTPError(response.status_code)
            break
        try:
            data = response.json()
        except ValueError:
            raise CoinGeckoResponseError("CoinGecko returned invalid JSON") from None
        if not isinstance(data, (dict, list)):
            raise CoinGeckoResponseError("CoinGecko returned an unexpected response")
        return data

    async def ping(self) -> dict[str, Any]:
        data = await self._get("/api/v3/ping")
        if not isinstance(data, dict) or not isinstance(data.get("gecko_says"), str):
            raise CoinGeckoResponseError("CoinGecko ping response is invalid")
        return data

    async def simple_price(self, ids: Sequence[str], vs_currencies: Sequence[str]) -> dict[str, Any]:
        if not ids or not vs_currencies:
            raise ValueError("ids and vs_currencies must be nonempty")
        data = await self._get("/api/v3/simple/price", {"ids": ",".join(ids), "vs_currencies": ",".join(vs_currencies)})
        if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
            raise CoinGeckoResponseError("CoinGecko price response is invalid")
        return data

    async def markets(self, *, currency: str = "usd", per_page: int = 10, page: int = 1, ids: Sequence[str] | None = None) -> list[dict[str, Any]]:
        if not 1 <= per_page <= 250 or page < 1:
            raise ValueError("invalid market page")
        params = {
            "vs_currency": currency, "order": "market_cap_desc", "per_page": per_page,
            "page": page, "sparkline": "false",
        }
        if ids is not None:
            if not ids:
                raise ValueError("ids must be nonempty")
            params["ids"] = ",".join(ids)
        data = await self._get("/api/v3/coins/markets", params)
        if not isinstance(data, list) or not all(isinstance(v, dict) for v in data):
            raise CoinGeckoResponseError("CoinGecko markets response is invalid")
        return data

    async def global_market(self) -> dict[str, Any]:
        data = await self._get("/api/v3/global")
        if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
            raise CoinGeckoResponseError("CoinGecko global response is invalid")
        return data["data"]

    async def market_chart(self, coin_id: str, *, currency: str = "usd", days: int = 90) -> dict[str, Any]:
        if not coin_id or days < 1:
            raise ValueError("coin_id and days must be positive/nonempty")
        data = await self._get(f"/api/v3/coins/{quote(coin_id, safe='')}/market_chart", {
            "vs_currency": currency, "days": days,
        })
        if not isinstance(data, dict) or not all(isinstance(data.get(k), list) for k in ("prices", "market_caps", "total_volumes")):
            raise CoinGeckoResponseError("CoinGecko chart response is invalid")
        return data
