"""Turn Claude's segment ranges into exact cut times, and print them for review.

Usage: python -m monolisten.plan <slug> [--min-confidence 0.8] [--kinds sponsor,promo]
"""
import argparse

from .common import ADS, TRANSCRIPTS, hms, read_json

PAD_BEFORE = 0.4   # seconds of audio cut before the first ad word
PAD_AFTER = 0.6    # seconds cut after the last ad word
DEFAULT_KINDS = ("sponsor", "promo", "requested")
GAP = 3.0          # an untranscribed gap this long next to an ad is treated as part of it
                   # (music beds and jingles often have no transcript text)


def seg_start(seg):
    return seg["words"][0]["s"] if seg.get("words") else seg["start"]


def seg_end(seg):
    return seg["words"][-1]["e"] if seg.get("words") else seg["end"]


def cut_plan(slug: str, min_conf: float = 0.8, kinds=DEFAULT_KINDS):
    """Return (cuts, skipped). cuts is a merged list of dicts with start/end seconds."""
    segs = read_json(TRANSCRIPTS / f"{slug}.json")["segments"]
    by_id = {s["id"]: s for s in segs}
    order = {s["id"]: i for i, s in enumerate(segs)}
    ads = read_json(ADS / f"{slug}.json")["ads"]
    cuts, skipped = [], []
    for a in ads:
        first, last = by_id.get(a["start_segment"]), by_id.get(a["end_segment"])
        if not first or not last or a["end_segment"] < a["start_segment"]:
            skipped.append({**a, "why": "bad segment numbers"})
            continue
        start, end = seg_start(first), seg_end(last)
        i, j = order[first["id"]], order[last["id"]]
        if i > 0 and start - seg_end(segs[i - 1]) >= GAP:
            start = seg_end(segs[i - 1]) + PAD_BEFORE  # swallow the silent lead-in
        if j + 1 < len(segs) and seg_start(segs[j + 1]) - end >= GAP:
            end = seg_start(segs[j + 1]) - PAD_AFTER   # swallow the silent tail
        item = {**a, "start": max(0.0, start - PAD_BEFORE),
                "end": end + PAD_AFTER,
                "first_text": first["text"], "last_text": last["text"]}
        if a.get("listener_keep"):
            skipped.append({**item, "why": "kept per your instructions"})
        elif a["kind"] not in kinds:
            skipped.append({**item, "why": f"kind '{a['kind']}' not cut"})
        elif a["confidence"] < min_conf:
            skipped.append({**item, "why": f"confidence {a['confidence']:.2f} < {min_conf}"})
        else:
            cuts.append(item)
    sb = ADS / f"{slug}.sponsorblock.json"
    if sb.exists():  # crowd-sourced YouTube segments: exact times, trusted as-is
        for s in read_json(sb)["segments"]:
            item = {"kind": s["kind"], "sponsor": "SponsorBlock", "confidence": 1.0,
                    "note": f"{s['votes']} votes", "start": s["start"], "end": s["end"],
                    "first_text": "(SponsorBlock)", "last_text": "(SponsorBlock)"}
            (cuts if s["kind"] in kinds else skipped).append(
                item if s["kind"] in kinds else {**item, "why": f"kind '{s['kind']}' not cut"})
    cuts.sort(key=lambda c: c["start"])
    merged = []
    for c in cuts:
        if merged and c["start"] <= merged[-1]["end"] + 1.0:
            merged[-1]["end"] = max(merged[-1]["end"], c["end"])
            merged[-1]["sponsor"] += f" + {c['sponsor']}"
            merged[-1]["last_text"] = c["last_text"]
        else:
            merged.append(dict(c))
    return merged, skipped


def print_plan(slug, min_conf=0.8, kinds=DEFAULT_KINDS):
    cuts, skipped = cut_plan(slug, min_conf, kinds)
    total = sum(c["end"] - c["start"] for c in cuts)
    print(f"\n{len(cuts)} cuts, {total/60:.1f} min removed\n")
    for i, c in enumerate(cuts, 1):
        print(f"CUT {i}: {hms(c['start'])} to {hms(c['end'])} "
              f"({c['end']-c['start']:.0f}s) {c['kind']}: {c['sponsor']} "
              f"[conf {c['confidence']:.2f}]")
        print(f"   starts: {c['first_text'][:110]}")
        print(f"   ends:   {c['last_text'][:110]}")
    if skipped:
        print(f"\nNot cut ({len(skipped)}):")
        for s in skipped:
            when = f"{hms(s['start'])} " if "start" in s else ""
            print(f"   {when}{s['kind']}: {s['sponsor']} ({s['why']}) {s['note']}")
    return cuts


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("slug")
    ap.add_argument("--min-confidence", type=float, default=0.8)
    ap.add_argument("--kinds", default=",".join(DEFAULT_KINDS))
    a = ap.parse_args()
    print_plan(a.slug, a.min_confidence, tuple(a.kinds.split(",")))
