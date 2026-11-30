"""Components V2 (discord.py 2.7) views: result cards, interactive nudge controls, and live progress."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import discord
from discord import ui

NudgeCallback = Callable[[discord.Interaction, int], Awaitable[None]]
RerollCallback = Callable[[discord.Interaction], Awaitable[None]]


def render_progress_bar(percent: int, width: int = 12) -> str:
    """Render a clamped 0-100% Unicode progress bar."""
    clamped = max(0, min(100, int(percent)))
    filled = round((clamped / 100) * width)
    return f"`[{'█' * filled}{'░' * (width - filled)}]` **{clamped}%**"


def build_progress_view(
    stage: str,
    percent: int,
    detail: str | None = None,
    accent_colour: int = 0x5865F2,
) -> ui.LayoutView:
    """Build a Components V2 LayoutView for live job progress."""
    view = ui.LayoutView(timeout=None)
    lines = [f"### {stage}", render_progress_bar(percent)]
    if detail:
        lines.append(f"-# {detail}")

    container = ui.Container(accent_colour=accent_colour)
    container.add_item(ui.TextDisplay("\n".join(lines)))
    view.add_item(container)
    return view


class ResyncResultView(ui.LayoutView):
    """Components V2 result card with owner-gated offset nudge & reroll buttons."""

    def __init__(
        self,
        *,
        owner_id: int,
        title: str,
        summary: str,
        offset_ms: int = 0,
        on_nudge: NudgeCallback | None = None,
        on_reroll: RerollCallback | None = None,
        accent_colour: int = 0x57F287,
        timeout: float | None = 300.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.owner_id = owner_id
        self.offset_ms = offset_ms
        self._on_nudge = on_nudge
        self._on_reroll = on_reroll

        container = ui.Container(accent_colour=accent_colour)
        container.add_item(ui.TextDisplay(f"### {title}\n{summary}"))
        container.add_item(ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))

        buttons: list[ui.Button] = []

        if on_nudge is not None:
            btn_minus = ui.Button(
                style=discord.ButtonStyle.secondary,
                label="-100ms",
                custom_id="resync:nudge:-100",
            )
            btn_minus.callback = self._make_nudge_handler(-100)
            buttons.append(btn_minus)

            btn_plus = ui.Button(
                style=discord.ButtonStyle.secondary,
                label="+100ms",
                custom_id="resync:nudge:+100",
            )
            btn_plus.callback = self._make_nudge_handler(100)
            buttons.append(btn_plus)

        if on_reroll is not None:
            btn_reroll = ui.Button(
                style=discord.ButtonStyle.primary,
                label="Re-roll",
                custom_id="resync:reroll",
            )
            btn_reroll.callback = self._handle_reroll
            buttons.append(btn_reroll)

        btn_delete = ui.Button(
            style=discord.ButtonStyle.danger,
            label="Delete",
            custom_id="resync:delete",
        )
        btn_delete.callback = self._handle_delete
        buttons.append(btn_delete)

        container.add_item(ui.ActionRow(*buttons))
        self.add_item(container)

    async def _check_owner(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the user who ran this command can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    def _make_nudge_handler(self, delta_ms: int):
        async def _handler(interaction: discord.Interaction) -> None:
            if not await self._check_owner(interaction):
                return
            self.offset_ms += delta_ms
            if self._on_nudge is not None:
                await self._on_nudge(interaction, self.offset_ms)

        return _handler

    async def _handle_reroll(self, interaction: discord.Interaction) -> None:
        if not await self._check_owner(interaction):
            return
        if self._on_reroll is not None:
            await self._on_reroll(interaction)

    async def _handle_delete(self, interaction: discord.Interaction) -> None:
        if not await self._check_owner(interaction):
            return
        await interaction.response.defer()
        if interaction.message is not None:
            await interaction.message.delete()
