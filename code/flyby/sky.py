"""Planets as seen from the Earth's center (Skyfield + JPL ephemeris DE421).

For the map: one unit vector per planet in the ICRF (the inertial frame Cesium's Moon and Sun use), the distance
and the brightness. The browser puts a marker in that direction; the true distance is only shown as text.

The ephemeris de421.bsp (17 MB, 1900 to 2050) is downloaded once from JPL into data/ on the first request.
Skyfield reads it memory-mapped, so it takes almost no RAM on the Pi.
Skyfield planets: https://rhodesmill.org/skyfield/planets.html
"""
from __future__ import annotations

import threading

from skyfield.api import Loader

from .tle import DATA_DIR

EPHEMERIS = "de421.bsp"
# Name, target in DE421 (the outer planets only as barycenters of their moon systems, < 0.001° apart from Earth)
PLANETS = [
    ("Mercury", "mercury"), ("Venus", "venus"), ("Mars", "mars barycenter"),
    ("Jupiter", "jupiter barycenter"), ("Saturn", "saturn barycenter"),
    ("Uranus", "uranus barycenter"), ("Neptune", "neptune barycenter"),
]
AU_KM = 149_597_870.7

_load = Loader(str(DATA_DIR), verbose=False)
_ts = _load.timescale(builtin=True)
_eph = None
_lock = threading.Lock()


def ephemeris():
    """DE421, loaded (and downloaded the first time) only when the planets are needed."""
    global _eph
    with _lock:
        if _eph is None:
            DATA_DIR.mkdir(exist_ok=True)
            _eph = _load(EPHEMERIS)
        return _eph


def planets(unix_s: float) -> dict:
    """Direction (ICRF unit vector), distance and visual magnitude of the 7 other planets, from the Earth's center."""
    from skyfield.magnitudelib import planetary_magnitude
    eph = ephemeris()
    t = _ts.from_datetime(_utc(unix_s))
    earth = eph["earth"].at(t)
    out = []
    for name, key in PLANETS:
        ast = earth.observe(eph[key])          # astrometric: light time included, ICRF axes
        x, y, z = ast.position.km
        d = (x * x + y * y + z * z) ** 0.5
        try:
            mag = round(float(planetary_magnitude(ast)), 1)
        except Exception:                      # not every geometry is covered by the magnitude formulas
            mag = None
        out.append({"name": name, "dir": [round(x / d, 6), round(y / d, 6), round(z / d, 6)], "au": round(d / AU_KM, 3), "mag": mag})
    return {"t": unix_s, "frame": "ICRF", "ephemeris": EPHEMERIS, "planets": out}


def _utc(unix_s: float):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(unix_s, tz=timezone.utc)
