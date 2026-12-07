"""Discord bot subclass with Cog extension loading and clean lifecycle."""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from backend.db import close_pool
from backend.resync_queue import start_worker_pool

logger = logging.getLogger("ResyncBot")


class ResyncBot(commands.Bot):
    """Main ResyncBot Discord client."""

    def __init__(self) -> None:
        intents = discord.Intents.default()
        super().__init__(command_prefix="/", intents=intents)
        self.config: dict[str, str] = {
            "version": "2.0.0",
            "creator": "Crptk",
        }

    async def setup_hook(self) -> None:
        await self.load_extension("bot.cogs.commands_loader")
        await start_worker_pool()
        logger.info("ResyncBot setup_hook completed")

    async def close(self) -> None:
        close_pool()
        await super().close()


bot = ResyncBot()
