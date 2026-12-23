"""Digital twin of a satellite (mc-sim), plus ground station.

What is simulated:
  * Two orbits (flyby/orbit.py): the real TLE orbit and the simulated one that changes with every burn.
    Contact, passes, GPS position and Sun/shadow apply to the simulated orbit.
  * State of the satellite: battery, solar arrays, thruster with burn preparation (heater for catalyst bed,
    cathode or valves), attitude control (slew into burn attitude), transmitter, on-board computer (OBC).
    Propulsion and bus come from a fixed propulsion profile (flyby/propulsion.py) that matches the satellite.
  * Maneuvers as in real operations: prepare, fire now or schedule with a time tag (runs on board, even
    without contact), check of the preconditions at ignition, scatter of thrust and pointing.
    Electric thrusters push only in sunlight; in the Earth's shadow the burn pauses.
  * Radio link: TM goes to Yamcs via UDP (port 10015), TC comes from Yamcs (port 10025).
    Without contact commands are lost, with the transmitter off no TM arrives.
  * Simulation clock: real time (speed 1), time lapse (speed > 1), pause (0), jump to the next pass.

Control (local only, for flyby.server), all JSON:
  GET  /status                      clock, contact, next pass, state, orbit comparison
  GET  /orbit?t0=…&hours=12&step=30 Earth-fixed orbit points (simulated and TLE) + burn locations, for Cesium
  GET  /passes?n=5&hours=48         next passes from the simulated orbit (after maneuvers with offset to the TLE)
  GET  /elements                    orbital elements (osculating) + one revolution inertial (TEME), simulated and TLE
  POST /scenario {tle:[name,l1,l2], lat, lon, alt_m?, min_el?, time?, speed?, profile?}   new satellite/site
                 (profile only for tests and development; the control room leaves it out: propulsion matches the satellite)
  POST /clock    {speed?, time?, jump?: "next_aos"|"prev_aos", lead_s?, not_before?, not_after?}                    speed/time
  POST /reset    {}                                                              state back to the start
  POST /anomalies {on: bool}                                                     switch (no effect yet)

Start without flyby.server, e.g. ISS over Munich, straight to the next pass:
  python -m flyby.sat_sim --norad 25544 --lat 48.14 --lon 11.58 --jump-to-aos
"""
from __future__ import annotations

import argparse
import json
import math
import socket
import threading
import time
import urllib.request
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import random
from urllib.parse import parse_qs, urlparse

import numpy as np
from skyfield.api import EarthSatellite, wgs84

from flyby import orbit, propulsion, tmtc
from flyby.orbit import is_sunlit, ts, unix_to_ts

R_EARTH_KM = orbit.R_EARTH_KM

# ---- Model values that apply to all profiles. Propulsion and power budget: flyby/propulsion.py -----------------
PANEL_DEG_PER_S = 3.0        # 30 s to deploy or stow
REBOOT_S = 10.0              # the on-board computer is silent this long
MAX_TIMETAG_S = 7 * 86400    # time tag at most this far ahead
MAX_SPEED = 1000.0
ACTIVE = ("ARMED", "SLEW", "FIRING")      # maneuver running or scheduled (BURN_CANCEL possible)


def iso(u: float | None) -> str | None:
    return None if u is None else datetime.fromtimestamp(u, timezone.utc).isoformat(timespec="seconds")


def check_tle_line(line: str, n: int) -> str:
    """Check a TLE line: 69 characters, correct line number, checksum (digit sum mod 10, '-' counts 1)."""
    line = line.strip()
    if len(line) != 69 or not line.startswith(f"{n} "):
        raise ValueError(f"TLE line {n}: expected 69 characters, starting with '{n} '")
    total = sum(int(c) if c.isdigit() else (c == "-") for c in line[:68])
    if not line[68].isdigit() or total % 10 != int(line[68]):
        raise ValueError(f"TLE line {n}: checksum does not match")
    return line


