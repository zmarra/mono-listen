"""Subscriptions, polling, processing and cleanup. Used by the server's worker."""
import logging
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

from . import network, sources
from .classify import classify
from .common import ADS, CLEAN, RAW, audio_path, keep_awake, slugify
from .cut import cut, duration
from .db import connect, get_setting, inbox_id, month_spend, now, setting
from .fetch import fetch
from .plan import cut_plan
from .transcribe import transcribe
from .youtube import fetch_youtube

log = logging.getLogger("monolisten")

CUT_KINDS = tuple(os.environ.get("MONOLISTEN_CUT_KINDS", "sponsor,promo,self_promo").split(","))
MIN_CONFIDENCE = float(os.environ.get("MONOLISTEN_MIN_CONFIDENCE", "0.8"))
POLL_MINUTES = 30
KEEP_DAYS = 30
BACKFILL = 1   # how many recent episodes to process when you first subscribe


def _insert_eps(con, show_id, eps, status_for):
    added = 0
    for i, e in enumerate(eps):
        cur = con.execute(
            "INSERT OR IGNORE INTO episodes (show_id, guid, kind, source_url, title, description, "
            "published, image, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (show_id, e.guid, e.kind, e.source_url, e.title, e.description, e.published,
             e.image, status_for(i), now()))
        added += cur.rowcount
    return added


