from __future__ import annotations

import discord
from discord.ext import commands

from bot.ui.views import ResyncResultView, build_progress_view, render_progress_bar


def test_render_progress_bar_clamps_bounds() -> None:
    assert "0%" in render_progress_bar(-20)
    assert "50%" in render_progress_bar(50)
    assert "100%" in render_progress_bar(150)


async def test_components_v2_progress_and_result_views() -> None:
    progress_view = build_progress_view("Resyncing audio", 65, detail="FFmpeg pass 1")
    assert isinstance(progress_view, discord.ui.LayoutView)

    async def dummy_nudge(_interaction: discord.Interaction, _offset: int) -> None:
        return None

    async def dummy_reroll(_interaction: discord.Interaction) -> None:
        return None

    result_view = ResyncResultView(
        owner_id=42,
        title="Resync Complete",
        summary="Track: Demo Song (128 BPM)",
        on_nudge=dummy_nudge,
        on_reroll=dummy_reroll,
    )
    assert isinstance(result_view, discord.ui.LayoutView)
    assert result_view.owner_id == 42


async def test_user_installs_enabled_on_non_admin_commands() -> None:
    bot = commands.Bot(command_prefix="/", intents=discord.Intents.default())

    @bot.tree.command(name="resyncmp4", description="Resync video")
    async def resyncmp4(interaction: discord.Interaction) -> None:
        pass

    @bot.tree.command(name="clearusage", description="Admin command")
    async def clearusage(interaction: discord.Interaction) -> None:
        pass

    from bot.cogs.commands_loader import CommandsLoaderCog

    cog = object.__new__(CommandsLoaderCog)
    cog.bot = bot
    cog._enable_user_installs()

    user_cmd = bot.tree.get_command("resyncmp4")
    admin_cmd = bot.tree.get_command("clearusage")

    assert user_cmd is not None
    assert user_cmd.allowed_installs is not None
    assert user_cmd.allowed_installs.guild is True
    assert user_cmd.allowed_installs.user is True
    assert user_cmd.allowed_contexts is not None
    assert user_cmd.allowed_contexts.guild is True
    assert user_cmd.allowed_contexts.dm_channel is True
    assert user_cmd.allowed_contexts.private_channel is True
    assert admin_cmd is not None
    assert admin_cmd.allowed_installs is None
