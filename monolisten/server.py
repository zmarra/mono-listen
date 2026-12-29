"""MonoListen server: private ad-free feeds, plus a worker that polls and processes.

Run: .venv/bin/python -m monolisten.server   (listens on port 8737)

Every URL starts with the listener's login key (see users.py). The owner's key is
MONOLISTEN_TOKEN in .env, created on first run. Each listener sees only their own shows,
one-offs, listening state and Claude budget; the processed audio is shared, so an episode
is cut once however many people follow its show.
"""
import html
import json
import logging
import os
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime

import uvicorn
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from feedgen.feed import FeedGenerator

from . import feedback, library, network, sources, users
from .common import CLEAN, DATA_DIR, PROJECT_DIR, VERSION
from . import pcinfo
from .db import (charge_shared, connect, inbox_id, month_spend, now, processed_today, real_spend,
                 set_setting, setting)

PORT = int(os.environ.get("MONOLISTEN_PORT", "8737"))
PANEL_DIR = PROJECT_DIR / "monolisten" / "static"
ICON = PROJECT_DIR / "ios" / "MonoListen" / "Assets.xcassets" / "AppIcon.appiconset" / "icon-1024.png"
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler(DATA_DIR / "server.log")])
log = logging.getLogger("monolisten")
logging.getLogger("httpx").setLevel(logging.WARNING)


def _token() -> str:
    tok = os.environ.get("MONOLISTEN_TOKEN")
    if not tok:
        tok = secrets.token_urlsafe(16)
        with open(PROJECT_DIR / ".env", "a") as f:
            f.write(f"\nMONOLISTEN_TOKEN={tok}\n")
        os.environ["MONOLISTEN_TOKEN"] = tok
    return tok


TOKEN = _token()
users.ensure_owner(TOKEN)


def _client(request: Request) -> str:
    """The caller's address. Behind Tailscale Serve/Funnel the server sees 127.0.0.1, and the
    real address is in X-Forwarded-For (trusted only from the local proxy)."""
    host = request.client.host if request.client else "?"
    if host in ("127.0.0.1", "::1"):
        fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        return fwd or host
    return host


def check(token: str, request: Request):
    """The signed-in user for this key, or 404 (429 after too many wrong keys)."""
    client = _client(request)
    if users.limited(client):
        raise HTTPException(429, "Too many tries. Wait a minute.")
    con = connect()
    user = users.lookup(con, token)
    if user is None:
        users.record_failure(client)
        log.warning("Wrong login key from %s", client)
        raise HTTPException(404)
    day = now()[:10]
    if (user["last_seen"] or "")[:10] != day:
        con.execute("UPDATE users SET last_seen=? WHERE id=?", (now(), user["id"]))
        con.commit()
    return user


def admin(token: str, request: Request):
    user = check(token, request)
    if not user["is_admin"]:
        raise HTTPException(403, "Owner only")
    return user


def _base(request: Request, token: str) -> str:
    """Absolute URL prefix for this user's links (feeds, audio)."""
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme
    proxied = request.client is not None and request.client.host in ("127.0.0.1", "::1")
    if proxied and not host.startswith(("127.0.0.1", "localhost", "[::1]")):
        scheme = "https"  # through Tailscale Serve/Funnel, which only speaks HTTPS
    return f"{scheme}://{host}/{token}"


def _follows(con, user_id: int, show_id: int):
    return con.execute("SELECT * FROM user_shows WHERE user_id=? AND show_id=?",
                       (user_id, show_id)).fetchone()


def _states(con, user_id: int) -> dict:
    return {r["episode_id"]: r for r in
            con.execute("SELECT * FROM user_episodes WHERE user_id=?", (user_id,))}


# ---------------------------------------------------------------- worker
def worker(stop: threading.Event) -> None:
    last_cleanup = 0.0
    while not stop.is_set():
        try:
            library.resolve_pending()
            library.poll()
            while not stop.is_set() and library.process_next():
                pass
            feedback.push_pending()  # retries any that didn't reach the Sheet
            if time.time() - last_cleanup > 3600:
                library.cleanup()
                last_cleanup = time.time()
        except Exception:
            log.exception("Worker loop error")
        stop.wait(60)


@asynccontextmanager
async def lifespan(app):
    stop = threading.Event()
    # Episodes left mid-processing by a crash or restart go back in the queue.
    con = connect()
    con.execute("UPDATE episodes SET status='new' WHERE status='processing'")
    con.commit()
    t = threading.Thread(target=worker, args=(stop,), daemon=True)
    t.start()
    log.info("MonoListen %s running on port %d", VERSION, PORT)
    yield
    stop.set()


app = FastAPI(lifespan=lifespan)


class _GZipExceptMedia(GZipMiddleware):
    """Compress the library and other JSON (it shrinks 5-10x, which matters over a relayed
    Tailscale connection) but not audio: MP3 doesn't shrink, and compressing it would drop
    the file size the phone uses for download progress."""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and "/media/" in scope["path"]:
            await self.app(scope, receive, send)
        else:
            await super().__call__(scope, receive, send)


app.add_middleware(_GZipExceptMedia, minimum_size=1000, compresslevel=6)