def subscribe(url: str) -> dict:
    con = connect()
    if sources.is_youtube(url):
        show = sources.youtube_show(url)
    else:
        if "podcasts.apple.com" in url:
            url, _ = sources.apple_link(url)
        show = sources.podcast_show(url)
    row = con.execute("SELECT id FROM shows WHERE url=?", (show.url,)).fetchone()
    if row:
        con.execute("UPDATE shows SET subscribed=1 WHERE id=?", (row["id"],))
        con.commit()
        return {"show_id": row["id"], "title": show.title, "already": True}
    base = slugify(show.title, 50)
    feed_slug, n = base, 2
    while con.execute("SELECT 1 FROM shows WHERE feed_slug=?", (feed_slug,)).fetchone():
        feed_slug, n = f"{base}-{n}", n + 1
    cur = con.execute(
        "INSERT INTO shows (kind, title, url, feed_slug, description, image, created_at, last_checked) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (show.kind, show.title, show.url, feed_slug, show.description, show.image, now(), now()))
    sid = cur.lastrowid
    # Process the newest BACKFILL episodes; remember the rest so they are never processed.
    _insert_eps(con, sid, show.episodes, lambda i: "new" if i < BACKFILL else "skipped")
    con.commit()
    log.info("Subscribed to %s", show.title)
    return {"show_id": sid, "title": show.title, "feed_slug": feed_slug}


def add_one_off(url: str, cut_ads: bool = True, instructions: str = "") -> dict:
    """Queue a single episode or video into the One-offs feed."""
    con = connect()
    if sources.is_youtube_video(url):
        ep = sources.youtube_video(url)
    elif sources.is_youtube(url):
        ep = sources.youtube_show(url, limit=1).episodes[0]
    else:
        guid = None
        if "podcasts.apple.com" in url:
            url, guid = sources.apple_link(url)
        show = sources.podcast_show(url)
        ep = next((e for e in show.episodes if e.guid == guid), None) if guid else show.episodes[0]
        if ep is None:
            raise ValueError("Couldn't find that episode in the show's feed")
        ep.title = f"{show.title}: {ep.title}"
    iid = inbox_id(con)
    existing = con.execute("SELECT id, status FROM episodes WHERE show_id=? AND guid=?",
                           (iid, ep.guid)).fetchone()
    if existing:
        if existing["status"] in ("failed", "deleted"):
            con.execute("UPDATE episodes SET status='new', error=NULL WHERE id=?", (existing["id"],))
            con.commit()
        return {"episode_id": existing["id"], "title": ep.title, "already": True}
    _insert_eps(con, iid, [ep], lambda i: "new")
    con.execute("UPDATE episodes SET cut_ads=?, instructions=? WHERE show_id=? AND guid=?",
                (None if cut_ads else 0, instructions[:4000], iid, ep.guid))
    con.commit()
    log.info("Queued one-off: %s", ep.title)
    return {"title": ep.title, "queued": True}


def save_for_later(url: str, mode: str, cut_ads: bool = True, instructions: str = "") -> dict:
    """On a hotspot: remember the link and resolve it once back on Wi-Fi."""
    con = connect()
    con.execute("INSERT INTO pending_links (url, mode, created_at, cut_ads, instructions) "
                "VALUES (?,?,?,?,?)", (url, mode, now(), int(cut_ads), instructions))
    con.commit()
    return {"title": url, "saved_for_wifi": True}


def resolve_pending() -> None:
    con = connect()
    for row in con.execute("SELECT * FROM pending_links ORDER BY id").fetchall():
        if not network.allowed():
            return
        try:
            if row["mode"] == "subscribe":
                subscribe(row["url"])
            else:
                add_one_off(row["url"], bool(row["cut_ads"]), row["instructions"] or "")
        except Exception as e:
            log.warning("Saved link %s failed: %s", row["url"], e)
        con.execute("DELETE FROM pending_links WHERE id=?", (row["id"],))
        con.commit()


def over_budget(con) -> bool:
    try:
        return month_spend(con) >= float(setting(con, "monthly_budget"))
    except ValueError:
        return False


def poll(force: bool = False) -> int:
    if not network.allowed():
        return 0
    con = connect()
    if not over_budget(con):  # new month or a higher budget: let waiting episodes through
        con.execute("UPDATE episodes SET status='new' WHERE status='budget'")
        con.commit()
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=POLL_MINUTES)).isoformat()
    shows = con.execute("SELECT * FROM shows WHERE kind!='inbox' AND subscribed=1").fetchall()
    total = 0
    for s in shows:
        if not force and s["last_checked"] and s["last_checked"] > cutoff:
            continue
        try:
            show = (sources.youtube_show(s["url"]) if s["kind"] in ("youtube", "rumble")
                    else sources.podcast_show(s["url"]))
            auto = s["auto_download"] if s["auto_download"] is not None else 1
            n = _insert_eps(con, s["id"], show.episodes, lambda i: "new" if auto else "skipped")
            total += n
            if n:
                log.info("%s: %d new episode(s)", s["title"], n)
        except Exception as e:  # one broken feed shouldn't stop the rest
            log.warning("Polling %s failed: %s", s["title"], e)
        con.execute("UPDATE shows SET last_checked=? WHERE id=?", (now(), s["id"]))
        con.commit()
    return total


def wants_cut(con, ep) -> bool:
    if ep["cut_ads"] is not None:
        return bool(ep["cut_ads"])
    row = con.execute("SELECT cut_ads FROM shows WHERE id=?", (ep["show_id"],)).fetchone()
    return bool(row["cut_ads"]) if row and row["cut_ads"] is not None else True


def as_is(slug: str) -> str:
    """Copy the downloaded audio to the clean folder unchanged (MP3, converting if needed)."""
    src = audio_path(slug)
    out = CLEAN / f"{slug}.mp3"
    if src.suffix.lower() == ".mp3":
        shutil.copyfile(src, out)
    else:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn",
                        "-c:a", "libmp3lame", "-b:a", "128k", str(out)], check=True)
    return str(out)


def instructions_for(con, show_id: int, ep=None) -> str:
    """The listener's global instructions, plus this show's and this episode's own."""
    glob = get_setting(con, "instructions").strip()
    row = con.execute("SELECT title, instructions FROM shows WHERE id=?", (show_id,)).fetchone()
    parts = []
    if glob:
        parts.append(f"For every show:\n{glob}")
    if row and (row["instructions"] or "").strip():
        parts.append(f"For {row['title']} only:\n{row['instructions'].strip()}")
    if ep is not None and (ep["instructions"] or "").strip():
        parts.append(f"For this episode only:\n{ep['instructions'].strip()}")
    return "\n\n".join(parts)


