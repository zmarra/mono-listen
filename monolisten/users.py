"""Per-user accounts.

Each person has a login key: their name plus eight random characters (e.g. Sam-k7q4m2xp),
easy to type but practically impossible to guess. `addkey <id> --words` makes a key of
three random words instead (e.g. Sam-acorn-tulip-ember, from the EFF short wordlist:
about 2 billion combinations), easier to remember. Wrong keys are rate limited. The key is the whole login, so the
server stores only its SHA-256 hash. Failed logins are rate limited per client address.

The owner's key is the original MONOLISTEN_TOKEN, so existing devices keep working.

Command line (on the server):
    python -m monolisten.users add "Sam" [--budget 2] [--shows 1] [--daily 5] [--full "Sam Smith"]
    python -m monolisten.users list
    python -m monolisten.users revoke <id>
    python -m monolisten.users newkey <id>      # replace someone's key
    python -m monolisten.users addkey <id> [--words] [--replace-extra]
                                                # an extra key; the old ones keep working
    python -m monolisten.users rename <id> <name>
"""
import hashlib
import secrets
import sys
import threading
import time
from pathlib import Path
from collections import defaultdict, deque

from .db import connect, get_setting, month_spend, now, processed_today

ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i
FRIEND_BUDGET = 2.0
FRIEND_SHOWS = 1   # shows with auto-download on
FRIEND_DAILY = 5   # episodes processed per day

# Failed logins: at most PER_CLIENT per client address and GLOBAL in all, per WINDOW seconds.
# Past either limit, unknown keys get 429 without being checked.
WINDOW, PER_CLIENT, GLOBAL = 60.0, 5, 60
_fails: dict[str, deque] = defaultdict(deque)
_all_fails: deque = deque()
_lock = threading.Lock()


WORDS = [w.strip() for w in (Path(__file__).with_name("words.txt")).read_text().splitlines()
         if w.strip() and not w.startswith("#")]


def _normalize(key: str) -> str:
    """Not case-sensitive; spaces count as hyphens (Sam acorn tulip ember works too)."""
    return "-".join(key.strip().lower().split())


def _hash(key: str) -> str:
    return hashlib.sha256(_normalize(key).encode()).hexdigest()


def new_key(name: str, words: bool = False) -> str:
    clean = "".join(c for c in name if c.isalnum())[:20] or "User"
    if words:
        return "-".join([clean] + [secrets.choice(WORDS) for _ in range(3)])
    return f"{clean}-{''.join(secrets.choice(ALPHABET) for _ in range(8))}"


def _prune(q: deque, t: float) -> None:
    while q and q[0] < t - WINDOW:
        q.popleft()


def limited(client: str) -> bool:
    t = time.monotonic()
    with _lock:
        _prune(_all_fails, t)
        _prune(_fails[client], t)
        return len(_fails[client]) >= PER_CLIENT or len(_all_fails) >= GLOBAL


def record_failure(client: str) -> None:
    t = time.monotonic()
    with _lock:
        _fails[client].append(t)
        _all_fails.append(t)
        if len(_fails) > 10000:  # don't grow forever under a spray of addresses
            for k in [k for k, q in _fails.items() if not q]:
                del _fails[k]


def lookup(con, key: str):
    """The active user with this key (main or extra), or None."""
    h = _hash(key)
    return con.execute("SELECT * FROM users WHERE revoked_at IS NULL AND (key_hash=? OR id IN "
                       "(SELECT user_id FROM user_keys WHERE key_hash=?))", (h, h)).fetchone()


def create(con, name: str, budget: float = FRIEND_BUDGET, max_shows: int | None = FRIEND_SHOWS,
           max_daily: int | None = FRIEND_DAILY, is_admin: bool = False,
           key: str | None = None, full_name: str = "") -> tuple[int, str]:
    """Add a user. Returns (id, login key); the key is shown once and not stored."""
    key = key or new_key(name)
    uid = con.execute(
        "INSERT INTO users (name, key_hash, is_admin, monthly_budget, max_shows, max_daily, "
        "created_at, full_name) VALUES (?,?,?,?,?,?,?,?)",
        (name.strip(), _hash(key), int(is_admin), budget, max_shows, max_daily, now(),
         full_name.strip())).lastrowid
    con.commit()
    from .db import inbox_id
    inbox_id(con, uid)
    return uid, key


