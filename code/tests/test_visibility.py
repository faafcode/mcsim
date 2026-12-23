"""Test for flyby/visibility.py (naked-eye visibility of passes, no network).

  * Sun altitude at local noon on the equinox and the winter solstice in Munich (geometry: 90° - lat + declination),
  * magnitude model: at 1000 km and 90° phase the standard magnitude comes out, a full phase is brighter,
  * passes of a fixed ISS TLE: the class (visible / daylight / eclipsed / twilight) agrees with the sampled conditions,
    the "where to look" points lie inside the pass and the visible part is sunlit with a dark sky.
Usage: python tests/test_visibility.py
"""
import math
import sys
from datetime import timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from skyfield.api import EarthSatellite, load  # noqa: E402

from flyby import buildings as B  # noqa: E402
from flyby import visibility as V  # noqa: E402
from flyby.orbit import is_sunlit  # noqa: E402
from flyby.predict import find_passes  # noqa: E402

ISS = ["ISS (ZARYA)",
       "1 25544U 98067A   26343.90563013  .00007536  00000+0  14076-3 0  9996",
       "2 25544  51.6298 150.4438 0007256 113.1141 247.0613 15.49811391598995"]
LAT, LON = 48.137, 11.575      # Munich
ts = load.timescale()
results = []


def check(label, ok, detail=""):
    print(f"[{'OK ' if ok else 'FAIL'}] {label}{(': ' + str(detail)) if detail != '' else ''}")
    results.append(bool(ok))


def max_sun_alt(day):
    """Highest Sun altitude of a day in Munich, sampled every minute."""
    t = ts.utc(day.year, day.month, day.day, 9, np.arange(0, 6 * 60))
    return float(V.sun_altitude_deg(LAT, LON, t).max())


