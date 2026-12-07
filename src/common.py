import os
import sqlite3
from pathlib import Path

from dotenv import load_dotenv
from telethon import TelegramClient

BASE = Path(__file__).resolve().parent.parent  # project root
load_dotenv(BASE / ".env")


def env(name: str, default: str | None = None) -> str:
    value = os.getenv(name, default)
    if value is None or value == "":
        raise SystemExit(f"Missing {name} in .env")
    return value


API_ID = int(env("API_ID"))
API_HASH = env("API_HASH")
SESSION_NAME = env("SESSION_NAME", "userbot")
MIN_MEMBERS = int(env("MIN_MEMBERS", "500"))


def get_db() -> sqlite3.Connection:
    db = sqlite3.connect(BASE / "groups.sqlite")
    db.row_factory = sqlite3.Row

    db.execute("""
        CREATE TABLE IF NOT EXISTS groups (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            tg_id         INTEGER NOT NULL UNIQUE,   -- e.g. -1001234567890
            username      TEXT,
            title         TEXT,
            active        INTEGER NOT NULL DEFAULT 1,
            last_error    TEXT,
            last_error_at TEXT,
            members       INTEGER,
            ban_strikes   INTEGER NOT NULL DEFAULT 0,
            last_ban_day  TEXT
        )
    """)

    # Upgrade older databases that were created before these columns existed
    cols = {r["name"] for r in db.execute("PRAGMA table_info(groups)")}
    for name, ddl in (
        ("last_error",    "ALTER TABLE groups ADD COLUMN last_error TEXT"),
        ("last_error_at", "ALTER TABLE groups ADD COLUMN last_error_at TEXT"),
        ("members",       "ALTER TABLE groups ADD COLUMN members INTEGER"),
        ("ban_strikes",   "ALTER TABLE groups ADD COLUMN ban_strikes INTEGER NOT NULL DEFAULT 0"),
        ("last_ban_day",  "ALTER TABLE groups ADD COLUMN last_ban_day TEXT"),
    ):
        if name not in cols:
            db.execute(ddl)

    db.execute("""
        CREATE TABLE IF NOT EXISTS state (
            key   TEXT PRIMARY KEY,
            value TEXT
        )
    """)

    db.commit()
    return db


def get_client() -> TelegramClient:
    return TelegramClient(str(BASE / SESSION_NAME), API_ID, API_HASH)