def revoke(con, user_id: int) -> None:
    con.execute("UPDATE users SET revoked_at=? WHERE id=? AND is_admin=0", (now(), user_id))
    con.commit()


def new_key_for(con, user_id: int) -> str:
    """Replace a user's key (lost or leaked). Returns the new one."""
    row = con.execute("SELECT name FROM users WHERE id=?", (user_id,)).fetchone()
    key = new_key(row["name"])
    con.execute("UPDATE users SET key_hash=?, revoked_at=NULL WHERE id=?", (_hash(key), user_id))
    con.execute("DELETE FROM user_keys WHERE user_id=?", (user_id,))
    con.commit()
    return key


def add_key(con, user_id: int, words: bool = False) -> str:
    """Give a user an extra key; their old keys still work."""
    row = con.execute("SELECT name FROM users WHERE id=?", (user_id,)).fetchone()
    key = new_key(row["name"], words)
    con.execute("INSERT INTO user_keys (key_hash, user_id, created_at) VALUES (?,?,?)",
                (_hash(key), user_id, now()))
    con.commit()
    return key


def ensure_owner(token: str) -> None:
    """First run with accounts: make the owner from the existing token and give them
    everything that was there before (subscriptions, listening state, one-offs, spend)."""
    con = connect()
    if con.execute("SELECT 1 FROM users WHERE is_admin=1").fetchone():
        return
    try:
        budget = float(get_setting(con, "monthly_budget", "2.00"))
    except ValueError:
        budget = 2.0
    uid, _ = create(con, "Owner", budget=budget, max_shows=None, max_daily=None, is_admin=True,
                    key=token)
    # create() made a fresh inbox; the old shared one becomes the owner's instead.
    old = con.execute("SELECT id FROM shows WHERE kind='inbox' AND owner_user_id IS NULL").fetchone()
    if old:
        con.execute("DELETE FROM user_shows WHERE show_id IN "
                    "(SELECT id FROM shows WHERE kind='inbox' AND owner_user_id=?)", (uid,))
        con.execute("DELETE FROM shows WHERE kind='inbox' AND owner_user_id=?", (uid,))
        con.execute("UPDATE shows SET owner_user_id=? WHERE id=?", (uid, old["id"]))
    con.execute(
        "INSERT OR IGNORE INTO user_shows (user_id, show_id, auto_download, oldest_first, "
        "unplayed_days, keep_days, created_at) SELECT ?, id, COALESCE(auto_download, 1), "
        "COALESCE(oldest_first, 0), COALESCE(unplayed_days, 30), COALESCE(keep_days, 0), "
        "created_at FROM shows WHERE subscribed=1 OR kind='inbox'", (uid,))
    con.execute(
        "INSERT OR IGNORE INTO user_episodes (user_id, episode_id, played_at, keep, available_at) "
        "SELECT ?, id, played_at, keep, available_at FROM episodes "
        "WHERE played_at IS NOT NULL OR keep=1 OR available_at IS NOT NULL", (uid,))
    con.execute("UPDATE episodes SET requested_by=? WHERE requested_by IS NULL", (uid,))
    for table in ("usage", "reports", "pending_links"):
        con.execute(f"UPDATE {table} SET user_id=? WHERE user_id IS NULL", (uid,))
    con.commit()


