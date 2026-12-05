import io
import random
import string
import time

import discord
from discord.ext import commands

from core.utils import embed, err, ok, parse_color

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except ImportError:  # Pillow is optioneel
    Image = None

ANSWER_TIME = 10  # seconden om de captcha/rekensom te beantwoorden, gemeten vanaf het tonen van de vraag
GRACE = 1.5  # speling voor netwerkvertraging bij het versturen van het antwoord
LATE_TEXT = "⌛ Te laat! Klik opnieuw op verifiëren voor een nieuwe code."


def late_embed() -> discord.Embed:
    return discord.Embed(description=LATE_TEXT, color=0xED4245)


def make_captcha(code: str) -> io.BytesIO | None:
    if Image is None:
        return None
    w, h = 300, 100
    img = Image.new("RGB", (w, h), (30, 31, 34))
    d = ImageDraw.Draw(img)
    for _ in range(8):
        d.line(
            [(random.randint(0, w), random.randint(0, h)), (random.randint(0, w), random.randint(0, h))],
            fill=(random.randint(80, 160),) * 3, width=2,
        )
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 46)
    except OSError:
        font = ImageFont.load_default()
    x = 20
    for ch in code:
        color = (random.randint(150, 255), random.randint(150, 255), random.randint(150, 255))
        d.text((x, random.randint(15, 35)), ch, font=font, fill=color)
        x += 42
    for _ in range(400):
        d.point((random.randint(0, w), random.randint(0, h)), fill=(200, 200, 200))
    img = img.filter(ImageFilter.SMOOTH)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return buf


class CodeModal(discord.ui.Modal):
    def __init__(self, cog: "Verify", title: str, label: str):
        super().__init__(title=title[:45])
        self.cog = cog
        self.answer = discord.ui.TextInput(label=label[:45], max_length=20, placeholder=f"Je hebt {ANSWER_TIME} seconden!")
        self.add_item(self.answer)

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.check_answer(interaction, self.answer.value)


class EnterCodeView(discord.ui.View):
    def __init__(self, cog: "Verify"):
        super().__init__(timeout=300)
        self.cog = cog

    @discord.ui.button(label="Code invoeren", style=discord.ButtonStyle.primary, emoji="⌨️")
    async def enter(self, interaction: discord.Interaction, _):
        # Geen modal meer openen als de tijd al om is: direct melden en de oude code weggooien.
        if self.cog.expired(interaction):
            return await interaction.response.send_message(embed=late_embed(), ephemeral=True)
        await interaction.response.send_modal(CodeModal(self.cog, "Captcha", "Typ de code uit de afbeelding"))


class VerifyPanel(discord.ui.View):
    """Persistente knop op het verify-paneel."""

    def __init__(self, cog: "Verify", label: str = "Verifiëren"):
        super().__init__(timeout=None)
        self.cog = cog
        self.start.label = label

    @discord.ui.button(label="Verifiëren", style=discord.ButtonStyle.success, emoji="✅", custom_id="verify:start")
    async def start(self, interaction: discord.Interaction, _):
        await self.cog.start_verification(interaction)


