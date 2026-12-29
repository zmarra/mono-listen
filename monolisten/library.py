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
from .db import connect, get_setting, inbox_id, month_spend, now, processed_today, setting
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


def _user_episode(con, user_id: int, ep_id: int, **fields) -> None:
    con.execute("INSERT OR IGNORE INTO user_episodes (user_id, episode_id) VALUES (?,?)",
                (user_id, ep_id))
    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        con.execute(f"UPDATE user_episodes SET {sets} WHERE user_id=? AND episode_id=?",
                    (*fields.values(), user_id, ep_id))


def auto_shows(con, user_id: int) -> int:
    return con.execute("SELECT COUNT(*) FROM user_shows us JOIN shows s ON s.id=us.show_id "
                       "WHERE us.user_id=? AND s.kind!='inbox' AND us.auto_download=1",
                       (user_id,)).fetchone()[0]


def can_auto(con, user_id: int) -> bool:
    """Room for one more auto-download show under this user's limit?"""
    u = con.execute("SELECT max_shows FROM users WHERE id=?", (user_id,)).fetchone()
    return u is None or u["max_shows"] is None or auto_shows(con, user_id) < u["max_shows"]


def _follow(con, user_id: int, show_id: int) -> None:
    """Follow a show. New episodes download automatically if the user is under their
    auto-download limit; otherwise they appear on the show page to pick by hand."""
    auto = int(can_auto(con, user_id))
    con.execute("INSERT OR IGNORE INTO user_shows (user_id, show_id, auto_download, created_at) "
                "VALUES (?,?,?,?)", (user_id, show_id, auto, now()))
    con.execute("UPDATE shows SET subscribed=1 WHERE id=?", (show_id,))


