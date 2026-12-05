import asyncio
import io

import discord
from discord.ext import commands

from core.ui import card_text
from core.utils import embed, err, now, ok


async def build_transcript(channel: discord.TextChannel) -> io.BytesIO:
    lines = [f"Transcript van #{channel.name} ({channel.guild.name})", "=" * 60]
    async for m in channel.history(limit=None, oldest_first=True):
        content = m.content or ""
        if m.embeds:
            content += " " + " ".join(f"[embed: {e.title or ''} {e.description or ''}]" for e in m.embeds)
        if m.flags.components_v2:
            content += " " + card_text(m)
        if m.attachments:
            content += " " + " ".join(f"[bijlage: {a.url}]" for a in m.attachments)
        lines.append(f"[{m.created_at:%Y-%m-%d %H:%M}] {m.author} ({m.author.id}): {content.strip()}")
    return io.BytesIO("\n".join(lines).encode())


class ReasonModal(discord.ui.Modal, title="Ticket openen"):
    reason = discord.ui.TextInput(label="Waarmee kunnen we je helpen?", style=discord.TextStyle.paragraph, max_length=800)

    def __init__(self, cog: "Tickets", topic: str | None):
        super().__init__()
        self.cog = cog
        self.topic = topic

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.open_ticket(interaction, self.topic, self.reason.value)


class TopicSelect(discord.ui.Select):
    def __init__(self, cog: "Tickets", topics: list[dict]):
        self.cog = cog
        super().__init__(
            placeholder="Kies een onderwerp…",
            options=[
                discord.SelectOption(label=t["name"][:100], description=(t.get("description") or "")[:100] or None)
                for t in topics[:25]
            ],
        )

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(ReasonModal(self.cog, self.values[0]))


