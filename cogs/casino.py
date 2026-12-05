"""Casino met virtuele munten: slots, blackjack, coinflip, roulette, daily, work, pay en leaderboard.

Er wordt nooit met echt geld gespeeld: munten bestaan alleen in de database van de bot.
"""
import asyncio
import random
import time

import discord
from discord.ext import commands

from core import config
from core.utils import embed, err, fmt_duration, ok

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
DECIDE_SECONDS = 10  # bedenktijd bij blackjack
COUNTDOWN = ["3️⃣", "2️⃣", "1️⃣"]  # aftellen voor de uitslag
MAX_DOUBLES = 5  # hoe vaak je achter elkaar dubbel of niks mag
PAIR_MULT = 1.75  # twee gelijke symbolen (RTP ≈ 92%)
SUITS = ["♠️", "♥️", "♣️", "♦️"]
RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
RED = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}
GREEN, LOSE, WIN, GOLD = 0x57F287, 0xED4245, 0x57F287, 0xF1C40F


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


class BlackjackView(discord.ui.View):
    def __init__(self, cog: "Casino", ctx, bet: int, cfg: dict):
        super().__init__(timeout=DECIDE_SECONDS)
        self.cog, self.ctx, self.bet, self.cfg = cog, ctx, bet, cfg
        self.deck = [(r, s) for r in RANKS for s in SUITS] * 4
        random.shuffle(self.deck)
        self.player = [self.deck.pop(), self.deck.pop()]
        self.dealer = [self.deck.pop(), self.deck.pop()]
        self.message: discord.Message | None = None
        self.done = False

    def render(self, final: bool = False, result: str = "", color: int = config.COLOR) -> discord.Embed:
        e = discord.Embed(title="🃏 Blackjack", color=color)
        e.add_field(name=f"Jij ({card_value(self.player)})", value=fmt_hand(self.player), inline=True)
        dealer_val = card_value(self.dealer) if final else "?"
        e.add_field(name=f"Dealer ({dealer_val})", value=fmt_hand(self.dealer, hide_second=not final), inline=True)
        e.add_field(name="Inzet", value=self.cog.money(self.bet, self.cfg), inline=False)
        if result:
            e.add_field(name="Resultaat", value=result, inline=False)
        else:
            e.add_field(name="⏳ Tijd", value=f"Kies <t:{int(time.time()) + DECIDE_SECONDS}:R>, anders sta je automatisch", inline=False)
        e.set_author(name=self.ctx.author.display_name, icon_url=self.ctx.author.display_avatar.url)
        return e

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("Dit is niet jouw spel.", ephemeral=True)
            return False
        return True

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
        if p > 21:
            payout, text, color = 0, "💥 Bust! Je bent over de 21.", LOSE
        elif d > 21 or p > d:
            payout, text, color = self.bet * 2, f"🎉 Gewonnen! +{self.cog.money(self.bet, self.cfg)}", WIN
        elif p == d:
            payout, text, color = self.bet, "🤝 Gelijkspel, je krijgt je inzet terug.", GOLD
        else:
            payout, text, color = 0, f"😢 Verloren. -{self.cog.money(self.bet, self.cfg)}", LOSE
        await self.cog.settle(self.ctx.guild.id, self.ctx.author.id, self.bet, payout)
        bal = await self.cog.balance(self.ctx.guild.id, self.ctx.author.id)
        e = self.render(final=True, result=f"{text}\nSaldo: {self.cog.money(bal, self.cfg)}", color=color)
        self.cog.release(self.ctx)
        dv = None
        if payout > self.bet:
            dv = DoubleView(self.cog, self.ctx, payout, self.cfg)
            dv.message = self.message
            e.set_footer(text="Dubbel of niks? Je hebt 10 seconden")
        if interaction:
            await interaction.response.edit_message(embed=e, view=dv)
        elif self.message:
            try:
                await self.message.edit(embed=e, view=dv)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Hit", emoji="➕", style=discord.ButtonStyle.primary)
    async def hit(self, interaction: discord.Interaction, _):
        self.player.append(self.deck.pop())
        if card_value(self.player) >= 21:
            return await self.finish(interaction)
        self.double.disabled = True
        await interaction.response.edit_message(embed=self.render(), view=self)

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


