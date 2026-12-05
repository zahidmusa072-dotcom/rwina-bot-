"""Social media: automatische video-reposter + profiel lookups (,snap ,tiktok ,instagram)."""
import asyncio
import html as htmllib
import json
import logging
import os
import re
import shutil
import tempfile
import threading

import aiohttp
import discord
from discord.ext import commands

from core import config
from core.utils import err, human_number, ok

log = logging.getLogger("social")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

LINK_RE = re.compile(
    r"https?://(?:www\.|vm\.|vt\.|m\.)?(?:"
    r"tiktok\.com/\S+|"
    r"instagram\.com/(?:reel|reels|p|tv)/\S+|"
    r"youtube\.com/shorts/\S+|youtu\.be/\S+|"
    r"(?:twitter|x)\.com/\w+/status/\d+\S*|"
    r"reddit\.com/r/\w+/comments/\S+|"
    r"(?:snapchat\.com/(?:spotlight|t)/\S+)"
    r")",
    re.I,
)

PLATFORM_STYLE = {
    "tiktok": ("TikTok", 0x010101, "🎵"),
    "instagram": ("Instagram", 0xE1306C, "📸"),
    "youtube": ("YouTube", 0xFF0000, "▶️"),
    "youtu.be": ("YouTube", 0xFF0000, "▶️"),
    "twitter": ("X / Twitter", 0x1DA1F2, "🐦"),
    "x.com": ("X / Twitter", 0x1DA1F2, "🐦"),
    "reddit": ("Reddit", 0xFF4500, "👽"),
    "snapchat": ("Snapchat", 0xFFFC00, "👻"),
}


USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
DOWNLOAD_TIMEOUT = 90