class Geometry:
    """Orbit and visibility for one satellite and one ground station. Computed with the simulated orbit."""
    SAMPLED = False           # True: always search passes by sampling, not only after maneuvers

    def __init__(self, tle: list[str], lat: float, lon: float, alt_m: float = 0.0, min_el: float = 10.0):
        name, l1, l2 = tle
        self.sat = EarthSatellite(check_tle_line(l1, 1), check_tle_line(l2, 2), name.strip()[:40], ts)
        if not np.isfinite(self.sat.at(ts.now()).position.km).all():
            raise ValueError("TLE cannot be propagated (SGP4 error)")
        self.name, self.norad = name.strip(), int(self.sat.model.satnum)
        self.station = wgs84.latlon(lat, lon, alt_m)
        self.lat, self.lon, self.alt_m, self.min_el = lat, lon, alt_m, min_el
        self.orbit = orbit.OrbitModel(self.sat)
        self.station_ecef = self.station.itrs_xyz.km
        self.up = self._up(lat, lon)
        self._ev_cache = None

    @staticmethod
    def _up(lat: float, lon: float) -> np.ndarray:
        """Unit vector to the zenith, Earth-fixed."""
        la, lo = math.radians(lat), math.radians(lon)
        return np.array([math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la)])

    def at(self, u: float) -> dict:
        t = unix_to_ts(u)
        geo = self.orbit.geocentric(u)
        sub = wgs84.geographic_position_of(geo)
        el, az, dist = (geo - self.station.at(t)).altaz()
        return dict(latitude=sub.latitude.degrees, longitude=sub.longitude.degrees, altitude=sub.elevation.km,
                    sunlit=bool(is_sunlit(geo.position.km, u)), gs_elevation=el.degrees, gs_azimuth=az.degrees,
                    gs_range=dist.km, contact=bool(el.degrees >= self.min_el))

    def sunlit_many(self, u: np.ndarray) -> np.ndarray:
        r, _ = self.orbit.teme(u)            # TEME is good enough for the shadow (difference to GCRS < 0.5°)
        return is_sunlit(r, u)

    def contact_margin(self, u: np.ndarray, real: bool = False) -> np.ndarray:
        """Degrees above the elevation from which there is contact (negative = no contact), real = on the TLE orbit."""
        rho = self.orbit.ecef_km(u, real) - self.station_ecef[:, None]
        return np.degrees(np.arcsin((rho * self.up[:, None]).sum(axis=0) / np.linalg.norm(rho, axis=0))) - self.min_el

    def elevation_many(self, u: np.ndarray) -> np.ndarray:
        """Elevation (degrees) above the station for many points in time, fast via Earth-fixed coordinates."""
        rho = self.orbit.ecef_km(u) - self.station_ecef[:, None]
        return np.degrees(np.arcsin((rho * self.up[:, None]).sum(axis=0) / np.linalg.norm(rho, axis=0)))

    def _events(self, u0: float, u1: float) -> list[tuple[float, int]]:
        """Rises (0) and sets (2) above min_el between u0 and u1.
        Without maneuvers: Skyfield's find_events (exact, like the pass list). After that: sample the elevation every 10 s
        and fit the crossings with min_el linearly (accurate to about 1 s), result cached."""
        if not self.orbit.maneuvered and not self.SAMPLED:
            return self._tle_events(u0, u1)
        c = self._ev_cache
        if not (c and c[0] == self.orbit.version and c[1] <= u0 and u1 <= c[2]):
            a = math.floor(u0 / 3600) * 3600
            b = a + max(u1 - u0, 48 * 3600) + 7200
            uu = np.arange(a, b + 10, 10.0)
            c = self._ev_cache = (self.orbit.version, a, b, self._crossings(uu, self.contact_margin(uu)))
        return [(x, e) for x, e in c[3] if u0 <= x <= u1]

    @staticmethod
    def _crossings(uu: np.ndarray, el: np.ndarray) -> list[tuple[float, int]]:
        """Points in time where el changes its sign: rises (0) and sets (2), linear between the samples."""
        up, ev = el >= 0, []
        for i in np.nonzero(up[:-1] != up[1:])[0]:
            f = el[i] / (el[i] - el[i + 1])
            ev.append((float(uu[i] + (uu[i + 1] - uu[i]) * f), 0 if up[i + 1] else 2))
        return ev

    def _tle_events(self, u0: float, u1: float) -> list[tuple[float, int]]:
        """Rises (0) and sets (2) on the TLE orbit."""
        times, events = self.sat.find_events(self.station, unix_to_ts(u0), unix_to_ts(u1), altitude_degrees=self.min_el)
        return [(tt.utc_datetime().timestamp(), int(e)) for tt, e in zip(times, events) if e != 1]

    def next_pass(self, u: float, hours: float = 48) -> tuple[float | None, float | None]:
        """(AOS, LOS) of the current or next pass in Unix seconds."""
        secs = self._events(u, u + hours * 3600)
        aos = los = None
        if (not secs or secs[0][1] != 0) and self.at(u)["contact"]:   # we are already in the middle of a pass (GEO: always)
            aos = u
        for s, e in secs:
            if e == 0 and aos is None:
                aos = s
            elif e == 2 and aos is not None:
                los = s
                break
        return aos, los

    def passes(self, u: float, n: int = 5, hours: float = 48) -> list[dict]:
        """The next n passes from u on the simulated orbit, a running pass first (now=True).
        Per pass: AOS, LOS, duration, highest elevation (sampled every 5 s, peak by parabola). After maneuvers also tle_shift_s:
        by how many seconds the AOS differs from the matching pass of the TLE orbit (None = no TLE pass within ±15 min).
        GEO without rises and sets, but in view: one entry with los=None (always visible)."""
        ev = self._events(u - 3 * 3600, u + hours * 3600)     # 3 h back: start of a running pass
        out, aos = [], None
        for x, e in ev:
            if e == 0:
                aos = x
            elif aos is not None:
                if x > u:
                    uu = np.append(np.arange(aos, x, 5.0), x)
                    el = self.elevation_many(uu)
                    i = int(np.argmax(el))
                    top, t_top = float(el[i]), float(uu[i])
                    if 0 < i < len(el) - 1:               # parabola through the three points around the maximum
                        a, b, c = el[i - 1], el[i], el[i + 1]
                        if a - 2 * b + c < 0:
                            d = 0.5 * (a - c) / (a - 2 * b + c)
                            top, t_top = float(b - 0.25 * (a - c) * d), float(uu[i] + 5.0 * d)
                    out.append(dict(aos=aos, los=x, duration_s=x - aos, max_el=top, t_max=t_top,
                                    now=aos <= u, tle_shift_s=None))
                    if len(out) == n:
                        break
                aos = None
        if not ev and self.at(u)["contact"]:
            return [dict(aos=None, los=None, duration_s=None, max_el=self.at(u)["gs_elevation"], t_max=None,
                         now=True, tle_shift_s=None)]
        if self.orbit.maneuvered and out:
            rises = [x for x, e in self._tle_events(out[0]["aos"] - 900, out[-1]["aos"] + 900) if e == 0]
            for p in out:
                near = min(rises, key=lambda r: abs(r - p["aos"]), default=None)
                if near is not None and abs(near - p["aos"]) <= 900:
                    p["tle_shift_s"] = p["aos"] - near
        return out

    def prev_pass(self, u: float, hours: float = 48, not_before: float | None = None) -> float | None:
        """AOS of the last pass that started before the current or next pass (not before not_before)."""
        t0 = u - hours * 3600 if not_before is None else max(u - hours * 3600, not_before)
        if t0 >= u:
            return None
        rises = [x for x, e in self._events(t0, u) if e == 0]
        if rises and self.at(u)["contact"]:          # in the middle of a pass: skip its own start
            rises.pop()
        return rises[-1] if rises else None


class CircleGeometry(Geometry):
    """What spectators may know: the ground station lies somewhere in a circle, its place stays with the operator.

    Directions and distance count from the center of the circle. There is contact only while every place in the circle
    sees the satellite, so the station has contact then as well. Beginning and end follow from the circle alone and
    tell nothing more about the station. Shares the orbit with the real geometry (burns count here too)."""
    SAMPLED = True
    RIM = 16                  # points on the rim
    MARGIN = 0.1              # degrees, for the height of the station and small differences between the two formulas

    def __init__(self, geo: Geometry, lat: float, lon: float, radius_km: float):
        self.sat, self.name, self.norad, self.orbit, self.min_el = geo.sat, geo.name, geo.norad, geo.orbit, geo.min_el
        self.lat, self.lon, self.alt_m, self.radius_km = lat, lon, 0.0, radius_km
        self.station = wgs84.latlon(lat, lon)
        self.station_ecef, self.up = self.station.itrs_xyz.km, self._up(lat, lon)
        # Polygon around the circle, not inside it (1/cos), plus 1 % because the Earth is not a sphere
        d = radius_km * 1.01 / math.cos(math.pi / self.RIM) / 6371.0
        la, lo = math.radians(lat), math.radians(lon)
        self.rim = []
        for i in range(self.RIM):
            b = 2 * math.pi * i / self.RIM
            la2 = math.asin(math.sin(la) * math.cos(d) + math.cos(la) * math.sin(d) * math.cos(b))
            lo2 = lo + math.atan2(math.sin(b) * math.sin(d) * math.cos(la), math.cos(d) - math.sin(la) * math.sin(la2))
            la2, lo2 = math.degrees(la2), (math.degrees(lo2) + 180) % 360 - 180
            self.rim.append((wgs84.latlon(la2, lo2).itrs_xyz.km, self._up(la2, lo2)))
        self._ev_cache = None

    def contact_margin(self, u, real: bool = False):
        r, low = self.orbit.ecef_km(u, real), None
        for place, up in self.rim:
            rho = r - place[:, None]
            s = (rho * up[:, None]).sum(axis=0) / np.linalg.norm(rho, axis=0)
            low = s if low is None else np.minimum(low, s)
        return np.degrees(np.arcsin(low)) - self.min_el - self.MARGIN

    def at(self, u: float) -> dict:
        return dict(super().at(u), contact=bool(self.contact_margin(u)[0] >= 0))

    def _tle_events(self, u0: float, u1: float):
        uu = np.arange(u0, u1 + 10, 10.0)
        return self._crossings(uu, self.contact_margin(uu, real=True))


