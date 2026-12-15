"""Orbit model of mc-sim: real orbit (TLE/SGP4) and simulated orbit that changes through maneuvers.

Two orbits per satellite:
  * TLE orbit ("real"): SGP4 from the CelesTrak TLE, unchanged. This is where the catalog puts the satellite.
  * Simulated orbit: starts identical and changes with every burn of the thruster.

How a burn changes the orbit:
  1. Finite burn (no instant change): thrust F in the commanded direction (prograde, normal to the orbit,
     radial …), mass drops with dm/dt = -F / (Isp · g0). Integrated numerically (Runge-Kutta 4, 1 s steps),
     with the Earth's gravity field incl. oblateness (J2). Alongside, the same orbit without thrust ("reference orbit").
  2. After burnout: new SGP4 elements are fitted to position and velocity (fixed-point iteration
     in equinoctial elements, as when creating a TLE from a state vector). After that SGP4 computes again,
     with drag (B*) and all perturbations the real TLE knows as well.
  3. Difference instead of absolute: simulated(t) = TLE(t) + [fit(state after burn)(t) - fit(TLE state)(t)].
     Without thrust the difference is exactly zero, model errors of the fit cancel out. What remains is only
     the effect of the maneuver.

Coordinates: TEME internally (SGP4 frame), GCRS (Skyfield) or ITRS (Earth-fixed, for Cesium) to the outside.
Times are Unix seconds (UTC).
"""
from __future__ import annotations

import itertools
import math
import time
from dataclasses import dataclass, field

import numpy as np
from sgp4.api import WGS72, Satrec
from skyfield.api import EarthSatellite, load
from skyfield.constants import AU_KM, DAY_S
from skyfield.functions import _T, mxv
from skyfield.positionlib import build_position
from skyfield.sgp4lib import TEME

from flyby import propulsion
from flyby.tmtc import DIRECTIONS  # thrust directions, one source for all modules

ts = load.timescale()

# WGS72 constants (as SGP4), so integration and fit match
MU = 398600.8               # km³/s²
RE = 6378.135               # km
J2 = 0.001082616
G0 = 9.80665                # m/s², for the specific impulse

# ---- Propulsion: defaults from the HPGP_1N profile (12U CubeSat, 1 N, "green" monopropellant) ----------------
# The simulator passes the values of its propulsion profile (flyby/propulsion.py); the defaults here are for tests.
_P = propulsion.PROFILES[propulsion.DEFAULT]
DRY_MASS_KG = _P.dry_kg     # dry mass
PROP_MASS_KG = _P.prop_kg   # propellant at launch
THRUST_N = _P.thrust_n      # nominal thrust
ISP_S = _P.isp_s            # specific impulse (seconds)
THRUST_SIGMA = 0.02         # thrust deviates by about 2 % per burn (1 sigma)
POINT_SIGMA_DEG = 0.5       # pointing error of the thrust direction (1 sigma per axis)
MAX_STEPS = 4000            # at most this many integration steps per burn (long electric burns: step > 1 s)
# Orbit version: unique across all satellites and process restarts (starts at the clock time in ms). Caches in
# the control room and in the browser recognize an orbit by its version alone, even after a satellite change.
_VERSIONS = itertools.count(int(time.time() * 1000))
R_EARTH_KM = 6378.137


def sun_direction(u) -> np.ndarray:
    """Unit vector to the Sun (equatorial), approximation from the Astronomical Almanac, about 0.01° accurate.
    Saves the 17 MB JPL ephemeris that Skyfield's is_sunlit() would need. u: Unix seconds."""
    n = (np.asarray(u, float) + 69.184) / 86400.0 + 2440587.5 - 2451545.0   # days since J2000 (TT = UTC + 69.184 s)
    L = np.radians((280.460 + 0.9856474 * n) % 360)
    g = np.radians((357.528 + 0.9856003 * n) % 360)
    lam = L + np.radians(1.915) * np.sin(g) + np.radians(0.020) * np.sin(2 * g)
    eps = np.radians(23.439 - 4e-7 * n)
    return np.array([np.cos(lam), np.cos(eps) * np.sin(lam), np.sin(eps) * np.sin(lam)])


def is_sunlit(r_km: np.ndarray, u) -> np.ndarray:
    """Cylindrical shadow: in shadow if behind the Earth and closer than one Earth radius to the shadow axis."""
    s = sun_direction(u)
    along = (r_km * s).sum(axis=0)
    perp2 = (r_km * r_km).sum(axis=0) - along ** 2
    return (along > 0) | (perp2 > R_EARTH_KM ** 2)


