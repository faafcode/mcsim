"""Propulsion classes of McSim: fixed combinations of a thruster and a matching satellite bus.

Satellites do not transmit their propulsion type. So when loading, the simulator assigns a class to every object, from
an assignment table (RULES: known objects by NORAD number or name pattern), otherwise from the orbit
(geostationary → bipropellant), otherwise the default (12U CubeSat with a 1 N thruster). This is an **estimate**:
the propulsion type is usually right for known objects, thrust and Isp are close together within a class
(typically ±20–50 %), mass and remaining propellant are the largest error (only the operator knows them).
A class defines how a satellite maneuvers: thrust, specific impulse, mass, propellant, what has to be prepared
before a burn (catalyst bed, cathode, valves), whether the thruster only runs in sunlight (electric),
the longest burn, and the bus that goes with it (battery, solar power, loads). A row of the
table can set the total mass of a known object; the propellant fraction stays as in the class.
Sources of the class values:
  typical ranges by propulsion type  https://www.nasa.gov/smallsat-institute/sst-soa/in-space_propulsion
  1 N green monopropellant           https://www.satnow.com/products/thrusters/ecaps/36-1262-1n-hpgp
  Hall thruster, 600 W class         https://www.busek.com/bht600
  22 N bipropellant (ESA study)      https://nebula.esa.int/sites/default/files/neb_tec_study/2563/public/22N-ASLLAM-RP-0004%20Preliminary%20S25%20Brochure_Simon%20Hyde%20-%20EX.pdf
  ISS reboosts with Progress         https://gipoc.grc.nasa.gov/pims/pimsdocs/public/ISS%20Handbook/hb_qs_vehicle_Many_Progress_Reboosts.pdf

In the control room the class is only displayed. COLD_GAS is not assigned to any object (yet), only reachable
through the test option --profile.
Standard library only, so that yamcs/mdb_build.py and flyby/tmtc.py can load it without numpy.
"""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, replace

G0 = 9.80665                 # m/s², standard gravity (for the specific impulse)


@dataclass(frozen=True)
class Prep:
    """Preparation before a burn: a part that a heater brings up to temperature.
    The temperature approaches the current target exponentially (time constant tau in s)."""
    name: str                 # what is heated, for display and log
    min_c: float              # no burn below this
    env_c: float              # heater off: cools down to this
    tau_cool: float
    heat_c: float             # heater on
    tau_heat: float
    fire_c: float             # during the burn (self-heating)
    tau_fire: float
    power_w: float            # heater power
    lead_s: float             # scheduled burn: the on-board sequence switches the heater on this long before the slew

    def time_to_ready(self, temp_c: float) -> float:
        """Seconds with the heater on until min_c is reached (0 if already warm)."""
        if temp_c >= self.min_c:
            return 0.0
        return self.tau_heat * math.log((self.heat_c - temp_c) / (self.heat_c - self.min_c))


@dataclass(frozen=True)
class Bus:
    """Power budget of the satellite."""
    battery_wh: float
    solar_body_w: float       # body-mounted cells (deliver even with stowed arrays)
    solar_wings_w: float      # arrays, deployed and facing the Sun
    load_nominal_w: float
    load_safe_w: float
    load_tx_w: float
    load_reboot_w: float
    offpoint: float           # fraction of solar power while the satellite does not face the Sun (slew, burn attitude)
    v_empty: float = 6.4      # battery voltage empty / full (2S Li-ion; large satellites: 28 V bus, 8S)
    v_full: float = 8.4


