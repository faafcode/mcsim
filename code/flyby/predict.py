"""Pass prediction with Skyfield.

CLI examples:
  python -m flyby.predict --lat 52.52 --lon 13.405 --group stations --hours 24
  python -m flyby.predict --lat 52.52 --lon 13.405 --sat 25544 --json data/plan.json
The web server (flyby.server) uses the same logic via build_plan().
"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import timedelta

from skyfield.api import EarthSatellite, load, wgs84

from . import buildings as _buildings
from . import tle, visibility

ts = load.timescale()


@dataclass
class Pass:
    sat_name: str
    norad_id: int
    aos: str            # Acquisition of Signal (rise above min. elevation), ISO UTC
    tca: str            # Time of Closest Approach (max. elevation)
    los: str            # Loss of Signal (set)
    max_el_deg: float
    aos_az_deg: float
    los_az_deg: float
    duration_s: int
    co_orbiting: list[str] | None = None  # objects flying exactly along (e.g. docked spacecraft)
    vis: str = ""       # naked eye: "visible" (sunlit, dark sky) | "daylight" | "eclipsed" | "twilight" (flyby/visibility.py)
    mag: float | None = None   # brightest visual magnitude while visible (only for known objects)
    mag_el: float | None = None  # elevation where that magnitude is reached (for the weather correction in the browser)
    sky: dict | None = None    # Moon altitude and phase, Sun altitude at the highest visible point (sky brightness)
    look: dict | None = None   # where to look: start / max / end of the visible part, {t, az, el} each


def find_passes(sat: EarthSatellite, lat: float, lon: float, alt_m: float,
                t0, t1, min_el: float, mask=None) -> list[Pass]:
    """All complete passes of `sat` over the site between t0 and t1. mask: horizon mask (flyby/buildings.py)."""
    site = wgs84.latlon(lat, lon, elevation_m=alt_m)
    # find_events returns events 0=rise, 1=culmination, 2=set
    times, events = sat.find_events(site, t0, t1, altitude_degrees=min_el)
    diff = sat - site  # topocentric vector station -> satellite
    passes, aos, tca = [], None, None
    for t, ev in zip(times, events):
        if ev == 0:
            aos, tca = t, None
        elif ev == 1 and aos is not None:
            # with several culminations keep the highest one
            if tca is None or diff.at(t).altaz()[0].degrees > diff.at(tca).altaz()[0].degrees:
                tca = t
        elif ev == 2 and aos is not None and tca is not None:
            el_max = diff.at(tca).altaz()[0].degrees
            az_aos = diff.at(aos).altaz()[1].degrees
            az_los = diff.at(t).altaz()[1].degrees
            passes.append(Pass(sat.name, sat.model.satnum,
                               aos.utc_iso(), tca.utc_iso(), t.utc_iso(),
                               round(float(el_max), 1), round(float(az_aos)), round(float(az_los)),
                               int(round((t - aos) * 86400)),
                               **visibility.assess(sat, lat, lon, alt_m, aos, t, mask)))
            aos, tca = None, None
    return passes


def merge_co_orbiting(passes: list[Pass], tol_s: int = 20) -> list[Pass]:
    """Merges passes that are practically identical (e.g. ISS modules, docked Soyuz/Progress).

    Criterion: AOS and LOS are each less than tol_s seconds apart.
    The pass found first stays, the other names go into co_orbiting.
    """
    from datetime import datetime
    iso = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
    kept: list[Pass] = []
    for p in sorted(passes, key=lambda x: x.aos):
        for k in kept:
            if (abs((iso(p.aos) - iso(k.aos)).total_seconds()) < tol_s
                    and abs((iso(p.los) - iso(k.los)).total_seconds()) < tol_s):
                k.co_orbiting = (k.co_orbiting or []) + [p.sat_name]
                break
        else:
            kept.append(p)
    return kept


def build_plan(lat: float | None, lon: float | None, alt_m: float = 0.0, sat: str | None = None,
               group: str = "stations", hours: float = 24, min_el: float = 10,
               merge: bool = True, max_sats: int | None = None, progress=None,
               sat_list: list[str] | None = None, buildings: bool = False,
               spot: str = "ground", floor: int = 0, max_checked: int | None = None) -> dict:
    """Complete prediction as a dict (JSON-ready). lat/lon None = satellite only, no passes.

    max_sats: keep only the N satellites with the earliest passes (scene and pass list).
    progress: optional function progress(phase, done, total, text) for progress displays.
    sat_list: several satellites by NORAD number (the favorites) instead of a group; all of them stay in the scene.
    buildings: nearby buildings from OpenStreetMap block the view (horizon mask, flyby/buildings.py).
    spot, floor: where the observer stands (ground / window / balcony / roof) and on which storey (0 = ground floor).
    max_checked: refuse a group with more satellites than this.
    """
    report = progress or (lambda *a: None)
    if sat_list:
        sats, missing = [], []
        for i, n in enumerate(sat_list):
            report("tle", i, len(sat_list), n)
            try:
                sats.append(tle.load_satellite(n))
            except (RuntimeError, ValueError) as e:   # one unknown or unreachable satellite does not stop the rest
                missing.append(n)
                print(f"[plan] {n} skipped: {e}")
        if not sats:
            raise RuntimeError(f"No TLE for any of {', '.join(missing)}")
    else:
        report("tle", 0, 0, sat or group)
        sats = [tle.load_satellite(sat)] if sat else tle.load_group(group)
    if max_checked and len(sats) > max_checked:
        raise RuntimeError(f"group {group} has {len(sats)} satellites, at most {max_checked} are computed")
    t0 = ts.now()
    t1 = ts.from_datetime(t0.utc_datetime() + timedelta(hours=hours))
    passes: list[Pass] = []
    mask, n_buildings, mask_note, mask_src, home = None, None, None, None, None
    if buildings and lat is not None and lon is not None:
        report("buildings", 0, 0, "nearby buildings (Overture Maps / OpenStreetMap)")
        try:
            mask, n_buildings, mask_src, home = _buildings.mask_for(lat, lon, alt_m, spot, floor)
        except _buildings.BuildingsError as e:   # both sources failed: compute without buildings, say why
            mask_note = f"buildings not available ({e})"
            print(f"[plan] {mask_note}")
        except Exception as e:
            mask_note = f"buildings not available ({_buildings.reason(e)})"
            print(f"[plan] {mask_note}: {e}")
    if lat is not None and lon is not None:
        for i, s in enumerate(sats):
            report("passes", i, len(sats), s.name)
            passes += find_passes(s, lat, lon, alt_m, t0, t1, min_el, mask)
        report("passes", len(sats), len(sats), "")
        passes.sort(key=lambda x: x.aos)
        if merge:
            passes = merge_co_orbiting(passes)
        if max_sats:
            keep: list[int] = []       # satellites in the order of their first pass
            for p in passes:
                if p.norad_id not in keep:
                    keep.append(p.norad_id)
            keep_set = set(keep[:max_sats])
            passes = [p for p in passes if p.norad_id in keep_set]
    used = {p.norad_id for p in passes}
    return {
        "site": None if lat is None else {"lat": lat, "lon": lon, "alt_m": alt_m},
        "generated_utc": t0.utc_iso(),
        "end_utc": t1.utc_iso(),
        "min_el_deg": min_el,
        "checked": len(sats),
        "horizon_mask": mask,            # 360 values (°) or None
        "buildings": n_buildings,
        "buildings_note": mask_note,
        "buildings_source": mask_src,
        "home": home,              # own building: height, storeys, spot, floor, eye height, view direction
        "satellites": [{"name": s.name, "norad_id": s.model.satnum, "tle": list(s.tle_lines),
                        "epoch_utc": s.epoch.utc_iso()}
                       for s in sats if sat or sat_list or s.model.satnum in used],
        "passes": [asdict(x) for x in passes],
    }


def print_table(plan: dict):
    site = plan["site"]
    passes = plan["passes"]
    print(f"{len(passes)} passes over ({site['lat']:.4f}, {site['lon']:.4f}), "
          f"min. elevation {plan['min_el_deg']:g}°  [{plan['checked']} satellites checked]\n")
    print(f"{'#':>3}  {'Satellite':<24} {'AOS (UTC)':<20} {'Dur.':>6} {'max El':>7}  Az AOS→LOS  Naked eye")
    for i, x in enumerate(passes):
        extra = f"  (+{len(x['co_orbiting'])} co-orbiting)" if x.get("co_orbiting") else ""
        print(f"{i:>3}  {x['sat_name'][:24]:<24} {x['aos']:<20} "
              f"{x['duration_s'] // 60:>3}:{x['duration_s'] % 60:02d} {x['max_el_deg']:>6.1f}°  "
              f"{x['aos_az_deg']:>3.0f}°→{x['los_az_deg']:.0f}°  {_vis_text(x):<10}{extra}")


def _vis_text(x: dict) -> str:
    if x.get("vis") != "visible":
        return x.get("vis", "")
    return "VISIBLE" + (f" {x['mag']:+.1f}m" if x.get("mag") is not None else "")


def main(argv=None):
    p = argparse.ArgumentParser(description="Predict satellite passes")
    p.add_argument("--lat", type=float, help="latitude in degrees (north +)")
    p.add_argument("--lon", type=float, help="longitude in degrees (east +)")
    p.add_argument("--alt", type=float, default=0.0, help="height above WGS84 in m")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--sat", help="NORAD number or name of a satellite")
    src.add_argument("--group", default="stations", help="CelesTrak group (default: stations)")
    p.add_argument("--hours", type=float, default=24, help="prediction window in h")
    p.add_argument("--min-el", type=float, default=10, help="min. elevation in degrees")
    p.add_argument("--no-merge", action="store_true", help="do not merge co-orbiting objects")
    p.add_argument("--json", help="save the result as JSON")
    a = p.parse_args(argv)

    if (a.lat is None) != (a.lon is None):
        p.error("give --lat and --lon only together")
    if a.lat is None and not a.sat:
        p.error("give either --lat/--lon or --sat")

    plan = build_plan(a.lat, a.lon, a.alt, a.sat, a.group, a.hours, a.min_el, not a.no_merge)
    if plan["site"]:
        print_table(plan)
    if a.json:
        with open(a.json, "w") as f:
            json.dump(plan, f, indent=2)
        print(f"\nSaved: {a.json}")


if __name__ == "__main__":
    main()