class Clock:
    """Simulation time = start time + elapsed real time × speed."""

    def __init__(self, t0: float, speed: float = 1.0):
        self.set(t0, speed)

    def now(self) -> float:
        return self.base_sim + (time.monotonic() - self.base_wall) * self.speed

    def set(self, t: float | None = None, speed: float | None = None):
        cur = self.now() if hasattr(self, "base_sim") else 0.0
        self.base_sim = cur if t is None else t
        self.base_wall = time.monotonic()
        if speed is not None:
            self.speed = speed


@dataclass
class State:
    """On-board state. The field names match the HK parameters in flyby/tmtc.py.
    prof: propulsion profile (propulsion + bus); start values for propellant, mass etc. come from it (__post_init__)."""
    obc_mode: str = "NOMINAL"
    uptime_s: float = 0.0
    boot_count: int = 1
    error_count: int = 0
    battery_soc: float = 80.0
    battery_voltage: float = 8.0
    solar_power: float = 0.0
    load_power: float = 0.0
    panel_state: str = "DEPLOYED"
    panel_angle: float = 90.0
    thruster_state: str = "OFF"
    propellant: float = 100.0
    prop_mass: float = 0.0
    sc_mass: float = 0.0
    delta_v: float = 0.0
    dv_remaining: float = 0.0
    prop_profile: str = propulsion.DEFAULT
    prop_thrust: float = 0.0
    prop_isp: float = 0.0
    prop_ready: str = "NOT_READY"
    prop_ready_reason: str = "NONE"
    prep_temp: float = 15.0
    prep_min: float = 0.0
    prep_state: str = "OFF"
    att_mode: str = "SUN"
    burn_state: str = "IDLE"
    burn_direction: str = "PROGRADE"
    burn_duration: float = 0.0
    burn_countdown: float = 0.0
    burn_dv_plan: float = 0.0
    burn_dv_act: float = 0.0
    last_burn_result: str = "NONE"
    tx_state: str = "ON"
    tm_count: int = 0
    tc_count: int = 0
    last_tc: str = "NONE"
    last_tc_result: str = "NONE"
    mnv: dict | None = None     # internal: running maneuver (times, scatter, result of the orbit computation)
    reboot_left: float = 0.0    # internal: reboot still running
    prof: propulsion.Profile = field(default=propulsion.PROFILES[propulsion.DEFAULT], repr=False)

    INTERNAL = ("mnv", "reboot_left", "prof")   # not in status and telemetry

    def __post_init__(self):
        p = self.prof
        self.prop_profile, self.prop_thrust, self.prop_isp = p.key, p.thrust_n, p.isp_s
        self.prop_mass, self.sc_mass = p.prop_kg, p.dry_kg + p.prop_kg
        self.propellant = 100.0 if p.prop_kg > 0 else 0.0
        self.dv_remaining = p.dv_remaining(p.prop_kg)
        self.prep_temp = p.prep.env_c if p.prep else 15.0
        self.prep_min = p.prep.min_c if p.prep else 0.0
        self.battery_voltage = self._voltage()
        self.update_ready()

    def _voltage(self) -> float:
        b = self.prof.bus
        return b.v_empty + (b.v_full - b.v_empty) * self.battery_soc / 100

    def readiness(self) -> str:
        """Why the thruster could not fire right now ("NONE" = ready). Same order as the
        THRUSTER_FIRE check on board (SatSim._execute). Goes into telemetry as prop_ready_reason,
        Yamcs and the panel use it to lock firing already on the ground."""
        p = self.prof
        if not p.has_thruster:
            return "NO_THRUSTER"
        if self.reboot_left > 0:
            return "REBOOT"
        if self.obc_mode == "SAFE":
            return "SAFE_MODE"
        if self.mnv is not None:
            return "BUSY"
        if self.prop_mass <= 1e-6:
            return "NO_PROPELLANT"
        if self.battery_soc < p.min_soc:
            return "LOW_POWER"
        if p.prep and self.prep_temp < p.prep.min_c:
            return "PREP_COLD"
        return "NONE"

    def update_ready(self):
        self.prop_ready_reason = self.readiness()
        self.prop_ready = "READY" if self.prop_ready_reason == "NONE" else "NOT_READY"

    def set_propellant(self, prop_kg: float):
        """Set the propellant, derive mass, fill level and remaining Δv from it."""
        p = self.prof
        self.prop_mass = max(0.0, prop_kg)
        self.sc_mass = p.dry_kg + self.prop_mass
        self.propellant = 100.0 * self.prop_mass / p.prop_kg if p.prop_kg > 0 else 0.0
        self.dv_remaining = p.dv_remaining(self.prop_mass)

    def step(self, dt: float, sunlit: bool):
        """Advance the state by dt seconds (simulation time). Maneuver phases change only between
        two calls (SatSim splits the steps at these points in time), within a step they are fixed."""
        if dt <= 0:
            return
        p, bus = self.prof, self.prof.bus
        if self.reboot_left > 0:
            self.reboot_left -= dt
            if self.reboot_left <= 0:            # reboot done: starts safely in SAFE mode, transmitter on
                self.reboot_left, self.uptime_s = 0.0, 0.0
                self.obc_mode, self.tx_state = "SAFE", "ON"
        else:
            self.uptime_s += dt

        if self.panel_state == "DEPLOYING":
            self.panel_angle = min(90.0, self.panel_angle + PANEL_DEG_PER_S * dt)
            if self.panel_angle >= 90.0:
                self.panel_state = "DEPLOYED"
        elif self.panel_state == "STOWING":
            self.panel_angle = max(0.0, self.panel_angle - PANEL_DEG_PER_S * dt)
            if self.panel_angle <= 0.0:
                self.panel_state = "STOWED"

        # Thruster: mass drops with dm/dt = F / (Isp·g0), Δv from the rocket equation (Tsiolkovsky).
        # Electric: in the Earth's shadow the burn pauses (PAUSED), the cathode is kept warm.
        burning = self.burn_state == "FIRING" and self.mnv is not None
        paused = burning and p.sun_only and not sunlit
        firing = burning and not paused and self.prop_mass > 1e-9
        if firing:
            dm = min(self.mnv["mdot"] * dt, self.prop_mass)
            if dm > 0:
                self.delta_v += p.ve * math.log(self.sc_mass / (self.sc_mass - dm))
                self.set_propellant(self.prop_mass - dm)
        self.thruster_state = "FIRING" if firing else "PAUSED" if paused else "OFF"

        # Burn preparation (catalyst bed, cathode, valves): approaches its target temperature exponentially
        heater = (self.prep_state == "ON" or paused) and self.reboot_left <= 0
        if p.prep:
            q = p.prep
            target, tau = ((q.fire_c, q.tau_fire) if firing else (q.heat_c, q.tau_heat) if heater
                           else (q.env_c, q.tau_cool))
            self.prep_temp = target + (self.prep_temp - target) * math.exp(-dt / tau)

        wings = math.sin(math.radians(self.panel_angle))
        pointing = 1.0 if self.att_mode == "SUN" else bus.offpoint
        self.solar_power = (bus.solar_body_w + bus.solar_wings_w * wings) * pointing if sunlit else 0.0
        if self.reboot_left > 0:
            self.load_power = bus.load_reboot_w
        else:
            self.load_power = ((bus.load_nominal_w if self.obc_mode == "NOMINAL" else bus.load_safe_w)
                               + (bus.load_tx_w if self.tx_state == "ON" else 0.0)
                               + (p.fire_w if firing else 0.0) + (p.prep.power_w if heater and p.prep else 0.0))
        self.battery_soc += (self.solar_power - self.load_power) * dt / 3600 / bus.battery_wh * 100
        self.battery_soc = min(100.0, max(0.0, self.battery_soc))
        self.battery_voltage = self._voltage()
        self.update_ready()

    def execute(self, cmd: tmtc.Cmd, args: dict) -> tuple[str, str]:
        """Simple commands without a maneuver → (result, reason). Maneuvers: SatSim._execute."""
        n = cmd.name
        if n == "PING":
            pass
        elif n == "DEPLOY_PANELS":
            if self.panel_state != "DEPLOYED":
                self.panel_state = "DEPLOYING"
        elif n == "STOW_PANELS":
            if self.panel_state != "STOWED":
                self.panel_state = "STOWING"
        elif n == "SET_TX":
            self.tx_state = args["state"]
        elif n == "SET_MODE":
            self.obc_mode = args["mode"]
        elif n == "REBOOT_OBC":
            self.reboot_left = REBOOT_S
            self.boot_count += 1
            self.prep_state = "OFF"              # after the reboot all heaters are off (safe state)
        elif n == "PROP_PREPARE":
            if not self.prof.has_thruster:
                return "REJECTED", "NO_THRUSTER"
            if self.prof.prep is None:           # cold gas, space station: nothing to prepare
                return "REJECTED", "NOT_APPLICABLE"
            self.prep_state = args["state"]
        self.update_ready()
        return "EXECUTED", "NONE"


