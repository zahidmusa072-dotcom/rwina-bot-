"""Herbruikbare bevestigingsprompt met ✅ Bevestigen / ✖️ Annuleren knoppen en een harde deadline."""
import asyncio
import time

import discord
from discord.ext import commands

from .utils import embed, err

COLOR_PENDING = 0xF0B232
COLOR_DONE = 0x57F287
COLOR_CANCEL = 0x80848E


class ConfirmView(discord.ui.View):
    def __init__(self, author_id: int):
        # Geen ingebouwde timeout: de deadline bewaakt confirm() zelf, zodat klikken hem niet verlengt.
        super().__init__(timeout=None)
        self.author_id = author_id
        self.value: bool | None = None
        self.closed = False  # True zodra de deadline voorbij is of er gekozen is
        self.done = asyncio.Event()

    def disable_all(self):
        for item in self.children:
            item.disabled = True

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                embed=err("Alleen degene die het command gebruikte kan dit bevestigen."), ephemeral=True
            )
            return False
        return True

    async def _choose(self, interaction: discord.Interaction, value: bool):
        if self.closed:  # klik kwam net na de deadline binnen
            return await interaction.response.send_message(embed=err("Te laat, deze bevestiging is verlopen."), ephemeral=True)
        self.closed = True
        self.value = value
        self.disable_all()
        e = embed("✅ Bevestigd.", color=COLOR_DONE) if value else embed("✖️ Geannuleerd.", color=COLOR_CANCEL)
        self.done.set()
        try:
            await interaction.response.edit_message(embed=e, view=self)
        except discord.HTTPException:
            pass

    @discord.ui.button(label="Bevestigen", emoji="✅", style=discord.ButtonStyle.success)
    async def yes(self, interaction: discord.Interaction, _):
        await self._choose(interaction, True)

    @discord.ui.button(label="Annuleren", emoji="✖️", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, _):
        await self._choose(interaction, False)


async def confirm(ctx: commands.Context, text: str, seconds: int = 10, *, delete: bool = False) -> bool:
    """Vraag de command-gebruiker om bevestiging. True = bevestigd, False = geannuleerd/verlopen.

    delete=True verwijdert de prompt na bevestiging (handig bij purge, zodat hij niet meetelt).
    """
    deadline = time.time() + seconds
    view = ConfirmView(ctx.author.id)
    e = embed(f"{text}\n\nVerloopt <t:{int(deadline)}:R>.", title="⚠️ Bevestigen?", color=COLOR_PENDING)
    try:
        msg = await ctx.send(embed=e, view=view)
    except discord.HTTPException:
        view.stop()
        return False
    try:
        await asyncio.wait_for(view.done.wait(), timeout=max(0.0, deadline - time.time()))
    except asyncio.TimeoutError:
        pass
    finally:
        view.stop()
    if not view.closed:  # deadline verstreken zonder keuze
        view.closed = True
        view.value = False
        view.disable_all()
        try:
            await msg.edit(embed=embed("⌛ Verlopen, actie geannuleerd.", color=COLOR_CANCEL), view=view)
        except discord.HTTPException:
            pass
        return False
    if view.value and delete:
        try:
            await msg.delete()
        except discord.HTTPException:
            pass
    return bool(view.value)