# ---------------------------------------------------------------- feeds
def _pubdate(s: str) -> datetime:
    for parse in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            d = parse(s)
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except Exception:
            pass
    if len(s) == 8 and s.isdigit():  # YouTube upload_date YYYYMMDD
        return datetime(int(s[:4]), int(s[4:6]), int(s[6:]), tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _try(fn, *args):
    try:
        fn(*args)
    except ValueError:  # feedgen only accepts image URLs ending in .jpg/.png
        pass


@app.get("/{token}/feeds/{feed_slug}.xml")
def feed(token: str, feed_slug: str, request: Request):
    user = check(token, request)
    con = connect()
    show = con.execute("SELECT * FROM shows WHERE feed_slug=?", (feed_slug,)).fetchone()
    if not show or not _follows(con, user["id"], show["id"]):
        raise HTTPException(404)
    base = _base(request, token)
    fg = FeedGenerator()
    fg.load_extension("podcast")
    fg.title(f"{show['title']} (ad-free)")
    fg.link(href=f"{base}/", rel="alternate")
    fg.description(show["description"] or show["title"])
    if show["image"]:
        fg.image(show["image"])
        _try(fg.podcast.itunes_image, show["image"])
    fg.podcast.itunes_block(True)  # keep it out of directories
    eps = con.execute("SELECT * FROM episodes WHERE show_id=? AND status='done' "
                      "ORDER BY processed_at", (show["id"],)).fetchall()
    hidden = {i for i, st in _states(con, user["id"]).items() if st["hidden"]}
    for e in eps:
        if e["id"] in hidden:
            continue
        fe = fg.add_entry()
        fe.id(e["guid"])
        fe.title(e["title"])
        mins = (e["removed_seconds"] or 0) / 60
        fe.description(f"[MonoListen removed {mins:.1f} min of ads] {e['description'] or ''}")
        fe.enclosure(f"{base}/media/{e['clean_file']}", str(e["size"]), "audio/mpeg")
        fe.pubDate(_pubdate(e["published"]) if e["published"] else _pubdate(e["processed_at"]))
        fe.podcast.itunes_duration(int(e["duration"] or 0))
        if e["image"]:
            _try(fe.podcast.itunes_image, e["image"])
    return Response(fg.rss_str(pretty=True), media_type="application/rss+xml")


@app.get("/{token}/media/{filename}")
def media(token: str, filename: str, request: Request):
    user = check(token, request)
    name = os.path.basename(filename)
    path = CLEAN / name
    con = connect()
    # Only audio from shows this user follows (their one-offs included) or asked for.
    allowed = con.execute(
        "SELECT e.id FROM episodes e WHERE e.clean_file=? AND ("
        "EXISTS (SELECT 1 FROM user_shows us WHERE us.user_id=? AND us.show_id=e.show_id) OR "
        "EXISTS (SELECT 1 FROM user_episodes ue WHERE ue.user_id=? AND ue.episode_id=e.id))",
        (name, user["id"], user["id"])).fetchone()
    if not allowed or not path.exists():
        raise HTTPException(404)
    charge_shared(con, user["id"], allowed["id"])
    return FileResponse(path, media_type="audio/mpeg")


# ---------------------------------------------------------------- adding things
@app.api_route("/{token}/add", methods=["GET", "POST"])
async def add(token: str, request: Request):
    """Queue a one-off episode or video. Used by the iPhone Shortcut.

    Accepts ?url=... or a JSON / form body with "url". Returns plain text.
    """
    user = check(token, request)
    url = request.query_params.get("url")
    cut_ads = request.query_params.get("cut", "1") not in ("0", "false", "no")
    instructions = request.query_params.get("instructions", "")
    if not url and request.method == "POST":
        ctype = request.headers.get("content-type", "")
        if "json" in ctype:
            body = await request.json()
            url = body.get("url")
            cut_ads = bool(body.get("cut", True))
            instructions = str(body.get("instructions") or "")
        elif "form" in ctype:
            url = (await request.form()).get("url")
        else:
            url = (await request.body()).decode().strip()
    if not url:
        raise HTTPException(400, "No url given")
    try:
        if not user["is_admin"]:
            instructions = ""  # ad instructions are the owner's alone (shared cuts)
        if network.allowed():
            r = library.add_one_off(url.strip(), user["id"], cut_ads, instructions)
        else:
            r = library.save_for_later(url.strip(), "oneoff", user["id"], cut_ads, instructions)
    except Exception as e:
        return Response(f"Couldn't add that: {e}", status_code=400, media_type="text/plain")
    msg = ("Saved. The server is on a hotspot, so it'll process this once it's back on Wi-Fi"
           if r.get("saved_for_wifi") else
           "Already in MonoListen" if r.get("already") else "Added to MonoListen")
    return Response(f"{msg}: {r['title']}", media_type="text/plain")


@app.post("/{token}/subscribe")
def subscribe(token: str, request: Request, url: str = Form(...)):
    user = check(token, request)
    try:
        library.subscribe(url.strip(), user["id"])
    except Exception as e:
        return HTMLResponse(f"<p>Couldn't subscribe: {html.escape(str(e))}</p>", 400)
    return RedirectResponse(f"/{token}/", 303)


@app.post("/{token}/oneoff")
def oneoff(token: str, request: Request, url: str = Form(...)):
    user = check(token, request)
    try:
        library.add_one_off(url.strip(), user["id"])
    except Exception as e:
        return HTMLResponse(f"<p>Couldn't add: {html.escape(str(e))}</p>", 400)
    return RedirectResponse(f"/{token}/", 303)


def _visible(con, user, ep) -> bool:
    """Can this user act on this episode? Shows they follow, their own one-offs, or
    anything they asked for."""
    return bool(_follows(con, user["id"], ep["show_id"]) or con.execute(
        "SELECT 1 FROM user_episodes WHERE user_id=? AND episode_id=?",
        (user["id"], ep["id"])).fetchone())


def _episode_action(user, ep_id: int, action: str) -> None:
    """played | keep | unkeep | retry | recut | cancel | redownload | cut | delete"""
    con = connect()
    ep = con.execute("SELECT * FROM episodes WHERE id=?", (ep_id,)).fetchone()
    if not ep or not _visible(con, user, ep):
        raise HTTPException(404)
    uid = user["id"]
    if action == "played":
        library._user_episode(con, uid, ep_id, played_at=now())
        con.commit()
        library.cleanup()  # "delete right after I finish" shows take effect at once
    elif action in ("keep", "unkeep"):
        library._user_episode(con, uid, ep_id, keep=int(action == "keep"))
    elif action == "retry" or (action == "recut" and user["is_admin"]):
        # recut: run detection again (e.g. after changing instructions). Transcripts are
        # kept, so only the audio is downloaded again.
        if ep["status"] not in ("new", "processing"):
            con.execute("UPDATE episodes SET status='new', error=NULL, requested_by=? WHERE id=?",
                        (uid, ep_id))
        library._user_episode(con, uid, ep_id, played_at=None, hidden=0, available_at=now())
    elif action == "cancel":
        library.cancel(con, ep, uid, bool(user["is_admin"]))
    elif action in ("redownload", "cut"):
        # Bring an episode to the phone: download if the server has it, else fetch and cut it.
        library.make_available(con, ep, uid)
    elif action == "delete":
        library.delete_episode(con, ep, uid)
    else:
        raise HTTPException(400)
    con.commit()


@app.post("/{token}/episodes/{ep_id}/{action}")
def episode_action(token: str, ep_id: int, action: str, request: Request):
    _episode_action(check(token, request), ep_id, action)
    return RedirectResponse(f"/{token}/", 303)


def _unsubscribe(user, show_id: int) -> None:
    con = connect()
    con.execute("DELETE FROM user_shows WHERE user_id=? AND show_id=? AND show_id NOT IN "
                "(SELECT id FROM shows WHERE kind='inbox')", (user["id"], show_id))
    if not con.execute("SELECT 1 FROM user_shows WHERE show_id=?", (show_id,)).fetchone():
        # Nobody follows it any more: stop polling and drop its queue.
        con.execute("UPDATE shows SET subscribed=0 WHERE id=? AND kind!='inbox'", (show_id,))
        con.execute("UPDATE episodes SET status='skipped' WHERE show_id=? AND status='new'", (show_id,))
    con.commit()
    library.cleanup()


@app.post("/{token}/shows/{show_id}/unsubscribe")
def unsubscribe(token: str, show_id: int, request: Request):
    _unsubscribe(check(token, request), show_id)
    return RedirectResponse(f"/{token}/", 303)


@app.get("/{token}/search")
def search(token: str, q: str, request: Request):
    check(token, request)
    return sources.search_podcasts(q)


# ---------------------------------------------------------------- JSON API (iPhone app)
# Back-catalog episodes (not cut yet) sent per show with the library. Shows with
# thousands of old episodes made the library several MB; the app asks for more on demand.
CATALOG_PAGE = 50


def _catalog_row(e) -> dict:
    """A back-catalog episode, not cut yet: keep it light."""
    return {"id": e["id"], "title": e["title"], "description": _clean(e["description"])[:200],
            "published": e["published"], "status": "skipped", "error": None,
            "image": "", "media_url": None, "duration": None, "size": None,
            "removed_seconds": None, "keep": False, "played": False,
            "processed_at": None, "phone_wanted": False, "on_mac": False}


def _catalog(con, show, offset: int, limit: int, oldest_first: bool = False) -> tuple[list, int]:
    """One page of a show's back catalog, in the show's own order (newest first, or
    oldest first for shows set that way), plus how many there are in all."""
    rows = con.execute("SELECT id, title, description, published, created_at FROM episodes "
                       "WHERE show_id=? AND status='skipped'", (show["id"],)).fetchall()
    rows.sort(key=lambda e: _pubdate(e["published"] or e["created_at"] or ""),
              reverse=not oldest_first)
    return [_catalog_row(e) for e in rows[offset:offset + limit]], len(rows)


@app.get("/{token}/api/library")
def api_library(token: str, request: Request, catalog: int = CATALOG_PAGE):
    """This user's shows plus their episodes: ready ones with a media URL, the processing
    queue, and the first `catalog` back-catalog episodes (older ones come from
    /api/shows/{id}/catalog)."""
    user = check(token, request)
    con = connect()
    inbox_id(con, user["id"])
    base = _base(request, token)
    catalog = max(0, min(catalog, 5000))
    states = _states(con, user["id"])
    shows = []
    for s in con.execute("SELECT s.*, us.auto_download AS u_auto, us.oldest_first AS u_oldest, "
                         "us.unplayed_days AS u_unplayed, us.keep_days AS u_keep, "
                         "us.created_at AS u_since FROM shows s "
                         "JOIN user_shows us ON us.show_id=s.id AND us.user_id=? "
                         "ORDER BY s.kind='inbox', s.title", (user["id"],)):
        us = {"auto_download": s["u_auto"], "unplayed_days": s["u_unplayed"],
              "keep_days": s["u_keep"], "created_at": s["u_since"]}
        eps = []
        rows = con.execute(
            "SELECT * FROM episodes WHERE show_id=? "
            "AND status IN ('new','processing','cancelling','done','failed','budget')",
            (s["id"],)).fetchall()
        for e in rows:
            st = states.get(e["id"])
            if st is not None and st["hidden"]:
                continue
            keeps = library.phone_keeps(e, us, st)
            eps.append({
                # While it's being re-cut, wanted means "keep the copy you have": app builds
                # up to 0.2.0 delete anything not wanted, and only download finished episodes.
                "phone_wanted": keeps if e["status"] != "done" else library.phone_wanted(e, us, st),
                "phone_keep": keeps, "on_mac": library.on_mac(e),
                "id": e["id"], "title": e["title"], "description": _clean(e["description"]),
                "published": e["published"], "status": e["status"], "error": e["error"],
                "image": e["image"] or s["image"] or "",
                "media_url": f"{base}/media/{e['clean_file']}" if e["status"] == "done" else None,
                "duration": e["duration"], "size": e["size"],
                "removed_seconds": e["removed_seconds"],
                "keep": bool(st is not None and st["keep"]),
                "played": st is not None and st["played_at"] is not None,
                "processed_at": e["processed_at"],
            })
        back, total = _catalog(con, s, 0, catalog, bool(s["u_oldest"]))
        eps.extend(back)
        # Newest first by publish date (falls back to when we first saw it)
        eps.sort(key=lambda e: _pubdate(e["published"] or e.get("processed_at") or ""), reverse=True)
        shows.append({"id": s["id"], "kind": s["kind"], "title": s["title"],
                       "image": s["image"] or "", "instructions": s["instructions"] or "",
                       "cut_ads": bool(s["cut_ads"]), "keep_days": s["u_keep"],
                       "unplayed_days": s["u_unplayed"], "auto_download": bool(s["u_auto"]),
                       "oldest_first": bool(s["u_oldest"]),
                       "catalog_total": total,
                       "episodes": eps})
    return {"shows": shows, "network": network.status(), "settings": _settings(con, user)}


@app.get("/{token}/api/shows/{show_id}/catalog")
def api_show_catalog(token: str, show_id: int, request: Request, offset: int = 0, limit: int = 100):
    """More of a show's back catalog, for "Show older episodes" in the app."""
    user = check(token, request)
    con = connect()
    s = con.execute("SELECT * FROM shows WHERE id=?", (show_id,)).fetchone()
    us = _follows(con, user["id"], show_id)
    if not s or not us:
        raise HTTPException(404)
    eps, total = _catalog(con, s, max(0, offset), max(1, min(limit, 500)), bool(us["oldest_first"]))
    return {"episodes": eps, "total": total}


def _clean(text) -> str:
    """Feed descriptions: decode HTML entities and tidy whitespace."""
    import re
    t = re.sub(r"[ \t\xa0]+", " ", html.unescape(text or ""))
    return re.sub(r"\s*\n\s*(\n\s*)+", "\n\n", t).strip()


@app.get("/{token}/api/episodes/{ep_id}")
def api_episode_detail(token: str, ep_id: int, request: Request):
    """Full details for one episode (the list only carries a preview for uncut ones)."""
    user = check(token, request)
    con = connect()
    e = con.execute("SELECT * FROM episodes WHERE id=?", (ep_id,)).fetchone()
    if not e or not _visible(con, user, e):
        raise HTTPException(404)
    return {"id": e["id"], "title": e["title"], "description": _clean(e["description"]),
            "published": e["published"]}


async def _save_report(token: str, request: Request, kind: str):
    user = check(token, request)
    body = await request.json()
    text = str(body.get("text", "")).strip()[:4000]
    if not text:
        raise HTTPException(400, "Empty message")
    con = connect()
    con.execute("INSERT INTO reports (at, episode_id, position, text, user_id, kind, app_version) "
                "VALUES (?,?,?,?,?,?,?)",
                (now(), body.get("episode_id"), body.get("position"), text, user["id"], kind,
                 str(body.get("app_version", ""))[:40]))
    con.commit()
    log.info("%s from %s: %s", "Feedback" if kind == "feedback" else "Problem reported",
             user["name"], text[:120])
    feedback.push_soon()
    return {"ok": True}


@app.post("/{token}/api/report")
async def api_report(token: str, request: Request):
    """Report a problem: {"text": "...", "episode_id": 12, "position": 754.2, "app_version": "1.0 (101)"}"""
    return await _save_report(token, request, "problem")


@app.post("/{token}/api/feedback")
async def api_feedback(token: str, request: Request):
    """General feedback from Settings: {"text": "...", "app_version": "1.0 (101)"}"""
    return await _save_report(token, request, "feedback")


def _settings(con, user) -> dict:
    """Settings and spend as this user sees them. Budget, storage and the budget rule are
    the owner's to change; everyone else gets them read-only."""
    user = con.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
    is_admin = bool(user["is_admin"])
    shows = con.execute("SELECT COUNT(*) FROM user_shows us JOIN shows s ON s.id=us.show_id "
                        "WHERE us.user_id=? AND s.kind!='inbox'", (user["id"],)).fetchone()[0]
    return {
        "monthly_budget": float(user["monthly_budget"] or 0),
        "budget_action": setting(con, "budget_action"),
        "mac_keep_days": int(setting(con, "mac_keep_days")),
        "spent_this_month": round(month_spend(con, user["id"]), 4),
        "spent_total": round(con.execute("SELECT COALESCE(SUM(cost),0) FROM usage WHERE user_id=?",
                                         (user["id"],)).fetchone()[0], 4),
        "waiting_for_budget": con.execute("SELECT COUNT(*) FROM episodes WHERE status='budget' "
                                          "AND requested_by=?", (user["id"],)).fetchone()[0],
        "mac_storage_bytes": sum(p.stat().st_size for p in CLEAN.glob("*.mp3")) if is_admin else 0,
        "server_version": VERSION,
        "user_name": user["name"],
        "is_admin": is_admin,
        "max_shows": user["max_shows"],
        "shows": shows,
        "auto_shows": library.auto_shows(con, user["id"]),
        "max_daily": user["max_daily"],
        "today": processed_today(con, user["id"]),
    }


@app.get("/{token}/api/me")
def api_me(token: str, request: Request):
    """Sign-in check for the app: who this key belongs to."""
    user = check(token, request)
    return {"name": user["name"], "is_admin": bool(user["is_admin"])}


@app.post("/{token}/api/settings")
async def api_settings(token: str, request: Request):
    """{"monthly_budget": 2.0, "budget_action": "wait"|"uncut", "mac_keep_days": 14} (owner)"""
    user = check(token, request)
    body = await request.json()
    con = connect()
    if not user["is_admin"]:
        return _settings(con, user)
    if "monthly_budget" in body:
        con.execute("UPDATE users SET monthly_budget=? WHERE id=?",
                    (max(0.0, float(body["monthly_budget"])), user["id"]))
        con.commit()
    if body.get("budget_action") in ("wait", "uncut"):
        set_setting(con, "budget_action", body["budget_action"])
    if "mac_keep_days" in body:
        set_setting(con, "mac_keep_days", str(max(0, int(body["mac_keep_days"]))))
    library.cleanup()
    return _settings(con, user)


@app.post("/{token}/api/instructions")
async def api_instructions(token: str, request: Request):
    """Global cutting instructions for every show: {"instructions": "..."}. Owner only:
    cuts are shared by everyone who follows a show."""
    admin(token, request)
    set_setting(connect(), "instructions", (await request.json()).get("instructions", "")[:4000])
    return {"ok": True}


@app.post("/{token}/api/shows/{show_id}/settings")
async def api_show_settings(token: str, show_id: int, request: Request):
    """Per-show settings, every key optional. Download and ordering settings are each
    listener's own; "instructions" and "cut_ads" change the shared cut, so only the owner
    sets them."""
    user = check(token, request)
    body = await request.json()
    con = connect()
    if not _follows(con, user["id"], show_id):
        raise HTTPException(404)
    if user["is_admin"]:
        if "instructions" in body:
            con.execute("UPDATE shows SET instructions=? WHERE id=?",
                        (str(body["instructions"])[:4000], show_id))
        if "cut_ads" in body:
            con.execute("UPDATE shows SET cut_ads=? WHERE id=?", (int(bool(body["cut_ads"])), show_id))
    if body.get("auto_download") and not user["is_admin"]:
        us = _follows(con, user["id"], show_id)
        if not us["auto_download"] and not library.can_auto(con, user["id"]):
            raise HTTPException(400, f"You can auto-download up to {user['max_shows']} shows.")
    if "auto_download" in body and not body["auto_download"]:
        library.keep_downloaded(con, user["id"], show_id)
    for key, conv in (("keep_days", int), ("unplayed_days", int),
                      ("oldest_first", lambda v: int(bool(v))), ("auto_download", lambda v: int(bool(v)))):
        if key in body:
            con.execute(f"UPDATE user_shows SET {key}=? WHERE user_id=? AND show_id=?",
                        (conv(body[key]), user["id"], show_id))
    con.commit()
    library.cleanup()
    return {"ok": True}


@app.post("/{token}/api/episodes/{ep_id}/{action}")
def api_episode(token: str, ep_id: int, action: str, request: Request):
    _episode_action(check(token, request), ep_id, action)
    return {"ok": True}


@app.post("/{token}/api/subscribe")
async def api_subscribe(token: str, request: Request):
    user = check(token, request)
    url = (await request.json()).get("url", "")
    try:
        if not network.allowed():
            return library.save_for_later(url.strip(), "subscribe", user["id"])
        return library.subscribe(url.strip(), user["id"])
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/{token}/api/shows/{show_id}/unsubscribe")
def api_unsubscribe(token: str, show_id: int, request: Request):
    _unsubscribe(check(token, request), show_id)
    return {"ok": True}


# ---------------------------------------------------------------- status page
def _reports_html(con, e) -> str:
    rows = con.execute(
        "SELECT r.*, ep.title AS ep_title, u.name AS user_name FROM reports r "
        "LEFT JOIN episodes ep ON ep.id = r.episode_id LEFT JOIN users u ON u.id = r.user_id "
        "ORDER BY r.id DESC LIMIT 50").fetchall()
    if not rows:
        return ""
    items = []
    for r in rows:
        where = ""
        if r["ep_title"]:
            pos = f" at {int(r['position'] // 60)}:{int(r['position'] % 60):02d}" if r["position"] else ""
            where = f"<br><small>{e(r['ep_title'])}{pos}</small>"
        who = f" <small>({e(r['user_name'])})</small>" if r["user_name"] else ""
        items.append(f"<li><small>{e(r['at'][:16].replace('T', ' '))}</small>{who} {e(r['text'])}{where}</li>")
    return "<h2>Reported problems</h2><ul>" + "".join(items) + "</ul>"


@app.get("/{token}/", response_class=HTMLResponse)
def home(token: str, request: Request):
    """The owner's status page: every show anyone follows, the queue, users, reports."""
    owner = admin(token, request)
    con = connect()
    base = _base(request, token)
    e = html.escape
    rows = []
    # Other people's one-offs stay off this page.
    for s in con.execute("SELECT * FROM shows WHERE (subscribed=1 AND kind!='inbox') "
                         "OR (kind='inbox' AND owner_user_id=?) "
                         "ORDER BY kind='inbox' DESC, title", (owner["id"],)):
        feed_url = f"{base}/feeds/{s['feed_slug']}.xml"
        unsub = ("" if s["kind"] == "inbox" else
                 f"<form method=post action='{base}/shows/{s['id']}/unsubscribe' class=inl>"
                 f"<button>Unsubscribe</button></form>")
        rows.append(f"<h3>{e(s['title'])} {unsub}</h3>"
                    f"<p class=feed>Feed: <a href='{feed_url}'>{e(feed_url)}</a></p><ul>")
        for ep in con.execute(
                "SELECT * FROM episodes WHERE show_id=? AND status NOT IN ('skipped','deleted') "
                "ORDER BY id DESC LIMIT 15", (s["id"],)):
            extra = ""
            if ep["status"] == "done":
                extra = f" ({(ep['removed_seconds'] or 0)/60:.1f} min of ads removed)"
                extra += " kept" if ep["keep"] else ""
            if ep["status"] == "failed":
                extra = (f" <form method=post action='{base}/episodes/{ep['id']}/retry' class=inl>"
                         f"<button>Retry</button></form> <small>{e(ep['error'] or '')}</small>")
            rows.append(f"<li><b>{ep['status']}</b> {e(ep['title'])}{extra}</li>")
        rows.append("</ul>")
    page = f"""<!doctype html><meta name=viewport content="width=device-width">
<title>MonoListen</title>
<style>body{{font:15px -apple-system,sans-serif;max-width:760px;margin:2em auto;padding:0 1em}}
.feed{{font-size:12px;word-break:break-all;color:#666}}.inl{{display:inline}}
input[type=text]{{width:70%}}li{{margin:.3em 0}}</style>
<h1>MonoListen</h1>
{"" if network.status()['ok'] else f"<p style='color:#b60'><b>Paused:</b> {e(network.status()['reason'])}. Nothing downloads until the PC is back on regular Wi-Fi.</p>"}
<form method=post action='{base}/subscribe'>
  <input type=text name=url placeholder="Podcast RSS, Apple Podcasts or YouTube channel link">
  <button>Subscribe</button></form>
<form method=post action='{base}/oneoff'>
  <input type=text name=url placeholder="One episode or YouTube video link">
  <button>Add one-off</button></form>
<p><a href='{base}/panel/'><b>Control panel &rarr;</b></a> &nbsp; <a href='{base}/usage'>Usage table</a></p>
{''.join(rows)}
{_reports_html(con, e)}
<p><small>Claude spend this month, everyone: ${month_spend(con):.3f}.</small></p>"""
    return HTMLResponse(page)


# ---------------------------------------------------------------- users and usage (owner)
def _lim(v) -> str:
    return "no limit" if v is None else str(v)


def _usage_html(con, base, e, new_key: str, new_name: str) -> str:
    shown = ""
    if new_key:
        shown = (f"<p class=key>Login key for {e(new_name)}: <b>{e(new_key)}</b><br>"
                 f"<small>Shown once. Send it to them privately.</small></p>")
    rows, total_month, total_all = [], 0.0, 0.0
    for u in users.summary(con):
        total_month += u["spent_this_month"]
        total_all += u["spent_total"]
        state = "owner" if u["is_admin"] else ("revoked" if u["revoked"] else "")
        over = (u["monthly_budget"] or 0) and u["spent_this_month"] >= u["monthly_budget"]
        edit_form = actions = ""
        if not u["is_admin"]:
            f = f"form{u['id']}"
            edit_form = (
                f"<form id={f} method=post action='{base}/users/{u['id']}'></form>"
                f"$<input form={f} name=budget size=4 value='{u['monthly_budget']:.2f}'>")
            actions = (
                f"<button form={f}>Save</button> "
                f"<form method=post action='{base}/users/{u['id']}/newkey' class=inl><button>New key</button></form> "
                + ("" if u["revoked"] else
                   f"<form method=post action='{base}/users/{u['id']}/revoke' class=inl "
                   f"onsubmit=\"return confirm('Revoke {e(u['name'])}?')\"><button>Revoke</button></form>"))
            auto_cell = (f"{u['auto_shows']} / <input form={f} name=max_shows size=2 "
                         f"value='{'' if u['max_shows'] is None else u['max_shows']}'>")
            daily_cell = (f"{u['today']} / <input form={f} name=max_daily size=2 "
                          f"value='{'' if u['max_daily'] is None else u['max_daily']}'>")
        else:
            edit_form = f"${u['monthly_budget']:.2f}"
            auto_cell = f"{u['auto_shows']} / {_lim(u['max_shows'])}"
            daily_cell = f"{u['today']} / {_lim(u['max_daily'])}"
        rows.append(
            f"<tr{' class=revoked' if u['revoked'] else ''}>"
            f"<td><b>{e(u['name'])}</b> <small>{state}</small></td>"
            f"<td class=n{' style=color:#b60' if over else ''}>${u['spent_this_month']:.3f}</td>"
            f"<td>{edit_form}</td>"
            f"<td class=n>${u['spent_total']:.3f}</td>"
            f"<td class=n>{u['episodes_month']}</td>"
            f"<td>{daily_cell}</td>"
            f"<td>{auto_cell}</td>"
            f"<td class=n>{u['shows']}</td>"
            f"<td class=n>{u['waiting'] or ''}</td>"
            f"<td><small>{e((u['last_seen'] or '')[:10])}</small></td>"
            f"<td>{actions}</td></tr>")
    return f"""{shown}
<table>
<tr><th>Person</th><th>Spent this month</th><th>Monthly budget</th><th>Spent in total</th>
<th>Episodes this month</th><th>Episodes today / per day</th><th>Auto-download shows / limit</th>
<th>Shows followed</th><th>Waiting</th><th>Last seen</th><th></th></tr>
{''.join(rows)}
<tr><td><b>Everyone</b></td><td class=n><b>${total_month:.3f}</b></td><td></td>
<td class=n><b>${total_all:.3f}</b></td><td colspan=7></td></tr>
</table>
<p><small>Blank limit = no limit. "Waiting" episodes run once the person's day or month resets,
or after you raise their limit.</small></p>
<h2>Add a person</h2>
<form method=post action='{base}/users'>
  <input type=text name=name placeholder="Name" style="width:10em">
  $<input name=budget size=4 value="{users.FRIEND_BUDGET:.2f}"> a month,
  <input name=max_daily size=2 value="{users.FRIEND_DAILY}"> episodes a day,
  <input name=max_shows size=2 value="{users.FRIEND_SHOWS}"> auto-download shows
  <button>Add</button></form>"""


def _usage_page(token: str, request: Request, new_key: str = "", new_name: str = ""):
    admin(token, request)
    base = _base(request, token)
    body = _usage_html(connect(), base, html.escape, new_key, new_name)
    return HTMLResponse(f"""<!doctype html><meta name=viewport content="width=device-width">
<title>MonoListen usage</title>
<style>body{{font:15px -apple-system,sans-serif;max-width:1100px;margin:2em auto;padding:0 1em}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:.4em;text-align:left;vertical-align:top}}
th{{font-size:12px;color:#666;font-weight:600}}.n{{text-align:right}}.inl{{display:inline}}
.revoked{{color:#999}}.key{{background:#efe;padding:.6em}}.key b{{font-size:1.2em}}</style>
<p><a href='{base}/'>&larr; Status</a></p>
<h1>Usage</h1>
{body}""")


@app.get("/{token}/usage", response_class=HTMLResponse)
def usage_page(token: str, request: Request):
    """Owner: per-person spend and limits, with add / edit / new key / revoke."""
    return _usage_page(token, request)


@app.get("/{token}/api/users")
def api_users(token: str, request: Request):
    """Owner: the same numbers as the Usage page, as JSON (no keys)."""
    admin(token, request)
    return users.summary(connect())


@app.get("/{token}/api/spend")
def api_spend(token: str, request: Request):
    """Owner: what Claude really cost (shared episodes counted once)."""
    admin(token, request)
    con = connect()
    return {"month": round(month_spend(con), 4), "total": round(real_spend(con), 4)}


@app.get("/{token}/api/users/{user_id}/activity")
def api_user_activity(token: str, user_id: int, request: Request):
    """Owner: one person's shows, episodes (asked for, shared with them, played) and reports."""
    admin(token, request)
    con = connect()
    u = con.execute("SELECT id, name, full_name, created_at, last_seen FROM users WHERE id=?", (user_id,)).fetchone()
    if not u:
        raise HTTPException(404)
    shows = con.execute(
        "SELECT s.id, s.title, s.kind, us.auto_download, us.created_at FROM user_shows us "
        "JOIN shows s ON s.id=us.show_id WHERE us.user_id=? AND s.kind!='inbox' ORDER BY s.title",
        (user_id,)).fetchall()
    eps = con.execute(
        "SELECT e.id, e.title, s.title AS show, s.kind AS show_kind, e.status, e.processed_at, e.created_at, "
        "e.requested_by=:u AS asked, "
        "(SELECT COALESCE(SUM(cost),0) FROM usage WHERE episode_id=e.id AND user_id=:u) AS charged, "
        "(SELECT MAX(shared) FROM usage WHERE episode_id=e.id AND user_id=:u) AS shared, "
        "(SELECT MIN(at) FROM usage WHERE episode_id=e.id AND user_id=:u AND shared=1) AS got_at, "
        "ue.played_at, ue.keep, ue.hidden, ue.available_at "
        "FROM episodes e JOIN shows s ON s.id=e.show_id "
        "LEFT JOIN user_episodes ue ON ue.episode_id=e.id AND ue.user_id=:u "
        "WHERE e.requested_by=:u OR ue.user_id IS NOT NULL "
        "OR EXISTS (SELECT 1 FROM usage x WHERE x.episode_id=e.id AND x.user_id=:u) "
        "ORDER BY COALESCE(e.processed_at, e.created_at) DESC LIMIT 200", {"u": user_id}).fetchall()
    reports = con.execute("SELECT r.at, r.text, r.kind, ep.title AS episode FROM reports r "
                          "LEFT JOIN episodes ep ON ep.id=r.episode_id WHERE r.user_id=? "
                          "ORDER BY r.id DESC LIMIT 20", (user_id,)).fetchall()
    months = con.execute(
        "SELECT substr(at,1,7) AS month, SUM(cost) AS usage, SUM(CASE WHEN shared=0 THEN cost ELSE 0 END) AS cost, "
        "SUM(shared=0) AS cut, SUM(shared=1) AS shared FROM usage WHERE user_id=? "
        "GROUP BY month ORDER BY month DESC LIMIT 12", (user_id,)).fetchall()
    days = con.execute(
        "SELECT substr(at,1,10) AS day, SUM(cost) AS usage, SUM(CASE WHEN shared=0 THEN cost ELSE 0 END) AS cost, "
        "COUNT(*) AS episodes FROM usage WHERE user_id=? AND at >= date('now','-29 days') "
        "GROUP BY day ORDER BY day", (user_id,)).fetchall()
    played = con.execute("SELECT substr(played_at,1,10) AS day, COUNT(*) AS n FROM user_episodes "
                         "WHERE user_id=? AND played_at >= date('now','-29 days') GROUP BY day",
                         (user_id,)).fetchall()
    return {"user": dict(u), "shows": [dict(r) for r in shows], "episodes": [dict(r) for r in eps],
            "reports": [dict(r) for r in reports], "months": [dict(r) for r in months],
            "days": [dict(r) for r in days], "played": {r["day"]: r["n"] for r in played}}


def _limit(v):
    """JSON limit: null or "" = no limit, else a whole number >= 0."""
    return None if v is None or v == "" else max(0, int(v))


@app.post("/{token}/api/users")
async def api_add_user(token: str, request: Request):
    """Owner: {"name", "monthly_budget", "max_shows", "max_daily"} -> the new person and
    their login key (shown once)."""
    admin(token, request)
    body = await request.json()
    name = str(body.get("name", "")).strip()
    if not name:
        raise HTTPException(400, "Name needed")
    con = connect()
    uid, key = users.create(con, name, max(0.0, float(body.get("monthly_budget", users.FRIEND_BUDGET))),
                            _limit(body.get("max_shows", users.FRIEND_SHOWS)),
                            _limit(body.get("max_daily", users.FRIEND_DAILY)),
                            full_name=str(body.get("full_name", "")))
    log.info("Added user %s (id %d)", name, uid)
    return {"id": uid, "key": key}


@app.post("/{token}/api/users/{user_id}")
async def api_edit_user(token: str, user_id: int, request: Request):
    """Owner: change a person's limits. Keys present are changed; null means no limit."""
    owner = admin(token, request)
    body = await request.json()
    con = connect()
    u = con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not u:
        raise HTTPException(404)
    if "monthly_budget" in body:
        con.execute("UPDATE users SET monthly_budget=? WHERE id=?",
                    (max(0.0, float(body["monthly_budget"])), user_id))
    if not u["is_admin"]:  # the owner has no show or daily limits
        for k in ("max_shows", "max_daily"):
            if k in body:
                con.execute(f"UPDATE users SET {k}=? WHERE id=?", (_limit(body[k]), user_id))
    if "full_name" in body:
        con.execute("UPDATE users SET full_name=? WHERE id=?", (str(body["full_name"]).strip(), user_id))
    if "name" in body and str(body["name"]).strip():
        con.execute("UPDATE users SET name=? WHERE id=?", (str(body["name"]).strip(), user_id))
    con.commit()
    return {"ok": True, "self": user_id == owner["id"]}


@app.post("/{token}/api/users/{user_id}/{action}")
def api_user_action(token: str, user_id: int, action: str, request: Request):
    """Owner: newkey (replaces their key; returns it) | revoke | restore"""
    admin(token, request)
    con = connect()
    u = con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not u or u["is_admin"]:
        raise HTTPException(400, "Not for the owner")
    if action == "newkey":
        return {"key": users.new_key_for(con, user_id)}
    if action == "revoke":
        users.revoke(con, user_id)
    elif action == "restore":
        con.execute("UPDATE users SET revoked_at=NULL WHERE id=?", (user_id,))
        con.commit()
    else:
        raise HTTPException(400)
    return {"ok": True}


@app.get("/{token}/panel", response_class=HTMLResponse)
def panel(token: str, request: Request):
    """Owner control panel (people, spend, limits, server settings, reports). Open it in
    Safari and use File > Add to Dock to get it as its own Mac app."""
    admin(token, request)
    if not request.url.path.endswith("/"):
        return RedirectResponse(f"/{token}/panel/", 307)  # relative API paths need the slash
    return HTMLResponse((PANEL_DIR / "panel.html").read_text(encoding="utf-8"))


@app.get("/{token}/panel/", response_class=HTMLResponse)
def panel_slash(token: str, request: Request):
    admin(token, request)
    return HTMLResponse((PANEL_DIR / "panel.html").read_text(encoding="utf-8"))


@app.get("/{token}/panel/manifest.json")
def panel_manifest(token: str, request: Request):
    admin(token, request)
    return {"name": "MonoListen Control", "short_name": "MonoListen Control",
            "start_url": f"/{token}/panel/", "display": "standalone",
            "icons": [{"src": "/icon.png", "sizes": "1024x1024", "type": "image/png"}]}


@app.get("/{token}/panel/{rest:path}")
async def panel_api(token: str, rest: str, request: Request):
    """The panel's relative API calls (panel/api/...) go to the normal API."""
    return RedirectResponse(f"/{token}/{rest}" + (f"?{request.url.query}" if request.url.query else ""), 307)


@app.post("/{token}/panel/{rest:path}")
async def panel_api_post(token: str, rest: str):
    return RedirectResponse(f"/{token}/{rest}", 307)


@app.get("/icon.png")
def icon():
    """The app icon (not secret), for the control panel's Dock icon."""
    if not ICON.exists():
        raise HTTPException(404)
    return FileResponse(ICON, media_type="image/png")


@app.get("/{token}/api/pc")
def api_pc(token: str, request: Request):
    """Owner: the server computer's health (battery, disk, CPU, memory, GPU, uptime)."""
    admin(token, request)
    return pcinfo.status()


def _pc_file(folder: str, name: str):
    try:
        return pcinfo.resolve(folder, name)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/{token}/api/pc/files/{folder}")
def api_pc_files(token: str, folder: str, request: Request):
    """Owner: files in one data folder (clean | raw | transcripts | ads)."""
    admin(token, request)
    if folder not in pcinfo.FOLDERS:
        raise HTTPException(404)
    eps = connect().execute(
        "SELECT e.id, e.slug, e.title, s.title AS show, u.name AS requested_by, "
        "(SELECT GROUP_CONCAT(DISTINCT x.name) FROM usage g JOIN users x ON x.id=g.user_id "
        " WHERE g.episode_id=e.id AND g.shared=1) AS shared_with "
        "FROM episodes e JOIN shows s ON s.id = e.show_id LEFT JOIN users u ON u.id = e.requested_by "
        "WHERE e.slug IS NOT NULL").fetchall()
    return pcinfo.list_files(folder, [dict(e) for e in eps])


@app.get("/{token}/api/pc/file/{folder}/{name}")
def api_pc_file(token: str, folder: str, name: str, request: Request, download: int = 0):
    """Owner: a file's contents (audio plays in the browser; text opens for editing)."""
    admin(token, request)
    p = _pc_file(folder, name)
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, filename=name if download else None,
                        content_disposition_type="attachment" if download else "inline")


