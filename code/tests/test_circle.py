"""Test of what spectators may know about the ground station (CircleGeometry in flyby/sat_sim.py), without network.

Checks for several satellites, stations and circles: contact for spectators only while the station has contact, the same for
every station in the circle, little is cut off, passes, jump target, burns, and what status() and passes() hand out.
Usage: python tests/test_circle.py
"""
import json
import math
import random
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flyby.sat_sim import CircleGeometry, Geometry, SatSim  # noqa: E402

ISS = ["ISS (ZARYA)", "1 25544U 98067A   24001.50000000  .00016717  00000-0  10270-3 0  9002",
       "2 25544  51.6400 208.9163 0006317  69.9862 290.2025 15.49560000000010"]
results = []


def check(label, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'OK ' if ok else 'FAIL'}] {label}{': ' + str(detail) if detail != '' else ''}")


def fix(line):                                     # checksum of a TLE line
    s = line[:68]
    return s + str(sum(int(c) if c.isdigit() else (c == "-") for c in s) % 10)


def offset(lat, lon, d_km, b):
    d, la = d_km / 6371.0, math.radians(lat)
    la2 = math.asin(math.sin(la) * math.cos(d) + math.cos(la) * math.sin(d) * math.cos(b))
    lo2 = math.radians(lon) + math.atan2(math.sin(b) * math.sin(d) * math.cos(la), math.cos(d) - math.sin(la) * math.sin(la2))
    return math.degrees(la2), (math.degrees(lo2) + 180) % 360 - 180


def main():
    random.seed(4)
    tle = [ISS[0], fix(ISS[1]), fix(ISS[2])]
    t0 = 1704110400.0                              # 2024-01-01 12:00 UTC, the epoch of the TLE
    outside = passes = lost = 0
    cuts = []
    # station, minimum elevation (also near the pole-most ground track and across the date line)
    for lat, lon, min_el in [(48.137, 11.575, 10), (48.137, 11.575, 0), (-33.9, 18.4, 25), (0.1, 179.95, 10), (59.0, 10.7, 5)]:
        for _ in range(3):
            c = offset(lat, lon, 25 * math.sqrt(random.random()), random.random() * 2 * math.pi)
            geo = Geometry(tle, lat, lon, random.choice((0, 0, 2900)), min_el)
            pub = CircleGeometry(geo, *c, 25)
            for p in geo.passes(t0, 6, 48):
                u = np.arange(p["aos"] - 30, p["los"] + 30, 0.5)
                own, all_ = geo.contact_margin(u) >= 0, pub.contact_margin(u) >= 0
                outside += int((all_ & ~own).sum())
                passes += 1
                if all_.any():
                    i, j = np.nonzero(own)[0], np.nonzero(all_)[0]
                    cuts += [(j[0] - i[0]) / 2, (i[-1] - j[-1]) / 2]
                else:
                    lost += 1
    check("Spectators never see contact without contact at the station", outside == 0, f"{passes} passes")
    check("Little is cut off at each end", np.mean(cuts) < 15, f"mean {np.mean(cuts):.1f} s, at most {max(cuts):.0f} s, "
          f"{lost} low passes hidden completely")

    sim = SatSim(tc_port=0, tm_port=9, yamcs_url="http://127.0.0.1:9", log=lambda m: logs.append(m))
    logs, lat, lon = [], 48.1371, 11.5754
    c = offset(lat, lon, 20, 1.0)
    sim.load_scenario(tle, lat, lon, 519, 10, t=t0, circle=dict(lat=c[0], lon=c[1], radius_km=25))
    t = time.monotonic()
    ps = sim.passes(100, 48)
    dt = time.monotonic() - t
    check("Pass list for spectators inside the real passes", len(ps["public"]) >= len(ps["passes"]) - 2 and all(
        any(o["aos"] <= p["aos"] and p["los"] <= o["los"] for o in ps["passes"]) for p in ps["public"]),
        f"{len(ps['public'])} of {len(ps['passes'])}, {dt:.1f} s")
    rises = [p["aos"] for p in ps["public"]]
    early = [p["aos"] - p["go"] for p in ps["passes"]]
    check("Jump target tells only the AOS of the circle or a full minute", all(
        p["go"] % 60 == 0 or min(abs(p["go"] + 60 - r) for r in rises) < 0.01 for p in ps["passes"]))
    check("... and still lies 45 to 120 s before the real AOS", min(early) >= 45 and max(early) <= 120,
          f"{min(early):.0f} to {max(early):.0f} s")
    seen = []
    for _ in range(4):
        sim.set_clock(jump="next_aos")
        seen.append(sim.clock.now())
    check("⏭ Pass goes on from pass to pass", all(abs(a - p["go"]) < 2 for a, p in zip(seen, ps["passes"])),
          [round(a - p["go"], 1) for a, p in zip(seen, ps["passes"])])
    sim.set_clock(jump="prev_aos")
    check("⏮ Pass goes back one", abs(sim.clock.now() - ps["passes"][2]["go"]) < 2, round(sim.clock.now() - ps["passes"][2]["go"], 1))

    # At the edge of a pass: contact at the station, not yet for everyone
    p = next(p for p in ps["passes"] if p["max_el"] > 30)
    first = next(q["aos"] for q in ps["public"] if q["aos"] >= p["aos"])
    sim.set_clock(t=(p["aos"] + first) / 2, speed=0)
    st = sim.status()
    check("Between both AOS: contact for the operator, none for spectators", st["contact"] and not st["public"]["contact"]
          and st["public"]["gs"]["gs_link"] == "NO_LINK" and st["public"]["since"] is None, f"{first - p['aos']:.1f} s wide")
    sim.set_clock(t=first + 5)
    st = sim.status()
    check("After the AOS of the circle: contact for both", st["public"]["contact"] and st["public"]["since"] == st["public"]["t"])
    text = json.dumps([st["public"], ps["public"]]) + " ".join(logs)
    check("The place of the station appears neither in the public part nor in the log",
          "48.13" not in text and "11.57" not in text and "519" not in text)

    before = ps["public"][-1]["aos"]
    sim.geo.orbit.burn(sim.t_last, 60, "PROGRADE", 25.6)
    after = sim.passes(100, 48)
    check("A burn moves the passes for spectators as well, still inside the real ones", abs(after["public"][-1]["aos"] - before) > 5
          and all(any(o["aos"] <= q["aos"] and q["los"] <= o["los"] for o in after["passes"]) for q in after["public"])
          and after["public"][-1]["tle_shift_s"] is not None, f"{after['public'][-1]['aos'] - before:.0f} s")
    sim.load_scenario(tle, lat, lon, 0, 10, t=t0)
    check("Without a circle nothing is public", sim.status()["public"] is None and sim.passes(3)["public"] == [])
    sim.load_scenario(tle, lat, lon, 0, 10, t=t0, circle=dict(lat=lat, lon=lon, radius_km=0))
    st = sim.status()
    check("Radius 0: the station itself (default station)", st["public"]["next_aos"] == st["next_aos"]
          and st["public"]["station"]["radius_km"] == 0)

    print("Result:", "all OK" if all(results) else f"{results.count(False)} failures")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
