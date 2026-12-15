"""End-to-end test: sat_sim.py + Yamcs, a complete pass with commands.

Starts the simulator in the same process (ISS orbit over Munich, propulsion profile 12U CubeSat with 1 N thruster),
jumps into the next pass and commands through Yamcs like an operator. Also checks the locks on the ground
(Yamcs "transmission constraints") and the rejection on board. Yamcs must be running.
Usage: python yamcs/test_pass.py      (Yamcs in a container: env TC_BIND=0.0.0.0 python yamcs/test_pass.py)
"""
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from yamcs.client import YamcsClient  # noqa: E402

from flyby.sat_sim import SatSim  # noqa: E402
from flyby.tle import load_satellite  # noqa: E402

results = []


def check(label, ok, detail=""):
    print(f"[{'OK ' if ok else 'FAIL'}] {label}{(': ' + str(detail)) if detail != '' else ''}")
    results.append(bool(ok))


def main():
    sim = SatSim(tc_bind=os.environ.get("TC_BIND", "127.0.0.1"), log=lambda m: print("   ", m))
    iss = load_satellite("25544")
    sim.load_scenario([iss.name, *iss.tle_lines], 48.14, 11.58, 520, 10.0, profile="HPGP_1N")
    ev = sim.geo._events(time.time(), time.time() + 86400)  # take the longest pass of the next 24 h
    passes = [(a, b) for (a, ea), (b, eb) in zip(ev, ev[1:]) if ea == 0 and eb == 2]
    aos, los = max(passes, key=lambda p: p[1] - p[0])
    print(f"    Pass {datetime.fromtimestamp(aos, timezone.utc):%Y-%m-%d %H:%M} UTC, {(los - aos) / 60:.1f} min")
    sim.set_clock(t=aos + 20, speed=1)                     # 20 s after AOS: contact is up
    threading.Thread(target=sim.run, daemon=True).start()

    yc = YamcsClient("127.0.0.1:8090")
    proc = yc.get_processor("flyby", "realtime")
    conn = proc.create_command_connection()
    val = lambda p: proc.get_parameter_value(f"/flyby/{p}").eng_value  # noqa: E731

    def cmd(name, timeout=8, **args):
        c = conn.issue(f"/flyby/{name}", args=args or None)
        c.await_complete(timeout=timeout)
        return c

    def blocked(c):                                        # locked by Yamcs on the ground, not sent
        return not c.is_success() and "constraint" in str(c.error).lower()

    time.sleep(3)
    check("Contact in the pass", val("gs_link") == "LINK", f"elevation {val('gs_elevation'):.1f}°")
    check("HK arrives", val("battery_soc") > 0, f"battery {val('battery_soc'):.1f} %, {val('sunlit')}")
    check("Yamcs knows the satellite", val("sat_norad") == 25544 and val("sat_name") == iss.name.strip(),
          f"{val('sat_name')} ({val('sat_norad')})")

    c = cmd("DEPLOY_PANELS")
    check("Lock on the ground: arrays already deployed", blocked(c), c.error)
    c = cmd("BURN_CANCEL")
    check("Lock on the ground: no maneuver to cancel", blocked(c), c.error)
    c = cmd("STOW_PANELS")
    time.sleep(1.5)
    check("STOW_PANELS acknowledged", c.is_success() and val("panel_state") == "STOWING", val("panel_state"))
    sim.set_clock(speed=8)                                  # wait out the 30 s stow time in time lapse
    time.sleep(5)
    sim.set_clock(speed=1)
    time.sleep(1.5)
    check("Arrays stowed", val("panel_state") == "STOWED" and val("panel_angle") == 0,
          f"{val('panel_state')} {val('panel_angle'):.0f}°, solar {val('solar_power'):.1f} W")
    cmd("DEPLOY_PANELS")

    cmd("SET_MODE", mode="SAFE")
    time.sleep(1.5)                                         # wait for new HK: Yamcs checks the lock against it
    c = cmd("THRUSTER_FIRE", duration_s=3, direction="PROGRADE")
    check("Locked by Yamcs in SAFE mode", blocked(c) and val("prop_ready_reason") == "SAFE_MODE", c.error)
    cmd("SET_MODE", mode="NOMINAL")

    c = cmd("SET_TX", timeout=8, state="OFF")
    check("Transmitter off: no more acknowledgement", not c.is_success(), c.error)
    age = (yc.get_time("flyby") - proc.get_parameter_value("/flyby/tm_count").generation_time).total_seconds()
    check("Transmitter off: no TM", age > 4, f"last HK {age:.0f} s ago")
    c = cmd("SET_TX", state="ON")                           # sent blind, the acknowledgement comes with the transmitter
    check("Transmitter back on blind", c.is_success())

    boots = val("boot_count")
    c = cmd("REBOOT_OBC")
    time.sleep(12)
    check("Reboot: counter +1, SAFE mode", c.is_success() and val("boot_count") == boots + 1
          and val("obc_mode") == "SAFE", f"boot_count {val('boot_count')}, uptime {val('uptime_s')} s")

    cmd("SET_MODE", mode="NOMINAL")

    # Maneuver: precondition, slew, burn, new orbit
    time.sleep(1.5)
    c = cmd("THRUSTER_FIRE", duration_s=20, direction="PROGRADE")
    check("Cold catalyst bed: locked by Yamcs", blocked(c) and val("prop_ready_reason") == "PREP_COLD",
          f"{val('prep_temp'):.0f} °C, {c.error}")
    soon = datetime.fromtimestamp(sim.clock.now() + 5, timezone.utc)
    c = cmd("BURN_SCHEDULE", exec_time=soon, duration_s=10, direction="PROGRADE")
    check("Time tag too close: rejected on board (Yamcs lets it through)", not c.is_success()
          and "INVALID_TIME" in str(c.error), c.error)
    cmd("PROP_PREPARE", state="ON")
    with sim.lock:
        sim.state.prep_temp = 200.0                        # test shortcut: skip 10 min of preheating
    time.sleep(1.5)
    check("Heater on, bed hot, ready to fire", val("prep_state") == "ON" and val("prep_temp") > 150
          and val("prop_ready") == "READY", f"{val('prep_temp'):.0f} °C")
    c = cmd("THRUSTER_FIRE", duration_s=20, direction="PROGRADE")
    time.sleep(1.5)
    check("Fire command: slew into burn attitude", c.is_success() and val("burn_state") == "SLEW",
          f"{val('burn_state')}, ignition in {val('burn_countdown'):.0f} s")
    sim.set_clock(speed=10)
    time.sleep(5.8)                                        # 60 s slew in time lapse
    sim.set_clock(speed=1)
    time.sleep(1.5)
    check("Thruster fires", val("thruster_state") == "FIRING" and val("att_mode") == "BURN",
          f"{val('burn_state')} {val('att_mode')}")
    sim.set_clock(speed=10)
    time.sleep(3)
    sim.set_clock(speed=1)
    time.sleep(1.5)
    check("Burnout, propellant used", val("thruster_state") == "OFF" and val("last_burn_result") == "COMPLETED"
          and val("prop_mass") < 1.6, f"Δv planned {val('burn_dv_plan'):.3f}, achieved {val('burn_dv_act'):.3f} m/s, "
          f"propellant {val('prop_mass') * 1000:.0f} g")
    check("New orbit (flight dynamics)", val("mnv_count") == 1 and val("orb_apogee") > val("tle_apogee")
          and val("dev_total") > 0, f"apogee {val('tle_apogee'):.2f} → {val('orb_apogee'):.2f} km, "
          f"distance to the TLE orbit {val('dev_total') * 1000:.0f} m")
    sim.set_clock(speed=10)
    time.sleep(6.5)                                        # 60 s back into Sun attitude
    sim.set_clock(speed=1)
    time.sleep(1.5)
    check("Back in Sun attitude", val("att_mode") == "SUN" and val("burn_state") == "IDLE",
          f"{val('att_mode')} {val('burn_state')}")
    t_tag = datetime.fromtimestamp(sim.clock.now() + 3600, timezone.utc)
    c = cmd("BURN_SCHEDULE", exec_time=t_tag, duration_s=10, direction="RETROGRADE")
    time.sleep(1.5)
    check("Time-tagged burn scheduled", c.is_success() and val("burn_state") == "ARMED",
          f"{val('burn_state')}, in {val('burn_countdown'):.0f} s")
    c = cmd("BURN_CANCEL")
    time.sleep(1.5)
    check("Scheduled burn cancelled", c.is_success() and val("last_burn_result") == "CANCELLED")

    sim.set_clock(speed=60)
    t0, m0 = time.time(), yc.get_time("flyby").timestamp()
    time.sleep(3)
    rate = (yc.get_time("flyby").timestamp() - m0) / (time.time() - t0)
    check("Time lapse 60×: Yamcs clock follows", 45 < rate < 75, f"{rate:.0f}× faster")

    sim.set_clock(t=los + 60, speed=1)
    time.sleep(2.5)
    c = cmd("PING", timeout=5)
    check("After LOS: command locked", val("gs_link") == "NO_LINK" and not c.is_success(), c.error)

    sim.set_clock(jump="next_aos", lead_s=-30)            # 30 s after AOS
    time.sleep(1.5)
    st = sim.status()
    check("Jump to the next pass", st["contact"] or st["elevation"] > 9, f"{st['sim_time']}, El {st['elevation']:.1f}°")
    sim.stop.set()
    print("Result:", "all OK" if all(results) else f"{results.count(False)} failures")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
