"""Mono-Listen server: private ad-free feeds, plus a worker that polls and processes.

Run: .venv/bin/python -m monolisten.server   (listens on port 8737)

Every URL starts with a secret token (MONOLISTEN_TOKEN in .env, created on first run),
so the feeds are private even on a shared network.
"""
import html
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

from . import library, network, sources
from .common import CLEAN, DATA_DIR, PROJECT_DIR, VERSION
from .db import DEFAULTS, connect, get_setting, month_spend, now, set_setting, setting

PORT = int(os.environ.get("MONOLISTEN_PORT", "8737"))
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


def check(token: str) -> None:
    if not secrets.compare_digest(token, TOKEN):
        raise HTTPException(404)


# ---------------------------------------------------------------- worker
def worker(stop: threading.Event) -> None:
    last_cleanup = 0.0
    while not stop.is_set():
        try:
            library.resolve_pending()
            library.poll()
            while not stop.is_set() and library.process_next():
                pass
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
    log.info("Mono-Listen %s running on port %d", VERSION, PORT)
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
    check(token)
    con = connect()
    show = con.execute("SELECT * FROM shows WHERE feed_slug=?", (feed_slug,)).fetchone()
    if not show:
        raise HTTPException(404)
    base = str(request.base_url).rstrip("/") + f"/{TOKEN}"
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
    for e in eps:
        fe = fg.add_entry()
        fe.id(e["guid"])
        fe.title(e["title"])
        mins = (e["removed_seconds"] or 0) / 60
        fe.description(f"[Mono-Listen removed {mins:.1f} min of ads] {e['description'] or ''}")
        fe.enclosure(f"{base}/media/{e['clean_file']}", str(e["size"]), "audio/mpeg")
        fe.pubDate(_pubdate(e["published"]) if e["published"] else _pubdate(e["processed_at"]))
        fe.podcast.itunes_duration(int(e["duration"] or 0))
        if e["image"]:
            _try(fe.podcast.itunes_image, e["image"])
    return Response(fg.rss_str(pretty=True), media_type="application/rss+xml")


@app.get("/{token}/media/{filename}")
def media(token: str, filename: str):
    check(token)
    path = CLEAN / os.path.basename(filename)
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="audio/mpeg")


# ---------------------------------------------------------------- adding things
@app.api_route("/{token}/add", methods=["GET", "POST"])
async def add(token: str, request: Request):
    """Queue a one-off episode or video. Used by the iPhone Shortcut.

    Accepts ?url=... or a JSON / form body with "url". Returns plain text.
    """
    check(token)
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
        if network.allowed():
            r = library.add_one_off(url.strip(), cut_ads, instructions)
        else:
            r = library.save_for_later(url.strip(), "oneoff", cut_ads, instructions)
    except Exception as e:
        return Response(f"Couldn't add that: {e}", status_code=400, media_type="text/plain")
    msg = ("Saved. Your PC is on a hotspot, so it'll process this once it's back on Wi-Fi"
           if r.get("saved_for_wifi") else
           "Already in Mono-Listen" if r.get("already") else "Added to Mono-Listen")
    return Response(f"{msg}: {r['title']}", media_type="text/plain")


@app.post("/{token}/subscribe")
def subscribe(token: str, url: str = Form(...)):
    check(token)
    try:
        library.subscribe(url.strip())
    except Exception as e:
        return HTMLResponse(f"<p>Couldn't subscribe: {html.escape(str(e))}</p>", 400)
    return RedirectResponse(f"/{TOKEN}/", 303)


@app.post("/{token}/oneoff")
def oneoff(token: str, url: str = Form(...)):
    check(token)
    try:
        library.add_one_off(url.strip())
    except Exception as e:
        return HTMLResponse(f"<p>Couldn't add: {html.escape(str(e))}</p>", 400)
    return RedirectResponse(f"/{TOKEN}/", 303)


