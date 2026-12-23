"""Physics test for flyby/orbit.py (no Yamcs, no network).

Checks the simulated orbit against independent computations:
  * without a burn identical to Skyfield/SGP4,
  * the SGP4 element fit hits the state,
  * effect of a burn as from the vis-viva equation and as from an independent integration (RK4 + J2),
  * the pass search on a maneuvered orbit agrees with Skyfield's find_events, likewise the pass list for the panel,
  * geostationary orbits (SGP4 in deep-space mode) can be fitted too.
Usage: python tests/test_orbit.py
"""
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sgp4.api import WGS72, Satrec  # noqa: E402
from skyfield.api import EarthSatellite  # noqa: E402

from flyby import orbit as O  # noqa: E402
from flyby.sat_sim import Geometry  # noqa: E402

# Fixed ISS TLE (epoch 2026-12-09), so the test always computes the same
ISS = ["ISS (ZARYA)",
       "1 25544U 98067A   26343.90563013  .00007536  00000+0  14076-3 0  9996",
       "2 25544  51.6298 150.4438 0007256 113.1141 247.0613 15.49811391598995"]
results = []


def check(label, ok, detail=""):
    print(f"[{'OK ' if ok else 'FAIL'}] {label}{(': ' + str(detail)) if detail != '' else ''}")
    results.append(bool(ok))


def rk4_j2(y, h, n):
    """Independent reference computation: central force + J2, without SGP4."""
    d = lambda y: np.concatenate([y[3:], O.gravity(y[:3])])  # noqa: E731
    for _ in range(n):
        k1 = d(y); k2 = d(y + h / 2 * k1); k3 = d(y + h / 2 * k2); k4 = d(y + h * k3)  # noqa: E702
        y = y + h / 6 * (k1 + 2 * k2 + 2 * k3 + k4)
    return y


