"""Modern design: zet elk bot-bericht met embeds automatisch om naar Discord's nieuwe Components V2 layout.

De rest van de code blijft gewoon discord.Embed + discord.ui.View gebruiken. Deze laag vervangt vlak voor het
versturen de embeds door een Container-kaart (gekleurde rand, kopjes, secties, scheidingslijnen) en zet de knoppen
eronder. Knoppen en hun callbacks blijven van de originele View, dus alle bestaande logica werkt ongewijzigd.

Uitzetten kan met MODERN_UI=false in .env (dan worden het weer gewone embeds).
"""
from __future__ import annotations

import contextvars
import functools
import logging
import re
from datetime import datetime

import discord
from discord import abc as d_abc
from discord import channel as d_channel
from discord import http as d_http
from discord import interactions as d_inter
from discord import message as d_message
from discord.utils import MISSING
from discord.webhook import async_ as d_webhook

log = logging.getLogger("ui")

TEXT_LIMIT = 4000  # max tekens over alle tekstblokken in één V2 bericht
COMPONENT_LIMIT = 40
MEDIA_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".mov", ".webm")
MENTION_USER = re.compile(r"<@!?(\d+)>")
MENTION_ROLE = re.compile(r"<@&(\d+)>")

# None = nieuw bericht versturen; anders het bericht dat bewerkt wordt (of False = oud embed-bericht)
_target: contextvars.ContextVar = contextvars.ContextVar("ui_target", default=None)


# ---------------------------------------------------------------- embed -> kaart
def _text(content: str) -> dict:
    return {"type": 10, "content": content}


def _sep(divider: bool = True, large: bool = False) -> dict:
    return {"type": 14, "divider": divider, "spacing": 2 if large else 1}


def _fields_text(fields: list[dict]) -> str:
    out = []
    for f in fields:
        name, value = (f.get("name") or "").strip(), (f.get("value") or "").strip()
        if name in ("​", "") and value in ("​", ""):
            continue
        if f.get("inline") and "\n" not in value and len(value) <= 60:
            out.append(f"**{name}** · {value}" if name not in ("​", "") else value)
        else:
            out.append(f"**{name}**\n{value}" if name not in ("​", "") else value)
    return "\n".join(out)


def embed_to_container(e: dict) -> dict:
    """Eén embed (als dict) -> Container component dict."""
    parts: list[dict] = []
    author = e.get("author") or {}
    thumb = (e.get("thumbnail") or {}).get("url") or author.get("icon_url")
    head = []
    if author.get("name"):
        head.append(f"-# {author['name']}")
    if e.get("title"):
        title = e["title"]
        head.append(f"### [{title}]({e['url']})" if e.get("url") else f"### {title}")
    if e.get("description"):
        head.append(e["description"])
    head_text = "\n".join(head).strip()
    if head_text and thumb:
        parts.append({"type": 9, "components": [_text(head_text)], "accessory": {"type": 11, "media": {"url": thumb}}})
    elif head_text:
        parts.append(_text(head_text))
    elif thumb:
        parts.append({"type": 12, "items": [{"media": {"url": thumb}}]})

    fields = e.get("fields") or []
    if fields:
        txt = _fields_text(fields)
        if txt:
            if parts:
                parts.append(_sep())
            parts.append(_text(txt))
    if (e.get("image") or {}).get("url"):
        parts.append({"type": 12, "items": [{"media": {"url": e["image"]["url"]}}]})

    foot = (e.get("footer") or {}).get("text") or ""
    if e.get("timestamp"):
        try:
            ts = int(datetime.fromisoformat(e["timestamp"]).timestamp())
            foot = f"{foot} • <t:{ts}:f>" if foot else f"<t:{ts}:f>"
        except ValueError:
            pass
    if foot:
        if parts:
            parts.append(_sep(divider=False))
        parts.append(_text(f"-# {foot}"))
    if not parts:
        parts.append(_text("​"))
    c = {"type": 17, "components": parts}
    if e.get("color") is not None:
        c["accent_color"] = e["color"]
    return c