def unix_to_ts(u):
    """Unix seconds (number or numpy array) → Skyfield time.
    Unix time has days of exactly 86400 s (no leap seconds), so split into days + seconds first."""
    days, secs = np.divmod(u, 86400.0)
    return ts.utc(1970, 1, 1 + days, 0, 0, secs)


# ---- Physics -----------------------------------------------------------------------------------------------
def gravity(r: np.ndarray) -> np.ndarray:
    """Acceleration (km/s²) from central force + J2 (oblateness). r: (..., 3) in km."""
    x, y, z = r[..., 0], r[..., 1], r[..., 2]
    r2 = x * x + y * y + z * z
    rn = np.sqrt(r2)
    k = -MU / (r2 * rn)
    f = 1.5 * J2 * MU * RE * RE / (r2 * r2 * rn)
    zr = 5 * z * z / r2
    return np.stack([k * x + f * x * (zr - 1), k * y + f * y * (zr - 1), k * z + f * z * (zr - 3)], axis=-1)


def thrust_direction(r, v, direction: str, a1: float = 0.0, a2: float = 0.0) -> np.ndarray:
    """Unit vector of the thrust direction in the local orbital frame, with a small pointing error a1, a2 (rad)."""
    rh = r / np.linalg.norm(r)
    h = np.cross(r, v)
    hh = h / np.linalg.norm(h)
    vh = v / np.linalg.norm(v)
    d, n1, n2 = {
        "PROGRADE": (vh, rh, hh), "RETROGRADE": (-vh, rh, hh),
        "NORMAL": (hh, vh, rh), "ANTINORMAL": (-hh, vh, rh),
        "RADIAL_OUT": (rh, vh, hh), "RADIAL_IN": (-rh, vh, hh),
    }[direction]
    d = d + a1 * n1 + a2 * n2
    return d / np.linalg.norm(d)


def integrate_burn(r0, v0, m0_kg: float, duration_s: float, direction: str, thrust_n: float, isp_s: float,
                   a1: float = 0.0, a2: float = 0.0, sun_only: bool = False, t0_unix: float = 0.0,
                   m_dry_kg: float | None = None):
    """Finite burn from state (r0, v0) in TEME. Returns times (s from ignition), the deviation of the
    powered orbit from the reference orbit without thrust (dr (n, 3) km, dv (n, 3) km/s), the mass (n) kg and
    whether thrust was on (n, bool). The thrust direction follows the powered orbit (attitude relative to the orbit).
    sun_only: electric propulsion, thrust only in sunlight (t0_unix = ignition time, for the Sun position).
    m_dry_kg: propellant is empty at this mass, no thrust after that."""
    if direction not in DIRECTIONS:
        raise ValueError(f"unknown thrust direction {direction}")
    n = max(10, min(math.ceil(duration_s), MAX_STEPS))
    h = duration_s / n
    mdot = thrust_n / (isp_s * G0)                       # kg/s
    m_min = -math.inf if m_dry_kg is None else m_dry_kg
    # row 0: with thrust, row 1: without. Columns: r (3), v (3), mass
    y = np.array([[*r0, *v0, m0_kg], [*r0, *v0, m0_kg]], dtype=float)

    def thrusting(t, y):
        return y[0, 6] > m_min and (not sun_only or bool(is_sunlit(y[0, :3], t0_unix + t)))

    def deriv(t, y):
        a = gravity(y[:, :3])
        dm = 0.0
        if thrusting(t, y):
            a[0] += thrust_direction(y[0, :3], y[0, 3:6], direction, a1, a2) * (thrust_n / y[0, 6] / 1000.0)  # km/s²
            dm = -mdot
        return np.concatenate([y[:, 3:6], a, [[dm], [0.0]]], axis=1)

    tt = np.linspace(0.0, duration_s, n + 1)
    out = np.empty((n + 1, 6))
    mass = np.empty(n + 1)
    on = np.empty(n + 1, bool)
    out[0], mass[0], on[0] = 0.0, m0_kg, thrusting(0.0, y)
    for i in range(n):                                    # classic 4th-order Runge-Kutta
        t = tt[i]
        k1 = deriv(t, y)
        k2 = deriv(t + h / 2, y + h / 2 * k1)
        k3 = deriv(t + h / 2, y + h / 2 * k2)
        k4 = deriv(t + h, y + h * k3)
        y = y + h / 6 * (k1 + 2 * k2 + 2 * k3 + k4)
        y[0, 6] = max(y[0, 6], min(m_min, m0_kg))         # not below the dry mass
        out[i + 1] = y[0, :6] - y[1, :6]
        mass[i + 1], on[i + 1] = y[0, 6], thrusting(tt[i + 1], y)
    return tt, out[:, :3], out[:, 3:], mass, on


