"""Transcribe an episode locally with Whisper large-v3-turbo (word timestamps).

On a Mac this uses mlx-whisper (Apple Silicon GPU). On Windows it uses
faster-whisper on the NVIDIA GPU (CUDA), falling back to the CPU if there's no GPU.

Usage: python -m monolisten.transcribe <slug>
"""
import argparse
import sys
import time

from .common import TRANSCRIPTS, audio_path, write_json

if sys.platform == "darwin":
    MODEL = "mlx-community/whisper-large-v3-turbo"
else:
    MODEL = "large-v3-turbo"

_fw_model = None


def _add_cuda_dlls() -> None:
    """On Windows, let CTranslate2 find the CUDA/cuDNN DLLs installed by the nvidia-* wheels."""
    import os
    import site
    for sp in site.getsitepackages():
        nv = os.path.join(sp, "nvidia")
        if os.path.isdir(nv):
            for lib in os.listdir(nv):
                b = os.path.join(nv, lib, "bin")
                if os.path.isdir(b):
                    os.add_dll_directory(b)
                    os.environ["PATH"] = b + os.pathsep + os.environ.get("PATH", "")


def _run_whisper(path: str) -> dict:
    """Returns {"language", "segments": [{start, end, text, words: [{word, start, end}]}]}."""
    if sys.platform == "darwin":
        import mlx_whisper
        return mlx_whisper.transcribe(path, path_or_hf_repo=MODEL, word_timestamps=True,
                                      condition_on_previous_text=False)
    global _fw_model
    _add_cuda_dlls()
    from faster_whisper import WhisperModel
    if _fw_model is None:  # load once per server run; the GPU keeps it warm
        import logging
        log = logging.getLogger("monolisten")
        try:
            _fw_model = WhisperModel(MODEL, device="cuda", compute_type="float16")
            log.info("Whisper loaded on the GPU")
        except Exception as e:
            log.warning("Whisper GPU load failed (%s); using the CPU, which is much slower", e)
            _fw_model = WhisperModel(MODEL, device="cpu", compute_type="int8")
    # Decode with ffmpeg ourselves (16 kHz mono float), so we don't depend on PyAV versions.
    import subprocess
    import numpy as np
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1",
                          "-ar", "16000", "-"], capture_output=True, check=True).stdout
    audio = np.frombuffer(pcm, dtype=np.float32)
    segs, info = _fw_model.transcribe(audio, word_timestamps=True,
                                      condition_on_previous_text=False, beam_size=1)
    out = []
    for s in segs:
        out.append({"start": s.start, "end": s.end, "text": s.text,
                    "words": [{"word": w.word, "start": w.start, "end": w.end} for w in (s.words or [])]})
    return {"language": info.language, "segments": out}


def transcribe(slug: str, force: bool = False) -> None:
    out = TRANSCRIPTS / f"{slug}.json"
    if out.exists() and not force:
        print(f"Transcript exists: {out.name}")
        return
    t0 = time.time()
    result = _run_whisper(str(audio_path(slug)))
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
    msg = (f"Transcribed {dur/60:.1f} min of audio in {(time.time()-t0)/60:.1f} min, "
           f"{len(segments)} segments")
    print(msg)
    import logging
    logging.getLogger("monolisten").info(msg)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("slug")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    transcribe(a.slug, a.force)
