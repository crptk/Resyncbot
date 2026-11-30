from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_ROOT = Path(__file__).resolve().parent


class Settings(BaseSettings):
    """Centralized, validated configuration loaded from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Paths
    PROJECT_ROOT: ClassVar[str] = str(_ROOT)
    DATA_DIR: str = str(_ROOT / "data")
    COOKIE_FILE: str = Field(default=str(_ROOT / "data" / "cookies.txt"))
    SERVER_LIST_FILE: str = str(_ROOT / "data" / "servers.json")

    # Discord
    DISCORD_BOT_TOKEN: str = ""
    BOT_OWNER_ID: int = 0
    LOG_CHANNEL_ID: int = 0
    UPDATE_CHANNEL_ID: int = 0

    # API
    RESYNC_API_BASE: str = "http://localhost:8000"
    RESYNC_API_SECRET: str = ""
    ADMIN_TOKEN: str = ""
    DEMO_ENABLED: bool = False

    # External services
    DATABASE_URL: str = ""
    REDIS_URL: str = ""
    SPOTIFY_CLIENT_ID: str = ""
    SPOTIFY_CLIENT_SECRET: str = ""
    STRIPE_WEBHOOK_SECRET: str = ""
    STRIPE_PUBLIC_API_KEY: str = ""
    STRIPE_SECRET_API_KEY: str = ""
    TOPGG_TOKEN: str = ""
    TOPGG_WEBHOOK_SECRET: str = ""
    TOPGG_BOT_ID: str = ""

    # Processing limits
    MAX_FILE_SIZE: int = 100 * 1024 * 1024  # 100MB
    MAX_DURATION: int = 60  # seconds
    NUM_WORKERS: int = 3
    PROGRESS_UPDATE_INTERVAL: int = 5  # seconds
    MAX_DOWNLOAD_DURATION: int = 300  # 5 mins
    MAX_VIDEO_DURATION: int = 300  # 5 mins
    MAX_DOWNLOAD_VIDEO_DURATION: int = 600  # 10 mins

    # Pricing / Limits
    MONTHLY_PREMIUM_PRICE: int = 3
    YEARLY_PREMIUM_PRICE: int = 15
    LIFETIME_PREMIUM_PRICE: int = 25
    RANDOM_LIMITS: int = 8
    AUTO_LIMITS: int = 4
    COOLDOWN: int = 0

    # Feature flags
    DEBUG_MODE: bool = False
    PREMIUM_ENABLED: bool = False
    SHOW_PROMO: bool = False
    PROMO_MESSAGE: str = (
        "Resyncbot is currently testing media links (instagram, youtube). Try them out!"
    )

    INVALID_LINK_MESSAGES: ClassVar[dict[str, str]] = {
        "youtube.com": "YouTube links are no longer supported. To see supported links, use /supported",
        "youtu.be": "YouTube links are no longer supported. To see supported links, use /supported",
        "instagram.com": "Instagram links are no longer supported. To see supported links, use /supported",
        "tiktok.com": "TikTok links are no longer supported. To see supported links, use /supported",
        "facebook.com": "Facebook links are no longer supported. To see supported links, use /supported",
        "x.com": "X (Twitter) links are no longer supported. To see supported links, use /supported",
        "twitter.com": "Twitter links are no longer supported. To see supported links, use /supported",
    }

    def validate_bot(self) -> bool:
        """Validate required configuration for running the Discord bot."""
        if not self.DISCORD_BOT_TOKEN:
            raise OSError("DISCORD_BOT_TOKEN is required")
        return True

    def validate(self) -> bool:
        return self.validate_bot()


settings = Settings()
Config = settings