def _num(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def platform_of(url: str):
    for key, val in PLATFORM_STYLE.items():
        if key in url.lower():
            return val
    return ("Video", config.COLOR, "🎬")


def _download(url: str, max_bytes: int, folder: str, cancel: threading.Event) -> dict:
    import yt_dlp

    limit = max_bytes - 300_000

    def _hook(_status):
        # wordt tijdens het downloaden aangeroepen; zo kunnen we een download na een timeout echt afbreken
        if cancel.is_set():
            raise yt_dlp.utils.DownloadCancelled("timeout")

    opts = {
        "outtmpl": os.path.join(folder, "video.%(ext)s"),
        "format": f"b[ext=mp4][filesize<{limit}]/b[filesize<{limit}]/b[ext=mp4]/b",
        "max_filesize": limit,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "merge_output_format": "mp4",
        "http_headers": {"User-Agent": UA},
        "socket_timeout": 20,
        "progress_hooks": [_hook],
    }
    if config.YTDLP_COOKIES and os.path.exists(config.YTDLP_COOKIES):
        opts["cookiefile"] = config.YTDLP_COOKIES
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if info.get("_type") == "playlist" and info.get("entries"):
            info = info["entries"][0]
        path = None
        for d in info.get("requested_downloads") or []:
            if d.get("filepath") and os.path.exists(d["filepath"]):
                path = d["filepath"]
                break
        if not path:
            # nooit een half gedownloade .part/.ytdl file uploaden
            files = [f for f in os.listdir(folder) if f.startswith("video.") and not f.endswith((".part", ".ytdl", ".temp"))]
            path = os.path.join(folder, files[0]) if files else None
        info["_file"] = path
        return info


class Social(commands.Cog):
    """Video's van TikTok/Instagram/etc. reposten en profielen opzoeken."""

    def __init__(self, bot):
        self.bot = bot
        self.session: aiohttp.ClientSession | None = None
        self.sem = asyncio.Semaphore(2)

    async def cog_load(self):
        self.session = aiohttp.ClientSession(
            headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}, trust_env=True
        )

    async def cog_unload(self):
        if self.session:
            await self.session.close()

    # ---------------- reposter ----------------
    async def repost(self, message: discord.Message, url: str) -> bool:
        name, color, emoji = platform_of(url)
        max_bytes = message.guild.filesize_limit if message.guild else discord.utils.DEFAULT_FILE_SIZE_LIMIT_BYTES
        folder = tempfile.mkdtemp(prefix="repost_")
        cancel = threading.Event()
        job = None
        try:
            async with self.sem, message.channel.typing():
                job = asyncio.ensure_future(asyncio.to_thread(_download, url, max_bytes, folder, cancel))
                try:
                    # shield: bij een timeout blijft de thread toch lopen; we breken hem af via `cancel`
                    info = await asyncio.wait_for(asyncio.shield(job), timeout=DOWNLOAD_TIMEOUT)
                except asyncio.TimeoutError:
                    cancel.set()
                    return False
            path = info.get("_file")
            if not path or not os.path.exists(path) or os.path.getsize(path) > max_bytes:
                return False
            title = (info.get("description") or info.get("title") or "").strip()
            e = discord.Embed(description=title[:300] or None, color=color, url=url)
            uploader = info.get("uploader") or info.get("channel") or info.get("uploader_id")
            if uploader:
                e.set_author(name=f"{emoji} {uploader}", url=info.get("uploader_url") or url)
            stats = []
            if info.get("view_count") is not None:
                stats.append(f"👁️ {human_number(info['view_count'])}")
            if info.get("like_count") is not None:
                stats.append(f"❤️ {human_number(info['like_count'])}")
            if info.get("comment_count") is not None:
                stats.append(f"💬 {human_number(info['comment_count'])}")
            if info.get("repost_count") is not None:
                stats.append(f"🔁 {human_number(info['repost_count'])}")
            e.set_footer(text=f"{name} • {' • '.join(stats)}" if stats else name)
            await message.channel.send(
                content=f"Gedeeld door {message.author.mention}",
                embed=e,
                file=discord.File(path, filename=f"{name.split()[0].lower()}{os.path.splitext(path)[1] or '.mp4'}"),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return True
        except Exception:
            log.debug("Repost mislukt voor %s", url, exc_info=True)
            return False
        finally:
            if job is not None and not job.done():
                # thread draait nog: pas opruimen als hij klaar is, anders schrijft yt-dlp de map opnieuw vol
                def _cleanup(f: asyncio.Future):
                    if not f.cancelled():
                        f.exception()  # ophalen zodat asyncio niet klaagt over een nooit opgehaalde fout
                    shutil.rmtree(folder, ignore_errors=True)

                job.add_done_callback(_cleanup)
            else:
                shutil.rmtree(folder, ignore_errors=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot:
            return
        match = LINK_RE.search(message.content)
        if not match:
            return
        s = (await self.bot.db.get(message.guild.id))["social"]
        if not s["reposter"] or (s["channels"] and message.channel.id not in s["channels"]):
            return
        prefix = (await self.bot.db.get(message.guild.id))["prefix"]
        if message.content.startswith(prefix):
            return
        url = match.group(0).rstrip(")>|")
        success = await self.repost(message, url)
        if success and s["delete_original"] and message.content.strip() == match.group(0):
            try:
                await message.delete()
            except discord.HTTPException:
                pass

    @commands.command(name="repost", aliases=["dl", "download"])
    async def repost_cmd(self, ctx, url: str):
        """Download/repost handmatig een video link."""
        url = url.strip("<>")
        m = LINK_RE.match(url)
        if not m:
            # alleen ondersteunde platforms: anders kan yt-dlp naar willekeurige (interne) adressen gestuurd worden
            return await ctx.send(embed=err("Deze link wordt niet ondersteund (TikTok, Instagram, YouTube Shorts, X, Reddit, Snapchat)."))
        if not await self.repost(ctx.message, m.group(0).rstrip(")>|")):
            await ctx.send(embed=err("Kon deze video niet downloaden (privé, te groot of niet ondersteund)."))

    @commands.group(name="reposter", invoke_without_command=True)
    @commands.guild_only()
    @commands.has_permissions(manage_guild=True)
    async def reposter(self, ctx, state: bool = None):
        """Zet de automatische reposter aan/uit."""
        s = (await self.bot.db.get(ctx.guild.id))["social"]
        if state is None:
            state = not s["reposter"]
        await self.bot.db.update(ctx.guild.id, "social", reposter=state)
        await ctx.send(embed=ok(f"Reposter {'aan' if state else 'uit'}."))

    @reposter.command(name="delete")
    @commands.has_permissions(manage_guild=True)
    async def reposter_delete(self, ctx, state: bool):
        """Origineel bericht verwijderen na repost (true/false)."""
        await self.bot.db.update(ctx.guild.id, "social", delete_original=state)
        await ctx.send(embed=ok(f"Origineel verwijderen: **{state}**"))

    @reposter.command(name="channel")
    @commands.has_permissions(manage_guild=True)
    async def reposter_channel(self, ctx, channel: discord.TextChannel):
        """Beperk de reposter tot bepaalde kanalen (toggle). Geen kanalen = overal."""
        data = await self.bot.db.get(ctx.guild.id)
        ch = data["social"]["channels"]
        if channel.id in ch:
            ch.remove(channel.id)
        else:
            ch.append(channel.id)
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok("Kanalen: " + (", ".join(f"<#{c}>" for c in ch) or "overal")))

    # ---------------- profile lookups ----------------
    async def _get(self, url: str, **kw) -> tuple[int, str]:
        async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=15), **kw) as r:
            return r.status, await r.text()

    @staticmethod
    def _script_json(html: str, script_id: str):
        m = re.search(rf'<script[^>]+id="{script_id}"[^>]*>(.*?)</script>', html, re.S)
        return json.loads(m.group(1)) if m else None

    @commands.command(aliases=["snapchat", "sc"])
    async def snap(self, ctx, username: str):
        """Toon een Snapchat account."""
        username = username.lstrip("@").lower()
        if not USERNAME_RE.match(username):
            return await ctx.send(embed=err("Ongeldige gebruikersnaam."))
        url = f"https://www.snapchat.com/add/{username}"
        snapcode = f"https://app.snapchat.com/web/deeplink/snapcode?username={username}&type=PNG&size=240"
        display, bio, subs, avatar = username, None, None, None
        try:
            status, html = await self._get(url)
            if status == 404:
                return await ctx.send(embed=err(f"Snapchat account `{username}` niet gevonden."))
            data = self._script_json(html, "__NEXT_DATA__") or {}
            prof = data.get("props", {}).get("pageProps", {}).get("userProfile", {})
            pub = prof.get("publicProfileInfo") or {}
            info = prof.get("userInfo") or {}
            display = pub.get("title") or info.get("displayName") or username
            bio = pub.get("bio")
            subs = _num(pub.get("subscriberCount"))
            avatar = pub.get("profilePictureUrl") or (info.get("bitmoji3d") or {}).get("avatarImage", {}).get("url")
        except Exception:
            pass
        e = discord.Embed(title=f"👻 {display}", url=url, description=bio, color=0xFFFC00)
        e.add_field(name="Gebruikersnaam", value=f"@{username}")
        if subs:
            e.add_field(name="Abonnees", value=human_number(subs))
        e.set_thumbnail(url=avatar or snapcode)
        e.set_image(url=snapcode)
        e.set_footer(text="Snapchat • scan de snapcode om toe te voegen")
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Toevoegen op Snapchat", url=url, emoji="👻"))
        await ctx.send(embed=e, view=view)

    @commands.command(aliases=["tt"])
    async def tiktok(self, ctx, username: str):
        """Toon een TikTok account."""
        username = username.lstrip("@")
        if not USERNAME_RE.match(username):
            return await ctx.send(embed=err("Ongeldige gebruikersnaam."))
        url = f"https://www.tiktok.com/@{username}"
        try:
            status, html = await self._get(url)
            data = self._script_json(html, "__UNIVERSAL_DATA_FOR_REHYDRATION__") or {}
            detail = data.get("__DEFAULT_SCOPE__", {}).get("webapp.user-detail", {})
            user = detail.get("userInfo", {}).get("user")
            stats = detail.get("userInfo", {}).get("statsV2") or detail.get("userInfo", {}).get("stats") or {}
        except Exception:
            user, stats = None, {}
        if not user:
            e = discord.Embed(title=f"🎵 @{username}", url=url, color=0x010101,
                              description="Kon het profiel niet ophalen (bestaat niet of TikTok blokkeert het verzoek).")
            return await ctx.send(embed=e)
        e = discord.Embed(
            title=f"{user.get('nickname') or username} {'☑️' if user.get('verified') else ''}".strip(),
            url=url, description=user.get("signature") or None, color=0x010101,
        )
        e.set_author(name=f"@{user.get('uniqueId', username)}", url=url)
        e.set_thumbnail(url=user.get("avatarLarger") or user.get("avatarMedium"))
        e.add_field(name="Volgers", value=human_number(_num(stats.get("followerCount"))))
        e.add_field(name="Volgend", value=human_number(_num(stats.get("followingCount"))))
        e.add_field(name="Likes", value=human_number(_num(stats.get("heartCount") or stats.get("heart"))))
        e.add_field(name="Video's", value=human_number(_num(stats.get("videoCount"))))
        if user.get("privateAccount"):
            e.add_field(name="Privé", value="🔒 ja")
        e.set_footer(text="TikTok")
        await ctx.send(embed=e)

    @commands.command(aliases=["ig", "insta"])
    async def instagram(self, ctx, username: str):
        """Toon een Instagram account."""
        username = username.lstrip("@")
        if not USERNAME_RE.match(username):
            return await ctx.send(embed=err("Ongeldige gebruikersnaam."))
        url = f"https://www.instagram.com/{username}/"
        user = None
        try:
            async with self.session.get(
                f"https://i.instagram.com/api/v1/users/web_profile_info/?username={username}",
                headers={"x-ig-app-id": "936619743392459", "User-Agent": UA},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as r:
                if r.status == 200:
                    user = (await r.json(content_type=None)).get("data", {}).get("user")
                elif r.status == 404:
                    return await ctx.send(embed=err(f"Instagram account `{username}` niet gevonden."))
        except Exception:
            pass
        if not user:
            e = discord.Embed(title=f"📸 @{username}", url=url, color=0xE1306C,
                              description="Kon het profiel niet ophalen (Instagram blokkeert het verzoek, probeer later opnieuw).")
            return await ctx.send(embed=e)
        e = discord.Embed(
            title=f"{user.get('full_name') or username} {'☑️' if user.get('is_verified') else ''}".strip(),
            url=url, description=user.get("biography") or None, color=0xE1306C,
        )
        e.set_author(name=f"@{user.get('username', username)}", url=url)
        e.set_thumbnail(url=user.get("profile_pic_url_hd") or user.get("profile_pic_url"))
        e.add_field(name="Volgers", value=human_number(user.get("edge_followed_by", {}).get("count", 0)))
        e.add_field(name="Volgend", value=human_number(user.get("edge_follow", {}).get("count", 0)))
        e.add_field(name="Posts", value=human_number(user.get("edge_owner_to_timeline_media", {}).get("count", 0)))
        if user.get("is_private"):
            e.add_field(name="Privé", value="🔒 ja")
        if user.get("external_url"):
            e.add_field(name="Link", value=user["external_url"], inline=False)
        e.set_footer(text="Instagram")
        await ctx.send(embed=e)

    @commands.command(aliases=["yt"])
    async def youtube(self, ctx, handle: str):
        """Link naar een YouTube kanaal (@handle)."""
        handle = handle.lstrip("@")
        if not USERNAME_RE.match(handle):
            return await ctx.send(embed=err("Ongeldige handle."))
        url = f"https://www.youtube.com/@{handle}"
        title, avatar, desc = f"@{handle}", None, None
        try:
            status, html = await self._get(url)
            if status == 404:
                return await ctx.send(embed=err("YouTube kanaal niet gevonden."))
            m = re.search(r'<meta property="og:title" content="([^"]*)"', html)
            title = htmllib.unescape(m.group(1)) if m else title
            m = re.search(r'<meta property="og:image" content="([^"]*)"', html)
            avatar = m.group(1) if m else None
            m = re.search(r'<meta property="og:description" content="([^"]*)"', html)
            desc = htmllib.unescape(m.group(1)) if m else None
        except Exception:
            pass
        e = discord.Embed(title=f"▶️ {title}", url=url, description=desc, color=0xFF0000)
        if avatar:
            e.set_thumbnail(url=avatar)
        await ctx.send(embed=e)


async def setup(bot):
    await bot.add_cog(Social(bot))
