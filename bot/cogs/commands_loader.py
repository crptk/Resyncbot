"""Cog extension that registers all ResyncBot slash command modules."""

from __future__ import annotations

import logging

from discord import app_commands
from discord.ext import commands

from bot.commands.admin_commands import setup_admin_commands
from bot.commands.autoresyncmedia import setup_autoresyncmedia
from bot.commands.autoresyncmp3 import setup_autoresyncmp3
from bot.commands.autoresyncmp4 import setup_autoresyncmp4
from bot.commands.downloadaudio import setup_downloadaudio
from bot.commands.downloadvideo import setup_downloadvideo
from bot.commands.info import setup_guide, setup_info
from bot.commands.invite import setup_invite
from bot.commands.loopaudio import setup_loopaudio
from bot.commands.premium_commands import setup_limits_command, setup_premium_commands
from bot.commands.resyncmedia import setup_resyncmedia
from bot.commands.resyncmp3 import setup_resyncmp3
from bot.commands.resyncmp4 import setup_resyncmp4
from bot.commands.resyncrandomfile import setup_resyncrandomfile
from bot.commands.resyncrandommedia import setup_resyncrandommedia
from bot.commands.supported import setup_supported
from bot.commands.vote import setup_vote_command
from config import Config

logger = logging.getLogger("ResyncBot")


class CommandsLoaderCog(commands.Cog):
    """Registers all slash commands onto the bot tree."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._register_all()

    def _register_all(self) -> None:
        for setup_fn in (
            setup_resyncmedia,
            setup_resyncmp3,
            setup_resyncmp4,
            setup_admin_commands,
            setup_info,
            setup_guide,
            setup_invite,
            setup_resyncrandomfile,
            setup_resyncrandommedia,
            setup_autoresyncmp3,
            setup_autoresyncmp4,
            setup_autoresyncmedia,
            setup_loopaudio,
            setup_limits_command,
            setup_downloadaudio,
            setup_downloadvideo,
            setup_vote_command,
            setup_supported,
        ):
            setup_fn(self.bot)

        if Config.PREMIUM_ENABLED:
            setup_premium_commands(self.bot)

        self._enable_user_installs()
        logger.info("Registered slash command modules via CommandsLoaderCog")

    def _enable_user_installs(self) -> None:
        """Enable discord.py 2.7 User-Installable Apps on all non-admin commands."""
        admin_names = {
            "clearusage",
            "viewusage",
            "clearallusage",
            "setpremium",
            "adminrefresh",
            "admindelete",
            "performance",
            "queuestats",
            "servers",
            "cookieupdate",
            "shout_recent",
        }
        installs = app_commands.AppInstallationType(guild=True, user=True)
        contexts = app_commands.AppCommandContext(guild=True, dm_channel=True, private_channel=True)

        for cmd in self.bot.tree.get_commands():
            if cmd.name in admin_names:
                continue
            cmd.allowed_installs = installs
            cmd.allowed_contexts = contexts


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CommandsLoaderCog(bot))
