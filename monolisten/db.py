"""SQLite state: shows (subscriptions plus the one-off inbox) and episodes."""
import sqlite3
from datetime import datetime, timezone

from .common import DATA_DIR

DB_PATH = DATA_DIR / "monolisten.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS shows (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,              -- podcast | youtube | inbox
    title TEXT NOT NULL,
    url TEXT UNIQUE,                 -- RSS feed or YouTube channel URL (NULL for inbox)
    feed_slug TEXT UNIQUE NOT NULL,  -- name of our private feed
    description TEXT DEFAULT '',
    image TEXT DEFAULT '',
    subscribed INTEGER DEFAULT 1,
    created_at TEXT,
    last_checked TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS pending_links (
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL,
    mode TEXT NOT NULL,              -- oneoff | subscribe
    created_at TEXT,
    cut_ads INTEGER DEFAULT 1,
    instructions TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY,
    show_id INTEGER NOT NULL REFERENCES shows(id),
    guid TEXT NOT NULL,
    kind TEXT NOT NULL,              -- podcast | youtube
    source_url TEXT NOT NULL,        -- feed URL (podcast, with guid) or video URL (youtube)
    title TEXT DEFAULT '',
    description TEXT DEFAULT '',
    published TEXT DEFAULT '',
    image TEXT DEFAULT '',
    status TEXT NOT NULL,            -- new | processing | done | failed | skipped | deleted
    error TEXT,
    slug TEXT,
    clean_file TEXT,
    duration REAL,
    size INTEGER,
    removed_seconds REAL,
    keep INTEGER DEFAULT 0,
    played_at TEXT,
    created_at TEXT,
    processed_at TEXT,
    UNIQUE (show_id, guid)
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    cols = {r["name"] for r in con.execute("PRAGMA table_info(shows)")}
    if "instructions" not in cols:  # added after the first release
        con.execute("ALTER TABLE shows ADD COLUMN instructions TEXT DEFAULT ''")
    if "cut_ads" not in cols:
        con.execute("ALTER TABLE shows ADD COLUMN cut_ads INTEGER DEFAULT 1")
    if "keep_days" not in cols:  # days to keep an episode after you finish it; -1 = until deleted
        con.execute("ALTER TABLE shows ADD COLUMN keep_days INTEGER DEFAULT 0")
    ep_cols = {r["name"] for r in con.execute("PRAGMA table_info(episodes)")}
    if "cut_ads" not in ep_cols:  # NULL = follow the show's setting
        con.execute("ALTER TABLE episodes ADD COLUMN cut_ads INTEGER")
    pl_cols = {r["name"] for r in con.execute("PRAGMA table_info(pending_links)")}
    if "cut_ads" not in pl_cols:
        con.execute("ALTER TABLE pending_links ADD COLUMN cut_ads INTEGER DEFAULT 1")
        con.execute("ALTER TABLE pending_links ADD COLUMN instructions TEXT DEFAULT ''")
    if "instructions" not in ep_cols:  # instructions for just this episode (one-offs)
        con.execute("ALTER TABLE episodes ADD COLUMN instructions TEXT DEFAULT ''")
    if not con.execute("SELECT 1 FROM shows WHERE kind='inbox'").fetchone():
        con.execute(
            "INSERT INTO shows (kind, title, feed_slug, description, created_at) "
            "VALUES ('inbox', 'Mono-Listen One-offs', 'one-offs', "
            "'Single episodes and YouTube videos you sent to Mono-Listen, ads removed.', ?)",
            (now(),))
        con.commit()
    return con


def get_setting(con, key: str, default: str = "") -> str:
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(con, key: str, value: str) -> None:
    con.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    con.commit()


def inbox_id(con) -> int:
    return con.execute("SELECT id FROM shows WHERE kind='inbox'").fetchone()["id"]