@app.post("/{token}/episodes/{ep_id}/{action}")
def episode_action(token: str, ep_id: int, action: str):
    """played | keep | unkeep | retry | delete (for the status page and a future app)."""
    check(token)
    con = connect()
    ep = con.execute("SELECT * FROM episodes WHERE id=?", (ep_id,)).fetchone()
    if not ep:
        raise HTTPException(404)
    if action == "played":
        con.execute("UPDATE episodes SET played_at=? WHERE id=?", (now(), ep_id))
        con.commit()
        library.cleanup()  # "delete right after I finish" shows take effect at once
    elif action in ("keep", "unkeep"):
        con.execute("UPDATE episodes SET keep=? WHERE id=?", (int(action == "keep"), ep_id))
    elif action in ("retry", "recut"):
        # recut: run detection again (e.g. after changing instructions). Transcripts are
        # kept, so only the audio is downloaded again.
        con.execute("UPDATE episodes SET status='new', error=NULL, played_at=NULL WHERE id=?", (ep_id,))
    elif action == "cancel":
        library.cancel(con, ep)
    elif action in ("redownload", "cut"):
        # Bring an episode to the phone: download if the Mac has it, else fetch and cut it.
        library.make_available(con, ep)
    elif action == "delete":
        library.delete_episode(con, ep)
    else:
        raise HTTPException(400)
    con.commit()
    return RedirectResponse(f"/{TOKEN}/", 303)


@app.post("/{token}/shows/{show_id}/unsubscribe")
def unsubscribe(token: str, show_id: int):
    check(token)
    con = connect()
    con.execute("UPDATE shows SET subscribed=0 WHERE id=? AND kind!='inbox'", (show_id,))
    con.execute("UPDATE episodes SET status='skipped' WHERE show_id=? AND status='new'", (show_id,))
    con.commit()
    return RedirectResponse(f"/{TOKEN}/", 303)


@app.get("/{token}/search")
def search(token: str, q: str):
    check(token)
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


def _catalog(con, show, offset: int, limit: int) -> tuple[list, int]:
    """One page of a show's back catalog, in the show's own order (newest first, or
    oldest first for shows set that way), plus how many there are in all."""
    rows = con.execute("SELECT id, title, description, published, created_at FROM episodes "
                       "WHERE show_id=? AND status='skipped'", (show["id"],)).fetchall()
    rows.sort(key=lambda e: _pubdate(e["published"] or e["created_at"] or ""),
              reverse=not show["oldest_first"])
    return [_catalog_row(e) for e in rows[offset:offset + limit]], len(rows)


@app.get("/{token}/api/library")
def api_library(token: str, request: Request, catalog: int = CATALOG_PAGE):
    """Shows plus their episodes: ready ones with a media URL, the processing queue, and the
    first `catalog` back-catalog episodes (older ones come from /api/shows/{id}/catalog)."""
    check(token)
    con = connect()
    base = str(request.base_url).rstrip("/") + f"/{TOKEN}"
    catalog = max(0, min(catalog, 5000))
    shows = []
    for s in con.execute("SELECT * FROM shows WHERE subscribed=1 OR kind='inbox' "
                         "ORDER BY kind='inbox', title"):
        eps = []
        rows = con.execute(
            "SELECT * FROM episodes WHERE show_id=? "
            "AND status IN ('new','processing','cancelling','done','failed','budget')",
            (s["id"],)).fetchall()
        for e in rows:
            eps.append({
                "phone_wanted": library.phone_wanted(e, s), "on_mac": library.on_mac(e),
                "id": e["id"], "title": e["title"], "description": _clean(e["description"]),
                "published": e["published"], "status": e["status"], "error": e["error"],
                "image": e["image"] or s["image"] or "",
                "media_url": f"{base}/media/{e['clean_file']}" if e["status"] == "done" else None,
                "duration": e["duration"], "size": e["size"],
                "removed_seconds": e["removed_seconds"], "keep": bool(e["keep"]),
                "played": e["played_at"] is not None, "processed_at": e["processed_at"],
            })
        back, total = _catalog(con, s, 0, catalog)
        eps.extend(back)
        # Newest first by publish date (falls back to when we first saw it)
        eps.sort(key=lambda e: _pubdate(e["published"] or e.get("processed_at") or ""), reverse=True)
        shows.append({"id": s["id"], "kind": s["kind"], "title": s["title"],
                       "image": s["image"] or "", "instructions": s["instructions"] or "",
                       "cut_ads": bool(s["cut_ads"]), "keep_days": s["keep_days"],
                       "unplayed_days": s["unplayed_days"], "auto_download": bool(s["auto_download"]),
                       "oldest_first": bool(s["oldest_first"]),
                       "catalog_total": total,
                       "episodes": eps})
    return {"shows": shows, "network": network.status(), "settings": _settings(con)}


