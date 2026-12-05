"""Giveaways met 🎉 reactie (zoals in het voorbeeld): start, end, reroll, list."""
import json
import logging
import random

import discord
from discord.ext import commands, tasks

from core.utils import embed, err, now, ok, parse_duration

EMOJI = "🎉"
log = logging.getLogger("giveaways")


def active_embed(prize: str, host: str, ends_at: int, winners: int, required_role: int | None) -> discord.Embed:
    desc = (
        f"React with {EMOJI} to enter!\n\n"
        f"**Ends**: <t:{ends_at}:R> (<t:{ends_at}:f>)\n"
        f"**Winners**: {winners}\n"
        f"**Hosted by**: {host}"
    )
    if required_role:
        desc += f"\n**Required role**: <@&{required_role}>"
    return discord.Embed(title=prize, description=desc, color=0x2B2D31)


def ended_embed(prize: str, host: str, ends_at: int, entries: int, winner_ids: list[int]) -> discord.Embed:
    e = discord.Embed(
        title=prize,
        description=(
            "This giveaway has ended\n\n"
            f"**Ended**: <t:{ends_at}:R> (<t:{ends_at}:D> <t:{ends_at}:t>)\n"
            f"**Entries**: {entries}\n"
            f"**Hosted by**: {host}"
        ),
        color=0x2B2D31,
    )
    value = ""
    for i, w in enumerate(winner_ids):
        line = f"> <@{w}>"
        if len(value) + len(line) + 1 > 1000:  # embed field limiet is 1024 tekens
            value += f"\n> … en nog {len(winner_ids) - i}"
            break
        value += ("\n" if value else "") + line
    e.add_field(name="Winners", value=value or "> Niemand", inline=False)
    return e


