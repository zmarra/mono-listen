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
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    episode_id INTEGER,
    position REAL,                   -- seconds into the episode, if reported from the player
    text TEXT NOT NULL,
    resolved INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    episode_id INTEGER,
    cost REAL NOT NULL               -- dollars, approximate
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
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    key_hash TEXT UNIQUE NOT NULL,   -- sha256 of the lower-cased login key; the key itself isn't stored
    is_admin INTEGER DEFAULT 0,
    monthly_budget REAL DEFAULT 2.0, -- dollars of Claude ad detection per calendar month
    max_shows INTEGER DEFAULT 2,     -- shows with auto-download on (NULL = no limit)
    max_daily INTEGER DEFAULT 5,     -- episodes processed for them per day (NULL = no limit)
    created_at TEXT,
    last_seen TEXT,
    revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS user_keys (   -- extra login keys (e.g. the owner's old token plus a new one)
    key_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS user_shows (   -- who follows which show, with their own settings
    user_id INTEGER NOT NULL REFERENCES users(id),
    show_id INTEGER NOT NULL REFERENCES shows(id),
    auto_download INTEGER DEFAULT 1,
    oldest_first INTEGER DEFAULT 0,
    unplayed_days INTEGER DEFAULT 30,
    keep_days INTEGER DEFAULT 0,
    created_at TEXT,
    PRIMARY KEY (user_id, show_id)
);
CREATE TABLE IF NOT EXISTS user_episodes (   -- each listener's own state for an episode
    user_id INTEGER NOT NULL REFERENCES users(id),
    episode_id INTEGER NOT NULL REFERENCES episodes(id),
    played_at TEXT,
    keep INTEGER DEFAULT 0,
    available_at TEXT,               -- when they asked for it on their phone
    hidden INTEGER DEFAULT 0,        -- deleted by them
    PRIMARY KEY (user_id, episode_id)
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
    if "oldest_first" not in cols:  # list episodes oldest first (serialized shows)
        con.execute("ALTER TABLE shows ADD COLUMN oldest_first INTEGER DEFAULT 0")
    if "auto_download" not in cols:  # 0 = new episodes only appear on the show page
        con.execute("ALTER TABLE shows ADD COLUMN auto_download INTEGER DEFAULT 1")
    if "unplayed_days" not in cols:  # days an unplayed episode stays on the phone; -1 = forever
        con.execute("ALTER TABLE shows ADD COLUMN unplayed_days INTEGER DEFAULT 30")
    if "keep_days" not in cols:  # days to keep an episode after you finish it; -1 = until deleted
        con.execute("ALTER TABLE shows ADD COLUMN keep_days INTEGER DEFAULT 0")
    ep_cols = {r["name"] for r in con.execute("PRAGMA table_info(episodes)")}
    if "cut_ads" not in ep_cols:  # NULL = follow the show's setting
        con.execute("ALTER TABLE episodes ADD COLUMN cut_ads INTEGER")
    pl_cols = {r["name"] for r in con.execute("PRAGMA table_info(pending_links)")}
    if "cut_ads" not in pl_cols:
        con.execute("ALTER TABLE pending_links ADD COLUMN cut_ads INTEGER DEFAULT 1")
        con.execute("ALTER TABLE pending_links ADD COLUMN instructions TEXT DEFAULT ''")
    if "available_at" not in ep_cols:  # when it was last made available to the phone
        con.execute("ALTER TABLE episodes ADD COLUMN available_at TEXT")
    if "instructions" not in ep_cols:  # instructions for just this episode (one-offs)
        con.execute("ALTER TABLE episodes ADD COLUMN instructions TEXT DEFAULT ''")
    # Per-user accounts (0.3): one-off inbox per user, who asked for each episode, whose spend.
    if "owner_user_id" not in cols:
        con.execute("ALTER TABLE shows ADD COLUMN owner_user_id INTEGER")
    if "requested_by" not in ep_cols:
        con.execute("ALTER TABLE episodes ADD COLUMN requested_by INTEGER")
    if "max_daily" not in {r["name"] for r in con.execute("PRAGMA table_info(users)")}:
        con.execute("ALTER TABLE users ADD COLUMN max_daily INTEGER DEFAULT 5")
        con.execute("UPDATE users SET max_daily=NULL WHERE is_admin=1")  # the owner: no limit
    for table in ("usage", "reports", "pending_links"):
        if "user_id" not in {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER")
    if "full_name" not in {r["name"] for r in con.execute("PRAGMA table_info(users)")}:
        con.execute("ALTER TABLE users ADD COLUMN full_name TEXT DEFAULT ''")  # e.g. Claudia Porebski
    if "shared" not in {r["name"] for r in con.execute("PRAGMA table_info(usage)")}:
        # 1 = an already-cut episode someone else got: counts on their budget, cost nothing extra
        con.execute("ALTER TABLE usage ADD COLUMN shared INTEGER DEFAULT 0")
    # Feedback (0.3): reports are problem reports or general feedback, copied to a Google Sheet.
    rep_cols = {r["name"] for r in con.execute("PRAGMA table_info(reports)")}
    if "kind" not in rep_cols:
        con.execute("ALTER TABLE reports ADD COLUMN kind TEXT DEFAULT 'problem'")  # problem | feedback
    if "app_version" not in rep_cols:
        con.execute("ALTER TABLE reports ADD COLUMN app_version TEXT DEFAULT ''")
    if "sheet_at" not in rep_cols:  # when it reached the feedback Sheet (NULL = not yet)
        con.execute("ALTER TABLE reports ADD COLUMN sheet_at TEXT")
    con.commit()
    return con


def get_setting(con, key: str, default: str = "") -> str:
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(con, key: str, value: str) -> None:
    con.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    con.commit()


# Defaults for the settings screen
DEFAULTS = {
    "monthly_budget": "2.00",        # dollars of Claude usage per calendar month
    "budget_action": "wait",         # wait | uncut : what to do once the budget is used up
    "mac_keep_days": "14",           # days the Mac keeps an episode's audio once the phone no longer needs it
}


def setting(con, key: str) -> str:
    return get_setting(con, key, DEFAULTS.get(key, ""))


def month_spend(con, user_id: int | None = None) -> float:
    """Claude usage this calendar month: one user's (shared episodes count in full for each
    person who gets them), or what it really cost when user_id is None."""
    start = datetime.now(timezone.utc).strftime("%Y-%m-01")
    if user_id is None:
        return con.execute("SELECT COALESCE(SUM(cost), 0) FROM usage WHERE at >= ? AND shared=0",
                           (start,)).fetchone()[0]
    return con.execute("SELECT COALESCE(SUM(cost), 0) FROM usage WHERE at >= ? AND user_id=?",
                       (start, user_id)).fetchone()[0]


def real_spend(con) -> float:
    """What Claude has really cost, all time (shared episodes counted once)."""
    return con.execute("SELECT COALESCE(SUM(cost), 0) FROM usage WHERE shared=0").fetchone()[0]


def charge_shared(con, user_id: int, episode_id: int) -> float:
    """The first time someone gets an episode another person had cut, put its full cut cost
    on their budget too. Returns the amount charged (0 if already charged or theirs)."""
    ep = con.execute("SELECT requested_by FROM episodes WHERE id=?", (episode_id,)).fetchone()
    if not ep or ep["requested_by"] == user_id:
        return 0.0
    if con.execute("SELECT 1 FROM usage WHERE episode_id=? AND user_id=?",
                   (episode_id, user_id)).fetchone():
        return 0.0
    cost = con.execute("SELECT COALESCE(SUM(cost), 0) FROM usage WHERE episode_id=? AND shared=0",
                       (episode_id,)).fetchone()[0]
    if cost <= 0:
        return 0.0
    con.execute("INSERT INTO usage (at, episode_id, cost, user_id, shared) VALUES (?,?,?,?,1)",
                (now(), episode_id, cost, user_id))
    con.commit()
    return cost


def local_day_start() -> str:
    """Midnight today in the server's time zone, as a UTC timestamp like now()."""
    local = datetime.now().astimezone()
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(timezone.utc).isoformat(timespec="seconds")


def processed_today(con, user_id: int) -> int:
    """Episodes processed for this user since local midnight."""
    return con.execute("SELECT COUNT(*) FROM episodes WHERE requested_by=? AND processed_at >= ?",
                       (user_id, local_day_start())).fetchone()[0]


def inbox_id(con, user_id: int) -> int:
    """The user's own One-offs show, created on first use."""
    row = con.execute("SELECT id FROM shows WHERE kind='inbox' AND owner_user_id=?",
                      (user_id,)).fetchone()
    if row:
        return row["id"]
    sid = con.execute(
        "INSERT INTO shows (kind, title, feed_slug, description, created_at, owner_user_id) "
        "VALUES ('inbox', 'One-offs', ?, 'Single episodes and videos, ads removed.', ?, ?)",
        (f"one-offs-{user_id}", now(), user_id)).lastrowid
    con.execute("INSERT OR IGNORE INTO user_shows (user_id, show_id, keep_days, created_at) "
                "VALUES (?,?,0,?)", (user_id, sid, now()))
    con.commit()
    return sid
