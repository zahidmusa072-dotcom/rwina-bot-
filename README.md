# Discord bot + dashboard

Alles-in-één bot met prefix `,` en een eigen web dashboard.

| Module | Wat het doet |
|---|---|
| 🔨 Moderatie | ban, unban, softban, kick, timeout, mute/imute/rmute (met rollen), warn/warnings, purge, lock/unlock, hide, slowmode, nick, role, jail, snipe/editsnipe, mod-log, `,setup mute/jail/all` |
| ⛔ Blacklist | `/blacklist add` met **hardban** (blijft verbannen, ook als iemand de ban weghaalt) of **softban** (eruit + berichten weg, bij terugkomen opnieuw), `/blacklist remove`, `/blacklist` lijst, `,hardban` |
| ✅ Verificatie | ✅ reactie (standaard, zoals je voorbeeld), knop, captcha-afbeelding of rekensom; eigen tekst/kleur, min. accountleeftijd, unverified-rol, log, welkomst-DM |
| 🎫 Tickets | paneel met knop, onderwerpen, claimen, sluiten met bevestiging, transcript naar logkanaal + DM, add/remove/rename |
| 📊 Call & chat | `,vc` wie zit er in call (per kanaal), `,chat` actieve chatters + online status, `,activity` alles in één |
| 📈 Staff levels | ladder van rollen; punten voor berichten en voice-minuten; promotie bij genoeg punten, demotie bij te weinig punten of inactiviteit; leaderboard, geschiedenis, handmatig promoten/demoten |
| 🎉 Giveaways | meedoen met 🎉 (zoals je voorbeeld), "This giveaway has ended"-embed, reroll, vereiste rol, manager-rol |
| 📱 Socials | TikTok/Instagram/YouTube Shorts/X/Reddit links worden automatisch als video gerepost; `,snap`, `,tiktok`, `,ig`, `,yt` tonen profielen |
| 🛡️ AntiNuke | drempels per actie, bot-toevoegen blokkeren, vanity-bescherming, gevaarlijke rollen, acties terugdraaien, straf: strip/kick/ban, whitelist + antinuke admins |
| 🚫 Rol limieten | limiteer een rol, ook met **Administrator**: max X bans/kicks/… per uur of een actie helemaal blokkeren |
| 🔊 VoiceMaster | join-to-create met het paneel uit je voorbeeld (lock, unlock, ghost, reveal, claim, disconnect, music mode, info, +/−) en `,vm` commands |
| 🎙️ Whisper | spraakberichten → tekst (`,transcribe` of automatisch) + `,whisper @user tekst` anoniem fluisteren (staff ziet het in de mod-log) |
| 🧠 AI chat | beantwoordt vragen, praat mee bij een mention of reply en (optioneel) uit zichzelf in gekozen kanalen. Leest mee en leert de stijl/slang van je server |
| 🎰 Casino | virtuele munten (geen echt geld): `,slots`, `,blackjack`, `,coinflip`, `,roulette`, `,daily`, `,work`, `,bal`, `,pay`, `,baltop`. Per server instelbaar: aan/uit, kanalen, daily, max inzet, eigen emoji voor de gokkast
| 🌐 Dashboard | login met Discord, alle modules instellen, panelen versturen, giveaways starten, staff leaderboard |

---

## 1. Bot aanmaken: token + OAuth (5 minuten)

Een token kan niemand anders voor je maken: die hoort bij **jouw** Discord-account. Zo haal je hem op:

1. Ga naar <https://discord.com/developers/applications> → **New Application** → geef een naam.
2. Tab **Bot**:
   - **Reset Token** → kopieer → dit is `DISCORD_TOKEN`. Deel hem met niemand en zet hem nooit in een chat of op GitHub.
   - Zet alle drie de **Privileged Gateway Intents** aan: *Presence*, *Server Members*, *Message Content*.
3. Tab **OAuth2**:
   - Kopieer **Client ID** → `DISCORD_CLIENT_ID`
   - **Reset Secret** → kopieer → `DISCORD_CLIENT_SECRET`
   - Bij **Redirects** → **Add Redirect**: `http://localhost:8080/callback` (of `https://jouwdomein.nl/callback` als je hem online zet). Dit moet exact gelijk zijn aan `DASHBOARD_URL` + `/callback`.
4. Bot in je server zetten (vervang `CLIENT_ID`):
   ```
   https://discord.com/oauth2/authorize?client_id=CLIENT_ID&permissions=8&scope=bot%20applications.commands
   ```
   De bot print deze link ook in de console zodra hij opstart.
5. Zet in je server de rol van de bot **helemaal bovenaan**. Anders kan anti-nuke admins niet straffen.