class Giveaways(commands.Cog):
    """Giveaway systeem met 🎉 reacties, reroll en rol-vereisten."""

    def __init__(self, bot):
        self.bot = bot
        self.checker.start()

    def cog_unload(self):
        self.checker.cancel()

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        if ctx.author.guild_permissions.manage_guild:
            return True
        rid = (await self.bot.db.get(ctx.guild.id))["giveaway"]["manager_role"]
        if rid and ctx.author.get_role(rid):
            return True
        raise commands.CheckFailure("Je hebt **Manage Server** of de giveaway manager rol nodig.")

    # ---------------- core ----------------
    @tasks.loop(seconds=15)
    async def checker(self):
        for row in await self.bot.db.fetchall("SELECT * FROM giveaways WHERE ended=0 AND ends_at<=?", now()):
            # Eén kapotte giveaway mag de hele loop niet laten crashen (tasks.loop stopt bij een exception).
            try:
                await self.end_giveaway(row)
            except Exception:
                log.exception("Giveaway %s beëindigen mislukt", row["message_id"])

    @checker.before_loop
    async def before(self):
        await self.bot.wait_until_ready()

    async def entrants(self, message: discord.Message, required_role: int | None) -> list[int]:
        reaction = discord.utils.get(message.reactions, emoji=EMOJI)
        if not reaction:
            return []
        users = []
        async for user in reaction.users(limit=None):
            if user.bot:
                continue
            member = message.guild.get_member(user.id)
            if not member:
                continue
            if required_role and not member.get_role(required_role):
                continue
            users.append(user.id)
        return users

    def host_name(self, guild: discord.Guild | None, host_id: int) -> str:
        m = guild.get_member(host_id) if guild else None
        return m.display_name if m else f"<@{host_id}>"

    async def end_giveaway(self, row, reroll: bool = False) -> list[int]:
        guild = self.bot.get_guild(row["guild_id"])
        channel = guild.get_channel(row["channel_id"]) if guild else None
        if not reroll:
            # Atomisch: voorkomt dat de checker en ,gend dezelfde giveaway tegelijk beëindigen.
            cur = await self.bot.db.execute("UPDATE giveaways SET ended=1 WHERE message_id=? AND ended=0", row["message_id"])
            if not cur.rowcount:
                return []
        if not channel:
            return []
        try:
            msg = await channel.fetch_message(row["message_id"])
        except discord.HTTPException:
            return []
        pool = await self.entrants(msg, row["required_role"])
        old = json.loads(row["winner_ids"] or "[]")
        if reroll:
            pool = [u for u in pool if u not in old]
            winners = random.sample(pool, min(1, len(pool))) if pool else []
            all_winners = [w for w in old] + winners
        else:
            winners = random.sample(pool, min(row["winners"], len(pool))) if pool else []
            all_winners = winners
        await self.bot.db.execute(
            "UPDATE giveaways SET winner_ids=?, entrants=? WHERE message_id=?",
            json.dumps(all_winners), json.dumps(pool if not reroll else json.loads(row["entrants"] or "[]")), row["message_id"],
        )
        entries = len(pool) + (len(old) if reroll else 0)
        ended_at = row["ends_at"] if not reroll else row["ends_at"]
        await msg.edit(embed=ended_embed(row["prize"], self.host_name(guild, row["host_id"]), ended_at, entries, all_winners))
        if winners:
            text = f"{', '.join(f'<@{w}>' for w in winners)} {'is de nieuwe winnaar van' if reroll else 'heeft gewonnen:'} **{row['prize']}**! 🎉"
        else:
            text = f"Niet genoeg deelnemers voor **{row['prize']}**."
        await channel.send(text, reference=msg, allowed_mentions=discord.AllowedMentions(users=True))
        return winners

    async def start_giveaway(self, channel: discord.TextChannel, host: discord.Member, seconds: int, winners: int,
                             prize: str, required_role: int | None = None) -> discord.Message:
        ends = now() + seconds
        msg = await channel.send(embed=active_embed(prize, host.display_name, ends, winners, required_role))
        await msg.add_reaction(EMOJI)
        await self.bot.db.execute(
            "INSERT INTO giveaways (message_id, guild_id, channel_id, host_id, prize, winners, ends_at, required_role) VALUES (?,?,?,?,?,?,?,?)",
            msg.id, channel.guild.id, channel.id, host.id, prize, winners, ends, required_role,
        )
        return msg

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        """Haal reacties weg van mensen zonder de vereiste rol."""
        if str(payload.emoji) != EMOJI or not payload.guild_id or (payload.member and payload.member.bot):
            return
        row = await self.bot.db.fetchone("SELECT required_role, ended FROM giveaways WHERE message_id=?", payload.message_id)
        if not row or row["ended"] or not row["required_role"] or not payload.member:
            return
        if not payload.member.get_role(row["required_role"]):
            channel = self.bot.get_channel(payload.channel_id)
            try:
                msg = channel.get_partial_message(payload.message_id)
                await msg.remove_reaction(EMOJI, payload.member)
                await payload.member.send(f"Je hebt de rol **{payload.member.guild.get_role(row['required_role'])}** nodig om mee te doen aan deze giveaway.")
            except (discord.HTTPException, AttributeError):
                pass

    # ---------------- commands ----------------
    @commands.command(aliases=["gstart", "gcreate"])
    async def giveaway(self, ctx, duration: str, winners: str, *, prize: str):
        """Start een giveaway: ,gstart 1d 1 3x nitro  (optioneel: --role @rol)"""
        seconds = parse_duration(duration)
        if not seconds or seconds < 10:
            return await ctx.send(embed=err("Ongeldige duur. Voorbeeld: `30m`, `2h`, `1d`"))
        try:
            n = int(winners.lower().rstrip("w"))
        except ValueError:
            return await ctx.send(embed=err("Aantal winnaars moet een getal zijn (bv. `1` of `2w`)."))
        required = None
        if "--role" in prize:
            prize, _, role_text = prize.partition("--role")
            try:
                required = (await commands.RoleConverter().convert(ctx, role_text.strip())).id
            except commands.BadArgument:
                return await ctx.send(embed=err("Vereiste rol niet gevonden."))
        prize = prize.strip()
        if not prize:
            return await ctx.send(embed=err("Geef een prijs op."))
        if len(prize) > 256:
            return await ctx.send(embed=err("De prijs mag maximaal 256 tekens zijn."))
        await self.start_giveaway(ctx.channel, ctx.author, seconds, max(1, min(n, 50)), prize, required)
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass

    async def _resolve(self, ctx, message_id: int | None):
        if message_id is None and ctx.message.reference:
            message_id = ctx.message.reference.message_id
        if message_id is None:
            return await self.bot.db.fetchone(
                "SELECT * FROM giveaways WHERE guild_id=? AND channel_id=? ORDER BY ends_at DESC LIMIT 1", ctx.guild.id, ctx.channel.id
            )
        return await self.bot.db.fetchone("SELECT * FROM giveaways WHERE message_id=? AND guild_id=?", message_id, ctx.guild.id)

    @commands.command(aliases=["gend"])
    async def giveawayend(self, ctx, message_id: int = None):
        """Beëindig een giveaway direct (bericht ID of reply)."""
        row = await self._resolve(ctx, message_id)
        if not row or row["ended"]:
            return await ctx.send(embed=err("Geen actieve giveaway gevonden."))
        await self.bot.db.execute("UPDATE giveaways SET ends_at=? WHERE message_id=?", now(), row["message_id"])
        row = await self._resolve(ctx, row["message_id"])
        if row:
            await self.end_giveaway(row)
        await ctx.message.add_reaction("✅")

    @commands.command(aliases=["greroll"])
    async def giveawayreroll(self, ctx, message_id: int = None):
        """Kies een nieuwe winnaar."""
        row = await self._resolve(ctx, message_id)
        if not row or not row["ended"]:
            return await ctx.send(embed=err("Geen beëindigde giveaway gevonden."))
        if not await self.end_giveaway(row, reroll=True):
            await ctx.send(embed=err("Er zijn geen andere deelnemers om uit te kiezen."))

    @commands.command(aliases=["gcancel", "gdelete"])
    async def giveawaycancel(self, ctx, message_id: int = None):
        """Annuleer een giveaway zonder winnaar."""
        row = await self._resolve(ctx, message_id)
        if not row:
            return await ctx.send(embed=err("Giveaway niet gevonden."))
        await self.bot.db.execute("DELETE FROM giveaways WHERE message_id=?", row["message_id"])
        ch = ctx.guild.get_channel(row["channel_id"])
        if ch:
            try:
                await ch.get_partial_message(row["message_id"]).delete()
            except discord.HTTPException:
                pass
        await ctx.send(embed=ok("Giveaway geannuleerd."))

    @commands.command(aliases=["glist"])
    async def giveaways(self, ctx):
        """Lijst van actieve giveaways."""
        rows = await self.bot.db.fetchall("SELECT * FROM giveaways WHERE guild_id=? AND ended=0 ORDER BY ends_at", ctx.guild.id)
        lines = [f"**{r['prize']}** • <#{r['channel_id']}> • eindigt <t:{r['ends_at']}:R> • `{r['message_id']}`" for r in rows]
        text = ""
        for line in lines:
            if len(text) + len(line) + 1 > 4000:  # embed description limiet is 4096 tekens
                text += "\n…"
                break
            text += ("\n" if text else "") + line
        await ctx.send(embed=embed(text or "Geen actieve giveaways.", title="🎉 Actieve giveaways"))

    @commands.command(aliases=["gmanager"])
    async def giveawaymanager(self, ctx, role: discord.Role = None):
        """Rol die giveaways mag beheren (leeg = uit)."""
        if not ctx.author.guild_permissions.manage_guild:
            return await ctx.send(embed=err("Je hebt **Manage Server** nodig."))
        await self.bot.db.update(ctx.guild.id, "giveaway", manager_role=role.id if role else None)
        await ctx.send(embed=ok("Giveaway manager rol " + (f"ingesteld op {role.mention}." if role else "verwijderd.")))


async def setup(bot):
    await bot.add_cog(Giveaways(bot))
