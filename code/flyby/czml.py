"""Prediction (plan dict) -> CZML for CesiumJS.

CZML is Cesium's JSON format for time-dynamic scenes: a list of "packets",
the first one ("document") sets the clock/timeline. Specification:
https://github.com/AnalyticalGraphicsInc/czml-writer/wiki/CZML-Guide

Positions are sampled Earth-fixed (ITRS = Cesium's "FIXED" frame) in meters,
Cesium interpolates in between (Lagrange).
Usage: python -m flyby.czml --plan data/plan.json --out web/flyby.czml
"""
from __future__ import annotations

import argparse
import json
import math
from collections.abc import Iterator
from datetime import datetime

import numpy as np
from skyfield.api import EarthSatellite, load, wgs84
from skyfield.framelib import itrs

ts = load.timescale()

# Colors (RGBA 0-255)
C_ORBIT = [90, 200, 255, 220]
C_TRACK = [255, 210, 40, 230]
C_LINK = [60, 255, 90, 255]
C_STATION = [230, 30, 30, 255]


def _iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _z(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _times(t0: datetime, t1: datetime, step_s: float):
    """Returns (seconds since t0, Skyfield time vector). Shared by all satellites: it remembers the rotation of the Earth."""
    n = int((t1 - t0).total_seconds() // step_s) + 1
    secs = np.arange(n) * step_s
    return secs, ts.from_datetime(t0) + secs / 86400.0


def _sample(sat: EarthSatellite, t):
    """Returns (ECEF orbit in m, ECEF ground point in m)."""
    geo = sat.at(t)
    pos = geo.frame_xyz(itrs).m                  # 3 x n, meters
    sub = wgs84.subpoint_of(geo)                 # foot point on the ellipsoid
    ground = wgs84.latlon(sub.latitude.degrees, sub.longitude.degrees, 5000).itrs_xyz.m  # 5 km above against z-fighting
    return pos, ground


def _flat(secs, xyz) -> list[float]:
    """[t, x, y, z, t, x, y, z, ...] as CZML 'cartesian' expects it (rounded to 1 m)."""
    arr = np.column_stack([secs, np.round(xyz.T)])
    return arr.ravel().tolist()


def czml_packets(plan: dict, step_s: float = 30.0) -> Iterator[dict]:
    """The scene packet by packet. The server writes each one out at once, all together need a lot of memory."""
    t0, t1 = _iso(plan["generated_utc"]), _iso(plan["end_utc"])
    passes = plan["passes"]
    yield {
        "id": "document", "name": "mc-sim", "version": "1.0",
        # Starts at the plan time (now) in real time, 1x. Jumping to a pass is the user's choice (double-click in the list).
        "clock": {"interval": f"{_z(t0)}/{_z(t1)}", "currentTime": _z(t0),
                  "multiplier": 1, "range": "LOOP_STOP", "step": "SYSTEM_CLOCK_MULTIPLIER"},
    }

    site = plan.get("site")
    if site:
        yield {
            "id": "station", "name": "Ground station",
            "description": f"lat {site['lat']:.4f}°, lon {site['lon']:.4f}°",
            "position": {"cartographicDegrees": [site["lon"], site["lat"], site.get("alt_m", 0)]},
            "point": {"pixelSize": 12, "color": {"rgba": C_STATION},
                      "outlineColor": {"rgba": [255, 255, 255, 255]}, "outlineWidth": 2},
            "label": {"text": "Ground station", "font": "13px sans-serif", "pixelOffset": {"cartesian2": [0, 22]},
                      "fillColor": {"rgba": [255, 120, 120, 255]}, "outlineWidth": 3, "style": "FILL_AND_OUTLINE"},
        }

    secs, t = _times(t0, t1, step_s)
    for s in plan["satellites"]:
        sat = EarthSatellite(*s["tle"], s["name"], ts)
        sid = s["norad_id"]
        period_s = 2 * math.pi / sat.model.no_kozai * 60  # no_kozai: rad/min
        pos, ground = _sample(sat, t)
        interval = f"{_z(t0)}/{_z(t1)}"
        yield {
            "id": f"sat-{sid}", "name": s["name"], "availability": interval,
            "description": f"NORAD {sid}<br>Orbital period {period_s / 60:.1f} min",
            "position": {"epoch": _z(t0), "cartesian": _flat(secs, pos), "referenceFrame": "FIXED",
                         "interpolationAlgorithm": "LAGRANGE", "interpolationDegree": 5},
            "point": {"pixelSize": 9, "color": {"rgba": [255, 255, 255, 255]},
                      "outlineColor": {"rgba": C_ORBIT}, "outlineWidth": 2},
            "label": {"text": s["name"], "font": "12px sans-serif", "pixelOffset": {"cartesian2": [14, 0]},
                      "horizontalOrigin": "LEFT", "outlineWidth": 3, "style": "FILL_AND_OUTLINE"},
            # Orbit: half a revolution back and ahead (drawn Earth-fixed)
            "path": {"leadTime": period_s / 2, "trailTime": period_s / 2, "width": 1.5, "resolution": 60,
                     "material": {"solidColor": {"color": {"rgba": C_ORBIT}}}},
        }
        yield {
            "id": f"track-{sid}", "name": f"Ground track {s['name']}", "availability": interval,
            "position": {"epoch": _z(t0), "cartesian": _flat(secs, ground), "referenceFrame": "FIXED",
                         "interpolationAlgorithm": "LAGRANGE", "interpolationDegree": 5},
            "path": {"leadTime": period_s, "trailTime": period_s / 2, "width": 2, "resolution": 60,
                     "material": {"solidColor": {"color": {"rgba": C_TRACK}}}},
        }
        sat_passes = [p for p in passes if p["norad_id"] == sid]
        if site and sat_passes:
            # Contact line station -> satellite, only visible between AOS and LOS
            yield {
                "id": f"link-{sid}", "name": f"Contact {s['name']}",
                "availability": [f"{p['aos']}/{p['los']}" for p in sat_passes],
                "polyline": {"positions": {"references": ["station#position", f"sat-{sid}#position"]},
                             "width": 2, "arcType": "NONE",
                             "material": {"polylineGlow": {"color": {"rgba": C_LINK}, "glowPower": 0.25}}},
            }


def plan_to_czml(plan: dict, step_s: float = 30.0) -> list[dict]:
    """The whole scene as one list."""
    return list(czml_packets(plan, step_s))


def main(argv=None):
    ap = argparse.ArgumentParser(description="plan.json -> CZML")
    ap.add_argument("--plan", default="data/plan.json")
    ap.add_argument("--out", default="web/flyby.czml")
    ap.add_argument("--step", type=float, default=30.0, help="sampling step in s")
    a = ap.parse_args(argv)
    with open(a.plan) as f:
        czml = plan_to_czml(json.load(f), a.step)
    with open(a.out, "w") as f:
        json.dump(czml, f, separators=(",", ":"))
    print(f"CZML written: {a.out} ({len(czml)} packets)")


if __name__ == "__main__":
    main()
