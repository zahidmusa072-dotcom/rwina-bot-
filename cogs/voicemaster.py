"""Eigen VoiceMaster: join-to-create kanalen met een knoppen-paneel en commands."""
import discord
from discord.ext import commands

from core.utils import embed, err, ok


async def set_everyone(channel: discord.abc.GuildChannel, **perms):
    """Pas de @everyone overwrite aan zonder de andere instellingen (lock/ghost/music) te wissen."""
    everyone = channel.guild.default_role
    ow = channel.overwrites_for(everyone)
    ow.update(**perms)
    await channel.set_permissions(everyone, overwrite=ow)


class RenameModal(discord.ui.Modal, title="Kanaal hernoemen"):
    name = discord.ui.TextInput(label="Nieuwe naam", max_length=90)

    def __init__(self, channel: discord.VoiceChannel):
        super().__init__()
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction):
        await self.channel.edit(name=self.name.value)
        await interaction.response.send_message(embed=ok(f"Hernoemd naar **{self.name.value}**."), ephemeral=True)


class LimitModal(discord.ui.Modal, title="Gebruikerslimiet"):
    limit = discord.ui.TextInput(label="Limiet (0 = geen)", max_length=2)

    def __init__(self, channel: discord.VoiceChannel):
        super().__init__()
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction):
        try:
            n = max(0, min(99, int(self.limit.value)))
        except ValueError:
            return await interaction.response.send_message(embed=err("Geef een getal."), ephemeral=True)
        await self.channel.edit(user_limit=n)
        await interaction.response.send_message(embed=ok(f"Limiet: **{n or 'geen'}**."), ephemeral=True)


class MemberSelectView(discord.ui.View):
    def __init__(self, cog: "VoiceMaster", channel: discord.VoiceChannel, mode: str):
        super().__init__(timeout=60)
        self.cog, self.channel, self.mode = cog, channel, mode
        select = discord.ui.UserSelect(placeholder="Kies gebruiker(s)…", max_values=10)
        select.callback = self.on_select
        self.add_item(select)
        self.select = select

    async def on_select(self, interaction: discord.Interaction):
        done = []
        for user in self.select.values:
            member = interaction.guild.get_member(user.id)
            if not member or member.id in (interaction.user.id, interaction.guild.me.id):
                continue
            if self.mode == "permit":
                await self.channel.set_permissions(member, connect=True, view_channel=True)
            elif self.mode == "reject":
                await self.channel.set_permissions(member, connect=False)
                if member.voice and member.voice.channel == self.channel:
                    await member.move_to(None)
            elif self.mode == "transfer":
                await self.cog.set_owner(self.channel, member, interaction.user)
                done.append(member.mention)
                break
            done.append(member.mention)
        label = {"permit": "toegelaten", "reject": "geweigerd", "transfer": "is nu eigenaar"}[self.mode]
        await interaction.response.edit_message(content=None, embed=ok(f"{', '.join(done) or 'niemand'} {label}."), view=None)


