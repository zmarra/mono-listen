"""Download one episode from an RSS feed.

Usage: python -m monolisten.fetch <rss_url or youtube url> [--index N]
  --index 0 is the newest episode (default), 1 the one before, and so on.
Prints the episode slug used by the other steps.
"""
import argparse
import re
from pathlib import Path

import feedparser
import httpx

from .common import RAW, meta_path, slugify, write_json
from .youtube import fetch_youtube, is_youtube


def strip_html(s: str) -> str:
    return re.sub(r"<[^>]+>", " ", s or "").strip()


def fetch(rss_url: str, index: int = 0) -> str:
    if is_youtube(rss_url):
        return fetch_youtube(rss_url, index)
    feed = feedparser.parse(rss_url)
    if not feed.entries:
        raise SystemExit(f"No episodes found in {rss_url}")
    entry = feed.entries[index]
    enclosure = next((l for l in entry.get("links", []) if l.get("rel") == "enclosure"), None)
    if not enclosure:
        raise SystemExit("That episode has no audio enclosure")

    show = feed.feed.get("title", "show")
    slug = slugify(f"{show}-{entry.get('title', 'episode')}")
    ext = Path(httpx.URL(enclosure["href"]).path).suffix or ".mp3"
    out = RAW / f"{slug}{ext}"

    if not out.exists():
        print(f"Downloading {entry.get('title')} ...")
        tmp = out.with_suffix(out.suffix + ".part")
        with httpx.stream("GET", enclosure["href"], follow_redirects=True, timeout=60,
                          headers={"User-Agent": "Mozilla/5.0 (podcast client)"}) as r:
            r.raise_for_status()
            with tmp.open("wb") as f:
                for chunk in r.iter_bytes(1 << 16):
                    f.write(chunk)
        tmp.rename(out)
    else:
        print(f"Already downloaded: {out.name}")

    write_json(meta_path(slug), {
        "slug": slug,
        "show_title": show,
        "show_description": strip_html(feed.feed.get("summary", "")),
        "episode_title": entry.get("title", ""),
        "episode_description": strip_html(entry.get("summary", "")),
        "published": entry.get("published", ""),
        "guid": entry.get("id", ""),
        "audio_url": enclosure["href"],
        "audio_file": out.name,
        "feed_url": rss_url,
    })
    return slug


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("rss_url")
    ap.add_argument("--index", type=int, default=0)
    a = ap.parse_args()
    print(fetch(a.rss_url, a.index))
