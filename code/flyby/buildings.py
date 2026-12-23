"""Buildings around the observer as a horizon mask: up to which elevation do nearby houses block the view?

Building outlines and heights (only for the computation, nothing is drawn on the map) come from
  1. Overture Maps Buildings (flyby/overture.py: OSM, Microsoft, Google … merged, worldwide; needs pyarrow), else
  2. OpenStreetMap via the Overpass API.
Height per building, in this order (as OSM wiki and Cesium OSM Buildings do it):
  1. `height` (metres, e.g. "12" or "12 m"),
  2. `building:levels` (+ `roof:levels`) × 3 m (Overture: num_floors),
  3. otherwise DEFAULT_HEIGHT_M (about two storeys).
Sources: https://wiki.openstreetmap.org/wiki/Key:height, https://wiki.openstreetmap.org/wiki/Key:building:levels,
         Overpass API: https://wiki.openstreetmap.org/wiki/Overpass_API

The public Overpass instance is meant for light use, so results are cached per place in data/buildings/ for 30 days
and fetched only on request (observer placed, "buildings" switched on). The public demo starts with it off.

The mask: for each azimuth (1° bins, 0 = north, clockwise) the highest elevation angle of a building edge, seen
from eye height above the ground. Ground is taken as flat around the observer (fine within a few hundred metres).

Where the observer stands (spot): "ground" (eye 1.7 m; a building the pin lies in does not count), or in their own
building, which is the building the pin lies in or the nearest one within HOME_NEAR_M (a balcony sticks out):
  "window"  eye at floor × 3 m + 1.7 m (floor 0 = ground floor; basements are not counted, heights are above ground), the own building is left out, and only a fan of ±45° around the outward
            direction of the nearest wall is open,
  "balcony" the same with a half sky (±90°),
  "roof"    eye 1.7 m above the own roof, all round.
The own building's height gives an estimate of its storeys (height / 3 m), offered as the choice of floor.
"""
from __future__ import annotations

import json
import math
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .tle import DATA_DIR

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
USER_AGENT = "McSim/0.1 (satellite pass prediction, horizon mask)"
RADIUS_M = 300                 # buildings within this distance of the observer
DEFAULT_HEIGHT_M = 6.0         # no height and no levels in OSM: about two storeys
LEVEL_M = 3.0                  # metres per storey
EYE_M = 1.7                    # eye height above the ground (or above the floor of a storey / the roof)
HOME_NEAR_M = 4.0              # own building: the one the pin lies in, else the nearest within this distance
SPOTS = {"ground": None, "window": 45.0, "balcony": 90.0, "roof": None}   # half width of the open fan in degrees
CACHE_DIR = DATA_DIR / "buildings"
CACHE_S = 30 * 86400
M_PER_DEG_LAT = 111_320.0


def building_height(tags: dict) -> float:
    """Height in metres from OSM tags (see module docstring)."""
    h = tags.get("height")
    if h:
        m = re.match(r"^\s*([0-9]+(?:[.,][0-9]+)?)\s*(m|meters?|metres?)?\s*$", h)
        if m:
            return float(m.group(1).replace(",", "."))
    try:
        levels = float(tags.get("building:levels", "")) + float(tags.get("roof:levels", "0") or 0)
        if levels > 0:
            return levels * LEVEL_M
    except ValueError:
        pass
    return DEFAULT_HEIGHT_M


def _cache_file(lat: float, lon: float) -> Path:
    return CACHE_DIR / f"{lat:.3f}_{lon:.3f}.json"           # ~100 m grid: nearby observers share the cache


def _height_overture(height, floors) -> float:
    if height:
        return float(height)
    return floors * LEVEL_M if floors else DEFAULT_HEIGHT_M


class BuildingsError(Exception):
    """No source delivered buildings; the message names the reason of each source (shown in the web page)."""


def reason(e: Exception) -> str:
    """Short, readable reason why a source failed (for the status line of the web page)."""
    if isinstance(e, ImportError) and "pyarrow" in str(e):
        return "pyarrow missing (pip install -r requirements.txt)"
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code}"
    if isinstance(e, (TimeoutError, socket.timeout)) or "timed out" in str(e):
        return "timeout"
    if isinstance(e, urllib.error.URLError):
        return f"no connection ({type(e.reason).__name__ if isinstance(e.reason, Exception) else e.reason})"
    return type(e).__name__


