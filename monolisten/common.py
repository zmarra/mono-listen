"""Shared paths and helpers.

Code lives in iCloud; audio, transcripts and outputs live in DATA_DIR,
which is outside iCloud so large files don't sync.
"""
import json
import os
import re
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_DIR / ".env")
# Once the Whisper model is downloaded, don't ask Hugging Face for updates on every episode.
_hub = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"
if any(_hub.glob("models--*whisper*")):
    os.environ.setdefault("HF_HUB_OFFLINE", "1")

VERSION = (PROJECT_DIR / "VERSION").read_text().strip() if (PROJECT_DIR / "VERSION").exists() else "dev"

DATA_DIR = Path(os.environ.get("MONOLISTEN_DATA", Path.home() / "MonoListen-data"))
RAW = DATA_DIR / "raw"
TRANSCRIPTS = DATA_DIR / "transcripts"
ADS = DATA_DIR / "ads"
CLEAN = DATA_DIR / "clean"
for d in (RAW, TRANSCRIPTS, ADS, CLEAN):
    d.mkdir(parents=True, exist_ok=True)


class keep_awake:
    """Keep the computer from idle-sleeping while an episode is processed."""

    def __enter__(self):
        import subprocess
        import sys
        self._proc = None
        if sys.platform == "darwin":
            self._proc = subprocess.Popen(["caffeinate", "-i"])
        elif sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # CONTINUOUS|SYSTEM
        return self

    def __exit__(self, *exc):
        import sys
        if self._proc:
            self._proc.terminate()
        elif sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        return False


def slugify(text: str, maxlen: int = 80) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return s[:maxlen].rstrip("-") or "episode"


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")


def hms(seconds: float) -> str:
    seconds = max(0, seconds)
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}"


def meta_path(slug: str) -> Path:
    return RAW / f"{slug}.meta.json"


def audio_path(slug: str) -> Path:
    meta = read_json(meta_path(slug))
    return RAW / meta["audio_file"]