def _referenced(components: list[dict]) -> set[str]:
    found = set()

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "url" and isinstance(v, str) and v.startswith("attachment://"):
                    found.add(v[len("attachment://"):])
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(components)
    return found


def _limit_text(components: list[dict]) -> None:
    """Houd het totaal aantal tekens onder de limiet van Discord (kort de langste blokken in)."""
    blocks = []

    def walk(x):
        if isinstance(x, dict):
            if x.get("type") == 10:
                blocks.append(x)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(components)
    total = sum(len(b["content"]) for b in blocks)
    while total > TEXT_LIMIT and blocks:
        b = max(blocks, key=lambda b: len(b["content"]))
        cut = min(len(b["content"]) - 1, total - TEXT_LIMIT + 1)
        b["content"] = b["content"][: len(b["content"]) - cut].rstrip() + "…"
        total = sum(len(b["content"]) for b in blocks)


def _count(components: list[dict]) -> int:
    n = 0
    for c in components:
        n += 1
        for key in ("components",):
            n += _count(c.get(key) or [])
        if c.get("accessory"):
            n += 1
    return n


def build_components(embeds: list[dict], content: str | None, rows: list[dict], files) -> list[dict]:
    comps: list[dict] = []
    if content:
        comps.append(_text(content))
    comps += [embed_to_container(e) for e in embeds]
    # bijlagen die nergens getoond worden alsnog laten zien
    used = _referenced(comps)
    media, other = [], []
    for f in files or []:
        name = getattr(f, "filename", None)
        if not name or name in used:
            continue
        (media if name.lower().endswith(MEDIA_EXT) else other).append(name)
    if media:
        comps.append({"type": 12, "items": [{"media": {"url": f"attachment://{n}"}} for n in media[:10]]})
    comps += [{"type": 13, "file": {"url": f"attachment://{n}"}} for n in other]
    _limit_text(comps)
    while _count(comps + rows) > COMPONENT_LIMIT and len(comps) > 1:
        comps.pop()
    return comps + rows


def _existing(message: discord.Message) -> tuple[list[dict], list[dict]]:
    """(kaarten, knoppen-rijen) van een bestaand V2 bericht."""
    cards, rows = [], []
    for c in message.components:
        try:
            d = c.to_dict()
        except Exception:
            continue
        (rows if d.get("type") == 1 else cards).append(d)
    return cards, rows


def _mentions_from(content: str | None, previous: discord.AllowedMentions | None) -> discord.AllowedMentions:
    """In kaarten pingen mentions wél (in embeds niet): ping alleen wie in de gewone tekst genoemd wordt."""
    content = content or ""
    return discord.AllowedMentions(
        everyone=False,
        replied_user=previous.replied_user if previous else True,
        users=[discord.Object(int(i)) for i in MENTION_USER.findall(content)],
        roles=[discord.Object(int(i)) for i in MENTION_ROLE.findall(content)],
    )


# ---------------------------------------------------------------- patch payload builders
def _convert(kwargs: dict) -> dict | None:
    """Geeft nieuwe kwargs + extra info terug als het bericht omgezet moet worden, anders None."""
    target = _target.get()
    if target is False:
        return None
    view = kwargs.get("view", MISSING)
    if view not in (MISSING, None) and view.has_components_v2():
        return None
    embed, embeds = kwargs.get("embed", MISSING), kwargs.get("embeds", MISSING)
    new_embeds = [embed] if embed not in (MISSING, None) else (list(embeds) if embeds not in (MISSING, None) else [])
    if target is None and not new_embeds:
        return None  # gewone tekstberichten blijven gewoon tekst
    content = kwargs.get("content", MISSING)
    content = None if content is MISSING else content
    files = kwargs.get("files", MISSING)
    files = [kwargs["file"]] if kwargs.get("file", MISSING) is not MISSING else ([] if files is MISSING else list(files))

    if view is MISSING and target is not None:
        _, rows = _existing(target)
    elif view in (MISSING, None):
        rows = []
    else:
        rows = view.to_components()
    if new_embeds or content:
        cards = [e.to_dict() for e in new_embeds]
    else:
        cards = None  # bewerken zonder nieuwe inhoud: bestaande kaart houden
    if cards is None:
        comps = _existing(target)[0] + rows
    else:
        comps = build_components(cards, content, rows, files)

    out = dict(kwargs)
    out["embed"] = MISSING
    out["embeds"] = MISSING
    out["content"] = MISSING
    out["view"] = _Frozen(comps, view if view not in (MISSING, None) else None)
    flags = kwargs.get("flags", MISSING)
    flags = discord.MessageFlags._from_value(flags.value) if flags is not MISSING else discord.MessageFlags()
    flags.components_v2 = True
    out["flags"] = flags
    if kwargs.get("allowed_mentions", MISSING) is MISSING and new_embeds:
        out["allowed_mentions"] = _mentions_from(content, kwargs.get("previous_allowed_mentions"))
    return out


