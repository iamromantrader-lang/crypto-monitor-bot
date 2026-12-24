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
    alert_check_interval_seconds: float = 300.0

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
        interval = float(os.getenv("ALERT_CHECK_INTERVAL_SECONDS", "300"))
        if interval <= 0:
            raise ValueError("ALERT_CHECK_INTERVAL_SECONDS must be positive")
        return cls(key, timeout, token, os.getenv("DATABASE_PATH", "crypto_monitor_bot.sqlite3"), interval)
