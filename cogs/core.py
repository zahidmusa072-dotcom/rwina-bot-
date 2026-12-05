import time

import discord
from discord.ext import commands

from core import config
from core.utils import all_prefixes, embed, err, ok

CATEGORY_NAMES = {
    "Core": "⚙️ Algemeen",
    "Moderation": "🔨 Moderatie",
    "Blacklist": "⛔ Blacklist",
    "Verify": "✅ Verificatie",
    "Tickets": "🎫 Tickets",
    "Stats": "📊 Statistieken",
    "Staff": "📈 Staff levels",
    "Giveaways": "🎉 Giveaways",
    "Social": "📱 Socials",
    "AntiNuke": "🛡️ Anti-nuke & rol limieten",
    "VoiceMaster": "🔊 VoiceMaster",
    "Whisper": "🎙️ Whisper",
    "AIChat": "🧠 AI chat",
    "Casino": "🎰 Casino",
}


class HelpSelect(discord.ui.Select):
    def __init__(self, bot: commands.Bot, prefix: str, author_id: int):
        self.bot = bot
        self.prefix = prefix
        self.author_id = author_id
        options = [
            discord.SelectOption(label=label.split(" ", 1)[1], value=cog, emoji=label.split(" ", 1)[0])
            for cog, label in CATEGORY_NAMES.items()
            if bot.get_cog(cog)
        ]
        super().__init__(placeholder="Kies een categorie…", options=options)

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("Dit menu is niet van jou.", ephemeral=True)
        cog = self.bot.get_cog(self.values[0])
        if cog is None:
            return await interaction.response.send_message("Deze categorie is niet meer beschikbaar.", ephemeral=True)
        lines = []
        for cmd in cog.walk_commands():
            if cmd.hidden:
                continue
            desc = (cmd.help or cmd.short_doc or "").split("\n")[0]
            lines.append(f"`{self.prefix}{cmd.qualified_name}` — {desc}")
        if interaction.guild:
            cps = (await self.bot.db.get(interaction.guild.id)).get("cmd_prefixes", {})
            extra = [p for p, t in cps.items() if self.values[0].lower() in t]
            if extra:
                lines.insert(0, "Werkt ook met: " + " ".join(f"`{p} `" for p in extra) + "\n")
        e = embed(("\n".join(lines) or "Geen commands.")[:4096], title=CATEGORY_NAMES[self.values[0]])
        e.set_footer(text=f"{len(lines)} commands • {self.prefix}help <command> voor details")
        await interaction.response.edit_message(embed=e)


