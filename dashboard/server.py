"""Web dashboard (aiohttp + jinja2) met Discord OAuth2 login. Draait in hetzelfde proces als de bot."""
import json
import logging
import os
import secrets
import time
from datetime import datetime
from urllib.parse import urlencode

import aiohttp
import discord
from aiohttp import web
from jinja2 import Environment, FileSystemLoader, select_autoescape

from cogs.antinuke import ACTION_LABELS
from core import config
from core.utils import parse_duration

log = logging.getLogger("dashboard")
HERE = os.path.dirname(__file__)
API = "https://discord.com/api/v10"

SECTIONS = [
    ("overview", "Overzicht", "📊"),
    ("general", "Algemeen", "⚙️"),
    ("verify", "Verificatie", "✅"),
    ("tickets", "Tickets", "🎫"),
    ("antinuke", "AntiNuke", "🛡️"),
    ("rolelimits", "Rol limieten", "🚫"),
    ("staff", "Staff levels", "📈"),
    ("giveaways", "Giveaways", "🎉"),
    ("voicemaster", "VoiceMaster", "🔊"),
    ("social", "Socials", "📱"),
    ("ai", "AI & Whisper", "🧠"),
]
PROTECTED = {"antinuke", "rolelimits"}
VERIFY_MODES = {"reaction", "button", "captcha", "math"}
PUNISHMENTS = {"strip", "kick", "ban"}
SESSION_TTL = 7 * 86400


def redirect(url: str) -> web.Response:
    return web.Response(status=302, headers={"Location": url})


def _int(v):
    try:
        return int(str(v).strip()) if v not in (None, "", "none") else None
    except (TypeError, ValueError):
        return None


def _ints(values) -> list[int]:
    out = []
    for v in values:
        for part in str(v).replace(",", " ").split():
            if part.isdigit():
                out.append(int(part))
    return out


