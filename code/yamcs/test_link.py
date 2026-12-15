"""Smoke test for the Yamcs instance "flyby", without the real simulator.

Emulates satellite + ground station over UDP and checks through the REST API (yamcs-client):
  1. TM arrives and is decoded (incl. limit alarm),
  2. without a radio link Yamcs blocks a command (transmission constraint), likewise firing as long as the
     satellite does not report "ready to fire" (prop_ready),
  3. with contact the command arrives over UDP and is completed by the acknowledgement,
  4. a rejection by the satellite ends up as a failure in the command history,
  5. Yamcs takes the time from the packets (time lapse).
Usage: python yamcs/test_link.py   (Yamcs must be running)
Yamcs in a container: TC_BIND=0.0.0.0 python yamcs/test_link.py  (commands then come through the container bridge)
"""
import os
import socket
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from yamcs.client import YamcsClient  # noqa: E402

from flyby import tmtc  # noqa: E402

YAMCS = "127.0.0.1:8090"
TM_ADDR, TC_PORT = ("127.0.0.1", 10015), 10025

tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
rx.bind((os.environ.get("TC_BIND", "127.0.0.1"), TC_PORT))
rx.settimeout(0.2)

state = {"t": int(time.time() * 1000), "speed": 1.0, "link": "LINK", "soc": 25.0, "reject": False}
counters = {"seq": 0, "pkt": 0}
received_tc = []


def send(apid, values):
    counters["seq"] += 1
    counters["pkt"] += 1
    tx.sendto(tmtc.pack_tm(apid, counters["seq"], state["t"], counters["pkt"], values), TM_ADDR)


# All fields with base values (first enum value or 0), then a few meaningful values
HK = {f.name: (f.enum[0] if f.enum else 0) for f in tmtc.HK}
HK.update(obc_mode="NOMINAL", uptime_s=100, boot_count=1, battery_soc=25.0, battery_voltage=7.4, solar_power=12.0,
          load_power=6.5, panel_state="DEPLOYED", panel_angle=90.0, propellant=80.0, tx_state="ON",
          latitude=48.1, longitude=11.6, altitude=420.0, sunlit="SUNLIT", prop_profile="HPGP_1N",
          prop_ready="READY", prop_ready_reason="NONE", prep_temp=200.0, prep_min=150.0)
GS = {f.name: (f.enum[0] if f.enum else 0) for f in tmtc.GS}
GS.update(gs_elevation=35.0, gs_azimuth=120.0, gs_range=700.0, sat_norad=99999, sat_name="TESTSAT",
          orb_perigee=400.0, dev_total=12.5)


def fake_satellite(stop):
    """1 Hz: send ground station + HK, receive and acknowledge commands."""
    last = time.monotonic()
    while not stop.is_set():
        now = time.monotonic()
        state["t"] += int((now - last) * 1000 * state["speed"])
        last = now
        send(tmtc.APID_GS, dict(GS, gs_link=state["link"]))
        if state["link"] == "LINK":
            send(tmtc.APID_HK, dict(HK, battery_soc=state["soc"], **state.get("hk", {})))
        try:
            data = rx.recv(256)
        except socket.timeout:
            continue
        seq, cmd, args = tmtc.unpack_tc(data)
        received_tc.append((seq, cmd.name if cmd else None, args, data.hex()))
        result, reason = ("REJECTED", "SAFE_MODE") if state["reject"] else ("EXECUTED", "NONE")
        send(tmtc.APID_ACK, dict(ack_opcode=cmd.name, ack_tc_seq=seq, ack_result=result, ack_reason=reason))


def check(label, ok, detail=""):
    print(f"[{'OK ' if ok else 'FAIL'}] {label}{(': ' + detail) if detail else ''}")
    return ok


