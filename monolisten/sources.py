"""Work out what a URL is and list a show's episodes.

Handles RSS feeds, Apple Podcasts links (show or single episode), and YouTube
videos, channels and playlists.
"""
import re
from dataclasses import dataclass, field

import feedparser
import httpx
import yt_dlp

from .fetch import enclosure_of, strip_html
from .youtube import is_single_video, is_youtube, video_site, ydl_opts

ITUNES = "https://itunes.apple.com/lookup"


@dataclass
class Ep:
    guid: str
    kind: str
    source_url: str
    title: str = ""
    description: str = ""
    published: str = ""
    image: str = ""


@dataclass
class Show:
    kind: str
    url: str
    title: str
    description: str = ""
    image: str = ""
    episodes: list = field(default_factory=list)  # newest first


def podcast_show(feed_url: str) -> Show:
    f = feedparser.parse(feed_url)
    if not f.entries:
        raise ValueError(f"No episodes found at {feed_url}")
    img = (f.feed.get("image") or {}).get("href", "")
    eps = []
    for e in f.entries:
        enc = enclosure_of(e)
        if not enc:
            continue
        eps.append(Ep(guid=e.get("id") or enc["href"], kind="podcast", source_url=feed_url,
                      title=e.get("title", ""), description=strip_html(e.get("summary", ""))[:4000],
                      published=e.get("published", ""),
                      image=(e.get("image") or {}).get("href", "") or img))
    return Show("podcast", feed_url, f.feed.get("title", feed_url),
                strip_html(f.feed.get("summary", ""))[:2000], img, eps)


def youtube_show(url: str, limit: int = 15) -> Show:
    if "/@" in url and not url.rstrip("/").endswith(("/videos", "/streams")):
        url = url.rstrip("/") + "/videos"
    with yt_dlp.YoutubeDL(ydl_opts(url, extract_flat=True, playlistend=limit)) as ydl:
        info = ydl.extract_info(url, download=False)
    site = video_site(url)
    eps = []
    for e in (info.get("entries") or [])[:limit]:
        if not e:
            continue
        link = e.get("url") or e.get("webpage_url") or ""
        if site == "rumble":  # Rumble's flat entries have a URL but often no id
            link = link.split("?")[0]
            m = re.search(r"rumble\.com/(v[0-9a-z]+)", link)
            guid = e.get("id") or (m.group(1) if m else link)
        else:
            guid = e.get("id")
            link = f"https://www.youtube.com/watch?v={guid}"
        if guid:
            eps.append(Ep(guid=guid, kind=site, source_url=link, title=e.get("title") or ""))
    title = (info.get("channel") or info.get("title") or info.get("uploader")
             or re.sub(r"/(videos|streams)$", "", url.rstrip("/")).rsplit("/", 1)[-1])
    title = re.sub(r"\s*-\s*Videos$", "", title)
    return Show(site, url, title, (info.get("description") or "")[:2000], "", eps)


def youtube_video(url: str) -> Ep:
    with yt_dlp.YoutubeDL(ydl_opts(url)) as ydl:
        info = ydl.extract_info(url, download=False)
    site = video_site(url)
    return Ep(guid=info["id"], kind=site,
              source_url=info.get("webpage_url") or url,
              title=f"{info.get('channel') or info.get('uploader') or ''}: {info.get('title', '')}",
              description=(info.get("description") or "")[:4000],
              published=info.get("upload_date", ""), image=info.get("thumbnail", ""))


def _itunes(id_: str, **params) -> list:
    r = httpx.get(ITUNES, params={"id": id_, **params}, timeout=20)
    r.raise_for_status()
    return r.json().get("results", [])


def apple_link(url: str):
    """Return (feed_url, episode_guid or None) for a podcasts.apple.com link."""
    show_id = re.search(r"/id(\d+)", url)
    ep_id = re.search(r"[?&]i=(\d+)", url)
    if not show_id:
        raise ValueError("Couldn't find a show id in that Apple Podcasts link")
    if ep_id:
        res = _itunes(show_id.group(1), entity="podcastEpisode", limit=200)
        feed = next((r["feedUrl"] for r in res if r.get("feedUrl")), None)
        ep = next((r for r in res if str(r.get("trackId")) == ep_id.group(1)), None)
        if not feed or not ep:
            raise ValueError("Couldn't look up that episode (it may be too old for Apple's lookup)")
        return feed, ep.get("episodeGuid")
    res = _itunes(show_id.group(1))
    feed = next((r["feedUrl"] for r in res if r.get("feedUrl")), None)
    if not feed:
        raise ValueError("That show has no public RSS feed")
    return feed, None


def search_podcasts(term: str, limit: int = 10) -> list:
    r = httpx.get("https://itunes.apple.com/search",
                  params={"term": term, "media": "podcast", "limit": limit}, timeout=20)
    r.raise_for_status()
    return [{"title": x["collectionName"], "author": x.get("artistName", ""),
             "feed_url": x.get("feedUrl"), "image": x.get("artworkUrl100", "")}
            for x in r.json().get("results", []) if x.get("feedUrl")]


def is_youtube_video(url: str) -> bool:
    """A single video on any supported video site."""
    return is_youtube(url) and is_single_video(url)
