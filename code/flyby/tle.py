"""Load TLE/GP data from CelesTrak, with a local cache.

CelesTrak asks not to query data more often than necessary (updates about every 2 h),
so every group is cached in data/ and only reloaded after MAX_AGE.
Docs: https://celestrak.org/NORAD/documentation/gp-data-formats.php
"""
from __future__ import annotations

import time
import urllib.error
import urllib.request
from pathlib import Path

from skyfield.api import EarthSatellite, load

GP_URL = "https://celestrak.org/NORAD/elements/gp.php?{query}&FORMAT=tle"
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MAX_AGE_S = 2 * 3600          # 2 hours: this is how often CelesTrak updates the data
PAUSE_FILE = DATA_DIR / ".celestrak_pause"
PAUSE_HTTP_S = 3600           # after an error response (403, 404, 50x …) do not ask again for 1 h
PAUSE_NET_S = 600             # after a timeout/connection error do not ask again for 10 min
BUDGET_N, BUDGET_S = 30, 600  # at most 30 new CelesTrak queries per 10 min, whatever visitors ask for
                              # (one favorites request can name 25 satellites)
_recent: list[float] = []     # times of the last queries

_ts = load.timescale()


def _paused_until() -> float:
    try:
        return float(PAUSE_FILE.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def _pause(seconds: float, why: str):
    PAUSE_FILE.parent.mkdir(parents=True, exist_ok=True)
    PAUSE_FILE.write_text(f"{time.time() + seconds} {why}\n")


def _fetch(query: str, cache: Path) -> Path:
    """Loads `query` (e.g. GROUP=stations or CATNR=25544) into `cache` if it is too old.

    Follows the CelesTrak usage rules (https://celestrak.org/usage-policy.php):
    stop at once on any response other than HTTP 200, never retry in a loop. Otherwise your own
    IP address ends up in CelesTrak's firewall. After an error all queries pause for a while
    (file data/.celestrak_pause, also valid after a restart). An existing old cache is used then.
    """
    if cache.exists() and time.time() - cache.stat().st_mtime < MAX_AGE_S:
        return cache
    until = _paused_until()
    now = time.time()
    _recent[:] = [t for t in _recent if now - t < BUDGET_S]
    if now < until:
        err = f"CelesTrak queries paused until {time.strftime('%H:%M', time.gmtime(until))} UTC (after an error)"
    elif len(_recent) >= BUDGET_N:
        err = f"more than {BUDGET_N} CelesTrak queries in {BUDGET_S // 60} min, try again later"
    else:
        _recent.append(now)
        cache.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(GP_URL.format(query=query), headers={"User-Agent": "mc-sim/0.1"})
        err = None
        for attempt in range(2):            # at most 1 retry, and only on a dropped connection
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    body = r.read().decode()
                if "No GP data found" in body or not body.strip():
                    cache.write_text("")      # remember "unknown" for MAX_AGE_S, do not ask again
                    raise ValueError(f"CelesTrak does not know '{query}'")
                cache.write_text(body)
                return cache
            except urllib.error.HTTPError as e:      # CelesTrak says no: stop at once
                _pause(PAUSE_HTTP_S, f"HTTP {e.code}")
                err = f"CelesTrak answered with HTTP {e.code}, pausing for 1 h"
                break
            except ConnectionResetError as e:
                err = f"CelesTrak not reachable ({e})"
                time.sleep(3)
            except OSError as e:                      # timeout, DNS, no network
                err = f"CelesTrak not reachable ({e})"
                break
        if not err.startswith("CelesTrak answered"):
            _pause(PAUSE_NET_S, "network error")
            err += ", pausing for 10 min"
    if cache.exists():                       # old data is better than none
        age_h = (time.time() - cache.stat().st_mtime) / 3600
        print(f"[tle] Warning: {err}. Using cache {cache.name} ({age_h:.1f} h old)")
        return cache
    raise RuntimeError(f"{err}. No stored data yet for {query}")


def parse_tle_file(path: Path) -> list[EarthSatellite]:
    """3-line TLE file (name, line 1, line 2) -> list of Skyfield satellites."""
    lines = [l.rstrip() for l in path.read_text().splitlines() if l.strip()]
    sats = []
    for i in range(0, len(lines) - 2, 3):
        name, l1, l2 = lines[i], lines[i + 1], lines[i + 2]
        if l1.startswith("1 ") and l2.startswith("2 "):
            sat = EarthSatellite(l1, l2, name.strip(), _ts)
            sat.tle_lines = (l1, l2)  # keep the original lines (for plan.json)
            sats.append(sat)
    return sats


def load_group(group: str) -> list[EarthSatellite]:
    """CelesTrak group, e.g. 'stations', 'visual', 'amateur', 'weather', 'noaa'."""
    return parse_tle_file(_fetch(f"GROUP={group}", DATA_DIR / f"group_{group}.tle"))


def _from_group_cache(norad: int) -> EarthSatellite | None:
    """The satellite from an already downloaded, still fresh group (data/group_*.tle). Saves a CelesTrak query,
    e.g. for favorites that were starred in a group's pass list."""
    for f in sorted(DATA_DIR.glob("group_*.tle")):
        if time.time() - f.stat().st_mtime >= MAX_AGE_S:
            continue
        lines = [l.rstrip() for l in f.read_text().splitlines() if l.strip()]
        for i in range(0, len(lines) - 2, 3):
            l1 = lines[i + 1]
            if l1.startswith("1 ") and l1[2:7].strip().isdigit() and int(l1[2:7]) == norad:
                sat = EarthSatellite(l1, lines[i + 2], lines[i].strip(), _ts)
                sat.tle_lines = (l1, lines[i + 2])
                return sat
    return None


def load_satellite(ident: str) -> EarthSatellite:
    """Single satellite by NORAD catalog number (e.g. '25544') or name ('ISS (ZARYA)')."""
    if ident.isdigit():
        cache = DATA_DIR / f"catnr_{ident}.tle"
        fresh = cache.exists() and time.time() - cache.stat().st_mtime < MAX_AGE_S
        if not fresh and (sat := _from_group_cache(int(ident))):
            return sat
        sats = parse_tle_file(_fetch(f"CATNR={ident}", cache))
    else:
        safe = "".join(c if c.isalnum() else "_" for c in ident)
        sats = parse_tle_file(_fetch(f"NAME={urllib.request.quote(ident)}",
                                     DATA_DIR / f"name_{safe}.tle"))
    if not sats:
        raise ValueError(f"No satellite found for '{ident}'")
    return sats[0]
