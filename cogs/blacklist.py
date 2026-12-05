"""/blacklist: mensen permanent uit de server houden.

- hardban: verbannen + op de blacklist. Haalt iemand de ban weg (ook een admin), dan bant de bot opnieuw.
- softban: verbannen + direct unbannen, zodat hun berichten van de laatste 7 dagen weg zijn. Komen ze
  terug, dan worden ze automatisch opnieuw gesoftband (eruit + berichten weg) zolang ze op de blacklist staan.

Over "IP ban": een bot kan geen IP-adressen zien; dat kan alleen Discord zelf. Een gewone Discord ban blokkeert
intern ook al nieuwe accounts van dezelfde persoon (ban-ontwijking). De hardban zorgt er daarnaast voor dat de
ban niet per ongeluk of door een andere admin kan worden opgeheven.
"""
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from core.utils import can_act_on, embed, err, now, ok

MODES = {"hardban": "🔨 Hardban", "softban": "🧹 Softban"}


class Blacklist(commands.Cog):
    """Blacklist met hardban en softban."""

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await self.bot.db.execute(
            "CREATE TABLE IF NOT EXISTS blacklist (guild_id INTEGER, user_id INTEGER, mode TEXT, reason TEXT, "
            "moderator_id INTEGER, created_at INTEGER, PRIMARY KEY (guild_id, user_id))"
        )

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        mod = self.bot.get_cog("Moderation")
        return await mod.cog_check(ctx) if mod else True  # rol limieten (ban) gelden hier ook

    async def entry(self, guild_id: int, user_id: int):
        return await self.bot.db.fetchone("SELECT * FROM blacklist WHERE guild_id=? AND user_id=?", guild_id, user_id)

    async def log(self, guild: discord.Guild, action: str, user, moderator, reason: str | None):
        mod = self.bot.get_cog("Moderation")
        if mod:
            await mod.modlog(guild, action, user, moderator, reason)

    async def punish(self, guild: discord.Guild, user: discord.abc.Snowflake, mode: str, reason: str):
        if mode == "softban":
            await guild.ban(user, reason=reason, delete_message_seconds=7 * 86400)
            await guild.unban(user, reason="softban (blacklist)")
        else:
            await guild.ban(user, reason=reason, delete_message_seconds=86400)

    # ---------------- commands (werken als /blacklist én ,blacklist) ----------------
    @commands.hybrid_group(name="blacklist", aliases=["bl"], fallback="list", invoke_without_command=True)
    @commands.has_permissions(ban_members=True)
    @app_commands.default_permissions(ban_members=True)
    @app_commands.guild_only()
    async def blacklist(self, ctx):
        """Bekijk de blacklist."""
        rows = await self.bot.db.fetchall(
            "SELECT * FROM blacklist WHERE guild_id=? ORDER BY created_at DESC LIMIT 25", ctx.guild.id
        )
        lines = [
            f"{MODES.get(r['mode'], r['mode'])} • <@{r['user_id']}> (`{r['user_id']}`) • <t:{r['created_at']}:d>"
            + (f"\n-# {r['reason'][:80]}" if r["reason"] else "")
            for r in rows
        ]
        e = embed("\n".join(lines) or "De blacklist is leeg.", title="⛔ Blacklist")
        p = ctx.clean_prefix if ctx.interaction is None else "/"
        e.set_footer(text=f"{p}blacklist add <user> hardban|softban [reden] • {p}blacklist remove <user>")
        await ctx.send(embed=e)

    @blacklist.command(name="add")
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    @app_commands.describe(user="Wie (mag ook iemand zijn die niet in de server zit, via ID)",
                           mode="hardban = blijft verbannen • softban = eruit + berichten weg",
                           reason="Reden")
    async def bl_add(self, ctx, user: discord.User, mode: Optional[Literal["hardban", "softban"]] = None, *, reason: str = None):
        """Zet iemand op de blacklist (hardban of softban)."""
        mode = mode or "hardban"
        await ctx.defer()
        member = ctx.guild.get_member(user.id)
        if user.id in (ctx.author.id, ctx.guild.me.id, ctx.guild.owner_id):
            return await ctx.send(embed=err("Dat kan niet bij deze gebruiker."))
        if member and (not can_act_on(ctx.author, member) or member.top_role >= ctx.guild.me.top_role):
            return await ctx.send(embed=err("Deze gebruiker heeft een gelijke of hogere rol dan jij of ik."))
        full = f"{MODES[mode]} door {ctx.author}: {reason or 'geen reden'}"
        await self.bot.db.execute(
            "INSERT OR REPLACE INTO blacklist (guild_id, user_id, mode, reason, moderator_id, created_at) VALUES (?,?,?,?,?,?)",
            ctx.guild.id, user.id, mode, reason, ctx.author.id, now(),
        )
        try:
            await user.send(embed=embed(f"Je staat op de blacklist van **{ctx.guild.name}** ({mode}).\nReden: {reason or 'Geen reden'}"))
        except discord.HTTPException:
            pass
        try:
            await self.punish(ctx.guild, user, mode, full[:512])
        except discord.HTTPException as e:
            return await ctx.send(embed=err(f"Op de blacklist gezet, maar verbannen lukte niet: {e.text or e}"))
        extra = "Wordt opnieuw verbannen als iemand de ban weghaalt." if mode == "hardban" else \
            "Berichten van 7 dagen zijn weg; komt diegene terug, dan wordt het herhaald."
        await ctx.send(embed=ok(f"**{user}** staat op de blacklist: **{MODES[mode]}**.\n{extra}"))
        await self.log(ctx.guild, f"Blacklist ({mode})", user, ctx.author, reason)

    @blacklist.command(name="remove")
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    @app_commands.describe(user="Wie van de blacklist af moet (ID werkt ook)")
    async def bl_remove(self, ctx, user: discord.User):
        """Haal iemand van de blacklist (en unban bij een hardban)."""
        row = await self.entry(ctx.guild.id, user.id)
        if not row:
            return await ctx.send(embed=err(f"**{user}** staat niet op de blacklist."))
        await self.bot.db.execute("DELETE FROM blacklist WHERE guild_id=? AND user_id=?", ctx.guild.id, user.id)
        if row["mode"] == "hardban":
            try:
                await ctx.guild.unban(user, reason=f"van de blacklist gehaald door {ctx.author}")
            except discord.HTTPException:
                pass
        await ctx.send(embed=ok(f"**{user}** staat niet meer op de blacklist."))
        await self.log(ctx.guild, "Blacklist verwijderd", user, ctx.author, None)

    @commands.command(name="hardban", aliases=["hb"])
    @commands.guild_only()
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def hardban(self, ctx, user: discord.User, *, reason: str = None):
        """Snelkoppeling: ,hardban @user [reden] = /blacklist add mode:hardban"""
        await self.bl_add(ctx, user, "hardban", reason=reason)

    # ---------------- handhaven ----------------
    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.User):
        row = await self.entry(guild.id, user.id)
        if not row or row["mode"] != "hardban":
            return
        try:
            await guild.ban(user, reason="Hardban: staat op de blacklist (ban mag niet weg)")
        except discord.HTTPException:
            return
        await self.log(guild, "Hardban hersteld", user, guild.me, "Iemand haalde de ban weg; opnieuw verbannen.")

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        row = await self.entry(member.guild.id, member.id)
        if not row:
            return
        try:
            await self.punish(member.guild, member, row["mode"], f"Blacklist ({row['mode']}): {row['reason'] or 'geen reden'}"[:512])
        except discord.HTTPException:
            return
        await self.log(member.guild, f"Blacklist ({row['mode']}) bij join", member, member.guild.me, row["reason"])


async def setup(bot):
    await bot.add_cog(Blacklist(bot))