def fire_spans(t0: float, tt: np.ndarray, on: np.ndarray) -> list[list[float]]:
    """Time spans [start, end] (Unix s) with thrust on: one for chemical propulsion,
    several for electric (pause in the Earth's shadow)."""
    spans, start = [], None
    for x, o in zip(tt, on):
        if o and start is None:
            start = x
        elif not o and start is not None:
            spans.append([t0 + start, t0 + x])
            start = None
    if start is not None:
        spans.append([t0 + start, t0 + tt[-1]])
    return [s for s in spans if s[1] > s[0]]


# ---- State vector → SGP4 elements ----------------------------------------------------------------------------
def _equinoctial(r, v) -> np.ndarray:
    """(a, h, k, p, q, λ): equinoctial elements, well defined even for nearly circular orbits.
    h, k = eccentricity vector, p, q = orientation of the orbital plane, λ = mean longitude."""
    r, v = np.asarray(r, float), np.asarray(v, float)
    rn, v2 = np.linalg.norm(r), v @ v
    a = 1.0 / (2.0 / rn - v2 / MU)
    w = np.cross(r, v)
    w /= np.linalg.norm(w)
    p, q = w[0] / (1 + w[2]), -w[1] / (1 + w[2])
    den = 1 + p * p + q * q
    f = np.array([1 - p * p + q * q, 2 * p * q, -2 * p]) / den
    g = np.array([2 * p * q, 1 + p * p - q * q, 2 * q]) / den
    e_vec = ((v2 - MU / rn) * r - (r @ v) * v) / MU
    k, h = e_vec @ f, e_vec @ g
    L = math.atan2(r @ g, r @ f)                         # true longitude
    e, lp = math.hypot(h, k), math.atan2(h, k)          # lp = longitude of perigee
    nu = L - lp
    E = 2 * math.atan2(math.sqrt(1 - e) * math.sin(nu / 2), math.sqrt(1 + e) * math.cos(nu / 2))
    lam = E - e * math.sin(E) + lp                       # mean longitude
    return np.array([a, h, k, p, q, lam])


def osculating(r, v) -> dict:
    """Osculating Keplerian elements and derived quantities from a state vector (TEME, km and km/s).
    Angles in degrees, lengths in km, velocities in km/s. Apogee/perigee height above the equatorial radius
    (WGS72 as SGP4). Plus the directions for the 3D view: perigee (eccentricity vector), ascending
    node and orbit normal, each as a unit vector in TEME."""
    r, v = np.asarray(r, float), np.asarray(v, float)
    rn, vn = float(np.linalg.norm(r)), float(np.linalg.norm(v))
    h = np.cross(r, v)
    hn = float(np.linalg.norm(h))
    node = np.cross([0.0, 0.0, 1.0], h)
    nn = float(np.linalg.norm(node))
    ev = ((vn ** 2 - MU / rn) * r - float(r @ v) * v) / MU
    e = float(np.linalg.norm(ev))
    a = 1.0 / (2.0 / rn - vn ** 2 / MU)
    inc = math.degrees(math.acos(max(-1.0, min(1.0, h[2] / hn))))
    n_hat = node / nn if nn > 1e-9 else np.array([1.0, 0.0, 0.0])          # equatorial orbit: node undefined
    e_hat = ev / e if e > 1e-9 else n_hat                                   # circular orbit: perigee undefined
    raan = math.degrees(math.atan2(n_hat[1], n_hat[0])) % 360.0
    ang = lambda x, y: math.degrees(math.acos(max(-1.0, min(1.0, float(x @ y)))))   # noqa: E731
    argp = ang(n_hat, e_hat)
    if e_hat[2] < 0:
        argp = 360.0 - argp
    nu = ang(e_hat, r / rn)
    if float(r @ v) < 0:
        nu = 360.0 - nu
    rp, ra = a * (1 - e), a * (1 + e)
    period = 2 * math.pi * math.sqrt(a ** 3 / MU)
    return dict(a=a, e=e, inc=inc, raan=raan, argp=argp, nu=nu, r=rn, v=vn, v_circ=math.sqrt(MU / rn),
                v_peri=math.sqrt(MU * (2 / rp - 1 / a)), v_apo=math.sqrt(MU * (2 / ra - 1 / a)),
                rp=rp, ra=ra, h_peri=rp - RE, h_apo=ra - RE, period_min=period / 60.0, rev_day=86400.0 / period,
                energy=-MU / (2 * a), fpa=math.degrees(math.asin(max(-1.0, min(1.0, float(r @ v) / (rn * vn))))),
                dir_peri=e_hat.tolist(), dir_node=n_hat.tolist(), dir_normal=(h / hn).tolist())