class DoubleView(discord.ui.View):
    """Na een winst: 10 seconden om dubbel-of-niks te spelen met je winst (50/50), of te cashen."""

    def __init__(self, cog: "Casino", ctx, winnings: int, cfg: dict, round_: int = 0):
        super().__init__(timeout=DECIDE_SECONDS)
        self.cog, self.ctx, self.winnings, self.cfg, self.round = cog, ctx, winnings, cfg, round_
        self.message: discord.Message | None = None
        self.double.label = f"Dubbel of niks ({cog.money_plain(winnings * 2, cfg)})"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("Dit is niet jouw spel.", ephemeral=True)
            return False
        return True

    @discord.ui.button(emoji="🎲", style=discord.ButtonStyle.success)
    async def double(self, interaction: discord.Interaction, _):
        self.stop()
        gid, uid = self.ctx.guild.id, self.ctx.author.id
        if not await self.cog.take(gid, uid, self.winnings):
            return await interaction.response.edit_message(
                embed=err("Je hebt je winst al uitgegeven, dubbel of niks kan niet meer."), view=None)
        won = random.random() < 0.5
        payout = self.winnings * 2 if won else 0
        await self.cog.settle(gid, uid, self.winnings, payout)
        bal = await self.cog.balance(gid, uid)
        m = self.cog.money
        if won:
            text = f"🎲 **Dubbel!** {m(self.winnings, self.cfg)} → {m(payout, self.cfg)}"
            nxt = DoubleView(self.cog, self.ctx, payout, self.cfg, self.round + 1) if self.round + 1 < MAX_DOUBLES else None
            e = embed(f"{text}\nSaldo: {m(bal, self.cfg)}" + (f"\n-# Nog een keer? Kies <t:{int(time.time()) + DECIDE_SECONDS}:R>" if nxt else ""),
                      title="🎲 Dubbel of niks", color=GOLD)
            await interaction.response.edit_message(embed=e, view=nxt)
            if nxt:
                nxt.message = self.message
        else:
            e = embed(f"💥 **Niks!** Je bent {m(self.winnings, self.cfg)} kwijt.\nSaldo: {m(bal, self.cfg)}",
                      title="🎲 Dubbel of niks", color=LOSE)
            await interaction.response.edit_message(embed=e, view=None)

    @discord.ui.button(label="Cash out", emoji="💰", style=discord.ButtonStyle.secondary)
    async def cashout(self, interaction: discord.Interaction, _):
        self.stop()
        await interaction.response.edit_message(view=None)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