class SatSim:
    def __init__(self, yamcs_host="127.0.0.1", tm_port=10015, tc_bind="127.0.0.1", tc_port=10025,
                 yamcs_url="http://127.0.0.1:8090", instance="flyby", tick_s=1.0, log=print):
        self.lock = threading.RLock()
        self.tm_addr = (yamcs_host, tm_port)
        self.tm_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.tc_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.tc_sock.bind((tc_bind, tc_port))
        self.tc_sock.settimeout(0.5)
        self.yamcs_url, self.instance, self.tick_s, self.log = yamcs_url.rstrip("/"), instance, tick_s, log
        self.geo: Geometry | None = None
        self.clock = Clock(time.time(), 1.0)
        self.profile = propulsion.PROFILES[propulsion.DEFAULT]
        self.profile_why = "Default"
        self.state = State(prof=self.profile)
        self.anomalies = False
        self.t_last = self.clock.now()
        self.now_geo: dict = {}
        self.fd: dict = {}                  # flight dynamics: orbit comparison simulated ↔ TLE (for GS packet and status)
        self.burns: list[dict] = []         # burns since loading (for Cesium and status)
        self.public: Geometry | None = None # the same satellite as spectators may see it (CircleGeometry), None = hidden
        self.now_pub: dict = {}             # its values at the last tick, with t and since (contact for everyone since)
        self._cw: dict = {}                 # contact windows: geometry → (orbit version, computed at, AOS, LOS)
        self.seq = {apid: 0 for apid in tmtc.PACKETS}
        self.pkt_count = 0
        self.stop = threading.Event()

    # ---- Control -------------------------------------------------------------
    def load_scenario(self, tle, lat, lon, alt_m=0.0, min_el=10.0, t=None, speed=1.0, profile=None, circle=None):
        """New satellite over a ground station. The propulsion belongs to the satellite: profile=None assigns it
        (propulsion.resolve: assignment table, geostationary orbit, otherwise default). A key from
        flyby/propulsion.py forces a profile, only for tests and development (--profile).
        circle: what spectators may know about the station, dict(lat, lon, radius_km). Radius 0 = the station itself
        (not a secret), None = nothing. See CircleGeometry and "public" in status() and passes()."""
        geo = Geometry(tle, lat, lon, alt_m, min_el)          # raises ValueError on a broken TLE
        public = None if circle is None else geo if not circle["radius_km"] else CircleGeometry(geo, **circle)
        if profile is None:
            prof, why = propulsion.resolve(geo.name, geo.norad, geo.sat.model.no_kozai * 1440 / (2 * math.pi))
        else:
            prof, why = propulsion.get(profile), "test option --profile"
        with self.lock:
            self.geo, self.public, self._cw = geo, public, {}
            self.profile, self.profile_why = prof, why
            self.state = State(prof=prof)
            self.burns = []
            self.clock.set(time.time() if t is None else t, speed)
            self.t_last = self.clock.now()
            self.now_geo, self.now_pub = geo.at(self.t_last), {}
            self._update_public()
            self._update_fd()
        self._sync_yamcs_speed(speed)
        self.log(f"[sim] Scenario: {geo.name} ({geo.norad}), speed {speed:g}, "
                 f"propulsion {prof.key} ({why})")


    def _update_public(self):
        """Values for spectators at t_last. since = beginning of the contact that everyone may see (None without)."""
        if self.public is None:
            self.now_pub = {}
            return
        p = self.now_geo if self.public is self.geo else self.public.at(self.t_last)
        since = (self.now_pub.get("since") or self.t_last) if p["contact"] else None
        self.now_pub = dict(p, t=self.t_last, since=since)

    def jump_target(self, aos: float, lead_s: float = 60.0) -> float:
        """Where to jump for a pass: lead_s before AOS. Spectators see the clock after a jump, so with a hidden station
        it counts from the AOS of the whole circle (at most 15 s later) or, if that differs more, from a full minute."""
        if self.public is None or self.public is self.geo:
            return aos - lead_s
        rises = [x for x, e in self.public._events(aos - 1, aos + 15) if e == 0]
        return rises[0] - lead_s if rises else math.floor((aos - lead_s) / 60) * 60.0

    def _next_aos(self, u: float, lead_s: float):
        aos, los = self.geo.next_pass(u)
        # Already in the pass or parked before it (e.g. by the last ⏭): then only the pass after it counts
        if aos is not None and los is not None and self.jump_target(aos, lead_s) <= u + 1:
            aos, _ = self.geo.next_pass(los + 1)
        return aos

    def set_clock(self, speed=None, t=None, jump=None, lead_s=60.0, not_before=None, not_after=None):
        with self.lock:
            self._advance_to(self.clock.now())
            if jump and self.geo is None:
                raise ValueError("no scenario loaded")
            if jump == "next_aos":
                u = self.clock.now()
                aos = self._next_aos(u, lead_s)
                m = self.state.mnv
                slew = self.profile.slew_s
                if aos is not None and m and m["t_fire"] + m["duration"] + slew < aos - lead_s:
                    # Scheduled maneuver before the pass: run it first (changes the orbit), then search the pass again
                    u = m["t_fire"] + m["duration"] + slew + 1
                    self._advance_to(u)
                    self.clock.set(u)
                    aos = self._next_aos(u, lead_s)
                if aos is None:
                    raise ValueError("no pass within the next 48 h")
                t = self.jump_target(aos, lead_s)
                if not_after is not None and t > not_after:
                    raise ValueError("no later pass within the allowed time span")
            elif jump == "prev_aos":
                # Back in time = initial state first (fresh on-board state, orbit without burns), then the pass
                # of that orbit. Passes that are still to come do not count. not_before: earliest allowed point in time
                self._reset_state()
                aos = self.geo.prev_pass(self.clock.now(), not_before=None if not_before is None else not_before + lead_s)
                if aos is None:
                    raise ValueError("no earlier pass within the allowed time span")
                t = self.jump_target(aos, lead_s)
            if t is not None and t < self.t_last - 1:
                # Back in time: the simulator keeps no history, so there is no correct earlier state.
                # Therefore initial state: fresh on-board state, orbit from the TLE again, burns (also scheduled) gone.
                self._reset_state()
            if t is not None and t > self.t_last:
                self._advance_to(t)          # time jump forward: compute battery, maneuvers etc. across the gap
            self.clock.set(t, speed)
            self.t_last = self.clock.now()
            if self.geo:
                self.now_geo = self.geo.at(self.t_last)
                if t is not None:
                    self.now_pub = {}            # another pass perhaps: contact for spectators begins anew
                self._update_public()
                self._update_fd()
        if speed is not None:
            self._sync_yamcs_speed(speed)
        self.log(f"[sim] Clock: {iso(self.clock.now())}, speed {self.clock.speed:g}")

    def reset(self):
        with self.lock:
            self._reset_state()
            if self.geo:
                self.now_geo = self.geo.at(self.t_last)
                self._update_fd()
        self.log("[sim] State and orbit reset")

    def _reset_state(self):
        """Fresh on-board state, no burns, simulated orbit equal to the TLE orbit again (call with the lock)."""
        self.state = State(prof=self.profile)
        self.burns = []
        if self.geo:
            self.geo.orbit.reset()

    def status(self) -> dict:
        with self.lock:
            now = self.clock.now()
            st = {f.name: getattr(self.state, f.name) for f in fields(State) if f.name not in State.INTERNAL}
            out = dict(sim_time=iso(now), sim_unix=now, speed=self.clock.speed, anomalies=self.anomalies, state=st,
                       satellite=None, station=None, contact=False, next_aos=None, next_los=None,
                       profile=dict(self.profile.public(), why=self.profile_why))
            if self.geo:
                aos, los = self._contact_window(self.geo, now)
                m = self.state.mnv
                out.update(satellite=dict(name=self.geo.name, norad=self.geo.norad),
                           station=dict(lat=self.geo.lat, lon=self.geo.lon, alt_m=self.geo.alt_m,
                                        min_el=self.geo.min_el),
                           contact=self.now_geo.get("contact", False),
                           elevation=self.now_geo.get("gs_elevation"), azimuth=self.now_geo.get("gs_azimuth"),
                           range_km=self.now_geo.get("gs_range"), sunlit=self.now_geo.get("sunlit"),
                           next_aos=iso(aos), next_los=iso(los),
                           orbit=dict(self.fd, version=self.geo.orbit.version, burns=self.burns[-20:],
                                      planned=None if not m else dict(t_fire=m["t_fire"], duration=m["duration"],
                                                                      direction=m["direction"])),
                           public=self._public_status(now))
            return out

    def _public_status(self, now: float) -> dict | None:
        """The part of the status that depends on the station, as spectators may see it. gs = their GS parameters."""
        if not self.now_pub:
            return None
        g, p = self.public, self.now_pub
        aos, los = self._contact_window(g, now)
        return dict(station=dict(lat=g.lat, lon=g.lon, radius_km=getattr(g, "radius_km", 0), min_el=g.min_el),
                    contact=p["contact"], t=p["t"], since=p["since"], elevation=p["gs_elevation"],
                    azimuth=p["gs_azimuth"], range_km=p["gs_range"], next_aos=iso(aos), next_los=iso(los),
                    gs=dict(gs_link="LINK" if p["contact"] else "NO_LINK", gs_elevation=p["gs_elevation"],
                            gs_azimuth=p["gs_azimuth"], gs_range=p["gs_range"],
                            **self._countdown(g, p["t"], p["contact"])))

    def passes(self, n: int = 5, hours: float = 48) -> dict:
        """Next passes of the simulated satellite from the simulation time on (for the control room panel),
        at most n within the next `hours`. go: time to jump to for this pass. public: the list for spectators."""
        with self.lock:
            if self.geo is None:
                raise ValueError("no scenario loaded")
            now = self.clock.now()
            own = [dict(p, go=None if p["aos"] is None else self.jump_target(p["aos"])) for p in self.geo.passes(now, n, hours)]
            return dict(version=self.geo.orbit.version, norad=self.geo.norad, sim_unix=now,
                        maneuvered=self.geo.orbit.maneuvered, passes=own,
                        public=[] if self.public is None else own if self.public is self.geo
                        else self.public.passes(now, n, hours))

    def orbit_track(self, t0: float, hours: float = 12.0, step: float = 30.0) -> dict:
        """Earth-fixed orbit points (meters, ITRS = Cesium's FIXED) of the simulated and the TLE orbit, for Cesium."""
        with self.lock:
            if self.geo is None:
                raise ValueError("no scenario loaded")
            u = t0 + np.arange(0, hours * 3600 + step, step)
            o = self.geo.orbit
            sim, real = o.ecef_km(u) * 1000.0, o.ecef_km(u, real=True) * 1000.0
            flat = lambda xyz: np.round(xyz.T).ravel().tolist()   # noqa: E731
            arcs = []                        # thrust arcs: parts of the simulated orbit where the thruster pushed
            for b in self.burns[-20:]:
                for a, e in b.get("spans", []):
                    uu = np.linspace(a, e, max(2, min(120, int((e - a) / 20) + 1)))
                    arcs.append(flat(o.ecef_km(uu) * 1000.0))
            return dict(version=o.version, t0=t0, step=step, sim=flat(sim), real=flat(real), burns=self.burns[-20:],
                        arcs=arcs)

    def orbit_elements(self, points: int = 180) -> dict:
        """For the orbit view and the ORBIT tab: osculating elements of the simulated and the TLE orbit at the
        simulation time, plus one revolution each as inertial points (TEME, meters) and state vector (r in m, v in m/s).
        Cesium rotates TEME by sidereal time into the Earth-fixed frame (like ecef_km), so the ellipse stays fixed in space."""
        with self.lock:
            if self.geo is None:
                raise ValueError("no scenario loaded")
            u, o = self.t_last, self.geo.orbit
            out = dict(sim_unix=u, version=o.version, maneuvered=o.maneuvered)
            for key, real in (("sim", False), ("tle", True)):
                r, v = o.teme(u, real)
                el = orbit.osculating(r[:, 0], v[:, 0])
                el["alt"] = float(wgs84.height_of(o.geocentric(u, real)).km)
                uu = u + np.linspace(0.0, el["period_min"] * 60.0, points + 1)
                ring, _ = o.teme(uu, real)
                out[key] = dict(el, ring=np.round(ring.T * 1000.0).ravel().tolist(),
                                r_m=(r[:, 0] * 1000.0).tolist(), v_ms=(v[:, 0] * 1000.0).tolist())
            return out

    def _sync_yamcs_speed(self, speed: float):
        """Let the Yamcs clock run at the same speed (between the packets, which set it each time)."""
        def post():
            req = urllib.request.Request(f"{self.yamcs_url}/api/instances/{self.instance}:setTime",
                                         data=json.dumps({"speed": speed}).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(req, timeout=3).close()
            except OSError as e:
                self.log(f"[sim] Warning: Yamcs speed not set ({e})")
        threading.Thread(target=post, daemon=True).start()

    # ---- Simulation ----------------------------------------------------------
    def _advance_to(self, t1: float):
        """Advance the state from t_last to t1, in sub-steps (Sun/shadow per sub-step).
        If a maneuver event (slew, ignition, burnout) falls into a sub-step, it is split there."""
        t0 = self.t_last
        span = t1 - t0
        if span <= 0 or self.geo is None:
            self.t_last = max(self.t_last, t1)
            return
        span = min(span, 7 * 86400)                         # we do not compute more than one week
        sub = 10.0 if span <= 3600 else 60.0
        n = max(1, math.ceil(span / sub))
        dt = span / n
        lit = self.geo.sunlit_many(t0 + dt * (np.arange(n) + 0.5))
        a = t0
        for i in range(n):
            b = t0 + dt * (i + 1)
            while (ev := self._next_event()) is not None and ev <= b:
                ev = max(ev, a)
                self.state.step(ev - a, bool(lit[i]))
                a = ev
                self._on_event(ev)
            self.state.step(b - a, bool(lit[i]))
            a = b
        self.t_last = t1
        m = self.state.mnv
        self.state.burn_countdown = max(0.0, m["t_fire"] - t1) if m and self.state.burn_state in ("ARMED", "SLEW") else 0.0

    # ---- Maneuvers ------------------------------------------------------------
    def _next_event(self) -> float | None:
        m, st, p = self.state.mnv, self.state.burn_state, self.profile
        if not m:
            return None
        lead = 0.0 if m.get("preheated") else p.prep.lead_s
        armed = m["t_fire"] - p.slew_s - lead
        return {"ARMED": armed, "SLEW": m["t_fire"], "FIRING": m.get("t_end"),
                "RETURN": m.get("t_ret")}.get(st)

    def _plan(self, duration: float, direction: str, t_fire: float, state: str):
        """Create a new maneuver. The scatter (thrust, pointing) is fixed per ignition time (reproducible).
        Planned Δv: for electric only for the time in sunlight (current orbit, sampled every 30 s)."""
        s, p = self.state, self.profile
        rnd = random.Random(f"{self.geo.norad}-{int(t_fire)}")
        s.mnv = dict(t_fire=t_fire, duration=float(duration), direction=direction,
                     preheated=p.prep is None,      # without preparation there is nothing to preheat
                     scale=1.0 + rnd.gauss(0.0, orbit.THRUST_SIGMA),
                     a1=math.radians(rnd.gauss(0.0, orbit.POINT_SIGMA_DEG)),
                     a2=math.radians(rnd.gauss(0.0, orbit.POINT_SIGMA_DEG)))
        on = float(duration)
        if p.sun_only:
            uu = t_fire + np.linspace(0.0, duration, max(2, min(800, int(duration / 30) + 1)))
            on *= float(self.geo.sunlit_many(uu).mean())
        burn = min(on, s.prop_mass / p.mdot)
        s.burn_state, s.att_mode = state, ("SLEW" if state == "SLEW" else "SUN")
        s.burn_direction, s.burn_duration, s.burn_dv_act = direction, float(duration), 0.0
        s.burn_dv_plan = p.ve * math.log(s.sc_mass / (s.sc_mass - p.mdot * burn))
        s.burn_countdown = max(0.0, t_fire - self.t_last)
        s.update_ready()

    def _on_event(self, t: float):
        s, m, p = self.state, self.state.mnv, self.profile
        if s.burn_state == "ARMED" and not m.get("preheated"):   # on-board sequence: prepare the burn (heat)
            m["preheated"] = True
            if s.prep_state != "ON" and s.obc_mode != "SAFE":
                s.prep_state, m["auto_heat"] = "ON", True
                self.log(f"[sim] {iso(t)} {p.prep.name} preheating for scheduled burn")
        elif s.burn_state == "ARMED":                       # time tag: slew into burn attitude begins
            if s.obc_mode == "SAFE":
                return self._finish(t, "ABORT_SAFE")
            s.burn_state, s.att_mode = "SLEW", "SLEW"
        elif s.burn_state == "SLEW":                        # ignition time: check preconditions on board
            cold = p.prep is not None and s.prep_temp < p.prep.min_c
            reason = ("ABORT_SAFE" if s.obc_mode == "SAFE" else "ABORT_COLD" if cold
                      else "ABORT_POWER" if s.battery_soc < p.min_soc else "PROP_DEPLETED" if s.prop_mass <= 1e-6
                      else None)
            if reason:
                return self._finish(t, reason)
            thrust = p.thrust_n * m["scale"]
            info = self.geo.orbit.burn(t, m["duration"], m["direction"], s.sc_mass, thrust, p.isp_s, m["a1"], m["a2"],
                                       sun_only=p.sun_only, m_dry_kg=p.dry_kg)
            m.update(t_end=info["t_end"], mdot=thrust / p.ve, depleted=info["depleted"], info=info,
                     prop0=s.prop_mass, dv0=s.delta_v)
            s.burn_state, s.att_mode, s.thruster_state = "FIRING", "BURN", "FIRING"
            pos = self.geo.orbit.ecef_km(t)[:, 0] * 1000.0
            self.burns.append(dict(t_fire=t, direction=m["direction"], duration=info["duration_s"],
                                   dv_plan=s.burn_dv_plan, dv_act=info["dv_act"], result="FIRING",
                                   pos=np.round(pos).tolist(), spans=info["spans"], fire_s=info["fire_s"]))
            self.log(f"[sim] {iso(t)} Burn {m['direction']} {info['duration_s']:.0f} s"
                     + (f" (thrust {info['fire_s']:.0f} s, rest in the Earth's shadow)" if p.sun_only else ""))
        elif s.burn_state == "FIRING":                      # burnout
            self._finish(t, "PROP_DEPLETED" if m["depleted"] else "COMPLETED")
        elif s.burn_state == "RETURN":                      # turned back to the Sun
            s.burn_state, s.att_mode, s.mnv = "IDLE", "SUN", None
        s.update_ready()

    def _finish(self, t: float, result: str):
        """End a maneuver (regular or abort). If the burn is still running, it is cut off at t.
        Propellant and Δv then come from the orbit computation (exact, also with pauses in the Earth's shadow)."""
        s, m = self.state, self.state.mnv
        if s.burn_state == "FIRING":
            info = m["info"]
            if result not in ("COMPLETED", "PROP_DEPLETED"):
                info = self.geo.orbit.cut_burn(t) or info
            s.burn_dv_act = info["dv_act"]
            s.set_propellant(m["prop0"] - info["prop_kg"])
            s.delta_v = m["dv0"] + info["dv_act"]
            if self.burns:
                self.burns[-1].update(result=result, duration=info["duration_s"], dv_act=info["dv_act"],
                                      spans=info["spans"], fire_s=info["fire_s"])
        s.last_burn_result = result
        s.thruster_state = "OFF"
        if m.get("auto_heat"):                              # heater switched on by the sequence goes off again
            s.prep_state = "OFF"
        if s.att_mode != "SUN":                             # slew back into Sun attitude
            s.burn_state, s.att_mode = "RETURN", "SLEW"
            m["t_ret"] = t + self.profile.slew_s
        else:
            s.burn_state, s.mnv = "IDLE", None
        s.burn_countdown = 0.0
        s.update_ready()
        self.log(f"[sim] {iso(t)} Maneuver: {result}")

    def _execute(self, cmd: tmtc.Cmd, args: dict) -> tuple[str, str]:
        """Execute a command → (result, reason). Maneuvers here, everything else in State.execute."""
        s, n, now, p = self.state, cmd.name, self.t_last, self.profile
        busy = s.mnv is not None
        if n in ("THRUSTER_FIRE", "BURN_SCHEDULE"):
            d = args.get("duration_s", 0)
            if not p.has_thruster:
                return "REJECTED", "NO_THRUSTER"
            if s.obc_mode == "SAFE":
                return "REJECTED", "SAFE_MODE"
            if busy:
                return "REJECTED", "BUSY"
            if not 1 <= d <= p.max_burn_s:
                return "REJECTED", "INVALID_ARG"
            if s.prop_mass <= 1e-6:
                return "REJECTED", "NO_PROPELLANT"
            if n == "THRUSTER_FIRE":                        # immediate: check the preconditions right away
                if s.battery_soc < p.min_soc:
                    return "REJECTED", "LOW_POWER"
                if p.prep and s.prep_temp < p.prep.min_c:
                    return "REJECTED", "PREP_COLD"
                self._plan(d, args["direction"], now + p.slew_s, "SLEW")
            else:                                           # time tag: checked at ignition
                t = float(args["exec_time"])
                if not now + p.slew_s + 10 <= t <= now + MAX_TIMETAG_S:
                    return "REJECTED", "INVALID_TIME"
                self._plan(d, args["direction"], t, "ARMED")
            return "EXECUTED", "NONE"
        if n == "BURN_CANCEL":
            if s.burn_state not in ACTIVE:
                return "REJECTED", "NO_BURN"
            self._finish(now, "CANCELLED")
            return "EXECUTED", "NONE"
        if busy and s.burn_state in ACTIVE and (
                (n == "SET_MODE" and args["mode"] == "SAFE") or n == "REBOOT_OBC"):
            self._finish(now, "ABORT_SAFE" if n == "SET_MODE" else "ABORT_REBOOT")   # safe state: maneuver off
        return s.execute(cmd, args)

    def _update_fd(self):
        """Flight dynamics: simulated orbit against TLE orbit (distance, mean elements)."""
        o, u = self.geo.orbit, self.t_last
        sim, tle = o.elements(u)
        dev = o.deviation(u) if o.maneuvered else dict(total=0.0, radial=0.0, along=0.0, cross=0.0)
        self.fd = dict(mnv_count=sum(1 for b in self.burns if b["dv_act"] > 0),
                       **{f"dev_{k}": v for k, v in dev.items()},
                       **{f"orb_{k}": v for k, v in sim.items()}, **{f"tle_{k}": v for k, v in tle.items()})

    def _contact_window(self, geo: Geometry, now: float) -> tuple[float | None, float | None]:
        """(AOS, LOS) of the current or next pass. Cached, because the orbit is fixed until the next
        burn: recomputed after LOS, after a jump back, with a new orbit or a new satellite,
        without a pass in view (or with continuous contact) after 1 h of simulation time at the latest."""
        c = self._cw.get(geo)
        if c and c[0] == geo.orbit.version and c[1] <= now \
                and (now < c[3] if c[3] is not None else now < c[1] + 3600):
            return c[2], c[3]
        aos, los = geo.next_pass(now)
        self._cw[geo] = (geo.orbit.version, now, aos, los)
        return aos, los

    def _countdown(self, geo: Geometry, now: float, contact: bool) -> dict:
        """Contact countdown for the GS packet: seconds to AOS or LOS and a text for the displays."""
        aos, los = self._contact_window(geo, now)
        hms = lambda s: "%02d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60)   # noqa: E731
        if contact:
            los_in = max(0, int(round(los - now))) if los else 0
            return dict(aos_in=0, los_in=los_in, next_contact=f"LOS in {hms(los_in)}" if los else "continuous contact")
        if aos is None:
            return dict(aos_in=0, los_in=0, next_contact="no pass within 48 h")
        aos_in = max(0, int(round(aos - now)))
        return dict(aos_in=aos_in, los_in=0, next_contact=f"AOS in {hms(aos_in)}")

    def _send(self, apid: int, values: dict):
        self.seq[apid] = (self.seq[apid] + 1) & 0x3FFF
        self.pkt_count += 1
        pkt = tmtc.pack_tm(apid, self.seq[apid], int(self.t_last * 1000), self.pkt_count, values)
        self.tm_sock.sendto(pkt, self.tm_addr)

    def _downlink_ok(self) -> bool:
        return self.now_geo.get("contact", False) and self.state.tx_state == "ON" and self.state.reboot_left <= 0

    def tick(self):
        with self.lock:
            if self.geo is None:
                return
            self._advance_to(self.clock.now())
            g = self.now_geo = self.geo.at(self.t_last)
            self._update_public()
            self._update_fd()
            utc = lambda u: time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(u))   # noqa: E731
            self._send(tmtc.APID_GS, dict(gs_link="LINK" if g["contact"] else "NO_LINK",
                                          gs_elevation=g["gs_elevation"], gs_azimuth=g["gs_azimuth"],
                                          gs_range=g["gs_range"], sat_norad=self.geo.norad,
                                          sat_name=self.geo.name, **self.fd,
                                          sim_utc=utc(self.t_last), wall_utc=utc(time.time()),
                                          sim_speed=self.clock.speed, **self._countdown(self.geo, self.t_last, g["contact"])))
            if self._downlink_ok():
                self.state.tm_count += 1
                s = self.state
                hk = {f.name: getattr(s, f.name) for f in tmtc.HK if hasattr(s, f.name)}
                hk.update(uptime_s=int(s.uptime_s), latitude=g["latitude"], longitude=g["longitude"],
                          altitude=g["altitude"], sunlit="SUNLIT" if g["sunlit"] else "ECLIPSE")
                self._send(tmtc.APID_HK, hk)

    def on_tc(self, data: bytes):
        with self.lock:
            if not self.now_geo.get("contact") or self.state.reboot_left > 0:
                self.log("[sim] Command lost (no contact or reboot)")
                return
            try:
                seq, cmd, args = tmtc.unpack_tc(data)
            except Exception:                     # too short or broken
                cmd = None
            s = self.state
            s.tc_count += 1
            if cmd is None:
                s.error_count += 1
                self.log("[sim] unknown command discarded")
                return
            self._advance_to(self.clock.now())    # the command acts at the current simulation time
            result, reason = self._execute(cmd, args)
            s.last_tc, s.last_tc_result = cmd.name, result
            if result == "REJECTED":
                s.error_count += 1
            self.log(f"[sim] {iso(self.t_last)} TC {cmd.name} {args or ''} → {result}"
                     f"{'' if reason == 'NONE' else ' (' + reason + ')'}")
            if self._downlink_ok() or (cmd.name == "REBOOT_OBC" and self.state.tx_state == "ON"):
                s.tm_count += 1
                self._send(tmtc.APID_ACK, dict(ack_opcode=cmd.name, ack_tc_seq=seq, ack_result=result,
                                               ack_reason=reason))

    def _tc_loop(self):
        while not self.stop.is_set():
            try:
                data = self.tc_sock.recv(1024)
            except socket.timeout:
                continue
            self.on_tc(data)

    def run(self):
        threading.Thread(target=self._tc_loop, daemon=True).start()
        nxt = time.monotonic()
        while not self.stop.is_set():
            self.tick()
            nxt += self.tick_s
            self.stop.wait(max(0.0, nxt - time.monotonic()))