def _satrec(x: np.ndarray, epoch_unix: float, template: Satrec) -> Satrec:
    a, h, k, p, q, lam = x
    e = math.hypot(h, k)
    lp = math.atan2(h, k)
    raan = math.atan2(p, q)
    inc = 2 * math.atan(math.hypot(p, q))
    tau = 2 * math.pi
    s = Satrec()
    s.sgp4init(WGS72, "i", template.satnum, epoch_unix / 86400.0 + 7306.0,   # days since 1949-12-31 0h UT
               template.bstar, template.ndot, template.nddot, e, (lp - raan) % tau, inc, (lam - lp) % tau,
               math.sqrt(MU / a ** 3) * 60.0, raan % tau)
    return s


def fit_elements(r, v, epoch_unix: float, template: Satrec, tol_km: float = 1e-5) -> Satrec:
    """Find SGP4 elements (epoch = epoch_unix) that give exactly the state (r, v) in TEME.
    Fixed-point iteration: feed back the element difference between target and SGP4 result. Converges
    quickly, because SGP4 deviates only slightly (short-periodic perturbations) from the Kepler orbit."""
    target = _equinoctial(r, v)
    x = target.copy()
    for _ in range(50):
        s = _satrec(x, epoch_unix, template)
        err, r1, v1 = s.sgp4_tsince(0.0)
        if err:
            raise ValueError(f"SGP4 error {err} while fitting the orbit")
        if np.linalg.norm(np.subtract(r1, r)) < tol_km and np.linalg.norm(np.subtract(v1, v)) < tol_km * 1e-3:
            return s
        d = target - _equinoctial(r1, v1)
        d[5] = (d[5] + math.pi) % (2 * math.pi) - math.pi
        x = x + d
    raise ValueError("orbit fit does not converge")


def _sgp(sat: Satrec, u: np.ndarray):
    """SGP4 directly (without Skyfield time objects, therefore fast): TEME (r, v) as (3, n), km and km/s.
    Julian date from Unix time, split into whole days + fraction (as Skyfield passes it to SGP4)."""
    jd = u / 86400.0 + 2440587.5
    whole = np.floor(jd)
    _, r, v = sat.sgp4_array(whole, jd - whole)       # NaN on SGP4 errors (e.g. decayed)
    return r.T, v.T


def gmst(u: np.ndarray) -> np.ndarray:
    """Greenwich mean sidereal time (IAU 1982, as in SGP4), rad. Rotates TEME into the Earth-fixed frame."""
    t = (u / 86400.0 + 2440587.5 - 2451545.0) / 36525.0
    sec = -6.2e-6 * t ** 3 + 0.093104 * t ** 2 + (876600.0 * 3600 + 8640184.812866) * t + 67310.54841
    return np.radians(sec / 240.0) % (2 * np.pi)


# ---- Timeline of the simulated orbit ---------------------------------------------------------------------------
@dataclass
class Fit:
    """From t0 on: simulated = TLE + (B - R). B, R = None: no deviation (start)."""
    t0: float
    B: Satrec | None = None
    R: Satrec | None = None


@dataclass
class Arc:
    """During a burn [t0, t1]: simulated = orbit before the burn (base) + integrated deviation."""
    t0: float
    t1: float
    base: Fit
    tt: np.ndarray
    dr: np.ndarray
    dv: np.ndarray
    burn: dict = field(default_factory=dict)


