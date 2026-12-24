"""VK Long Poll entry point. Importing this module performs no I/O."""

import asyncio
import json
from typing import Any

from vkbottle import Bot

from crypto_monitor_bot.clients.coingecko import CoinGeckoClient
from crypto_monitor_bot.clients.governor import RequestGovernor
from crypto_monitor_bot.cache import MarketCache
from crypto_monitor_bot.config import Settings
from crypto_monitor_bot.bot.formatting import split_message
from crypto_monitor_bot.services.market import MarketService
from crypto_monitor_bot.services.portfolio import PortfolioService
from crypto_monitor_bot.services.alerts import AlertService, AlertWorker
from crypto_monitor_bot.storage.database import Database
from crypto_monitor_bot.storage.repositories import Repository


def _payload(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
            return decoded if isinstance(decoded, dict) else None
        except ValueError:
            return None
    return None


def create_bot(controller: Any, token: str) -> Bot:
    """Register a VK handler without opening a network connection."""
    if not token:
        raise ValueError("VK_BOT_TOKEN is required to start the VK bot")
    bot = Bot(token)

    @bot.on.message()
    async def on_message(message):
        user_id = message.from_id
        if not isinstance(user_id, int) or user_id <= 0:
            return
        reply = await controller.handle(
            user_id=user_id,
            text=message.text or "",
            payload=_payload(message.payload),
            event_id=str(message.id) if message.id is not None else None,
            is_private=message.peer_id == user_id,
        )
        if reply is not None and reply.text and message.peer_id == user_id:
            parts = split_message(reply.text)
            for index, part in enumerate(parts):
                await message.answer(part, keyboard=reply.keyboard if index == len(parts) - 1 else None)

    return bot


class VKAlertSender:
    def __init__(self, bot: Bot):
        self.bot = bot

    async def send(self, user_id: int, text: str, random_id: int) -> None:
        await self.bot.api.messages.send(user_id=user_id, message=text, random_id=random_id)


async def run() -> None:
    """Build dependencies, then run VKBottle Long Poll until shutdown."""
    settings = Settings.from_env(require_vk_token=True)
    database = Database(settings.database_path)
    await database.initialize()
    repository = Repository(database)
    governor = RequestGovernor(settings.database_path, requests_per_minute=settings.api_requests_per_minute,
                               daily_budget=settings.api_daily_budget, monthly_budget=settings.api_monthly_budget,
                               max_parallel=settings.api_max_parallel)
    await governor.initialize()
    cache = MarketCache(max_size=settings.cache_max_entries, stale_max_age=settings.cache_stale_max_seconds)
    async with CoinGeckoClient(settings.coingecko_api_key, timeout=settings.coingecko_timeout_seconds,
                               governor=governor, max_retries=1) as api:
        market = MarketService(api, cache=cache)
        portfolio = PortfolioService(repository, market)
        from crypto_monitor_bot.bot.controller import BotController

        alerts = AlertService(repository, market)
        controller = BotController(market, portfolio, repository, alerts)
        bot = create_bot(controller, settings.vk_bot_token)
        alerts.sender = VKAlertSender(bot)
        worker = AlertWorker(alerts, settings.alert_check_interval_seconds)
        worker.start()
        try:
            await bot.run_polling()
        finally:
            await worker.stop()
            await bot.api.http_client.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