class Dashboard:
    def __init__(self, bot):
        self.bot = bot
        self.sessions: dict[str, dict] = {}
        self.env = Environment(loader=FileSystemLoader(os.path.join(HERE, "templates")), autoescape=select_autoescape())
        self.env.filters["dt"] = lambda ts: datetime.fromtimestamp(int(ts)).strftime("%d-%m-%Y %H:%M")
        self.app = web.Application(middlewares=[self.error_mw])
        self.app.add_routes([
            web.get("/", self.index),
            web.get("/login", self.login),
            web.get("/callback", self.callback),
            web.get("/logout", self.logout),
            web.get("/servers", self.servers),
            web.get("/servers/{gid}", self.guild_page),
            web.get("/servers/{gid}/{section}", self.guild_page),
            web.post("/servers/{gid}/{section}", self.guild_save),
            web.post("/servers/{gid}/{section}/action/{action}", self.guild_action),
            web.static("/static", os.path.join(HERE, "static")),
        ])
        self.runner: web.AppRunner | None = None

    async def start(self):
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        await web.TCPSite(self.runner, config.DASHBOARD_HOST, config.DASHBOARD_PORT).start()
        log.info("Dashboard draait op %s", config.DASHBOARD_URL)

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()

    # ---------------- helpers ----------------
    @web.middleware
    async def error_mw(self, request, handler):
        try:
            return await handler(request)
        except web.HTTPException:
            raise
        except Exception as e:
            log.exception("Dashboard fout")
            return self.render("error.html", request, message=f"{type(e).__name__}: {e}", status=500)

    def render(self, template: str, request, status: int = 200, **ctx):
        ctx.setdefault("user", self.session(request).get("user") if self.session(request) else None)
        ctx.setdefault("bot", self.bot.user)
        ctx.setdefault("dashboard_url", config.DASHBOARD_URL)
        html = self.env.get_template(template).render(**ctx)
        return web.Response(text=html, content_type="text/html", status=status)

    def session(self, request) -> dict | None:
        sid = request.cookies.get("sid")
        s = self.sessions.get(sid) if sid else None
        if s and s["expires"] < time.time():
            self.sessions.pop(sid, None)
            return None
        return s

    def require_login(self, request) -> dict:
        s = self.session(request)
        if not s or "user" not in s:
            raise web.HTTPFound("/login")
        return s

    def invite_url(self, guild_id: int | None = None) -> str:
        params = {"client_id": self.bot.user.id if self.bot.user else config.CLIENT_ID, "permissions": 8, "scope": "bot applications.commands"}
        if guild_id:
            params["guild_id"] = guild_id
        return "https://discord.com/oauth2/authorize?" + urlencode(params)

    def can_manage(self, guild: discord.Guild, user_id: int) -> bool:
        if user_id == guild.owner_id or user_id in config.OWNER_IDS:
            return True
        m = guild.get_member(user_id)
        return bool(m and (m.guild_permissions.manage_guild or m.guild_permissions.administrator))

    async def can_protected(self, guild: discord.Guild, user_id: int) -> bool:
        if user_id == guild.owner_id or user_id in config.OWNER_IDS:
            return True
        return user_id in (await self.bot.db.get(guild.id))["antinuke"]["admins"]

    def get_guild(self, request, s) -> discord.Guild:
        gid = _int(request.match_info["gid"])
        guild = self.bot.get_guild(gid or 0)
        if not guild:
            raise web.HTTPFound(self.invite_url(gid))
        if not self.can_manage(guild, int(s["user"]["id"])):
            raise web.HTTPForbidden(text="Je hebt geen Manage Server permissie in deze server.")
        return guild

    def check_csrf(self, s, form):
        token = form.get("csrf")
        if not isinstance(token, str) or not secrets.compare_digest(token, s["csrf"]):
            raise web.HTTPForbidden(text="Ongeldige CSRF token, ververs de pagina.")

    def grantable_role(self, guild: discord.Guild, user_id: int, rid: int | None, current=None) -> int | None:
        """Rol die de bot aan mensen gaat geven: alleen toestaan als de gebruiker hem zelf ook zou mogen geven.

        Zonder deze check kan iemand met alleen Manage Server bv. een Administrator rol als verify-rol of
        staff rang instellen en zichzelf zo via de bot rechten geven."""
        if rid is None:
            return None
        if rid == current or (isinstance(current, list) and rid in current):
            return rid  # ongewijzigde waarde (bv. ingesteld door de eigenaar) niet weggooien
        role = guild.get_role(rid)
        if role is None or role.is_default() or role.managed:
            return None
        if user_id == guild.owner_id or user_id in config.OWNER_IDS:
            return rid
        member = guild.get_member(user_id)
        if member is None or not role < member.top_role:
            return None
        return rid

    def cleanup_sessions(self):
        t = time.time()
        for sid in [k for k, v in self.sessions.items() if v["expires"] < t]:
            self.sessions.pop(sid, None)

    # ---------------- auth ----------------
    async def index(self, request):
        stats = {
            "guilds": len(self.bot.guilds),
            "users": sum(g.member_count or 0 for g in self.bot.guilds),
            "commands": len(self.bot.commands),
        }
        return self.render("index.html", request, stats=stats, invite=self.invite_url())

    async def login(self, request):
        if not config.CLIENT_ID or not config.CLIENT_SECRET:
            return self.render("error.html", request, message="DISCORD_CLIENT_ID / DISCORD_CLIENT_SECRET ontbreken in .env", status=500)
        state = secrets.token_urlsafe(16)
        params = {
            "client_id": config.CLIENT_ID,
            "redirect_uri": f"{config.DASHBOARD_URL}/callback",
            "response_type": "code",
            "scope": "identify guilds",
            "state": state,
            "prompt": "none",
        }
        resp = redirect("https://discord.com/oauth2/authorize?" + urlencode(params))
        resp.set_cookie("oauth_state", state, max_age=600, httponly=True, samesite="Lax",
                        secure=config.DASHBOARD_URL.startswith("https"))
        return resp

    async def callback(self, request):
        code, state = request.query.get("code"), request.query.get("state")
        expected = request.cookies.get("oauth_state")
        # state moet bestaan én overeenkomen (anders: login CSRF zonder state/cookie)
        if not code or not state or not expected or not secrets.compare_digest(state, expected):
            raise web.HTTPFound("/")
        async with aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=20)) as http:
            async with http.post(f"{API}/oauth2/token", data={
                "client_id": config.CLIENT_ID,
                "client_secret": config.CLIENT_SECRET,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": f"{config.DASHBOARD_URL}/callback",
            }) as r:
                token = await r.json(content_type=None)
            if not isinstance(token, dict) or "access_token" not in token:
                err_msg = token.get("error_description") or token.get("error") if isinstance(token, dict) else None
                return self.render("error.html", request, message=f"OAuth mislukt: {err_msg or 'onbekende fout'}", status=400)
            headers = {"Authorization": f"Bearer {token['access_token']}"}
            async with http.get(f"{API}/users/@me", headers=headers) as r:
                user = await r.json(content_type=None)
            async with http.get(f"{API}/users/@me/guilds", headers=headers) as r:
                guilds = await r.json(content_type=None)
        if not isinstance(user, dict) or not str(user.get("id", "")).isdigit():
            return self.render("error.html", request, message="OAuth mislukt: kon je Discord account niet ophalen.", status=400)
        self.cleanup_sessions()
        old = request.cookies.get("sid")
        if old:
            self.sessions.pop(old, None)
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = {
            "user": user,
            "guilds": guilds if isinstance(guilds, list) else [],
            "csrf": secrets.token_urlsafe(16),
            "expires": time.time() + SESSION_TTL,
        }
        resp = redirect("/servers")
        resp.set_cookie("sid", sid, max_age=SESSION_TTL, httponly=True, samesite="Lax",
                        secure=config.DASHBOARD_URL.startswith("https"))
        resp.del_cookie("oauth_state")
        return resp

    async def logout(self, request):
        sid = request.cookies.get("sid")
        self.sessions.pop(sid, None)
        resp = redirect("/")
        resp.del_cookie("sid")
        return resp

    # ---------------- pages ----------------
    async def servers(self, request):
        s = self.require_login(request)
        uid = int(s["user"]["id"])
        cards = []
        for g in s["guilds"]:
            if not isinstance(g, dict) or "id" not in g:
                continue
            perms = _int(g.get("permissions")) or 0
            if not (g.get("owner") or perms & 0x8 or perms & 0x20):
                continue
            gid = int(g["id"])
            guild = self.bot.get_guild(gid)
            icon = f"https://cdn.discordapp.com/icons/{gid}/{g['icon']}.png?size=128" if g.get("icon") else None
            cards.append({
                "id": gid, "name": g.get("name") or str(gid), "icon": icon, "in": bool(guild and self.can_manage(guild, uid)),
                "members": guild.member_count if guild else None, "invite": self.invite_url(gid),
            })
        cards.sort(key=lambda c: (not c["in"], c["name"].lower()))
        return self.render("servers.html", request, cards=cards)

    async def guild_context(self, guild: discord.Guild, s: dict, section: str) -> dict:
        data = await self.bot.db.get(guild.id)
        uid = int(s["user"]["id"])
        ctx = {
            "guild": guild,
            "icon": guild.icon.url if guild.icon else None,
            "data": data,
            "section": section,
            "sections": SECTIONS,
            "csrf": s["csrf"],
            "text_channels": guild.text_channels,
            "categories": guild.categories,
            "roles": [r for r in reversed(guild.roles) if not r.is_default() and not r.managed],
            "protected_ok": await self.can_protected(guild, uid),
            "is_owner": uid == guild.owner_id or uid in config.OWNER_IDS,
            "actions": ACTION_LABELS,
            "flash": s.pop("flash", None),
            "role_name": lambda rid: getattr(guild.get_role(int(rid)), "name", f"verwijderde rol {rid}"),
            "user_name": lambda uid_: str(guild.get_member(int(uid_)) or self.bot.get_user(int(uid_)) or uid_),
            "json": json,
        }
        if section == "overview":
            in_call = sum(len(c.members) for c in guild.voice_channels + guild.stage_channels)
            online = sum(1 for m in guild.members if not m.bot and m.status != discord.Status.offline)
            stats_cog = self.bot.get_cog("Stats")
            tickets = await self.bot.db.fetchone("SELECT COUNT(*) c FROM tickets WHERE guild_id=? AND closed=0", guild.id)
            gws = await self.bot.db.fetchone("SELECT COUNT(*) c FROM giveaways WHERE guild_id=? AND ended=0", guild.id)
            warns = await self.bot.db.fetchone("SELECT COUNT(*) c FROM warnings WHERE guild_id=?", guild.id)
            ctx["stats"] = {
                "Leden": guild.member_count,
                "Online": online,
                "In call": in_call,
                "Actief in chat (10m)": stats_cog.chatters(guild.id, 10) if stats_cog else 0,
                "Open tickets": tickets["c"],
                "Actieve giveaways": gws["c"],
                "Warnings totaal": warns["c"],
                "Rollen": len(guild.roles),
            }
            ctx["modules"] = [
                ("Verificatie", data["verify"]["enabled"]),
                ("AntiNuke", data["antinuke"]["enabled"]),
                ("Staff levels", data["staff"]["enabled"]),
                ("Reposter", data["social"]["reposter"]),
                ("VoiceMaster", bool(data["voicemaster"]["join_channel"])),
                ("AI chat", data["ai"]["enabled"]),
            ]
        elif section == "staff":
            ctx["leaderboard"] = await self.bot.db.fetchall(
                "SELECT * FROM staff_activity WHERE guild_id=? ORDER BY points DESC LIMIT 25", guild.id
            )
            staff_cog = self.bot.get_cog("Staff")
            ctx["rank_of"] = lambda uid_: (
                staff_cog.rank_index(guild.get_member(uid_), data["staff"]["ranks"]) if staff_cog and guild.get_member(uid_) else -1
            )
        elif section == "giveaways":
            ctx["giveaways"] = await self.bot.db.fetchall(
                "SELECT * FROM giveaways WHERE guild_id=? ORDER BY ends_at DESC LIMIT 30", guild.id
            )
            ctx["now"] = int(time.time())
        elif section == "tickets":
            ctx["open_tickets"] = await self.bot.db.fetchall(
                "SELECT * FROM tickets WHERE guild_id=? AND closed=0 ORDER BY created_at DESC", guild.id
            )
        return ctx

    async def guild_page(self, request):
        s = self.require_login(request)
        guild = self.get_guild(request, s)
        section = request.match_info.get("section", "overview")
        if section not in dict((k, v) for k, v, _ in SECTIONS):
            raise web.HTTPNotFound()
        ctx = await self.guild_context(guild, s, section)
        return self.render("guild.html", request, **ctx)

    def flash(self, s, msg, ok=True):
        s["flash"] = {"msg": msg, "ok": ok}

    async def guild_save(self, request):
        s = self.require_login(request)
        guild = self.get_guild(request, s)
        section = request.match_info["section"]
        form = await request.post()
        self.check_csrf(s, form)
        uid = int(s["user"]["id"])
        if section in PROTECTED and not await self.can_protected(guild, uid):
            raise web.HTTPForbidden(text="Alleen de eigenaar en antinuke admins.")
        data = await self.bot.db.get(guild.id)
        g = lambda k, d=None: form.get(k, d)  # noqa: E731
        chk = lambda k: k in form  # noqa: E731

        if section == "general":
            prefix = (g("prefix") or ",").strip()[:5] or ","
            data["prefix"] = prefix
            data["modlog_channel"] = _int(g("modlog_channel"))
            data["giveaway"]["manager_role"] = _int(g("giveaway_manager"))
        elif section == "verify":
            v = data["verify"]
            mode = g("mode", "reaction")
            v.update(
                enabled=chk("enabled"), mode=mode if mode in VERIFY_MODES else "reaction", channel=_int(g("channel")),
                role=self.grantable_role(guild, uid, _int(g("role")), v["role"]),
                unverified_role=self.grantable_role(guild, uid, _int(g("unverified_role")), v["unverified_role"]), log_channel=_int(g("log_channel")),
                min_account_age_days=max(0, _int(g("min_account_age_days")) or 0), title=g("title", "")[:256],
                description=g("description", "")[:4000], button_label=g("button_label", "Verifiëren")[:80],
                color=g("color", "#3BA2F5"), welcome_dm=g("welcome_dm", "")[:1500],
            )
        elif section == "tickets":
            t = data["tickets"]
            topics = []
            for line in g("topics", "").splitlines():
                name, _, desc = line.partition("|")
                if name.strip():
                    topics.append({"name": name.strip()[:100], "description": desc.strip()[:100]})
            t.update(
                category=_int(g("category")), log_channel=_int(g("log_channel")),
                support_roles=_ints(form.getall("support_roles", [])), max_open=max(1, _int(g("max_open")) or 1),
                panel_title=g("panel_title", "")[:256], panel_description=g("panel_description", "")[:4000],
                welcome_message=g("welcome_message", "")[:2000], topics=topics[:25],
            )
        elif section == "antinuke":
            a = data["antinuke"]
            punishment = g("punishment", "strip")
            a.update(
                enabled=chk("enabled"), punishment=punishment if punishment in PUNISHMENTS else "strip", window=max(5, min(3600, _int(g("window")) or 60)),
                bot_add=chk("bot_add"), vanity=chk("vanity"), dangerous_role_grant=chk("dangerous_role_grant"),
                revert=chk("revert"), log_channel=_int(g("log_channel")), whitelist=_ints([g("whitelist", "")]),
            )
            th = {}
            for key in ACTION_LABELS:
                val = _int(g(f"th_{key}"))
                if val and val > 0:
                    th[key] = val
            a["thresholds"] = th
            if uid == guild.owner_id or uid in config.OWNER_IDS:
                a["admins"] = _ints([g("admins", "")])
        elif section == "rolelimits":
            punishment = g("punishment", data["role_limit_punishment"])
            if punishment in PUNISHMENTS:
                data["role_limit_punishment"] = punishment
            rid = _int(g("role_id"))
            if rid:
                if chk("delete"):
                    data["role_limits"].pop(str(rid), None)
                elif guild.get_role(rid) is not None:
                    limits = {k: max(0, _int(g(f"lim_{k}"))) for k in ACTION_LABELS if _int(g(f"lim_{k}")) is not None}
                    blocked = [k for k in ACTION_LABELS if chk(f"blk_{k}")]
                    data["role_limits"][str(rid)] = {"limits": limits, "blocked": blocked}
        elif section == "staff":
            st = data["staff"]
            was = st["enabled"]
            ranks = []
            for i in range(1, 11):
                rid = self.grantable_role(guild, uid, _int(g(f"rank_{i}")), st["ranks"])
                if rid and rid not in ranks:
                    ranks.append(rid)
            st.update(
                enabled=chk("enabled"), ranks=ranks,
                promote_points=max(0, _int(g("promote_points")) or 0), demote_points=max(0, _int(g("demote_points")) or 0),
                inactive_days=max(0, _int(g("inactive_days")) or 0), period_days=max(1, _int(g("period_days")) or 7),
                message_points=max(0, _int(g("message_points")) or 0), message_cooldown=max(0, _int(g("message_cooldown")) or 0),
                voice_points_per_minute=max(0, _int(g("voice_points_per_minute")) or 0), log_channel=_int(g("log_channel")),
                demote_lowest_removes=chk("demote_lowest_removes"), exempt=_ints([g("exempt", "")]),
            )
            if st["enabled"] and not was:
                st["last_evaluation"] = int(time.time())
        elif section == "voicemaster":
            vm = data["voicemaster"]
            vm.update(default_name=g("default_name", "{user}'s kanaal")[:90], default_limit=max(0, min(99, _int(g("default_limit")) or 0)))
        elif section == "social":
            data["social"].update(reposter=chk("reposter"), delete_original=chk("delete_original"),
                                  channels=_ints(form.getall("channels", [])))
        elif section == "ai":
            data["ai"].update(
                enabled=chk("enabled"), channels=_ints(form.getall("channels", [])),
                chance=max(0, min(100, _int(g("chance")) or 0)), persona=g("persona", "")[:1500],
                style_notes=g("style_notes", "")[:2000],
            )
            data["whisper"]["auto_transcribe"] = chk("auto_transcribe")
        else:
            raise web.HTTPNotFound()
        await self.bot.db.save(guild.id, data)
        self.flash(s, "Opgeslagen ✔")
        raise web.HTTPFound(f"/servers/{guild.id}/{section}")

    async def guild_action(self, request):
        s = self.require_login(request)
        guild = self.get_guild(request, s)
        section, action = request.match_info["section"], request.match_info["action"]
        form = await request.post()
        self.check_csrf(s, form)
        uid = int(s["user"]["id"])
        try:
            if action == "verify_panel":
                await self.bot.get_cog("Verify").send_panel(guild)
                self.flash(s, "Verify paneel verstuurd.")
            elif action == "ticket_panel":
                ch = guild.get_channel(_int(form.get("channel")) or 0)
                if not ch:
                    raise ValueError("Kies een kanaal.")
                await self.bot.get_cog("Tickets").send_panel(ch)
                self.flash(s, f"Ticket paneel verstuurd naar #{ch.name}.")
            elif action == "vm_setup":
                join, _ = await self.bot.get_cog("VoiceMaster").setup_guild(guild)
                self.flash(s, f"VoiceMaster aangemaakt ({join.name}).")
            elif action == "vm_interface":
                ch = guild.get_channel(_int(form.get("channel")) or 0)
                if not ch:
                    raise ValueError("Kies een kanaal.")
                await self.bot.get_cog("VoiceMaster").send_interface(ch)
                self.flash(s, "Interface verstuurd.")
            elif action == "giveaway_start":
                ch = guild.get_channel(_int(form.get("channel")) or 0)
                seconds = parse_duration(form.get("duration", ""))
                host = guild.get_member(uid)
                if not ch or not seconds or not form.get("prize") or not host:
                    raise ValueError("Vul kanaal, duur (bv. 1d) en prijs in.")
                await self.bot.get_cog("Giveaways").start_giveaway(
                    ch, host, seconds, max(1, min(50, _int(form.get("winners")) or 1)), form["prize"][:200], _int(form.get("required_role"))
                )
                self.flash(s, "Giveaway gestart 🎉")
            elif action in {"giveaway_end", "giveaway_reroll"}:
                row = await self.bot.db.fetchone(
                    "SELECT * FROM giveaways WHERE message_id=? AND guild_id=?", _int(form.get("message_id")), guild.id
                )
                if not row:
                    raise ValueError("Giveaway niet gevonden.")
                await self.bot.get_cog("Giveaways").end_giveaway(row, reroll=action == "giveaway_reroll")
                self.flash(s, "Klaar.")
            elif action == "staff_evaluate":
                p, d = await self.bot.get_cog("Staff").evaluate(guild)
                self.flash(s, f"Evaluatie: {p} promoties, {d} demoties.")
            elif action == "ai_learn":
                notes = await self.bot.get_cog("AIChat").learn_style(guild)
                self.flash(s, "Stijl bijgewerkt." if notes else "Te weinig berichten gezien of geen API key.", ok=bool(notes))
            else:
                raise web.HTTPNotFound()
        except (ValueError, discord.HTTPException, AttributeError) as e:
            self.flash(s, f"Mislukt: {e}", ok=False)
        raise web.HTTPFound(f"/servers/{guild.id}/{section}")
