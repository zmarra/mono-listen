"""Cut the planned ad ranges out with ffmpeg, with short fades at each join.

Usage: python -m monolisten.cut <slug> [--min-confidence 0.8] [--kinds sponsor,promo]
"""
import argparse
import json
import subprocess

from .common import CLEAN, audio_path, read_json, meta_path
from .plan import DEFAULT_KINDS, cut_plan

FADE = 0.08  # seconds


def duration(path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True)
    return float(json.loads(out.stdout)["format"]["duration"])


def keep_intervals(cuts, total):
    keeps, t = [], 0.0
    for c in cuts:
        if c["start"] > t + 0.2:
            keeps.append((t, c["start"]))
        t = max(t, c["end"])
    if total > t + 0.2:
        keeps.append((t, total))
    return keeps


def cut(slug: str, min_conf=0.8, kinds=DEFAULT_KINDS) -> str:
    src = audio_path(slug)
    total = duration(src)
    cuts, _ = cut_plan(slug, min_conf, kinds)
    keeps = keep_intervals(cuts, total)
    out = CLEAN / f"{slug}.mp3"

    parts = []
    for i, (a, b) in enumerate(keeps):
        n = b - a
        f = min(FADE, n / 4)
        fades = []
        if i > 0:
            fades.append(f"afade=t=in:d={f:.3f}")
        if i < len(keeps) - 1:
            fades.append(f"afade=t=out:st={n - f:.3f}:d={f:.3f}")
        chain = ",".join([f"atrim=start={a:.3f}:end={b:.3f}", "asetpts=PTS-STARTPTS", *fades])
        parts.append(f"[0:a]{chain}[k{i}]")
    graph = ";".join(parts) + ";" + "".join(f"[k{i}]" for i in range(len(keeps))) \
        + f"concat=n={len(keeps)}:v=0:a=1[c];[c]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[out]"

    meta = read_json(meta_path(slug))
    proc = subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-i", str(src), "-filter_complex", graph,
        "-map", "[out]", "-c:a", "libmp3lame", "-b:a", "128k",
        "-metadata", f"title={meta['episode_title']} (ad-free)",
        "-metadata", f"artist={meta['show_title']}",
        "-metadata", f"album={meta['show_title']}",
        str(out),
    ], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.strip()[-800:]}")
    new = duration(out)
    print(f"Wrote {out}\n{total/60:.1f} min -> {new/60:.1f} min "
          f"({(total-new)/60:.1f} min removed in {len(cuts)} cuts)")
    return str(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("slug")
    ap.add_argument("--min-confidence", type=float, default=0.8)
    ap.add_argument("--kinds", default=",".join(DEFAULT_KINDS))
    a = ap.parse_args()
    cut(a.slug, a.min_confidence, tuple(a.kinds.split(",")))
