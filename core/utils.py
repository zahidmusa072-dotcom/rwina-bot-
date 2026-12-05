import re
import time
from datetime import timedelta

import discord
from discord.ext import commands

from . import config

_DURATION_RE = re.compile(r"(\d+)\s*(w|d|h|m|s)", re.I)
_UNITS = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}


def parse_duration(text: str) -> int | None:
    """'1h30m' -> 5400 seconden. Geeft None bij ongeldige invoer."""
    if not text:
        return None
    text = text.strip().lower()
    matches = _DURATION_RE.findall(text)
    if not matches or _DURATION_RE.sub("", text).strip():
        return None
    return sum(int(n) * _UNITS[u] for n, u in matches)


def fmt_duration(seconds: int) -> str:
    seconds = int(seconds)
    parts = []
    for name, size in (("d", 86400), ("u", 3600), ("m", 60), ("s", 1)):
        if seconds >= size:
            parts.append(f"{seconds // size}{name}")
            seconds %= size
    return " ".join(parts) or "0s"


def now() -> int:
    return int(time.time())


def embed(description: str = None, *, title: str = None, color: int = config.COLOR) -> discord.Embed:
    return discord.Embed(title=title, description=description, color=color)


def ok(text: str) -> discord.Embed:
    return discord.Embed(description=f"✅ {text}", color=config.COLOR_OK)


def err(text: str) -> discord.Embed:
    return discord.Embed(description=f"❌ {text}", color=config.COLOR_ERR)


def warn(text: str) -> discord.Embed:
    return discord.Embed(description=f"⚠️ {text}", color=config.COLOR_WARN)


def parse_color(value: str, default: int = config.COLOR) -> int:
    try:
        return int(str(value).lstrip("#"), 16)
    except (ValueError, TypeError):
        return default


def can_act_on(actor: discord.Member, target: discord.Member) -> bool:
    """Hiërarchie-check: mag actor iets doen met target?"""
    if actor.guild.owner_id == actor.id:
        return target.id != actor.id
    if target.id == actor.guild.owner_id:
        return False
    return actor.top_role > target.top_role


def bot_can_act_on(guild: discord.Guild, target: discord.Member) -> bool:
    return guild.me.top_role > target.top_role and target.id != guild.owner_id


async def hierarchy_check(ctx: commands.Context, target: discord.Member) -> bool:
    if target.id == ctx.author.id:
        await ctx.send(embed=err("Je kunt dit niet op jezelf doen."))
        return False
    if not can_act_on(ctx.author, target):
        await ctx.send(embed=err("Je kunt dit niet doen bij iemand met een gelijke of hogere rol."))
        return False
    if not bot_can_act_on(ctx.guild, target):
        await ctx.send(embed=err("Mijn rol staat niet hoog genoeg om dit te doen."))
        return False
    return True


def until(seconds: int):
    return discord.utils.utcnow() + timedelta(seconds=seconds)


def human_number(n: int | float | None) -> str:
    if n is None:
        return "?"
    n = float(n)
    for unit in ("", "K", "M", "B"):
        if abs(n) < 1000:
            return f"{n:.1f}{unit}".replace(".0", "") if unit else f"{int(n)}"
        n /= 1000
    return f"{n:.1f}T"


DANGEROUS_PERMS = (
    "administrator",
    "ban_members",
    "kick_members",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_webhooks",
    "mention_everyone",
)


def has_dangerous_perms(perms: discord.Permissions) -> bool:
    return any(getattr(perms, p) for p in DANGEROUS_PERMS)


def all_prefixes(settings: dict) -> list[str]:
    """Alle prefixes van een server: de hoofdprefix + extra's, ook in hoofd/kleine letters."""
    out: list[str] = []
    for p in [settings.get("prefix") or config.DEFAULT_PREFIX, *settings.get("prefixes", [])]:
        for v in (p, p.lower(), p.upper()):
            if v and v not in out:
                out.append(v)
    return sorted(out, key=len, reverse=True)  # langste eerst, zodat "!!" niet als "!" wordt gelezen


def scoped_prefixes(settings: dict) -> list[str]:
    """Prefixes die alleen voor bepaalde commands/categorieën gelden (bv. "g" voor casino). Met spatie erachter,
    zodat "g cash" werkt maar een gewoon woord als "gaan" niet als command wordt gezien."""
    out: list[str] = []
    for p in settings.get("cmd_prefixes", {}):
        for v in (p.lower() + " ", p.upper() + " "):
            if v not in out:
                out.append(v)
    return out


def scoped_targets(settings: dict, used_prefix: str) -> set[str] | None:
    """Voor welke categorieën/commands geldt de gebruikte prefix? None = gewone prefix (alles mag)."""
    if used_prefix.lower() in (p.lower() for p in all_prefixes(settings)) or used_prefix.startswith("<@"):
        return None
    key = used_prefix.strip().lower()
    for p, targets in settings.get("cmd_prefixes", {}).items():
        if p.lower() == key:
            return {t.lower() for t in targets}
    return None