@app.post("/{token}/api/pc/file/{folder}/{name}")
async def api_pc_save(token: str, folder: str, name: str, request: Request):
    """Owner: replace a text file ({"text": ...}). JSON files must still parse."""
    admin(token, request)
    p = _pc_file(folder, name)
    if not p.is_file() or p.suffix.lower() not in pcinfo.TEXT_EXT:
        raise HTTPException(400, "Only existing text files can be edited")
    text = str((await request.json()).get("text", ""))
    if p.suffix.lower() == ".json":
        try:
            json.loads(text)
        except ValueError as e:
            raise HTTPException(400, f"Not valid JSON: {e}")
    p.with_name(p.name + ".bak").write_bytes(p.read_bytes())
    p.write_text(text, encoding="utf-8")
    log.info("Edited %s/%s from the panel", folder, name)
    return {"ok": True, "bytes": p.stat().st_size}


@app.post("/{token}/api/pc/delete/{folder}/{name}")
def api_pc_delete(token: str, folder: str, name: str, request: Request):
    """Owner: delete a file from a data folder."""
    admin(token, request)
    p = _pc_file(folder, name)
    if not p.is_file():
        raise HTTPException(404)
    p.unlink()
    log.info("Deleted %s/%s from the panel", folder, name)
    return {"ok": True}


