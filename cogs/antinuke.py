"""Anti-nuke + rol limieten.

Discord laat een bot een administrator niet *vooraf* tegenhouden. Daarom luistert dit systeem
naar de audit log: zodra iemand een limiet overschrijdt of een geblokkeerde actie doet, wordt de
actie teruggedraaid (waar mogelijk) en wordt de dader direct gestraft (rollen strippen/kick/ban).
"""
import time
from datetime import timedelta
from collections import defaultdict, deque

import discord
from discord.ext import commands

from core import config
from core.utils import embed, err, has_dangerous_perms, ok

A = discord.AuditLogAction
ACTION_KEYS = {
    A.ban: "ban",
    A.kick: "kick",
    A.member_prune: "member_prune",
    A.channel_create: "channel_create",
    A.channel_delete: "channel_delete",
    A.channel_update: "channel_update",
    A.role_create: "role_create",
    A.role_delete: "role_delete",
    A.role_update: "role_update",
    A.webhook_create: "webhook_create",
    A.bot_add: "bot_add",
    A.guild_update: "guild_update",
    A.member_role_update: "role_give",
    A.member_update: "timeout",
}

ACTION_LABELS = {
    "ban": "Leden bannen",
    "kick": "Leden kicken",
    "member_prune": "Leden prunen",
    "channel_create": "Kanalen maken",
    "channel_delete": "Kanalen verwijderen",
    "channel_update": "Kanalen bewerken",
    "role_create": "Rollen maken",
    "role_delete": "Rollen verwijderen",
    "role_update": "Rollen bewerken",
    "webhook_create": "Webhooks maken",
    "bot_add": "Bots toevoegen",
    "guild_update": "Server instellingen wijzigen",
    "role_give": "Rollen geven/afnemen",
    "timeout": "Timeouts geven",
}