@dataclass(frozen=True)
class Profile:
    key: str                  # short name, also in telemetry (prop_profile)
    label: str                # shown in the panel
    kind: str                 # none, cold_gas, monoprop, electric, biprop
    dry_kg: float             # dry mass
    prop_kg: float            # propellant when loaded
    thrust_n: float           # nominal thrust (all nozzles involved together)
    isp_s: float              # specific impulse
    fire_w: float             # power draw during the burn (valves, electronics, for electric the power processing unit)
    prep: Prep | None         # None: ready to fire at once
    sun_only: bool            # electric: thrust only in sunlight, the burn pauses in the Earth's shadow
    slew_s: float             # slew into burn attitude (and back afterwards)
    max_burn_s: int           # longest burn per command
    min_soc: float            # below this the satellite refuses to fire (%)
    bus: Bus
    note: str = ""

    @property
    def has_thruster(self) -> bool:
        return self.thrust_n > 0

    @property
    def ve(self) -> float:
        """Effective exhaust velocity in m/s."""
        return self.isp_s * G0

    @property
    def mdot(self) -> float:
        """Propellant consumption in kg/s while thrust is on."""
        return self.thrust_n / self.ve if self.has_thruster else 0.0

    def dv_remaining(self, prop_kg: float) -> float:
        """Remaining Δv budget in m/s with the remaining propellant (Tsiolkovsky rocket equation)."""
        if not self.has_thruster or prop_kg <= 0:
            return 0.0
        return self.ve * math.log((self.dry_kg + prop_kg) / self.dry_kg)

    def public(self) -> dict:
        """For the browser and status: all values plus derived quantities."""
        d = asdict(self)
        d.update(has_thruster=self.has_thruster, dv_total=self.dv_remaining(self.prop_kg),
                 accel_mm_s2=1000 * self.thrust_n / (self.dry_kg + self.prop_kg))
        return d


CUBESAT_BUS = Bus(battery_wh=40.0, solar_body_w=3.0, solar_wings_w=20.0, load_nominal_w=4.0, load_safe_w=2.5,
                  load_tx_w=3.0, load_reboot_w=1.5, offpoint=0.4)

