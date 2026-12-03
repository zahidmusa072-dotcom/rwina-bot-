import time
from collections import defaultdict, deque

import discord
from discord.ext import commands

from core.utils import embed


class Stats(commands.Cog):
    """Hoeveel mensen er nu in call en in chat zijn."""

    def __init__(self, bot):
        self.bot = bot
        # guild -> user -> laatste bericht timestamp
        self.last_message: dict[int, dict[int, float]] = defaultdict(dict)
        # guild -> deque met timestamps van berichten (laatste uur)
        self.message_times: dict[int, deque] = defaultdict(lambda: deque(maxlen=20000))

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild and not message.author.bot:
            t = time.time()
            self.last_message[message.guild.id][message.author.id] = t
            self.message_times[message.guild.id].append(t)

    def chatters(self, guild_id: int, minutes: int) -> int:
        cutoff = time.time() - minutes * 60
        return sum(1 for t in self.last_message[guild_id].values() if t >= cutoff)

    def messages(self, guild_id: int, minutes: int) -> int:
        cutoff = time.time() - minutes * 60
        return sum(1 for t in self.message_times[guild_id] if t >= cutoff)

    @staticmethod
    def voice_summary(guild: discord.Guild):
        channels = [c for c in guild.voice_channels + guild.stage_channels if c.members]
        total = sum(len(c.members) for c in channels)
        humans = sum(1 for c in channels for m in c.members if not m.bot)
        muted = sum(1 for c in channels for m in c.members if m.voice and (m.voice.self_mute or m.voice.mute))
        streaming = sum(1 for c in channels for m in c.members if m.voice and (m.voice.self_stream or m.voice.self_video))
        return channels, total, humans, muted, streaming

    @commands.command(aliases=["vc", "voicecount", "call", "incall"])
    @commands.guild_only()
    async def calls(self, ctx):
        """Hoeveel mensen er nu in voice/call zitten (per kanaal)."""
        channels, total, humans, muted, streaming = self.voice_summary(ctx.guild)
        e = embed(title=f"🔊 {total} mensen in call")
        e.description = f"👤 **{humans}** mensen • 🤖 **{total - humans}** bots\n🔇 {muted} gemute • 📺 {streaming} streamen/camera"
        for c in sorted(channels, key=lambda c: len(c.members), reverse=True)[:20]:
            names = ", ".join(m.display_name for m in c.members[:10])
            more = f" +{len(c.members) - 10}" if len(c.members) > 10 else ""
            limit = f"/{c.user_limit}" if getattr(c, "user_limit", 0) else ""
            e.add_field(name=f"{c.name} ({len(c.members)}{limit})", value=names + more, inline=False)
        if not channels:
            e.description = "Er zit op dit moment niemand in een call."
        await ctx.send(embed=e)

    @commands.command(aliases=["active", "chatters", "inchat"])
    @commands.guild_only()
    async def chat(self, ctx, minutes: int = 10):
        """Hoeveel mensen er nu actief in de chat zijn."""
        minutes = max(1, min(minutes, 60))
        g = ctx.guild
        statuses = {s: 0 for s in ("online", "idle", "dnd", "offline")}
        for m in g.members:
            if not m.bot:
                statuses[str(m.status) if str(m.status) in statuses else "offline"] += 1
        e = embed(title="💬 Activiteit in de chat")
        e.add_field(name=f"Actieve chatters ({minutes}m)", value=f"**{self.chatters(g.id, minutes)}**")
        e.add_field(name=f"Berichten ({minutes}m)", value=f"**{self.messages(g.id, minutes)}**")
        e.add_field(name="Berichten (60m)", value=f"**{self.messages(g.id, 60)}**")
        e.add_field(
            name="Status leden",
            value=f"🟢 {statuses['online']} online • 🌙 {statuses['idle']} afwezig • ⛔ {statuses['dnd']} niet storen • ⚫ {statuses['offline']} offline",
            inline=False,
        )
        await ctx.send(embed=e)

    @commands.command(aliases=["now", "live"])
    @commands.guild_only()
    async def activity(self, ctx):
        """Overzicht: call + chat + online in één."""
        g = ctx.guild
        _, total, humans, _, _ = self.voice_summary(g)
        online = sum(1 for m in g.members if not m.bot and m.status != discord.Status.offline)
        e = embed(title=f"📊 Live in {g.name}")
        e.add_field(name="🔊 In call", value=f"**{total}** ({humans} mensen)")
        e.add_field(name="💬 Actief in chat (10m)", value=f"**{self.chatters(g.id, 10)}**")
        e.add_field(name="🟢 Online", value=f"**{online}**")
        e.add_field(name="👥 Leden", value=f"**{g.member_count}**")
        await ctx.send(embed=e)


async def setup(bot):
    await bot.add_cog(Stats(bot))