def summary(con) -> list[dict]:
    """Each user's limits and usage, for the owner's Usage page and the CLI."""
    from datetime import datetime, timezone
    month = datetime.now(timezone.utc).strftime("%Y-%m-01")
    out = []
    for u in con.execute("SELECT * FROM users ORDER BY is_admin DESC, name"):
        uid = u["id"]
        q = lambda sql, *a: con.execute(sql, (uid, *a)).fetchone()[0]  # noqa: E731
        out.append({
            "id": uid, "name": u["name"], "full_name": u["full_name"] or "", "is_admin": bool(u["is_admin"]),
            "created_at": u["created_at"], "last_seen": u["last_seen"],
            "revoked": u["revoked_at"] is not None,
            "monthly_budget": u["monthly_budget"], "max_shows": u["max_shows"],
            "max_daily": u["max_daily"],
            "shows": q("SELECT COUNT(*) FROM user_shows us JOIN shows s ON s.id=us.show_id "
                       "WHERE us.user_id=? AND s.kind!='inbox'"),
            "auto_shows": q("SELECT COUNT(*) FROM user_shows us JOIN shows s ON s.id=us.show_id "
                            "WHERE us.user_id=? AND s.kind!='inbox' AND us.auto_download=1"),
            "today": processed_today(con, uid),
            "episodes_month": q("SELECT COUNT(*) FROM episodes WHERE requested_by=? "
                                "AND processed_at >= ?", month),
            "waiting": q("SELECT COUNT(*) FROM episodes WHERE requested_by=? AND status='budget'"),
            "spent_this_month": round(month_spend(con, uid), 4),  # usage: counts against the budget
            "spent_total": round(q("SELECT COALESCE(SUM(cost), 0) FROM usage WHERE user_id=?"), 4),
            # What their own requests really cost (episodes shared with them are not included)
            "cost_this_month": round(q("SELECT COALESCE(SUM(cost), 0) FROM usage WHERE user_id=? "
                                       "AND shared=0 AND at >= ?", month), 4),
            "cost_total": round(q("SELECT COALESCE(SUM(cost), 0) FROM usage WHERE user_id=? AND shared=0"), 4),
            "shared_month": q("SELECT COUNT(*) FROM usage WHERE user_id=? AND shared=1 AND at >= ?", month),
        })
    return out


def _cli(argv: list[str]) -> None:
    con = connect()
    if argv[:1] == ["add"] and len(argv) >= 2:
        opts = dict(zip(argv[2::2], argv[3::2]))
        uid, key = create(con, argv[1], float(opts.get("--budget", FRIEND_BUDGET)),
                          int(opts.get("--shows", FRIEND_SHOWS)),
                          int(opts.get("--daily", FRIEND_DAILY)), full_name=opts.get("--full", ""))
        print(f"Added {argv[1]} (id {uid}). Login key: {key}")
    elif argv[:1] == ["list"]:
        for u in summary(con):
            state = "revoked" if u["revoked"] else ("owner" if u["is_admin"] else "")
            print(f"{u['id']:>3}  {u['name']:<16} auto {u['auto_shows']}/{u['max_shows'] or '-'}  "
                  f"today {u['today']}/{u['max_daily'] or '-'}  "
                  f"${u['spent_this_month']:.3f} of ${u['monthly_budget']:.2f}  {state}")
    elif argv[:1] == ["revoke"] and len(argv) == 2:
        revoke(con, int(argv[1]))
        print("Revoked.")
    elif argv[:1] == ["newkey"] and len(argv) == 2:
        print(f"New login key: {new_key_for(con, int(argv[1]))}")
    elif argv[:1] == ["addkey"] and len(argv) >= 2:
        if "--replace-extra" in argv:  # drop earlier extra keys; the main key stays
            con.execute("DELETE FROM user_keys WHERE user_id=?", (int(argv[1]),))
        print(f"Extra login key: {add_key(con, int(argv[1]), '--words' in argv)}")
    elif argv[:1] == ["fullname"] and len(argv) >= 3:
        con.execute("UPDATE users SET full_name=? WHERE id=?", (" ".join(argv[2:]).strip(), int(argv[1])))
        con.commit()
        print("Full name set.")
    elif argv[:1] == ["rename"] and len(argv) == 3:
        con.execute("UPDATE users SET name=? WHERE id=?", (argv[2].strip(), int(argv[1])))
        con.commit()
        print("Renamed.")
    else:
        print(__doc__)


if __name__ == "__main__":
    _cli(sys.argv[1:])
