"""Test of what others see of a session and of what is left after it (flyby/mcc.py with the real simulator, without Yamcs).

A stand-in for the Yamcs bridge hands the simulator's packets straight to the control room. Checks: spectators never get the
place of the ground station, their telemetry begins and ends with the contact of the whole circle, the operator can hide
circle and telemetry, and after every kind of hand-over nothing of the last session is left except callsign, satellite
and times in the control log.
Usage: python tests/test_handover.py
"""
import json
import math
import random
import re
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flyby import mcc as M  # noqa: E402
from flyby import server as S  # noqa: E402
from flyby.sat_sim import SatSim, make_handler  # noqa: E402
from tests.test_circle import ISS, fix  # noqa: E402

TLE = [ISS[0], fix(ISS[1]), fix(ISS[2])]
LAT, LON = 48.7654, 9.1234                         # a place that must not appear anywhere
NOW = 1704139200.0                                 # 1 Jan 2024 20:00 UTC, near the epoch of the TLE: no pass over Munich for 12 h
OTHER = dict(norad=25544, lat=-33.9249, lon=18.4241, min_el=10.0)
results = []


def check(label, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'OK ' if ok else 'FAIL'}] {label}{': ' + str(detail) if detail != '' else ''}")


class Bridge:
    """Keeps values like YamcsBridge, but gets the packets directly from the simulator."""
    connected, missing = True, []

    def __init__(self, sim):
        self.values, self.local, self.events, self.wipes = {}, {}, [], 0

        def send(apid, values):
            t = int(sim.t_last * 1000) / 1000      # like the time in the packet: whole milliseconds
            self.values.update({k: (v, None, t) for k, v in values.items()})
        sim._send = send

    def snapshot(self):
        return dict(self.values)

    def clear(self):
        self.values.clear()

    def set_local(self, v):
        self.local.update(v)

    def event(self, msg, severity="info"):
        self.events.append(msg)

    def wipe(self):
        self.values.clear()
        self.wipes += 1


class Rec:                                         # entry of the Yamcs command history, only the fields used
    def __init__(self, name, ok=None):
        self.name, self.comment, self.username, self.assignments = f"/flyby/{name}", None, "x", {}
        self.error, self.return_value, self.ok = None, None, ok

    def is_success(self):
        return self.ok


