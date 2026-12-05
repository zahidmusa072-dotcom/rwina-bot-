"""SQLite opslag. Guild-instellingen staan als JSON in één tabel, lijsten in eigen tabellen."""
import copy
import json
import os
from typing import Any

import aiosqlite

from . import config

DEFAULT_SETTINGS: dict[str, Any] = {
    "prefix": config.DEFAULT_PREFIX,
    "prefixes": [],  # extra prefixes naast de hoofdprefix
    "cmd_prefixes": {"g": ["casino"]},  # prefix -> categorieën/commands waarvoor hij werkt ("g cf all")
    "modlog_channel": None,
    "jail_role": None,
    "jail_channel": None,
    "mute_role": None,  # ,setup mute
    "imute_role": None,
    "rmute_role": None,
    "mod_confirm": True,  # ban/kick/softban/purge eerst laten bevestigen (10 sec)
    "verify": {
        "enabled": False,
        "channel": None,
        "role": None,
        "unverified_role": None,
        "mode": "reaction",  # reaction | button | captcha | math
        "panel_message": None,
        "min_account_age_days": 0,
        "title": "Welkom!",
        "description": "Klik op ✅ hieronder om jezelf te verifiëren en toegang te krijgen tot de server.\nDaarna kun je gezellig meepraten!",
        "button_label": "Verifiëren",
        "color": "#3BA2F5",
        "log_channel": None,
        "welcome_dm": "",
    },
    "tickets": {
        "category": None,
        "support_roles": [],
        "log_channel": None,
        "topics": [],  # [{"name": "Support", "description": "..."}]
        "max_open": 1,
        "panel_title": "Tickets",
        "panel_description": "Heb je hulp nodig? Klik op de knop om een ticket te openen.",
        "welcome_message": "Bedankt voor je ticket {user}! Het staff team helpt je zo snel mogelijk.",
        "counter": 0,
    },
    "antinuke": {
        "enabled": False,
        "whitelist": [],  # users/bots die alles mogen
        "admins": [],  # users die antinuke mogen instellen
        "punishment": "strip",  # strip | kick | ban
        "window": 60,  # seconden
        "thresholds": {
            "ban": 3,
            "kick": 3,
            "channel_delete": 2,
            "channel_create": 4,
            "role_delete": 2,
            "role_create": 4,
            "webhook_create": 2,
            "member_prune": 1,
        },
        "bot_add": True,
        "vanity": True,
        "dangerous_role_grant": True,
        "revert": True,
        "log_channel": None,
    },
    # Per rol limieten, bv: {"123": {"limits": {"ban": 5}, "blocked": ["channel_delete"]}}
    "role_limits": {},
    "role_limit_punishment": "strip",
    "staff": {
        "enabled": False,
        "ranks": [],  # rol ids van laag -> hoog
        "promote_points": 500,
        "demote_points": 100,
        "inactive_days": 7,
        "period_days": 7,
        "message_points": 1,
        "message_cooldown": 30,
        "voice_points_per_minute": 1,
        "log_channel": None,
        "exempt": [],
        "demote_lowest_removes": False,
        "last_evaluation": 0,
    },
    "social": {"reposter": True, "delete_original": False, "channels": []},
    "whisper": {"auto_transcribe": False},
    "voicemaster": {
        "category": None,
        "join_channel": None,
        "interface_channel": None,
        "default_name": "{user}'s kanaal",
        "default_limit": 0,
    },
    "giveaway": {"manager_role": None},
    "casino": {
        "enabled": True,
        "currency": "munten",
        "emoji": "🪙",
        "start_balance": 1000,
        "daily": 500,
        "work_min": 50,
        "work_max": 250,
        "max_bet": 0,  # 0 = geen limiet
        "channels": [],  # leeg = overal
        "emojis": {},  # eigen server-emoji per symbool, bv. {"cherry": "<:cherry:123>"}
    },
    "ai": {
        "enabled": True,
        "channels": [],  # kanalen waar de bot vrij meepraat
        "chance": 1,  # % kans dat hij uit zichzelf meepraat in die kanalen
        "persona": "",
        "style_notes": "",
    },
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id INTEGER PRIMARY KEY,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER, user_id INTEGER, mod_id INTEGER,
    reason TEXT, created_at INTEGER
);
CREATE TABLE IF NOT EXISTS tickets (
    channel_id INTEGER PRIMARY KEY,
    guild_id INTEGER, owner_id INTEGER, topic TEXT,
    claimed_by INTEGER, created_at INTEGER, closed INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS giveaways (
    message_id INTEGER PRIMARY KEY,
    guild_id INTEGER, channel_id INTEGER, host_id INTEGER,
    prize TEXT, winners INTEGER, ends_at INTEGER,
    required_role INTEGER, ended INTEGER DEFAULT 0,
    entrants TEXT DEFAULT '[]', winner_ids TEXT DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS staff_activity (
    guild_id INTEGER, user_id INTEGER,
    messages INTEGER DEFAULT 0, voice_seconds INTEGER DEFAULT 0,
    points INTEGER DEFAULT 0, total_points INTEGER DEFAULT 0,
    last_active INTEGER DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS staff_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER, user_id INTEGER, action TEXT,
    from_role INTEGER, to_role INTEGER, points INTEGER, created_at INTEGER
);
CREATE TABLE IF NOT EXISTS vm_channels (
    channel_id INTEGER PRIMARY KEY,
    guild_id INTEGER, owner_id INTEGER
);
CREATE TABLE IF NOT EXISTS economy (
    guild_id INTEGER, user_id INTEGER,
    balance INTEGER DEFAULT 0,
    last_daily INTEGER DEFAULT 0, streak INTEGER DEFAULT 0,
    last_work INTEGER DEFAULT 0,
    won INTEGER DEFAULT 0, lost INTEGER DEFAULT 0, games INTEGER DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS jailed (
    guild_id INTEGER, user_id INTEGER, roles TEXT,
    PRIMARY KEY (guild_id, user_id)
);
"""


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k not in ("role_limits", "cmd_prefixes"):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class Database:
    def __init__(self, path: str = config.DB_PATH):
        self.path = path
        self.conn: aiosqlite.Connection | None = None
        self._cache: dict[int, dict] = {}

    async def connect(self):
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()

    async def close(self):
        if self.conn:
            conn, self.conn = self.conn, None
            await conn.close()

    # ---------- generic helpers ----------
    async def execute(self, sql: str, *args):
        cur = await self.conn.execute(sql, args)
        await self.conn.commit()
        return cur

    async def fetchone(self, sql: str, *args):
        cur = await self.conn.execute(sql, args)
        return await cur.fetchone()

    async def fetchall(self, sql: str, *args):
        cur = await self.conn.execute(sql, args)
        return await cur.fetchall()

    # ---------- guild settings ----------
    async def get(self, guild_id: int) -> dict:
        if guild_id in self._cache:
            return self._cache[guild_id]
        row = await self.fetchone("SELECT data FROM guild_settings WHERE guild_id = ?", guild_id)
        stored = json.loads(row["data"]) if row else {}
        data = _deep_merge(DEFAULT_SETTINGS, stored)
        self._cache[guild_id] = data
        return data

    async def save(self, guild_id: int, data: dict):
        self._cache[guild_id] = data
        await self.execute(
            "INSERT INTO guild_settings (guild_id, data) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET data = excluded.data",
            guild_id,
            json.dumps(data),
        )

    async def update(self, guild_id: int, section: str | None = None, **values) -> dict:
        data = await self.get(guild_id)
        target = data[section] if section else data
        target.update(values)
        await self.save(guild_id, data)
        return data
