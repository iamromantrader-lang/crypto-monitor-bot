"""Local and cloud configuration without embedding credentials."""

import os
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    coingecko_api_key: str
    coingecko_timeout_seconds: float = 10.0
    vk_bot_token: str | None = None
    database_path: str = "crypto_monitor_bot.sqlite3"
    alert_check_interval_seconds: float = 600.0
    api_requests_per_minute: int = 20
    api_daily_budget: int = 500
    api_max_parallel: int = 4
    cache_max_entries: int = 2048
    cache_stale_max_seconds: int = 3600
    api_monthly_budget: int = 8000

    @classmethod
    def from_env(cls, *, require_vk_token: bool = False) -> "Settings":
        load_dotenv()
        token = os.getenv("VK_BOT_TOKEN") or None
        if require_vk_token and not token:
            raise ValueError("VK_BOT_TOKEN is required to start the VK bot")
        key = os.getenv("COINGECKO_API_KEY", "")
        if not key:
            raise ValueError("COINGECKO_API_KEY is required")
        timeout = float(os.getenv("COINGECKO_TIMEOUT_SECONDS", "10"))
        if timeout <= 0:
            raise ValueError("COINGECKO_TIMEOUT_SECONDS must be positive")
        interval = float(os.getenv("ALERT_CHECK_INTERVAL_SECONDS", "600"))
        if interval <= 0:
            raise ValueError("ALERT_CHECK_INTERVAL_SECONDS must be positive")
        limits = [int(os.getenv(name, default)) for name, default in (
            ("API_REQUESTS_PER_MINUTE", "20"), ("API_DAILY_BUDGET", "500"),
            ("API_MAX_PARALLEL", "4"), ("CACHE_MAX_ENTRIES", "2048"),
            ("CACHE_STALE_MAX_SECONDS", "3600"),
            ("API_MONTHLY_BUDGET", "8000"),
        )]
        if any(value <= 0 for value in limits):
            raise ValueError("API and cache limits must be positive")
        return cls(key, timeout, token, os.getenv("DATABASE_PATH", "crypto_monitor_bot.sqlite3"), interval, *limits)