def fetch(lat: float, lon: float) -> tuple[list[dict], str]:
    """Buildings around (lat, lon) as [{"h": metres, "pts": [[lat, lon], ...]}] and the source name.
    From the cache, otherwise Overture, otherwise Overpass. Raises BuildingsError with both reasons if neither works.
    An empty result is not cached (it may come from a passing fault, and would hide the houses for 30 days)."""
    f = _cache_file(lat, lon)
    if f.exists() and time.time() - f.stat().st_mtime < CACHE_S:
        d = json.loads(f.read_text())
        b, src = (d["buildings"], d["source"]) if isinstance(d, dict) else (d, "OpenStreetMap")
        if b:
            return b, src
    try:
        from . import overture
        out, src = overture.fetch(lat, lon, RADIUS_M, _height_overture), "Overture Maps"
    except Exception as e:                    # no pyarrow, S3 not reachable …: Overpass
        why = reason(e)
        print(f"[buildings] Overture not available ({type(e).__name__}: {e}), asking Overpass")
        try:
            out, src = _overpass(lat, lon), f"OpenStreetMap; Overture: {why}"
        except Exception as e2:
            print(f"[buildings] Overpass not available ({type(e2).__name__}: {e2})")
            raise BuildingsError(f"Overture: {why} · Overpass: {reason(e2)}") from e2
    if out:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"source": src, "buildings": out}, separators=(",", ":")))
    return out, src


def pyarrow_missing() -> bool:
    """True if the Overture reader cannot work here (checked at server start)."""
    try:
        import pyarrow.parquet  # noqa: F401
        return False
    except ImportError:
        return True


def _overpass(lat: float, lon: float) -> list[dict]:
    # Overpass QL: all ways tagged building within RADIUS_M, with their node coordinates (out geom)
    q = f'[out:json][timeout:20];way["building"](around:{RADIUS_M},{lat:.5f},{lon:.5f});out tags geom;'
    req = urllib.request.Request(OVERPASS_URL, data=urllib.parse.urlencode({"data": q}).encode(),
                                 headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=25) as r:
        data = json.load(r)
    return [{"h": round(building_height(e.get("tags", {})), 1),
             "pts": [[round(g["lat"], 7), round(g["lon"], 7)] for g in e["geometry"]]}
            for e in data.get("elements", []) if e.get("type") == "way" and len(e.get("geometry", [])) >= 3]


def _local(lat0: float, lon0: float, lat: float, lon: float) -> tuple[float, float]:
    """East/north offset in metres (flat Earth around the observer)."""
    return ((lon - lon0) * M_PER_DEG_LAT * math.cos(math.radians(lat0)), (lat - lat0) * M_PER_DEG_LAT)


def _inside(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    """Point in polygon (ray casting)."""
    inside = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def mask_from_edges(edges, mask: list[float] | None = None) -> list[float]:
    """Horizon mask from wall/roof edges in the observer's frame: (x1, y1, r1, x2, y2, r2) with x east, y north
    in metres and r = height above the observer's eye. Each 1° azimuth bin keeps the highest elevation where the
    ray from the observer crosses an edge (height interpolated along the edge)."""
    mask = mask or [0.0] * 360
    for x1, y1, r1, x2, y2, r2 in edges:
        if r1 <= 0 and r2 <= 0:
            continue
        a1 = math.degrees(math.atan2(x1, y1)) % 360
        a2 = math.degrees(math.atan2(x2, y2)) % 360
        span = (a2 - a1 + 540) % 360 - 180                      # shorter way round, signed
        lo_ = a1 if span >= 0 else a2
        ex, ey = x2 - x1, y2 - y1
        for k in range(int(math.floor(lo_)), int(math.floor(lo_ + abs(span))) + 1):
            az = math.radians(k % 360 + 0.5)                    # centre of the bin
            dx, dy = math.sin(az), math.cos(az)
            # intersection of the ray t·(dx, dy) with the edge p1 + s·(p2 - p1)
            den = dx * ey - dy * ex
            if abs(den) < 1e-12:
                continue
            t = (x1 * ey - y1 * ex) / den
            s = (x1 * dy - y1 * dx) / den
            if t <= 0.5 or not -1e-9 <= s <= 1 + 1e-9:
                continue
            el = math.degrees(math.atan2(r1 + s * (r2 - r1), t))
            if el > mask[k % 360]:
                mask[k % 360] = el
    return [round(m, 1) for m in mask]


def horizon_mask(buildings: list[dict], lat: float, lon: float, eye_m: float = EYE_M) -> list[float]:
    """Highest blocked elevation in degrees for each 1° azimuth bin (index = azimuth), flat roofs at height h."""
    edges = []
    for b in buildings:
        poly = [_local(lat, lon, la, lo) for la, lo in b["pts"]]
        if poly[0] == poly[-1]:
            poly = poly[:-1]
        if len(poly) < 3 or _inside(0.0, 0.0, poly):           # the observer's own building does not count
            continue
        rise = b["h"] - eye_m
        edges += [(x1, y1, rise, x2, y2, rise) for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1])]
    return mask_from_edges(edges)


