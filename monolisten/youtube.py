"""YouTube source: download audio with yt-dlp, and pull SponsorBlock segments.

A URL can be a single video or a channel/playlist (then --index picks the video,
0 = newest). Used automatically by fetch.py for youtube.com / youtu.be URLs.
"""
import httpx
import yt_dlp

from . import network
from .common import ADS, RAW, meta_path, slugify, write_json

SB_API = "https://sponsor.ajay.app/api/skipSegments"
SB_KIND = {"sponsor": "sponsor", "selfpromo": "self_promo", "interaction": "self_promo"}


VIDEO_HOSTS = {"youtube": ("youtube.com", "youtu.be"), "rumble": ("rumble.com",)}


def ydl_opts(url: str, **opts) -> dict:
    """yt-dlp options. Rumble blocks plain requests, so Rumble uses yt-dlp's
    Chrome impersonation (curl_cffi)."""
    opts.setdefault("quiet", True)
    if video_site(url) == "rumble":
        from yt_dlp.networking.impersonate import ImpersonateTarget
        opts["impersonate"] = ImpersonateTarget("chrome")
    return opts


def video_site(url: str):
    """'youtube', 'rumble', or None."""
    return next((k for k, hosts in VIDEO_HOSTS.items() if any(h in url for h in hosts)), None)


def is_youtube(url: str) -> bool:
    """Any supported video site (YouTube or Rumble)."""
    return video_site(url) is not None


def _resolve_video(url: str, index: int) -> str:
    """Turn a channel or playlist URL into one video URL."""
    if is_single_video(url):
        return url
    if "/@" in url and not url.rstrip("/").endswith(("/videos", "/streams")):
        url = url.rstrip("/") + "/videos"
    with yt_dlp.YoutubeDL(ydl_opts(url, extract_flat=True, playlistend=index + 1)) as ydl:
        info = ydl.extract_info(url, download=False)
    entries = [e for e in info.get("entries", []) if e]
    if len(entries) <= index:
        raise SystemExit(f"Only {len(entries)} videos found at {url}")
    return entries[index]["url"]


def is_single_video(url: str) -> bool:
    if video_site(url) == "rumble":
        return "rumble.com/v" in url or "/embed/" in url
    return "watch?v=" in url or "youtu.be/" in url or "/shorts/" in url


def fetch_youtube(url: str, index: int = 0) -> str:
    video_url = _resolve_video(url, index)
    with yt_dlp.YoutubeDL(ydl_opts(video_url)) as ydl:
        info = ydl.extract_info(video_url, download=False)
    site = video_site(info.get("webpage_url", video_url)) or "youtube"
    slug = slugify(f"{'yt' if site == 'youtube' else site}-{info.get('channel') or info.get('uploader') or site}-{info.get('title', info['id'])}")
    out = RAW / f"{slug}.mp3"
    if not out.exists():
        network.require()
        print(f"Downloading audio: {info.get('title')} ...")
        opts = {
            "quiet": True, "noprogress": True, "format": "bestaudio/best",
            "outtmpl": str(RAW / f"{slug}.%(ext)s"),
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                "preferredquality": "128"}],
        }
        with yt_dlp.YoutubeDL(ydl_opts(video_url, **opts)) as ydl:
            ydl.download([video_url])
    else:
        print(f"Already downloaded: {out.name}")

    write_json(meta_path(slug), {
        "slug": slug,
        "source": site,
        "video_id": info["id"],
        "show_title": info.get("channel", ""),
        "show_description": "",
        "episode_title": info.get("title", ""),
        "episode_description": (info.get("description") or "")[:5000],
        "published": info.get("upload_date", ""),
        "guid": info["id"],
        "audio_url": video_url,
        "audio_file": out.name,
        "feed_url": url,
    })
    if site == "youtube":  # SponsorBlock only covers YouTube
        fetch_sponsorblock(slug, info["id"])
    return slug


def fetch_sponsorblock(slug: str, video_id: str) -> None:
    """Save crowd-sourced SponsorBlock segments (free; often there for popular videos)."""
    try:
        r = httpx.get(SB_API, params={"videoID": video_id,
                                      "categories": '["sponsor","selfpromo","interaction"]'},
                      timeout=15)
    except httpx.HTTPError as e:
        print(f"SponsorBlock unreachable ({e}); relying on Claude only")
        return
    segs = r.json() if r.status_code == 200 else []  # 404 means no segments submitted
    write_json(ADS / f"{slug}.sponsorblock.json", {"segments": [
        {"start": s["segment"][0], "end": s["segment"][1],
         "kind": SB_KIND.get(s["category"], "sponsor"), "votes": s.get("votes", 0)}
        for s in segs
    ]})
    print(f"SponsorBlock: {len(segs)} segments")