class Casino(commands.Cog):
    """Casino met virtuele munten (geen echt geld)."""

    # korte namen die alleen werken met een casino-prefix (bv. "g s 1k"); ",s" blijft snipe
    short_aliases = {"s": "slots", "c": "balance", "d": "daily", "w": "work", "r": "roulette", "lb": "baltop"}

    def __init__(self, bot):
        self.bot = bot
        self.playing: set[tuple[int, int]] = set()

    # ---------------- helpers ----------------
    async def cfg(self, guild_id: int) -> dict:
        return (await self.bot.db.get(guild_id))["casino"]

    def money_plain(self, amount: int, cfg: dict) -> str:
        return f"{amount:,}".replace(",", ".")

    async def offer_double(self, ctx, msg: discord.Message, e: discord.Embed, winnings: int, cfg: dict):
        """Zet de uitslag in het bericht, met dubbel-of-niks knoppen als er gewonnen is."""
        if winnings <= 0:
            return await msg.edit(embed=e)
        view = DoubleView(self, ctx, winnings, cfg)
        view.message = msg
        e.set_footer(text=(e.footer.text + " • " if e.footer and e.footer.text else "") + "Dubbel of niks? Je hebt 10 seconden")
        await msg.edit(embed=e, view=view)

    def money(self, amount: int, cfg: dict) -> str:
        return f"{cfg['emoji']} **{amount:,}**".replace(",", ".")

    def sym(self, key: str, cfg: dict) -> str:
        return cfg["emojis"].get(key) or SYMBOLS[key][0]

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
        self.playing.discard((ctx.guild.id, ctx.author.id))

    async def countdown(self, ctx, title: str, text: str) -> discord.Message:
        """3… 2… 1… voor de uitslag; geeft het bericht terug om de uitslag in te zetten."""
        msg = await ctx.send(embed=embed(f"{text}\n## {COUNTDOWN[0]}", title=title))
        for n in COUNTDOWN[1:]:
            await asyncio.sleep(1)
            await msg.edit(embed=embed(f"{text}\n## {n}", title=title))
        await asyncio.sleep(1)
        return msg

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
                else:  # 1000 / 1.000
                    bet = int(raw.replace(".", "").replace(",", ""))
            except ValueError:
                await ctx.send(embed=err("Ongeldige inzet. Voorbeeld: `100`, `1k`, `half`, `all`."))
                return None
        max_bet = int(cfg["max_bet"] or 0)
        if max_bet and bet > max_bet:
            bet = max_bet
        if bet < 10:
            await ctx.send(embed=err(f"Minimale inzet is {self.money(10, cfg)}."))
            return None
        if (ctx.guild.id, ctx.author.id) in self.playing:
            await ctx.send(embed=err("Je bent al een spel aan het spelen."))
            return None
        if not await self.take(ctx.guild.id, ctx.author.id, bet):
            await ctx.send(embed=err(f"Je hebt niet genoeg saldo. Je hebt {self.money(bal, cfg)}."))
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
        self.release(ctx)

    # ---------------- saldo ----------------
    @commands.command(name="balance", aliases=["bal", "saldo", "wallet", "cash"])
    async def balance_cmd(self, ctx, member: discord.Member = None):
        """Bekijk je saldo (of dat van iemand anders)."""
        member = member or ctx.author
        cfg = await self.cfg(ctx.guild.id)
        await self.ensure(ctx.guild.id, member.id)
        row = await self.bot.db.fetchone("SELECT * FROM economy WHERE guild_id=? AND user_id=?", ctx.guild.id, member.id)
        e = embed(f"Saldo: {self.money(row['balance'], cfg)}", title=f"💰 {member.display_name}")
        e.set_thumbnail(url=member.display_avatar.url)
        e.add_field(name="Gewonnen", value=self.money(row["won"], cfg))
        e.add_field(name="Verloren", value=self.money(row["lost"], cfg))
        e.add_field(name="Spellen", value=row["games"])
        if row["streak"]:
            e.set_footer(text=f"Daily streak: {row['streak']} dagen 🔥")
        await ctx.send(embed=e)

    @commands.command(aliases=["dagelijks"])
    async def daily(self, ctx):
        """Haal je dagelijkse munten op (streak = bonus)."""
        cfg = await self.cfg(ctx.guild.id)
        await self.ensure(ctx.guild.id, ctx.author.id)
        row = await self.bot.db.fetchone("SELECT last_daily, streak FROM economy WHERE guild_id=? AND user_id=?", ctx.guild.id, ctx.author.id)
        now = int(time.time())
        wait = row["last_daily"] + 86400 - now
        if wait > 0:
            return await ctx.send(embed=err(f"Je kunt over **{fmt_duration(wait)}** weer je daily ophalen."))
        streak = row["streak"] + 1 if now - row["last_daily"] < 2 * 86400 else 1
        bonus = min(streak - 1, 7) * 0.1
        amount = int(int(cfg["daily"]) * (1 + bonus))
        await self.bot.db.execute(
            "UPDATE economy SET balance = balance + ?, last_daily=?, streak=? WHERE guild_id=? AND user_id=?",
            amount, now, streak, ctx.guild.id, ctx.author.id,
        )
        extra = f" (+{int(bonus * 100)}% streak bonus 🔥)" if bonus else ""
        await ctx.send(embed=ok(f"Je hebt {self.money(amount, cfg)} ontvangen{extra}! Streak: **{streak}** dag(en)."))

    @commands.command(aliases=["werk"])
    async def work(self, ctx):
        """Werk elk uur voor wat munten."""
        cfg = await self.cfg(ctx.guild.id)
        await self.ensure(ctx.guild.id, ctx.author.id)
        row = await self.bot.db.fetchone("SELECT last_work FROM economy WHERE guild_id=? AND user_id=?", ctx.guild.id, ctx.author.id)
        wait = row["last_work"] + 3600 - int(time.time())
        if wait > 0:
            return await ctx.send(embed=err(f"Je bent moe. Probeer het over **{fmt_duration(wait)}** opnieuw."))
        amount = random.randint(int(cfg["work_min"]), max(int(cfg["work_min"]), int(cfg["work_max"])))
        jobs = ["pizza's bezorgd", "een stream gemodereerd", "de kapper geholpen", "code geschreven", "schoenen verkocht",
                "Uber gereden", "de server opgeruimd", "een feestje gedraaid als DJ", "in de supermarkt gewerkt"]
        await self.bot.db.execute(
            "UPDATE economy SET balance = balance + ?, last_work=? WHERE guild_id=? AND user_id=?",
            amount, int(time.time()), ctx.guild.id, ctx.author.id,
        )
        await ctx.send(embed=ok(f"Je hebt {random.choice(jobs)} en {self.money(amount, cfg)} verdiend."))

    @commands.command(aliases=["give", "betaal"])
    async def pay(self, ctx, member: discord.Member, amount: int):
        """Geef munten aan iemand anders."""
        cfg = await self.cfg(ctx.guild.id)
        if member.bot or member.id == ctx.author.id or amount <= 0:
            return await ctx.send(embed=err("Ongeldige ontvanger of bedrag."))
        if not await self.take(ctx.guild.id, ctx.author.id, amount):
            return await ctx.send(embed=err("Je hebt niet genoeg saldo."))
        await self.add(ctx.guild.id, member.id, amount)
        await ctx.send(embed=ok(f"Je hebt {self.money(amount, cfg)} gegeven aan {member.mention}."))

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
    @commands.cooldown(1, 3, commands.BucketType.user)
    async def slots(self, ctx, bet: str = "100"):
        """Speel de gokkast. ,slots 100 / ,slots 1k / ,slots all"""
        amount = await self.place_bet(ctx, bet)
        if amount is None:
            return
        cfg = await self.cfg(ctx.guild.id)
        try:
            keys = list(SYMBOLS)
            weights = [SYMBOLS[k][1] for k in keys]
            result = random.choices(keys, weights=weights, k=3)

            def frame(shown: list[str | None], title="🎰 Slots", desc="⏳ Uitslag over 3️⃣"):
                reel = " │ ".join(self.sym(k, cfg) if k else self.sym(random.choice(keys), cfg) for k in shown)
                e = discord.Embed(title=title, description=f"## ┃ {reel} ┃\n{desc}", color=0x9B59B6)
                e.set_author(name=ctx.author.display_name, icon_url=ctx.author.display_avatar.url)
                e.set_footer(text=f"Inzet: {amount:,}".replace(",", "."))
                return e

            msg = await ctx.send(embed=frame([None, None, None]))
            for i in range(1, 3):
                await asyncio.sleep(1)
                await msg.edit(embed=frame(result[:i] + [None] * (3 - i), desc=f"⏳ Uitslag over {COUNTDOWN[i]}"))
            await asyncio.sleep(1)

            a, b, c = result
            if a == b == c:
                mult = SYMBOLS[a][2]
            elif len({a, b, c}) == 2:
                mult = PAIR_MULT
            else:
                mult = 0
            payout = int(amount * mult)
            await self.settle(ctx.guild.id, ctx.author.id, amount, payout)
            bal = await self.balance(ctx.guild.id, ctx.author.id)
            if a == b == c == "seven":
                desc, color, title = f"💥 **JACKPOT!** Je wint {self.money(payout, cfg)} (×{mult})", GOLD, "🎰 JACKPOT 🎰"
            elif mult >= 1:
                desc, color, title = f"🎉 Je wint {self.money(payout, cfg)} (×{mult})", WIN, "🎰 Slots"
            else:
                desc, color, title = f"😢 Je verliest {self.money(amount, cfg)}", LOSE, "🎰 Slots"
            e = frame(result, title=title, desc=f"{desc}\nSaldo: {self.money(bal, cfg)}")
            e.color = color
            await self.offer_double(ctx, msg, e, payout if payout > amount else 0, cfg)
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
        view = BlackjackView(self, ctx, amount, cfg)
        p, d = card_value(view.player), card_value(view.dealer)
        if p == 21 or d == 21:  # natural blackjack
            view.done = True
            view.stop()
            if p == 21 and d != 21:
                payout, text, color = int(amount * 2.5), f"🂡 **Blackjack!** +{self.money(int(amount * 1.5), cfg)}", GOLD
            elif p == d:
                payout, text, color = amount, "🤝 Allebei blackjack, gelijkspel.", GOLD
            else:
                payout, text, color = 0, "😢 De dealer heeft blackjack.", LOSE
            await self.settle(ctx.guild.id, ctx.author.id, amount, payout)
            self.release(ctx)
            bal = await self.balance(ctx.guild.id, ctx.author.id)
            return await ctx.send(embed=view.render(final=True, result=f"{text}\nSaldo: {self.money(bal, cfg)}", color=color))
        bal = await self.balance(ctx.guild.id, ctx.author.id)
        view.double.disabled = bal < amount
        view.message = await ctx.send(embed=view.render(), view=view)

    @commands.command(aliases=["cf", "flip", "kopofmunt"])
    @commands.cooldown(1, 2, commands.BucketType.user)
    async def coinflip(self, ctx, *args: str):
        """Kop of munt (×1,95). ,cf all • ,cf 500 munt • ,cf kop 1k"""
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
        try:
            msg = await self.countdown(ctx, "🪙 Kop of munt", f"De munt draait… jij koos **{mapping[choice]}**")
            outcome = random.choice(["kop", "munt"])
            won = outcome == mapping[choice]
            payout = int(amount * 1.95) if won else 0
            await self.settle(ctx.guild.id, ctx.author.id, amount, payout)
            bal = await self.balance(ctx.guild.id, ctx.author.id)
            text = (f"Het is **{outcome}**! 🎉 Je wint {self.money(payout, cfg)}" if won
                    else f"Het is **{outcome}**. 😢 Je verliest {self.money(amount, cfg)}")
            e = embed(f"{text}\nSaldo: {self.money(bal, cfg)}", title="🪙 Kop of munt", color=WIN if won else LOSE)
            await self.offer_double(ctx, msg, e, payout, cfg)
        finally:
            self.release(ctx)

    @commands.command(aliases=["rou"])
    @commands.cooldown(1, 3, commands.BucketType.user)
    async def roulette(self, ctx, *args: str):
        """Roulette: rood/zwart/even/oneven (×2), groen/0 of een getal 0-36 (×36). ,roulette rood all • ,rou 1k zwart"""
        aliases = {"red": "rood", "r": "rood", "black": "zwart", "z": "zwart", "b": "zwart", "even": "even", "odd": "oneven",
                   "groen": "0", "green": "0"}
        kinds = {"rood", "zwart", "even", "oneven"}
        bet_on, bet = None, "100"
        for i, a in enumerate(args[:2]):
            a2 = aliases.get(a.lower(), a.lower())
            # een getal is alleen een inzet-vak als het als eerste staat en er nog een inzet volgt: ,rou 17 500
            is_vak = a2 in kinds or a.lower() in ("groen", "green") or (a2.isdigit() and int(a2) <= 36 and i == 0 and len(args) > 1)
            if bet_on is None and is_vak:
                bet_on = a2
            else:
                bet = a
        bet_on = bet_on or ""
        valid_number = bet_on.isdigit() and 0 <= int(bet_on) <= 36
        if bet_on not in {"rood", "zwart", "even", "oneven"} and not valid_number:
            return await ctx.send(embed=err("Kies `rood`, `zwart`, `even`, `oneven`, `groen` of een getal 0-36."))
        amount = await self.place_bet(ctx, bet)
        if amount is None:
            return
        cfg = await self.cfg(ctx.guild.id)
        try:
            msg = await self.countdown(ctx, "🎡 Roulette", f"Het balletje rolt… jij zette op **{bet_on}**")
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
            bal = await self.balance(ctx.guild.id, ctx.author.id)
            text = (f"🎉 Je wint {self.money(payout, cfg)} (×{mult})" if mult else f"😢 Je verliest {self.money(amount, cfg)}")
            e = embed(f"Het balletje valt op {dot} **{n}** ({color})\n{text}\nSaldo: {self.money(bal, cfg)}",
                      title="🎡 Roulette", color=WIN if mult else LOSE)
            await self.offer_double(ctx, msg, e, payout, cfg)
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
