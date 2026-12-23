"""Naked-eye visibility of a pass: is the satellite lit by the Sun while the sky at the site is dark?

A satellite can be seen without a telescope when
  * it is above the horizon (the pass itself),
  * it is in sunlight (not in the Earth's shadow), and
  * the Sun at the site is at least 6° below the horizon (civil twilight is over, the sky is dark enough).

Brightness (visual magnitude, smaller = brighter) follows the usual model for a diffusely reflecting sphere:
  m = m_std - 15 + 5·log10(range_km) - 2.5·log10(sin φ + (π - φ)·cos φ)
with φ = phase angle Sun-satellite-observer and m_std = standard magnitude at 1000 km and φ = 90°.
Sources: R. Matson, SeeSat-L 2001 (https://satobs.org/seesat/Apr-2001/0295.html),
         visual_magnitude.py (https://gist.github.com/abirkill/8cabfdf7474871d83d96038e0ce90e7d).
Standard magnitudes are only known for a few objects (STD_MAG), the rest gets no brightness.

Atmospheric extinction: light from a low object crosses more air and arrives dimmer by k·X magnitudes,
X = airmass (Kasten & Young 1989), k = extinction coefficient in mag per airmass. k is built from Rayleigh
scattering (0.1451 mag at sea level, falling with the scale height of 7996 m), ozone (0.016) and aerosols
(1.086·AOD, aerosol optical depth at 550 nm, 0.1 on an average clear night), after D. Green, ICQ 14, 55 (1992),
https://www.icq.eps.harvard.edu/ICQExtinct.html. The web page corrects the magnitude with the forecast AOD and humidity.

The Sun comes from the analytic approximation in orbit.py (no 17 MB JPL ephemeris needed, fine on the Pi).
"""
from __future__ import annotations

import numpy as np
from skyfield.api import EarthSatellite, wgs84
from skyfield.framelib import itrs
from skyfield.nutationlib import iau2000b_radians

from .orbit import is_sunlit, sun_direction

SUN_MAX_ALT_DEG = -6.0     # Sun at the site at most this high: end of civil twilight
STEP_S = 5                 # sampling of the pass in seconds
TT_MINUS_UTC = 69.184      # s, as in orbit.sun_direction (37 leap seconds + 32.184 s)

# Standard magnitude (1000 km, phase angle 90°) by NORAD number. Rough values, real brightness varies with attitude.
STD_MAG = {
    25544: -1.3,           # ISS (ZARYA), value from the visual_magnitude.py gist above
}


AOD_DEFAULT = 0.1          # aerosol optical depth of an average clear night


def airmass(el_deg) -> np.ndarray:
    """Relative air mass for an apparent elevation in degrees (Kasten & Young 1989, good down to the horizon)."""
    h = np.maximum(np.asarray(el_deg, float), 0.0)
    return 1.0 / (np.sin(np.radians(h)) + 0.50572 * (h + 6.07995) ** -1.6364)


def extinction_k(alt_m: float = 0.0, aod: float = AOD_DEFAULT) -> float:
    """Extinction coefficient in magnitudes per air mass (V band) at a site alt_m metres high (Green 1992)."""
    return 0.1451 * np.exp(-max(alt_m, 0.0) / 7996.0) + 0.016 + 1.086 * aod


def moon_direction(t) -> np.ndarray:
    """Unit vector to the Moon in the equatorial frame of orbit.sun_direction, low-precision series of the
    Astronomical Almanac (section D, about 0.3°; parallax ignored, under 1°). t: Skyfield time (array)."""
    T = (np.asarray(t.tt) - 2451545.0) / 36525.0
    d = np.radians
    lam = d(218.32 + 481267.881 * T + 6.29 * np.sin(d(135.0 + 477198.87 * T)) - 1.27 * np.sin(d(259.3 - 413335.36 * T))
            + 0.66 * np.sin(d(235.7 + 890534.22 * T)) + 0.21 * np.sin(d(269.9 + 954397.74 * T))
            - 0.19 * np.sin(d(357.5 + 35999.05 * T)) - 0.11 * np.sin(d(186.5 + 966404.03 * T)))
    bet = d(5.13 * np.sin(d(93.3 + 483202.02 * T)) + 0.28 * np.sin(d(228.2 + 960400.89 * T))
            - 0.28 * np.sin(d(318.3 + 6003.15 * T)) - 0.17 * np.sin(d(217.6 - 407332.21 * T)))
    eps = d(23.439)
    x, y, z = np.cos(bet) * np.cos(lam), np.cos(bet) * np.sin(lam), np.sin(bet)
    return np.array([x, np.cos(eps) * y - np.sin(eps) * z, np.sin(eps) * y + np.cos(eps) * z])


def _alt_of(direction, lat: float, lon: float, t) -> np.ndarray:
    """Altitude in degrees of an equatorial unit vector, seen from (lat, lon)."""
    v = np.einsum("ij...,j...->i...", itrs.rotation_at(t), direction)
    la, lo = np.radians(lat), np.radians(lon)
    up = np.array([np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)])
    return np.degrees(np.arcsin(np.clip(np.einsum("i,i...->...", up, v), -1, 1)))