class Interface(discord.ui.View):
    """Paneel zoals het voorbeeld: 2 rijen van 5 grijze knoppen."""

    def __init__(self, cog: "VoiceMaster"):
        super().__init__(timeout=None)
        self.cog = cog

    async def _owned(self, interaction: discord.Interaction, require_owner: bool = True):
        channel = await self.cog.user_channel(interaction.user)
        if not channel:
            await interaction.response.send_message(embed=err("Je zit niet in een VoiceMaster kanaal."), ephemeral=True)
            return None
        if require_owner and await self.cog.owner_id(channel) != interaction.user.id:
            await interaction.response.send_message(embed=err("Je bent niet de eigenaar van dit kanaal."), ephemeral=True)
            return None
        return channel

    # ---- rij 1 ----
    @discord.ui.button(emoji="🔒", style=discord.ButtonStyle.secondary, custom_id="vm:lock", row=0)
    async def lock(self, i: discord.Interaction, _):
        if ch := await self._owned(i):
            await set_everyone(ch, connect=False)
            await i.response.send_message(embed=ok(f"{ch.mention} is gelocked."), ephemeral=True)

    @discord.ui.button(emoji="🔓", style=discord.ButtonStyle.secondary, custom_id="vm:unlock", row=0)
    async def unlock(self, i: discord.Interaction, _):
        if ch := await self._owned(i):
            await set_everyone(ch, connect=None)
            await i.response.send_message(embed=ok(f"{ch.mention} is unlocked."), ephemeral=True)

    @discord.ui.button(emoji="👻", style=discord.ButtonStyle.secondary, custom_id="vm:ghost", row=0)
    async def ghost(self, i: discord.Interaction, _):
        if ch := await self._owned(i):
            await set_everyone(ch, view_channel=False)
            await i.response.send_message(embed=ok(f"{ch.mention} is verborgen."), ephemeral=True)

    @discord.ui.button(emoji="👁️", style=discord.ButtonStyle.secondary, custom_id="vm:reveal", row=0)
    async def reveal(self, i: discord.Interaction, _):
        if ch := await self._owned(i):
            await set_everyone(ch, view_channel=None)
            await i.response.send_message(embed=ok(f"{ch.mention} is weer zichtbaar."), ephemeral=True)

    @discord.ui.button(emoji="🎙️", style=discord.ButtonStyle.secondary, custom_id="vm:claim", row=0)
    async def claim(self, i: discord.Interaction, _):
        ch = await self._owned(i, require_owner=False)
        if not ch:
            return
        owner = i.guild.get_member(await self.cog.owner_id(ch) or 0)
        if owner and owner in ch.members:
            return await i.response.send_message(embed=err(f"{owner.mention} zit nog in het kanaal."), ephemeral=True)
        await self.cog.set_owner(ch, i.user, owner)
        await i.response.send_message(embed=ok("Je bent nu de eigenaar van dit kanaal."), ephemeral=True)

    # ---- rij 2 ----
    @discord.ui.button(emoji="🔌", style=discord.ButtonStyle.secondary, custom_id="vm:disconnect", row=1)
    async def disconnect(self, i: discord.Interaction, _):
        if ch := await self._owned(i):
            await i.response.send_message("Wie wil je disconnecten?", view=MemberSelectView(self.cog, ch, "reject"), ephemeral=True)

    @discord.ui.button(emoji="🎵", style=discord.ButtonStyle.secondary, custom_id="vm:music", row=1)
    async def music(self, i: discord.Interaction, _):
        """Music mode: alleen eigenaar + bots praten, maximale bitrate."""
        ch = await self._owned(i)
        if not ch:
            return
        ow = ch.overwrites_for(i.guild.default_role)
        if ow.speak is False:
            ow.speak = None
            await ch.set_permissions(i.guild.default_role, overwrite=ow)
            await ch.edit(bitrate=min(64000, int(i.guild.bitrate_limit)))
            return await i.response.send_message(embed=ok("🎵 Music mode **uit**."), ephemeral=True)
        ow.speak = False
        await ch.set_permissions(i.guild.default_role, overwrite=ow)
        for m in ch.members:
            if m.bot:
                await ch.set_permissions(m, speak=True, connect=True)
        await ch.edit(bitrate=int(i.guild.bitrate_limit))
        await i.response.send_message(
            embed=ok("🎵 Music mode **aan**: alleen jij en bots kunnen praten, bitrate op maximaal."), ephemeral=True
        )

    @discord.ui.button(emoji="ℹ️", style=discord.ButtonStyle.secondary, custom_id="vm:info", row=1)
    async def info(self, i: discord.Interaction, _):
        ch = await self._owned(i, require_owner=False)
        if not ch:
            return
        owner = await self.cog.owner_id(ch)
        ow = ch.overwrites_for(i.guild.default_role)
        e = embed(title=ch.name)
        e.add_field(name="Eigenaar", value=f"<@{owner}>")
        e.add_field(name="Leden", value=f"{len(ch.members)}/{ch.user_limit or '∞'}")
        e.add_field(name="Bitrate", value=f"{ch.bitrate // 1000}kbps")
        e.add_field(name="Gelocked", value="✅" if ow.connect is False else "❌")
        e.add_field(name="Verborgen", value="✅" if ow.view_channel is False else "❌")
        e.add_field(name="Music mode", value="✅" if ow.speak is False else "❌")
        e.add_field(name="Aangemaakt", value=discord.utils.format_dt(ch.created_at, "R"))
        await i.response.send_message(embed=e, ephemeral=True)

    @discord.ui.button(emoji="➕", style=discord.ButtonStyle.secondary, custom_id="vm:increase", row=1)
    async def increase(self, i: discord.Interaction, _):
        if ch := await self._owned(i):
            new = min(99, (ch.user_limit or len(ch.members)) + 1)
            await ch.edit(user_limit=new)
            await i.response.send_message(embed=ok(f"Limiet verhoogd naar **{new}**."), ephemeral=True)

    @discord.ui.button(emoji="➖", style=discord.ButtonStyle.secondary, custom_id="vm:decrease", row=1)
    async def decrease(self, i: discord.Interaction, _):
        if ch := await self._owned(i):
            if not ch.user_limit:
                return await i.response.send_message(embed=err("Er is geen limiet om te verlagen."), ephemeral=True)
            new = ch.user_limit - 1
            await ch.edit(user_limit=new)
            await i.response.send_message(embed=ok(f"Limiet verlaagd naar **{new or 'geen'}**."), ephemeral=True)


