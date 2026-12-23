"""Test of the propulsion profiles (flyby/propulsion.py) in the simulator, without Yamcs and without network.

Checks per profile what happens on board: assignment to the satellite, readiness to fire with reason (prop_ready_reason,
the basis of the Yamcs lock), preparation (heater), burn duration limits, Δv from the rocket equation,
electric thrust only in sunlight, empty tank, rewinding during a burn, thrust arcs for Cesium.
Usage: python tests/test_propulsion.py
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flyby import propulsion as P  # noqa: E402
from flyby import tmtc  # noqa: E402
from flyby.sat_sim import SatSim  # noqa: E402

# Fixed ISS TLE (epoch 2026-12-09), as in test_orbit.py
ISS = ["ISS (ZARYA)",
       "1 25544U 98067A   26343.90563013  .00007536  00000+0  14076-3 0  9996",
       "2 25544  51.6298 150.4438 0007256 113.1141 247.0613 15.49811391598995"]
U0 = 1797000000.0          # 2026-12-10, shortly after the epoch
TC = {c.name: c for c in tmtc.TCS}
results = []


def check(label, ok, detail=""):
    print(f"[{'OK ' if ok else 'FAIL'}] {label}{(': ' + str(detail)) if detail != '' else ''}")
    results.append(bool(ok))


def new_sim(profile):
    sim = SatSim(tc_port=0, tm_port=9, yamcs_url="http://127.0.0.1:9", log=lambda m: None)
    sim.load_scenario(ISS, 48.14, 11.58, 0, 10, U0, 0, profile)   # speed 0: the clock moves only via set_clock
    return sim


def tc(sim, name, **args):
    with sim.lock:
        r = sim._execute(TC[name], args)
        sim.state.last_tc, sim.state.last_tc_result = name, r[0]
        return r


def go(sim, dt):
    sim.set_clock(t=sim.t_last + dt)


def main():
    # Assignment
    cases = [("ISS (ZARYA)", 25544, 15.5, "STATION"), ("STARLINK-1007", 44713, 15.06, "HALL"),
             ("COSMOS 2251 DEB", 34427, 14.6, "NONE"), ("SL-16 R/B", 22220, 14.2, "NONE"),
             ("ASTRA 1KR", 29055, 1.0027, "BIPROP_GEO"), ("SOMESAT", 99999, 15.2, "HPGP_1N"),
             ("SHENZHOU-21 (SZ-21)", 70001, 15.6, "SPACECRAFT"), ("SZ-21", 70002, 15.6, "SPACECRAFT"), ("SZ-21 MODULE", 66515, 16.1, "NONE"),
             ("SOYUZ-MS 27", 70003, 15.5, "SPACECRAFT"), ("SOYUZ-2.1B R/B", 70004, 15.0, "NONE"),
             ("SES-15", 42709, 1.0027, "ION"), ("GPS BIIF-1  (PRN 25)", 36585, 2.0, "MONO_HYD"),
             ("HERTZ-1", 70005, 15.0, "HPGP_1N")]
    got = [P.assign(n, k, mm)[0] for n, k, mm, _ in cases]
    check("Assignment: station, Starlink, debris, rocket body, GEO, default, spacecraft, ion, hydrazine",
          got == [c[3] for c in cases], got)
    p, why = P.resolve("SHENZHOU-21 (SZ-21)", 70001, 15.6)
    check("Mass from the table (Shenzhou 7.84 t), Δv as in the class",
          abs(p.dry_kg + p.prop_kg - 7840) < 1e-6 and abs(p.dv_remaining(p.prop_kg)
                                                          - P.PROFILES["SPACECRAFT"].dv_remaining(900.0)) < 1e-6
          and "table" in why, f"{p.dry_kg + p.prop_kg:.0f} kg, {why}")
    check("Profiles in telemetry (enum) = profile list", tmtc.HK[[f.name for f in tmtc.HK].index("prop_profile")].enum
          == P.KEYS)

    # 12U with 1 N HPGP: not ready when cold, preheat, fire, Δv from the rocket equation
    sim = new_sim("HPGP_1N")
    s, p = sim.state, sim.profile
    check("HPGP: not ready to fire when cold", s.prop_ready == "NOT_READY" and s.prop_ready_reason == "PREP_COLD",
          f"{s.prep_temp:.0f} °C, needs {s.prep_min:.0f} °C")
    check("HPGP: firing cold rejected on board", tc(sim, "THRUSTER_FIRE", duration_s=60, direction="PROGRADE")
          == ("REJECTED", "PREP_COLD"))
    check("HPGP: 601 s too long", tc(sim, "BURN_SCHEDULE", exec_time=U0 + 3600, duration_s=601,
                                     direction="PROGRADE") == ("REJECTED", "INVALID_ARG"))
    tc(sim, "PROP_PREPARE", state="ON")
    need = p.prep.time_to_ready(s.prep_temp)
    go(sim, need + 30)
    check("HPGP: ready after preheating", s.prop_ready == "READY", f"{s.prep_temp:.0f} °C after {need / 60:.1f} min")
    m0, dv_rem0 = s.sc_mass, s.dv_remaining
    tc(sim, "THRUSTER_FIRE", duration_s=60, direction="PROGRADE")
    check("HPGP: BUSY during the maneuver", s.prop_ready_reason == "BUSY")
    go(sim, p.slew_s + 60 + p.slew_s + 5)
    b = sim.burns[-1]
    dv_expect = p.ve * math.log(m0 / (m0 - p.mdot * b["fire_s"]))
    check("HPGP: burnout, Δv ≈ rocket equation (thrust scatter 2 %)",
          s.last_burn_result == "COMPLETED" and abs(s.burn_dv_act / dv_expect - 1) < 0.08,
          f"{s.burn_dv_act:.3f} m/s (without scatter {dv_expect:.3f})")
    check("HPGP: propellant = orbit computation, Δv left drops by the Δv",
          abs(s.prop_mass - (p.prop_kg - sim.geo.orbit.timeline[-2].burn["prop_kg"])) < 1e-9
          and abs((dv_rem0 - s.dv_remaining) - s.burn_dv_act) < 0.05,
          f"{s.prop_mass * 1000:.1f} g left, Δv left {dv_rem0:.1f} → {s.dv_remaining:.1f} m/s")
    arcs = sim.orbit_track(b["t_fire"] - 600, 1, 30)["arcs"]
    check("HPGP: one thrust arc for Cesium", len(arcs) == 1 and len(arcs[0]) >= 6, f"{len(arcs[0]) // 3} points")

    # No propulsion
    sim = new_sim("NONE")
    s = sim.state
    check("No propulsion: NO_THRUSTER everywhere", s.prop_ready_reason == "NO_THRUSTER"
          and tc(sim, "THRUSTER_FIRE", duration_s=10, direction="PROGRADE") == ("REJECTED", "NO_THRUSTER")
          and tc(sim, "PROP_PREPARE", state="ON") == ("REJECTED", "NO_THRUSTER") and s.dv_remaining == 0)

    # Cold gas: nothing to prepare, ready at once; an empty tank ends the burn early
    sim = new_sim("COLD_GAS")
    s, p = sim.state, sim.profile
    check("Cold gas: ready at once, preparation not needed", s.prop_ready == "READY"
          and tc(sim, "PROP_PREPARE", state="ON") == ("REJECTED", "NOT_APPLICABLE"))
    s.set_propellant(0.002)                                # test shortcut: almost empty tank
    tc(sim, "THRUSTER_FIRE", duration_s=600, direction="RETROGRADE")
    go(sim, p.slew_s + 600 + p.slew_s + 5)
    b = sim.burns[-1]
    check("Cold gas: tank empty → PROP_DEPLETED, early burnout", s.last_burn_result == "PROP_DEPLETED"
          and s.prop_mass < 1e-6 and abs(b["duration"] - 0.002 / p.mdot) < 2 and s.prop_ready_reason == "NO_PROPELLANT",
          f"after {b['duration']:.0f} s (expected {0.002 / p.mdot:.0f} s)")

    # Hall: thrust only in sunlight, long burns, pauses in the Earth's shadow
    sim = new_sim("HALL")
    s, p = sim.state, sim.profile
    check("Hall: 6 h allowed, no more", tc(sim, "BURN_SCHEDULE", exec_time=U0 + 3600, duration_s=21601,
                                                 direction="PROGRADE") == ("REJECTED", "INVALID_ARG"))
    t_fire = U0 + 3600
    tc(sim, "BURN_SCHEDULE", exec_time=t_fire, duration_s=3 * 3600, direction="PROGRADE")
    plan = s.burn_dv_plan
    go(sim, t_fire - sim.t_last - p.slew_s - p.prep.lead_s + 5)
    check("Hall: on-board sequence preheats the cathode", s.prep_state == "ON" and s.burn_state == "ARMED")
    go(sim, p.prep.lead_s + p.slew_s)
    states = set()
    for _ in range(36):                                    # 3 h in 5 min steps
        go(sim, 300)
        states.add(s.thruster_state)
    go(sim, 3 * 3600 - 36 * 300 + p.slew_s + 30)
    b = sim.burns[-1]
    check("Hall: paused in the Earth's shadow, thrust in sunlight", {"FIRING", "PAUSED"} <= states, sorted(states))
    check("Hall: thrust only part of the time, several arcs", s.last_burn_result == "COMPLETED" and len(b["spans"]) >= 2
          and b["fire_s"] < 0.95 * b["duration"], f"{len(b['spans'])} arcs, {b['fire_s'] / 60:.0f} of "
          f"{b['duration'] / 60:.0f} min thrust")
    dv_fire = p.ve * math.log(p.dry_kg + p.prop_kg) - p.ve * math.log(p.dry_kg + p.prop_kg - p.mdot * b["fire_s"])
    check("Hall: Δv matches the thrust time, the plan accounts for the shadow",
          abs(s.burn_dv_act / dv_fire - 1) < 0.08 and abs(plan / s.burn_dv_act - 1) < 0.15,
          f"achieved {s.burn_dv_act:.3f}, from thrust time {dv_fire:.3f}, planned {plan:.3f} m/s")
    check("Hall: battery holds (power draw only with thrust in sunlight)", s.battery_soc > 40, f"{s.battery_soc:.0f} %")

    # Back in time during a burn: initial state (fresh on-board state, orbit from the TLE, burns gone)
    sim = new_sim("STATION")
    s, p = sim.state, sim.profile
    prop0 = s.prop_mass
    tc(sim, "THRUSTER_FIRE", duration_s=600, direction="PROGRADE")
    go(sim, p.slew_s + 200)
    firing = s.burn_state == "FIRING" and s.prop_mass < prop0
    t_back = sim.t_last - 3600
    sim.set_clock(t=t_back)
    n = sim.state
    check("Station: back in time resets to the initial state", firing and n is not s and n.burn_state == "IDLE"
          and n.prop_mass == prop0 and not sim.burns and not sim.geo.orbit.maneuvered
          and abs(sim.t_last - t_back) < 2, f"propellant {n.prop_mass:.2f} kg, {len(sim.burns)} burns")

    # GEO: immediate (10 s configuration instead of a slew), preheat the valves
    sim = new_sim("BIPROP_GEO")
    s, p = sim.state, sim.profile
    check("GEO: valves cold", s.prop_ready_reason == "PREP_COLD")
    tc(sim, "PROP_PREPARE", state="ON")
    go(sim, p.prep.time_to_ready(s.prep_temp) + 30)
    r = tc(sim, "THRUSTER_FIRE", duration_s=300, direction="PROGRADE")
    go(sim, p.slew_s + 1)
    check("GEO: fires after 10 s", r == ("EXECUTED", "NONE") and s.thruster_state == "FIRING", s.burn_state)

    print("Result:", "all OK" if all(results) else f"{results.count(False)} failures")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