class Cancelled(Exception):
    pass


def cancel(con, ep) -> None:
    """Stop an episode on its way to the phone; it goes back to where it was."""
    if ep["status"] in ("new", "budget", "failed"):
        con.execute("UPDATE episodes SET status='skipped', error=NULL WHERE id=?", (ep["id"],))
    elif ep["status"] == "processing":
        con.execute("UPDATE episodes SET status='cancelling' WHERE id=?", (ep["id"],))
    elif ep["status"] == "done":  # phone download: stop offering it to the phone
        con.execute("UPDATE episodes SET available_at='1970-01-01T00:00:00+00:00', played_at=NULL "
                    "WHERE id=?", (ep["id"],))
    con.commit()


def process_next() -> bool:
    """Process the oldest queued episode. Returns False if the queue is empty."""
    con = connect()
    ep = con.execute("SELECT * FROM episodes WHERE status='new' ORDER BY id LIMIT 1").fetchone()
    if not ep or not network.allowed():
        return False
    con.execute("UPDATE episodes SET status='processing', error=NULL WHERE id=?", (ep["id"],))
    con.commit()
    log.info("Processing: %s", ep["title"])
    awake = keep_awake().__enter__()  # don't idle-sleep mid-episode

    def stop_if_cancelled():
        row = con.execute("SELECT status FROM episodes WHERE id=?", (ep["id"],)).fetchone()
        if row and row["status"] == "cancelling":
            raise Cancelled()

    import monolisten.fetch as fetch_mod
    fetch_mod.ABORT_CHECK = stop_if_cancelled
    try:
        if ep["kind"] in ("youtube", "rumble"):
            slug = fetch_youtube(ep["source_url"])
        else:
            slug = fetch(ep["source_url"], guid=ep["guid"])
        stop_if_cancelled()
        con.execute("UPDATE episodes SET slug=? WHERE id=?", (slug, ep["id"]))
        if not ep["title"]:  # some video listings have no titles until downloaded
            from .common import meta_path, read_json
            m = read_json(meta_path(slug))
            con.execute("UPDATE episodes SET title=?, description=? WHERE id=?",
                        (m.get("episode_title", ""), m.get("episode_description", ""), ep["id"]))
        con.commit()
        cutting = wants_cut(con, ep)
        if cutting and over_budget(con):
            if setting(con, "budget_action") == "wait":
                log.info("Budget used up; %s waits until next month or a higher budget", ep["title"])
                con.execute("UPDATE episodes SET status='budget' WHERE id=?", (ep["id"],))
                con.commit()
                return True
            cutting = False  # "uncut": download with ads rather than wait
        if cutting:
            transcribe(slug)
            stop_if_cancelled()
            cost = classify(slug, instructions=instructions_for(con, ep["show_id"], ep))
            if cost:
                con.execute("INSERT INTO usage (at, episode_id, cost) VALUES (?,?,?)", (now(), ep["id"], cost))
            out = cut(slug, MIN_CONFIDENCE, CUT_KINDS)
            cuts, _ = cut_plan(slug, MIN_CONFIDENCE, CUT_KINDS)
            removed = sum(c["end"] - c["start"] for c in cuts)
        stop_if_cancelled()
        if not cutting:  # "Don't cut ads" (or budget used up): original audio, no Whisper or Claude
            out, removed = as_is(slug), 0.0
        raw = audio_path(slug)
        if raw.exists():
            raw.unlink()  # the clean copy is all we need; transcript and ads json are kept
        con.execute(
            "UPDATE episodes SET status='done', clean_file=?, duration=?, size=?, "
            "removed_seconds=?, processed_at=?, available_at=? WHERE id=?",
            (os.path.basename(out), duration(out), os.path.getsize(out), removed, now(), now(), ep["id"]))
        log.info("Done: %s (%.1f min of ads removed)", ep["title"], removed / 60)
    except Cancelled:
        log.info("Cancelled: %s", ep["title"])
        con.execute("UPDATE episodes SET status='skipped', error=NULL WHERE id=?", (ep["id"],))
        for p in RAW.glob("*.part"):
            p.unlink(missing_ok=True)
    except network.MeteredNetwork as e:
        log.info("Paused %s: %s", ep["title"], e)
        con.execute("UPDATE episodes SET status='new' WHERE id=?", (ep["id"],))
    except Exception as e:
        log.exception("Failed: %s", ep["title"])
        con.execute("UPDATE episodes SET status='failed', error=? WHERE id=?",
                    (str(e)[:500], ep["id"]))
    finally:
        fetch_mod.ABORT_CHECK = None
        awake.__exit__(None, None, None)
    con.commit()
    return True