def sky(lat: float, lon: float, t) -> dict:
    """What brightens the sky at time t (scalar Skyfield time): Moon altitude, Moon phase angle (0 = full, 180 = new;
    from the Sun-Moon elongation, good to about 0.2° because the Sun is so far away) and Sun altitude (twilight), degrees."""
    m, s = moon_direction(t), sun_direction(_unix(t))
    elong = np.degrees(np.arccos(np.clip(float(np.dot(m, s)), -1, 1)))
    return {"moon_alt": round(float(_alt_of(m, lat, lon, t)), 1), "moon_phase": round(float(180.0 - elong), 1),
            "sun_alt": round(float(_alt_of(s, lat, lon, t)), 1)}


def _unix(t) -> np.ndarray:
    """Skyfield time (array) → Unix seconds, in the same convention as orbit.sun_direction."""
    return (np.asarray(t.tt) - 2440587.5) * 86400.0 - TT_MINUS_UTC


def sun_altitude_deg(lat: float, lon: float, t) -> np.ndarray:
    """Altitude of the Sun above the geodetic horizon at (lat, lon), in degrees. t: Skyfield time (array)."""
    s = sun_direction(_unix(t))                                   # (3, N), equatorial
    return _alt_of(s, lat, lon, t)


def magnitude(std_mag: float, range_km, phase_rad) -> np.ndarray:
    """Visual magnitude of a diffuse sphere with standard magnitude std_mag."""
    phase_rad = np.asarray(phase_rad, float)
    f = np.sin(phase_rad) + (np.pi - phase_rad) * np.cos(phase_rad)
    return std_mag - 15 + 5 * np.log10(range_km) - 2.5 * np.log10(np.maximum(f, 1e-6))


def assess(sat: EarthSatellite, lat: float, lon: float, alt_m: float, aos, los, mask=None) -> dict:
    """Visibility of one pass (aos, los: Skyfield times).

    mask: optional horizon mask (360 values, highest blocked elevation per 1° of azimuth, flyby/buildings.py).
    Returns vis ("visible" | "daylight" | "eclipsed" | "twilight" | "blocked": only behind buildings), mag (brightest magnitude while visible,
    with extinction for AOD_DEFAULT, or None), mag_el (elevation in degrees where that magnitude is reached),
    sky (Moon altitude and phase, Sun altitude at the highest visible point, for the sky brightness; only if visible),
    and look: start / max / end of the visible part (of the whole pass if nothing is visible),
    each with time (ISO UTC), azimuth and elevation in degrees.
    """
    ts = aos.ts
    n = max(2, int((los - aos) * 86400 // STEP_S) + 2)
    t = ts.tt_jd(np.linspace(aos.tt, los.tt, n))
    # Shorter nutation series (IAU 2000B, ~1 mas): the full IAU 2000A series would take most of the time here
    # (Skyfield's own almanac.py does the same for its searches)
    t._nutation_angles_radians = iau2000b_radians(t)
    site = wgs84.latlon(lat, lon, elevation_m=alt_m)
    topo = (sat - site).at(t)
    el, az, rng = topo.altaz()
    r_sat = sat.at(t).position.km                       # GCRS ≈ equatorial frame of sun_direction
    lit = is_sunlit(r_sat, _unix(t))
    dark = sun_altitude_deg(lat, lon, t) <= SUN_MAX_ALT_DEG
    clear = el.degrees >= 0
    if mask is not None:                                # behind a building: not visible
        clear &= el.degrees > np.asarray(mask)[np.floor(az.degrees).astype(int) % 360]
    ok = lit & dark & clear

    if ok.any():
        vis = "visible"
        idx = np.flatnonzero(ok)
        i0, i1 = int(idx[0]), int(idx[-1])
    elif (lit & dark).any():
        vis = "blocked"                                  # would be visible, but only while behind buildings
        i0, i1 = 0, n - 1
    else:
        if not dark.any():
            vis = "daylight"                             # sky too bright the whole pass
        elif lit.any():
            vis = "twilight"                             # sunlit only while the sky is too bright, in the shadow once dark
        else:
            vis = "eclipsed"                             # dark sky, but the satellite is in the Earth's shadow
        i0, i1 = 0, n - 1
    im = i0 + int(np.argmax(el.degrees[i0:i1 + 1]))

    mag = mag_el = None
    std = STD_MAG.get(int(sat.model.satnum))
    if vis == "visible" and std is not None:
        s = sun_direction(_unix(t))                     # Sun direction, seen from the satellite as well
        to_obs = -topo.position.km                      # satellite → observer
        cos_phase = (s * to_obs).sum(axis=0) / np.linalg.norm(to_obs, axis=0)
        m = magnitude(std, rng.km, np.arccos(np.clip(cos_phase, -1, 1)))
        m = m + extinction_k(alt_m) * airmass(el.degrees)   # dimmer near the horizon
        j = int(idx[np.argmin(m[ok])])
        mag, mag_el = round(float(m[j]), 1), round(float(el.degrees[j]), 1)

    def point(i):
        return {"t": t[i].utc_iso(), "az": round(float(az.degrees[i])), "el": round(float(el.degrees[i]))}

    return {"vis": vis, "mag": mag, "mag_el": mag_el, "sky": sky(lat, lon, t[im]) if vis == "visible" else None, "look": {"start": point(i0), "max": point(im), "end": point(i1)}}