def _seg_closest(x1, y1, x2, y2):
    """Point of the segment (x1, y1)-(x2, y2) closest to the origin."""
    ex, ey = x2 - x1, y2 - y1
    L = ex * ex + ey * ey
    t = 0.0 if L == 0 else max(0.0, min(1.0, -(x1 * ex + y1 * ey) / L))
    return x1 + t * ex, y1 + t * ey


def wall_view(poly: list[tuple[float, float]]) -> tuple[float, float]:
    """Nearest wall of a footprint (local metres, observer at the origin): distance in m and the azimuth in degrees
    of the view out through it (inside: towards the wall; outside, e.g. on a balcony: away from the wall)."""
    best = None
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        cx, cy = _seg_closest(x1, y1, x2, y2)
        d = math.hypot(cx, cy)
        if best is None or d < best[0]:
            best = (d, cx, cy, x1, y1, x2, y2)
    d, cx, cy, x1, y1, x2, y2 = best
    if d < 0.05:                                         # right on the wall: its normal, pointing away from the inside
        nx, ny = y2 - y1, -(x2 - x1)
        mx, my = (x1 + x2) / 2 + nx * 1e-3, (y1 + y2) / 2 + ny * 1e-3
        if _inside(mx, my, poly):
            nx, ny = -nx, -ny
        return d, math.degrees(math.atan2(nx, ny)) % 360
    az = math.degrees(math.atan2(cx, cy)) % 360
    return d, az if _inside(0.0, 0.0, poly) else (az + 180) % 360


def find_home(polys: list[list[tuple[float, float]]], near_m: float = HOME_NEAR_M) -> int | None:
    """Index of the observer's own building: the footprint the origin lies in, else the nearest within near_m."""
    best, best_d = None, near_m
    for i, poly in enumerate(polys):
        if len(poly) < 3:
            continue
        if _inside(0.0, 0.0, poly):
            return i
        d = min(math.hypot(*_seg_closest(x1, y1, x2, y2)) for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]))
        if d <= best_d:
            best, best_d = i, d
    return best


def storeys(h: float) -> int:
    """Rough number of storeys from a building height."""
    return max(1, round(h / LEVEL_M))


def eye_height(spot: str, floor: int, home_h: float | None) -> float:
    """Eye height above the ground in m for the spot; floor 0 = ground floor."""
    if spot == "roof" and home_h:
        return home_h + EYE_M
    if spot in ("window", "balcony"):
        return max(0, floor) * LEVEL_M + EYE_M
    return EYE_M


def apply_fan(mask: list[float], view_az: float, half: float) -> list[float]:
    """Close every azimuth outside view_az ± half (the own walls are in the way there)."""
    return [m if abs((k + 0.5 - view_az + 180) % 360 - 180) <= half else 90.0 for k, m in enumerate(mask)]


def mask_for(lat: float, lon: float, alt_m: float = 0.0, spot: str = "ground", floor: int = 0
             ) -> tuple[list[float], int, str, dict | None]:
    """Horizon mask, number of buildings, source and the own building around (lat, lon) for the observer's spot
    (see the module text). alt_m does not matter: heights are above ground.
    The own building comes back as {"h": height m, "floors": estimate, "spot", "floor", "eye_m", "view_az"} or None."""
    spot = spot if spot in SPOTS else "ground"
    b, src = fetch(lat, lon)
    polys = []
    for x in b:
        poly = [_local(lat, lon, la, lo) for la, lo in x["pts"]]
        polys.append(poly[:-1] if poly and poly[0] == poly[-1] else poly)
    if spot == "ground":                                 # only a building the pin lies in is "own"
        home = next((i for i, p in enumerate(polys) if len(p) >= 3 and _inside(0.0, 0.0, p)), None)
    else:
        home = find_home(polys)
    home_h = b[home]["h"] if home is not None else None
    eye = eye_height(spot, floor, home_h)
    edges = []
    for i, (x, poly) in enumerate(zip(b, polys)):
        if i == home or len(poly) < 3:
            continue
        rise = x["h"] - eye
        edges += [(x1, y1, rise, x2, y2, rise) for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1])]
    mask = mask_from_edges(edges)
    info = None
    if home is not None:
        info = {"h": home_h, "floors": storeys(home_h), "spot": spot, "floor": floor, "eye_m": round(eye, 1), "view_az": None}
        if SPOTS[spot]:
            _, view = wall_view(polys[home])
            mask = apply_fan(mask, view, SPOTS[spot])
            info["view_az"] = round(view)
    return mask, len(b), src, info