class PanelView(discord.ui.View):
    def __init__(self, cog: "Tickets"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Ticket openen", emoji="🎫", style=discord.ButtonStyle.primary, custom_id="ticket:open")
    async def open(self, interaction: discord.Interaction, _):
        s = (await self.cog.bot.db.get(interaction.guild.id))["tickets"]
        if s["topics"]:
            view = discord.ui.View(timeout=120)
            view.add_item(TopicSelect(self.cog, s["topics"]))
            return await interaction.response.send_message("Waar gaat je ticket over?", view=view, ephemeral=True)
        await interaction.response.send_modal(ReasonModal(self.cog, None))


class TicketControls(discord.ui.View):
    def __init__(self, cog: "Tickets"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Sluiten", emoji="🔒", style=discord.ButtonStyle.danger, custom_id="ticket:close")
    async def close(self, interaction: discord.Interaction, _):
        row = await self.cog.bot.db.fetchone(
            "SELECT owner_id FROM tickets WHERE channel_id=? AND closed=0", interaction.channel.id
        )
        if not row:
            return await interaction.response.send_message(embed=err("Dit is geen open ticket."), ephemeral=True)
        if row["owner_id"] != interaction.user.id and not await self.cog.is_support(interaction.user):
            return await interaction.response.send_message(embed=err("Je kunt dit ticket niet sluiten."), ephemeral=True)
        view = discord.ui.View(timeout=60)
        confirm = discord.ui.Button(label="Ja, sluiten", style=discord.ButtonStyle.danger)

        async def do_close(i: discord.Interaction):
            await i.response.defer()
            if not await self.cog.close_ticket(i.channel, i.user):
                await i.followup.send(embed=err("Dit ticket is al gesloten."), ephemeral=True)

        confirm.callback = do_close
        view.add_item(confirm)
        await interaction.response.send_message("Weet je zeker dat je dit ticket wilt sluiten?", view=view, ephemeral=True)

    @discord.ui.button(label="Claimen", emoji="🙋", style=discord.ButtonStyle.secondary, custom_id="ticket:claim")
    async def claim(self, interaction: discord.Interaction, _):
        if not await self.cog.is_support(interaction.user):
            return await interaction.response.send_message(embed=err("Alleen staff kan tickets claimen."), ephemeral=True)
        row = await self.cog.bot.db.fetchone("SELECT claimed_by FROM tickets WHERE channel_id=?", interaction.channel.id)
        if not row:
            return await interaction.response.send_message(embed=err("Dit is geen ticket."), ephemeral=True)
        if row["claimed_by"]:
            return await interaction.response.send_message(embed=err(f"Al geclaimd door <@{row['claimed_by']}>."), ephemeral=True)
        cur = await self.cog.bot.db.execute(
            "UPDATE tickets SET claimed_by=? WHERE channel_id=? AND claimed_by IS NULL", interaction.user.id, interaction.channel.id
        )
        if not cur.rowcount:
            return await interaction.response.send_message(embed=err("Dit ticket is al geclaimd."), ephemeral=True)
        await interaction.response.send_message(embed=ok(f"Ticket geclaimd door {interaction.user.mention}."))


class Tickets(commands.Cog):
    """Ticket systeem met paneel, onderwerpen, claimen en transcripts."""

    def __init__(self, bot):
        self.bot = bot
        self.locks: dict[int, asyncio.Lock] = {}

    async def cog_load(self):
        self.bot.add_view(PanelView(self))
        self.bot.add_view(TicketControls(self))

    async def cog_check(self, ctx):
        # Subcommands erven de guild_only van de group niet (invoke_without_command=True).
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    async def is_open_ticket(self, channel) -> bool:
        row = await self.bot.db.fetchone("SELECT 1 FROM tickets WHERE channel_id=? AND closed=0", channel.id)
        return row is not None

    async def is_support(self, member: discord.Member) -> bool:
        if member.guild_permissions.manage_channels:
            return True
        s = (await self.bot.db.get(member.guild.id))["tickets"]
        return any(r.id in s["support_roles"] for r in member.roles)

    async def open_ticket(self, interaction: discord.Interaction, topic: str | None, reason: str):
        guild, user = interaction.guild, interaction.user
        lock = self.locks.setdefault(guild.id, asyncio.Lock())
        async with lock:
            data = await self.bot.db.get(guild.id)
            s = data["tickets"]
            rows = await self.bot.db.fetchall(
                "SELECT channel_id FROM tickets WHERE guild_id=? AND owner_id=? AND closed=0", guild.id, user.id
            )
            open_count = 0
            for r in rows:
                if guild.get_channel(r["channel_id"]):
                    open_count += 1
                else:  # kanaal is weg (bv. verwijderd terwijl de bot offline was)
                    await self.bot.db.execute("UPDATE tickets SET closed=1 WHERE channel_id=?", r["channel_id"])
            if open_count >= max(1, int(s["max_open"])):
                return await interaction.response.send_message(embed=err("Je hebt al een open ticket."), ephemeral=True)
            await interaction.response.defer(ephemeral=True, thinking=True)
            s["counter"] = int(s["counter"]) + 1
            await self.bot.db.save(guild.id, data)

            category = guild.get_channel(s["category"] or 0)
            overwrites = {
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                user: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True, read_message_history=True),
                guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True),
            }
            for rid in s["support_roles"]:
                role = guild.get_role(rid)
                if role:
                    overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
            name = f"ticket-{s['counter']:04d}-{user.name}"[:90]
            try:
                channel = await guild.create_text_channel(
                    name, category=category if isinstance(category, discord.CategoryChannel) else None,
                    overwrites=overwrites, topic=f"Ticket van {user} ({user.id}) • {topic or 'algemeen'}",
                    reason="Ticket geopend",
                )
            except discord.Forbidden:
                return await interaction.followup.send(embed=err("Ik mis permissies om kanalen te maken."), ephemeral=True)
            except discord.HTTPException:
                return await interaction.followup.send(
                    embed=err("Kon het ticket kanaal niet aanmaken (is de categorie vol?)."), ephemeral=True
                )

            await self.bot.db.execute(
                "INSERT INTO tickets (channel_id, guild_id, owner_id, topic, created_at) VALUES (?,?,?,?,?)",
                channel.id, guild.id, user.id, topic, now(),
            )
        e = embed(s["welcome_message"].replace("{user}", user.mention), title=f"🎫 Ticket #{s['counter']:04d}")
        if topic:
            e.add_field(name="Onderwerp", value=topic)
        e.add_field(name="Vraag", value=reason[:1024], inline=False)
        pings = " ".join(f"<@&{r}>" for r in s["support_roles"])
        await channel.send(
            content=f"{user.mention} {pings}", embed=e, view=TicketControls(self),
            allowed_mentions=discord.AllowedMentions(users=True, roles=True),
        )
        await interaction.followup.send(embed=ok(f"Je ticket is aangemaakt: {channel.mention}"), ephemeral=True)

    async def close_ticket(self, channel: discord.TextChannel, closer: discord.abc.User):
        row = await self.bot.db.fetchone("SELECT * FROM tickets WHERE channel_id=?", channel.id)
        if not row:
            return False
        # Atomisch markeren als gesloten, zodat dubbel klikken niet twee keer sluit.
        cur = await self.bot.db.execute("UPDATE tickets SET closed=1 WHERE channel_id=? AND closed=0", channel.id)
        if not cur.rowcount:
            return False
        s = (await self.bot.db.get(channel.guild.id))["tickets"]
        await channel.send(embed=embed(f"🔒 Ticket wordt gesloten door {closer.mention}…"))
        transcript = await build_transcript(channel)
        data = transcript.getvalue()
        log = channel.guild.get_channel(s["log_channel"] or 0)
        info = embed(title="Ticket gesloten")
        info.add_field(name="Ticket", value=channel.name)
        info.add_field(name="Eigenaar", value=f"<@{row['owner_id']}>")
        info.add_field(name="Gesloten door", value=closer.mention)
        info.add_field(name="Geclaimd door", value=f"<@{row['claimed_by']}>" if row["claimed_by"] else "-")
        info.add_field(name="Geopend", value=f"<t:{row['created_at']}:R>")
        if log:
            try:
                await log.send(embed=info, file=discord.File(io.BytesIO(data), f"{channel.name}.txt"))
            except discord.HTTPException:
                pass
        owner = channel.guild.get_member(row["owner_id"])
        if owner:
            try:
                await owner.send(embed=info, file=discord.File(io.BytesIO(data), f"{channel.name}.txt"))
            except discord.HTTPException:
                pass
        await asyncio.sleep(4)
        try:
            await channel.delete(reason=f"Ticket gesloten door {closer}")
        except discord.HTTPException:
            pass
        return True

    async def send_panel(self, channel: discord.TextChannel):
        s = (await self.bot.db.get(channel.guild.id))["tickets"]
        e = embed(s["panel_description"], title=s["panel_title"])
        if s["topics"]:
            e.add_field(
                name="Onderwerpen",
                value="\n".join(f"• **{t['name']}** {t.get('description') or ''}" for t in s["topics"])[:1024],
            )
        return await channel.send(embed=e, view=PanelView(self))

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        await self.bot.db.execute("UPDATE tickets SET closed=1 WHERE channel_id=?", channel.id)

    # ---------------- commands ----------------
    @commands.group(aliases=["t"], invoke_without_command=True)
    @commands.guild_only()
    async def ticket(self, ctx):
        """Ticket commands."""
        await ctx.invoke(self.bot.get_command("help"), command="ticket")

    @ticket.command(name="setup")
    @commands.has_permissions(administrator=True)
    async def t_setup(self, ctx, channel: discord.TextChannel, category: discord.CategoryChannel = None):
        """Stuur het ticket paneel en stel de categorie in."""
        if category:
            await self.bot.db.update(ctx.guild.id, "tickets", category=category.id)
        await self.send_panel(channel)
        await ctx.send(embed=ok(f"Ticket paneel gestuurd naar {channel.mention}."))

    @ticket.command(name="supportrole", aliases=["staff"])
    @commands.has_permissions(administrator=True)
    async def t_support(self, ctx, role: discord.Role):
        """Voeg een support rol toe of haal hem weg (toggle)."""
        data = await self.bot.db.get(ctx.guild.id)
        roles = data["tickets"]["support_roles"]
        if role.id in roles:
            roles.remove(role.id)
            msg = f"{role.mention} is geen support rol meer."
        else:
            roles.append(role.id)
            msg = f"{role.mention} is nu een support rol."
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(msg))

    @ticket.command(name="log")
    @commands.has_permissions(administrator=True)
    async def t_log(self, ctx, channel: discord.TextChannel = None):
        """Kanaal voor transcripts."""
        await self.bot.db.update(ctx.guild.id, "tickets", log_channel=channel.id if channel else None)
        await ctx.send(embed=ok("Ticket log " + (f"ingesteld op {channel.mention}." if channel else "uitgezet.")))

    @ticket.command(name="topic")
    @commands.has_permissions(administrator=True)
    async def t_topic(self, ctx, action: str, *, text: str):
        """Onderwerpen: ,ticket topic add Naam | beschrijving  /  ,ticket topic remove Naam"""
        data = await self.bot.db.get(ctx.guild.id)
        topics = data["tickets"]["topics"]
        name, _, desc = text.partition("|")
        name = name.strip()
        if action.lower() == "add":
            if len(topics) >= 25:
                return await ctx.send(embed=err("Maximaal 25 onderwerpen."))
            name = name[:100]
            if not name:
                return await ctx.send(embed=err("Geef een naam op voor het onderwerp."))
            if any(t["name"].lower() == name.lower() for t in topics):
                return await ctx.send(embed=err("Dat onderwerp bestaat al."))
            topics.append({"name": name, "description": desc.strip()[:100]})
        elif action.lower() in {"remove", "del"}:
            data["tickets"]["topics"] = [t for t in topics if t["name"].lower() != name.lower()]
        else:
            return await ctx.send(embed=err("Gebruik `add` of `remove`."))
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok("Onderwerpen bijgewerkt. Stuur het paneel opnieuw om het te tonen."))

    @ticket.command(name="close")
    async def t_close(self, ctx):
        """Sluit het huidige ticket."""
        row = await self.bot.db.fetchone("SELECT owner_id FROM tickets WHERE channel_id=? AND closed=0", ctx.channel.id)
        if not row:
            return await ctx.send(embed=err("Dit is geen open ticket."))
        if row["owner_id"] != ctx.author.id and not await self.is_support(ctx.author):
            return await ctx.send(embed=err("Je kunt dit ticket niet sluiten."))
        await self.close_ticket(ctx.channel, ctx.author)

    @ticket.command(name="add")
    async def t_add(self, ctx, member: discord.Member):
        """Voeg iemand toe aan het ticket."""
        if not await self.is_support(ctx.author):
            return await ctx.send(embed=err("Alleen staff."))
        if not await self.is_open_ticket(ctx.channel):
            return await ctx.send(embed=err("Dit is geen open ticket."))
        await ctx.channel.set_permissions(member, view_channel=True, send_messages=True, read_message_history=True)
        await ctx.send(embed=ok(f"{member.mention} toegevoegd aan het ticket."))

    @ticket.command(name="remove")
    async def t_remove(self, ctx, member: discord.Member):
        """Haal iemand uit het ticket."""
        if not await self.is_support(ctx.author):
            return await ctx.send(embed=err("Alleen staff."))
        if not await self.is_open_ticket(ctx.channel):
            return await ctx.send(embed=err("Dit is geen open ticket."))
        await ctx.channel.set_permissions(member, overwrite=None)
        await ctx.send(embed=ok(f"{member.mention} verwijderd uit het ticket."))

    @ticket.command(name="rename")
    async def t_rename(self, ctx, *, name: str):
        """Hernoem het ticket kanaal."""
        if not await self.is_support(ctx.author):
            return await ctx.send(embed=err("Alleen staff."))
        if not await self.is_open_ticket(ctx.channel):
            return await ctx.send(embed=err("Dit is geen open ticket."))
        await ctx.channel.edit(name=name[:100])
        await ctx.message.add_reaction("✅")


async def setup(bot):
    await bot.add_cog(Tickets(bot))