class _Frozen:
    """Doet zich voor als een view voor de payload-bouwer: levert de kant-en-klare V2 componenten."""

    def __init__(self, comps, view):
        self._comps, self._view = comps, view

    def to_components(self):
        return self._comps

    def has_components_v2(self):
        return True


def _wrap_builder(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if args:  # content als positioneel argument
            kwargs["content"] = args[0]
            args = ()
        try:
            new = _convert(kwargs)
        except Exception:
            log.exception("UI conversie mislukt, val terug op embeds")
            new = None
        return fn(**(new or kwargs))
    return wrapper


def _wrap_edit(fn, get_target):
    @functools.wraps(fn)
    async def wrapper(self, *args, **kwargs):
        target = await get_target(self)
        token = _target.set(target if target is not None and target.flags.components_v2 else False)
        try:
            return await fn(self, *args, **kwargs)
        finally:
            _target.reset(token)
    return wrapper


async def _self_target(msg):
    return msg


async def _partial_target(msg):
    if isinstance(msg, discord.Message):
        return msg
    try:
        return await msg.fetch()
    except discord.HTTPException:
        return None


async def _response_target(resp):
    return resp._parent.message


async def _original_target(inter):
    try:
        return await inter.original_response()
    except discord.HTTPException:
        return None


_installed = False


def install() -> None:
    """Activeer de nieuwe layout voor alle berichten. Veilig om vaker aan te roepen."""
    global _installed
    if _installed:
        return
    _installed = True
    hmp = _wrap_builder(d_http.handle_message_parameters)
    for mod in (d_abc, d_channel, d_message, d_inter, d_webhook):
        mod.handle_message_parameters = hmp
    imrp = _wrap_builder(d_webhook.interaction_message_response_params)
    d_webhook.interaction_message_response_params = imrp
    d_inter.interaction_message_response_params = imrp

    # bij bewerken moeten we weten of het bericht al V2 is (dat kan niet meer terug, en omgekeerd ook niet)
    edit_partial = d_message.PartialMessage.edit
    edit_full = d_message.Message.edit
    d_message.PartialMessage.edit = _wrap_edit(edit_partial, _partial_target)
    d_message.Message.edit = _wrap_edit(edit_full, _self_target)
    d_inter.InteractionResponse.edit_message = _wrap_edit(d_inter.InteractionResponse.edit_message, _response_target)
    d_inter.Interaction.edit_original_response = _wrap_edit(d_inter.Interaction.edit_original_response, _original_target)
    log.info("Moderne Components V2 layout actief")


def card_text(message: discord.Message) -> str:
    """Alle tekst uit een V2 bericht (voor transcripts e.d.)."""
    out = []

    def walk(c):
        if getattr(c, "content", None) and c.__class__.__name__ == "TextDisplay":
            out.append(c.content)
        for child in getattr(c, "children", None) or getattr(c, "components", None) or []:
            walk(child)
    for c in message.components:
        walk(c)
    return " ".join(out)
