"""AI chat: beantwoordt vragen, praat mee in de chat en leert de stijl van de server door mee te lezen."""
import asyncio
import random
import time
from collections import defaultdict, deque

import anthropic
import discord
from discord.ext import commands

from core import config
from core.utils import all_prefixes, embed, err, ok

# Modellen die server-side refusal fallbacks ondersteunen
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}
LEARN_EVERY = 500  # na zoveel geobserveerde berichten de stijl-notities bijwerken
TRANSCRIPT_LINES = 12  # hoeveel recente chatregels de AI meekrijgt (minder = goedkoper)
REPLY_TOKENS = 400  # max lengte van een antwoord

BASE_RULES = """Je bent {bot}, de Discord bot van de server "{guild}". Je bent een gewoon onderdeel van de community.

Hoe je praat:
- Antwoord in de taal waarin je wordt aangesproken (meestal Nederlands).
- Praat zoals de mensen in deze server: neem hun toon, slang, lengte van berichten en emoji-gebruik over (zie de stijl-notities). Kort en natuurlijk, 1 tot 3 zinnen, tenzij iemand om uitleg vraagt.
- Geen opsommingen of kopjes in gewone chat. Geen "Als AI..." disclaimers.
- Je mag grapjes maken en meegaan in de vibe, maar je doet niet mee aan haat, discriminatie, pesten van specifieke mensen, of seksuele content met minderjarigen. Gebruik nooit @everyone of @here.
- Deel geen persoonlijke gegevens van mensen. Als iemand serieus vraagt of je een bot/AI bent, zeg je eerlijk ja.
- Als je iets niet weet over de server, zeg dat gewoon en verwijs naar staff of een ticket.

Basiskennis over de server en de bot:
- Server: {guild} • eigenaar: {owner}
- Prefix van de bot: `{prefix}` (bijv. `{prefix}help` voor alle commands)
- Tekstkanalen: {channels}
- Handige commands: `{prefix}help`, `{prefix}vc` (wie zit er in call), `{prefix}chat` (activiteit), `{prefix}ticket` (tickets), `{prefix}snap/tiktok/ig <naam>` (profielen), `{prefix}gstart` (giveaways, staff), `{prefix}vm` (eigen voice kanaal), `{prefix}transcribe` (spraakbericht naar tekst).
- Een ticket open je via het ticket-paneel. Verifiëren doe je via het verify-kanaal.
{persona}
Stijl-notities (wat je hebt geleerd door mee te lezen in deze server):
{style}"""


