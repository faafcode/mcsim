"""Packet formats for telemetry (TM) and telecommands (TC) of McSim (Mission Control Simulation).

A single source for both sides:
  * yamcs/mdb_build.py builds the YAMCS database (XTCE) from it with yamcs-pymdb,
  * sat_sim.py (step 2) packs and unpacks the bytes with it, using only the standard library.

Layout of every TM packet (big endian):
  0..5    CCSDS primary header (version, type, sec. header flag, APID, seq. counter, length)
  6..13   time stamp: milliseconds since 1970 (simulation time), uint64
  14..17  packet counter, uint32 (YAMCS reads it as the sequence counter)
  18..    payload according to the field list
TC packets: CCSDS primary header without secondary header, then opcode (uint8) and arguments.
Texts have a fixed length (e.g. 24 bytes ASCII), the rest is padded with null bytes.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

from flyby.propulsion import KEYS as PROFILE_KEYS

APID_GS, APID_HK, APID_TC, APID_ACK = 50, 100, 101, 102
TM_HEAD = struct.Struct(">HHHQI")   # 18 bytes: primary header + time + packet counter
TC_HEAD = struct.Struct(">HHHB")    # 7 bytes: primary header + opcode


@dataclass(frozen=True)
class F:
    """A field in the packet. fmt is a struct code: B/H/I = uint8/16/32, f = float32, 24s = text with 24 bytes."""
    name: str
    fmt: str
    desc: str = ""
    units: str | None = None
    enum: tuple[str, ...] | None = None      # values 0, 1, 2 … as text
    warn_low: float | None = None            # limits (YAMCS alarm)
    crit_low: float | None = None
    enum_alarm: tuple[tuple[str, str], ...] = ()   # (value, "WARNING"|"CRITICAL")


COMMANDS = ("PING", "DEPLOY_PANELS", "STOW_PANELS", "THRUSTER_FIRE", "SET_TX", "SET_MODE", "REBOOT_OBC",
            "PROP_PREPARE", "BURN_SCHEDULE", "BURN_CANCEL")
# Thrust direction relative to the orbit: with/against the direction of flight, along/against the orbit normal, radially out/in
DIRECTIONS = ("PROGRADE", "RETROGRADE", "NORMAL", "ANTINORMAL", "RADIAL_OUT", "RADIAL_IN")
BURN_STATES = ("IDLE", "ARMED", "SLEW", "FIRING", "RETURN")
BURN_RESULTS = ("NONE", "COMPLETED", "CANCELLED", "ABORT_SAFE", "ABORT_COLD", "ABORT_POWER", "PROP_DEPLETED",
                "ABORT_REBOOT", "ABORT_REWIND")
# Why the thruster cannot fire right now (prop_ready_reason). Same order as the check on board.
# Yamcs locks THRUSTER_FIRE as long as prop_ready is not READY.
READY_REASONS = ("NONE", "NO_THRUSTER", "SAFE_MODE", "BUSY", "NO_PROPELLANT", "LOW_POWER", "PREP_COLD", "REBOOT")
# Reasons for rejected commands (acknowledgement). Append new values only at the end: Yamcs stores the number.
ACK_REASONS = ("NONE", "SAFE_MODE", "NO_PROPELLANT", "LOW_POWER", "BUSY", "INVALID_ARG", "UNKNOWN_OPCODE",
               "PREP_COLD", "INVALID_TIME", "NO_BURN", "NO_THRUSTER", "NOT_APPLICABLE")

# Ground station (APID 50): always arrives, even without contact. YAMCS uses it to lock commands outside a pass.
GS = (
    F("gs_link", "B", "Radio link to the ground station", enum=("NO_LINK", "LINK")),
    F("gs_elevation", "f", "Elevation of the satellite above the station", "deg"),
    F("gs_azimuth", "f", "Azimuth of the satellite as seen from the station", "deg"),
    F("gs_range", "f", "Distance station–satellite", "km"),
    F("sat_norad", "I", "NORAD number of the simulated satellite"),
    F("sat_name", "24s", "Name of the simulated satellite (from the TLE)"),
    # Flight dynamics (ground segment): simulated orbit compared with the TLE orbit
    F("mnv_count", "H", "Number of burns since loading"),
    F("dev_total", "f", "Distance simulated orbit to TLE orbit", "km"),
    F("dev_radial", "f", "Distance radial (+ = higher than TLE orbit)", "km"),
    F("dev_along", "f", "Distance along-track (+ = ahead of the TLE position)", "km"),
    F("dev_cross", "f", "Distance cross-track (+ = towards the orbit normal)", "km"),
    F("orb_apogee", "f", "Apogee height, simulated orbit (mean elements)", "km"),
    F("orb_perigee", "f", "Perigee height, simulated orbit (mean elements)", "km", warn_low=250, crit_low=180),
    F("orb_inc", "f", "Inclination, simulated orbit", "deg"),
    F("orb_period", "f", "Orbital period, simulated orbit", "min"),
    F("tle_apogee", "f", "Apogee height according to the TLE", "km"),
    F("tle_perigee", "f", "Perigee height according to the TLE", "km"),
    F("tle_inc", "f", "Inclination according to the TLE", "deg"),
    F("tle_period", "f", "Orbital period according to the TLE", "min"),
    # Times (UTC) and contact countdown from the simulated orbit, for the Yamcs displays
    F("sim_utc", "20s", "Simulation time (UTC)"),
    F("wall_utc", "20s", "Real time of the simulator computer (UTC)"),
    F("sim_speed", "f", "Speed of the simulation (0 = paused)", "x"),
    F("aos_in", "I", "Time to the next contact (AOS), 0 in contact", "s"),
    F("los_in", "I", "Time to the end of contact (LOS), 0 without contact", "s"),
    F("next_contact", "24s", "Contact countdown as text, e.g. AOS in 00:12:34"),
)

# Housekeeping (APID 100), 1 Hz, only during contact
HK = (
    F("obc_mode", "B", "Operating mode of the on-board computer", enum=("SAFE", "NOMINAL"), enum_alarm=(("SAFE", "WARNING"),)),
    F("uptime_s", "I", "Time since the last boot", "s"),
    F("boot_count", "H", "Number of reboots"),
    F("error_count", "H", "Number of rejected commands and errors"),
    F("battery_soc", "f", "Battery state of charge", "%", warn_low=30, crit_low=15),
    F("battery_voltage", "f", "Battery voltage", "V"),
    F("solar_power", "f", "Power of the solar arrays", "W"),
    F("load_power", "f", "Consumption of all loads", "W"),
    F("panel_state", "B", "State of the solar arrays", enum=("STOWED", "DEPLOYING", "DEPLOYED", "STOWING")),
    F("panel_angle", "f", "Deployment angle, 0 = stowed, 90 = deployed", "deg"),
    F("thruster_state", "B", "Thruster (PAUSED: electric burn waits in the Earth's shadow)",
      enum=("OFF", "FIRING", "PAUSED")),
    F("propellant", "f", "Propellant left", "%", warn_low=10, crit_low=3),
    F("prop_mass", "f", "Propellant mass", "kg"),
    F("sc_mass", "f", "Total mass of the satellite", "kg"),
    F("delta_v", "f", "Delta-v achieved so far (sum of all burns)", "m/s"),
    F("dv_remaining", "f", "Remaining delta-v budget with the propellant left (rocket equation)", "m/s"),
    F("prop_profile", "B", "Propulsion profile (flyby/propulsion.py)", enum=PROFILE_KEYS),
    F("prop_thrust", "f", "Nominal thrust of the propulsion", "N"),
    F("prop_isp", "f", "Specific impulse of the propulsion", "s"),
    F("prop_ready", "B", "Thruster ready to fire at once (otherwise Yamcs locks THRUSTER_FIRE)", enum=("NOT_READY", "READY")),
    F("prop_ready_reason", "B", "Why not ready to fire", enum=READY_REASONS),
    F("prep_temp", "f", "Temperature of the part heated before a burn (catalyst bed, cathode, valves)", "°C"),
    F("prep_min", "f", "Minimum temperature to fire (profile without preparation: 0)", "°C"),
    F("prep_state", "B", "Heater for the burn preparation (PROP_PREPARE)", enum=("OFF", "ON")),
    F("att_mode", "B", "Attitude: SUN = solar arrays to the Sun, SLEW = turning, BURN = burn attitude", enum=("SUN", "SLEW", "BURN")),
    F("burn_state", "B", "Maneuver: IDLE, ARMED (time tag), SLEW, FIRING, RETURN", enum=BURN_STATES),
    F("burn_direction", "B", "Thrust direction of the scheduled or last maneuver", enum=DIRECTIONS),
    F("burn_duration", "f", "Burn duration of the scheduled or last maneuver", "s"),
    F("burn_countdown", "f", "Time to ignition", "s"),
    F("burn_dv_plan", "f", "Planned delta-v of the maneuver", "m/s"),
    F("burn_dv_act", "f", "Achieved delta-v of the maneuver", "m/s"),
    F("last_burn_result", "B", "Result of the last maneuver", enum=BURN_RESULTS,
      enum_alarm=tuple((r, "WARNING") for r in BURN_RESULTS if r.startswith(("ABORT", "PROP")))),
    F("tx_state", "B", "Transmitter", enum=("OFF", "ON")),
    F("tm_count", "I", "TM packets sent"),
    F("tc_count", "I", "Commands received"),
    F("last_tc", "B", "Last command received", enum=("NONE",) + COMMANDS),
    F("last_tc_result", "B", "Result of the last command", enum=("NONE", "EXECUTED", "REJECTED")),
    F("latitude", "f", "Geographic latitude of the sub-satellite point", "deg"),
    F("longitude", "f", "Geographic longitude of the sub-satellite point", "deg"),
    F("altitude", "f", "Orbit altitude", "km"),
    F("sunlit", "B", "Illumination", enum=("ECLIPSE", "SUNLIT")),
)

# Acknowledgement (APID 102): exactly one packet per received command
ACK = (
    F("ack_opcode", "B", "Acknowledged command", enum=COMMANDS),
    F("ack_tc_seq", "H", "CCSDS sequence counter of the acknowledged command"),
    F("ack_result", "B", "Result", enum=("NONE", "EXECUTED", "REJECTED")),
    F("ack_reason", "B", "Reason for rejection",
      enum=ACK_REASONS),
)

PACKETS = {APID_GS: ("gs", GS), APID_HK: ("hk", HK), APID_ACK: ("ack", ACK)}

# Ground parameters: they do not come from the satellite, flyby.server sets them through the Yamcs API
# ("local" parameters). The Yamcs displays (yamcs/displays_build.py) show them. All as text.
PASS_ROWS = 10       # this many rows of the pass list go to Yamcs
GROUND = (
    ("mcc_operator", "Who is in control in the control room"),
    ("next_aos", "Next AOS of the simulated satellite (UTC), during a pass: IN PASS"),
    ("next_los", "LOS of the current or next pass (UTC)"),
    ("plan_info", "Ground station and time of the last pass list"),
) + tuple(item for i in range(1, PASS_ROWS + 1) for item in (
    (f"pass{i:02d}_sat", f"Pass list row {i}: satellite"),
    (f"pass{i:02d}_aos", f"Pass list row {i}: AOS (UTC)"),
    (f"pass{i:02d}_dur", f"Pass list row {i}: duration"),
    (f"pass{i:02d}_maxel", f"Pass list row {i}: max. elevation"),
))


MAX_BURN_S = 21600            # longest burn across all profiles (electric: 6 h); on board the profile applies


@dataclass(frozen=True)
class Arg:
    name: str
    fmt: str
    desc: str = ""
    units: str | None = None
    enum: tuple[str, ...] | None = None
    minimum: int | None = None
    maximum: int | None = None
    time: bool = False             # point in time: Unix seconds (uint32) in the packet, a date in Yamcs


@dataclass(frozen=True)
class Cmd:
    name: str
    opcode: int
    desc: str
    args: tuple[Arg, ...] = ()
    level: str = "NORMAL"          # NORMAL, VITAL, CRITICAL (ISO 14950)
    warning: str | None = None     # warning Yamcs shows when sending (consequences on board)


TCS = (
    Cmd("PING", 0, "Sign of life, changes nothing"),
    Cmd("DEPLOY_PANELS", 1, "Deploy the solar arrays"),
    Cmd("STOW_PANELS", 2, "Stow the solar arrays"),
    Cmd("THRUSTER_FIRE", 3, "Fire now: slew into burn attitude, burn, slew back",
        (Arg("duration_s", "H", "Burn duration (limited on board per propulsion profile)", "s", minimum=1, maximum=MAX_BURN_S),
         Arg("direction", "B", "Thrust direction relative to the orbit", enum=DIRECTIONS)), level="VITAL"),
    Cmd("SET_TX", 4, "Switch the transmitter on or off", (Arg("state", "B", "Transmitter", enum=("OFF", "ON")),),
        warning="Transmitter off: no more telemetry and no acknowledgements until SET_TX ON is sent (blind)"),
    Cmd("SET_MODE", 5, "Set the operating mode", (Arg("mode", "B", "Mode", enum=("SAFE", "NOMINAL")),), level="VITAL"),
    Cmd("REBOOT_OBC", 6, "Reboot the on-board computer", level="CRITICAL",
        warning="10 s without telemetry, then SAFE mode, heaters off, a running maneuver is aborted"),
    Cmd("PROP_PREPARE", 7, "Burn preparation: heater for catalyst bed, cathode or valves (depending on the propulsion)",
        (Arg("state", "B", "Heater", enum=("OFF", "ON")),)),
    Cmd("BURN_SCHEDULE", 8, "Schedule a time-tagged burn: runs on board, even without contact",
        (Arg("exec_time", "I", "Ignition time (UTC)", time=True),
         Arg("duration_s", "H", "Burn duration (limited on board per propulsion profile)", "s", minimum=1, maximum=MAX_BURN_S),
         Arg("direction", "B", "Thrust direction relative to the orbit", enum=DIRECTIONS)), level="VITAL"),
    Cmd("BURN_CANCEL", 9, "Cancel a scheduled or running maneuver"),
)
TC_BY_OPCODE = {c.opcode: c for c in TCS}


def _payload_struct(fields) -> struct.Struct:
    return struct.Struct(">" + "".join(f.fmt for f in fields))


def pack_tm(apid: int, seq: int, time_ms: int, pkt_count: int, values: dict) -> bytes:
    """values: field name → number or text (text is translated to the number via enum)."""
    _, fields = PACKETS[apid]
    raw = []
    for f in fields:
        v = values[f.name]
        if f.fmt.endswith("s"):                          # text: ASCII, names that are too long are cut off
            v = str(v).encode("ascii", "replace")
        elif f.enum and isinstance(v, str):
            v = f.enum.index(v)
        raw.append(v)
    body = _payload_struct(fields).pack(*raw)
    total = TM_HEAD.size + len(body)
    w1 = (0 << 13) | (0 << 12) | (1 << 11) | apid      # version 0, type TM, sec. header present
    w2 = (3 << 14) | (seq & 0x3FFF)                     # "standalone" + counter
    return TM_HEAD.pack(w1, w2, total - 7, time_ms, pkt_count & 0xFFFFFFFF) + body


def unpack_tm(data: bytes) -> tuple[int, int, dict]:
    """Counterpart to pack_tm (for tests): (APID, time in ms, fields)."""
    w1, _, _, time_ms, _ = TM_HEAD.unpack_from(data)
    apid = w1 & 0x7FF
    _, fields = PACKETS[apid]
    vals = _payload_struct(fields).unpack_from(data, TM_HEAD.size)
    def text(f, v):
        if f.fmt.endswith("s"):
            return v.split(b"\0")[0].decode("ascii")
        return f.enum[v] if f.enum else v
    return apid, time_ms, {f.name: text(f, v) for f, v in zip(fields, vals)}


def unpack_tc(data: bytes) -> tuple[int, Cmd | None, dict]:
    """TC bytes → (CCSDS seq., command or None, arguments)."""
    w1, w2, _, opcode = TC_HEAD.unpack_from(data)
    seq = w2 & 0x3FFF
    cmd = TC_BY_OPCODE.get(opcode)
    if cmd is None or (w1 & 0x7FF) != APID_TC:
        return seq, None, {}
    vals = struct.unpack_from(">" + "".join(a.fmt for a in cmd.args), data, TC_HEAD.size)
    return seq, cmd, {a.name: (a.enum[v] if a.enum else v) for a, v in zip(cmd.args, vals)}
