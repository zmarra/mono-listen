"""Copy feedback and problem reports to a Google Sheet.

The Sheet has a small Apps Script (tools/feedback-sheet.gs) deployed as a web app; its URL
goes in .env as MONOLISTEN_FEEDBACK_URL. Without it, reports stay on the server only (the
owner panel lists them). Each report is sent once; ones that fail are retried by the worker.
"""
import logging
import os
import threading
from datetime import datetime

import httpx

from .db import connect, now

log = logging.getLogger("monolisten")
_lock = threading.Lock()


def sheet_url() -> str:
    return os.environ.get("MONOLISTEN_FEEDBACK_URL", "").strip()


def _local(ts: str) -> str:
    """UTC timestamp as the server's local time, the way a person reads it in the Sheet."""
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ts


def _clock(seconds) -> str:
    if seconds is None:
        return ""
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def push_pending(wait: bool = False) -> int:
    """Send reports not on the Sheet yet. Returns how many were sent."""
    url = sheet_url()
    if not url or not _lock.acquire(blocking=wait, timeout=60 if wait else -1):
        return 0
    try:
        con = connect()
        rows = con.execute(
            "SELECT r.id, r.at, r.kind, r.text, r.position, r.app_version, ep.title AS episode, "
            "u.name AS user FROM reports r LEFT JOIN episodes ep ON ep.id = r.episode_id "
            "LEFT JOIN users u ON u.id = r.user_id WHERE r.sheet_at IS NULL ORDER BY r.id LIMIT 50"
        ).fetchall()
        if not rows:
            return 0
        payload = {"rows": [{
            "id": r["id"],
            "time": _local(r["at"]),
            "person": r["user"] or "",
            "type": "Feedback" if r["kind"] == "feedback" else "Problem",
            "app_version": r["app_version"] or "",
            "episode": r["episode"] or "",
            "at": _clock(r["position"]),
            "message": r["text"],
        } for r in rows]}
        try:
            # Apps Script answers a POST with a redirect to the result; following it is required.
            resp = httpx.post(url, json=payload, follow_redirects=True, timeout=30)
            resp.raise_for_status()
            if resp.json().get("ok") is not True:
                raise ValueError(resp.text[:200])
        except Exception as e:
            log.warning("Feedback Sheet: couldn't send %d report(s): %s", len(rows), e)
            return 0
        con.executemany("UPDATE reports SET sheet_at=? WHERE id=?", [(now(), r["id"]) for r in rows])
        con.commit()
        log.info("Feedback Sheet: sent %d report(s)", len(rows))
        return len(rows)
    finally:
        _lock.release()


def push_soon() -> None:
    """Send in the background, so the app's Send button doesn't wait on Google."""
    if sheet_url():
        threading.Thread(target=push_pending, args=(True,), daemon=True).start()
