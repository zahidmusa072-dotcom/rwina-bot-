"""Casino met virtuele munten in OwO-stijl: slots, blackjack, coinflip, roulette, daily, work, pay en leaderboard.

Er wordt nooit met echt geld gespeeld: munten bestaan alleen in de database van de bot.
De spellen sturen korte tekstberichten (zoals OwO) die tijdens het spel worden bijgewerkt.
"""
import asyncio
import logging
import os
import random
import time

import discord
from discord.ext import commands

from core.utils import embed, err, ok

log = logging.getLogger("casino")

# symbool: (standaard emoji, gewicht, multiplier bij 3 gelijk)
SYMBOLS = {
    "cherry": ("🍒", 22, 8),
    "lemon": ("🍋", 20, 10),
    "orange": ("🍊", 18, 12),
    "melon": ("🍉", 14, 15),
    "grape": ("🍇", 11, 20),
    "clover": ("🍀", 8, 30),
    "bell": ("🔔", 6, 50),
    "star": ("⭐", 4, 75),
    "diamond": ("💎", 2, 150),
    "seven": ("7️⃣", 1, 500),
}
DECIDE_SECONDS = 10  # bedenktijd bij blackjack en dubbel of niks
GAME_COOLDOWN = 5  # seconden wachten na elk spel
DAILY_TRACK = [1, 1.2, 1.4, 1.6, 1.8, 2, 3]  # daily beloning per dag van de week-streak (× basisbedrag)
MAX_DOUBLES = 5  # hoe vaak je achter elkaar dubbel of niks mag
PAIR_MULT = 1.75  # twee gelijke symbolen (RTP ≈ 92%)
SUITS = ["♠️", "♥️", "♣️", "♦️"]
RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
RED = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}
DEFAULT_EMOJI = "🪙"  # staat dit in de instellingen, dan gebruikt de bot het eigen geld-icoon
CASH_EMOJI_NAME = "rwina_cash"
CASH_IMAGE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets", "cash.png")
BAR = "`|         |`"


def num(n: int) -> str:
    return f"{n:,}"


def card_value(hand: list[tuple[str, str]]) -> int:
    total, aces = 0, 0
    for rank, _ in hand:
        if rank == "A":
            aces += 1
            total += 11
        elif rank in {"J", "Q", "K"}:
            total += 10
        else:
            total += int(rank)
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def fmt_hand(hand, hide_second: bool = False) -> str:
    if hide_second:
        return f"`{hand[0][0]}{hand[0][1]}` `??`"
    return " ".join(f"`{r}{s}`" for r, s in hand)


class GameView(discord.ui.View):
    """Basis: alleen de speler zelf mag klikken."""

    def __init__(self, ctx, timeout: float):
        super().__init__(timeout=timeout)
        self.ctx = ctx
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("Dit is niet jouw spel.", ephemeral=True)
            return False
        return True


class BlackjackView(GameView):
    def __init__(self, cog: "Casino", ctx, bet: int, cfg: dict):
        super().__init__(ctx, DECIDE_SECONDS)
        self.cog, self.bet, self.cfg = cog, bet, cfg
        self.deck = [(r, s) for r in RANKS for s in SUITS] * 4
        random.shuffle(self.deck)
        self.player = [self.deck.pop(), self.deck.pop()]
        self.dealer = [self.deck.pop(), self.deck.pop()]
        self.done = False

    def render(self, final: bool = False, result: str = "") -> str:
        c = self.cog.cash(self.cfg)
        dealer_val = card_value(self.dealer) if final else "?"
        lines = [
            f"**`___BLACKJACK___`**  **{self.ctx.author.display_name}** zet {c} {num(self.bet)} in",
            f"`Dealer [{dealer_val}]` {fmt_hand(self.dealer, hide_second=not final)}",
            f"`Jij    [{card_value(self.player)}]` {fmt_hand(self.player)}",
        ]
        lines.append(result or f"⏳ Kies <t:{int(time.time()) + DECIDE_SECONDS}:R>, anders sta je automatisch")
        return "\n".join(lines)

    async def finish(self, interaction: discord.Interaction | None):
        if self.done:
            return
        self.done = True
        self.stop()
        p = card_value(self.player)
        if p <= 21:
            while card_value(self.dealer) < 17:
                self.dealer.append(self.deck.pop())
        d = card_value(self.dealer)
        c = self.cog.cash(self.cfg)
        if p > 21:
            payout, text = 0, "💥 Bust! Je bent over de 21 en verliest alles... :c"
        elif d > 21 or p > d:
            payout = self.bet * 2
            text = f"🎉 en je wint {c} **{num(payout)}**!!"
        elif p == d:
            payout, text = self.bet, f"🤝 Gelijkspel, je krijgt {c} {num(self.bet)} terug"
        else:
            payout, text = 0, "😢 De dealer wint, je verliest alles... :c"
        await self.cog.settle(self.ctx.guild.id, self.ctx.author.id, self.bet, payout)
        self.cog.release(self.ctx)
        content = self.render(final=True, result=text)
        dv = self.cog.double_view(self.ctx, payout if payout > self.bet else 0, self.cfg, content)
        if dv:
            dv.message = self.message
            content = dv.content()
        if interaction:
            await interaction.response.edit_message(content=content, view=dv)
        elif self.message:
            try:
                await self.message.edit(content=content, view=dv)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Hit", emoji="➕", style=discord.ButtonStyle.primary)
    async def hit(self, interaction: discord.Interaction, _):
        self.player.append(self.deck.pop())
        if card_value(self.player) >= 21:
            return await self.finish(interaction)
        self.double.disabled = True
        await interaction.response.edit_message(content=self.render(), view=self)

    @discord.ui.button(label="Stand", emoji="✋", style=discord.ButtonStyle.secondary)
    async def stand(self, interaction: discord.Interaction, _):
        await self.finish(interaction)

    @discord.ui.button(label="Double", emoji="✖️", style=discord.ButtonStyle.success)
    async def double(self, interaction: discord.Interaction, _):
        if not await self.cog.take(self.ctx.guild.id, self.ctx.author.id, self.bet):
            return await interaction.response.send_message("Je hebt niet genoeg saldo om te verdubbelen.", ephemeral=True)
        self.bet *= 2
        self.player.append(self.deck.pop())
        await self.finish(interaction)

    async def on_timeout(self):
        await self.finish(None)  # automatisch 'stand' als de 10 seconden om zijn