class AIChat(commands.Cog):
    """AI: vragen beantwoorden, meepraten en de server-stijl nadoen."""

    def __init__(self, bot):
        self.bot = bot
        self.client = anthropic.AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY) if config.ANTHROPIC_API_KEY else None
        self.history: dict[int, deque] = defaultdict(lambda: deque(maxlen=TRANSCRIPT_LINES))
        self.observed: dict[int, deque] = defaultdict(lambda: deque(maxlen=150))
        self.usage: dict[int, deque] = defaultdict(deque)  # tijdstippen van AI-calls per server
        self.observed_count: dict[int, int] = defaultdict(int)
        self.cooldown: dict[int, float] = {}
        self.learning: set[int] = set()
        self.locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    # ---------------- API ----------------
    def within_budget(self, guild_id: int) -> bool:
        """Max AI_MAX_PER_HOUR calls per server per uur, zodat je nooit onverwacht veel tokens verbruikt."""
        q, now = self.usage[guild_id], time.time()
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= config.AI_MAX_PER_HOUR:
            return False
        q.append(now)
        return True

    async def call(self, system: str, user: str, max_tokens: int = REPLY_TOKENS) -> str | None:
        kwargs = dict(
            model=config.AI_MODEL,
            max_tokens=max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "low"},
        )
        if config.AI_MODEL.startswith("claude-haiku"):
            kwargs["thinking"] = {"type": "disabled"}  # geen denk-tokens voor korte chat
        if config.AI_MODEL in FALLBACK_MODELS:
            kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
            resp = await self.client.beta.messages.create(**kwargs)
        else:
            resp = await self.client.messages.create(**kwargs)
        if resp.stop_reason == "refusal":
            return None
        return "".join(b.text for b in resp.content if b.type == "text").strip()

    async def system_prompt(self, guild: discord.Guild) -> str:
        data = await self.bot.db.get(guild.id)
        s = data["ai"]
        channels = ", ".join(f"#{c.name}" for c in guild.text_channels[:15])
        return BASE_RULES.format(
            bot=self.bot.user.display_name,
            guild=guild.name,
            owner=guild.owner.display_name if guild.owner else "onbekend",
            prefix=data["prefix"],
            channels=channels,
            persona=f"\nExtra persoonlijkheid ingesteld door de admins:\n{s['persona']}\n" if s["persona"] else "",
            style=s["style_notes"] or "(nog niks geleerd, praat casual en vriendelijk)",
        )

    # ---------------- leren ----------------
    async def learn_style(self, guild: discord.Guild) -> str | None:
        if guild.id in self.learning or not self.client:
            return None
        msgs = list(self.observed[guild.id])
        if len(msgs) < 30:
            return None
        if not self.within_budget(guild.id):
            return None
        self.learning.add(guild.id)
        try:
            data = await self.bot.db.get(guild.id)
            old = data["ai"]["style_notes"]
            sample = "\n".join(m[:200] for m in msgs[-150:])
            prompt = (
                "Hieronder staan recente chatberichten uit een Discord server.\n"
                f"Bestaande notities:\n{old or '(geen)'}\n\nBerichten:\n{sample}\n\n"
                "Werk de notities bij zodat een bot kan meepraten alsof hij erbij hoort. Beschrijf in maximaal 120 woorden: "
                "taal en taalmix, slang en vaste uitdrukkingen, emoji-gebruik, typische berichtlengte, terugkerende onderwerpen/grappen "
                "en de algemene vibe. Noem geen persoonlijke gegevens van individuen. Geef alleen de notities terug."
            )
            notes = await self.call("Je analyseert de schrijfstijl van een online community.", prompt, max_tokens=600)
            if notes:
                data["ai"]["style_notes"] = notes[:2000]
                await self.bot.db.save(guild.id, data)
            return notes
        except anthropic.APIError:
            return None
        finally:
            self.learning.discard(guild.id)

    # ---------------- listener ----------------
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.id == self.bot.user.id:
            return
        content = message.clean_content[:200]
        if not content and message.attachments:
            content = "[stuurt een bijlage]"
        if not content:
            return
        name = message.author.display_name
        self.history[message.channel.id].append(f"{name}: {content}")
        if message.author.bot:
            return
        data = await self.bot.db.get(message.guild.id)
        if message.content.startswith(tuple(all_prefixes(data))):
            return
        self.observed[message.guild.id].append(f"{name}: {content}")
        self.observed_count[message.guild.id] += 1
        s = data["ai"]
        if not s["enabled"] or not self.client:
            return
        if self.observed_count[message.guild.id] % LEARN_EVERY == 0:
            asyncio.create_task(self.learn_style(message.guild))

        mentioned = self.bot.user in message.mentions
        replied = bool(
            message.reference and isinstance(message.reference.resolved, discord.Message)
            and message.reference.resolved.author.id == self.bot.user.id
        )
        in_channel = message.channel.id in s["channels"]
        called = in_channel and self.bot.user.name.lower() in message.content.lower()
        joining = in_channel and not (mentioned or replied or called) and random.random() < float(s["chance"]) / 100
        if not (mentioned or replied or called or joining):
            return
        if time.time() - self.cooldown.get(message.author.id, 0) < 4:
            return
        self.cooldown[message.author.id] = time.time()
        await self.respond(message, joining)

    async def respond(self, message: discord.Message, joining: bool, question: str | None = None):
        lock = self.locks[message.channel.id]
        if lock.locked():
            return
        async with lock:
            if not self.within_budget(message.guild.id):
                if not joining:
                    await message.reply("Ik heb even genoeg gepraat, probeer het later nog eens 😴", mention_author=False)
                return
            transcript = "\n".join(self.history[message.channel.id])
            if joining:
                task = (
                    "Je leest mee in de chat. Als je iets leuks, grappigs of nuttigs toe te voegen hebt, stuur dan één kort bericht "
                    "zoals een lid van deze chat. Heb je niks toe te voegen, antwoord dan exact: [SKIP]"
                )
            else:
                task = f"{message.author.display_name} praat tegen jou: {question or message.clean_content}\nSchrijf je antwoord."
            user = f"Recente chat in #{message.channel.name}:\n{transcript}\n\n---\n{task}"
            try:
                async with message.channel.typing():
                    text = await self.call(await self.system_prompt(message.guild), user)
            except anthropic.APIError:
                if not joining:
                    await message.reply("Mijn brein hapert even, probeer zo nog eens 😅", mention_author=False)
                return
            if text is None:
                text = "Daar ga ik niet op in."
            if not text or "[SKIP]" in text:
                return
            for i in range(0, min(len(text), 4000), 2000):
                chunk = text[i:i + 2000]
                if joining:
                    await message.channel.send(chunk, allowed_mentions=discord.AllowedMentions.none())
                else:
                    await message.reply(chunk, mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    # ---------------- commands ----------------
    @commands.command(aliases=["vraag", "ai_ask"])
    @commands.guild_only()
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def ask(self, ctx, *, question: str):
        """Stel de bot een vraag."""
        if not self.client:
            return await ctx.send(embed=err("AI staat niet aan: zet `ANTHROPIC_API_KEY` in de .env."))
        await self.respond(ctx.message, False, question)

    @commands.group(name="ai", invoke_without_command=True)
    @commands.guild_only()
    async def ai_group(self, ctx):
        """AI instellingen bekijken."""
        s = (await self.bot.db.get(ctx.guild.id))["ai"]
        e = embed(title="🧠 AI chat")
        e.add_field(name="Status", value="🟢 aan" if s["enabled"] and self.client else ("🔴 uit" if self.client else "⚠️ geen API key"))
        e.add_field(name="Model", value=config.AI_MODEL)
        e.add_field(name="Meepraat-kans", value=f"{s['chance']}%")
        e.add_field(name="Meepraat-kanalen", value=" ".join(f"<#{c}>" for c in s["channels"]) or "geen (alleen bij mention/reply)", inline=False)
        e.add_field(name="Persona", value=s["persona"][:1000] or "-", inline=False)
        e.add_field(name="Geleerde stijl", value=s["style_notes"][:1000] or "nog niks", inline=False)
        p = ctx.clean_prefix
        e.set_footer(text=f"{p}ai on/off • {p}ai channel #kanaal • {p}ai chance <0-100> • {p}ai persona <tekst> • {p}ai learn • {p}ai forget")
        await ctx.send(embed=e)

    async def _admin(self, ctx) -> bool:
        if ctx.author.guild_permissions.manage_guild:
            return True
        await ctx.send(embed=err("Je hebt **Manage Server** nodig."))
        return False

    @ai_group.command(name="on")
    async def ai_on(self, ctx):
        """Zet AI aan."""
        if await self._admin(ctx):
            await self.bot.db.update(ctx.guild.id, "ai", enabled=True)
            await ctx.send(embed=ok("AI chat aan."))

    @ai_group.command(name="off")
    async def ai_off(self, ctx):
        """Zet AI uit."""
        if await self._admin(ctx):
            await self.bot.db.update(ctx.guild.id, "ai", enabled=False)
            await ctx.send(embed=ok("AI chat uit."))

    @ai_group.command(name="channel")
    async def ai_channel(self, ctx, channel: discord.TextChannel):
        """Kanaal waar de bot vrij meepraat (toggle)."""
        if not await self._admin(ctx):
            return
        data = await self.bot.db.get(ctx.guild.id)
        ch = data["ai"]["channels"]
        ch.remove(channel.id) if channel.id in ch else ch.append(channel.id)
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok("Meepraat-kanalen: " + (" ".join(f"<#{c}>" for c in ch) or "geen")))

    @ai_group.command(name="chance")
    async def ai_chance(self, ctx, percent: int):
        """Kans (%) dat de bot uit zichzelf meepraat in de meepraat-kanalen."""
        if await self._admin(ctx):
            await self.bot.db.update(ctx.guild.id, "ai", chance=max(0, min(100, percent)))
            await ctx.send(embed=ok(f"Meepraat-kans: **{percent}%**"))

    @ai_group.command(name="persona")
    async def ai_persona(self, ctx, *, text: str = ""):
        """Extra persoonlijkheid/regels voor de bot (leeg = reset)."""
        if await self._admin(ctx):
            await self.bot.db.update(ctx.guild.id, "ai", persona=text[:1500])
            await ctx.send(embed=ok("Persona " + ("opgeslagen." if text else "gereset.")))

    @ai_group.command(name="learn")
    async def ai_learn(self, ctx):
        """Laat de bot nu de stijl van de chat leren."""
        if not await self._admin(ctx):
            return
        async with ctx.typing():
            notes = await self.learn_style(ctx.guild)
        if not notes:
            return await ctx.send(embed=err("Nog te weinig berichten gezien (min. 30) of geen API key."))
        await ctx.send(embed=embed(notes[:4000], title="🧠 Geleerde stijl"))

    @ai_group.command(name="forget")
    async def ai_forget(self, ctx):
        """Wis de geleerde stijl."""
        if await self._admin(ctx):
            await self.bot.db.update(ctx.guild.id, "ai", style_notes="")
            self.observed.pop(ctx.guild.id, None)
            await ctx.send(embed=ok("Geleerde stijl gewist."))


async def setup(bot):
    await bot.add_cog(AIChat(bot))