class AntiNuke(commands.Cog):
    """Anti-nuke bescherming en limieten per rol (ook voor administrators)."""

    def __init__(self, bot):
        self.bot = bot
        self.history: dict[tuple[int, int, str], deque] = defaultdict(lambda: deque(maxlen=500))
        self.punishing: set[tuple[int, int]] = set()

    # ---------------- permission check voor alle commands ----------------
    async def is_admin(self, guild: discord.Guild, user_id: int) -> bool:
        if user_id == guild.owner_id or user_id in config.OWNER_IDS:
            return True
        an = (await self.bot.db.get(guild.id))["antinuke"]
        return user_id in an["admins"]

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        if not await self.is_admin(ctx.guild, ctx.author.id):
            raise commands.CheckFailure("Alleen de server eigenaar en antinuke admins kunnen dit gebruiken.")
        return True

    # ---------------- helpers ----------------
    def count(self, guild_id: int, user_id: int, key: str, window: int) -> int:
        cutoff = time.time() - window
        return sum(1 for t in self.history[(guild_id, user_id, key)] if t >= cutoff)

    @staticmethod
    def classify(entry: discord.AuditLogEntry) -> str | None:
        key = ACTION_KEYS.get(entry.action)
        if key == "timeout":
            after = getattr(entry.after, "timed_out_until", None)
            return "timeout" if after else None
        return key

    async def log(self, guild: discord.Guild, title: str, desc: str):
        an = (await self.bot.db.get(guild.id))["antinuke"]
        channel = guild.get_channel(an["log_channel"] or 0)
        e = embed(desc, title=title, color=config.COLOR_ERR)
        e.timestamp = discord.utils.utcnow()
        if channel:
            try:
                return await channel.send(embed=e)
            except discord.HTTPException:
                pass
        owner = guild.owner
        if owner:
            try:
                await owner.send(embed=e)
            except discord.HTTPException:
                pass

    async def punish(self, guild: discord.Guild, member: discord.Member | None, user_id: int, method: str, reason: str) -> str:
        key = (guild.id, user_id)
        if key in self.punishing:
            return "al bezig"
        self.punishing.add(key)
        try:
            if member is None:
                await guild.ban(discord.Object(user_id), reason=f"AntiNuke: {reason}")
                return "gebanned (niet meer in server)"
            if not (guild.me.top_role > member.top_role):
                return "❗ kon niet straffen: rol staat boven de bot"
            if method == "ban":
                await guild.ban(member, reason=f"AntiNuke: {reason}", delete_message_seconds=0)
                return "gebanned"
            if method == "kick" or member.bot:
                await member.kick(reason=f"AntiNuke: {reason}")
                return "gekickt"
            keep = [r for r in member.roles if not r.is_default() and (r.managed or r >= guild.me.top_role)]
            await member.edit(roles=keep, reason=f"AntiNuke: {reason}")
            if not member.is_timed_out() and guild.me.guild_permissions.moderate_members:
                try:
                    await member.timeout(timedelta(hours=1), reason="AntiNuke")
                except discord.HTTPException:
                    pass
            return "rollen gestript + 1u timeout"
        except discord.HTTPException as e:
            return f"❗ straffen mislukt ({e.__class__.__name__})"
        finally:
            self.punishing.discard(key)

    async def revert(self, entry: discord.AuditLogEntry, key: str) -> str:
        guild, target = entry.guild, entry.target
        reason = "AntiNuke: actie teruggedraaid"
        try:
            if key == "ban":
                await guild.unban(discord.Object(target.id), reason=reason)
                return "unbanned"
            if key == "channel_create":
                ch = guild.get_channel(target.id)
                if ch:
                    await ch.delete(reason=reason)
                return "kanaal verwijderd"
            if key == "role_create":
                role = guild.get_role(target.id)
                if role:
                    await role.delete(reason=reason)
                return "rol verwijderd"
            if key == "webhook_create":
                for wh in await guild.webhooks():
                    if wh.id == target.id:
                        await wh.delete(reason=reason)
                return "webhook verwijderd"
            if key == "bot_add":
                member = guild.get_member(target.id)
                if member:
                    await member.kick(reason=reason)
                return "bot gekickt"
            if key == "role_give":
                member = guild.get_member(target.id)
                added = [r for r in (getattr(entry.after, "roles", None) or []) if isinstance(r, discord.Role)]
                removed = [r for r in (getattr(entry.before, "roles", None) or []) if isinstance(r, discord.Role)]
                if member:
                    real_added = [guild.get_role(r.id) for r in added if guild.get_role(r.id) and guild.get_role(r.id) < guild.me.top_role]
                    real_removed = [guild.get_role(r.id) for r in removed if guild.get_role(r.id) and guild.get_role(r.id) < guild.me.top_role]
                    if real_added:
                        await member.remove_roles(*real_added, reason=reason)
                    if real_removed:
                        await member.add_roles(*real_removed, reason=reason)
                return "rollen hersteld"
            if key == "role_update":
                role = guild.get_role(target.id)
                perms = getattr(entry.before, "permissions", None)
                if role and perms is not None and role < guild.me.top_role:
                    await role.edit(permissions=perms, reason=reason)
                return "rol permissies hersteld"
            if key == "role_delete":
                b = entry.before
                await guild.create_role(
                    name=getattr(b, "name", "hersteld"), permissions=getattr(b, "permissions", discord.Permissions.none()),
                    colour=getattr(b, "colour", discord.Colour.default()), hoist=getattr(b, "hoist", False),
                    mentionable=getattr(b, "mentionable", False), reason=reason,
                )
                return "rol opnieuw aangemaakt (leden moeten opnieuw)"
            if key == "channel_delete":
                b = entry.before
                overwrites = {}
                for t, ow in getattr(b, "overwrites", []) or []:
                    obj = guild.get_role(t.id) or guild.get_member(t.id)
                    if obj:
                        overwrites[obj] = ow
                ctype = getattr(b, "type", discord.ChannelType.text)
                name = getattr(b, "name", "hersteld")
                if ctype == discord.ChannelType.voice:
                    await guild.create_voice_channel(name, overwrites=overwrites, reason=reason)
                elif ctype == discord.ChannelType.category:
                    await guild.create_category(name, overwrites=overwrites, reason=reason)
                else:
                    await guild.create_text_channel(name, overwrites=overwrites, topic=getattr(b, "topic", None), reason=reason)
                return "kanaal opnieuw aangemaakt"
            if key == "guild_update":
                old = getattr(entry.before, "vanity_url_code", None)
                if old and getattr(entry.after, "vanity_url_code", None) != old:
                    await guild.edit(vanity_code=old, reason=reason)
                    return "vanity hersteld"
                kwargs = {}
                if hasattr(entry.before, "name"):
                    kwargs["name"] = entry.before.name
                if kwargs:
                    await guild.edit(**kwargs, reason=reason)
                    return "server naam hersteld"
            if key == "timeout":
                member = guild.get_member(target.id)
                if member:
                    await member.timeout(None, reason=reason)
                return "timeout verwijderd"
        except discord.HTTPException as e:
            return f"terugdraaien mislukt ({e.__class__.__name__})"
        return "niet terug te draaien"

    def role_limit_violation(self, member: discord.Member, key: str, data: dict) -> str | None:
        limits = data["role_limits"]
        if not limits:
            return None
        applicable = [(member.guild.get_role(int(rid)), cfg) for rid, cfg in limits.items() if member.get_role(int(rid))]
        if not applicable:
            return None
        for role, cfg in applicable:
            if key in cfg.get("blocked", []):
                return f"actie **{ACTION_LABELS.get(key, key)}** is geblokkeerd voor rol {role.mention}"
        caps = [(cfg["limits"][key], role) for role, cfg in applicable if key in cfg.get("limits", {})]
        if caps:
            cap, role = min(caps, key=lambda c: c[0])
            done = self.count(member.guild.id, member.id, key, 3600)
            if done > cap:
                return f"limiet van rol {role.mention} overschreden: {done}/{cap} × {ACTION_LABELS.get(key, key)} per uur"
        return None

    # ---------------- listener ----------------
    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        guild = entry.guild
        actor_id = getattr(entry, "user_id", None) or (entry.user.id if entry.user else None)
        if not actor_id or actor_id == self.bot.user.id or actor_id == guild.owner_id:
            return
        key = self.classify(entry)
        if not key:
            return
        self.history[(guild.id, actor_id, key)].append(time.time())
        data = await self.bot.db.get(guild.id)
        an = data["antinuke"]
        if actor_id in an["whitelist"]:
            return
        actor = guild.get_member(actor_id)
        target_text = f"{entry.target}" if entry.target else "?"

        # 1) rol limieten (ook voor admins)
        if actor:
            violation = self.role_limit_violation(actor, key, data)
            if violation:
                reverted = await self.revert(entry, key)
                result = await self.punish(guild, actor, actor_id, data["role_limit_punishment"], "rol limiet overschreden")
                await self.log(
                    guild, "🚫 Rol limiet overschreden",
                    f"**Dader:** <@{actor_id}> (`{actor_id}`)\n**Actie:** {ACTION_LABELS.get(key, key)} → {target_text}\n"
                    f"**Reden:** {violation}\n**Teruggedraaid:** {reverted}\n**Straf:** {result}",
                )
                return

        # 2) anti-nuke
        if not an["enabled"]:
            return
        reason = None
        if key == "bot_add" and an["bot_add"]:
            if not (entry.target and entry.target.id in an["whitelist"]):
                reason = "bot toegevoegd zonder whitelist"
        elif key == "guild_update" and an["vanity"] and getattr(entry.before, "vanity_url_code", None) != getattr(entry.after, "vanity_url_code", None):
            reason = "vanity URL gewijzigd"
        elif key == "role_give" and an["dangerous_role_grant"]:
            added = [guild.get_role(r.id) for r in (getattr(entry.after, "roles", None) or [])]
            if any(r and has_dangerous_perms(r.permissions) for r in added):
                reason = "rol met gevaarlijke permissies gegeven"
        elif key == "role_update" and an["dangerous_role_grant"]:
            before, after = getattr(entry.before, "permissions", None), getattr(entry.after, "permissions", None)
            if before is not None and after is not None and has_dangerous_perms(after) and not has_dangerous_perms(before):
                reason = "gevaarlijke permissies aan rol toegevoegd"
        threshold = an["thresholds"].get(key)
        if not reason and threshold:
            done = self.count(guild.id, actor_id, key, int(an["window"]))
            if done >= int(threshold):
                reason = f"{done}× {ACTION_LABELS.get(key, key)} binnen {an['window']}s (limiet {threshold})"
        if not reason:
            return
        reverted = await self.revert(entry, key) if an["revert"] or key in {"bot_add", "role_give", "role_update"} else "uit"
        result = await self.punish(guild, actor, actor_id, an["punishment"], reason)
        await self.log(
            guild, "🛡️ AntiNuke getriggerd",
            f"**Dader:** <@{actor_id}> (`{actor_id}`)\n**Actie:** {ACTION_LABELS.get(key, key)} → {target_text}\n"
            f"**Reden:** {reason}\n**Teruggedraaid:** {reverted}\n**Straf:** {result}",
        )

    # ---------------- antinuke commands ----------------
    @commands.group(aliases=["an"], invoke_without_command=True)
    async def antinuke(self, ctx):
        """Status van de anti-nuke."""
        an = (await self.bot.db.get(ctx.guild.id))["antinuke"]
        e = embed(title="🛡️ AntiNuke")
        e.add_field(name="Status", value="🟢 aan" if an["enabled"] else "🔴 uit")
        e.add_field(name="Straf", value=an["punishment"])
        e.add_field(name="Tijdvenster", value=f"{an['window']}s")
        e.add_field(name="Drempels", value="\n".join(f"`{k}`: {v}" for k, v in an["thresholds"].items()), inline=False)
        e.add_field(name="Bots blokkeren", value="✅" if an["bot_add"] else "❌")
        e.add_field(name="Vanity bescherming", value="✅" if an["vanity"] else "❌")
        e.add_field(name="Gevaarlijke rollen", value="✅" if an["dangerous_role_grant"] else "❌")
        e.add_field(name="Terugdraaien", value="✅" if an["revert"] else "❌")
        e.add_field(name="Whitelist", value=" ".join(f"<@{u}>" for u in an["whitelist"]) or "-", inline=False)
        e.add_field(name="Admins", value=" ".join(f"<@{u}>" for u in an["admins"]) or "-", inline=False)
        p = ctx.clean_prefix
        e.set_footer(text=f"{p}an enable/disable • whitelist • admin • punishment • threshold • window • toggle • log")
        await ctx.send(embed=e)

    @antinuke.command(name="enable", aliases=["on"])
    async def an_enable(self, ctx):
        """Zet anti-nuke aan."""
        if not ctx.guild.me.guild_permissions.view_audit_log:
            return await ctx.send(embed=err("Ik heb **View Audit Log** nodig (geef de bot liefst Administrator)."))
        await self.bot.db.update(ctx.guild.id, "antinuke", enabled=True)
        await ctx.send(embed=ok("AntiNuke staat **aan**. Zorg dat mijn rol **bovenaan** staat!"))

    @antinuke.command(name="disable", aliases=["off"])
    async def an_disable(self, ctx):
        """Zet anti-nuke uit."""
        await self.bot.db.update(ctx.guild.id, "antinuke", enabled=False)
        await ctx.send(embed=ok("AntiNuke staat **uit**."))

    @antinuke.command(name="whitelist", aliases=["wl"])
    async def an_whitelist(self, ctx, user: discord.User):
        """Whitelist een user/bot (toggle). Whitelisted = alles toegestaan."""
        data = await self.bot.db.get(ctx.guild.id)
        wl = data["antinuke"]["whitelist"]
        if user.id in wl:
            wl.remove(user.id)
            msg = f"**{user}** van de whitelist gehaald."
        else:
            wl.append(user.id)
            msg = f"**{user}** gewhitelist."
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(msg))

    @antinuke.command(name="admin")
    async def an_admin(self, ctx, user: discord.User):
        """(Alleen eigenaar) Geef iemand toegang tot antinuke instellingen (toggle)."""
        if ctx.author.id != ctx.guild.owner_id and ctx.author.id not in config.OWNER_IDS:
            return await ctx.send(embed=err("Alleen de server eigenaar kan antinuke admins beheren."))
        data = await self.bot.db.get(ctx.guild.id)
        admins = data["antinuke"]["admins"]
        if user.id in admins:
            admins.remove(user.id)
            msg = f"**{user}** is geen antinuke admin meer."
        else:
            admins.append(user.id)
            msg = f"**{user}** is nu antinuke admin."
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(msg))

    @antinuke.command(name="punishment")
    async def an_punishment(self, ctx, method: str):
        """Straf: strip, kick of ban."""
        method = method.lower()
        if method not in {"strip", "kick", "ban"}:
            return await ctx.send(embed=err("Kies `strip`, `kick` of `ban`."))
        await self.bot.db.update(ctx.guild.id, "antinuke", punishment=method)
        await ctx.send(embed=ok(f"Straf ingesteld op **{method}**."))

    @antinuke.command(name="threshold")
    async def an_threshold(self, ctx, action: str, amount: int):
        """Drempel per actie binnen het tijdvenster (0 = uit)."""
        data = await self.bot.db.get(ctx.guild.id)
        th = data["antinuke"]["thresholds"]
        if action not in ACTION_LABELS:
            return await ctx.send(embed=err("Acties: " + ", ".join(f"`{k}`" for k in ACTION_LABELS)))
        # 0 opslaan i.p.v. de key weghalen: anders zet de deep-merge met de standaardwaarden hem
        # na een herstart weer terug op de default.
        th[action] = max(0, amount)
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(f"Drempel `{action}`: **{amount or 'uit'}**"))

    @antinuke.command(name="window")
    async def an_window(self, ctx, seconds: int):
        """Tijdvenster in seconden voor de drempels."""
        seconds = max(5, min(seconds, 3600))
        await self.bot.db.update(ctx.guild.id, "antinuke", window=seconds)
        await ctx.send(embed=ok(f"Tijdvenster: **{seconds}s**"))

    @antinuke.command(name="toggle")
    async def an_toggle(self, ctx, feature: str):
        """Toggle: botadd, vanity, dangerous, revert"""
        mapping = {"botadd": "bot_add", "vanity": "vanity", "dangerous": "dangerous_role_grant", "revert": "revert"}
        field = mapping.get(feature.lower())
        if not field:
            return await ctx.send(embed=err("Kies: " + ", ".join(f"`{k}`" for k in mapping)))
        an = (await self.bot.db.get(ctx.guild.id))["antinuke"]
        await self.bot.db.update(ctx.guild.id, "antinuke", **{field: not an[field]})
        await ctx.send(embed=ok(f"`{feature}` staat nu **{'aan' if not an[field] else 'uit'}**."))

    @antinuke.command(name="log")
    async def an_log(self, ctx, channel: discord.TextChannel = None):
        """Log kanaal (anders krijgt de eigenaar een DM)."""
        await self.bot.db.update(ctx.guild.id, "antinuke", log_channel=channel.id if channel else None)
        await ctx.send(embed=ok("AntiNuke log " + (f"ingesteld op {channel.mention}." if channel else "uitgezet (DM eigenaar).")))

    # ---------------- rol limieten ----------------
    @commands.group(aliases=["rl", "adminlimit"], invoke_without_command=True)
    async def rolelimit(self, ctx):
        """Bekijk limieten per rol (ook voor rollen met administrator)."""
        data = await self.bot.db.get(ctx.guild.id)
        e = embed(title="🚫 Rol limieten", description=f"Straf bij overtreding: **{data['role_limit_punishment']}**")
        for rid, cfg in list(data["role_limits"].items())[:25]:
            lim = ", ".join(f"`{k}` {v}/u" for k, v in cfg.get("limits", {}).items()) or "-"
            blk = ", ".join(f"`{k}`" for k in cfg.get("blocked", [])) or "-"
            e.add_field(name=getattr(ctx.guild.get_role(int(rid)), "name", rid), value=f"Limieten: {lim}\nGeblokkeerd: {blk}"[:1024], inline=False)
        p = ctx.clean_prefix
        e.set_footer(text=f"{p}rl set @rol <actie> <aantal/uur> • {p}rl block @rol <actie> • {p}rl unblock • {p}rl clear @rol • {p}rl actions")
        await ctx.send(embed=e)

    @rolelimit.command(name="actions")
    async def rl_actions(self, ctx):
        """Lijst met acties die je kunt limiteren."""
        await ctx.send(embed=embed("\n".join(f"`{k}` — {v}" for k, v in ACTION_LABELS.items()), title="Acties"))

    @rolelimit.command(name="set")
    async def rl_set(self, ctx, role: discord.Role, action: str, per_hour: int):
        """Max aantal keer per uur dat deze rol een actie mag doen."""
        if action not in ACTION_LABELS:
            return await ctx.send(embed=err(f"Onbekende actie. Zie `{ctx.clean_prefix}rl actions`."))
        data = await self.bot.db.get(ctx.guild.id)
        cfg = data["role_limits"].setdefault(str(role.id), {"limits": {}, "blocked": []})
        per_hour = max(0, per_hour)
        cfg["limits"][action] = per_hour
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(f"{role.mention} mag **{ACTION_LABELS[action]}** max **{per_hour}x per uur**."))

    @rolelimit.command(name="block")
    async def rl_block(self, ctx, role: discord.Role, action: str):
        """Blokkeer een actie volledig voor een rol."""
        if action not in ACTION_LABELS:
            return await ctx.send(embed=err(f"Onbekende actie. Zie `{ctx.clean_prefix}rl actions`."))
        data = await self.bot.db.get(ctx.guild.id)
        cfg = data["role_limits"].setdefault(str(role.id), {"limits": {}, "blocked": []})
        if action not in cfg["blocked"]:
            cfg["blocked"].append(action)
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(f"{role.mention} mag **{ACTION_LABELS[action]}** niet meer."))

    @rolelimit.command(name="unblock")
    async def rl_unblock(self, ctx, role: discord.Role, action: str):
        """Haal een blokkade weg."""
        data = await self.bot.db.get(ctx.guild.id)
        cfg = data["role_limits"].get(str(role.id))
        if cfg and action in cfg["blocked"]:
            cfg["blocked"].remove(action)
            await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(f"Blokkade `{action}` weg voor {role.mention}."))

    @rolelimit.command(name="clear")
    async def rl_clear(self, ctx, role: discord.Role):
        """Verwijder alle limieten van een rol."""
        data = await self.bot.db.get(ctx.guild.id)
        data["role_limits"].pop(str(role.id), None)
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(f"Alle limieten van {role.mention} verwijderd."))

    @rolelimit.command(name="punishment")
    async def rl_punishment(self, ctx, method: str):
        """Straf bij overtreding: strip, kick of ban."""
        method = method.lower()
        if method not in {"strip", "kick", "ban"}:
            return await ctx.send(embed=err("Kies `strip`, `kick` of `ban`."))
        await self.bot.db.update(ctx.guild.id, role_limit_punishment=method)
        await ctx.send(embed=ok(f"Straf bij rol limiet: **{method}**"))


async def setup(bot):
    await bot.add_cog(AntiNuke(bot))
