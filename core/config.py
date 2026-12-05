import os

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on", "ja"}


TOKEN = os.getenv("DISCORD_TOKEN", "")
OWNER_IDS = {int(x) for x in os.getenv("OWNER_IDS", "").replace(" ", "").split(",") if x.isdigit()}
DEFAULT_PREFIX = os.getenv("DEFAULT_PREFIX", ",")

DASHBOARD_ENABLED = _bool("DASHBOARD_ENABLED", True)
DASHBOARD_HOST = os.getenv("DASHBOARD_HOST", "0.0.0.0")
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8080"))
DASHBOARD_URL = os.getenv("DASHBOARD_URL", f"http://localhost:{DASHBOARD_PORT}").rstrip("/")
CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "")
CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "")
DASHBOARD_SECRET = os.getenv("DASHBOARD_SECRET", "change-me")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
AI_MODEL = os.getenv("AI_MODEL", "claude-haiku-5-5")  # goedkoopste model; zet bv. claude-sonnet-5-5 voor slimmere antwoorden
AI_MAX_PER_HOUR = int(os.getenv("AI_MAX_PER_HOUR", "60"))  # max AI-antwoorden per server per uur (bespaart tokens)
WHISPER_LOCAL_MODEL = os.getenv("WHISPER_LOCAL_MODEL", "base")
YTDLP_COOKIES = os.getenv("YTDLP_COOKIES", "")

DB_PATH = os.getenv("DB_PATH", os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "bot.db"))

MODERN_UI = _bool("MODERN_UI", True)  # nieuwe Discord layout (Components V2); false = klassieke embeds

# kleurenpalet (accentkleur van de kaarten)
COLOR = 0x8B5CF6  # violet
COLOR_OK = 0x22C55E
COLOR_ERR = 0xF43F5E
COLOR_WARN = 0xF59E0B