class DoubleView(GameView):
    """Na een winst: 10 seconden om dubbel-of-niks te spelen met je winst (50/50), of te cashen."""

    def __init__(self, cog: "Casino", ctx, winnings: int, cfg: dict, base: str, round_: int = 0):
        super().__init__(ctx, DECIDE_SECONDS)
        self.cog, self.winnings, self.cfg, self.base, self.round = cog, winnings, cfg, base, round_
        self.double.label = f"Dubbel of niks ({num(winnings * 2)})"

    def content(self) -> str:
        return f"{self.base}\n-# 🎲 Dubbel of niks? Kies <t:{int(time.time()) + DECIDE_SECONDS}:R>"

    @discord.ui.button(emoji="🎲", style=discord.ButtonStyle.success)
    async def double(self, interaction: discord.Interaction, _):
        self.stop()
        gid, uid = self.ctx.guild.id, self.ctx.author.id
        c = self.cog.cash(self.cfg)
        if not await self.cog.take(gid, uid, self.winnings):
            return await interaction.response.edit_message(
                content=f"{self.base}\n🚫 Je hebt je winst al uitgegeven, dubbel of niks kan niet meer.", view=None)
        won = random.random() < 0.5
        payout = self.winnings * 2 if won else 0
        await self.cog.settle(gid, uid, self.winnings, payout)
        if won:
            base = f"{self.base}\n🎲 **Dubbel!** {c} {num(self.winnings)} → {c} **{num(payout)}**!!"
            if self.round + 1 < MAX_DOUBLES:
                nxt = DoubleView(self.cog, self.ctx, payout, self.cfg, base, self.round + 1)
                nxt.message = self.message
                return await interaction.response.edit_message(content=nxt.content(), view=nxt)
            await interaction.response.edit_message(content=base, view=None)
        else:
            await interaction.response.edit_message(
                content=f"{self.base}\n🎲 **Niks!** Je bent {c} {num(self.winnings)} kwijt... :c", view=None)

    @discord.ui.button(label="Cash out", emoji="💰", style=discord.ButtonStyle.secondary)
    async def cashout(self, interaction: discord.Interaction, _):
        self.stop()
        await interaction.response.edit_message(content=f"{self.base}\n💰 Uitbetaald!", view=None)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(content=self.base, view=None)
            except discord.HTTPException:
                pass