@app.get("/{token}/api/shows/{show_id}/catalog")
def api_show_catalog(token: str, show_id: int, offset: int = 0, limit: int = 100):
    """More of a show's back catalog, for "Show older episodes" in the app."""
    check(token)
    con = connect()
    s = con.execute("SELECT * FROM shows WHERE id=?", (show_id,)).fetchone()
    if not s:
        raise HTTPException(404)
    eps, total = _catalog(con, s, max(0, offset), max(1, min(limit, 500)))
    return {"episodes": eps, "total": total}


def _clean(text) -> str:
    """Feed descriptions: decode HTML entities and tidy whitespace."""
    import re
    t = re.sub(r"[ \t\xa0]+", " ", html.unescape(text or ""))
    return re.sub(r"\s*\n\s*(\n\s*)+", "\n\n", t).strip()


@app.get("/{token}/api/episodes/{ep_id}")
def api_episode_detail(token: str, ep_id: int):
    """Full details for one episode (the list only carries a preview for uncut ones)."""
    check(token)
    e = connect().execute("SELECT * FROM episodes WHERE id=?", (ep_id,)).fetchone()
    if not e:
        raise HTTPException(404)
    return {"id": e["id"], "title": e["title"], "description": _clean(e["description"]),
            "published": e["published"]}


@app.post("/{token}/api/report")
async def api_report(token: str, request: Request):
    """Report a problem: {"text": "...", "episode_id": 12, "position": 754.2}"""
    check(token)
    body = await request.json()
    text = str(body.get("text", "")).strip()[:4000]
    if not text:
        raise HTTPException(400, "Empty report")
    con = connect()
    con.execute("INSERT INTO reports (at, episode_id, position, text) VALUES (?,?,?,?)",
                (now(), body.get("episode_id"), body.get("position"), text))
    con.commit()
    log.info("Problem reported: %s", text[:120])
    return {"ok": True}


def _settings(con) -> dict:
    return {
        "monthly_budget": float(setting(con, "monthly_budget")),
        "budget_action": setting(con, "budget_action"),
        "mac_keep_days": int(setting(con, "mac_keep_days")),
        "spent_this_month": round(month_spend(con), 4),
        "spent_total": round(con.execute("SELECT COALESCE(SUM(cost),0) FROM usage").fetchone()[0], 4),
        "waiting_for_budget": con.execute("SELECT COUNT(*) FROM episodes WHERE status='budget'").fetchone()[0],
        "mac_storage_bytes": sum(p.stat().st_size for p in CLEAN.glob("*.mp3")),
        "server_version": VERSION,
    }


@app.post("/{token}/api/settings")
async def api_settings(token: str, request: Request):
    """{"monthly_budget": 2.0, "budget_action": "wait"|"uncut", "mac_keep_days": 14}"""
    check(token)
    body = await request.json()
    con = connect()
    if "monthly_budget" in body:
        set_setting(con, "monthly_budget", str(max(0.0, float(body["monthly_budget"]))))
    if body.get("budget_action") in ("wait", "uncut"):
        set_setting(con, "budget_action", body["budget_action"])
    if "mac_keep_days" in body:
        set_setting(con, "mac_keep_days", str(max(0, int(body["mac_keep_days"]))))
    library.cleanup()
    return _settings(con)


@app.post("/{token}/api/instructions")
async def api_instructions(token: str, request: Request):
    """Global cutting instructions for every show: {"instructions": "..."}."""
    check(token)
    set_setting(connect(), "instructions", (await request.json()).get("instructions", "")[:4000])
    return {"ok": True}