## Snelste manier: op je eigen Windows pc

1. Installeer Python via <https://www.python.org/downloads/>. Vink onderaan **"Add python.exe to PATH"** aan.
2. Download deze bot als ZIP en pak hem uit (rechtermuisknop → **Alles uitpakken**).
3. Dubbelklik op **`start.bat`**.
4. De eerste keer vraagt hij je bot token en je Discord user ID. Plak ze (rechtermuisknop = plakken) en druk op Enter.
5. Laat het zwarte venster open: zolang dat openstaat, is de bot online.

Verkeerde token ingevuld? Verwijder het bestand `.env` en start `start.bat` opnieuw.

## 2. Installeren en starten

Je hebt Python 3.11 of nieuwer nodig, plus `ffmpeg` (voor de video-reposter).

```bash
cd discord-bot
```

```bash
python -m venv venv
```

```bash
source venv/bin/activate
```

```bash
pip install -r requirements.txt
```

```bash
cp .env.example .env
```

Vul `.env` in (token, client id/secret, `DASHBOARD_SECRET`, `OWNER_IDS` = jouw eigen user ID). Start daarna de bot:

```bash
python bot.py
```

Het dashboard staat dan op `http://localhost:8080`.

### Met Docker

```bash
docker build -t mijnbot .
```

```bash
docker run -d --name mijnbot --env-file .env -p 8080:8080 -v $(pwd)/data:/app/data --restart unless-stopped mijnbot
```

### Online zetten (VPS)

- Zet de bot op een VPS (Hetzner, Contabo, Oracle free tier…) met Docker of systemd.
- Zet een domein ervoor met HTTPS (Caddy is het makkelijkst: `jouwdomein.nl { reverse_proxy localhost:8080 }`).
- Zet `DASHBOARD_URL=https://jouwdomein.nl` en voeg `https://jouwdomein.nl/callback` toe als redirect in de Developer Portal.

## 3. Optioneel

- **AI chat**: maak een API key aan op <https://console.anthropic.com> en zet hem als `ANTHROPIC_API_KEY`. Standaardmodel: `claude-haiku-5-5`, het goedkoopste model (ongeveer 25-40x goedkoper dan Opus). Wil je slimmere antwoorden, zet dan `AI_MODEL=claude-sonnet-5-5`. Zuinig ingesteld: korte antwoorden, alleen de laatste 12 chatberichten als context, geen "denk"-tokens, en max `AI_MAX_PER_HOUR` (standaard 60) antwoorden per server per uur. Meepraat-kans staat standaard op 1%.
- **Whisper**: zet `OPENAI_API_KEY` (Whisper API), of draai lokaal met `pip install faster-whisper`.
- **Instagram reposts**: Instagram vraagt soms om in te loggen. Exporteer dan je cookies als `cookies.txt` en zet het pad in `YTDLP_COOKIES`.

## Nieuw: design, prefixes en countdowns

- **Modern design:** alle berichten gebruiken de nieuwe Discord layout (Components V2): kaarten met een gekleurde rand, kopjes, scheidingslijnen en de knoppen eronder. Niet tevreden? Zet `MODERN_UI=false` in `.env` voor de klassieke embeds.
- **Prefixes:** de hoofdprefix (standaard `,`), tot 5 extra prefixes (`,prefix add !`), en een mention van de bot werken altijd. Commands zijn niet hoofdlettergevoelig en `, help` (met spatie) werkt ook.
- **Prefix per command:** het casino werkt standaard ook met `g`: `g cash`, `g cf all`, `g s 1k`, `g bj 500`, `g d` (daily), `g w` (work). Zelf instellen: `,cmdprefix add <prefix> <categorie/command>` (bijv. `,cmdprefix add ? tickets`), weghalen met `,cmdprefix remove g`. `,help <command>` laat per command zien welke prefixes werken.
- **Casino ziet eruit als OwO:** korte tekstberichten die live bijwerken (`___SLOTS___` met draaiende rollen, "zet X in … en wint Y"), met een eigen paars geld-icoon dat de bot zelf als emoji uploadt bij de eerste start (`assets/cash.png`, vervang dat plaatje voor een ander icoon). Coinflip betaalt ×2.
- **Casino (OwO-stijl):** inzet in elke volgorde (`g cf 500 munt`, `g cf all`), `all`/`allin`/`half`/`1k`. Gewonnen? Dan krijg je 10 sec de knop **🎲 Dubbel of niks** (50/50, max 5x achter elkaar) of **💰 Cash out**. Alles met virtuele munten, geen echt geld.
- **Casino cooldown en daily:** na elk spel 5 sec wachten. `g daily` kun je elke 24 uur claimen; claim je binnen 48 uur opnieuw, dan loopt je streak door (dag 1 ×1 tot dag 7 ×3 weekbonus). Het paarse geld-icoon is ook het jackpot symbool in de gokkast.
- **Countdowns (10 sec):** blackjack (10 sec bedenktijd, daarna automatisch stand), 3-2-1 bij slots/coinflip/roulette, de laatste 10 sec van een giveaway tellen live af, `,ban`/`,kick`/`,softban`/`,purge` vragen 10 sec om bevestiging (`,modconfirm off` om uit te zetten) en captcha/rekensom bij verify moet binnen 10 sec.

