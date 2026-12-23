"""End-to-end test: every command gets its own acknowledgement. Yamcs must be running, a simulator must not.

The simulator runs in the same process, some commands are dropped on the way to the satellite. The acknowledgement
of another command must not tick them off (yamcs/mdb_build.py, ACK_CHECK).
Usage: python yamcs/test_ack.py      (Yamcs in a container: env TC_BIND=0.0.0.0 python yamcs/test_ack.py)
"""
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from yamcs.client import YamcsClient  # noqa: E402

from flyby import tmtc  # noqa: E402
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
    aos, _ = sim.geo.next_pass(time.time() + 600)
    sim.set_clock(t=aos + 20, speed=1)

    lost = set()                       # names of the commands that never arrive
    arrive = sim.on_tc

    def on_tc(data):
        cmd = tmtc.unpack_tc(data)[1]
        if cmd and cmd.name in lost:
            print(f"    {cmd.name} lost on the way")
            return
        arrive(data)
    sim.on_tc = on_tc
    threading.Thread(target=sim.run, daemon=True).start()
    time.sleep(3)

    proc = YamcsClient("127.0.0.1:8090").get_processor("flyby", "realtime")
    conn = proc.create_command_connection()

    def send(name, **args):
        return conn.issue(f"/flyby/{name}", args=args or None)

    a = send("PING")
    a.await_complete(timeout=8)
    check("One command: executed", a.is_success(), a.error)

    lost.add("PING")
    t0 = time.time()
    a = send("PING")
    time.sleep(0.5)
    b = send("PROP_PREPARE", state="ON")
    b.await_complete(timeout=8)
    check("A lost, B acknowledged: B executed", b.is_success(), b.error)
    check("A still open, B's acknowledgement does not count", not a.is_complete())
    a.await_complete(timeout=8)
    check("A failed after 5 s without its own acknowledgement", not a.is_success() and time.time() - t0 > 4.5,
          f"{time.time() - t0:.1f} s, {a.error}")
    lost.clear()

    soon = datetime.fromtimestamp(sim.clock.now() + 5, timezone.utc)      # too close: rejected on board
    a = send("BURN_SCHEDULE", exec_time=soon, duration_s=10, direction="PROGRADE")
    b = send("PING")
    c = send("PROP_PREPARE", state="OFF")
    for x in (a, b, c):
        x.await_complete(timeout=8)
    check("Three at once, the first one rejected: only this one failed",
          not a.is_success() and b.is_success() and c.is_success(), f"{a.error} | {b.error} | {c.error}")
    check("Reason of the rejection arrives", "INVALID_TIME" in str(a.error), a.error)

    print("Result:", "all OK" if all(results) else f"{results.count(False)} failures")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
