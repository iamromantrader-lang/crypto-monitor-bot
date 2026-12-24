"""Local and cloud configuration without embedding credentials."""

import os
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    coingecko_api_key: str
    coingecko_timeout_seconds: float = 10.0

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        key = os.getenv("COINGECKO_API_KEY", "")
        if not key:
            raise ValueError("COINGECKO_API_KEY is required")
        timeout = float(os.getenv("COINGECKO_TIMEOUT_SECONDS", "10"))
        if timeout <= 0:
            raise ValueError("COINGECKO_TIMEOUT_SECONDS must be positive")
        return cls(key, timeout)
