"""Main entry point for the ResyncBot Discord bot."""

from __future__ import annotations

import asyncio
import logging
import sys
import traceback

import discord

from backend.performance_monitor import start_performance_monitoring
from bot.bot import bot
from bot.events import register_event_handlers
from bot.utils import init_logging, prepare_folders
from config import Config


async def cleanup() -> None:
    """Graceful shutdown for bot and background tasks."""
    logger.info("Cleaning up resources...")
    if not bot.is_closed():
        await bot.close()

    current = asyncio.current_task()
    tasks = [task for task in asyncio.all_tasks() if task is not current and not task.done()]
    if tasks:
        logger.info("Cancelling %d running tasks...", len(tasks))
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def bot_safe_start() -> None:
    """Start the bot with rate-limit retry logic."""
    Config.validate_bot()
    prepare_folders()
    register_event_handlers(bot)
    start_performance_monitoring()

    max_retries = 3
    for attempt in range(max_retries):
        try:
            logger.info("Starting Discord bot...")
            await bot.start(Config.DISCORD_BOT_TOKEN)
            return
        except discord.HTTPException as e:
            if e.status == 429:
                await bot.close()
                cooldown = 60 * (attempt + 1)
                logger.error(
                    "Rate limited. Waiting %ss before retry %d/%d",
                    cooldown,
                    attempt + 1,
                    max_retries,
                )
                await asyncio.sleep(cooldown)
            else:
                logger.error("HTTP Exception: %s", e)
                raise
        except discord.LoginFailure:
            logger.error("Invalid Discord token")
            sys.exit(1)
        except Exception as e:
            logger.error("Unexpected error starting bot: %s", e)
            await cleanup()
            raise

    logger.error("Failed to start bot after %d retries", max_retries)
    sys.exit(1)


logger = init_logging()
logger.setLevel(logging.DEBUG if Config.DEBUG_MODE else logging.INFO)

if __name__ == "__main__":
    try:
        logger.info("Starting ResyncBot v%s", bot.config.get("version", "unknown"))
        asyncio.run(bot_safe_start())
    except KeyboardInterrupt:
        logger.info("Bot shutdown requested by user")
    except Exception:
        logger.error("CRITICAL CRASH:\n%s", traceback.format_exc())
        sys.exit(1)
