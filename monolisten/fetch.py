"""Download one episode from an RSS feed (or a YouTube URL).

Usage: python -m monolisten.fetch <rss_url or youtube url> [--index N]
  --index 0 is the newest episode (default), 1 the one before, and so on.
Prints the episode slug used by the other steps.
"""
import argparse
import hashlib
import io
import logging
import re
from pathlib import Path

import feedparser
import httpx

from . import network
from .common import RAW, meta_path, slugify, write_json
from .youtube import fetch_youtube, is_youtube

log = logging.getLogger("monolisten")
UA = {"User-Agent": "Mozilla/5.0 (podcast client)"}

# Set by the server while processing, so a cancel from the app stops a long download.
ABORT_CHECK = None


def strip_html(s: str) -> str:
    return re.sub(r"<[^>]+>", " ", s or "").strip()


def enclosure_of(entry):
    return next((l for l in entry.get("links", []) if l.get("rel") == "enclosure"), None)


def read_feed(url: str):
    """Download and parse an RSS feed, raising if the download fails.

    feedparser can download feeds itself, but it hides most errors, so a damaged
    download looks like a feed with no episodes. Podcast hosts sometimes serve a damaged
    gzip copy for hours; when that happens, ask for the uncompressed one instead.
    """
    headers = {"User-Agent": feedparser.USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER,
               "Accept-Encoding": "gzip, deflate"}
    try:
        r = httpx.get(url, follow_redirects=True, timeout=60, headers=headers)
    except httpx.DecodingError as e:
        log.warning("Damaged gzip copy of %s (%s), trying uncompressed", url, e)
        r = httpx.get(url, follow_redirects=True, timeout=60,
                      headers={**headers, "Accept-Encoding": "identity"})
    r.raise_for_status()
    # Relative links and episode ids are resolved against this address. Keep it the same as
    # feedparser's own, or known episodes would look new.
    base = str(r.url.join(r.headers.get("content-location", "")))
    return feedparser.parse(io.BytesIO(r.content), response_headers={
        "content-type": r.headers.get("content-type", ""), "content-location": base})


def download(url: str, out: Path) -> None:
    network.require()
    tmp = out.with_suffix(out.suffix + ".part")
    with httpx.stream("GET", url, follow_redirects=True, timeout=60, headers=UA) as r:
        r.raise_for_status()
        with tmp.open("wb") as f:
            for i, chunk in enumerate(r.iter_bytes(1 << 16)):
                f.write(chunk)
                if i % 64 == 0:  # every ~4 MB, stop if we moved onto a hotspot or were cancelled
                    network.require()
                    if ABORT_CHECK:
                        ABORT_CHECK()
    tmp.rename(out)


def fetch_entry(feed, entry, feed_url: str) -> str:
    enclosure = enclosure_of(entry)
    if not enclosure:
        raise RuntimeError("That episode has no audio enclosure")
    show = feed.feed.get("title", "show")
    guid = entry.get("id") or enclosure["href"]
    # short hash keeps slugs unique when two episodes share a title
    tag = hashlib.sha1(guid.encode()).hexdigest()[:6]
    slug = slugify(f"{show}-{entry.get('title', 'episode')}", 72) + f"-{tag}"
    ext = Path(httpx.URL(enclosure["href"]).path).suffix or ".mp3"
    out = RAW / f"{slug}{ext}"
    if not out.exists():
        print(f"Downloading {entry.get('title')} ...")
        download(enclosure["href"], out)
    write_json(meta_path(slug), {
        "slug": slug,
        "source": "podcast",
        "show_title": show,
        "show_description": strip_html(feed.feed.get("summary", "")),
        "episode_title": entry.get("title", ""),
        "episode_description": strip_html(entry.get("summary", "")),
        "published": entry.get("published", ""),
        "guid": guid,
        "audio_url": enclosure["href"],
        "audio_file": out.name,
        "feed_url": feed_url,
    })
    return slug


def fetch(url: str, index: int = 0, guid: str | None = None) -> str:
    if is_youtube(url):
        return fetch_youtube(url, index)
    feed = read_feed(url)
    if not feed.entries:
        raise RuntimeError(f"No episodes found in {url}")
    if guid:
        entry = next((e for e in feed.entries
                      if (e.get("id") or (enclosure_of(e) or {}).get("href")) == guid), None)
        if entry is None:
            raise RuntimeError(f"Episode {guid} is no longer in the feed")
    else:
        entry = feed.entries[index]
    return fetch_entry(feed, entry, url)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--index", type=int, default=0)
    a = ap.parse_args()
    print(fetch(a.url, a.index))