@app.post("/{token}/api/shows/{show_id}/settings")
async def api_show_settings(token: str, show_id: int, request: Request):
    """Per-show settings: {"instructions": "...", "cut_ads": true}. Either key is optional."""
    check(token)
    body = await request.json()
    con = connect()
    if "instructions" in body:
        con.execute("UPDATE shows SET instructions=? WHERE id=?",
                    (str(body["instructions"])[:4000], show_id))
    if "cut_ads" in body:
        con.execute("UPDATE shows SET cut_ads=? WHERE id=?", (int(bool(body["cut_ads"])), show_id))
    if "keep_days" in body:
        con.execute("UPDATE shows SET keep_days=? WHERE id=?", (int(body["keep_days"]), show_id))
    if "oldest_first" in body:
        con.execute("UPDATE shows SET oldest_first=? WHERE id=?", (int(bool(body["oldest_first"])), show_id))
    if "auto_download" in body:
        con.execute("UPDATE shows SET auto_download=? WHERE id=?", (int(bool(body["auto_download"])), show_id))
    if "unplayed_days" in body:
        con.execute("UPDATE shows SET unplayed_days=? WHERE id=?", (int(body["unplayed_days"]), show_id))
    con.commit()
    library.cleanup()
    return {"ok": True}


@app.post("/{token}/api/episodes/{ep_id}/{action}")
def api_episode(token: str, ep_id: int, action: str):
    episode_action(token, ep_id, action)
    return {"ok": True}


@app.post("/{token}/api/subscribe")
async def api_subscribe(token: str, request: Request):
    check(token)
    url = (await request.json()).get("url", "")
    try:
        if not network.allowed():
            return library.save_for_later(url.strip(), "subscribe")
        return library.subscribe(url.strip())
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/{token}/api/shows/{show_id}/unsubscribe")
def api_unsubscribe(token: str, show_id: int):
    unsubscribe(token, show_id)
    return {"ok": True}


# ---------------------------------------------------------------- status page
def _reports_html(con, e) -> str:
    rows = con.execute(
        "SELECT r.*, ep.title AS ep_title FROM reports r LEFT JOIN episodes ep ON ep.id = r.episode_id "
        "ORDER BY r.id DESC LIMIT 50").fetchall()
    if not rows:
        return ""
    items = []
    for r in rows:
        where = ""
        if r["ep_title"]:
            pos = f" at {int(r['position'] // 60)}:{int(r['position'] % 60):02d}" if r["position"] else ""
            where = f"<br><small>{e(r['ep_title'])}{pos}</small>"
        items.append(f"<li><small>{e(r['at'][:16].replace('T', ' '))}</small> {e(r['text'])}{where}</li>")
    return "<h2>Reported problems</h2><ul>" + "".join(items) + "</ul>"


@app.get("/{token}/", response_class=HTMLResponse)
def home(token: str, request: Request):
    check(token)
    con = connect()
    base = str(request.base_url).rstrip("/") + f"/{TOKEN}"
    e = html.escape
    rows = []
    for s in con.execute("SELECT * FROM shows WHERE subscribed=1 OR kind='inbox' "
                         "ORDER BY kind='inbox' DESC, title"):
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
<title>Mono-Listen</title>
<style>body{{font:15px -apple-system,sans-serif;max-width:760px;margin:2em auto;padding:0 1em}}
.feed{{font-size:12px;word-break:break-all;color:#666}}.inl{{display:inline}}
input[type=text]{{width:70%}}li{{margin:.3em 0}}</style>
<h1>Mono-Listen</h1>
{"" if network.status()['ok'] else f"<p style='color:#b60'><b>Paused:</b> {e(network.status()['reason'])}. Nothing downloads until the PC is back on regular Wi-Fi.</p>"}
<form method=post action='{base}/subscribe'>
  <input type=text name=url placeholder="Podcast RSS, Apple Podcasts or YouTube channel link">
  <button>Subscribe</button></form>
<form method=post action='{base}/oneoff'>
  <input type=text name=url placeholder="One episode or YouTube video link">
  <button>Add one-off</button></form>
{''.join(rows)}
{_reports_html(con, e)}
<p><small>Claude spend this month: ${month_spend(con):.3f} of ${float(setting(con, "monthly_budget")):.2f}.</small></p>"""
    return HTMLResponse(page)


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")
