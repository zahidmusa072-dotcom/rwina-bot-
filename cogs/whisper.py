"""Whisper: spraakberichten omzetten naar tekst + anoniem 'fluisteren' naar iemand."""
import asyncio
import io
import threading

import aiohttp
import discord
from discord.ext import commands

from core import config
from core.utils import embed, err, ok

_local_model = None
_model_lock = threading.Lock()
MAX_AUDIO_BYTES = 25 * 1024 * 1024  # limiet van de OpenAI Whisper API


def _local_transcribe(data: bytes) -> str:
    global _local_model
    from faster_whisper import WhisperModel  # optioneel: pip install faster-whisper

    with _model_lock:
        if _local_model is None:
            _local_model = WhisperModel(config.WHISPER_LOCAL_MODEL, device="cpu", compute_type="int8")
    segments, _ = _local_model.transcribe(io.BytesIO(data))
    return " ".join(s.text.strip() for s in segments)


class Whisper(commands.Cog):
    """Spraakberichten transcriberen (Whisper) en anoniem fluisteren."""

    def __init__(self, bot):
        self.bot = bot

    async def transcribe(self, attachment: discord.Attachment) -> str:
        if attachment.size > MAX_AUDIO_BYTES:
            raise RuntimeError("bestand is te groot (max 25 MB).")
        data = await attachment.read()
        if config.OPENAI_API_KEY:
            form = aiohttp.FormData()
            form.add_field("file", data, filename=attachment.filename or "voice.ogg", content_type=attachment.content_type or "audio/ogg")
            form.add_field("model", "whisper-1")
            async with aiohttp.ClientSession(trust_env=True) as s:
                async with s.post(
                    "https://api.openai.com/v1/audio/transcriptions",
                    data=form,
                    headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
                    timeout=aiohttp.ClientTimeout(total=120),
                ) as r:
                    try:
                        body = await r.json(content_type=None)
                    except ValueError:
                        body = None
                    if not isinstance(body, dict):
                        raise RuntimeError(f"onverwacht antwoord van OpenAI (HTTP {r.status})")
                    if r.status != 200:
                        raise RuntimeError((body.get("error") or {}).get("message", f"HTTP {r.status}"))
                    return (body.get("text") or "").strip()
        try:
            return await asyncio.to_thread(_local_transcribe, data)
        except ImportError:
            raise RuntimeError("Geen Whisper beschikbaar: zet OPENAI_API_KEY in .env of installeer `faster-whisper`.")

    @staticmethod
    def find_audio(message: discord.Message) -> discord.Attachment | None:
        for a in message.attachments:
            if a.is_voice_message() or (a.content_type or "").startswith(("audio/", "video/")):
                return a
        return None

    async def reply_transcript(self, message: discord.Message, attachment: discord.Attachment):
        async with message.channel.typing():
            try:
                text = await self.transcribe(attachment)
            except Exception as e:
                return await message.reply(embed=err(f"Transcriberen mislukt: {e}"), mention_author=False)
        e = embed(text[:4000] or "*(geen spraak gehoord)*", title="🎙️ Transcriptie")
        e.set_author(name=message.author.display_name, icon_url=message.author.display_avatar.url)
        await message.reply(embed=e, mention_author=False)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot or not message.flags.voice:
            return
        s = (await self.bot.db.get(message.guild.id))["whisper"]
        if s["auto_transcribe"] and (a := self.find_audio(message)):
            await self.reply_transcript(message, a)

    @commands.command(name="transcribe", aliases=["tr", "stt"])
    async def transcribe_cmd(self, ctx):
        """Reply op een spraakbericht met ,transcribe om het als tekst te zien."""
        target = ctx.message
        ref = ctx.message.reference
        if ref and ref.message_id:
            if isinstance(ref.resolved, discord.Message):
                target = ref.resolved
            else:
                try:
                    target = await ctx.channel.fetch_message(ref.message_id)
                except discord.HTTPException:
                    return await ctx.send(embed=err("Kon het bericht waarop je replyt niet vinden."))
        a = self.find_audio(target)
        if not a:
            return await ctx.send(embed=err("Reply op een spraakbericht of audiobestand."))
        await self.reply_transcript(target, a)

    @commands.command()
    @commands.guild_only()
    @commands.has_permissions(manage_guild=True)
    async def autotranscribe(self, ctx, state: bool = None):
        """Spraakberichten automatisch transcriberen (aan/uit)."""
        s = (await self.bot.db.get(ctx.guild.id))["whisper"]
        state = (not s["auto_transcribe"]) if state is None else state
        await self.bot.db.update(ctx.guild.id, "whisper", auto_transcribe=state)
        await ctx.send(embed=ok(f"Auto-transcriptie **{'aan' if state else 'uit'}**."))

    @commands.command(aliases=["fluister", "w"])
    @commands.guild_only()
    @commands.cooldown(1, 30, commands.BucketType.user)
    async def whisper(self, ctx, member: discord.Member, *, message: str):
        """Stuur iemand anoniem een bericht via DM (staff kan dit in de modlog zien)."""
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass
        if member.bot:
            return await ctx.send(embed=err("Je kunt niet fluisteren naar een bot."), delete_after=5)
        e = embed(message[:2000], title=f"🤫 Iemand fluistert je iets toe vanuit {ctx.guild.name}")
        try:
            await member.send(embed=e)
        except discord.HTTPException:
            return await ctx.send(embed=err("Die persoon heeft DMs uit staan."), delete_after=5)
        await ctx.send(embed=ok(f"Gefluisterd naar {member.display_name}."), delete_after=5)
        s = await self.bot.db.get(ctx.guild.id)
        log = ctx.guild.get_channel(s["modlog_channel"] or 0)
        if log:
            le = embed(message[:1000], title="🤫 Whisper log")
            le.add_field(name="Van", value=f"{ctx.author} (`{ctx.author.id}`)")
            le.add_field(name="Naar", value=f"{member} (`{member.id}`)")
            try:
                await log.send(embed=le)
            except discord.HTTPException:
                pass


async def setup(bot):
    await bot.add_cog(Whisper(bot))