def main():
    logs = []
    sim = SatSim(tc_port=0, tm_port=9, yamcs_url="http://127.0.0.1:9", log=logs.append)
    ctl = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(sim))
    threading.Thread(target=ctl.serve_forever, daemon=True).start()
    bridge = Bridge(sim)
    M.ControlRoom._loop = lambda self: None        # no background: step() does the same once
    M.ControlRoom.CMD_GAP_S = 0
    now = [NOW]                                    # fixed, otherwise a real pass at the time of the test changes the results
    M.time.time = lambda: now[0]
    rnd = random.Random(1)                         # the same "random" circles in every run
    M.random.SystemRandom = lambda: rnd
    room = M.ControlRoom(bridge, M.SimClient(f"http://127.0.0.1:{ctl.server_port}"), lambda n: TLE, log=logs.append,
                         on_wipe=S.cache_clear)

    def step():
        """One second of the control room: simulator tick, status, passes, session."""
        sim.tick()
        st = room.sim.call("/status")
        st.pop("state", None)
        room.sim_status, room.sim_ok = st, True
        room._refresh_public(st)
        room._refresh_passes(st)
        while room._pass_busy:
            time.sleep(0.01)
        room._check_session()

    def place_in(x) -> list:
        """Everything in the text that gives away the station: the place itself, also rounded to 3 or 2 decimals.
        Compares whole numbers: another value that only begins with the same digits is not a trace of the place."""
        text = x if isinstance(x, str) else json.dumps(x, default=str)
        return [m for m in re.findall(r"\d+\.\d+", text)
                if any(abs(float(m) - v) < 0.00015 or float(m) in (round(v, 3), round(v, 2)) for v in (LAT, LON))]

    # ---- During a session ----------------------------------------------------------------------------------------
    a = room.enter(None, dict(norad=25544, lat=LAT, lon=LON, min_el=10.0, time=now[0]), "ALPHA")
    room.clock(a, {"speed": 0})
    step()
    op, sp = room.state(a, 0), room.state("spectator", 0)
    check("The operator sees the exact station", op["sim"]["station"]["lat"] == LAT and op["passes"])
    c = sp["sim"]["station"]
    d = math.hypot((c["lat"] - LAT) * 111.2, (c["lon"] - LON) * 111.2 * math.cos(math.radians(LAT)))
    check("Spectators get a circle of 25 km that contains it", c["radius_km"] == 25 and 0 < d <= 25, f"center {d:.1f} km away")
    check("The place is nowhere in what spectators get", not place_in(sp), place_in(sp))
    exact = {round(p["aos"]) for p in op["passes"]} | {round(p["los"]) for p in op["passes"]}
    check("Their pass list has no AOS or LOS of the station", sp["passes"] and len(
        exact & {round(p[k]) for p in sp["passes"] for k in ("aos", "los")}) <= 2, f"{len(sp['passes'])} passes")
    check("Azimuth, elevation, distance and countdown come from the circle", all(
        sp["tm"][k] != op["tm"][k] for k in ("gs_elevation", "gs_azimuth", "gs_range")) and sp["sim"]["next_aos"] != op["sim"]["next_aos"])
    room.scenario(a, dict(norad=25544, lat=LAT + 0.0001, lon=LON, min_el=10.0))
    check("The circle stays the same for a station inside it", len(room.circles) == 1)
    room.scenario(a, dict(norad=25544, lat=LAT, lon=LON, min_el=10.0))
    room.clock(a, {"speed": 0})
    step()

    # through a pass in steps of 1 s (time set by hand)
    p = max(room.state(a, 0)["passes"][:8], key=lambda p: p["max_el"])
    pub = min(room.public_passes, key=lambda q: abs(q["aos"] - p["aos"]))
    first = last = None
    shown = []
    sim.set_clock(t=p["aos"] - 5)
    n0 = room.event_id
    for u in [*range(-4, 25), *range(int(p["los"] - p["aos"]) - 25, int(p["los"] - p["aos"]) + 5)]:
        sim.clock.set(p["aos"] + u, 0)
        step()
        op, sp = room.state(a, 0), room.state("spectator", 0)
        room._yamcs_command("done", Rec(f"T{u}", ok=True))
        shown.append((u, op["sim"]["contact"], sp["sim"]["contact"], op["hk_time"], sp["hk_time"]))
        if sp["hk_time"] is not None:
            first = first or sp["hk_time"]
            last = sp["hk_time"]
    op_t = [s[3] for s in shown if s[3] is not None]
    check("Telemetry for spectators begins with the contact of the circle", pub["aos"] - 0.1 <= first <= pub["aos"] + 1.1
          and first > op_t[0], f"{first - op_t[0]:.0f} s after the operator's")
    check("... and ends with it, the last values stay", pub["los"] - 1.1 <= last <= pub["los"] + 0.1 and last < op_t[-1],
          f"{op_t[-1] - last:.0f} s before the operator's")
    check("Contact likewise", all(o or not s for _, o, s, _, _ in shown) and any(o and not s for _, o, s, _, _ in shown))
    names = lambda st: {int(m) for m in re.findall(r"< T(-?\d+): executed", json.dumps(st["log"]))}   # noqa: E731
    seen, allowed = names(room.state("spectator", n0)), {u for u, _, s, _, _ in shown if s}
    check("Acknowledgements in the log only during this contact", seen == allowed and names(room.state(a, n0)) > seen,
          f"{len(seen)} of {len(shown)}")
    check("Number of packets and on-board state are not sent to spectators", "tm_count" in op["tm"]
          and "tm_count" not in sp["tm"] and "state" not in sp["sim"] and "public" not in sp["sim"])
    check("The server log does not contain the place either", not place_in(" ".join(logs)))

    # ---- What the operator shares ----------------------------------------------------------------------------------
    try:
        room.share("spectator", True, True)
        ok = False
    except PermissionError:
        ok = True
    check("Only the operator decides what is shared", ok)
    room.share(a, False, True)
    sp = room.state("spectator", 0)
    check("Station hidden: no circle, passes, directions or countdown, telemetry stays", "station" not in sp["sim"]
          and not sp["passes"] and not set(M.PLACE_PARAMS) & set(sp["tm"]) and "battery_soc" in sp["tm"]
          and not {"elevation", "azimuth", "range_km", "next_aos", "next_los"} & set(sp["sim"]))
    room.share(a, False, False)
    n = room.event_id
    room.clock(a, {"speed": 10})
    sp = room.state("spectator", n)
    check("Both hidden: only callsign, satellite and clock are left", sp["session"]["operator"] == "ALPHA" and sp["tm"] == {}
          and set(sp["sim"]) == {"sim_time", "sim_unix", "speed", "satellite", "profile"} and not sp["log"], sorted(sp["sim"]))
    try:
        room.orbit(int(now[0] // 3600) * 3600, "spectator")
        ok = False
    except PermissionError:
        ok = True
    check("... and the simulated orbit is not handed out, except to the operator", ok
          and room.orbit(int(now[0] // 3600) * 3600, a)["sim"])

    # ---- Every kind of hand-over --------------------------------------------------------------------------------------
    def clean(label, circles=0):
        st = room.state("spectator", 0)
        text = json.dumps([st, room.sim_status, room.public_tm, room.pass_list, list(room.events), bridge.local, bridge.values,
                           room.operator, room.queue], default=str)
        left = [r["callsign"] for r in st["control_log"]]
        check(f"{label}: nothing of the place is left", not place_in(text) and len(room.circles) == circles
              and "_orbit_cache" not in room.__dict__ and not S._cache and bridge.wipes == wipes + 1, place_in(text))
        check(f"{label}: log, telemetry and shares begin anew", not any("< T" in e[2] or "Speed" in e[2] for e in room.events)
              and "battery_soc" not in st["tm"] and st["share"] == M.ControlRoom.SHARE and left[-1:] != [], left)
        s = room.sim_status
        check(f"{label}: time now, speed 1×, no burns", abs(s["sim_unix"] - now[0]) < 5 and s["speed"] == 1
              and not s["orbit"]["burns"], f"{s['sim_unix'] - now[0]:.1f} s, {s['speed']:g}×")

    def session(token):
        """A session with traces: place, time lapse, burn, telemetry, log, computed passes."""
        room.clock(token, {"time": now[0] + 7200})
        room.clock(token, {"speed": 60})
        sim.geo.orbit.burn(sim.t_last, 60, "PROGRADE", 25.6)
        sim.burns.append(dict(dv_act=1.0, dv_plan=1.0))
        room._yamcs_command("done", Rec("T1", ok=True))
        bridge.values["battery_soc"] = (50.0, None, now[0])
        room.publish_plan(dict(site=dict(lat=LAT, lon=LON), passes=[], min_el_deg=10))
        S._cache["x"] = (now[0], b"x", {})
        room.orbit(int(now[0] // 3600) * 3600, token)
        step()
        return bridge.wipes, room.session_no, room.event_id

    here = dict(norad=25544, lat=LAT, lon=LON, min_el=10.0, time=now[0])
    wipes, no, eid = session(a)
    room.leave(a)
    clean("Hand over, nobody waiting")
    st = room.state("spectator", eid)
    check("... default station Munich, not a secret and therefore exact", st["sim"]["station"]["lat"] == 48.137
          and st["sim"]["station"]["radius_km"] == 0)
    check("... browsers notice the change and get the new log lines", st["session_no"] == no + 1 and len(st["log"]) >= 2
          and st["last_id"] > eid, [e[2] for e in st["log"]][:2])

    b = room.enter(None, here, "BRAVO")
    c = room.enter(None, dict(OTHER, time=now[0] + 5000), "CHARLIE")
    wipes, no, eid = session(b)
    room.leave(b)
    clean("Hand over to someone waiting", circles=1)
    check("... with their own satellite and station", room.sim_status["station"]["lat"] == OTHER["lat"]
          and room.state(c, 0)["session"]["role"] == "operator")
    check("The previous operator is a spectator now and sees only the circle",
          room.state(b, 0)["sim"]["station"]["radius_km"] == 25)
    room.leave(c)

    d = room.enter(None, here, "DELTA")
    wipes, no, eid = session(d)
    now[0] += room.GONE_S + 1
    room._check_session()
    clean("Browser closed")

    e = room.enter(None, here, "ECHO")
    wipes, no, eid = session(e)
    now[0] += room.alive_after_s + room.alive_wait_s + 1
    room.state(e, 0)
    room._check_session()
    clean("No sign of life")

    # The simulator does not answer at the hand-over: show nothing until the reset has worked
    f = room.enter(None, here, "FOXTROT")
    wipes, no, eid = session(f)
    url, room.sim.url = room.sim.url, "http://127.0.0.1:9"
    room.leave(f)
    st = room.state("spectator", 0)
    check("Simulator gone at the hand-over: nothing is shown, the reset stays due", room.reset_due and not st["sim"]
          and not st["passes"] and not place_in(st))
    room.sim.url = url
    room._reset_after_session()
    step()
    clean("... as soon as it answers again")
    check("Nothing of the place in the server log", not place_in(" ".join(logs)), place_in(" ".join(logs)))
    ctl.shutdown()

    print("Result:", "all OK" if all(results) else f"{results.count(False)} failures")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