# ---- Control API ---------------------------------------------------------------
def _num(d: dict, key: str, lo: float, hi: float, default=None) -> float:
    v = d.get(key, default)
    if v is None:
        raise ValueError(f"{key} missing")
    v = float(v)
    if not (lo <= v <= hi) or math.isnan(v):
        raise ValueError(f"{key} must be between {lo} and {hi}")
    return v


def _time(v) -> float | None:
    if v is None:
        return None
    return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()


def _circle(v) -> dict | None:
    if v is None:
        return None
    if not isinstance(v, dict):
        raise ValueError("circle must be an object with lat, lon and radius_km")
    return dict(lat=_num(v, "lat", -90, 90), lon=_num(v, "lon", -180, 180), radius_km=_num(v, "radius_km", 0, 500))


def _profile(v) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str) or v not in propulsion.PROFILES:
        raise ValueError(f"profile must be one of {', '.join(propulsion.KEYS)}")
    return v


def make_handler(sim: SatSim):
    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code: int, obj: dict):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):          # no line per request
            pass

        def do_GET(self):
            url = urlparse(self.path)
            try:
                if url.path == "/status":
                    return self._reply(200, sim.status())
                if url.path == "/orbit":
                    q = {k: v[0] for k, v in parse_qs(url.query).items()}
                    return self._reply(200, sim.orbit_track(_num(q, "t0", 0, 4e9), _num(q, "hours", 0.5, 24, 12),
                                                            _num(q, "step", 10, 300, 30)))
                if url.path == "/elements":
                    return self._reply(200, sim.orbit_elements())
                if url.path == "/passes":
                    q = {k: v[0] for k, v in parse_qs(url.query).items()}
                    return self._reply(200, sim.passes(int(_num(q, "n", 1, 100, 5)), _num(q, "hours", 1, 72, 48)))
                self._reply(404, {"error": "unknown"})
            except (ValueError, TypeError) as e:
                self._reply(400, {"error": str(e)})

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", 0))
                if n > 4096:
                    raise ValueError("request too large")
                d = json.loads(self.rfile.read(n) or b"{}")
                if self.headers.get_content_type() != "application/json":   # keeps out POSTs from other web pages
                    return self._reply(415, {"error": "Content-Type must be application/json"})
                if not isinstance(d, dict):
                    raise ValueError("JSON object expected")
                if self.path == "/scenario":
                    tle = d.get("tle")
                    if not (isinstance(tle, list) and len(tle) == 3 and all(isinstance(x, str) for x in tle)
                            and tle[1].startswith("1 ") and tle[2].startswith("2 ")):
                        raise ValueError("tle must be [name, line 1, line 2]")
                    sim.load_scenario(tle, _num(d, "lat", -90, 90), _num(d, "lon", -180, 180),
                                      _num(d, "alt_m", -500, 9000, 0), _num(d, "min_el", 0, 80, 10),
                                      _time(d.get("time")), _num(d, "speed", 0, MAX_SPEED, 1), _profile(d.get("profile")),
                                      _circle(d.get("circle")))
                elif self.path == "/clock":
                    if d.get("jump") not in (None, "next_aos", "prev_aos"):
                        raise ValueError("jump can only be 'next_aos' or 'prev_aos'")
                    sim.set_clock(speed=None if d.get("speed") is None else _num(d, "speed", 0, MAX_SPEED),
                                  t=_time(d.get("time")), jump=d.get("jump"),
                                  lead_s=_num(d, "lead_s", 0, 3600, 60), not_before=_time(d.get("not_before")),
                                  not_after=_time(d.get("not_after")))
                elif self.path == "/reset":
                    sim.reset()
                elif self.path == "/anomalies":
                    sim.anomalies = bool(d.get("on"))
                else:
                    return self._reply(404, {"error": "unknown"})
                self._reply(200, sim.status())
            except (ValueError, TypeError, json.JSONDecodeError) as e:
                self._reply(400, {"error": str(e)})
    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--norad", help="load a satellite (NORAD number, TLE from CelesTrak)")
    ap.add_argument("--lat", type=float, help="ground station: latitude")
    ap.add_argument("--lon", type=float, help="ground station: longitude")
    ap.add_argument("--alt-m", type=float, default=0.0)
    ap.add_argument("--min-el", type=float, default=10.0, help="contact from this elevation on (degrees)")
    ap.add_argument("--speed", type=float, default=1.0, help="1 = real time, 60 = one minute per second")
    ap.add_argument("--profile", choices=propulsion.KEYS,
                    help="force a propulsion profile, only for tests (without: matching the satellite)")
    ap.add_argument("--jump-to-aos", action="store_true", help="jump straight to 60 s before the next pass")
    ap.add_argument("--yamcs-host", default="127.0.0.1", help="where the TM goes (UDP 10015)")
    ap.add_argument("--yamcs-url", default="http://127.0.0.1:8090")
    ap.add_argument("--tc-bind", default="127.0.0.1", help="0.0.0.0 if Yamcs runs in a container")
    ap.add_argument("--control-port", type=int, default=8095)
    a = ap.parse_args()

    sim = SatSim(yamcs_host=a.yamcs_host, tc_bind=a.tc_bind, yamcs_url=a.yamcs_url)
    if a.norad:
        if a.lat is None or a.lon is None:
            ap.error("--norad needs --lat and --lon")
        from flyby.tle import load_satellite
        s = load_satellite(a.norad)
        sim.load_scenario([s.name, *s.tle_lines], a.lat, a.lon, a.alt_m, a.min_el, None, a.speed, a.profile)
        if a.jump_to_aos:
            sim.set_clock(jump="next_aos")
    srv = ThreadingHTTPServer(("127.0.0.1", a.control_port), make_handler(sim))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"[sim] Control API: http://127.0.0.1:{a.control_port}/status · TM → {a.yamcs_host}:10015 · "
          f"TC ← {a.tc_bind}:10025")
    try:
        sim.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