PROFILES: dict[str, Profile] = {p.key: p for p in (
    Profile("NONE", "No propulsion", "none", dry_kg=10.0, prop_kg=0.0, thrust_n=0.0, isp_s=0.0, fire_w=0.0,
            prep=None, sun_only=False, slew_s=60.0, max_burn_s=0, min_soc=20.0, bus=CUBESAT_BUS,
            note="Many CubeSats, rocket bodies and debris: orbit changes only through drag, firing impossible"),
    Profile("COLD_GAS", "6U CubeSat · cold gas", "cold_gas", dry_kg=10.0, prop_kg=0.25, thrust_n=0.05, isp_s=65.0,
            fire_w=3.0, prep=None, sun_only=False, slew_s=60.0, max_burn_s=600, min_soc=20.0, bus=CUBESAT_BUS,
            note="Pressurised gas (e.g. butane) flows through a nozzle: simple, ready at once, little Δv"),
    Profile("HPGP_1N", "12U CubeSat · 1 N green monopropellant", "monoprop", dry_kg=24.0, prop_kg=1.6,
            thrust_n=1.0, isp_s=220.0, fire_w=8.0,
            prep=Prep("Catalyst bed", min_c=150.0, env_c=15.0, tau_cool=2400.0, heat_c=230.0, tau_heat=600.0,
                      fire_c=600.0, tau_fire=60.0, power_w=8.0, lead_s=900.0),
            sun_only=False, slew_s=60.0, max_burn_s=600, min_soc=20.0, bus=CUBESAT_BUS,
            note="Propellant decomposes on the hot catalyst: preheat about 10 min, then burns of seconds to minutes"),
    Profile("MONO_HYD", "Satellite 800 kg · hydrazine 22 N", "monoprop", dry_kg=700.0, prop_kg=100.0,
            thrust_n=22.0, isp_s=230.0, fire_w=40.0,
            prep=Prep("Catalyst bed", min_c=120.0, env_c=10.0, tau_cool=3600.0, heat_c=180.0, tau_heat=900.0,
                      fire_c=800.0, tau_fire=60.0, power_w=30.0, lead_s=1200.0),
            sun_only=False, slew_s=30.0, max_burn_s=1800, min_soc=20.0,
            bus=Bus(battery_wh=2000.0, solar_body_w=0.0, solar_wings_w=2500.0, load_nominal_w=800.0,
                    load_safe_w=400.0, load_tx_w=50.0, load_reboot_w=150.0, offpoint=0.8, v_empty=24.0, v_full=33.6),
            note="Navigation and Earth observation: hydrazine decomposes on the catalyst. Preheat the catalyst bed about 15 min"),
    Profile("HALL", "Small satellite 250 kg · Hall thruster (xenon)", "electric", dry_kg=250.0, prop_kg=12.0,
            thrust_n=0.04, isp_s=1500.0, fire_w=650.0,
            prep=Prep("Cathode", min_c=1000.0, env_c=20.0, tau_cool=300.0, heat_c=1200.0, tau_heat=200.0,
                      fire_c=1100.0, tau_fire=60.0, power_w=60.0, lead_s=600.0),
            sun_only=True, slew_s=120.0, max_burn_s=21600, min_soc=40.0,
            bus=Bus(battery_wh=1500.0, solar_body_w=0.0, solar_wings_w=1600.0, load_nominal_w=200.0,
                    load_safe_w=120.0, load_tx_w=30.0, load_reboot_w=50.0, offpoint=0.9, v_empty=24.0, v_full=33.6),
            note="Electric: tiny thrust, very economical. Thrust only in sunlight, burns over hours"),
    Profile("ION", "GEO satellite 2 t · ion thruster (xenon)", "electric", dry_kg=1900.0, prop_kg=100.0,
            thrust_n=0.165, isp_s=3500.0, fire_w=4500.0,
            prep=Prep("Cathode", min_c=1000.0, env_c=20.0, tau_cool=300.0, heat_c=1200.0, tau_heat=200.0,
                      fire_c=1100.0, tau_fire=60.0, power_w=100.0, lead_s=600.0),
            sun_only=True, slew_s=60.0, max_burn_s=21600, min_soc=40.0,
            bus=Bus(battery_wh=10000.0, solar_body_w=0.0, solar_wings_w=12000.0, load_nominal_w=5000.0,
                    load_safe_w=1500.0, load_tx_w=100.0, load_reboot_w=500.0, offpoint=1.0, v_empty=24.0, v_full=33.6),
            note="All-electric (like Boeing 702SP, XIPS-25): very high Isp, 4.5 kW. Thrust only in sunlight"),
    Profile("BIPROP_GEO", "GEO satellite · 22 N bipropellant", "biprop", dry_kg=2200.0, prop_kg=400.0, thrust_n=22.0,
            isp_s=285.0, fire_w=60.0,
            prep=Prep("Valves", min_c=20.0, env_c=-5.0, tau_cool=3600.0, heat_c=60.0, tau_heat=1200.0,
                      fire_c=150.0, tau_fire=120.0, power_w=30.0, lead_s=900.0),
            sun_only=False, slew_s=10.0, max_burn_s=3600, min_soc=20.0,
            bus=Bus(battery_wh=15000.0, solar_body_w=0.0, solar_wings_w=12000.0, load_nominal_w=6000.0,
                    load_safe_w=1500.0, load_tx_w=100.0, load_reboot_w=500.0, offpoint=1.0, v_empty=24.0, v_full=33.6),
            note="Two propellants ignite on contact. Nozzles on several sides: hardly any slew needed"),
    Profile("SPACECRAFT", "Spacecraft · about 3 kN bipropellant", "biprop", dry_kg=6400.0, prop_kg=900.0,
            thrust_n=2950.0, isp_s=302.0, fire_w=200.0, prep=None, sun_only=False, slew_s=30.0, max_burn_s=600,
            min_soc=20.0,
            bus=Bus(battery_wh=4000.0, solar_body_w=0.0, solar_wings_w=1200.0, load_nominal_w=600.0,
                    load_safe_w=400.0, load_tx_w=50.0, load_reboot_w=100.0, offpoint=0.5, v_empty=24.0, v_full=33.6),
            note="Crewed spacecraft and cargo ships (Soyuz, Progress, Shenzhou, Tianzhou, Dragon): "
                 "main engine for orbit raising and return, minutes instead of hours"),
    Profile("STATION", "Space station · reboost by a supply ship", "biprop", dry_kg=420000.0, prop_kg=2500.0,
            thrust_n=1000.0, isp_s=290.0, fire_w=500.0, prep=None, sun_only=False, slew_s=10.0, max_burn_s=3600,
            min_soc=20.0,
            bus=Bus(battery_wh=200000.0, solar_body_w=0.0, solar_wings_w=120000.0, load_nominal_w=80000.0,
                    load_safe_w=40000.0, load_tx_w=500.0, load_reboot_w=20000.0, offpoint=1.0, v_empty=24.0, v_full=33.6),
            note="Orbit raising with the engines of a docked cargo ship: about 1 m/s in a few minutes"),
)}
KEYS = tuple(PROFILES)
DEFAULT = "HPGP_1N"