def delete_episode(con, ep) -> None:
    """Removed by you: hide it and delete its audio."""
    if ep["clean_file"]:
        (CLEAN / ep["clean_file"]).unlink(missing_ok=True)
    con.execute("UPDATE episodes SET status='deleted' WHERE id=?", (ep["id"],))


def on_mac(ep) -> bool:
    return bool(ep["clean_file"]) and (CLEAN / ep["clean_file"]).exists()


def _days_ago(n: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=n)).isoformat()


def phone_wanted(ep, show) -> bool:
    """Should this episode be on the phone right now?

    Per show: unplayed_days (how long an unplayed episode stays; -1 = forever) and
    keep_days (how long after you finish it; 0 = right away, -1 = forever).
    An episode marked Keep always stays.
    """
    if ep["status"] != "done" or not on_mac(ep):
        return False
    if ep["keep"]:
        return True
    if ep["played_at"]:
        kd = show["keep_days"] if show["keep_days"] is not None else 0
        return kd < 0 or ep["played_at"] > _days_ago(kd)
    ud = show["unplayed_days"] if show["unplayed_days"] is not None else 30
    since = ep["available_at"] or ep["processed_at"] or ""
    return ud < 0 or since > _days_ago(ud)


def make_available(con, ep) -> str:
    """Re-download a finished or expired episode: straight away if the Mac still has the
    audio, otherwise fetch and cut it again (cached transcript and ad ranges make that free
    unless the instructions changed). Returns "ready" or "recut"."""
    con.execute("UPDATE episodes SET played_at=NULL, available_at=? WHERE id=?", (now(), ep["id"]))
    if on_mac(ep):
        con.commit()
        return "ready"
    con.execute("UPDATE episodes SET status='new', error=NULL WHERE id=?", (ep["id"],))
    con.commit()
    return "recut"


def cleanup() -> int:
    """Free space on the Mac. An episode's audio is deleted once the phone no longer
    wants it and it has been unwanted for mac_keep_days (Settings). Transcripts and ad
    ranges are tiny and kept, so a re-download later costs no Claude credit.
    """
    con = connect()
    try:
        mac_days = int(setting(con, "mac_keep_days"))
    except ValueError:
        mac_days = 14
    shows = {s["id"]: s for s in con.execute("SELECT * FROM shows")}
    n = 0
    for ep in con.execute("SELECT * FROM episodes WHERE status='done' AND clean_file IS NOT NULL"):
        if not on_mac(ep) or ep["keep"] or phone_wanted(ep, shows[ep["show_id"]]):
            continue
        last_needed = max(ep["played_at"] or "", ep["available_at"] or "", ep["processed_at"] or "")
        if last_needed < _days_ago(mac_days):
            (CLEAN / ep["clean_file"]).unlink(missing_ok=True)
            log.info("Freed Mac space: %s", ep["title"])
            n += 1
    for p in RAW.glob("*.part"):  # interrupted downloads
        p.unlink(missing_ok=True)
    return n
