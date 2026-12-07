import asyncio
import logging

import discord

from bot.server_manager import server_manager
from bot.utils import auto_refresh_premium_cache, auto_refresh_server_list

logger = logging.getLogger("ResyncBot")


def register_event_handlers(bot: discord.Client) -> None:
    """Register core Discord event handlers for the bot."""
    initialized = False

    @bot.event
    async def on_ready() -> None:
        nonlocal initialized
        logger.info("Logged in as %s (ID: %s)", bot.user, bot.user.id)

        if not initialized:
            initialized = True
            asyncio.create_task(auto_refresh_premium_cache())
            asyncio.create_task(auto_refresh_server_list())
            synced = await bot.tree.sync()
            if synced:
                logger.info("Synced %d slash commands", len(synced))

        await asyncio.to_thread(server_manager.save_guild_objects, bot.guilds)
        logger.info("Backfilled %d servers into DB", len(bot.guilds))

    @bot.event
    async def on_guild_join(guild: discord.Guild) -> None:
        await asyncio.to_thread(server_manager.add_server, guild)
        logger.info("+ Joined server: %s (%s)", guild.name, guild.id)

    @bot.event
    async def on_guild_remove(guild: discord.Guild) -> None:
        await asyncio.to_thread(server_manager.remove_server, guild)
        logger.info("- Left server: %s (%s)", guild.name, guild.id)