class OrbitModel:
    """Real and simulated orbit of a satellite."""

    def __init__(self, sat: EarthSatellite):
        self.real = sat
        self.reset()

    def reset(self):
        self.timeline: list = [Fit(-math.inf)]
        self.version = next(_VERSIONS)                     # new on every change (for caches and the browser)

    @property
    def maneuvered(self) -> bool:
        return len(self.timeline) > 1 or self.timeline[0].B is not None

    def collapse(self):
        """After a time jump back: the satellite keeps its current orbit, also for earlier times
        (like the rest of the on-board state). The history of maneuvers is discarded."""
        last = self.timeline[-1]
        if isinstance(last, Arc):
            raise ValueError("burn in progress")
        if len(self.timeline) > 1:
            self.timeline = [Fit(-math.inf, last.B, last.R)]
            self.version = next(_VERSIONS)

    # ---- Evaluation --------------------------------------------------------------------------------------------
    @staticmethod
    def _fit_dev(fit: Fit, u: np.ndarray):
        if fit.B is None:
            return 0.0, 0.0
        rb, vb = _sgp(fit.B, u)
        rr, vr = _sgp(fit.R, u)
        return rb - rr, vb - vr

    def teme(self, u, real: bool = False):
        """Simulated (or real) orbit in TEME: (r, v) as (3, n), km and km/s."""
        u = np.atleast_1d(np.asarray(u, float))
        r, v = _sgp(self.real.model, u)
        if real or not self.maneuvered:
            return r, v
        starts = np.array([s.t0 for s in self.timeline])
        idx = np.searchsorted(starts, u, side="right") - 1
        for i, seg in enumerate(self.timeline):
            m = idx == i
            if not m.any():
                continue
            fit = seg.base if isinstance(seg, Arc) else seg
            dr, dv = self._fit_dev(fit, u[m])
            if isinstance(seg, Arc):
                x = u[m] - seg.t0
                dr = dr + np.array([np.interp(x, seg.tt, seg.dr[:, j]) for j in range(3)])
                dv = dv + np.array([np.interp(x, seg.tt, seg.dv[:, j]) for j in range(3)])
            r[:, m] += dr
            v[:, m] += dv
        return r, v

    def gcrs(self, u, real: bool = False):
        """(r, v) in GCRS (exactly as Skyfield), (3, n), km and km/s. For single points in time."""
        u = np.atleast_1d(np.asarray(u, float))
        r, v = self.teme(u, real)
        R = _T(TEME.rotation_at(unix_to_ts(u)))
        return mxv(R, r), mxv(R, v)

    def ecef_km(self, u, real: bool = False) -> np.ndarray:
        """Earth-fixed position (3, n) in km, fast: rotate TEME by sidereal time (as usual for SGP4 tracking,
        without polar motion, accurate to a few meters). For many points in time: pass search, orbit for Cesium."""
        u = np.atleast_1d(np.asarray(u, float))
        r, _ = self.teme(u, real)
        g = gmst(u)
        c, s = np.cos(g), np.sin(g)
        return np.array([c * r[0] + s * r[1], -s * r[0] + c * r[1], r[2]])

    def geocentric(self, u, real: bool = False):
        """Skyfield position (Geocentric) of the simulated (or real) orbit, for altitude, foot point, azimuth/elevation."""
        t = unix_to_ts(u)
        r, v = self.gcrs(u, real)
        if np.ndim(u) == 0:
            r, v = r[:, 0], v[:, 0]
        return build_position(r / AU_KM, v / AU_KM * DAY_S, t, center=399)


    def _fit_at(self, u: float) -> Fit:
        seg = [s for s in self.timeline if s.t0 <= u][-1]
        return seg.base if isinstance(seg, Arc) else seg

    # ---- Maneuvers --------------------------------------------------------------------------------------------
    def burn(self, t_fire: float, duration_s: float, direction: str, m0_kg: float, thrust_n: float = THRUST_N,
             isp_s: float = ISP_S, a1: float = 0.0, a2: float = 0.0, sun_only: bool = False,
             m_dry_kg: float | None = None) -> dict:
        """Insert a burn from t_fire. Returns key figures (burnout, Δv, propellant used,
        spans with thrust). If the propellant runs out (m_dry_kg reached), the burn ends there (depleted)."""
        base = self._fit_at(t_fire)
        r0, v0 = (x[:, 0] for x in self.teme(t_fire))
        tt, dr, dv, mass, on = integrate_burn(r0, v0, m0_kg, duration_s, direction, thrust_n, isp_s, a1, a2,
                                              sun_only, t_fire, m_dry_kg)
        depleted = m_dry_kg is not None and mass[-1] <= m_dry_kg + 1e-9
        if depleted:                                        # burnout as soon as the tank is empty
            k = int(np.argmax(mass <= m_dry_kg + 1e-9))
            k = max(k, 1)
            tt, dr, dv, mass, on = tt[:k + 1], dr[:k + 1], dv[:k + 1], mass[:k + 1], on[:k + 1]
            on[-1] = False
            duration_s = float(tt[-1])
        te = t_fire + duration_s
        # State at burnout: old orbit + effect of the burn. Plus the TLE orbit at the same time.
        t = np.array([te])
        rr, vr = _sgp(self.real.model, t)
        db, dvb = self._fit_dev(base, t)
        rs, vs = (rr + db)[:, 0] + dr[-1], (vr + dvb)[:, 0] + dv[-1]
        model = self.real.model
        B = fit_elements(rs, vs, te, model)
        R = fit_elements(rr[:, 0], vr[:, 0], te, model)
        m1 = float(mass[-1])
        info = dict(t_fire=t_fire, t_end=te, duration_s=duration_s, direction=direction, thrust_n=thrust_n,
                    isp_s=isp_s, m0_kg=m0_kg, a1=a1, a2=a2, sun_only=sun_only, m_dry_kg=m_dry_kg,
                    prop_kg=m0_kg - m1, dv_act=isp_s * G0 * math.log(m0_kg / m1), depleted=bool(depleted),
                    spans=fire_spans(t_fire, tt, on))
        info["fire_s"] = sum(b - a for a, b in info["spans"])
        self.timeline = [s for s in self.timeline if s.t0 < t_fire] + [Arc(t_fire, te, base, tt + 0.0, dr, dv, info),
                                                                       Fit(te, B, R)]
        self.version = next(_VERSIONS)
        return info

    def cut_burn(self, t_stop: float) -> dict | None:
        """End a running burn at t_stop (abort): recompute with a shorter burn duration."""
        arcs = [s for s in self.timeline if isinstance(s, Arc) and s.t0 <= t_stop < s.t1]
        if not arcs:
            return None
        b = arcs[-1].burn
        d = t_stop - b["t_fire"]
        self.timeline = [s for s in self.timeline if s.t0 < b["t_fire"]]
        if d < 0.5:                                         # practically not fired
            self.version = next(_VERSIONS)
            return dict(b, t_end=b["t_fire"], duration_s=0.0, prop_kg=0.0, dv_act=0.0, depleted=False, spans=[],
                        fire_s=0.0)
        return self.burn(b["t_fire"], d, b["direction"], b["m0_kg"], b["thrust_n"], b["isp_s"], b["a1"], b["a2"],
                         b["sun_only"], b["m_dry_kg"])

    # ---- Key figures for flight dynamics ------------------------------------------------------------------------
    @staticmethod
    def _mean(m: Satrec) -> dict:
        a_km = m.a * m.radiusearthkm
        return dict(apogee=m.alta * m.radiusearthkm, perigee=m.altp * m.radiusearthkm,
                    inc=math.degrees(m.inclo), period=2 * math.pi * math.sqrt(a_km ** 3 / m.mu) / 60.0)

    def elements(self, u: float) -> tuple[dict, dict]:
        """Mean orbital elements (apogee/perigee height km, inclination °, period min): (simulated, TLE)."""
        tle = self._mean(self.real.model)
        fit = self._fit_at(u)
        if fit.B is None:
            return dict(tle), tle
        b, r = self._mean(fit.B), self._mean(fit.R)
        return {k: tle[k] + b[k] - r[k] for k in tle}, tle

    def deviation(self, u: float) -> dict:
        """Deviation simulated − TLE in km, split into radial / along-track (direction of flight) / cross-track (orbit normal)."""
        rs, _ = self.gcrs(u)
        rr, vr = self.gcrs(u, real=True)
        rs, rr, vr = rs[:, 0], rr[:, 0], vr[:, 0]
        d = rs - rr
        R = rr / np.linalg.norm(rr)
        N = np.cross(rr, vr)
        N /= np.linalg.norm(N)
        T = np.cross(N, R)
        return dict(total=float(np.linalg.norm(d)), radial=float(d @ R), along=float(d @ T), cross=float(d @ N))