class Verify(commands.Cog):
    """Eigen verificatie systeem: ✅ reactie, knop, captcha (afbeelding) of rekensom."""

    def __init__(self, bot):
        self.bot = bot
        self.pending: dict[tuple[int, int], dict] = {}

    async def cog_load(self):
        self.bot.add_view(VerifyPanel(self))

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        if not ctx.author.guild_permissions.administrator:
            raise commands.MissingPermissions(["administrator"])
        return True

    # ------------- logic -------------
    async def start_verification(self, interaction: discord.Interaction):
        guild, member = interaction.guild, interaction.user
        s = (await self.bot.db.get(guild.id))["verify"]
        role = guild.get_role(s["role"] or 0)
        if not s["enabled"] or not role:
            return await interaction.response.send_message(embed=err("Verificatie is niet ingesteld."), ephemeral=True)
        if role in member.roles:
            return await interaction.response.send_message(embed=ok("Je bent al geverifieerd!"), ephemeral=True)
        min_age = int(s["min_account_age_days"] or 0)
        if min_age and (discord.utils.utcnow() - member.created_at).days < min_age:
            await self.log(guild, member, False, f"account jonger dan {min_age} dagen")
            return await interaction.response.send_message(
                embed=err(f"Je account moet minimaal **{min_age} dagen** oud zijn om te verifiëren."), ephemeral=True
            )

        mode = s["mode"]
        key = (guild.id, member.id)
        if mode == "button":
            return await self.complete(interaction, member)
        self.prune()

        if mode == "math":
            a, b = random.randint(2, 15), random.randint(2, 15)
            op = random.choice(["+", "-", "x"])
            answer = a + b if op == "+" else a - b if op == "-" else a * b
            # De vraag staat in de modal zelf, dus de 10 seconden lopen vanaf het openen van de modal.
            # (In een modal kan geen <t:..:R> getoond worden; de titel en placeholder noemen de tijd.)
            self.pending[key] = {"answer": str(answer), "expires": time.time() + ANSWER_TIME, "tries": 0}
            return await interaction.response.send_modal(
                CodeModal(self, f"Verificatie ({ANSWER_TIME} sec)", f"Hoeveel is {a} {op} {b}?")
            )

        # captcha (default)
        code = "".join(random.choices(string.ascii_uppercase.replace("O", "").replace("I", "") + "23456789", k=6))
        img = make_captcha(code)
        # Deadline pas zetten als de afbeelding klaar is: de tijd loopt vanaf het tonen van de vraag.
        deadline = time.time() + ANSWER_TIME
        self.pending[key] = {"answer": code, "expires": deadline, "tries": 0}
        e = embed(
            f"Typ de code uit de afbeelding via de knop hieronder.\n"
            f"Je hebt **{ANSWER_TIME} seconden**: verloopt <t:{round(deadline)}:R>.",
            title="🔐 Captcha",
        )
        if img:
            e.set_image(url="attachment://captcha.png")
            await interaction.response.send_message(
                embed=e, file=discord.File(img, "captcha.png"), view=EnterCodeView(self), ephemeral=True
            )
        else:
            e.description = f"Typ deze code: **`{' '.join(code)}`**\n" + e.description.split("\n", 1)[1]
            await interaction.response.send_message(embed=e, view=EnterCodeView(self), ephemeral=True)

    def prune(self):
        """Gooi verlopen codes weg zodat self.pending niet blijft groeien."""
        cutoff = time.time() - GRACE
        for k in [k for k, v in self.pending.items() if v["expires"] < cutoff]:
            del self.pending[k]

    def expired(self, interaction: discord.Interaction) -> bool:
        """True (en entry weg) als de deadline van deze gebruiker verstreken is."""
        key = (interaction.guild.id, interaction.user.id)
        data = self.pending.get(key)
        if data and time.time() > data["expires"] + GRACE:
            self.pending.pop(key, None)
            return True
        return False

    async def check_answer(self, interaction: discord.Interaction, value: str):
        if self.expired(interaction):
            await self.log(interaction.guild, interaction.user, False, "te laat geantwoord")
            return await interaction.response.send_message(embed=late_embed(), ephemeral=True)
        key = (interaction.guild.id, interaction.user.id)
        data = self.pending.get(key)
        if not data:
            return await interaction.response.send_message(
                embed=err("Je verificatie is verlopen. Klik opnieuw op de knop."), ephemeral=True
            )
        if value.strip().upper().replace(" ", "") == data["answer"].upper():
            self.pending.pop(key, None)
            return await self.complete(interaction, interaction.user)
        data["tries"] += 1
        if data["tries"] >= 3:
            self.pending.pop(key, None)
            await self.log(interaction.guild, interaction.user, False, "3x fout antwoord")
            return await interaction.response.send_message(
                embed=err("Te vaak fout. Klik opnieuw op de verificatieknop voor een nieuwe code."), ephemeral=True
            )
        await interaction.response.send_message(
            embed=err(f"Fout antwoord. Nog {3 - data['tries']} poging(en)."), ephemeral=True
        )

    async def complete(self, interaction: discord.Interaction, member: discord.Member):
        guild = interaction.guild
        s = (await self.bot.db.get(guild.id))["verify"]
        role = guild.get_role(s["role"] or 0)
        if not s["enabled"] or not role:
            return await interaction.response.send_message(embed=err("Verificatie is niet ingesteld."), ephemeral=True)
        unverified = guild.get_role(s["unverified_role"] or 0)
        try:
            await member.add_roles(role, reason="Geverifieerd")
            if unverified and unverified in member.roles:
                await member.remove_roles(unverified, reason="Geverifieerd")
        except discord.HTTPException:
            return await interaction.response.send_message(
                embed=err("Ik kan de rol niet geven. Zet mijn rol hoger dan de verify-rol."), ephemeral=True
            )
        await interaction.response.send_message(embed=ok(f"Je bent geverifieerd! Welkom in **{guild.name}**."), ephemeral=True)
        await self.log(guild, member, True)
        if s["welcome_dm"]:
            try:
                await member.send(s["welcome_dm"].replace("{user}", member.mention).replace("{server}", guild.name)[:2000])
            except discord.HTTPException:
                pass

    async def log(self, guild: discord.Guild, member: discord.Member, success: bool, reason: str = None):
        s = (await self.bot.db.get(guild.id))["verify"]
        ch = guild.get_channel(s["log_channel"] or 0)
        if not ch:
            return
        e = embed(
            f"{member.mention} (`{member.id}`)\nAccount: {discord.utils.format_dt(member.created_at, 'R')}"
            + (f"\nReden: {reason}" if reason else ""),
            title="✅ Geverifieerd" if success else "❌ Verificatie mislukt",
            color=0x57F287 if success else 0xED4245,
        )
        try:
            await ch.send(embed=e)
        except discord.HTTPException:
            pass

    async def send_panel(self, guild: discord.Guild) -> discord.Message:
        s = (await self.bot.db.get(guild.id))["verify"]
        channel = guild.get_channel(s["channel"] or 0)
        if not channel:
            raise ValueError("Geen verify kanaal ingesteld.")
        color = parse_color(s["color"])
        if not 0 <= color <= 0xFFFFFF:
            color = parse_color("#3BA2F5")
        e = discord.Embed(title=s["title"], description=s["description"], color=color)
        if s["mode"] == "reaction":
            msg = await channel.send(embed=e)
            await msg.add_reaction("✅")
        else:
            msg = await channel.send(embed=e, view=VerifyPanel(self, s["button_label"] or "Verifiëren"))
        await self.bot.db.update(guild.id, "verify", panel_message=msg.id)
        return msg

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if not payload.guild_id or str(payload.emoji) != "✅" or not payload.member or payload.member.bot:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        s = (await self.bot.db.get(guild.id))["verify"]
        if not s["enabled"] or s["mode"] != "reaction" or payload.message_id != s["panel_message"]:
            return
        member = payload.member
        role = guild.get_role(s["role"] or 0)
        if not role or role in member.roles:
            return
        min_age = int(s["min_account_age_days"] or 0)
        if min_age and (discord.utils.utcnow() - member.created_at).days < min_age:
            await self.log(guild, member, False, f"account jonger dan {min_age} dagen")
            try:
                await guild.get_channel(payload.channel_id).get_partial_message(payload.message_id).remove_reaction("✅", member)
                await member.send(f"Je account moet minimaal **{min_age} dagen** oud zijn om te verifiëren in **{guild.name}**.")
            except (discord.HTTPException, AttributeError):
                pass
            return
        unverified = guild.get_role(s["unverified_role"] or 0)
        try:
            await member.add_roles(role, reason="Geverifieerd (reactie)")
            if unverified and unverified in member.roles:
                await member.remove_roles(unverified, reason="Geverifieerd")
        except discord.HTTPException:
            return
        await self.log(guild, member, True)
        if s["welcome_dm"]:
            try:
                await member.send(s["welcome_dm"].replace("{user}", member.mention).replace("{server}", guild.name)[:2000])
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        s = (await self.bot.db.get(member.guild.id))["verify"]
        if not s["enabled"]:
            return
        role = member.guild.get_role(s["unverified_role"] or 0)
        if role:
            try:
                await member.add_roles(role, reason="Nog niet geverifieerd")
            except discord.HTTPException:
                pass

    # ------------- commands -------------
    @commands.group(invoke_without_command=True)
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def verify(self, ctx):
        """Toon de huidige verify instellingen."""
        s = (await self.bot.db.get(ctx.guild.id))["verify"]
        e = embed(title="Verificatie instellingen")
        e.add_field(name="Status", value="🟢 aan" if s["enabled"] else "🔴 uit")
        e.add_field(name="Modus", value=s["mode"])
        e.add_field(name="Kanaal", value=f"<#{s['channel']}>" if s["channel"] else "-")
        e.add_field(name="Rol", value=f"<@&{s['role']}>" if s["role"] else "-")
        e.add_field(name="Unverified rol", value=f"<@&{s['unverified_role']}>" if s["unverified_role"] else "-")
        e.add_field(name="Min. account leeftijd", value=f"{s['min_account_age_days']} dagen")
        e.add_field(name="Log", value=f"<#{s['log_channel']}>" if s["log_channel"] else "-")
        p = ctx.clean_prefix
        e.add_field(
            name="Commands",
            value=f"`{p}verify setup #kanaal @rol [reaction|button|captcha|math]`\n`{p}verify unverified @rol`\n"
            f"`{p}verify age <dagen>`\n`{p}verify log #kanaal`\n`{p}verify message Titel | Tekst`\n"
            f"`{p}verify button <tekst>`\n`{p}verify color #hex`\n`{p}verify dm <tekst>`\n`{p}verify panel`\n`{p}verify off`",
            inline=False,
        )
        await ctx.send(embed=e)

    @verify.command(name="setup")
    async def v_setup(self, ctx, channel: discord.TextChannel, role: discord.Role, mode: str = "reaction"):
        """Stel verificatie in en stuur het paneel (modus: reaction, button, captcha, math)."""
        mode = mode.lower()
        if mode not in {"reaction", "button", "captcha", "math"}:
            return await ctx.send(embed=err("Modus moet `reaction`, `button`, `captcha` of `math` zijn."))
        if role.is_default() or role.managed:
            return await ctx.send(embed=err("Deze rol kan niet als verify-rol gebruikt worden."))
        if role >= ctx.guild.me.top_role:
            return await ctx.send(embed=err("Die rol staat boven mijn hoogste rol."))
        await self.bot.db.update(ctx.guild.id, "verify", enabled=True, channel=channel.id, role=role.id, mode=mode)
        await self.send_panel(ctx.guild)
        await ctx.send(embed=ok(f"Verificatie ingesteld in {channel.mention} met rol {role.mention} (modus: {mode})."))

    @verify.command(name="unverified")
    async def v_unverified(self, ctx, role: discord.Role = None):
        """Rol die nieuwe leden krijgen tot ze geverifieerd zijn."""
        await self.bot.db.update(ctx.guild.id, "verify", unverified_role=role.id if role else None)
        await ctx.send(embed=ok("Unverified rol " + (f"ingesteld op {role.mention}." if role else "uitgezet.")))

    @verify.command(name="age")
    async def v_age(self, ctx, days: int):
        """Minimale account leeftijd in dagen."""
        days = max(0, days)
        await self.bot.db.update(ctx.guild.id, "verify", min_account_age_days=days)
        await ctx.send(embed=ok(f"Minimale account leeftijd: **{days} dagen**."))

    @verify.command(name="log")
    async def v_log(self, ctx, channel: discord.TextChannel = None):
        """Log kanaal voor verificaties."""
        await self.bot.db.update(ctx.guild.id, "verify", log_channel=channel.id if channel else None)
        await ctx.send(embed=ok("Verify log " + (f"ingesteld op {channel.mention}." if channel else "uitgezet.")))

    @verify.command(name="message")
    async def v_message(self, ctx, *, text: str):
        """Eigen paneeltekst: Titel | Beschrijving"""
        title, _, desc = text.partition("|")
        title, desc = title.strip()[:256], (desc.strip() or title.strip())[:4096]
        await self.bot.db.update(ctx.guild.id, "verify", title=title, description=desc)
        await ctx.send(embed=ok(f"Paneeltekst opgeslagen. Gebruik `{ctx.clean_prefix}verify panel` om opnieuw te sturen."))

    @verify.command(name="button")
    async def v_button(self, ctx, *, label: str):
        """Tekst op de verify knop."""
        await self.bot.db.update(ctx.guild.id, "verify", button_label=label[:80])
        await ctx.send(embed=ok("Knoptekst opgeslagen."))

    @verify.command(name="color")
    async def v_color(self, ctx, color: str):
        """Kleur van het paneel (#hex)."""
        value = parse_color(color, -1)
        if not 0 <= value <= 0xFFFFFF:
            return await ctx.send(embed=err("Ongeldige kleur. Gebruik een hex code, bv. `#3BA2F5`."))
        await self.bot.db.update(ctx.guild.id, "verify", color=color)
        await ctx.send(embed=ok("Kleur opgeslagen."))

    @verify.command(name="dm")
    async def v_dm(self, ctx, *, text: str = ""):
        """DM na verificatie ({user}, {server}). Leeg = uit."""
        await self.bot.db.update(ctx.guild.id, "verify", welcome_dm=text)
        await ctx.send(embed=ok("Welkomst-DM " + ("opgeslagen." if text else "uitgezet.")))

    @verify.command(name="panel")
    async def v_panel(self, ctx):
        """Stuur het verify paneel opnieuw."""
        try:
            await self.send_panel(ctx.guild)
        except ValueError as e:
            return await ctx.send(embed=err(str(e)))
        await ctx.message.add_reaction("✅")

    @verify.command(name="off")
    async def v_off(self, ctx):
        """Zet verificatie uit."""
        await self.bot.db.update(ctx.guild.id, "verify", enabled=False)
        await ctx.send(embed=ok("Verificatie uitgezet."))


async def setup(bot):
    await bot.add_cog(Verify(bot))