## Blacklist, hardban en mutes

- `/blacklist add user:<iemand> mode:hardban reden:...` (of `,bl add @iemand hardban reden`). Werkt ook met een ID van iemand die niet in de server zit.
  - **hardban**: verbannen. Haalt iemand (ook een andere admin) de ban weg, dan bant de bot meteen opnieuw. Alleen `/blacklist remove` heft het op.
  - **softban**: verbannen en direct weer unbannen, zodat de berichten van de laatste 7 dagen weg zijn. Komt diegene terug, dan gebeurt het opnieuw zolang die op de blacklist staat.
- **Over "IP ban":** een bot kan geen IP-adressen zien of bannen; dat kan alleen Discord zelf. Een gewone Discord ban blokkeert intern al nieuwe accounts van dezelfde persoon. De hardban zorgt dat de ban niet weg kan.
- `,setup mute` maakt **muted** (niet typen/praten), **imuted** (geen afbeeldingen/embeds) en **rmuted** (geen reacties) en zet ze in alle kanalen. `,setup jail` maakt de **jailed** rol + **#jail**. `,setup all` doet alles in 1x en maakt ook **#mod-logs** als die er nog niet is. Bestaande rollen worden hergebruikt en nieuwe kanalen krijgen de regels automatisch.
- `,mute @iemand [1h] [reden]` (zonder tijd = tot `,unmute`), `,imute`, `,rmute`, `,unmute`, `,iunmute`, `,runmute`. Wie gemute of gejaild is en de server verlaat, krijgt de rol terug bij terugkomen. Zonder mute rol valt `,mute` terug op een Discord timeout (`,timeout` / `,to` blijft ook gewoon werken).

## 4. Snel instellen in Discord

```
,setup all                               → mute rollen + jail + mod-logs in 1x
,verify setup #verify @Member            → ✅ reactie-verificatie (of: button / captcha / math)
,ticket setup #tickets [Categorie]       → ticket paneel
,ticket supportrole @Staff
,vm setup                                → VoiceMaster kanalen + paneel
,an enable                               → anti-nuke aan (alleen eigenaar/antinuke admins)
,an whitelist @vertrouwdeBot
,rl set @Admin ban 3                     → @Admin max 3 bans per uur
,rl block @Admin channel_delete          → @Admin mag geen kanalen verwijderen
,staff rank add @Trial / @Mod / @Admin   → ladder van laag naar hoog
,staff enable
,gstart 1d 1 3x nitro --role @Booster
,ai channel #general   ,ai chance 1
,casino channel #casino   ,casino daily 500   ,casino maxbet 10000
,casino emoji cherry :jouwemoji:        → eigen plaatjes in de gokkast
,prefix add !                            → ! werkt nu ook naast ,
,cmdprefix                               → g cash / g cf all / g s 1k (casino)
,help                                    → alles
```

Alles hierboven kun je ook via het dashboard doen.

## Hoe "admins limiteren" werkt

Discord laat geen enkele bot een administrator vooraf tegenhouden. Deze bot leest daarom live de **audit log**. Zodra iemand met een gelimiteerde rol een geblokkeerde actie doet, of over zijn limiet per uur gaat, gebeurt dit binnen een seconde:

1. de actie wordt teruggedraaid waar dat kan (unban, kanaal/rol herstellen, webhook/bot verwijderen, rollen terugzetten);
2. de dader wordt gestraft (`strip` = alle rollen eraf + 1 uur timeout, of kick/ban);
3. er komt een melding in het log-kanaal (of als DM naar de eigenaar).

Alleen de server-eigenaar, de bot-owner (`OWNER_IDS`) en de gewhiteliste users ontsnappen hieraan.

## Projectstructuur

```
bot.py               start de bot + dashboard
core/                config, database (SQLite), helpers
cogs/                één bestand per module
dashboard/           webserver, templates, css
data/bot.db          wordt automatisch aangemaakt
```
