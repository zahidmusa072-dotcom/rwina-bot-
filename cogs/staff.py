"""Staff level systeem: promotie bij activiteit, demotie bij inactiviteit."""
import logging
import time

import discord
from discord.ext import commands, tasks

from core.utils import embed, err, fmt_duration, now, ok

log = logging.getLogger("staff")

SETTING_KEYS = {
    "promote": ("promote_points", int, "Punten nodig voor promotie per periode"),
    "demote": ("demote_points", int, "Onder dit aantal punten = demotie"),
    "inactive": ("inactive_days", int, "Dagen zonder activiteit = demotie"),
    "period": ("period_days", int, "Lengte van een beoordelingsperiode (dagen)"),
    "msgpoints": ("message_points", int, "Punten per bericht"),
    "cooldown": ("message_cooldown", int, "Seconden tussen berichten die punten geven"),
    "voicepoints": ("voice_points_per_minute", int, "Punten per minuut in voice"),
}


class Staff(commands.Cog):
    """Staff levels: automatisch promoten/demoten op basis van activiteit."""

    def __init__(self, bot):
        self.bot = bot
        self.msg_cooldown: dict[tuple[int, int], float] = {}
        self.voice_start: dict[tuple[int, int], float] = {}

    async def cog_load(self):
        self.loop.start()

    async def cog_unload(self):
        self.loop.cancel()

    async def cog_check(self, ctx: commands.Context) -> bool:
        # guild_only op de group geldt niet voor subcommands (invoke_without_command=True)
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
        return True

    @staticmethod
    def can_give(author: discord.Member, role: discord.Role) -> bool:
        """Mag author deze rol (via de bot) laten uitdelen? Voorkomt dat iemand zichzelf/anderen boven zijn eigen rol zet."""
        return author.id == author.guild.owner_id or role < author.top_role

    # ---------------- helpers ----------------
    @staticmethod
    def rank_index(member: discord.Member, ranks: list[int]) -> int:
        idx = -1
        ids = {r.id for r in member.roles}
        for i, rid in enumerate(ranks):
            if rid in ids:
                idx = i
        return idx

    async def is_staff(self, member: discord.Member, s: dict) -> bool:
        return self.rank_index(member, s["ranks"]) >= 0

    async def add_points(self, guild_id: int, user_id: int, points: int, messages: int = 0, voice: int = 0):
        await self.bot.db.execute(
            """INSERT INTO staff_activity (guild_id, user_id, messages, voice_seconds, points, total_points, last_active)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(guild_id, user_id) DO UPDATE SET
                 messages = messages + excluded.messages,
                 voice_seconds = voice_seconds + excluded.voice_seconds,
                 points = points + excluded.points,
                 total_points = total_points + excluded.total_points,
                 last_active = excluded.last_active""",
            guild_id, user_id, messages, voice, points, points, now(),
        )

    async def log(self, guild: discord.Guild, e: discord.Embed):
        s = (await self.bot.db.get(guild.id))["staff"]
        ch = guild.get_channel(s["log_channel"] or 0)
        if ch:
            try:
                await ch.send(embed=e)
            except discord.HTTPException:
                pass

    # ---------------- tracking ----------------
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot or not isinstance(message.author, discord.Member):
            return
        s = (await self.bot.db.get(message.guild.id))["staff"]
        if not s["enabled"] or not await self.is_staff(message.author, s):
            return
        key = (message.guild.id, message.author.id)
        t = time.time()
        if t - self.msg_cooldown.get(key, 0) < int(s["message_cooldown"]):
            return
        self.msg_cooldown[key] = t
        await self.add_points(message.guild.id, message.author.id, int(s["message_points"]), messages=1)

    @staticmethod
    def _voice_active(state: discord.VoiceState | None, guild: discord.Guild) -> bool:
        if not state or not state.channel:
            return False
        if guild.afk_channel and state.channel.id == guild.afk_channel.id:
            return False
        return not (state.self_deaf or state.deaf)

    async def _flush_voice(self, member: discord.Member, restart: bool):
        key = (member.guild.id, member.id)
        start = self.voice_start.pop(key, None)
        if start is None:
            return
        seconds = int(time.time() - start)
        s = (await self.bot.db.get(member.guild.id))["staff"]
        if seconds >= 60:
            pts = (seconds // 60) * int(s["voice_points_per_minute"])
            await self.add_points(member.guild.id, member.id, pts, voice=seconds)
        if restart:
            self.voice_start[key] = time.time() - (seconds % 60 if seconds >= 60 else seconds)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot:
            return
        s = (await self.bot.db.get(member.guild.id))["staff"]
        key = (member.guild.id, member.id)
        if not s["enabled"] or not await self.is_staff(member, s):
            # geen staff (meer) of systeem uit: lopende sessie vergeten, anders blijft hij eeuwig punten opbouwen
            self.voice_start.pop(key, None)
            return
        was, is_ = self._voice_active(before, member.guild), self._voice_active(after, member.guild)
        if was and not is_:
            await self._flush_voice(member, restart=False)
        elif is_ and key not in self.voice_start:
            self.voice_start[key] = time.time()

    # ---------------- evaluation ----------------
    @tasks.loop(minutes=10)
    async def loop(self):
        for guild in self.bot.guilds:
            try:
                await self._tick_guild(guild)
            except Exception:
                # één kapotte server mag de loop niet voor alle servers stoppen
                log.exception("Staff loop fout in guild %s", guild.id)

    async def _tick_guild(self, guild: discord.Guild):
        data = await self.bot.db.get(guild.id)
        s = data["staff"]
        if not s["enabled"]:
            for key in [k for k in self.voice_start if k[0] == guild.id]:
                self.voice_start.pop(key, None)
            return
        # lopende voice sessies wegschrijven
        for (gid, uid) in list(self.voice_start):
            if gid != guild.id:
                continue
            m = guild.get_member(uid)
            if m is None:
                self.voice_start.pop((gid, uid), None)
                continue
            still_active = self._voice_active(m.voice, guild) and await self.is_staff(m, s)
            await self._flush_voice(m, restart=still_active)
        if not s["last_evaluation"]:
            s["last_evaluation"] = now()
            await self.bot.db.save(guild.id, data)
            return
        if now() - int(s["last_evaluation"]) >= max(1, int(s["period_days"])) * 86400:
            await self.evaluate(guild)

    @loop.before_loop
    async def before(self):
        await self.bot.wait_until_ready()

    async def change_rank(self, member: discord.Member, s: dict, new_idx: int | None, action: str, points: int, reason: str):
        ranks = s["ranks"]
        old_idx = self.rank_index(member, ranks)
        old_role = member.guild.get_role(ranks[old_idx]) if old_idx >= 0 else None
        new_role = member.guild.get_role(ranks[new_idx]) if new_idx is not None and new_idx >= 0 else None
        if new_idx is not None and new_idx >= 0 and new_role is None:
            return False  # rang-rol bestaat niet meer: niet alle staff rollen weghalen
        remove = [r for r in member.roles if r.id in ranks and r != new_role]
        # eerst controleren of de bot alles mag; anders zou hij de oude rol weghalen en de nieuwe niet kunnen geven
        if any(not r.is_assignable() for r in remove) or (new_role and not new_role.is_assignable()):
            return False
        try:
            if remove:
                await member.remove_roles(*remove, reason=f"Staff {action}: {reason}")
            if new_role and new_role not in member.roles:
                await member.add_roles(new_role, reason=f"Staff {action}: {reason}")
        except discord.HTTPException:
            return False
        await self.bot.db.execute(
            "INSERT INTO staff_history (guild_id, user_id, action, from_role, to_role, points, created_at) VALUES (?,?,?,?,?,?,?)",
            member.guild.id, member.id, action, old_role.id if old_role else None, new_role.id if new_role else None, points, now(),
        )
        up = action == "promotie"
        e = embed(
            f"{member.mention} {'is gepromoveerd' if up else 'is gedemoveerd'}\n"
            f"{old_role.mention if old_role else 'geen'} → {new_role.mention if new_role else 'geen staff rol'}\n"
            f"Punten deze periode: **{points}**\nReden: {reason}",
            title="📈 Staff promotie" if up else "📉 Staff demotie",
            color=0x57F287 if up else 0xED4245,
        )
        await self.log(member.guild, e)
        try:
            await member.send(embed=embed(
                f"Je bent in **{member.guild.name}** {'gepromoveerd naar' if up else 'gedemoveerd naar'} "
                f"**{new_role.name if new_role else 'geen staff rol'}**.\nReden: {reason}"
            ))
        except discord.HTTPException:
            pass
        return True

    async def evaluate(self, guild: discord.Guild) -> tuple[int, int]:
        data = await self.bot.db.get(guild.id)
        s = data["staff"]
        ranks = s["ranks"]
        promoted = demoted = 0
        rows = {r["user_id"]: r for r in await self.bot.db.fetchall("SELECT * FROM staff_activity WHERE guild_id=?", guild.id)}
        for member in guild.members:
            if member.bot or member.id in s["exempt"]:
                continue
            idx = self.rank_index(member, ranks)
            if idx < 0:
                continue
            row = rows.get(member.id)
            points = row["points"] if row else 0
            last_active = row["last_active"] if row else 0
            inactive = now() - last_active > int(s["inactive_days"]) * 86400
            if points >= int(s["promote_points"]) and idx < len(ranks) - 1:
                if await self.change_rank(member, s, idx + 1, "promotie", points, f"{points} punten (≥ {s['promote_points']})"):
                    promoted += 1
            elif inactive or points < int(s["demote_points"]):
                reason = f"inactief > {s['inactive_days']} dagen" if inactive else f"{points} punten (< {s['demote_points']})"
                if idx > 0:
                    ok_ = await self.change_rank(member, s, idx - 1, "demotie", points, reason)
                elif s["demote_lowest_removes"]:
                    ok_ = await self.change_rank(member, s, None, "demotie", points, reason)
                else:
                    ok_ = False
                demoted += int(bool(ok_))
        await self.bot.db.execute("UPDATE staff_activity SET points=0 WHERE guild_id=?", guild.id)
        s["last_evaluation"] = now()
        await self.bot.db.save(guild.id, data)
        await self.log(guild, embed(f"Periode afgesloten: **{promoted}** promoties, **{demoted}** demoties.", title="🗓️ Staff evaluatie"))
        return promoted, demoted

    # ---------------- commands ----------------
    @commands.group(invoke_without_command=True)
    @commands.guild_only()
    async def staff(self, ctx):
        """Overzicht van het staff level systeem."""
        s = (await self.bot.db.get(ctx.guild.id))["staff"]
        e = embed(title="📈 Staff level systeem")
        e.add_field(name="Status", value="🟢 aan" if s["enabled"] else "🔴 uit")
        e.add_field(name="Rangen (laag → hoog)", value=" → ".join(f"<@&{r}>" for r in s["ranks"]) or "geen", inline=False)
        for key, (field, _, desc) in SETTING_KEYS.items():
            e.add_field(name=f"{desc} (`{key}`)", value=str(s[field]))
        nxt = int(s["last_evaluation"]) + int(s["period_days"]) * 86400 if s["last_evaluation"] else None
        e.add_field(name="Volgende evaluatie", value=f"<t:{nxt}:R>" if nxt else "na inschakelen", inline=False)
        p = ctx.clean_prefix
        e.set_footer(text=f"{p}staff enable | rank add/remove | set <key> <waarde> | log | exempt | stats | top | evaluate")
        await ctx.send(embed=e)

    @staff.command(name="enable")
    @commands.has_permissions(administrator=True)
    async def s_enable(self, ctx):
        """Zet het systeem aan (periode start nu)."""
        await self.bot.db.update(ctx.guild.id, "staff", enabled=True, last_evaluation=now())
        await ctx.send(embed=ok("Staff level systeem aangezet. De eerste periode start nu."))

    @staff.command(name="disable")
    @commands.has_permissions(administrator=True)
    async def s_disable(self, ctx):
        """Zet het systeem uit."""
        await self.bot.db.update(ctx.guild.id, "staff", enabled=False)
        await ctx.send(embed=ok("Staff level systeem uitgezet."))

    @staff.group(name="rank", invoke_without_command=True)
    @commands.has_permissions(administrator=True)
    async def s_rank(self, ctx):
        """Beheer de rangen-ladder."""
        await ctx.invoke(self.bot.get_command("help"), command="staff rank")

    @s_rank.command(name="add")
    @commands.has_permissions(administrator=True)
    async def s_rank_add(self, ctx, role: discord.Role, position: int = None):
        """Voeg een rang toe (standaard bovenaan). Positie 1 = laagste."""
        if role.is_default() or role.managed:
            return await ctx.send(embed=err("Deze rol kan niet als rang gebruikt worden."))
        if not self.can_give(ctx.author, role):
            return await ctx.send(embed=err("Je kunt geen rang toevoegen die gelijk of hoger is dan je eigen hoogste rol."))
        data = await self.bot.db.get(ctx.guild.id)
        ranks = data["staff"]["ranks"]
        if role.id in ranks:
            ranks.remove(role.id)
        if position:
            ranks.insert(max(0, position - 1), role.id)
        else:
            ranks.append(role.id)
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok("Ladder: " + " → ".join(f"<@&{r}>" for r in ranks)))

    @s_rank.command(name="remove")
    @commands.has_permissions(administrator=True)
    async def s_rank_remove(self, ctx, role: discord.Role):
        """Haal een rang van de ladder."""
        data = await self.bot.db.get(ctx.guild.id)
        data["staff"]["ranks"] = [r for r in data["staff"]["ranks"] if r != role.id]
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(f"{role.mention} verwijderd van de ladder."))

    @staff.command(name="set")
    @commands.has_permissions(administrator=True)
    async def s_set(self, ctx, key: str, value: int):
        """Wijzig een instelling: promote, demote, inactive, period, msgpoints, cooldown, voicepoints"""
        key = key.lower()
        if key not in SETTING_KEYS:
            return await ctx.send(embed=err("Geldige keys: " + ", ".join(f"`{k}`" for k in SETTING_KEYS)))
        field, cast, desc = SETTING_KEYS[key]
        value = max(1 if field == "period_days" else 0, value)
        await self.bot.db.update(ctx.guild.id, "staff", **{field: cast(value)})
        await ctx.send(embed=ok(f"{desc}: **{value}**"))

    @staff.command(name="log")
    @commands.has_permissions(administrator=True)
    async def s_log(self, ctx, channel: discord.TextChannel = None):
        """Log kanaal voor promoties/demoties."""
        await self.bot.db.update(ctx.guild.id, "staff", log_channel=channel.id if channel else None)
        await ctx.send(embed=ok("Staff log " + (f"ingesteld op {channel.mention}." if channel else "uitgezet.")))

    @staff.command(name="lowestremoves")
    @commands.has_permissions(administrator=True)
    async def s_lowest(self, ctx, value: bool):
        """Moet demotie vanaf de laagste rang de staff rol helemaal weghalen? (true/false)"""
        await self.bot.db.update(ctx.guild.id, "staff", demote_lowest_removes=value)
        await ctx.send(embed=ok(f"Laagste rang demotie verwijdert staff rol: **{value}**"))

    @staff.command(name="exempt")
    @commands.has_permissions(administrator=True)
    async def s_exempt(self, ctx, member: discord.Member):
        """Sluit iemand uit van automatische promotie/demotie (toggle)."""
        data = await self.bot.db.get(ctx.guild.id)
        ex = data["staff"]["exempt"]
        if member.id in ex:
            ex.remove(member.id)
            msg = f"{member.mention} doet weer mee."
        else:
            ex.append(member.id)
            msg = f"{member.mention} is uitgezonderd."
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(msg))

    @staff.command(name="stats")
    async def s_stats(self, ctx, member: discord.Member = None):
        """Bekijk iemands staff activiteit."""
        member = member or ctx.author
        s = (await self.bot.db.get(ctx.guild.id))["staff"]
        row = await self.bot.db.fetchone("SELECT * FROM staff_activity WHERE guild_id=? AND user_id=?", ctx.guild.id, member.id)
        idx = self.rank_index(member, s["ranks"])
        e = embed(title=f"Staff stats — {member.display_name}")
        e.set_thumbnail(url=member.display_avatar.url)
        e.add_field(name="Rang", value=f"<@&{s['ranks'][idx]}>" if idx >= 0 else "geen staff")
        pts = row["points"] if row else 0
        e.add_field(name="Punten (periode)", value=f"{pts} / {s['promote_points']}")
        e.add_field(name="Totaal punten", value=row["total_points"] if row else 0)
        e.add_field(name="Berichten", value=row["messages"] if row else 0)
        e.add_field(name="Voice tijd", value=fmt_duration(row["voice_seconds"]) if row else "0s")
        e.add_field(name="Laatst actief", value=f"<t:{row['last_active']}:R>" if row and row["last_active"] else "nooit")
        bar_len = 15
        filled = min(bar_len, int(pts / max(1, int(s["promote_points"])) * bar_len))
        e.add_field(name="Voortgang promotie", value="🟩" * filled + "⬛" * (bar_len - filled), inline=False)
        status = "✅ op koers voor promotie" if pts >= int(s["promote_points"]) else (
            "⚠️ risico op demotie" if pts < int(s["demote_points"]) else "👍 veilig")
        e.add_field(name="Status", value=status, inline=False)
        await ctx.send(embed=e)

    @staff.command(name="top", aliases=["leaderboard", "lb"])
    async def s_top(self, ctx):
        """Ranglijst van staff activiteit deze periode."""
        rows = await self.bot.db.fetchall(
            "SELECT * FROM staff_activity WHERE guild_id=? ORDER BY points DESC LIMIT 15", ctx.guild.id
        )
        lines = [
            f"**{i}.** <@{r['user_id']}> — {r['points']} pts • {r['messages']} msgs • {fmt_duration(r['voice_seconds'])} voice"
            for i, r in enumerate(rows, 1)
        ]
        await ctx.send(embed=embed("\n".join(lines) or "Nog geen activiteit.", title="🏆 Staff leaderboard"))

    @staff.command(name="history")
    async def s_history(self, ctx, member: discord.Member):
        """Promotie/demotie geschiedenis."""
        rows = await self.bot.db.fetchall(
            "SELECT * FROM staff_history WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 15", ctx.guild.id, member.id
        )
        lines = [
            f"<t:{r['created_at']}:d> **{r['action']}** "
            f"{'<@&' + str(r['from_role']) + '>' if r['from_role'] else 'geen'} → {'<@&' + str(r['to_role']) + '>' if r['to_role'] else 'geen'} ({r['points']} pts)"
            for r in rows
        ]
        await ctx.send(embed=embed("\n".join(lines) or "Geen geschiedenis.", title=f"Geschiedenis — {member.display_name}"))

    @staff.command(name="addpoints")
    @commands.has_permissions(administrator=True)
    async def s_addpoints(self, ctx, member: discord.Member, points: int):
        """Geef/haal handmatig punten (negatief = weghalen)."""
        await self.add_points(ctx.guild.id, member.id, points)
        await ctx.send(embed=ok(f"{points:+} punten voor {member.mention}."))

    @staff.command(name="promote")
    @commands.has_permissions(administrator=True)
    async def s_promote(self, ctx, member: discord.Member, *, reason: str = "handmatig"):
        """Promoveer iemand handmatig één rang."""
        s = (await self.bot.db.get(ctx.guild.id))["staff"]
        idx = self.rank_index(member, s["ranks"])
        if idx >= len(s["ranks"]) - 1:
            return await ctx.send(embed=err("Deze persoon heeft al de hoogste rang."))
        new_role = ctx.guild.get_role(s["ranks"][idx + 1])
        if new_role is None:
            return await ctx.send(embed=err("De volgende rang-rol bestaat niet meer. Pas de ladder aan."))
        if not self.can_give(ctx.author, new_role):
            return await ctx.send(embed=err("Je kunt niemand promoveren naar een rol die gelijk of hoger is dan je eigen hoogste rol."))
        if not await self.change_rank(member, s, idx + 1, "promotie", 0, f"{reason} (door {ctx.author})"):
            return await ctx.send(embed=err("Promoveren mislukt: check of mijn rol boven alle staff rollen staat."))
        await ctx.send(embed=ok(f"{member.mention} gepromoveerd."))

    @staff.command(name="demote")
    @commands.has_permissions(administrator=True)
    async def s_demote(self, ctx, member: discord.Member, *, reason: str = "handmatig"):
        """Demoveer iemand handmatig één rang."""
        s = (await self.bot.db.get(ctx.guild.id))["staff"]
        idx = self.rank_index(member, s["ranks"])
        if idx < 0:
            return await ctx.send(embed=err("Deze persoon is geen staff."))
        if not self.can_give(ctx.author, ctx.guild.get_role(s["ranks"][idx])):
            return await ctx.send(embed=err("Je kunt niemand demoveren met een rang die gelijk of hoger is dan je eigen hoogste rol."))
        if not await self.change_rank(member, s, idx - 1 if idx > 0 else None, "demotie", 0, f"{reason} (door {ctx.author})"):
            return await ctx.send(embed=err("Demoveren mislukt: check of mijn rol boven alle staff rollen staat."))
        await ctx.send(embed=ok(f"{member.mention} gedemoveerd."))

    @staff.command(name="evaluate")
    @commands.has_permissions(administrator=True)
    async def s_evaluate(self, ctx):
        """Sluit de periode nu af en voer promoties/demoties uit."""
        p, d = await self.evaluate(ctx.guild)
        await ctx.send(embed=ok(f"Evaluatie klaar: **{p}** promoties, **{d}** demoties."))


async def setup(bot):
    await bot.add_cog(Staff(bot))
