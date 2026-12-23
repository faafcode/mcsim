"""Test of the pass computation queue in flyby/server.py: the newest request of a device wins.

Two devices A and B. A's older request is cancelled while it is computing, B's older request while it waits in the
queue; the newest request of each device still finishes. A request without a device id is never cancelled.
build_plan is replaced by a slow fake, so no network and no Skyfield are needed.
Usage: python tests/test_plan_queue.py
"""
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flyby import server as S  # noqa: E402

results = []


def check(label, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'OK ' if ok else 'FAIL'}] {label}{': ' + str(detail) if detail != '' else ''}")


def fake_plan(lat, lon, alt, sat, group, hours, min_el, max_sats, progress, **kw):
    for i in range(20):
        progress("passes", i, 20, "")
        time.sleep(0.05)
    return {"satellites": [], "passes": [], "site": None, "min_el": min_el}


def main():
    S.build_plan = fake_plan
    S.czml_packets = lambda plan: [{}]
    res = {}

    def run(name, device, min_el):
        args = dict(lat=1.0, lon=2.0, alt=0.0, buildings=False, spot="ground", floor=0, hours=24, min_el=min_el,
                    max_sats=5, sat=None, sats=None, group="stations")
        try:
            S.compute(args, lambda *a: None, device)
            res[name] = "done"
        except S.Superseded:
            res[name] = "cancelled"

    def start(name, device, min_el, wait=0.15):
        t = threading.Thread(target=run, args=(name, device, min_el))
        t.start()
        time.sleep(wait)
        return t

    threads = [start("A1", "deviceAAAA", 1),        # computes
               start("B1", "deviceBBBB", 2),        # waits in the queue behind A1
               start("A2", "deviceAAAA", 3),        # same device as A1: A1 stops, A2 queues
               start("B2", "deviceBBBB", 4),        # same device as B1: B1 leaves the queue
               start("N1", None, 5),                # no device id: never cancelled
               start("N2", None, 6)]
    for t in threads:
        t.join()
    check("Same device, older request computing: cancelled", res.get("A1") == "cancelled", res.get("A1"))
    check("Same device, older request waiting in the queue: cancelled", res.get("B1") == "cancelled", res.get("B1"))
    check("Newest request of each device finishes", res.get("A2") == res.get("B2") == "done", (res.get("A2"), res.get("B2")))
    check("Different devices queue instead of cancelling each other, no id = no cancelling",
          res.get("N1") == res.get("N2") == "done", (res.get("N1"), res.get("N2")))
    check("The compute slot is free again afterwards", S._lock.acquire(blocking=False))
    S._lock.release()

    print("Result:", "all OK" if all(results) else f"{results.count(False)} failures")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
