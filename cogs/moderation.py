import json
import time
from datetime import timedelta

import discord
from discord.ext import commands, tasks

from core.confirm import confirm
from core.utils import can_act_on, embed, err, fmt_duration, hierarchy_check, now, ok, parse_duration


_TEXT_MUTE = discord.PermissionOverwrite(
    send_messages=False, send_messages_in_threads=False, create_public_threads=False, create_private_threads=False,
    add_reactions=False, speak=False, stream=False, use_application_commands=False, send_voice_messages=False,
)
# soort -> (rol naam, rechten per kanaal)
MUTE_ROLES = {
    "mute": ("muted", _TEXT_MUTE),
    "imute": ("imuted", discord.PermissionOverwrite(attach_files=False, embed_links=False)),
    "rmute": ("rmuted", discord.PermissionOverwrite(add_reactions=False, use_external_emojis=False)),
}
MUTE_KEYS = {"mute": "mute_role", "imute": "imute_role", "rmute": "rmute_role"}


class Moderation(commands.Cog):
    """Moderatie commands (bleed-stijl)."""

    def __init__(self, bot):
        self.bot = bot
        self.snipes: dict[int, list[dict]] = {}
        self.editsnipes: dict[int, list[dict]] = {}

    async def cog_load(self):
        await self.bot.db.execute(
            "CREATE TABLE IF NOT EXISTS mutes (guild_id INTEGER, user_id INTEGER, role_id INTEGER, until INTEGER, "
            "PRIMARY KEY (guild_id, user_id, role_id))"
        )
        self.unmute_loop.start()

    async def cog_unload(self):
        self.unmute_loop.cancel()

    # commands die via de bot een actie doen die onder de rol limieten valt
    LIMITED = {"ban": "ban", "softban": "ban", "kick": "kick", "timeout": "timeout", "role": "role_give",
               "mute": "timeout", "imute": "timeout", "rmute": "timeout",
               "blacklist add": "ban", "hardban": "ban"}

    async def cog_check(self, ctx):
        """Rol limieten gelden ook als iemand de bot gebruikt (anders ziet de audit log alleen de bot)."""
        return await self.check_limit(ctx, self.LIMITED.get(ctx.command.qualified_name)
                                      or self.LIMITED.get(ctx.command.root_parent.name if ctx.command.root_parent else ""))

    async def check_limit(self, ctx, key: str | None) -> bool:
        if not key or not ctx.guild or ctx.author.id == ctx.guild.owner_id:
            return True
        an = self.bot.get_cog("AntiNuke")
        if not an:
            return True
        data = await self.bot.db.get(ctx.guild.id)
        if ctx.author.id in data["antinuke"]["whitelist"]:
            return True
        an.history[(ctx.guild.id, ctx.author.id, key)].append(time.time())
        reason = an.role_limit_violation(ctx.author, key, data)
        if reason:
            raise commands.CheckFailure(f"Niet toegestaan: {reason}.")
        return True

    async def modlog(self, guild: discord.Guild, action: str, target, moderator, reason: str = None, extra: str = None):
        s = await self.bot.db.get(guild.id)
        channel = guild.get_channel(s["modlog_channel"]) if s["modlog_channel"] else None
        if not channel:
            return
        e = embed(title=f"🔨 {action}")
        e.add_field(name="Gebruiker", value=f"{target} (`{target.id}`)" if hasattr(target, "id") else str(target))
        e.add_field(name="Moderator", value=f"{moderator} (`{moderator.id}`)")
        e.add_field(name="Reden", value=(reason or "Geen reden opgegeven")[:1024], inline=False)
        if extra:
            e.add_field(name="Info", value=extra[:1024], inline=False)
        e.timestamp = discord.utils.utcnow()
        try:
            await channel.send(embed=e)
        except discord.HTTPException:
            pass

    async def ask(self, ctx, text: str, *, delete: bool = False) -> bool:
        """Bevestiging (10 sec) voor zware acties, tenzij uitgezet met ,modconfirm off."""
        if not (await self.bot.db.get(ctx.guild.id)).get("mod_confirm", True):
            return True
        return await confirm(ctx, text, 10, delete=delete)

    @staticmethod
    def _reason(reason: str | None) -> str:
        return f"\nReden: {reason[:300]}" if reason else ""

    @commands.command(aliases=["modconfirmation"])
    @commands.guild_only()
    @commands.has_permissions(manage_guild=True)
    async def modconfirm(self, ctx, state: str = None):
        """Bevestiging voor ban/softban/kick/purge aan of uit: ,modconfirm on|off"""
        if state is None:
            cur = (await self.bot.db.get(ctx.guild.id)).get("mod_confirm", True)
            return await ctx.send(embed=embed(
                f"Bevestiging voor ban/softban/kick/purge staat **{'aan' if cur else 'uit'}**.\n"
                f"Wijzig met `{ctx.clean_prefix}modconfirm on|off`."
            ))
        value = {"on": True, "aan": True, "off": False, "uit": False}.get(state.lower())
        if value is None:
            return await ctx.send(embed=err(f"Gebruik `{ctx.clean_prefix}modconfirm on` of `{ctx.clean_prefix}modconfirm off`."))
        await self.bot.db.update(ctx.guild.id, mod_confirm=value)
        await ctx.send(embed=ok(f"Bevestiging voor moderatie-acties staat nu **{'aan' if value else 'uit'}**."))

    async def dm(self, user: discord.abc.User, guild: discord.Guild, action: str, reason: str | None):
        try:
            await user.send(embed=embed(f"Je bent **{action}** in **{guild.name}**.\nReden: {reason or 'Geen reden'}"))
        except discord.HTTPException:
            pass

    # ---------------- ban / kick ----------------
    @commands.command(aliases=["b"])
    @commands.guild_only()
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def ban(self, ctx, user: discord.User, *, reason: str = None):
        """Ban een gebruiker (ook als die niet in de server is)."""
        member = ctx.guild.get_member(user.id)
        if member and not await hierarchy_check(ctx, member):
            return
        if not await self.ask(ctx, f"Weet je zeker dat je **{user}** (`{user.id}`) wilt **verbannen**?{self._reason(reason)}"):
            return
        await self.dm(user, ctx.guild, "verbannen", reason)
        await ctx.guild.ban(user, reason=f"{ctx.author}: {reason or 'geen reden'}", delete_message_seconds=0)
        await ctx.send(embed=ok(f"**{user}** is verbannen."))
        await self.modlog(ctx.guild, "Ban", user, ctx.author, reason)

    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def unban(self, ctx, user: discord.User, *, reason: str = None):
        """Unban een gebruiker."""
        try:
            await ctx.guild.unban(user, reason=f"{ctx.author}: {reason or 'geen reden'}")
        except discord.NotFound:
            return await ctx.send(embed=err("Deze gebruiker is niet verbannen."))
        await ctx.send(embed=ok(f"**{user}** is unbanned."))
        await self.modlog(ctx.guild, "Unban", user, ctx.author, reason)

    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def softban(self, ctx, member: discord.Member, *, reason: str = None):
        """Ban + direct unban om berichten te verwijderen."""
        if not await hierarchy_check(ctx, member):
            return
        if not await self.ask(ctx, f"Weet je zeker dat je **{member}** wilt **softbannen**? Hun berichten van de afgelopen 7 dagen worden verwijderd.{self._reason(reason)}"):
            return
        await ctx.guild.ban(member, reason=f"softban door {ctx.author}", delete_message_seconds=7 * 86400)
        await ctx.guild.unban(member, reason="softban")
        await ctx.send(embed=ok(f"**{member}** is gesoftbanned."))
        await self.modlog(ctx.guild, "Softban", member, ctx.author, reason)

    @commands.command(aliases=["k"])
    @commands.guild_only()
    @commands.has_permissions(kick_members=True)
    @commands.bot_has_permissions(kick_members=True)
    async def kick(self, ctx, member: discord.Member, *, reason: str = None):
        """Kick een lid."""
        if not await hierarchy_check(ctx, member):
            return
        if not await self.ask(ctx, f"Weet je zeker dat je **{member}** wilt **kicken**?{self._reason(reason)}"):
            return
        await self.dm(member, ctx.guild, "gekickt", reason)
        await member.kick(reason=f"{ctx.author}: {reason or 'geen reden'}")
        await ctx.send(embed=ok(f"**{member}** is gekickt."))
        await self.modlog(ctx.guild, "Kick", member, ctx.author, reason)

    # ---------------- timeout ----------------
    @commands.command(aliases=["to", "tm"])
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(moderate_members=True)
    async def timeout(self, ctx, member: discord.Member, duration: str = "10m", *, reason: str = None):
        """Geef iemand een timeout. Voorbeeld: ,timeout @user 1h spam"""
        seconds = parse_duration(duration)
        if seconds is None:
            reason = f"{duration} {reason or ''}".strip()
            seconds = 600
        if seconds <= 0:
            return await ctx.send(embed=err("De duur moet langer dan 0 seconden zijn."))
        if seconds > 28 * 86400:
            return await ctx.send(embed=err("Maximaal 28 dagen."))
        if not await hierarchy_check(ctx, member):
            return
        await member.timeout(timedelta(seconds=seconds), reason=f"{ctx.author}: {reason or 'geen reden'}")
        await ctx.send(embed=ok(f"**{member}** heeft een timeout van **{fmt_duration(seconds)}**."))
        await self.modlog(ctx.guild, "Timeout", member, ctx.author, reason, f"Duur: {fmt_duration(seconds)}")

    @commands.command(aliases=["uto", "untm"])
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(moderate_members=True)
    async def untimeout(self, ctx, member: discord.Member, *, reason: str = None):
        """Haal een timeout weg."""
        if not await hierarchy_check(ctx, member):
            return
        await member.timeout(None, reason=f"{ctx.author}: {reason or 'geen reden'}")
        await ctx.send(embed=ok(f"Timeout van **{member}** is verwijderd."))
        await self.modlog(ctx.guild, "Untimeout", member, ctx.author, reason)

    # ---------------- warnings ----------------
    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    async def warn(self, ctx, member: discord.Member, *, reason: str = None):
        """Geef een waarschuwing."""
        if not await hierarchy_check(ctx, member):
            return
        await self.bot.db.execute(
            "INSERT INTO warnings (guild_id, user_id, mod_id, reason, created_at) VALUES (?,?,?,?,?)",
            ctx.guild.id, member.id, ctx.author.id, reason, now(),
        )
        row = await self.bot.db.fetchone(
            "SELECT COUNT(*) c FROM warnings WHERE guild_id=? AND user_id=?", ctx.guild.id, member.id
        )
        await self.dm(member, ctx.guild, "gewaarschuwd", reason)
        await ctx.send(embed=ok(f"**{member}** is gewaarschuwd. (totaal: {row['c']})"))
        await self.modlog(ctx.guild, "Warn", member, ctx.author, reason, f"Totaal warns: {row['c']}")

    @commands.command(aliases=["warns"])
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    async def warnings(self, ctx, member: discord.Member):
        """Bekijk de warnings van iemand."""
        rows = await self.bot.db.fetchall(
            "SELECT * FROM warnings WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 15", ctx.guild.id, member.id
        )
        if not rows:
            return await ctx.send(embed=embed(f"**{member}** heeft geen warnings."))
        lines = [
            f"`#{r['id']}` <t:{r['created_at']}:d> door <@{r['mod_id']}> — {(r['reason'] or 'geen reden')[:200]}" for r in rows
        ]
        await ctx.send(embed=embed("\n".join(lines)[:4096], title=f"Warnings van {member}"))

    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    async def delwarn(self, ctx, warn_id: int):
        """Verwijder één warning via ID."""
        cur = await self.bot.db.execute("DELETE FROM warnings WHERE id=? AND guild_id=?", warn_id, ctx.guild.id)
        if cur.rowcount:
            await ctx.send(embed=ok(f"Warning `#{warn_id}` verwijderd."))
        else:
            await ctx.send(embed=err("Warning niet gevonden."))

    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def clearwarns(self, ctx, member: discord.Member):
        """Verwijder alle warnings van iemand."""
        await self.bot.db.execute("DELETE FROM warnings WHERE guild_id=? AND user_id=?", ctx.guild.id, member.id)
        await ctx.send(embed=ok(f"Alle warnings van **{member}** zijn verwijderd."))

    # ---------------- purge ----------------
    @commands.group(aliases=["clear", "c"], invoke_without_command=True)
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True)
    async def purge(self, ctx, amount: int = 10, member: discord.Member = None):
        """Verwijder berichten. ,purge 50 [@user]"""
        amount = max(1, min(amount, 1000))
        what = f"de laatste **{amount}** berichten van **{member}**" if member else f"de laatste **{amount}** berichten (behalve gepinde)"
        check = (lambda m: m.author.id == member.id) if member else (lambda m: not m.pinned)
        await self._purge(ctx, amount, check, what, "berichten")

    async def _purge(self, ctx, amount: int, check, what: str, noun: str):
        """Bevestig, verwijder prompt + command bericht en purge alleen berichten van vóór het command.

        Zo telt de bevestigingsprompt (of iets dat tijdens het wachten gestuurd wordt) niet mee in het aantal.
        """
        if not await self.ask(ctx, f"Weet je zeker dat je {what} in {ctx.channel.mention} wilt verwijderen?", delete=True):
            return
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass
        deleted = await ctx.channel.purge(limit=amount, check=check, before=ctx.message)
        await ctx.send(embed=ok(f"{len(deleted)} {noun} verwijderd."), delete_after=4)

    @purge.command(name="bots")
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True)
    async def purge_bots(self, ctx, amount: int = 50):
        """Verwijder berichten van bots."""
        amount = max(1, min(amount, 1000))
        await self._purge(ctx, amount, lambda m: m.author.bot, f"bot-berichten uit de laatste **{amount}** berichten", "bot-berichten")

    @purge.command(name="contains")
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True)
    async def purge_contains(self, ctx, amount: int, *, text: str):
        """Verwijder berichten die bepaalde tekst bevatten."""
        amount = max(1, min(amount, 1000))
        needle = text.lower()
        await self._purge(
            ctx, amount, lambda m: needle in m.content.lower(),
            f"berichten met \"{discord.utils.escape_markdown(text[:100])}\" uit de laatste **{amount}** berichten", "berichten",
        )

    # ---------------- channels ----------------
    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    async def lock(self, ctx, channel: discord.TextChannel = None, *, reason: str = None):
        """Lock een kanaal (niemand kan typen)."""
        channel = channel or ctx.channel
        ow = channel.overwrites_for(ctx.guild.default_role)
        ow.send_messages = False
        await channel.set_permissions(ctx.guild.default_role, overwrite=ow, reason=f"lock door {ctx.author}")
        await ctx.send(embed=ok(f"🔒 {channel.mention} is gelocked."))

    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    async def unlock(self, ctx, channel: discord.TextChannel = None):
        """Unlock een kanaal."""
        channel = channel or ctx.channel
        ow = channel.overwrites_for(ctx.guild.default_role)
        ow.send_messages = None
        await channel.set_permissions(ctx.guild.default_role, overwrite=ow, reason=f"unlock door {ctx.author}")
        await ctx.send(embed=ok(f"🔓 {channel.mention} is unlocked."))

    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    async def hide(self, ctx, channel: discord.TextChannel = None):
        """Verberg een kanaal voor @everyone."""
        channel = channel or ctx.channel
        ow = channel.overwrites_for(ctx.guild.default_role)
        ow.view_channel = False
        await channel.set_permissions(ctx.guild.default_role, overwrite=ow)
        await ctx.send(embed=ok(f"{channel.mention} is verborgen."))

    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    async def unhide(self, ctx, channel: discord.TextChannel = None):
        """Maak een kanaal weer zichtbaar."""
        channel = channel or ctx.channel
        ow = channel.overwrites_for(ctx.guild.default_role)
        ow.view_channel = None
        await channel.set_permissions(ctx.guild.default_role, overwrite=ow)
        await ctx.send(embed=ok(f"{channel.mention} is weer zichtbaar."))

    @commands.command(aliases=["sm"])
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    async def slowmode(self, ctx, duration: str = "0s"):
        """Zet slowmode. ,slowmode 5s (0 = uit)"""
        seconds = parse_duration(duration) if not duration.isdigit() else int(duration)
        if seconds is None or seconds > 21600:
            return await ctx.send(embed=err("Ongeldige duur (max 6u)."))
        await ctx.channel.edit(slowmode_delay=seconds)
        await ctx.send(embed=ok(f"Slowmode: **{fmt_duration(seconds) if seconds else 'uit'}**"))

    # ---------------- members ----------------
    @commands.command(aliases=["nickname"])
    @commands.guild_only()
    @commands.has_permissions(manage_nicknames=True)
    async def nick(self, ctx, member: discord.Member, *, nickname: str = None):
        """Wijzig iemands nickname (leeg = reset)."""
        if member != ctx.author and not await hierarchy_check(ctx, member):
            return
        await member.edit(nick=nickname)
        await ctx.send(embed=ok(f"Nickname van **{member}** {'gewijzigd naar ' + nickname if nickname else 'gereset'}."))

    @commands.command(aliases=["r"])
    @commands.guild_only()
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def role(self, ctx, member: discord.Member, *, role: discord.Role):
        """Geef of verwijder een rol (toggle)."""
        if role.is_default() or role.managed:
            return await ctx.send(embed=err("Deze rol kan niet handmatig gegeven of verwijderd worden."))
        if role >= ctx.guild.me.top_role:
            return await ctx.send(embed=err("Die rol staat boven mijn hoogste rol."))
        if role >= ctx.author.top_role and ctx.author.id != ctx.guild.owner_id:
            return await ctx.send(embed=err("Die rol staat boven jouw hoogste rol."))
        if role in member.roles:
            if member.id != ctx.author.id and not can_act_on(ctx.author, member):
                return await ctx.send(embed=err("Je kunt geen rollen afnemen van iemand met een gelijke of hogere rol."))
            await member.remove_roles(role, reason=f"door {ctx.author}")
            await ctx.send(embed=ok(f"{role.mention} verwijderd van **{member}**."))
        else:
            await member.add_roles(role, reason=f"door {ctx.author}")
            await ctx.send(embed=ok(f"{role.mention} gegeven aan **{member}**."))

    # ---------------- ,setup (mute rollen, jail, alles) ----------------
    async def _apply_overwrites(self, guild: discord.Guild, role: discord.Role, ow: discord.PermissionOverwrite,
                                skip: int | None = None) -> int:
        done = 0
        for ch in guild.channels:
            if ch.id == skip:
                continue
            try:
                await ch.set_permissions(role, overwrite=ow, reason="setup")
                done += 1
            except discord.HTTPException:
                pass
        return done

    async def _get_or_create_role(self, guild: discord.Guild, key: str, name: str, color: int = 0):
        s = await self.bot.db.get(guild.id)
        role = guild.get_role(s.get(key) or 0) or discord.utils.get(guild.roles, name=name)
        created = role is None
        if created:
            role = await guild.create_role(name=name, colour=discord.Colour(color), reason="setup")
        await self.bot.db.update(guild.id, **{key: role.id})
        return role, created

    async def setup_mute(self, guild: discord.Guild) -> list[str]:
        out = []
        for key, (name, ow) in MUTE_ROLES.items():
            role, created = await self._get_or_create_role(guild, MUTE_KEYS[key], name, 0x4B5563)
            n = await self._apply_overwrites(guild, role, ow)
            out.append(f"{'🆕' if created else '♻️'} {role.mention} • {n} kanalen")
        return out

    async def setup_jail(self, guild: discord.Guild) -> list[str]:
        s = await self.bot.db.get(guild.id)
        role, created = await self._get_or_create_role(guild, "jail_role", "jailed", 0x6B7280)
        channel = guild.get_channel(s["jail_channel"] or 0) or discord.utils.get(guild.text_channels, name="jail")
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            role: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True),
        }
        new_channel = channel is None
        if new_channel:
            channel = await guild.create_text_channel("jail", overwrites=overwrites, reason="setup jail")
        else:
            await channel.edit(overwrites={**channel.overwrites, **overwrites}, reason="setup jail")
        n = await self._apply_overwrites(guild, role, discord.PermissionOverwrite(view_channel=False), skip=channel.id)
        await self.bot.db.update(guild.id, jail_channel=channel.id)
        return [f"{'🆕' if created else '♻️'} {role.mention} • {n} kanalen verborgen",
                f"{'🆕' if new_channel else '♻️'} {channel.mention}"]

    async def setup_modlog(self, guild: discord.Guild) -> list[str]:
        s = await self.bot.db.get(guild.id)
        channel = guild.get_channel(s["modlog_channel"] or 0)
        created = channel is None
        if created:
            channel = await guild.create_text_channel(
                "mod-logs", reason="setup",
                overwrites={guild.default_role: discord.PermissionOverwrite(view_channel=False),
                            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True)},
            )
            await self.bot.db.update(guild.id, modlog_channel=channel.id)
        return [f"{'🆕' if created else '♻️'} {channel.mention} (modlogs)"]

    @commands.group(name="setup", invoke_without_command=True)
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def setup_group(self, ctx):
        """Zet mute rollen, jail en modlogs in één keer klaar."""
        p = ctx.clean_prefix
        await ctx.send(embed=embed(
            f"`{p}setup mute` • maakt **muted**, **imuted** (geen afbeeldingen) en **rmuted** (geen reacties)\n"
            f"`{p}setup jail` • maakt de **jailed** rol en het **#jail** kanaal\n"
            f"`{p}setup all` • doet alles in 1x (+ **#mod-logs** als die er nog niet is)\n"
            "-# Bestaande rollen/kanalen worden hergebruikt, niet dubbel gemaakt.",
            title="⚙️ Setup",
        ))

    async def _run_setup(self, ctx, title: str, *parts):
        msg = await ctx.send(embed=embed("⏳ Bezig… dit kan even duren bij veel kanalen.", title=title))
        lines = []
        try:
            for part in parts:
                lines += await part(ctx.guild)
        except discord.Forbidden:
            lines.append("❌ Ik mis rechten (Rollen beheren / Kanalen beheren), of mijn rol staat te laag.")
        except discord.HTTPException as e:
            lines.append(f"❌ Discord fout: {e.text or e}")
        await msg.edit(embed=ok("\n".join(lines)).set_author(name=title))

    @setup_group.command(name="mute", aliases=["mutes", "muted"])
    @commands.has_permissions(administrator=True)
    @commands.bot_has_permissions(manage_roles=True, manage_channels=True)
    async def setup_mute_cmd(self, ctx):
        """Maak de mute rollen (muted, imuted, rmuted)."""
        await self._run_setup(ctx, "Mute rollen", self.setup_mute)

    @setup_group.command(name="jail")
    @commands.has_permissions(administrator=True)
    @commands.bot_has_permissions(manage_roles=True, manage_channels=True)
    async def setup_jail_cmd(self, ctx):
        """Maak de jail rol en het jail kanaal."""
        await self._run_setup(ctx, "Jail", self.setup_jail)

    @setup_group.command(name="all", aliases=["alles"])
    @commands.has_permissions(administrator=True)
    @commands.bot_has_permissions(manage_roles=True, manage_channels=True)
    async def setup_all_cmd(self, ctx):
        """Alles in 1x: mute rollen + jail + modlogs."""
        await self._run_setup(ctx, "Setup", self.setup_mute, self.setup_jail, self.setup_modlog)

    @commands.command(hidden=True)
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    @commands.bot_has_permissions(manage_roles=True, manage_channels=True)
    async def setupjail(self, ctx):
        await self.setup_jail_cmd(ctx)

    @commands.command(hidden=True)
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    @commands.bot_has_permissions(manage_roles=True, manage_channels=True)
    async def setupmute(self, ctx):
        await self.setup_mute_cmd(ctx)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel):
        """Nieuwe kanalen krijgen meteen de mute/jail regels."""
        s = await self.bot.db.get(channel.guild.id)
        pairs = [(s.get(MUTE_KEYS[k]), ow) for k, (_, ow) in MUTE_ROLES.items()]
        pairs.append((s["jail_role"], discord.PermissionOverwrite(view_channel=False)))
        for rid, ow in pairs:
            role = channel.guild.get_role(rid or 0)
            if role and role not in channel.overwrites and channel.id != s["jail_channel"]:
                try:
                    await channel.set_permissions(role, overwrite=ow, reason="setup (nieuw kanaal)")
                except discord.HTTPException:
                    pass

    # ---------------- mute (met rollen) ----------------
    async def _mute(self, ctx, kind: str, member: discord.Member, duration: str | None, reason: str | None):
        s = await self.bot.db.get(ctx.guild.id)
        role = ctx.guild.get_role(s.get(MUTE_KEYS[kind]) or 0)
        label = MUTE_ROLES[kind][0]
        if not role:
            if kind == "mute":  # geen mute rol: val terug op een Discord timeout
                return await self.timeout(ctx, member, duration or "10m", reason=reason)
            return await ctx.send(embed=err(f"Er is nog geen **{label}** rol. Gebruik `{ctx.clean_prefix}setup mute`."))
        seconds = parse_duration(duration) if duration else None
        if duration and seconds is None:
            reason, seconds = f"{duration} {reason or ''}".strip(), None
        if not await hierarchy_check(ctx, member):
            return
        if role >= ctx.guild.me.top_role:
            return await ctx.send(embed=err(f"{role.mention} staat boven mijn rol, zet mijn rol hoger."))
        until = now() + seconds if seconds else 0
        await self.bot.db.execute(
            "INSERT OR REPLACE INTO mutes (guild_id, user_id, role_id, until) VALUES (?,?,?,?)",
            ctx.guild.id, member.id, role.id, until,
        )
        await member.add_roles(role, reason=f"{label} door {ctx.author}: {reason or 'geen reden'}")
        if member.voice and kind == "mute":
            try:
                await member.edit(mute=True)
            except discord.HTTPException:
                pass
        how = f" voor **{fmt_duration(seconds)}**" if seconds else ""
        await ctx.send(embed=ok(f"**{member}** heeft {role.mention}{how}."))
        await self.modlog(ctx.guild, label.capitalize(), member, ctx.author, reason,
                          f"Duur: {fmt_duration(seconds)}" if seconds else "Duur: permanent")

    async def _unmute(self, ctx, kind: str, member: discord.Member):
        s = await self.bot.db.get(ctx.guild.id)
        role = ctx.guild.get_role(s.get(MUTE_KEYS[kind]) or 0)
        if kind == "mute" and (not role or role not in member.roles) and member.is_timed_out():
            return await self.untimeout(ctx, member)
        if not role or role not in member.roles:
            return await ctx.send(embed=err(f"**{member}** is niet gemute."))
        await member.remove_roles(role, reason=f"unmute door {ctx.author}")
        await self.bot.db.execute("DELETE FROM mutes WHERE guild_id=? AND user_id=? AND role_id=?",
                                  ctx.guild.id, member.id, role.id)
        if member.voice and member.voice.mute and kind == "mute":
            try:
                await member.edit(mute=False)
            except discord.HTTPException:
                pass
        await ctx.send(embed=ok(f"{role.mention} is weggehaald bij **{member}**."))
        await self.modlog(ctx.guild, f"Un{MUTE_ROLES[kind][0]}", member, ctx.author)

    @commands.command(aliases=["m", "stil"])
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def mute(self, ctx, member: discord.Member, duration: str = None, *, reason: str = None):
        """Mute met de muted rol. Voorbeeld: ,mute @user 1h spam (zonder duur = tot unmute)"""
        await self._mute(ctx, "mute", member, duration, reason)

    @commands.command(aliases=["imagemute"])
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def imute(self, ctx, member: discord.Member, duration: str = None, *, reason: str = None):
        """Afbeeldingen/bestanden/embeds blokkeren."""
        await self._mute(ctx, "imute", member, duration, reason)

    @commands.command(aliases=["reactionmute"])
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def rmute(self, ctx, member: discord.Member, duration: str = None, *, reason: str = None):
        """Reacties blokkeren."""
        await self._mute(ctx, "rmute", member, duration, reason)

    @commands.command(aliases=["um"])
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def unmute(self, ctx, member: discord.Member):
        """Haal de mute (of timeout) weg."""
        await self._unmute(ctx, "mute", member)

    @commands.command(aliases=["imageunmute"])
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def iunmute(self, ctx, member: discord.Member):
        await self._unmute(ctx, "imute", member)

    @commands.command(aliases=["reactionunmute"])
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def runmute(self, ctx, member: discord.Member):
        await self._unmute(ctx, "rmute", member)

    @tasks.loop(seconds=30)
    async def unmute_loop(self):
        rows = await self.bot.db.fetchall("SELECT * FROM mutes WHERE until > 0 AND until <= ?", now())
        for r in rows:
            await self.bot.db.execute("DELETE FROM mutes WHERE guild_id=? AND user_id=? AND role_id=?",
                                      r["guild_id"], r["user_id"], r["role_id"])
            guild = self.bot.get_guild(r["guild_id"])
            member = guild and guild.get_member(r["user_id"])
            role = guild and guild.get_role(r["role_id"])
            if member and role and role in member.roles:
                try:
                    await member.remove_roles(role, reason="mute verlopen")
                except discord.HTTPException:
                    pass

    @unmute_loop.before_loop
    async def _wait_ready(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        """Mute/jail ontwijken door te leaven werkt niet: rollen komen terug."""
        rows = await self.bot.db.fetchall("SELECT role_id FROM mutes WHERE guild_id=? AND user_id=? AND (until=0 OR until>?)",
                                          member.guild.id, member.id, now())
        roles = [member.guild.get_role(r["role_id"]) for r in rows]
        if await self.bot.db.fetchone("SELECT 1 FROM jailed WHERE guild_id=? AND user_id=?", member.guild.id, member.id):
            roles.append(member.guild.get_role((await self.bot.db.get(member.guild.id))["jail_role"] or 0))
        roles = [r for r in roles if r and r < member.guild.me.top_role]
        if roles:
            try:
                await member.add_roles(*roles, reason="was gemute/gejaild voor het leaven")
            except discord.HTTPException:
                pass

    # ---------------- jail ----------------
    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def jail(self, ctx, member: discord.Member, *, reason: str = None):
        """Zet iemand in de jail (rollen worden opgeslagen)."""
        s = await self.bot.db.get(ctx.guild.id)
        role = ctx.guild.get_role(s["jail_role"] or 0)
        if not role:
            return await ctx.send(embed=err(f"Jail is niet ingesteld. Gebruik `{ctx.clean_prefix}setup jail`."))
        if role in member.roles:
            return await ctx.send(embed=err(f"**{member}** zit al in de jail."))
        if not await hierarchy_check(ctx, member):
            return
        keep = [r for r in member.roles if not r.is_default() and (r.managed or r.is_premium_subscriber())]
        removed = [r.id for r in member.roles if not r.is_default() and r not in keep]
        await self.bot.db.execute(
            "INSERT OR REPLACE INTO jailed (guild_id, user_id, roles) VALUES (?,?,?)",
            ctx.guild.id, member.id, json.dumps(removed),
        )
        await member.edit(roles=keep + [role], reason=f"jail door {ctx.author}")
        await ctx.send(embed=ok(f"**{member}** zit nu in de jail."))
        await self.modlog(ctx.guild, "Jail", member, ctx.author, reason)

    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def unjail(self, ctx, member: discord.Member):
        """Haal iemand uit de jail en geef de rollen terug."""
        row = await self.bot.db.fetchone("SELECT roles FROM jailed WHERE guild_id=? AND user_id=?", ctx.guild.id, member.id)
        s = await self.bot.db.get(ctx.guild.id)
        jail_role = ctx.guild.get_role(s["jail_role"] or 0)
        roles = [r for r in member.roles if r != jail_role and not r.is_default()]
        if row:
            for rid in json.loads(row["roles"]):
                r = ctx.guild.get_role(rid)
                if r and r < ctx.guild.me.top_role and r not in roles:
                    roles.append(r)
        await member.edit(roles=roles, reason=f"unjail door {ctx.author}")
        await self.bot.db.execute("DELETE FROM jailed WHERE guild_id=? AND user_id=?", ctx.guild.id, member.id)
        await ctx.send(embed=ok(f"**{member}** is uit de jail gehaald."))
        await self.modlog(ctx.guild, "Unjail", member, ctx.author)

    # ---------------- snipe ----------------
    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return
        lst = self.snipes.setdefault(message.channel.id, [])
        lst.insert(0, {
            "author": message.author, "content": message.content,
            "attachments": [a.proxy_url for a in message.attachments], "at": message.created_at,
        })
        del lst[10:]

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if before.author.bot or not before.guild or before.content == after.content:
            return
        lst = self.editsnipes.setdefault(before.channel.id, [])
        lst.insert(0, {"author": before.author, "before": before.content, "after": after.content, "at": before.created_at})
        del lst[10:]

    @commands.command(aliases=["s"])
    @commands.guild_only()
    async def snipe(self, ctx, index: int = 1):
        """Toon het laatst verwijderde bericht."""
        lst = self.snipes.get(ctx.channel.id, [])
        if not lst or index < 1 or index > len(lst):
            return await ctx.send(embed=err("Niets om te snipen."))
        d = lst[index - 1]
        e = embed(d["content"] or "*geen tekst*")
        e.set_author(name=str(d["author"]), icon_url=d["author"].display_avatar.url)
        if d["attachments"]:
            e.set_image(url=d["attachments"][0])
        e.set_footer(text=f"{index}/{len(lst)}")
        e.timestamp = d["at"]
        await ctx.send(embed=e)

    @commands.command(aliases=["es"])
    @commands.guild_only()
    async def editsnipe(self, ctx, index: int = 1):
        """Toon het laatst bewerkte bericht."""
        lst = self.editsnipes.get(ctx.channel.id, [])
        if not lst or index < 1 or index > len(lst):
            return await ctx.send(embed=err("Niets om te snipen."))
        d = lst[index - 1]
        e = embed()
        e.add_field(name="Voor", value=d["before"][:1024] or "-", inline=False)
        e.add_field(name="Na", value=d["after"][:1024] or "-", inline=False)
        e.set_author(name=str(d["author"]), icon_url=d["author"].display_avatar.url)
        await ctx.send(embed=e)

    @commands.command(aliases=["cs"])
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def clearsnipe(self, ctx):
        """Wis de snipe-geschiedenis van dit kanaal."""
        self.snipes.pop(ctx.channel.id, None)
        self.editsnipes.pop(ctx.channel.id, None)
        await ctx.message.add_reaction("✅")


async def setup(bot):
    await bot.add_cog(Moderation(bot))
