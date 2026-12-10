"""Only use the network when the Mac is on regular Wi-Fi or Ethernet.

A phone's Personal Hotspot costs mobile data, so all downloading and processing
pauses there. Two independent checks; either one pauses work:
  1. macOS marks hotspot connections as "expensive" or "constrained" (Low Data Mode).
     Read with a tiny Swift helper (tools/netcheck.swift), compiled on first use.
  2. iPhone hotspots hand out addresses in 172.20.10.0/28, so a default gateway
     of 172.20.10.1 means a hotspot even if the first check is unavailable.
On Windows, check 1 reads Windows' own "metered connection" flag (set automatically for
many hotspots, or by hand in Wi-Fi settings) and check 2 reads the default route.
Optional: MONOLISTEN_BLOCK_GATEWAYS in .env, a comma-separated list of extra gateway
IPs to treat as metered (for example an Android hotspot's 192.168.43.1).
"""
import json
import logging
import os
import subprocess
import sys
import threading
import time

from .common import DATA_DIR, PROJECT_DIR

log = logging.getLogger("monolisten")

HELPER = DATA_DIR / "bin" / "netcheck"
SOURCE = PROJECT_DIR / "tools" / "netcheck.swift"
HOTSPOT_PREFIXES = ("172.20.10.",)
EXTRA_GATEWAYS = {g.strip() for g in os.environ.get("MONOLISTEN_BLOCK_GATEWAYS", "").split(",") if g.strip()}

_cache = (0.0, True, "")
_refreshing = threading.Lock()


class MeteredNetwork(Exception):
    """Raised to stop a download when the Mac moves onto a hotspot."""


def _ps(script: str) -> str:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=20).stdout.strip()


def _gateway():
    if sys.platform == "win32":
        try:
            gw = _ps("(Get-NetRoute -DestinationPrefix 0.0.0.0/0 -ErrorAction SilentlyContinue | "
                     "Sort-Object RouteMetric | Select-Object -First 1).NextHop")
            return gw or None
        except Exception:
            return None
    try:
        out = subprocess.run(["route", "-n", "get", "default"], capture_output=True,
                             text=True, timeout=5).stdout
    except Exception:
        return None
    for line in out.splitlines():
        if "gateway:" in line:
            return line.split(":", 1)[1].strip()
    return None


def _path_windows():
    script = (
        "$p=[Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,"
        "ContentType=WindowsRuntime]::GetInternetConnectionProfile();"
        "if(-not $p){'none'} else {$c=$p.GetConnectionCost();"
        "'{0}|{1}|{2}' -f $c.NetworkCostType,$c.Roaming,$p.IsWlanConnectionProfile}")
    try:
        out = _ps(script)
    except Exception:
        return None
    if not out:
        return None
    if out == "none":
        return {"satisfied": False}
    cost, roaming, wlan = (out.split("|") + ["", "", ""])[:3]
    return {"satisfied": True,
            "expensive": cost in ("Fixed", "Variable") or roaming == "True",
            "constrained": False,
            "interfaces": ["wifi"] if wlan == "True" else ["wiredEthernet"]}


def _path():
    if sys.platform == "win32":
        return _path_windows()
    if not HELPER.exists() and SOURCE.exists():
        HELPER.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["swiftc", "-O", str(SOURCE), "-o", str(HELPER)],
                       capture_output=True, timeout=300)
    try:
        out = subprocess.run([str(HELPER)], capture_output=True, text=True, timeout=10).stdout
        return json.loads(out)
    except Exception:
        return None


def check():
    """Return (ok, reason). ok is False on hotspots, metered or no network."""
    gw = _gateway()
    if gw is None:
        return False, "no network connection"
    if gw.startswith(HOTSPOT_PREFIXES) or gw in EXTRA_GATEWAYS:
        return False, f"on a phone hotspot (gateway {gw})"
    path = _path()
    if path is None:
        return True, "ok (path check unavailable, gateway looks normal)"
    if not path.get("satisfied"):
        return False, "no network connection"
    if path.get("expensive"):
        return False, "on a metered connection (phone hotspot)"
    if path.get("constrained"):
        return False, "Low Data Mode is on for this network"
    if not set(path.get("interfaces", [])) & {"wifi", "wiredEthernet"}:
        return False, f"not on Wi-Fi or Ethernet ({path.get('interfaces')})"
    return True, "ok"


def allowed(max_age: float = 30) -> bool:
    """Cached check, cheap enough to call inside download loops."""
    global _cache
    t, ok, reason = _cache
    if time.time() - t > max_age:
        new_ok, new_reason = check()
        if new_ok != ok:
            log.info("Network: %s", "back on regular Wi-Fi, resuming" if new_ok
                     else f"pausing downloads, {new_reason}")
        _cache = (time.time(), new_ok, new_reason)
    return _cache[1]


def _refresh() -> None:
    try:
        allowed()
    except Exception:
        log.exception("Network check failed")
    finally:
        _refreshing.release()


def status(max_age: float = 30) -> dict:
    """Last known state, for display only. Never waits: the check can take 10 s or more on
    Windows, so a stale result is refreshed in the background. Anything that downloads
    must use allowed() or require() instead, which do wait for a fresh check."""
    t, ok, reason = _cache
    if time.time() - t > max_age and _refreshing.acquire(blocking=False):
        threading.Thread(target=_refresh, daemon=True).start()
    return {"ok": ok, "reason": reason}


def require() -> None:
    if not allowed():
        raise MeteredNetwork(_cache[2])
