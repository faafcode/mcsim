"""Test of the control hand-out in the control room (flyby/mcc.py), without Yamcs and without the simulator.

Checks: sign-in with callsign, queue, no time slot any more, sign-of-life check after
alive_after_s without an action, sign-out after alive_wait_s without an answer, control log (also after a restart),
callsign as a comment in the Yamcs command, reset of the simulation at every hand-over.
The clock is replaced via time.time, so 25 minutes do not take 25 minutes.
Usage: python tests/test_control.py
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flyby import mcc as M  # noqa: E402

results = []


def check(label, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'OK ' if ok else 'FAIL'}] {label}{': ' + str(detail) if detail != '' else ''}")


class FakeBridge:
    connected = True

    def __init__(self):
        self.local, self.events, self.issued, self.wiped = {}, [], [], 0

    def set_local(self, v):
        self.local.update(v)

    def event(self, msg, severity="info"):
        self.events.append((severity, msg))

    def clear(self):
        pass

    def wipe(self):
        self.wiped += 1

    def snapshot(self):
        return {}

    def issue(self, name, args, comment=None):
        self.issued.append((name, comment))


class FakeSim:
    def call(self, path, body=None):
        return {"satellite": {"name": "ISS (ZARYA)", "norad": 25544}}


class RecSim:
    """Simulator stand-in that records every call (currently running at 60×)."""
    def __init__(self):
        self.calls = []

    def call(self, path, body=None):
        if path != "/status":
            self.calls.append((path, body))
        return {"satellite": {"name": "ISS (ZARYA)", "norad": 25544}, "speed": 60.0,
                "station": {"lat": 48.1, "lon": 11.6, "alt_m": 0, "min_el": 10}}


class Clock:
    t = 1_800_000_000.0

    def __call__(self):
        return self.t


def main():
    clock = Clock()
    M.time.time = clock                     # replace the module's clock (only in this test)
    ControlRoom = M.ControlRoom
    ControlRoom._loop = lambda self: None   # no background loop: tick() calls _check_session itself
    tmp = Path(tempfile.mkdtemp()) / "control_log.json"
    bridge = FakeBridge()
    room = ControlRoom(bridge, FakeSim(), lambda n: ["ISS (ZARYA)", "1", "2"], log=lambda s: None,
                       alive_after_s=20 * 60, alive_wait_s=5 * 60, log_file=tmp)
    room.sim_status = FakeSim().call("/status")   # otherwise _loop fetches it every second

    def tick(seconds, *tokens):
        """Let time pass; the browsers of the given tokens keep polling meanwhile."""
        end = clock.t + seconds
        while clock.t < end:
            clock.t = min(end, clock.t + 30)
            for t in tokens:
                room.state(t, 0)
            room._check_session()

    # 1. A callsign is required and is checked
    for bad in ("", "x", "much-too-long-callsign", "<b>", "A B"):
        try:
            room.enter(None, None, bad)
            ok = False
        except ValueError:
            ok = True
        if not ok:
            break
    check("Invalid callsigns are rejected", ok)
    a = room.enter(None, None, " operator ")
    st = room.state(a, 0)["session"]
    check("Sign-in with callsign, upper case", st["role"] == "operator" and st["callsign"] == "OPERATOR",
          f"{st['role']}, {st['callsign']}")
    check("Callsign as ground parameter and Yamcs event", bridge.local["mcc_operator"] == "OPERATOR"
          and "OPERATOR" in bridge.events[-1][1], bridge.events[-1][1])

    # 2. The same callsign a second time: rejected. Another callsign: queue
    try:
        room.enter(None, None, "OPERATOR")
        ok = False
    except ValueError:
        ok = True
    check("Duplicate callsign rejected", ok)
    b = room.enter(None, None, "OPS-2")
    st_b = room.state(b, 0)["session"]
    check("Second operator waits, sees who is in control", st_b["role"] == "queued" and st_b["operator"] == "OPERATOR",
          f"{st_b['role']}, in control {st_b['operator']}")

    # 3. No time slot: 19 min with a second one waiting, but without an action → OPERATOR stays, no check
    tick(19 * 60, a, b)
    st = room.state(a, 0)["session"]
    check("After 19 min: still in control, no check (no 10 min slot any more)",
          st["role"] == "operator" and st["alive_left_s"] is None)

    # 4. After 20 min: sign-of-life check, an answer resets it
    tick(90, a, b)
    st = room.state(a, 0)["session"]
    check("After 20 min: sign-of-life check with countdown", st["alive_left_s"] is not None
          and 200 <= st["alive_left_s"] <= 300, f"{st['alive_left_s']} s left")
    room.alive(a)
    st = room.state(a, 0)["session"]
    check("Don't Panic! confirmed: check gone, 20 min again", st["alive_left_s"] is None
          and any("Don't Panic" in e[2] for e in room.events))

    # 5. A command counts as an action and carries the callsign as a comment
    tick(10 * 60, a, b)
    clock.t += 1
    room.command(a, "PING", {})
    check("Command with callsign as Yamcs comment", bridge.issued[-1] == ("PING", "McSim Lab · Operator OPERATOR"),
          bridge.issued[-1][1])
    tick(15 * 60, a, b)
    check("Command reset the idle time (no check 15 min later)",
          room.state(a, 0)["session"]["alive_left_s"] is None)

    # 5b. Yamcs command history → panel log: origin and result
    class Rec:                              # like yamcs.client CommandHistory, only the fields used
        def __init__(self, name, comment=None, user=None, args=None, ok=None, error=None, ret=None):
            self.name, self.comment, self.username = f"/flyby/{name}", comment, user
            self.assignments, self.error, self.return_value, self._ok = args or {}, error, ret, ok

        def is_success(self):
            return self._ok
    n0 = room.event_id
    room._yamcs_command("sent", Rec("PING", comment="McSim Lab · Operator OPERATOR"))
    room._yamcs_command("sent", Rec("SET_TX", user="guest", args={"state": "OFF"}))
    room._yamcs_command("done", Rec("THRUSTER_FIRE", ok=False, error="Transmission constraints check failed"))
    room._yamcs_command("done", Rec("THRUSTER_FIRE", ok=False, error="rejected on board: PREP_COLD"))
    room._yamcs_command("done", Rec("PING", ok=True))
    lines = [e[2] for e in room.events if e[0] > n0]
    check("Yamcs command history in the log: origin panel/Yamcs, lock, rejection on board",
          lines[0] == "> TC PING · Panel · OPERATOR" and lines[1] == '> TC SET_TX {"state": "OFF"} · from Yamcs (guest)'
          and "locked by Yamcs" in lines[2] and "rejected on board (PREP_COLD)" in lines[3]
          and lines[4] == "< PING: executed", " | ".join(lines))

    # 6. No answer: signed out after 20 + 5 min, the waiting one takes over
    tick(11 * 60, a, b)
    st_a, st_b = room.state(a, 0)["session"], room.state(b, 0)["session"]
    log = room.state(b, 0)["control_log"]
    check("Signed out after 5 min without an answer, OPS-2 takes over", st_a["role"] == "spectator"
          and st_b["role"] == "operator", f"OPERATOR {st_a['role']}, OPS-2 {st_b['role']}")
    check("Control log: newest first, with satellite and reason", [r["callsign"] for r in log] == ["OPS-2", "OPERATOR"]
          and log[1]["reason"] == "no sign of life" and log[1]["sat"] == "ISS (ZARYA)" and log[0]["until"] is None,
          "; ".join(f"{r['callsign']} {r['sat']} {r['reason']}" for r in log))
    check("Sign-out as a warning in Yamcs events", any(s == "warning" and "no sign of life" in m
                                                          for s, m in bridge.events))

    # 7. Browser closed: signed out after GONE_S
    tick(room.GONE_S + 30)
    check("Connection lost (tab closed): free after 150 s", room.operator is None and bridge.local["mcc_operator"] == "free")

    # 8. Restart: the log stays, open entries are closed
    c = room.enter(None, None, "NIGHT")
    room2 = ControlRoom(FakeBridge(), FakeSim(), lambda n: None, log=lambda s: None, log_file=tmp)
    log2 = room2.state(None, 0)["control_log"]
    check("Control log survives a restart", [r["callsign"] for r in log2] == ["NIGHT", "OPS-2", "OPERATOR"]
          and log2[0]["reason"] == "server restarted", f"{len(log2)} entries")
    room.leave(c)

    # 9. Every hand-over resets the simulation, also when someone is waiting (what it deletes: test_handover.py).
    #    Otherwise only "Now" (real time) and "Initial state" set time and speed, both only for the person in control.
    rs = RecSim()
    room3 = ControlRoom(FakeBridge(), rs, lambda n: ["ISS (ZARYA)", "1 x", "2 x"], log=lambda s: None,
                        log_file=Path(tempfile.mkdtemp()) / "log.json")
    room3.sim_status, room3.sim_ok = rs.call("/status"), True
    rs.calls.clear()
    d = room3.enter(None, None, "DEMO")
    q = room3.enter(None, {"norad": 25544, "lat": -33.9, "lon": 18.4, "min_el": 5, "time": clock.t + 9000}, "NEXT")
    room3.leave(d)
    sc = [c[1] for c in rs.calls if c[0] == "/scenario"]
    now = M.time.strftime("%Y-%m-%dT%H:%M:%SZ", M.time.gmtime(clock.t))
    check("Hand over to someone waiting: initial state over the default station first", len(sc) == 2
          and (sc[0]["lat"], sc[0]["lon"], sc[0]["speed"], sc[0]["time"]) == (48.137, 11.575, 1.0, now), sc[0])
    check("... then their satellite and station, now and at 1× (not the time when they queued up)",
          room3.operator["callsign"] == "NEXT" and (sc[1]["lat"], sc[1]["time"]) == (-33.9, now)
          and sc[1]["speed"] == 1.0, sc[1])
    rs.calls.clear()
    room3.leave(q)
    check("Control room free, nobody waiting: automatic initial state (now, 1×, default station)",
          [(c[0], c[1]["speed"], c[1]["lat"]) for c in rs.calls] == [("/scenario", 1.0, 48.137)]
          and any("Initial state" in e[2] for e in room3.events), rs.calls)
    rs.calls.clear()
    d = room3.enter(None, {"norad": 25544, "lat": 48.1, "lon": 11.6, "min_el": 10, "time": clock.t}, "DEMO")
    check("Loading a satellite keeps the speed (60×)", rs.calls[-1][0] == "/scenario" and rs.calls[-1][1]["speed"] == 60.0,
          rs.calls[-1])
    try:
        room3.initial("wrong")
        check("Initial state only for the person in control", False)
    except PermissionError:
        check("Initial state only for the person in control", True)
    clock.t += 1
    room3.initial(d)
    sc = rs.calls[-1][1]
    check("Initial state: satellite fresh from TLE, now, speed 1×", rs.calls[-1][0] == "/scenario" and sc["speed"] == 1.0
          and sc["time"] == M.time.strftime("%Y-%m-%dT%H:%M:%SZ", M.time.gmtime(clock.t)), sc)
    from flyby import server as S
    t_now = S._clock_args({"jump": "now"})
    check("\"Now\" = real time: time now and speed 1×", t_now.get("speed") == 1.0 and abs(t_now["time"] - clock.t) < 2, t_now)
    room3.leave(d)

    # 10. The user log (who was in control) keeps entries of the last 24 h only
    n = len(room3.control_log)
    clock.t += 24 * 3600 + 60
    e = room3.enter(None, None, "LATE")
    room3._check_session()
    check("Control log: entries older than 24 h deleted, current one stays",
          [r["callsign"] for r in room3.control_log] == ["LATE"] and n >= 2, f"{n} → {len(room3.control_log)}")
    room3.leave(e)

    print("Result:", "all OK" if all(results) else f"{results.count(False)} failures")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
