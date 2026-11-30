"""Optional Redis job queue integration for horizontal scaling on Hetzner VPS.

When REDIS_URL is configured, jobs can be enqueued via Redis; otherwise the bot
automatically falls back to the in-process DualQueueSystem.
"""

from __future__ import annotations

import logging
from typing import Any

from config import Config

logger = logging.getLogger("ResyncBot.worker")


def is_redis_enabled() -> bool:
    return bool(getattr(Config, "REDIS_URL", ""))


async def ping_redis() -> bool:
    """Check Redis connectivity if REDIS_URL is configured."""
    if not is_redis_enabled():
        return False
    try:
        from redis.asyncio import from_url

        client = from_url(Config.REDIS_URL)
        try:
            return bool(await client.ping())
        finally:
            await client.aclose()
    except Exception as e:
        logger.warning("Redis ping failed: %s", e)
        return False


async def enqueue_job(queue_name: str, payload: dict[str, Any]) -> bool:
    """Push a JSON job payload onto a Redis list queue."""
    if not is_redis_enabled():
        return False
    import json

    from redis.asyncio import from_url

    client = from_url(Config.REDIS_URL)
    try:
        await client.rpush(queue_name, json.dumps(payload))
        return True
    finally:
        await client.aclose()