def subscribe(url: str, user_id: int) -> dict:
    con = connect()
    if sources.is_youtube(url):
        show = sources.youtube_show(url)
    else:
        if "podcasts.apple.com" in url:
            url, _ = sources.apple_link(url)
        show = sources.podcast_show(url)
    row = con.execute("SELECT id FROM shows WHERE url=?", (show.url,)).fetchone()
    if row:
        if con.execute("SELECT 1 FROM user_shows WHERE user_id=? AND show_id=?",
                       (user_id, row["id"])).fetchone():
            return {"show_id": row["id"], "title": show.title, "already": True}
        _follow(con, user_id, row["id"])
        # Someone else already follows it: bring its newest episode to this user too.
        _insert_eps(con, row["id"], show.episodes, lambda i: "skipped")
        newest = con.execute("SELECT * FROM episodes WHERE show_id=? AND guid=?",
                             (row["id"], show.episodes[0].guid)).fetchone() if show.episodes else None
        if newest:
            make_available(con, newest, user_id)
        con.commit()
        return {"show_id": row["id"], "title": show.title}
    base = slugify(show.title, 50)
    feed_slug, n = base, 2
    while con.execute("SELECT 1 FROM shows WHERE feed_slug=?", (feed_slug,)).fetchone():
        feed_slug, n = f"{base}-{n}", n + 1
    cur = con.execute(
        "INSERT INTO shows (kind, title, url, feed_slug, description, image, created_at, last_checked) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (show.kind, show.title, show.url, feed_slug, show.description, show.image, now(), now()))
    sid = cur.lastrowid
    _follow(con, user_id, sid)
    # Process the newest BACKFILL episodes; remember the rest so they are never processed.
    _insert_eps(con, sid, show.episodes, lambda i: "new" if i < BACKFILL else "skipped")
    for e in con.execute("SELECT id FROM episodes WHERE show_id=? AND status='new'", (sid,)).fetchall():
        con.execute("UPDATE episodes SET requested_by=? WHERE id=?", (user_id, e["id"]))
        _user_episode(con, user_id, e["id"], available_at=now())
    con.commit()
    log.info("Subscribed to %s", show.title)
    return {"show_id": sid, "title": show.title, "feed_slug": feed_slug}


def add_one_off(url: str, user_id: int, cut_ads: bool = True, instructions: str = "") -> dict:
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
    iid = inbox_id(con, user_id)
    existing = con.execute("SELECT * FROM episodes WHERE show_id=? AND guid=?",
                           (iid, ep.guid)).fetchone()
    if existing:
        if existing["status"] in ("failed", "deleted"):
            con.execute("UPDATE episodes SET status='new', error=NULL WHERE id=?", (existing["id"],))
        _user_episode(con, user_id, existing["id"], hidden=0)
        con.commit()
        return {"episode_id": existing["id"], "title": ep.title, "already": True}
    _insert_eps(con, iid, [ep], lambda i: "new")
    con.execute("UPDATE episodes SET cut_ads=?, instructions=?, requested_by=? "
                "WHERE show_id=? AND guid=?",
                (None if cut_ads else 0, instructions[:4000], user_id, iid, ep.guid))
    new_id = con.execute("SELECT id FROM episodes WHERE show_id=? AND guid=?",
                         (iid, ep.guid)).fetchone()["id"]
    _user_episode(con, user_id, new_id, available_at=now())
    con.commit()
    log.info("Queued one-off: %s", ep.title)
    return {"title": ep.title, "queued": True}


def save_for_later(url: str, mode: str, user_id: int, cut_ads: bool = True,
                   instructions: str = "") -> dict:
    """On a hotspot: remember the link and resolve it once back on Wi-Fi."""
    con = connect()
    con.execute("INSERT INTO pending_links (url, mode, created_at, cut_ads, instructions, user_id) "
                "VALUES (?,?,?,?,?,?)", (url, mode, now(), int(cut_ads), instructions, user_id))
    con.commit()
    return {"title": url, "saved_for_wifi": True}


def resolve_pending() -> None:
    con = connect()
    for row in con.execute("SELECT * FROM pending_links ORDER BY id").fetchall():
        if not network.allowed():
            return
        try:
            if row["mode"] == "subscribe":
                subscribe(row["url"], row["user_id"])
            else:
                add_one_off(row["url"], row["user_id"], bool(row["cut_ads"]),
                            row["instructions"] or "")
        except Exception as e:
            log.warning("Saved link %s failed: %s", row["url"], e)
        con.execute("DELETE FROM pending_links WHERE id=?", (row["id"],))
        con.commit()


def _user(con, user_id):
    return (con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if user_id else None) or con.execute(
        "SELECT * FROM users WHERE is_admin=1 ORDER BY id LIMIT 1").fetchone()


def over_daily(con, user_id) -> bool:
    """Has this user had their episodes-per-day allowance processed already today?"""
    u = _user(con, user_id)
    if u is None or u["max_daily"] is None:
        return False
    return processed_today(con, u["id"]) >= u["max_daily"]


def over_budget(con, user_id) -> bool:
    """Has this user used up their monthly Claude budget? (Episodes nobody asked for
    count against the owner.)"""
    u = (con.execute("SELECT id, monthly_budget FROM users WHERE id=?", (user_id,)).fetchone()
         if user_id else None) or con.execute(
        "SELECT id, monthly_budget FROM users WHERE is_admin=1 ORDER BY id LIMIT 1").fetchone()
    if u is None:
        return False
    return month_spend(con, u["id"]) >= float(u["monthly_budget"] or 0)


def poll(force: bool = False) -> int:
    if not network.allowed():
        return 0
    con = connect()
    # New day or month, or a higher limit: let waiting episodes through.
    for e in con.execute("SELECT id, requested_by FROM episodes WHERE status='budget'").fetchall():
        if not over_budget(con, e["requested_by"]) and not over_daily(con, e["requested_by"]):
            con.execute("UPDATE episodes SET status='new' WHERE id=?", (e["id"],))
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
            # Processed if anyone following it has auto-download on; their budget pays.
            auto = con.execute("SELECT user_id FROM user_shows WHERE show_id=? AND auto_download=1 "
                               "ORDER BY created_at LIMIT 1", (s["id"],)).fetchone()
            before = con.execute("SELECT COALESCE(MAX(id), 0) FROM episodes").fetchone()[0]
            n = _insert_eps(con, s["id"], show.episodes, lambda i: "new" if auto else "skipped")
            if n and auto:
                con.execute("UPDATE episodes SET requested_by=? WHERE show_id=? AND id>? "
                            "AND status='new'", (auto["user_id"], s["id"], before))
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


def _stopped_status(ep) -> str:
    """Where a cancelled episode goes: a cancelled re-cut is still the finished episode it was."""
    return "done" if on_mac(ep) else "skipped"


def cancel(con, ep, user_id: int, is_admin: bool = False) -> None:
    """Stop an episode on its way to this user's phone. Processing stops only if this user
    asked for it (or it's the owner), since someone else may be waiting for it."""
    _user_episode(con, user_id, ep["id"], available_at="1970-01-01T00:00:00+00:00", played_at=None)
    if ep["status"] == "done" or not (is_admin or ep["requested_by"] == user_id):
        con.commit()
        return
    if ep["status"] in ("new", "budget", "failed"):
        con.execute("UPDATE episodes SET status=?, error=NULL WHERE id=?",
                    (_stopped_status(ep), ep["id"]))
    elif ep["status"] == "processing":
        con.execute("UPDATE episodes SET status='cancelling' WHERE id=?", (ep["id"],))
    con.commit()


def process_next() -> bool:
    """Process the oldest queued episode. Returns False if the queue is empty."""
    con = connect()
    ep = con.execute("SELECT * FROM episodes WHERE status='new' ORDER BY id LIMIT 1").fetchone()
    if not ep or not network.allowed():
        return False
    if over_daily(con, ep["requested_by"]):  # waits until tomorrow (released by poll)
        con.execute("UPDATE episodes SET status='budget' WHERE id=?", (ep["id"],))
        con.commit()
        return True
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
        if cutting and over_budget(con, ep["requested_by"]):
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
                con.execute("INSERT INTO usage (at, episode_id, cost, user_id) VALUES (?,?,?,?)",
                            (now(), ep["id"], cost, ep["requested_by"]))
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
        con.execute("UPDATE episodes SET status=?, error=NULL WHERE id=?",
                    (_stopped_status(ep), ep["id"]))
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


def delete_episode(con, ep, user_id: int) -> None:
    """Removed by this user: hidden for them. Its audio goes at the next cleanup unless
    someone else still wants it."""
    _user_episode(con, user_id, ep["id"], hidden=1, keep=0)
    con.commit()
    cleanup()


def on_mac(ep) -> bool:
    return bool(ep["clean_file"]) and (CLEAN / ep["clean_file"]).exists()


def _days_ago(n: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=n)).isoformat()