def main():
    sat = EarthSatellite(ISS[1], ISS[2], ISS[0], O.ts)
    u0 = (sat.model.jdsatepoch + sat.model.jdsatepochF - 2440587.5) * 86400 + 6 * 3600   # 6 h after the epoch

    m = O.OrbitModel(sat)
    uu = np.array([u0, u0 + 3600])
    diff = np.abs(sat.at(O.unix_to_ts(uu)).position.km - m.gcrs(uu)[0]).max()
    check("Without a burn = Skyfield", diff < 1e-3, f"{diff * 1e6:.1f} mm")

    rr, vr = O._sgp(sat.model, np.array([u0]))
    fit = O.fit_elements(rr[:, 0], vr[:, 0], u0, sat.model)
    err = np.linalg.norm(O._sgp(fit, np.array([u0]))[0] - rr) * 1000
    check("Fit hits the state", err < 1.0, f"{err:.2f} m")

    t_fire = u0 + 600
    info = m.burn(t_fire, 60, "PROGRADE", 25.6)
    sim, tle = m.elements(t_fire + 3600)
    a = (tle["apogee"] + tle["perigee"]) / 2 + O.RE
    da_expect = 2 * a * a * math.sqrt(O.MU / a) * info["dv_act"] / 1000 / O.MU
    da = ((sim["apogee"] + sim["perigee"]) - (tle["apogee"] + tle["perigee"])) / 2
    check("60 s prograde: semi-major axis as from vis-viva", abs(da / da_expect - 1) < 0.02,
          f"Δv {info['dv_act']:.3f} m/s, Δa {da:.3f} km (expected {da_expect:.3f})")

    r0, v0 = (x[:, 0] for x in O._sgp(sat.model, np.array([t_fire])))
    _, dr, dv, _, _ = O.integrate_burn(r0, v0, 25.6, 60, "PROGRADE", 1.0, 220.0)
    yc = rk4_j2(np.array([*r0, *v0]), 1.0, 60)
    yb = yc + np.concatenate([dr[-1], dv[-1]])
    for hours in (1, 6, 24):
        n = int((hours * 3600 - 60) / 10)
        b, c = rk4_j2(yb, 10.0, n), rk4_j2(yc, 10.0, n)
        R = c[:3] / np.linalg.norm(c[:3])
        N = np.cross(c[:3], c[3:]); N /= np.linalg.norm(N)  # noqa: E702
        along = (b[:3] - c[:3]) @ np.cross(N, R)
        mod = m.deviation(t_fire + hours * 3600)["along"]
        check(f"Along-track offset after {hours:2d} h as independent integration", abs(mod / along - 1) < 0.01,
              f"model {mod:.2f} km, RK4+J2 {along:.2f} km")

    mn = O.OrbitModel(sat)
    info = mn.burn(t_fire, 60, "NORMAL", 25.6)
    sim, tle = mn.elements(t_fire + 3600)
    v = np.linalg.norm(v0) * 1000
    di_max = math.degrees(info["dv_act"] / v)            # at most this much, fully effective at the node
    di = sim["inc"] - tle["inc"]
    check("Normal to the orbit: inclination changes, altitude hardly", 0 < abs(di) <= di_max * 1.01
          and abs(sim["apogee"] - tle["apogee"]) < 0.05, f"Δi {di:.5f}° (max. {di_max:.5f}°)")

    mc = O.OrbitModel(sat)
    full = mc.burn(t_fire, 60, "RETROGRADE", 25.6)["dv_act"]
    half = mc.cut_burn(t_fire + 30)["dv_act"]
    check("Abort after half: half the Δv", abs(half / full - 0.5) < 0.01, f"{half:.3f} of {full:.3f} m/s")

    geo = Geometry(ISS, 48.14, 11.58, 0, 10)
    ref = geo._events(u0, u0 + 86400)
    geo.orbit.burn(u0 - 3600, 0.01, "PROGRADE", 25.6)    # tiny burn: the pass search runs over the sampling
    smp = geo._events(u0, u0 + 86400)
    worst = max(abs(a[0] - b[0]) for a, b in zip(ref, smp)) if len(ref) == len(smp) else math.inf
    check("Pass search of the simulated orbit = find_events", len(ref) == len(smp) and worst < 2,
          f"{len(ref)} events, largest difference {worst:.2f} s")

    # Pass list for the panel: without maneuvers like Skyfield (AOS/LOS, highest elevation), after a burn with offset to the TLE
    geo = Geometry(ISS, 48.14, 11.58, 0, 10)
    lst = geo.passes(u0, 5)
    t, e = geo.sat.find_events(geo.station, O.unix_to_ts(u0), O.unix_to_ts(u0 + 2 * 86400), altitude_degrees=10)
    culm = [(tt.utc_datetime().timestamp(), (geo.sat - geo.station).at(tt).altaz()[0].degrees)
            for tt, ee in zip(t, e) if ee == 1]
    rises = [tt.utc_datetime().timestamp() for tt, ee in zip(t, e) if ee == 0]
    d_aos = max(abs(p["aos"] - r) for p, r in zip(lst, rises))
    d_el = max(abs(p["max_el"] - min(culm, key=lambda c: abs(c[0] - p["t_max"]))[1]) for p in lst)
    check("Pass list (5 passes) = Skyfield", len(lst) == 5 and d_aos < 1 and d_el < 0.05,
          f"AOS ±{d_aos:.2f} s, highest elevation ±{d_el:.3f}°")
    geo.orbit.burn(u0 - 3600, 60, "RETROGRADE", 25.6)    # 60 s retrograde: the satellite moves ahead
    lst2 = geo.passes(u0 + 86400, 5)
    shifts = [p["tle_shift_s"] for p in lst2]
    a0 = lst2[0]["aos"]                                  # cross-check: search the TLE pass directly with Skyfield
    t, e = geo.sat.find_events(geo.station, O.unix_to_ts(a0 - 900), O.unix_to_ts(a0 + 900), altitude_degrees=10)
    direct = a0 - next(tt.utc_datetime().timestamp() for tt, ee in zip(t, e) if ee == 0)
    check("After a burn: passes earlier than from the TLE", all(x is not None and x < 0 for x in shifts)
          and abs(shifts[0] - direct) < 1, "offset " + ", ".join(f"{x:+.0f} s" for x in shifts))

    g = Satrec()                                         # geostationary, built from elements
    g.sgp4init(WGS72, "i", 99999, u0 / 86400 + 7306.0, 0.0, 0.0, 0.0, 0.0002, 0.0, math.radians(0.05), 0.0,
               2 * math.pi * 1.00273790935 / 1440, 0.0)
    gsat = EarthSatellite.from_satrec(g, O.ts)
    mg = O.OrbitModel(gsat)
    infog = mg.burn(u0 + 600, 30, "PROGRADE", 25.6)
    sim, tle = mg.elements(u0 + 3600)
    drift = mg.deviation(u0 + 600 + 86400)["along"]
    check("GEO: fit in deep-space mode, satellite drifts west", sim["period"] > tle["period"] and drift < 0,
          f"Δv {infog['dv_act']:.2f} m/s, period +{(sim['period'] - tle['period']) * 60:.1f} s, after 1 day {drift:.0f} km along-track")

    # Osculating elements (orbit view): circular orbit with 30° inclination, ellipse at perigee
    vc = math.sqrt(O.MU / 7000.0)
    el = O.osculating([7000.0, 0, 0], [0, vc * math.cos(math.radians(30)), vc * math.sin(math.radians(30))])
    check("Elements: circular orbit a = r, e = 0, i = 30°, Ω = 0°", abs(el["a"] - 7000) < 1e-6 and el["e"] < 1e-9
          and abs(el["inc"] - 30) < 1e-9 and abs(el["raan"]) < 1e-9, f"a {el['a']:.3f} km, i {el['inc']:.3f}°")
    rp, ra = 6778.0, 7578.0
    a_ = (rp + ra) / 2
    el = O.osculating([rp, 0, 0], [0, math.sqrt(O.MU * (2 / rp - 1 / a_)), 0])
    check("Elements: ellipse at perigee (ν = 0°, apogee, velocities from vis-viva)",
          abs(el["ra"] - ra) < 1e-6 and abs(el["nu"]) < 1e-6 and abs(el["v_peri"] - el["v"]) < 1e-9
          and el["v_apo"] < el["v_circ"] < el["v_peri"], f"e {el['e']:.4f}, v {el['v_peri']:.3f}/{el['v_apo']:.3f} km/s")
    print("Result:", "all OK" if all(results) else f"{results.count(False)} failures")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
