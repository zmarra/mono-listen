"""Transcribe an episode locally with mlx-whisper (word timestamps).

Usage: python -m monolisten.transcribe <slug>
"""
import argparse
import time

import mlx_whisper

from .common import TRANSCRIPTS, audio_path, write_json

MODEL = "mlx-community/whisper-large-v3-turbo"


def transcribe(slug: str, force: bool = False) -> None:
    out = TRANSCRIPTS / f"{slug}.json"
    if out.exists() and not force:
        print(f"Transcript exists: {out.name}")
        return
    t0 = time.time()
    result = mlx_whisper.transcribe(
        str(audio_path(slug)), path_or_hf_repo=MODEL, word_timestamps=True,
        condition_on_previous_text=False,  # reduces runaway repetition on long audio
    )
    segments = [
        {
            "id": i,
            "start": round(s["start"], 2),
            "end": round(s["end"], 2),
            "text": s["text"].strip(),
            "words": [{"w": w["word"], "s": round(w["start"], 2), "e": round(w["end"], 2)}
                      for w in s.get("words", [])],
        }
        for i, s in enumerate(result["segments"])
    ]
    write_json(out, {"model": MODEL, "language": result.get("language"),
                     "seconds_to_transcribe": round(time.time() - t0, 1),
                     "segments": segments})
    dur = segments[-1]["end"] if segments else 0
    print(f"Transcribed {dur/60:.1f} min of audio in {(time.time()-t0)/60:.1f} min, "
          f"{len(segments)} segments")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("slug")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    transcribe(a.slug, a.force)