def phone_wanted(ep, us, ue) -> bool:
    """Should this user's phone have this episode, downloading it if it doesn't?"""
    return ep["status"] == "done" and on_mac(ep) and phone_keeps(ep, us, ue)


def phone_keeps(ep, us, ue) -> bool:
    """Should a copy already on this user's phone stay there?

    Only the listener's own state and settings decide. What happens on the server doesn't:
    a copy someone is part way through stays while the episode is re-cut for someone else,
    or once the server has deleted its audio.

    us: the user's settings for the show (user_shows row, or None if they don't follow it).
    ue: the user's own state for the episode (user_episodes row, or None).
    Per show: unplayed_days (how long an unplayed episode stays; -1 = forever) and
    keep_days (how long after you finish it; 0 = right away, -1 = forever).
    An episode marked Keep always stays. An episode reaches a phone when the user asked
    for it, or arrived after they followed the show with auto-download on.
    """
    if ue is not None and ue["hidden"]:
        return False
    if ep["status"] != "done" and _user_asked(ep, ue):
        return False  # they asked for a new cut: drop the old one so the new one downloads
    if ue is not None and ue["keep"]:
        return True
    if us is None and (ue is None or not ue["available_at"]):
        return False
    if ue is not None and ue["played_at"]:
        kd = us["keep_days"] if us is not None and us["keep_days"] is not None else 0
        return kd < 0 or ue["played_at"] > _days_ago(kd)
    since = ue["available_at"] if ue is not None and ue["available_at"] else None
    if since is None and us is not None and us["auto_download"] and \
            (ep["processed_at"] or "") >= (us["created_at"] or ""):
        since = ep["processed_at"]
    if not since:
        return False
    ud = us["unplayed_days"] if us is not None and us["unplayed_days"] is not None else 30
    return ud < 0 or since > _days_ago(ud)