def main():
    from datetime import date
    # Equinox 20 Mar 2026 (declination ~0°): noon altitude 90° - 48.137° = 41.86°
    a = max_sun_alt(date(2026, 3, 20))
    check("Sun at noon, equinox", abs(a - 41.86) < 0.6, f"{a:.2f}° (expected ≈ 41.9°)")
    # Winter solstice 21 Dec 2026 (declination -23.44°): 90° - 48.137° - 23.44° = 18.42°
    a = max_sun_alt(date(2026, 12, 21))
    check("Sun at noon, winter solstice", abs(a - 18.42) < 0.3, f"{a:.2f}° (expected ≈ 18.4°)")
    # Midnight in December: Sun deep below the horizon
    a = float(V.sun_altitude_deg(LAT, LON, ts.utc(2026, 12, 21, 23, 15)))
    check("Sun at midnight, winter", a < -60, f"{a:.1f}°")

    m90 = float(V.magnitude(-1.3, 1000.0, math.pi / 2))
    check("Magnitude at 1000 km, 90° phase = standard magnitude", abs(m90 + 1.3) < 1e-9, f"{m90:.2f}")
    m0 = float(V.magnitude(-1.3, 1000.0, 0.0))
    check("Full phase is brighter (smaller magnitude)", m0 < m90, f"{m0:.2f} < {m90:.2f}")
    m2 = float(V.magnitude(-1.3, 2000.0, math.pi / 2))
    check("Twice the range: 1.5 mag fainter", abs(m2 - m90 - 5 * math.log10(2)) < 1e-9, f"{m2:.2f}")

    sat = EarthSatellite(ISS[1], ISS[2], ISS[0], ts)
    t0 = sat.epoch
    t1 = ts.from_datetime(t0.utc_datetime() + timedelta(days=3))
    passes = find_passes(sat, LAT, LON, 0.0, t0, t1, 10)
    kinds = {p.vis for p in passes}
    print(f"     {len(passes)} ISS passes in 3 days: " + ", ".join(
        f"{p.aos[5:16]} {p.vis}{'' if p.mag is None else f' {p.mag:+.1f}'}" for p in passes))
    check("Every pass has a class", all(p.vis in ("visible", "daylight", "eclipsed", "twilight") for p in passes), kinds)
    good = True
    for p in passes:
        lk = p.look
        good &= p.aos <= lk["start"]["t"] <= lk["max"]["t"] <= lk["end"]["t"] <= p.los
        good &= lk["max"]["el"] <= p.max_el_deg + 1
        tt = ts.from_datetime(__import__("datetime").datetime.fromisoformat(lk["max"]["t"].replace("Z", "+00:00")))
        sun = float(V.sun_altitude_deg(LAT, LON, tt))
        lit = bool(is_sunlit(sat.at(tt).position.km, V._unix(tt)))
        if p.vis == "visible":
            good &= lit and sun <= V.SUN_MAX_ALT_DEG and p.mag is not None and -5 < p.mag < 6
        elif p.vis == "daylight":
            good &= sun > V.SUN_MAX_ALT_DEG - 0.5
        elif p.vis == "eclipsed":
            good &= not lit
    check("Look points inside the pass, class matches Sun/shadow at the highest point", good)
    check("Fixed TLE gives at least one visible ISS pass in 3 days", "visible" in kinds, kinds)

    # Buildings: OSM height tags, horizon mask of a 10 m × 10 m tower, 20 m high, 25-35 m north of the observer
    check("Height from tags", (B.building_height({"height": "12 m"}), B.building_height({"building:levels": "4"}),
                               B.building_height({})) == (12.0, 12.0, B.DEFAULT_HEIGHT_M))
    d = 1 / B.M_PER_DEG_LAT
    k = 1 / (B.M_PER_DEG_LAT * math.cos(math.radians(LAT)))
    tower = {"h": 20.0, "pts": [[LAT + 25 * d, LON - 5 * k], [LAT + 25 * d, LON + 5 * k], [LAT + 35 * d, LON + 5 * k],
                                [LAT + 35 * d, LON - 5 * k], [LAT + 25 * d, LON - 5 * k]]}
    mask = B.horizon_mask([tower], LAT, LON)
    want = math.degrees(math.atan2(20 - B.EYE_M, 25))
    check("Mask straight north = atan((20 m - eye) / 25 m)", abs(mask[0] - want) < 0.3, f"{mask[0]}° vs {want:.1f}°")
    check("Mask covers the tower's width (±11°), free elsewhere",
          mask[10] > 30 and mask[349] > 30 and mask[13] == 0 and mask[180] == 0, f"{mask[10]} {mask[349]} {mask[13]}")
    inside = {"h": 30.0, "pts": [[LAT - d, LON - k], [LAT - d, LON + k], [LAT + d, LON + k], [LAT + d, LON - k]]}
    check("The observer's own building is ignored", max(B.horizon_mask([inside], LAT, LON)) == 0)
    vis_p = next(p for p in passes if p.vis == "visible")
    aos, los = (ts.from_datetime(__import__("datetime").datetime.fromisoformat(x.replace("Z", "+00:00")))
                for x in (vis_p.aos, vis_p.los))
    r = V.assess(sat, LAT, LON, 0.0, aos, los, [89.0] * 360)
    check("Walls all round: a visible pass becomes 'blocked'", r["vis"] == "blocked", r["vis"])

    # Where the observer stands: own building, storeys, window / balcony / roof
    def sq(cx, cy, w, h):                                # square footprint around local (cx, cy) metres, as lat/lon
        mlat = 111_320.0
        mlon = mlat * math.cos(math.radians(LAT))
        return {"h": h, "pts": [[LAT + y / mlat, LON + x / mlon] for x, y in
                                ((cx - w, cy - w), (cx + w, cy - w), (cx + w, cy + w), (cx - w, cy + w))]}
    home, east = sq(3.0, 0.0, 5.0, 15.0), sq(25.0, 0.0, 5.0, 12.0)   # pin 2 m inside the west wall of a 15 m house
    real_fetch = B.fetch
    B.fetch = lambda lat, lon: ([home, east], "test")
    try:
        m_g, _, _, h_g = B.mask_for(LAT, LON, spot="ground")
        m_w, _, _, h_w = B.mask_for(LAT, LON, spot="window", floor=3)
        m_r, _, _, h_r = B.mask_for(LAT, LON, spot="roof")
        B.fetch = lambda lat, lon: ([sq(5.0, 0.0, 3.5, 15.0), east], "test")       # pin 1.5 m outside the west wall
        m_b, _, _, h_b = B.mask_for(LAT, LON, spot="balcony", floor=2)
        m_g2, _, _, h_g2 = B.mask_for(LAT, LON, spot="ground")
    finally:
        B.fetch = real_fetch
    check("Ground, pin in the house: own house ignored, the neighbour 17 m east blocks", m_g[90] > 25 and m_g[270] == 0,
          f"{m_g[90]} {m_g[270]}")
    check("Own building: 15 m → about 5 storeys", h_g["floors"] == 5 and h_g["h"] == 15.0, str(h_g))
    check("Window, 3rd floor (eye 10.7 m): only a fan of ±45° out of the nearest (west) wall",
          h_w["eye_m"] == 10.7 and h_w["view_az"] == 270 and m_w[270] == 0 and m_w[220] == 90 and m_w[90] == 90,
          f"{h_w} {m_w[270]} {m_w[220]}")
    check("Roof (eye 16.7 m): the 12 m neighbour no longer blocks", h_r["eye_m"] == 16.7 and max(m_r) == 0, max(m_r))
    check("Balcony 1.5 m outside the wall: own house found, half sky to the west",
          h_b is not None and h_b["view_az"] == 270 and m_b[200] == 0 and m_b[340] == 0 and m_b[90] == 90, str(h_b))
    check("Ground next to a house (pin outside): the house is not 'own' and still blocks", h_g2 is None and m_g2[90] > 60,
          m_g2[90])

    # Extinction and sky brightness
    check("Air mass 1 in the zenith, about 5.6 at 10°, about 38 at the horizon",
          abs(V.airmass(90) - 1) < 1e-3 and 5.5 < V.airmass(10) < 5.7 and 37 < V.airmass(0) < 39,
          f"{V.airmass(10):.2f} {V.airmass(0):.1f}")
    k0 = V.extinction_k(0.0)
    check("Extinction at sea level with average haze about 0.27 mag per air mass, less on a mountain",
          0.26 < k0 < 0.28 and V.extinction_k(3000.0) < k0 - 0.04, f"{k0:.3f}")
    full, new = V.sky(52.0, 0.0, ts.utc(2026, 1, 3, 10, 3)), V.sky(52.0, 0.0, ts.utc(2026, 1, 18, 19, 52))
    check("Moon phase angle small at full Moon (3 Jan 2026), near 180° at new Moon (18 Jan 2026)",
          full["moon_phase"] < 8 and new["moon_phase"] > 172, f"{full['moon_phase']} {new['moon_phase']}")
    vr = V.assess(sat, LAT, LON, 0.0, *(ts.from_datetime(__import__("datetime").datetime.fromisoformat(x.replace("Z", "+00:00")))
                                         for x in (vis_p.aos, vis_p.los)))
    check("A visible pass carries the sky (Moon, Sun) and the elevation of its brightest point",
          vr["sky"] is not None and vr["sky"]["sun_alt"] <= -6 and vr["mag_el"] is not None, str(vr["sky"]))

    print("Result:", "all OK" if all(results) else f"{results.count(False)} failures")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