class Casino(commands.Cog):
    """Casino met virtuele munten (geen echt geld)."""

    # korte namen die alleen werken met een casino-prefix (bv. "g s 1k"); ",s" blijft snipe
    short_aliases = {"s": "slots", "c": "balance", "d": "daily", "w": "work", "r": "roulette", "lb": "baltop"}

    def __init__(self, bot):
        self.bot = bot
        self.playing: set[tuple[int, int]] = set()
        self.last_game: dict[tuple[int, int], float] = {}  # einde van het laatste spel (voor de 5s cooldown)
        self.cash_emoji: str | None = None  # het eigen geld-icoon (application emoji), zie on_ready

    # ---------------- geld-icoon ----------------
    @commands.Cog.listener()
    async def on_ready(self):
        """Upload het geld-plaatje één keer als emoji van de bot zelf (werkt in elke server, geen Nitro nodig)."""
        if self.cash_emoji or not os.path.exists(CASH_IMAGE):
            return
        try:
            emojis = await self.bot.fetch_application_emojis()
            e = discord.utils.get(emojis, name=CASH_EMOJI_NAME)
            if e is None:
                with open(CASH_IMAGE, "rb") as f:
                    e = await self.bot.create_application_emoji(name=CASH_EMOJI_NAME, image=f.read())
            self.cash_emoji = str(e)
            log.info("Geld-icoon klaar: %s", self.cash_emoji)
        except (discord.HTTPException, OSError) as e:
            log.warning("Geld-icoon uploaden mislukt (%s), gebruik 🪙", e)
            self.cash_emoji = None  # dan gewoon 🪙

    def cash(self, cfg: dict) -> str:
        if cfg["emoji"] and cfg["emoji"] != DEFAULT_EMOJI:
            return cfg["emoji"]
        return self.cash_emoji or DEFAULT_EMOJI

    # ---------------- helpers ----------------
    async def cfg(self, guild_id: int) -> dict:
        return (await self.bot.db.get(guild_id))["casino"]

    def money(self, amount: int, cfg: dict) -> str:
        return f"{self.cash(cfg)} **{num(amount)}**"

    def sym(self, key: str, cfg: dict) -> str:
        if cfg["emojis"].get(key):
            return cfg["emojis"][key]
        if key == "seven" and self.cash_emoji:  # jackpot = 3x de paarse briefjes
            return self.cash_emoji
        return SYMBOLS[key][0]

    def double_view(self, ctx, winnings: int, cfg: dict, base: str) -> "DoubleView | None":
        return DoubleView(self, ctx, winnings, cfg, base) if winnings > 0 else None

    async def show_result(self, msg: discord.Message, ctx, content: str, winnings: int, cfg: dict):
        """Zet de uitslag in het bericht, met dubbel-of-niks knoppen als er gewonnen is."""
        dv = self.double_view(ctx, winnings, cfg, content)
        if dv:
            dv.message = msg
            return await msg.edit(content=dv.content(), view=dv)
        await msg.edit(content=content)

    async def say(self, ctx, text: str, icon: str = "🚫"):
        """Korte OwO-stijl melding: 🚫 | naam, tekst"""
        return await ctx.send(f"{icon} **| {ctx.author.display_name}**, {text}",
                              allowed_mentions=discord.AllowedMentions.none())

    async def ensure(self, guild_id: int, user_id: int):
        cfg = await self.cfg(guild_id)
        await self.bot.db.execute(
            "INSERT OR IGNORE INTO economy (guild_id, user_id, balance) VALUES (?,?,?)",
            guild_id, user_id, int(cfg["start_balance"]),
        )

    async def balance(self, guild_id: int, user_id: int) -> int:
        await self.ensure(guild_id, user_id)
        row = await self.bot.db.fetchone("SELECT balance FROM economy WHERE guild_id=? AND user_id=?", guild_id, user_id)
        return row["balance"]

    async def add(self, guild_id: int, user_id: int, amount: int):
        await self.ensure(guild_id, user_id)
        await self.bot.db.execute(
            "UPDATE economy SET balance = balance + ? WHERE guild_id=? AND user_id=?", amount, guild_id, user_id
        )

    async def take(self, guild_id: int, user_id: int, amount: int) -> bool:
        """Haalt atomair geld af; False als het saldo te laag is."""
        await self.ensure(guild_id, user_id)
        cur = await self.bot.db.execute(
            "UPDATE economy SET balance = balance - ? WHERE guild_id=? AND user_id=? AND balance >= ?",
            amount, guild_id, user_id, amount,
        )
        return cur.rowcount > 0

    async def settle(self, guild_id: int, user_id: int, bet: int, payout: int):
        """Inzet is al afgeschreven; payout = totaal dat terugkomt (0 = verloren)."""
        profit = payout - bet
        await self.bot.db.execute(
            "UPDATE economy SET balance = balance + ?, games = games + 1, won = won + ?, lost = lost + ? "
            "WHERE guild_id=? AND user_id=?",
            payout, max(0, profit), max(0, -profit), guild_id, user_id,
        )

    def release(self, ctx):
        """Spel klaar: speler vrijgeven en de cooldown van 5 seconden laten ingaan."""
        key = (ctx.guild.id, ctx.author.id)
        if key in self.playing:
            self.playing.discard(key)
            self.last_game[key] = time.monotonic()

    async def place_bet(self, ctx, raw: str) -> int | None:
        """Leest de inzet (getal, 1k, 2.5m, all, half), checkt limieten en schrijft hem af."""
        cfg = await self.cfg(ctx.guild.id)
        bal = await self.balance(ctx.guild.id, ctx.author.id)
        raw = (raw or "").lower().strip()
        if raw in {"all", "alles", "max", "allin", "all-in", "a"}:
            bet = bal
        elif raw in {"half", "helft"}:
            bet = bal // 2
        else:
            mult = {"k": 1_000, "m": 1_000_000}.get(raw[-1:], 1)
            try:
                if mult > 1:  # 2.5k / 2,5k
                    bet = int(float(raw[:-1].replace(",", ".")) * mult)
                else:  # 1000 / 1.000 / 1,000
                    bet = int(raw.replace(".", "").replace(",", ""))
            except ValueError:
                await self.say(ctx, "ongeldige inzet. Bijv. `100`, `1k`, `half` of `all`.")
                return None
        max_bet = int(cfg["max_bet"] or 0)
        if max_bet and bet > max_bet:
            bet = max_bet
        if bet < 10:
            await self.say(ctx, f"de minimale inzet is {self.cash(cfg)} 10.")
            return None
        if (ctx.guild.id, ctx.author.id) in self.playing:
            await self.say(ctx, "je bent al een spel aan het spelen!")
            return None
        wait = GAME_COOLDOWN - (time.monotonic() - self.last_game.get((ctx.guild.id, ctx.author.id), -GAME_COOLDOWN))
        if wait > 0:
            await self.say(ctx, f"rustig aan! Je kunt over **{wait:.1f}s** weer spelen.", "⏱")
            return None
        if not await self.take(ctx.guild.id, ctx.author.id, bet):
            await self.say(ctx, f"je hebt niet genoeg {cfg['currency']}! Je hebt {self.cash(cfg)} {num(bal)}.")
            return None
        self.playing.add((ctx.guild.id, ctx.author.id))
        return bet

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        if ctx.command.qualified_name.startswith(("casino", "eco")):
            return True
        cfg = await self.cfg(ctx.guild.id)
        if not cfg["enabled"]:
            raise commands.CheckFailure("Het casino staat uit in deze server.")
        if cfg["channels"] and ctx.channel.id not in cfg["channels"]:
            chans = " ".join(f"<#{c}>" for c in cfg["channels"])
            raise commands.CheckFailure(f"Casino commands werken alleen in {chans}.")
        return True

    async def cog_command_error(self, ctx, error):
        # zorg dat een speler nooit 'vast' blijft zitten na een fout
        self.playing.discard((ctx.guild.id, ctx.author.id) if ctx.guild else None)

    # ---------------- saldo ----------------
    @commands.command(name="balance", aliases=["bal", "saldo", "wallet", "cash"])
    async def balance_cmd(self, ctx, member: discord.Member = None):
        """Bekijk je saldo (of dat van iemand anders)."""
        member = member or ctx.author
        cfg = await self.cfg(ctx.guild.id)
        await self.ensure(ctx.guild.id, member.id)
        row = await self.bot.db.fetchone("SELECT * FROM economy WHERE guild_id=? AND user_id=?", ctx.guild.id, member.id)
        c = self.cash(cfg)
        who = "je hebt" if member == ctx.author else f"{member.display_name} heeft"
        streak = f" • 🔥 {row['streak']} dagen streak" if row["streak"] else ""
        await ctx.send(
            f"{c} **| {ctx.author.display_name}**, {who} op dit moment **__{num(row['balance'])}__ {cfg['currency']}!**\n"
            f"-# {num(row['games'])} spellen • +{num(row['won'])} gewonnen • -{num(row['lost'])} verloren{streak}",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.command(aliases=["dagelijks", "dailyreward", "dr"])
    async def daily(self, ctx):
        """Daily reward: elke 24 uur claimen. Elke dag op rij krijg je meer (dag 7 = ×3)."""
        cfg = await self.cfg(ctx.guild.id)
        await self.ensure(ctx.guild.id, ctx.author.id)
        row = await self.bot.db.fetchone("SELECT last_daily, streak FROM economy WHERE guild_id=? AND user_id=?", ctx.guild.id, ctx.author.id)
        now = int(time.time())
        c = self.cash(cfg)
        ready_at = row["last_daily"] + 86400
        if now < ready_at:
            day = (row["streak"] - 1) % len(DAILY_TRACK) + 1 if row["streak"] else 0
            return await ctx.send(
                f"⏱ **| {ctx.author.display_name}**, je daily reward is weer klaar <t:{ready_at}:R> (<t:{ready_at}:t>)\n"
                f"{self.daily_track(day, claimed_today=True)}", allowed_mentions=discord.AllowedMentions.none())
        # streak blijft staan als je binnen 48 uur na je vorige claim weer claimt
        streak = row["streak"] + 1 if row["last_daily"] and now - row["last_daily"] < 2 * 86400 else 1
        day = (streak - 1) % len(DAILY_TRACK) + 1
        amount = int(int(cfg["daily"]) * DAILY_TRACK[day - 1])
        cur = await self.bot.db.execute(  # last_daily in de WHERE: 2x tegelijk claimen kan niet
            "UPDATE economy SET balance = balance + ?, last_daily=?, streak=? WHERE guild_id=? AND user_id=? AND last_daily=?",
            amount, now, streak, ctx.guild.id, ctx.author.id, row["last_daily"],
        )
        if cur.rowcount == 0:
            return
        bonus = " 🎉 **Weekbonus!**" if day == len(DAILY_TRACK) else ""
        await ctx.send(
            f"💰 **| {ctx.author.display_name}**, hier is je daily reward: {c} **{num(amount)}**!{bonus}\n"
            f"{self.daily_track(day, claimed_today=True)}\n"
            f"-# 🔥 Streak: {streak} dag(en) • volgende daily <t:{now + 86400}:R> • mis je een dag, dan begin je weer bij dag 1",
            allowed_mentions=discord.AllowedMentions.none())

    @staticmethod
    def daily_track(day: int, claimed_today: bool) -> str:
        """Dag 1-7 van de week-streak: ✅ geclaimd, 🎁 nog te gaan."""
        parts = []
        for i, mult in enumerate(DAILY_TRACK, start=1):
            mark = "✅" if i <= day else ("🎁" if i < len(DAILY_TRACK) else "💎")
            parts.append(f"{mark}`D{i} ×{mult:g}`")
        return " ".join(parts)

    @commands.command(aliases=["werk"])
    async def work(self, ctx):
        """Werk elk uur voor wat munten."""
        cfg = await self.cfg(ctx.guild.id)
        await self.ensure(ctx.guild.id, ctx.author.id)
        row = await self.bot.db.fetchone("SELECT last_work FROM economy WHERE guild_id=? AND user_id=?", ctx.guild.id, ctx.author.id)
        wait = row["last_work"] + 3600 - int(time.time())
        if wait > 0:
            return await self.say(ctx, f"je bent moe. Je kunt weer werken <t:{int(time.time()) + wait}:R>.", "⏱")
        amount = random.randint(int(cfg["work_min"]), max(int(cfg["work_min"]), int(cfg["work_max"])))
        jobs = ["pizza's bezorgd", "een stream gemodereerd", "de kapper geholpen", "code geschreven", "schoenen verkocht",
                "Uber gereden", "de server opgeruimd", "een feestje gedraaid als DJ", "in de supermarkt gewerkt"]
        await self.bot.db.execute(
            "UPDATE economy SET balance = balance + ?, last_work=? WHERE guild_id=? AND user_id=?",
            amount, int(time.time()), ctx.guild.id, ctx.author.id,
        )
        await self.say(ctx, f"je hebt {random.choice(jobs)} en {self.cash(cfg)} **{num(amount)}** verdiend!", "💼")

    @commands.command(aliases=["give", "betaal"])
    async def pay(self, ctx, member: discord.Member, amount: str):
        """Geef munten aan iemand anders. ,pay @user 1k"""
        cfg = await self.cfg(ctx.guild.id)
        try:
            raw = str(amount).lower()
            n = int(float(raw[:-1]) * 1000) if raw.endswith("k") else int(raw.replace(",", "").replace(".", ""))
        except ValueError:
            n = 0
        if member.bot or member.id == ctx.author.id or n <= 0:
            return await self.say(ctx, "ongeldige ontvanger of bedrag.")
        if not await self.take(ctx.guild.id, ctx.author.id, n):
            return await self.say(ctx, f"je hebt niet genoeg {cfg['currency']}!")
        await self.add(ctx.guild.id, member.id, n)
        await self.say(ctx, f"je hebt {self.cash(cfg)} **{num(n)}** gegeven aan **{member.display_name}**!", "💳")

    @commands.command(aliases=["rich", "richest", "lbcasino", "toprich"])
    async def baltop(self, ctx):
        """De rijkste mensen van de server."""
        cfg = await self.cfg(ctx.guild.id)
        rows = await self.bot.db.fetchall(
            "SELECT user_id, balance FROM economy WHERE guild_id=? ORDER BY balance DESC LIMIT 10", ctx.guild.id
        )
        medals = ["🥇", "🥈", "🥉"]
        lines = [f"{medals[i] if i < 3 else f'`{i + 1}.`'} <@{r['user_id']}> — {self.money(r['balance'], cfg)}" for i, r in enumerate(rows)]
        await ctx.send(embed=embed("\n".join(lines) or "Nog niemand heeft munten.", title="🏆 Rijkste leden"))

    # ---------------- spellen ----------------
    @commands.command(aliases=["slot", "gokkast"])
    async def slots(self, ctx, bet: str = "100"):
        """Speel de gokkast. ,slots 100 / ,slots 1k / ,slots all"""
        amount = await self.place_bet(ctx, bet)
        if amount is None:
            return
        cfg = await self.cfg(ctx.guild.id)
        c = self.cash(cfg)
        name = ctx.author.display_name
        try:
            keys = list(SYMBOLS)
            weights = [SYMBOLS[k][1] for k in keys]
            result = random.choices(keys, weights=weights, k=3)

            def frame(shown: list[str | None], line2: str = BAR) -> str:
                reels = " ".join(self.sym(k, cfg) if k else self.sym(random.choice(keys), cfg) for k in shown)
                return (f"**`___SLOTS___`**\n"
                        f"` ` {reels} ` ` **{name}** zet {c} {num(amount)} in\n"
                        f"{line2}\n{BAR}")

            msg = await ctx.send(frame([None, None, None]), allowed_mentions=discord.AllowedMentions.none())
            for i in range(1, 3):
                await asyncio.sleep(1)
                await msg.edit(content=frame(result[:i] + [None] * (3 - i)))
            await asyncio.sleep(1)

            a, b, d = result
            if a == b == d:
                mult = SYMBOLS[a][2]
            elif len({a, b, d}) == 2:
                mult = PAIR_MULT
            else:
                mult = 0
            payout = int(amount * mult)
            await self.settle(ctx.guild.id, ctx.author.id, amount, payout)
            if a == b == d == "seven":
                line = f"{BAR}  💥 **JACKPOT!** en wint {c} **{num(payout)}**!!"
            elif payout:
                line = f"{BAR}  en wint {c} **{num(payout)}**"
            else:
                line = f"{BAR}  en verliest alles... :c"
            await self.show_result(msg, ctx, frame(result, line), payout if payout > amount else 0, cfg)
        finally:
            self.release(ctx)

    @commands.command(aliases=["paytable", "uitbetaling"])
    async def slotstable(self, ctx):
        """Uitbetalingstabel van de gokkast."""
        cfg = await self.cfg(ctx.guild.id)
        lines = [f"{self.sym(k, cfg) * 3} → ×{v[2]}" for k, v in reversed(list(SYMBOLS.items()))]
        lines.append(f"\nTwee gelijke symbolen → ×{PAIR_MULT}")
        await ctx.send(embed=embed("\n".join(lines), title="🎰 Uitbetalingen"))

    @commands.command(aliases=["bj", "21"])
    async def blackjack(self, ctx, bet: str = "100"):
        """Speel blackjack tegen de dealer (blackjack betaalt 3:2)."""
        amount = await self.place_bet(ctx, bet)
        if amount is None:
            return
        cfg = await self.cfg(ctx.guild.id)
        c = self.cash(cfg)
        view = BlackjackView(self, ctx, amount, cfg)
        p, d = card_value(view.player), card_value(view.dealer)
        none = discord.AllowedMentions.none()
        if p == 21 or d == 21:  # natural blackjack
            view.done = True
            view.stop()
            if p == 21 and d != 21:
                payout, text = int(amount * 2.5), f"🂡 **Blackjack!** en je wint {c} **{num(int(amount * 2.5))}**!!"
            elif p == d:
                payout, text = amount, "🤝 Allebei blackjack, gelijkspel."
            else:
                payout, text = 0, "😢 De dealer heeft blackjack, je verliest alles... :c"
            await self.settle(ctx.guild.id, ctx.author.id, amount, payout)
            self.release(ctx)
            content = view.render(final=True, result=text)
            msg = await ctx.send(content, allowed_mentions=none)
            if payout > amount:
                await self.show_result(msg, ctx, content, payout, cfg)
            return
        bal = await self.balance(ctx.guild.id, ctx.author.id)
        view.double.disabled = bal < amount
        view.message = await ctx.send(view.render(), view=view, allowed_mentions=none)

    @commands.command(aliases=["cf", "flip", "kopofmunt"])
    async def coinflip(self, ctx, *args: str):
        """Kop of munt (×2). ,cf all • ,cf 500 munt • ,cf kop 1k"""
        mapping = {"kop": "kop", "heads": "kop", "h": "kop", "munt": "munt", "tails": "munt", "t": "munt", "m": "munt", "k": "kop"}
        choice, bet = "kop", "100"
        for a in args[:2]:
            if a.lower() in mapping:
                choice = a.lower()
            else:
                bet = a
        amount = await self.place_bet(ctx, bet)
        if amount is None:
            return
        cfg = await self.cfg(ctx.guild.id)
        c = self.cash(cfg)
        pick = mapping[choice]
        try:
            head = f"**{ctx.author.display_name}** zet {c} {num(amount)} in en kiest **{pick}**"
            msg = await ctx.send(f"{head}\nDe munt draait... 🪙 `3`", allowed_mentions=discord.AllowedMentions.none())
            for n in ("2", "1"):
                await asyncio.sleep(1)
                await msg.edit(content=f"{head}\nDe munt draait... 🪙 `{n}`")
            await asyncio.sleep(1)
            outcome = random.choice(["kop", "munt"])
            won = outcome == pick
            payout = amount * 2 if won else 0
            await self.settle(ctx.guild.id, ctx.author.id, amount, payout)
            line = (f"De munt draait... 🪙 en het is **{outcome}**! Je wint {c} **{num(payout)}**!!" if won
                    else f"De munt draait... 🪙 en het is **{outcome}**, je verliest alles... :c")
            await self.show_result(msg, ctx, f"{head}\n{line}", payout, cfg)
        finally:
            self.release(ctx)

    @commands.command(aliases=["rou"])
    async def roulette(self, ctx, *args: str):
        """Roulette: rood/zwart/even/oneven (×2), groen/0 of een getal 0-36 (×36). ,roulette rood all • ,rou 1k zwart"""
        aliases = {"red": "rood", "r": "rood", "black": "zwart", "z": "zwart", "b": "zwart", "even": "even", "odd": "oneven",
                   "groen": "0", "green": "0"}
        kinds = {"rood", "zwart", "even", "oneven"}
        bet_on, bet = None, "100"
        for i, a in enumerate(args[:2]):
            a2 = aliases.get(a.lower(), a.lower())
            # een getal is alleen een vak als het als eerste staat en er nog een inzet volgt: ,rou 17 500
            is_vak = a2 in kinds or a.lower() in ("groen", "green") or (a2.isdigit() and int(a2) <= 36 and i == 0 and len(args) > 1)
            if bet_on is None and is_vak:
                bet_on = a2
            else:
                bet = a
        bet_on = bet_on or ""
        valid_number = bet_on.isdigit() and 0 <= int(bet_on) <= 36
        if bet_on not in kinds and not valid_number:
            return await self.say(ctx, "kies `rood`, `zwart`, `even`, `oneven`, `groen` of een getal 0-36. Bijv. `rou rood 500`")
        amount = await self.place_bet(ctx, bet)
        if amount is None:
            return
        cfg = await self.cfg(ctx.guild.id)
        c = self.cash(cfg)
        shown = "groen 0" if bet_on == "0" else bet_on
        try:
            head = f"**`___ROULETTE___`**\n**{ctx.author.display_name}** zet {c} {num(amount)} in op **{shown}**"
            msg = await ctx.send(f"{head}\n🎡 Het balletje rolt... `3`", allowed_mentions=discord.AllowedMentions.none())
            for n in ("2", "1"):
                await asyncio.sleep(1)
                await msg.edit(content=f"{head}\n🎡 Het balletje rolt... `{n}`")
            await asyncio.sleep(1)
            n = random.randint(0, 36)
            color = "groen" if n == 0 else ("rood" if n in RED else "zwart")
            dot = {"groen": "🟢", "rood": "🔴", "zwart": "⚫"}[color]
            if valid_number:
                mult = 36 if int(bet_on) == n else 0
            elif bet_on in {"rood", "zwart"}:
                mult = 2 if color == bet_on else 0
            else:
                mult = 2 if n != 0 and (n % 2 == 0) == (bet_on == "even") else 0
            payout = amount * mult
            await self.settle(ctx.guild.id, ctx.author.id, amount, payout)
            line = (f"🎡 Het balletje valt op {dot} **{n}** en je wint {c} **{num(payout)}**!!" if mult
                    else f"🎡 Het balletje valt op {dot} **{n}**, je verliest alles... :c")
            await self.show_result(msg, ctx, f"{head}\n{line}", payout, cfg)
        finally:
            self.release(ctx)

    # ---------------- beheer ----------------
    @commands.group(name="casino", invoke_without_command=True)
    async def casino_group(self, ctx):
        """Casino instellingen en uitleg."""
        cfg = await self.cfg(ctx.guild.id)
        p = ctx.clean_prefix
        e = embed(title="🎰 Casino", description="Speel met virtuele munten. Er wordt nooit met echt geld gespeeld.")
        e.add_field(name="Spellen", value=f"`{p}slots <inzet>` • `{p}bj <inzet>` • `{p}cf <inzet> [kop/munt]` • `{p}roulette rood <inzet>`\n"
                                          "Inzet: `100`, `1k`, `half` of `all`/`allin`. Gewonnen? Speel **dubbel of niks** (10 sec).", inline=False)
        data = await self.bot.db.get(ctx.guild.id)
        short = [k for k, t in data.get("cmd_prefixes", {}).items() if "casino" in t]
        if short:
            g = short[0]
            e.add_field(name="Snel typen", value=f"`{g} cash` • `{g} cf all` • `{g} s 1k` • `{g} bj 500` • `{g} d` (daily) • `{g} w` (work)", inline=False)
        e.add_field(name="Munten verdienen", value=f"`{p}daily` • `{p}work` • `{p}pay @user <bedrag>`", inline=False)
        e.add_field(name="Overig", value=f"`{p}bal` • `{p}baltop` • `{p}slotstable`", inline=False)
        e.add_field(name="Status", value="🟢 aan" if cfg["enabled"] else "🔴 uit")
        e.add_field(name="Daily", value=self.money(int(cfg["daily"]), cfg))
        e.add_field(name="Max inzet", value=self.money(int(cfg["max_bet"]), cfg) if cfg["max_bet"] else "geen")
        e.add_field(name="Kanalen", value=" ".join(f"<#{c}>" for c in cfg["channels"]) or "overal", inline=False)
        e.set_footer(text=f"Admins: {p}casino on/off • channel • daily • maxbet • emoji • {p}eco give/take/reset")
        await ctx.send(embed=e)

    async def _admin(self, ctx) -> bool:
        if ctx.author.guild_permissions.manage_guild:
            return True
        await ctx.send(embed=err("Je hebt **Manage Server** nodig."))
        return False

    @casino_group.command(name="on")
    async def c_on(self, ctx):
        """Zet het casino aan."""
        if await self._admin(ctx):
            await self.bot.db.update(ctx.guild.id, "casino", enabled=True)
            await ctx.send(embed=ok("Casino aan."))

    @casino_group.command(name="off")
    async def c_off(self, ctx):
        """Zet het casino uit."""
        if await self._admin(ctx):
            await self.bot.db.update(ctx.guild.id, "casino", enabled=False)
            await ctx.send(embed=ok("Casino uit."))

    @casino_group.command(name="channel")
    async def c_channel(self, ctx, channel: discord.TextChannel):
        """Beperk casino commands tot bepaalde kanalen (toggle)."""
        if not await self._admin(ctx):
            return
        data = await self.bot.db.get(ctx.guild.id)
        ch = data["casino"]["channels"]
        ch.remove(channel.id) if channel.id in ch else ch.append(channel.id)
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok("Casino kanalen: " + (" ".join(f"<#{c}>" for c in ch) or "overal")))

    @casino_group.command(name="daily")
    async def c_daily(self, ctx, amount: int):
        """Hoeveel munten de daily geeft."""
        if await self._admin(ctx):
            await self.bot.db.update(ctx.guild.id, "casino", daily=max(0, amount))
            await ctx.send(embed=ok(f"Daily: **{amount}**"))

    @casino_group.command(name="maxbet")
    async def c_maxbet(self, ctx, amount: int):
        """Maximale inzet per spel (0 = geen limiet)."""
        if await self._admin(ctx):
            await self.bot.db.update(ctx.guild.id, "casino", max_bet=max(0, amount))
            await ctx.send(embed=ok(f"Max inzet: **{amount or 'geen'}**"))

    @casino_group.command(name="currency")
    async def c_currency(self, ctx, emoji: str, *, name: str = "munten"):
        """Munt-emoji en naam. ,casino currency 💵 dollars"""
        if await self._admin(ctx):
            await self.bot.db.update(ctx.guild.id, "casino", emoji=emoji, currency=name)
            await ctx.send(embed=ok(f"Valuta: {emoji} {name}"))

    @casino_group.command(name="emoji")
    async def c_emoji(self, ctx, symbol: str = None, emoji: str = None):
        """Eigen server-emoji voor een gokkast symbool. ,casino emoji cherry <:kers:123>"""
        if not await self._admin(ctx):
            return
        if not symbol or symbol not in SYMBOLS:
            names = ", ".join(f"`{k}` {v[0]}" for k, v in SYMBOLS.items())
            return await ctx.send(embed=embed(f"Symbolen: {names}\nGebruik: `{ctx.clean_prefix}casino emoji cherry :jouwemoji:` (leeg = standaard)"))
        data = await self.bot.db.get(ctx.guild.id)
        if emoji:
            data["casino"]["emojis"][symbol] = emoji
        else:
            data["casino"]["emojis"].pop(symbol, None)
        await self.bot.db.save(ctx.guild.id, data)
        await ctx.send(embed=ok(f"`{symbol}` is nu {emoji or SYMBOLS[symbol][0]}"))

    @commands.group(name="eco", invoke_without_command=True)
    async def eco(self, ctx):
        """Beheer saldo's (admins)."""
        await ctx.invoke(self.bot.get_command("help"), command="eco")

    @eco.command(name="give")
    async def eco_give(self, ctx, member: discord.Member, amount: int):
        """Geef iemand munten."""
        if await self._admin(ctx):
            await self.add(ctx.guild.id, member.id, amount)
            await ctx.send(embed=ok(f"{member.mention} kreeg {self.money(amount, await self.cfg(ctx.guild.id))}."))

    @eco.command(name="take")
    async def eco_take(self, ctx, member: discord.Member, amount: int):
        """Haal munten weg bij iemand."""
        if await self._admin(ctx):
            await self.add(ctx.guild.id, member.id, -abs(amount))
            await ctx.send(embed=ok(f"{abs(amount)} munten weggehaald bij {member.mention}."))

    @eco.command(name="reset")
    async def eco_reset(self, ctx, member: discord.Member):
        """Reset iemands saldo naar het startbedrag."""
        if await self._admin(ctx):
            await self.bot.db.execute("DELETE FROM economy WHERE guild_id=? AND user_id=?", ctx.guild.id, member.id)
            await ctx.send(embed=ok(f"Saldo van {member.mention} gereset."))


async def setup(bot):
    await bot.add_cog(Casino(bot))