@app.get("/{token}/api/reports")
def api_reports(token: str, request: Request):
    """Owner: latest problem reports."""
    admin(token, request)
    rows = connect().execute(
        "SELECT r.at, r.text, r.position, r.kind, ep.title AS episode, u.name AS user FROM reports r "
        "LEFT JOIN episodes ep ON ep.id = r.episode_id LEFT JOIN users u ON u.id = r.user_id "
        "ORDER BY r.id DESC LIMIT 50").fetchall()
    return [dict(r) for r in rows]


def _opt_int(v: str):
    v = (v or "").strip()
    return max(0, int(v)) if v else None


@app.post("/{token}/users")
def add_user(token: str, request: Request, name: str = Form(...), budget: float = Form(2.0),
             max_shows: str = Form(""), max_daily: str = Form("")):
    admin(token, request)
    if not name.strip():
        raise HTTPException(400, "Name needed")
    uid, key = users.create(connect(), name, max(0.0, budget), _opt_int(max_shows),
                            _opt_int(max_daily))
    log.info("Added user %s (id %d)", name, uid)
    return _usage_page(token, request, new_key=key, new_name=name)  # not a redirect: keeps the key out of URLs


@app.post("/{token}/users/{user_id}")
def edit_user(token: str, user_id: int, request: Request, budget: float = Form(...),
              max_shows: str = Form(""), max_daily: str = Form("")):
    admin(token, request)
    con = connect()
    con.execute("UPDATE users SET monthly_budget=?, max_shows=?, max_daily=? WHERE id=? AND is_admin=0",
                (max(0.0, budget), _opt_int(max_shows), _opt_int(max_daily), user_id))
    con.commit()
    return RedirectResponse(f"/{token}/usage", 303)


@app.post("/{token}/users/{user_id}/revoke")
def revoke_user(token: str, user_id: int, request: Request):
    admin(token, request)
    users.revoke(connect(), user_id)
    return RedirectResponse(f"/{token}/usage", 303)


@app.post("/{token}/users/{user_id}/newkey")
def newkey_user(token: str, user_id: int, request: Request):
    admin(token, request)
    con = connect()
    row = con.execute("SELECT name, is_admin FROM users WHERE id=?", (user_id,)).fetchone()
    if not row or row["is_admin"]:
        raise HTTPException(400)
    return _usage_page(token, request, new_key=users.new_key_for(con, user_id), new_name=row["name"])


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")