@dataclass(frozen=True)
class Rule:
    """One row of the assignment table."""
    what: str                 # what the row stands for (shown in the panel)
    key: str                  # propulsion class
    pattern: str = ""         # regular expression on the name (upper case), empty for NORAD rows
    mass_kg: float | None = None   # known total mass when loaded (empty: class default)


# Known objects by NORAD number, then by name (CelesTrak spelling). Order matters: the first matching
# row wins, so rocket bodies and debris come first ("SOYUZ-2.1B R/B" is a rocket stage, not a spacecraft).
# Masses: launch masses from Wikipedia (infobox), rounded.
BY_NORAD = {25544: Rule("ISS", "STATION"),
            48274: Rule("Chinese space station (Tiangong)", "STATION", mass_kg=100000.0)}
RULES = (
    Rule("Rocket body", "NONE", r" R/B\b|ROCKET BODY"),
    Rule("Debris", "NONE", r" DEB\b"),
    Rule("Separated module (e.g. Shenzhou orbital module)", "NONE", r"\bMODULE\b"),
    Rule("ISS", "STATION", r"^ISS \("),
    Rule("Chinese space station (Tiangong)", "STATION", r"^CSS \(", 100000.0),
    Rule("Shenzhou (crewed)", "SPACECRAFT", r"SHENZHOU|\bSZ-\d", 7840.0),
    Rule("Tianzhou (cargo)", "SPACECRAFT", r"TIANZHOU|\bTZ-\d", 13500.0),
    Rule("Soyuz (crewed)", "SPACECRAFT", r"SOYUZ", 7290.0),
    Rule("Progress (cargo)", "SPACECRAFT", r"PROGRESS", 7290.0),
    Rule("Dragon", "SPACECRAFT", r"DRAGON", 12500.0),
    Rule("Starlink", "HALL", r"STARLINK"),
    Rule("OneWeb", "HALL", r"ONEWEB", 150.0),
    Rule("Boeing 702SP (all-electric)", "ION",
         r"^(ABS-3A|ABS-2A|EUTELSAT 115 ?WEST ?B|EUTELSAT 117 ?WEST ?B|SES-15|SES-2[01])\b"),
    Rule("Navigation/Earth observation with hydrazine", "MONO_HYD",
         r"^GPS B|^NAVSTAR|^GSAT0\d|IRIDIUM|SENTINEL-|METOP|LANDSAT"),
)


def _match(name: str, norad: int, mean_motion_rev_day: float | None) -> tuple[Rule, str]:
    if norad in BY_NORAD:
        r = BY_NORAD[norad]
        return r, f"NORAD {norad}: {r.what}"
    up = name.upper()
    for r in RULES:
        if re.search(r.pattern, up):
            return r, f"Name: {r.what}"
    if mean_motion_rev_day is not None and 0.9 <= mean_motion_rev_day <= 1.1:
        return Rule("geostationary orbit", "BIPROP_GEO"), "Orbit: geostationary (about 1 revolution per day)"
    return Rule("Default", DEFAULT), "Default: no rule matches"


def assign(name: str, norad: int, mean_motion_rev_day: float | None = None) -> tuple[str, str]:
    """Propulsion class for an object → (key, reason)."""
    r, why = _match(name, norad, mean_motion_rev_day)
    return r.key, why


def resolve(name: str, norad: int, mean_motion_rev_day: float | None = None) -> tuple[Profile, str]:
    """Like assign, but with the finished profile: if the table knows the object's mass, dry mass and
    propellant are scaled so that the total mass matches (propellant fraction and so total Δv as in the class)."""
    r, why = _match(name, norad, mean_motion_rev_day)
    p = PROFILES[r.key]
    if r.mass_kg and p.has_thruster:
        f = r.mass_kg / (p.dry_kg + p.prop_kg)
        p = replace(p, dry_kg=p.dry_kg * f, prop_kg=p.prop_kg * f)
        m = f"{r.mass_kg / 1000:g} t" if r.mass_kg >= 1000 else f"{r.mass_kg:g} kg"
        why += f" · mass {m} (table)"
    return p, why


def get(key: str) -> Profile:
    try:
        return PROFILES[key]
    except KeyError:
        raise ValueError(f"unknown propulsion profile {key!r}, possible: {', '.join(KEYS)}") from None
