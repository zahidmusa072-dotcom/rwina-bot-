import asyncio
import logging
import sys

import discord
from discord.ext import commands
from discord.ext.commands.core import _CaseInsensitiveDict

from core import config
from core import ui
from core.database import Database
from core.utils import all_prefixes, err

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
log = logging.getLogger("bot")

COGS = [
    "cogs.core",
    "cogs.moderation",
    "cogs.verify",
    "cogs.tickets",
    "cogs.stats",
    "cogs.staff",
    "cogs.giveaways",
    "cogs.social",
    "cogs.antinuke",
    "cogs.voicemaster",
    "cogs.whisper",
    "cogs.ai",
    "cogs.casino",
]


async def get_prefix(bot: "Bot", message: discord.Message):
    if not message.guild:
        return commands.when_mentioned_or(config.DEFAULT_PREFIX)(bot, message)
    settings = await bot.db.get(message.guild.id)
    return commands.when_mentioned_or(*all_prefixes(settings))(bot, message)


class Bot(commands.Bot):
    def __init__(self):
        if config.MODERN_UI:
            ui.install()
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        intents.presences = True
        intents.voice_states = True
        intents.moderation = True
        super().__init__(
            command_prefix=get_prefix,
            intents=intents,
            help_command=None,
            case_insensitive=True,
            strip_after_prefix=True,  # ', help' werkt ook
            owner_ids=config.OWNER_IDS or None,
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, replied_user=False),
        )
        self.db = Database()
        self.dashboard = None

    async def setup_hook(self):
        await self.db.connect()
        for cog in COGS:
            await self.load_extension(cog)
            log.info("Cog geladen: %s", cog)
        # ook subcommands hoofdletterongevoelig (,Ticket Setup)
        for cmd in self.walk_commands():
            if isinstance(cmd, commands.Group) and not cmd.case_insensitive:
                cmd.case_insensitive = True
                cmd.all_commands = _CaseInsensitiveDict(cmd.all_commands)
        if config.DASHBOARD_ENABLED:
            from dashboard.server import Dashboard

            self.dashboard = Dashboard(self)
            await self.dashboard.start()
        try:
            synced = await self.tree.sync()
            log.info("%d slash commands gesynchroniseerd", len(synced))
        except discord.HTTPException as e:
            log.warning("Slash sync mislukt: %s", e)

    async def on_ready(self):
        log.info("Ingelogd als %s (%s) in %d servers", self.user, self.user.id, len(self.guilds))
        log.info(
            "Invite link: https://discord.com/oauth2/authorize?client_id=%s&permissions=8&scope=bot%%20applications.commands",
            self.user.id,
        )
        await self.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name=",help"))

    async def close(self):
        if self.dashboard:
            dashboard, self.dashboard = self.dashboard, None
            await dashboard.stop()
        # eerst de cogs uitladen (cog_unload kan de database nog nodig hebben), daarna pas de db dicht
        await super().close()
        await self.db.close()

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError):
        if hasattr(ctx.command, "on_error"):
            return
        error = getattr(error, "original", error)
        if isinstance(error, commands.CommandNotFound):
            return
        if isinstance(error, commands.MissingPermissions):
            perms = ", ".join(p.replace("_", " ") for p in error.missing_permissions)
            return await ctx.send(embed=err(f"Je mist de permissie: **{perms}**"))
        if isinstance(error, commands.BotMissingPermissions):
            perms = ", ".join(p.replace("_", " ") for p in error.missing_permissions)
            return await ctx.send(embed=err(f"Ik mis de permissie: **{perms}**"))
        if isinstance(error, commands.MissingRequiredArgument):
            usage = f"{ctx.clean_prefix}{ctx.command.qualified_name} {ctx.command.signature}"
            return await ctx.send(embed=err(f"Ontbrekend argument `{error.param.name}`.\nGebruik: `{usage}`"))
        if isinstance(error, (commands.MemberNotFound, commands.UserNotFound)):
            return await ctx.send(embed=err("Gebruiker niet gevonden."))
        if isinstance(error, commands.RoleNotFound):
            return await ctx.send(embed=err("Rol niet gevonden."))
        if isinstance(error, commands.ChannelNotFound):
            return await ctx.send(embed=err("Kanaal niet gevonden."))
        if isinstance(error, commands.BadArgument):
            return await ctx.send(embed=err(str(error)))
        if isinstance(error, commands.CommandOnCooldown):
            return await ctx.send(embed=err(f"Rustig aan! Probeer opnieuw over {error.retry_after:.1f}s."))
        if isinstance(error, commands.NoPrivateMessage):
            return await ctx.send(embed=err("Dit command werkt alleen in een server."))
        if isinstance(error, commands.CheckFailure):
            return await ctx.send(embed=err(str(error) or "Je hebt geen toegang tot dit command."))
        if isinstance(error, discord.Forbidden):
            return await ctx.send(embed=err("Ik heb hier geen permissies voor (check mijn rol-positie)."))
        log.exception("Fout in command %s", ctx.command, exc_info=error)
        await ctx.send(embed=err(f"Er ging iets mis: `{type(error).__name__}: {error}`"))


async def main():
    if not config.TOKEN:
        print("DISCORD_TOKEN ontbreekt. Kopieer .env.example naar .env en vul je token in.")
        sys.exit(1)
    bot = Bot()
    try:
        async with bot:
            await bot.start(config.TOKEN)
    except discord.LoginFailure:
        print("\n[FOUT] Je token klopt niet. Verwijder het bestand .env en start opnieuw met de juiste token.")
    except discord.PrivilegedIntentsRequired:
        print(
            "\n[FOUT] Zet in de Discord Developer Portal bij 'Bot' deze 3 schakelaars aan en sla op:\n"
            "  - Presence Intent\n  - Server Members Intent\n  - Message Content Intent"
        )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