INTERFACE_USAGE = [
    ("🔒", "Lock", "the voice channel"),
    ("🔓", "Unlock", "the voice channel"),
    ("👻", "Ghost", "the voice channel"),
    ("👁️", "Reveal", "the voice channel"),
    ("🎙️", "Claim", "the voice channel"),
    ("🔌", "Disconnect", "a member"),
    ("🎵", "Toggle", "music mode"),
    ("ℹ️", "View", "channel information"),
    ("➕", "Increase", "the user limit"),
    ("➖", "Decrease", "the user limit"),
]


class VoiceMaster(commands.Cog):
    """Join-to-create voice kanalen met eigen beheer."""

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.bot.add_view(Interface(self))

    async def cog_check(self, ctx):
        # Subcommands erven de guild_only van de group niet (invoke_without_command=True).
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    # ---------------- helpers ----------------
    async def owner_id(self, channel: discord.abc.GuildChannel) -> int | None:
        row = await self.bot.db.fetchone("SELECT owner_id FROM vm_channels WHERE channel_id=?", channel.id)
        return row["owner_id"] if row else None

    async def user_channel(self, member: discord.Member) -> discord.VoiceChannel | None:
        if not member.voice or not member.voice.channel:
            return None
        ch = member.voice.channel
        return ch if await self.owner_id(ch) is not None else None

    async def set_owner(self, channel: discord.VoiceChannel, new: discord.Member, old: discord.Member | None):
        if old:
            await channel.set_permissions(old, overwrite=None)
        await channel.set_permissions(new, connect=True, view_channel=True, manage_channels=True, move_members=True, speak=True)
        await self.bot.db.execute("UPDATE vm_channels SET owner_id=? WHERE channel_id=?", new.id, channel.id)

    async def setup_guild(self, guild: discord.Guild) -> tuple[discord.VoiceChannel, discord.TextChannel]:
        category = await guild.create_category("Voice Channels", reason="VoiceMaster setup")
        join = await guild.create_voice_channel("➕ Join to Create", category=category)
        interface = await guild.create_text_channel(
            "interface", category=category,
            overwrites={guild.default_role: discord.PermissionOverwrite(send_messages=False)},
        )
        await self.bot.db.update(guild.id, "voicemaster", category=category.id, join_channel=join.id, interface_channel=interface.id)
        await self.send_interface(interface)
        return join, interface

    async def send_interface(self, channel: discord.TextChannel):
        e = discord.Embed(
            title="VoiceMaster Interface",
            description="Use the buttons below to control your voice channel.",
            color=0x2B2D31,
        )
        e.add_field(
            name="Button Usage",
            value="\n".join(f"{emoji} — `{word}` {rest}" for emoji, word, rest in INTERFACE_USAGE),
            inline=False,
        )
        if channel.guild.icon:
            e.set_thumbnail(url=channel.guild.icon.url)
        elif self.bot.user:
            e.set_thumbnail(url=self.bot.user.display_avatar.url)
        await channel.send(embed=e, view=Interface(self))

    # ---------------- listener ----------------
    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        s = (await self.bot.db.get(member.guild.id))["voicemaster"]
        if not member.bot and after.channel and after.channel.id == s["join_channel"]:
            ch = None
            for row in await self.bot.db.fetchall(
                "SELECT channel_id FROM vm_channels WHERE guild_id=? AND owner_id=?", member.guild.id, member.id
            ):
                ch = member.guild.get_channel(row["channel_id"])
                if ch:
                    break
                # kanaal bestaat niet meer (bv. verwijderd terwijl de bot offline was)
                await self.bot.db.execute("DELETE FROM vm_channels WHERE channel_id=?", row["channel_id"])
            if ch:
                try:
                    await member.move_to(ch)
                except discord.HTTPException:
                    pass
            else:
                category = member.guild.get_channel(s["category"] or 0) or after.channel.category
                name = s["default_name"].replace("{user}", member.display_name)[:95]
                try:
                    ch = await member.guild.create_voice_channel(
                        name, category=category, user_limit=int(s["default_limit"] or 0),
                        overwrites={
                            **(category.overwrites if category else {}),
                            member: discord.PermissionOverwrite(connect=True, view_channel=True, manage_channels=True, move_members=True, speak=True),
                            member.guild.me: discord.PermissionOverwrite(connect=True, view_channel=True, manage_channels=True, move_members=True),
                        },
                        reason="VoiceMaster",
                    )
                    await self.bot.db.execute(
                        "INSERT OR REPLACE INTO vm_channels (channel_id, guild_id, owner_id) VALUES (?,?,?)", ch.id, member.guild.id, member.id
                    )
                except discord.HTTPException:
                    ch = None
                if ch:
                    try:
                        await member.move_to(ch)
                    except discord.HTTPException:
                        # lid was al weg (of verplaatsen mislukte): geen leeg kanaal laten staan
                        try:
                            await ch.delete(reason="VoiceMaster: leeg")
                        except discord.HTTPException:
                            pass
                        await self.bot.db.execute("DELETE FROM vm_channels WHERE channel_id=?", ch.id)
        if before.channel and before.channel != after.channel and not before.channel.members:
            if await self.owner_id(before.channel) is not None:
                try:
                    await before.channel.delete(reason="VoiceMaster: leeg")
                except discord.HTTPException:
                    pass
                await self.bot.db.execute("DELETE FROM vm_channels WHERE channel_id=?", before.channel.id)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        await self.bot.db.execute("DELETE FROM vm_channels WHERE channel_id=?", channel.id)

    # ---------------- commands ----------------
    async def _require(self, ctx, owner: bool = True) -> discord.VoiceChannel | None:
        ch = await self.user_channel(ctx.author)
        if not ch:
            await ctx.send(embed=err("Je zit niet in een VoiceMaster kanaal."))
            return None
        if owner and await self.owner_id(ch) != ctx.author.id:
            await ctx.send(embed=err("Je bent niet de eigenaar van dit kanaal."))
            return None
        return ch

    @commands.group(aliases=["vm", "voice"], invoke_without_command=True)
    @commands.guild_only()
    async def voicemaster(self, ctx):
        """VoiceMaster commands."""
        await ctx.invoke(self.bot.get_command("help"), command="voicemaster")

    @voicemaster.command(name="setup")
    @commands.has_permissions(administrator=True)
    @commands.bot_has_permissions(manage_channels=True, move_members=True)
    async def vm_setup(self, ctx):
        """Maak de join-to-create kanalen + interface aan."""
        join, interface = await self.setup_guild(ctx.guild)
        await ctx.send(embed=ok(f"VoiceMaster klaar! Join {join.mention} om een kanaal te maken. Paneel: {interface.mention}"))

    @voicemaster.command(name="reset")
    @commands.has_permissions(administrator=True)
    async def vm_reset(self, ctx):
        """Verwijder de VoiceMaster configuratie."""
        await self.bot.db.update(ctx.guild.id, "voicemaster", category=None, join_channel=None, interface_channel=None)
        await ctx.send(embed=ok("VoiceMaster gereset. (Kanalen kun je handmatig verwijderen.)"))

    @voicemaster.command(name="defaultname")
    @commands.has_permissions(administrator=True)
    async def vm_defaultname(self, ctx, *, name: str):
        """Standaard kanaalnaam, gebruik {user}."""
        await self.bot.db.update(ctx.guild.id, "voicemaster", default_name=name)
        await ctx.send(embed=ok(f"Standaard naam: `{name}`"))

    @voicemaster.command(name="defaultlimit")
    @commands.has_permissions(administrator=True)
    async def vm_defaultlimit(self, ctx, limit: int):
        """Standaard gebruikerslimiet (0 = geen)."""
        limit = max(0, min(99, limit))
        await self.bot.db.update(ctx.guild.id, "voicemaster", default_limit=limit)
        await ctx.send(embed=ok(f"Standaard limiet: **{limit}**"))

    @voicemaster.command(name="lock")
    async def vm_lock(self, ctx):
        """Lock je kanaal."""
        if ch := await self._require(ctx):
            await set_everyone(ch, connect=False)
            await ctx.send(embed=ok("🔒 Gelocked."))

    @voicemaster.command(name="unlock")
    async def vm_unlock(self, ctx):
        """Unlock je kanaal."""
        if ch := await self._require(ctx):
            await set_everyone(ch, connect=None)
            await ctx.send(embed=ok("🔓 Unlocked."))

    @voicemaster.command(name="hide", aliases=["ghost"])
    async def vm_hide(self, ctx):
        """Verberg je kanaal."""
        if ch := await self._require(ctx):
            await set_everyone(ch, view_channel=False)
            await ctx.send(embed=ok("👻 Verborgen."))

    @voicemaster.command(name="reveal", aliases=["unhide", "unghost"])
    async def vm_reveal(self, ctx):
        """Maak je kanaal zichtbaar."""
        if ch := await self._require(ctx):
            await set_everyone(ch, view_channel=None)
            await ctx.send(embed=ok("👁️ Zichtbaar."))

    @voicemaster.command(name="name", aliases=["rename"])
    async def vm_name(self, ctx, *, name: str):
        """Hernoem je kanaal."""
        if ch := await self._require(ctx):
            await ch.edit(name=name[:95])
            await ctx.send(embed=ok(f"Hernoemd naar **{name[:95]}**."))

    @voicemaster.command(name="limit")
    async def vm_limit(self, ctx, limit: int):
        """Zet een gebruikerslimiet (0 = geen)."""
        if ch := await self._require(ctx):
            limit = max(0, min(99, limit))
            await ch.edit(user_limit=limit)
            await ctx.send(embed=ok(f"Limiet: **{limit or 'geen'}**"))

    @voicemaster.command(name="bitrate")
    async def vm_bitrate(self, ctx, kbps: int):
        """Wijzig de bitrate (kbps)."""
        if ch := await self._require(ctx):
            br = max(8000, min(kbps * 1000, int(ctx.guild.bitrate_limit)))
            await ch.edit(bitrate=br)
            await ctx.send(embed=ok(f"Bitrate: **{br // 1000}kbps**"))

    @voicemaster.command(name="permit", aliases=["allow"])
    async def vm_permit(self, ctx, member: discord.Member):
        """Laat iemand toe in je kanaal."""
        if member.id in (ctx.author.id, ctx.guild.me.id):
            return await ctx.send(embed=err("Dat kan niet bij jezelf of bij mij."))
        if ch := await self._require(ctx):
            await ch.set_permissions(member, connect=True, view_channel=True)
            await ctx.send(embed=ok(f"{member.mention} mag erin."))

    @voicemaster.command(name="reject", aliases=["deny", "kick"])
    async def vm_reject(self, ctx, member: discord.Member):
        """Weiger iemand (en kick uit je kanaal)."""
        if member.id in (ctx.author.id, ctx.guild.me.id):
            return await ctx.send(embed=err("Dat kan niet bij jezelf of bij mij."))
        if ch := await self._require(ctx):
            await ch.set_permissions(member, connect=False)
            if member.voice and member.voice.channel == ch:
                await member.move_to(None)
            await ctx.send(embed=ok(f"{member.mention} is geweigerd."))

    @voicemaster.command(name="claim")
    async def vm_claim(self, ctx):
        """Claim een kanaal als de eigenaar weg is."""
        ch = await self._require(ctx, owner=False)
        if not ch:
            return
        owner = ctx.guild.get_member(await self.owner_id(ch) or 0)
        if owner and owner in ch.members:
            return await ctx.send(embed=err(f"{owner.mention} zit nog in het kanaal."))
        await self.set_owner(ch, ctx.author, owner)
        await ctx.send(embed=ok("👑 Je bent nu de eigenaar."))

    @voicemaster.command(name="transfer")
    async def vm_transfer(self, ctx, member: discord.Member):
        """Geef je kanaal aan iemand anders."""
        if ch := await self._require(ctx):
            if member not in ch.members:
                return await ctx.send(embed=err("Die persoon zit niet in je kanaal."))
            await self.set_owner(ch, member, ctx.author)
            await ctx.send(embed=ok(f"{member.mention} is nu eigenaar."))

    @voicemaster.command(name="interface")
    @commands.has_permissions(administrator=True)
    async def vm_interface(self, ctx, channel: discord.TextChannel = None):
        """Stuur het knoppenpaneel opnieuw."""
        await self.send_interface(channel or ctx.channel)


async def setup(bot):
    await bot.add_cog(VoiceMaster(bot))