class Core(commands.Cog):
    """Algemene commands."""

    def __init__(self, bot):
        self.bot = bot
        self.started = time.time()

    @commands.command(name="help", aliases=["h", "commands"])
    async def help_cmd(self, ctx: commands.Context, *, command: str = None):
        """Toon alle commands of info over één command."""
        prefix = ctx.clean_prefix
        if command:
            cmd = self.bot.get_command(command)
            if not cmd or cmd.hidden:
                return await ctx.send(embed=err(f"Command `{command}` niet gevonden."))
            e = embed(cmd.help or "Geen beschrijving.", title=f"{prefix}{cmd.qualified_name}")
            e.add_field(name="Gebruik", value=f"`{prefix}{cmd.qualified_name} {cmd.signature}`".strip(), inline=False)
            if cmd.aliases:
                e.add_field(name="Aliassen", value=", ".join(f"`{a}`" for a in cmd.aliases), inline=False)
            if ctx.guild:
                e.add_field(name="Prefixes", value=" ".join(f"`{p}{cmd.qualified_name}`" for p in await self.prefixes_for(ctx.guild, cmd)), inline=False)
            if isinstance(cmd, commands.Group):
                subs = "\n".join(
                    f"`{prefix}{c.qualified_name} {c.signature}`".strip() + f" — {c.short_doc}" for c in cmd.commands
                )
                e.add_field(name="Subcommands", value=subs[:1024] or "-", inline=False)
            return await ctx.send(embed=e)

        if ctx.guild:
            settings = await self.bot.db.get(ctx.guild.id)
            prefixes = " ".join(f"`{p}`" for p in [settings["prefix"], *settings.get("prefixes", [])])
        else:
            prefixes = f"`{config.DEFAULT_PREFIX}`"
        e = embed(
            f"Prefixes: {prefixes} of {self.bot.user.mention}\n"
            f"Kies hieronder een categorie • `{prefix}help <command>` voor details",
            title=f"{self.bot.user.name} — help",
        )
        for cog, label in CATEGORY_NAMES.items():
            c = self.bot.get_cog(cog)
            if c:
                count = len([x for x in c.walk_commands() if not x.hidden])
                e.add_field(name=label, value=f"{count} commands", inline=True)
        if config.DASHBOARD_ENABLED:
            e.add_field(name="🌐 Dashboard", value=config.DASHBOARD_URL, inline=False)
        e.set_thumbnail(url=self.bot.user.display_avatar.url)
        view = discord.ui.View(timeout=120)
        view.add_item(HelpSelect(self.bot, prefix, ctx.author.id))
        await ctx.send(embed=e, view=view)

    async def prefixes_for(self, guild: discord.Guild, cmd: commands.Command) -> list[str]:
        """Alle prefixes waarmee dit command werkt in deze server."""
        data = await self.bot.db.get(guild.id)
        out = [data["prefix"], *data.get("prefixes", [])]
        root = cmd.root_parent or cmd
        for p, targets in data.get("cmd_prefixes", {}).items():
            if (cmd.cog_name or "").lower() in targets or root.name in targets:
                out.append(p + " ")
        return out

    @commands.command()
    async def ping(self, ctx):
        """Toon de latency van de bot."""
        await ctx.send(embed=embed(f"🏓 **{round(self.bot.latency * 1000)}ms**"))

    @commands.group(invoke_without_command=True, aliases=["prefixes"])
    @commands.guild_only()
    async def prefix(self, ctx, new_prefix: str = None):
        """Bekijk alle prefixes, of zet de hoofdprefix: ,prefix !"""
        if new_prefix:
            return await self.prefix_set(ctx, new_prefix)
        s = await self.bot.db.get(ctx.guild.id)
        extra = s.get("prefixes", [])
        lines = [f"**Hoofdprefix** · `{s['prefix']}`",
                 "**Extra** · " + (" ".join(f"`{p}`" for p in extra) or "geen"),
                 f"**Altijd** · {self.bot.user.mention} (mention)"]
        e = embed("\n".join(lines), title="⌨️ Prefixes")
        e.set_footer(text=f"{s['prefix']}prefix set <p> • {s['prefix']}prefix add <p> • {s['prefix']}prefix remove <p>")
        await ctx.send(embed=e)

    @staticmethod
    def _valid_prefix(p: str) -> str | None:
        if not p or len(p) > 5 or any(c.isspace() for c in p):
            return "Een prefix is 1 tot 5 tekens zonder spaties."
        if p.startswith(("<@", "<#", "@")):
            return "Gebruik geen mention als prefix."
        return None

    @prefix.command(name="set")
    @commands.has_permissions(manage_guild=True)
    async def prefix_set(self, ctx, new_prefix: str):
        """Zet de hoofdprefix."""
        if problem := self._valid_prefix(new_prefix):
            return await ctx.send(embed=err(problem))
        data = await self.bot.db.get(ctx.guild.id)
        data["prefix"] = new_prefix
        data["prefixes"] = [p for p in data.get("prefixes", []) if p != new_prefix]
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(f"Hoofdprefix is nu `{new_prefix}`"))

    @prefix.command(name="add")
    @commands.has_permissions(manage_guild=True)
    async def prefix_add(self, ctx, new_prefix: str):
        """Voeg een extra prefix toe (max 5)."""
        if problem := self._valid_prefix(new_prefix):
            return await ctx.send(embed=err(problem))
        data = await self.bot.db.get(ctx.guild.id)
        extra = data.setdefault("prefixes", [])
        if new_prefix == data["prefix"] or new_prefix in extra:
            return await ctx.send(embed=err(f"`{new_prefix}` werkt al."))
        if len(extra) >= 5:
            return await ctx.send(embed=err("Maximaal 5 extra prefixes."))
        extra.append(new_prefix)
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(f"`{new_prefix}` werkt nu ook. Prefixes: " + " ".join(f"`{p}`" for p in [data['prefix'], *extra])))

    @prefix.command(name="remove", aliases=["del", "delete"])
    @commands.has_permissions(manage_guild=True)
    async def prefix_remove(self, ctx, old_prefix: str):
        """Verwijder een extra prefix."""
        data = await self.bot.db.get(ctx.guild.id)
        extra = data.setdefault("prefixes", [])
        if old_prefix not in extra:
            return await ctx.send(embed=err(f"`{old_prefix}` is geen extra prefix." + (" De hoofdprefix verander je met `prefix set`." if old_prefix == data["prefix"] else "")))
        extra.remove(old_prefix)
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(f"`{old_prefix}` verwijderd."))

    def _targets(self) -> dict[str, str]:
        """geldige doelen voor een command-prefix: categorie (cog) of command -> nette naam"""
        out = {name.lower(): CATEGORY_NAMES.get(name, name) for name in self.bot.cogs}
        for c in self.bot.commands:
            out.setdefault(c.name, f"{c.name}")
        return out

    @commands.group(invoke_without_command=True, aliases=["cmdprefixes", "cp"])
    @commands.guild_only()
    async def cmdprefix(self, ctx):
        """Prefixes die alleen voor bepaalde commands werken, bijv. `g cf all` voor het casino."""
        data = await self.bot.db.get(ctx.guild.id)
        cps = data.get("cmd_prefixes", {})
        lines = [f"`{p} ` → " + ", ".join(f"**{t}**" for t in targets) for p, targets in cps.items()]
        e = embed("\n".join(lines) or "Geen command-prefixes.", title="⌨️ Prefix per command")
        p = ctx.clean_prefix
        e.add_field(name="Voorbeeld", value=f"`{p}cmdprefix add g casino` → `g cash`, `g cf all`, `g s 1k` werken\n"
                                            f"`{p}cmdprefix add ? ticket` → `? ticket close`", inline=False)
        e.set_footer(text=f"{p}cmdprefix add <prefix> <categorie/command...> • {p}cmdprefix remove <prefix> [categorie/command]")
        await ctx.send(embed=e)

    @cmdprefix.command(name="add")
    @commands.has_permissions(manage_guild=True)
    async def cmdprefix_add(self, ctx, prefix: str, *targets: str):
        """Laat een prefix werken voor één of meer categorieën/commands: ,cmdprefix add g casino"""
        if problem := self._valid_prefix(prefix):
            return await ctx.send(embed=err(problem))
        valid = self._targets()
        targets = [t.lower() for t in targets]
        wrong = [t for t in targets if t not in valid]
        if not targets or wrong:
            cats = ", ".join(f"`{n.lower()}`" for n in self.bot.cogs)
            return await ctx.send(embed=err((f"Onbekend: {', '.join(wrong)}. " if wrong else "") + f"Kies een categorie ({cats}) of een command."))
        data = await self.bot.db.get(ctx.guild.id)
        if prefix.lower() in (x.lower() for x in all_prefixes(data)):
            return await ctx.send(embed=err(f"`{prefix}` is al een gewone prefix en werkt dus al voor alles."))
        cps = data.setdefault("cmd_prefixes", {})
        key = next((k for k in cps if k.lower() == prefix.lower()), prefix)
        if key not in cps and len(cps) >= 10:
            return await ctx.send(embed=err("Maximaal 10 command-prefixes."))
        cps[key] = sorted(set(cps.get(key, [])) | set(targets))
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(f"`{key} ` werkt nu voor: " + ", ".join(f"**{valid[t]}**" for t in cps[key])))

    @cmdprefix.command(name="remove", aliases=["del", "delete"])
    @commands.has_permissions(manage_guild=True)
    async def cmdprefix_remove(self, ctx, prefix: str, *targets: str):
        """Haal een command-prefix weg (helemaal, of alleen voor bepaalde categorieën/commands)."""
        data = await self.bot.db.get(ctx.guild.id)
        cps = data.setdefault("cmd_prefixes", {})
        key = next((k for k in cps if k.lower() == prefix.lower()), None)
        if key is None:
            return await ctx.send(embed=err(f"`{prefix}` is geen command-prefix."))
        if targets:
            cps[key] = [t for t in cps[key] if t not in {x.lower() for x in targets}]
        if not targets or not cps[key]:
            cps.pop(key)
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(f"`{key}` aangepast." if key in cps else f"`{key}` verwijderd."))

    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(manage_guild=True)
    async def modlog(self, ctx, channel: discord.TextChannel = None):
        """Stel het mod-log kanaal in (leeg = uitzetten)."""
        await self.bot.db.update(ctx.guild.id, modlog_channel=channel.id if channel else None)
        await ctx.send(embed=ok(f"Mod-log {'ingesteld op ' + channel.mention if channel else 'uitgezet'}."))

    @commands.command()
    async def dashboard(self, ctx):
        """Link naar het web dashboard."""
        await ctx.send(embed=embed(f"🌐 Beheer de bot via: {config.DASHBOARD_URL}"))

    @commands.command(aliases=["bi", "about"])
    async def botinfo(self, ctx):
        """Informatie over de bot."""

        e = embed(title=self.bot.user.name)
        e.add_field(name="Servers", value=len(self.bot.guilds))
        e.add_field(name="Gebruikers", value=sum(g.member_count or 0 for g in self.bot.guilds))
        e.add_field(name="Uptime", value=f"<t:{int(self.started)}:R>")
        e.add_field(name="Commands", value=len(self.bot.commands))
        e.add_field(name="Latency", value=f"{round(self.bot.latency * 1000)}ms")
        e.add_field(name="discord.py", value=discord.__version__)
        e.set_thumbnail(url=self.bot.user.display_avatar.url)
        await ctx.send(embed=e)

    @commands.command(aliases=["si", "server"])
    @commands.guild_only()
    async def serverinfo(self, ctx):
        """Informatie over de server."""
        g = ctx.guild
        e = embed(title=g.name)
        e.set_thumbnail(url=g.icon.url if g.icon else None)
        e.add_field(name="Eigenaar", value=f"<@{g.owner_id}>")
        e.add_field(name="Leden", value=g.member_count)
        e.add_field(name="Aangemaakt", value=discord.utils.format_dt(g.created_at, "R"))
        e.add_field(name="Kanalen", value=f"{len(g.text_channels)} tekst • {len(g.voice_channels)} voice")
        e.add_field(name="Rollen", value=len(g.roles))
        e.add_field(name="Boosts", value=f"{g.premium_subscription_count} (level {g.premium_tier})")
        e.set_footer(text=f"ID: {g.id}")
        await ctx.send(embed=e)

    @commands.command(aliases=["ui", "whois"])
    @commands.guild_only()
    async def userinfo(self, ctx, member: discord.Member = None):
        """Informatie over een gebruiker."""
        m = member or ctx.author
        e = embed(title=str(m), color=m.color.value or config.COLOR)
        e.set_thumbnail(url=m.display_avatar.url)
        e.add_field(name="Account", value=discord.utils.format_dt(m.created_at, "R"))
        e.add_field(name="Gejoined", value=discord.utils.format_dt(m.joined_at, "R") if m.joined_at else "?")
        roles = [r.mention for r in reversed(m.roles) if r != ctx.guild.default_role]
        e.add_field(name=f"Rollen ({len(roles)})", value=" ".join(roles[:20]) or "Geen", inline=False)
        e.set_footer(text=f"ID: {m.id}")
        await ctx.send(embed=e)

    @commands.command(aliases=["av", "pfp"])
    async def avatar(self, ctx, user: discord.User = None):
        """Toon iemands avatar."""
        u = user or ctx.author
        e = embed(title=f"Avatar van {u}")
        e.set_image(url=u.display_avatar.url)
        await ctx.send(embed=e)

    @commands.command(aliases=["mc"])
    @commands.guild_only()
    async def membercount(self, ctx):
        """Aantal leden in de server."""
        g = ctx.guild
        humans = sum(1 for m in g.members if not m.bot)
        e = embed(title="Leden")
        e.add_field(name="Totaal", value=g.member_count)
        e.add_field(name="Mensen", value=humans)
        e.add_field(name="Bots", value=g.member_count - humans)
        await ctx.send(embed=e)


async def setup(bot):
    await bot.add_cog(Core(bot))
