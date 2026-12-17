"""The server computer's health and the files it keeps, for the owner's control panel.

Standard library only (ctypes on Windows), so deploying needs no new packages.
"""
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from .common import ADS, CLEAN, DATA_DIR, RAW, TRANSCRIPTS

STARTED = time.time()

# Folders the panel may list. Name -> (path, label).
FOLDERS = {
    "clean": (CLEAN, "Ad-free audio"),
    "raw": (RAW, "Original downloads"),
    "transcripts": (TRANSCRIPTS, "Transcripts"),
    "ads": (ADS, "Ad times"),
}
TEXT_EXT = {".json", ".txt", ".srt", ".vtt", ".md", ".log"}
TEXT_MAX = 3_000_000  # bytes the panel will open for editing


def _win_battery():
    import ctypes

    class SPS(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
    s = SPS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        return None
    if s.BatteryFlag == 128:  # no battery
        return None
    return {"percent": None if s.BatteryLifePercent == 255 else s.BatteryLifePercent,
            "plugged": s.ACLineStatus == 1,
            "charging": bool(s.BatteryFlag & 8)}


def _mac_battery():
    try:
        out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return None
    import re
    m = re.search(r"(\d+)%;\s*([a-zA-Z ]+);", out)
    if not m:
        return None
    return {"percent": int(m.group(1)), "plugged": "AC Power" in out,
            "charging": m.group(2).strip() == "charging"}


def _win_memory():
    import ctypes

    class MS(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = MS()
    m.dwLength = ctypes.sizeof(MS)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return {"total": m.ullTotalPhys, "used": m.ullTotalPhys - m.ullAvailPhys}


def _win_cpu(sample: float = 0.3):
    import ctypes
    from ctypes import wintypes

    def times():
        i, k, u = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u))
        f = lambda t: (t.dwHighDateTime << 32) | t.dwLowDateTime
        return f(i), f(k), f(u)
    i1, k1, u1 = times()
    time.sleep(sample)
    i2, k2, u2 = times()
    total = (k2 - k1) + (u2 - u1)  # kernel time includes idle
    return round(100 * (total - (i2 - i1)) / total, 1) if total else None


def _win_uptime():
    import ctypes
    ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    return ctypes.windll.kernel32.GetTickCount64() / 1000


def _gpu():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
             "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip().splitlines()
    except Exception:
        return None
    if not out:
        return None
    name, util, used, total, temp = [x.strip() for x in out[0].split(",")]
    num = lambda v: float(v) if v.replace(".", "", 1).isdigit() else None
    return {"name": name, "util": num(util), "mem_used_mb": num(used), "mem_total_mb": num(total),
            "temp_c": num(temp)}


def _safe(fn):
    try:
        return fn()
    except Exception:
        return None


def status() -> dict:
    """Health of the computer the server runs on. Any part that can't be read is null."""
    win = sys.platform == "win32"
    disk = _safe(lambda: shutil.disk_usage(DATA_DIR))
    return {
        "host": socket.gethostname(),
        "os": f"{platform.system()} {platform.release()}",
        "uptime_s": _safe(_win_uptime) if win else None,
        "server_uptime_s": time.time() - STARTED,
        "battery": _safe(_win_battery) if win else _safe(_mac_battery) if sys.platform == "darwin" else None,
        "cpu_percent": _safe(_win_cpu) if win else None,
        "cpus": os.cpu_count(),
        "memory": _safe(_win_memory) if win else None,
        "disk": {"total": disk.total, "free": disk.free} if disk else None,
        "gpu": _safe(_gpu),
        "folders": {k: _folder_size(p) | {"label": label} for k, (p, label) in FOLDERS.items()},
    }


def _folder_size(p: Path) -> dict:
    n = size = 0
    for f in p.iterdir():
        if f.is_file():
            n += 1
            size += f.stat().st_size
    return {"files": n, "bytes": size}


def resolve(folder: str, name: str) -> Path:
    """A file inside one of FOLDERS, refusing anything that points elsewhere."""
    if folder not in FOLDERS:
        raise ValueError("Unknown folder")
    base = FOLDERS[folder][0]
    if not name or name != Path(name).name or name in (".", ".."):
        raise ValueError("Bad file name")
    p = base / name
    if p.resolve().parent != base.resolve():
        raise ValueError("Bad file name")
    return p


def list_files(folder: str, episodes: list) -> list:
    """Files in a folder, newest first, each matched to its episode by slug when possible."""
    base = FOLDERS[folder][0]
    by_slug = {e["slug"]: e for e in episodes if e["slug"]}
    out = []
    for f in base.iterdir():
        if not f.is_file():
            continue
        st = f.stat()
        slug = f.name.split(".", 1)[0]
        ep = by_slug.get(slug)
        out.append({"name": f.name, "bytes": st.st_size, "modified": st.st_mtime,
                    "text": f.suffix.lower() in TEXT_EXT and st.st_size <= TEXT_MAX,
                    "audio": f.suffix.lower() in (".mp3", ".m4a", ".mp4", ".webm", ".opus", ".ogg", ".wav"),
                    "episode": ep["title"] if ep else None, "show": ep["show"] if ep else None,
                    "episode_id": ep["id"] if ep else None,
                    "requested_by": ep.get("requested_by") if ep else None,
                    "shared_with": ep.get("shared_with") if ep else None})
    out.sort(key=lambda r: r["modified"], reverse=True)
    return out