def main():
    stop = threading.Event()
    threading.Thread(target=fake_satellite, args=(stop,), daemon=True).start()
    client = YamcsClient(YAMCS)
    proc = client.get_processor("flyby", "realtime")
    link_ok = all(link.status == "OK" for link in client.list_links("flyby"))
    results = [check("Links tm-in / tc-out active", link_ok)]
    time.sleep(3)

    pv = proc.get_parameter_value("/flyby/battery_soc")
    results.append(check("HK decoded", pv is not None and abs(pv.eng_value - 25.0) < 1e-3,
                         f"battery_soc = {pv.eng_value if pv else None} %, alarm {pv.monitoring_result if pv else None}"))
    results.append(check("Limit alarm (below 30 %)", pv is not None and pv.monitoring_result == "WARNING"))

    conn = proc.create_command_connection()

    # 2. No contact → Yamcs must not send
    state["link"] = "NO_LINK"
    time.sleep(1.5)
    n_before = len(received_tc)
    cmd = conn.issue("/flyby/PING")
    cmd.await_complete(timeout=5)
    results.append(check("Locked without contact", not cmd.is_success() and len(received_tc) == n_before,
                         str(cmd.error)))

    # 2b. Contact, but the satellite reports "not ready to fire" (catalyst bed cold) → firing locked
    state["link"] = "LINK"
    state["hk"] = dict(prop_ready="NOT_READY", prop_ready_reason="PREP_COLD", prep_temp=20.0)
    time.sleep(1.5)
    n_before = len(received_tc)
    cmd = conn.issue("/flyby/THRUSTER_FIRE", args={"duration_s": 12, "direction": "RETROGRADE"})
    cmd.await_complete(timeout=5)
    results.append(check("Not ready to fire: firing locked", not cmd.is_success() and len(received_tc) == n_before,
                         str(cmd.error)))
    state["hk"] = {}

    # 3. Contact → the command arrives, the acknowledgement completes it
    time.sleep(1.5)
    cmd = conn.issue("/flyby/THRUSTER_FIRE", args={"duration_s": 12, "direction": "RETROGRADE"})
    cmd.await_complete(timeout=8)
    last = received_tc[-1] if received_tc else None
    results.append(check("Command received over UDP",
                         last is not None and last[1] == "THRUSTER_FIRE"
                         and last[2] == {"duration_s": 12, "direction": "RETROGRADE"},
                         f"seq={last[0]}, bytes={last[3]}" if last else "nothing"))
    results.append(check("Acknowledgement → completed", cmd.is_success(), str(cmd.error or "")))

    # 3b. Time tag: Yamcs encodes the date as Unix seconds (uint32)
    when = datetime(2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    cmd = conn.issue("/flyby/BURN_SCHEDULE", args={"exec_time": when, "duration_s": 30, "direction": "NORMAL"})
    cmd.await_complete(timeout=8)
    last = received_tc[-1] if received_tc else None
    results.append(check("Time tag as Unix time", last is not None and last[1] == "BURN_SCHEDULE"
                         and last[2].get("exec_time") == int(when.timestamp()), f"{last[2] if last else 'nothing'}"))

    # 4. Rejection by the satellite
    state["reject"] = True
    cmd = conn.issue("/flyby/SET_MODE", args={"mode": "SAFE"})
    cmd.await_complete(timeout=8)
    state["reject"] = False
    results.append(check("Rejection → failed", not cmd.is_success(), str(cmd.error)))

    # 5. Time lapse: packets run 60× faster, Yamcs takes over the time
    t_sim0, t0 = state["t"], time.time()
    state["speed"] = 60.0
    time.sleep(5)
    mission = client.get_time("flyby").timestamp() * 1000
    expect = t_sim0 + (time.time() - t0) * 60 * 1000
    results.append(check("Time lapse taken over", abs(mission - expect) < 90_000,
                         f"Yamcs time {(mission - t_sim0) / 1000:.0f} s after start (expected ~{(expect - t_sim0) / 1000:.0f} s)"))
    stop.set()
    print("Result:", "all OK" if all(results) else "failures found")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