def _user_asked(ep, ue) -> bool:
    return ue is not None and ep["requested_by"] == ue["user_id"]


def keep_downloaded(con, user_id: int, show_id: int) -> None:
    """Auto-download is being turned off for a show: that's about new episodes, so the ones
    that already arrived automatically stay on the phone under the usual rules."""
    us = con.execute("SELECT * FROM user_shows WHERE user_id=? AND show_id=?",
                     (user_id, show_id)).fetchone()
    if us is None or not us["auto_download"]:
        return
    for ep in con.execute("SELECT * FROM episodes WHERE show_id=? AND processed_at IS NOT NULL",
                          (show_id,)).fetchall():
        ue = con.execute("SELECT * FROM user_episodes WHERE user_id=? AND episode_id=?",
                         (user_id, ep["id"])).fetchone()
        if (ue is None or not ue["available_at"]) and phone_keeps(ep, us, ue):
            _user_episode(con, user_id, ep["id"], available_at=ep["processed_at"])


def make_available(con, ep, user_id: int) -> str:
    """Re-download a finished or expired episode: straight away if the Mac still has the
    audio, otherwise fetch and cut it again (cached transcript and ad ranges make that free
    unless the instructions changed). Returns "ready" or "recut"."""
    _user_episode(con, user_id, ep["id"], played_at=None, hidden=0, available_at=now())
    con.execute("UPDATE episodes SET available_at=? WHERE id=?", (now(), ep["id"]))
    if on_mac(ep) and ep["status"] == "done":
        con.commit()
        return "ready"
    if ep["status"] not in ("new", "processing"):
        con.execute("UPDATE episodes SET status='new', error=NULL, requested_by=? WHERE id=?",
                    (user_id, ep["id"]))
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
    follows: dict[int, list] = {}
    for us in con.execute("SELECT * FROM user_shows"):
        follows.setdefault(us["show_id"], []).append(us)
    states: dict[int, list] = {}
    for ue in con.execute("SELECT * FROM user_episodes"):
        states.setdefault(ue["episode_id"], []).append(ue)
    n = 0
    for ep in con.execute("SELECT * FROM episodes WHERE status='done' AND clean_file IS NOT NULL"):
        if not on_mac(ep):
            continue
        ues = {ue["user_id"]: ue for ue in states.get(ep["id"], [])}
        uss = {us["user_id"]: us for us in follows.get(ep["show_id"], [])}
        if any(phone_wanted(ep, uss.get(u), ues.get(u)) for u in set(ues) | set(uss)):
            continue
        last_needed = max([ep["available_at"] or "", ep["processed_at"] or ""] +
                          [max(ue["played_at"] or "", ue["available_at"] or "") for ue in ues.values()
                           if not ue["hidden"]])
        if last_needed < _days_ago(mac_days):
            (CLEAN / ep["clean_file"]).unlink(missing_ok=True)
            log.info("Freed Mac space: %s", ep["title"])
            n += 1
    for p in RAW.glob("*.part"):  # interrupted downloads
        p.unlink(missing_ok=True)
    return n
