"""Control room: bridge between browser, Yamcs and sat_sim, with "one operator in control".

The browser talks only to flyby.server. This module
  * keeps the latest telemetry values via yamcs-client (WebSocket) and passes commands on to Yamcs
    (with the operator's callsign as a comment in the command history),
  * subscribes to the Yamcs command history: every command, whether from the panel, the Yamcs web interface, a
    stack or a script, shows up in the panel log with its origin and acknowledgement. Yamcs is the one source,
    the panel only displays,
  * controls sat_sim through its local control API (load satellite, speed, reset),
  * hands out the controls: whoever wants to command signs in with a callsign. Only one is in control,
    all others watch or wait in a queue. There is no time slot: after alive_after_s
    without an action the control room asks for a sign of life ("Don't Panic!"); if no answer comes within
    alive_wait_s, the operator is signed out. The same happens when their browser disappears.
    A hand-over does not reset the simulator: the simulation keeps running for the next operator.
  * keeps a small control log (who took over when, how it ended), stored in data/control_log.json
    and also as an event in Yamcs (events, source "McSim Lab").
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from flyby import tmtc

PARAMS = [f"/flyby/{f.name}" for f in (*tmtc.GS, *tmtc.HK, *tmtc.ACK)]
TCS = {c.name: c for c in tmtc.TCS}


def utc_time(iso: str | None) -> str:
    """ISO UTC → "2026-12-15 05:50:42" in UTC (like the panel, the Cesium clock and Yamcs)."""
    if not iso:
        return "-"
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def check_args(name: str, args: dict) -> dict:
    """Check command and arguments against flyby/tmtc.py (Yamcs checks as well)."""
    cmd = TCS.get(name)
    if cmd is None:
        raise ValueError("unknown command")
    if not isinstance(args, dict) or set(args) != {a.name for a in cmd.args}:
        raise ValueError("wrong arguments")
    out = {}
    for a in cmd.args:
        v = args[a.name]
        if a.time:                         # point in time: Unix seconds from the browser → date for Yamcs
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 < v < 2**32:
                raise ValueError(f"{a.name} must be a Unix time in seconds")
            out[a.name] = datetime.fromtimestamp(int(v), timezone.utc)
            continue
        if a.enum:
            if v not in a.enum:
                raise ValueError(f"{a.name} must be one of {a.enum}")
        else:
            if not isinstance(v, int) or isinstance(v, bool) or not a.minimum <= v <= a.maximum:
                raise ValueError(f"{a.name} must be an integer from {a.minimum} to {a.maximum}")
        out[a.name] = v
    return out


class SimClient:
    """Control API of sat_sim (JSON over HTTP, local only)."""

    def __init__(self, url: str):
        self.url = url.rstrip("/")

    def call(self, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method="GET" if body is None else "POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise ValueError(json.load(e).get("error", str(e))) from None


class YamcsBridge:
    """Keeps the connection to Yamcs and rebuilds it when Yamcs restarts."""

    def __init__(self, address: str = "127.0.0.1:8090", instance: str = "flyby", log=print):
        self.address, self.instance, self.log = address, instance, log
        self.lock = threading.Lock()
        self.values: dict[str, tuple] = {}      # name → (value, alarm level, generation time in Unix s)
        self.connected = False
        self.client = self.proc = self.sub = self.cmdsub = None
        self.on_command = None                  # callback (kind, CommandHistory) for the panel log, set by ControlRoom
        self.cmd_seen: dict[str, bool] = {}     # command ID → already completed?
        self.t_tm = 0.0                         # time of the last telemetry (simulation time)
        self.local: dict[str, str] = {}         # ground parameters, set again after a Yamcs restart
        self.missing: list[str] = []            # parameters of the app that the Yamcs database does not know
        threading.Thread(target=self._supervise, daemon=True).start()

    def _supervise(self):
        while True:
            if self.connected and self.sub is not None and self.sub.done():
                self.connected = False
                self.log("[mcc] Connection to Yamcs lost")
            if not self.connected:
                try:
                    self._connect()
                    self.log(f"[mcc] connected to Yamcs ({self.address})")
                except Exception as e:  # Yamcs not there (yet): try again later
                    self.connected = False
                    if str(e) != getattr(self, "_last_err", None):
                        self.log(f"[mcc] Yamcs not reachable, retrying every 3 s ({e})")
                    self._last_err = str(e)
            time.sleep(3)

    def _connect(self):
        from yamcs.client import YamcsClient       # import only here: without Yamcs the rest keeps running
        self.client = YamcsClient(self.address)
        self.proc = self.client.get_processor(self.instance, "realtime")
        # A Yamcs bundle older than the app lacks new parameters. With one unknown name Yamcs sends nothing at all
        # (no error either), so subscribe only to the known ones and say what is missing.
        try:
            known = {p.qualified_name for p in self.client.get_mdb(self.instance).list_parameters()}
            self.missing = [p.rsplit("/", 1)[-1] for p in PARAMS if p not in known]
        except Exception as e:
            known, self.missing = None, []
            self.log(f"[mcc] Could not read the Yamcs database ({e}), subscribing to all parameters")
        if self.missing:
            self.log(f"[mcc] The Yamcs database is older than the app, {len(self.missing)} parameters missing "
                     f"({', '.join(self.missing[:6])}{' …' if len(self.missing) > 6 else ''}). Rebuild the Yamcs bundle.")
        names = PARAMS if known is None else [p for p in PARAMS if p in known]
        self.sub = self.proc.create_parameter_subscription(names, on_data=self._on_data, abort_on_invalid=False,
                                                           timeout=10)
        self.cmdsub = self.proc.create_command_history_subscription(on_data=self._on_cmdhist, timeout=10)
        self.connected = True
        self.set_local({})                      # (re)set the remembered ground parameters

    def _on_data(self, pdata):
        back = False
        with self.lock:
            for pv in pdata.parameters:
                t = pv.generation_time.timestamp()
                back |= self.connected and t < self.t_tm - 2   # first values after connecting: mixed times
                self.t_tm = t
                self.values[pv.name.rsplit("/", 1)[-1]] = (pv.eng_value, pv.monitoring_result, t)
        if back:
            threading.Thread(target=self._renew_commands, daemon=True).start()

    def _renew_commands(self):
        """The simulation time jumped back (new scenario with an earlier start time).
        Yamcs reports to a command subscription only commands created after its start (ignorePastCommands),
        measured in mission time. Newer commands would now have an earlier time and never arrive.
        So open a new subscription once Yamcs knows the new time (it came with this packet)."""
        try:
            old = self.cmdsub
            self.cmdsub = self.proc.create_command_history_subscription(on_data=self._on_cmdhist, timeout=10)
            old.cancel()
            self.log("[mcc] Simulation time jumped back: re-subscribed to the Yamcs command history")
        except Exception as e:
            self.log(f"[mcc] Command history not re-subscribed ({e})")

    def _on_cmdhist(self, rec):
        """An entry in the Yamcs command history (the subscription merges all partial updates of a command).
        Two messages per command to the panel: at the first entry ("sent") and at completion ("done")."""
        try:
            if rec.id not in self.cmd_seen:
                self.cmd_seen[rec.id] = False
                self._tell("sent", rec)
            if rec.is_complete() and not self.cmd_seen[rec.id]:
                self.cmd_seen[rec.id] = True
                self._tell("done", rec)
                getattr(self.cmdsub, "_cache", {}).pop(rec.id, None)   # completed: keep the cache small
                if len(self.cmd_seen) > 500:                 # forget old, completed IDs
                    for k in [k for k, v in self.cmd_seen.items() if v][:250]:
                        del self.cmd_seen[k]
        except Exception as e:                               # never break the WebSocket thread
            self.log(f"[mcc] Command history: {e}")

    def _tell(self, kind: str, rec):
        if self.on_command:
            self.on_command(kind, rec)

    def snapshot(self) -> dict:
        with self.lock:
            return dict(self.values)

    def clear(self):
        with self.lock:
            self.values.clear()

    def set_local(self, values: dict[str, str]):
        """Set ground parameters (local parameters from tmtc.GROUND) in Yamcs, in the background."""
        with self.lock:
            self.local.update(values)
            todo = {f"/flyby/{k}": v for k, v in self.local.items()}
        if not self.connected or not todo:
            return

        def put():
            try:
                self.proc.set_parameter_values(todo)
            except Exception as e:
                self.log(f"[mcc] Ground parameters not set ({e})")
        threading.Thread(target=put, daemon=True).start()

    def event(self, message: str, severity: str = "info"):
        """Event into the Yamcs event log (events), in the background. Time = mission time (simulation time)."""
        if not self.connected:
            return

        def post():
            try:
                self.client.send_event(self.instance, message, event_type="OPERATOR", severity=severity,
                                       source="McSim Lab")
            except Exception as e:
                self.log(f"[mcc] Event not sent ({e})")
        threading.Thread(target=post, daemon=True).start()

    def issue(self, name: str, args: dict, comment: str | None = None):
        """Pass a command to Yamcs. Sending, acknowledgement or error are reported afterwards by the command history (_on_cmdhist).
        comment shows up in the Yamcs command history (column "comment")."""
        if not self.connected:
            raise RuntimeError("Yamcs not connected")
        try:
            self.proc.issue_command(f"/flyby/{name}", args=args or None, comment=comment)
        except Exception as e:                    # e.g. Yamcs rejects arguments
            raise ValueError(f"Yamcs: {e}") from None


class ControlRoom:
    GONE_S = 150      # this long without a poll = browser closed (background tabs may poll only once a minute)
    CMD_GAP_S = 0.5   # at least this much time between two actions
    TIME_BACK_S, TIME_AHEAD_S = 86400, 7 * 86400   # range for ⏮/⏭ Pass, like the time input in server.py
    CALLSIGN = re.compile(r"[A-Z0-9][A-Z0-9_-]{1,11}")   # callsign: 2–12 characters, e.g. OPERATOR or OPS-1
    LOG_KEEP = 20     # keep this many entries in the control log
    VISITORS_MAX = 300                                 # visitor list: more open tabs are not listed (memory)
    VISITOR_ID = re.compile(r"[A-Za-z0-9]{8,32}")      # random id per browser tab, made by the browser

    def __init__(self, bridge: YamcsBridge, sim: SimClient, tle_lookup, log=print,
                 alive_after_s: float = 20 * 60, alive_wait_s: float = 5 * 60, log_file: Path | None = None):
        self.bridge, self.sim, self.tle_lookup, self.out = bridge, sim, tle_lookup, log
        self.alive_after_s = alive_after_s    # this long without an action → ask for a sign of life
        self.alive_wait_s = alive_wait_s      # wait this long for the answer → sign out
        self.log_file = log_file
        self.lock = threading.RLock()
        self.operator: dict | None = None
        self.queue: list[dict] = []
        self.seen: dict[str, float] = {}          # token → last poll
        self.visitors: dict[str, dict] = {}       # visitor id → since, seen, guest number, callsign, where, token
        self.events: deque = deque(maxlen=200)
        self.event_id = 0
        self.sim_status: dict = {}
        self.sim_ok = False
        self.pass_list: list[dict] = []           # next passes of the simulated satellite
        self._pass_key = None
        self._pass_busy = False
        self.control_log: list[dict] = self._load_log()   # take-overs, oldest first
        for rec in self.control_log:              # the server was off: close open entries
            if rec.get("until") is None:
                rec.update(until=rec["since"], reason="server restarted")
        self.bridge.set_local({"mcc_operator": "free"})
        self.bridge.on_command = self._yamcs_command
        threading.Thread(target=self._loop, daemon=True).start()

    # ---- Helpers -------------------------------------------------------------
    def note(self, text: str):
        with self.lock:
            self.event_id += 1
            self.events.append((self.event_id, time.strftime("%H:%M:%S", time.gmtime()), text))
        self.out(f"[mcc] {text}")

    @classmethod
    def callsign(cls, text) -> str:
        """Check and normalize a callsign (upper case). No sign-in with a password: just a name."""
        cs = str(text or "").strip().upper()
        if not cls.CALLSIGN.fullmatch(cs):
            raise ValueError("Callsign: 2 to 12 characters, A–Z, 0–9, - or _ (e.g. OPERATOR or OPS-1)")
        return cs

    def _load_log(self) -> list[dict]:
        try:
            data = json.loads(self.log_file.read_text()) if self.log_file else []
            return [d for d in data if isinstance(d, dict) and "callsign" in d][-self.LOG_KEEP:]
        except (OSError, ValueError):
            return []

    def _save_log(self):
        """Write the control log (first into a temporary file, then rename: never half written)."""
        if not self.log_file:
            return
        try:
            tmp = self.log_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.control_log[-self.LOG_KEEP:], ensure_ascii=False, indent=1))
            os.replace(tmp, self.log_file)
        except OSError as e:
            self.out(f"[mcc] Control log not saved ({e})")

    def _scenario(self, sc: dict, speed: float | None = None):
        """Load a satellite. Start at sc["time"] (the Cesium clock in the browser), otherwise now. No jump to the pass.
        The speed stays as it is (back to 1× only with the 1× button, "Now" or "Initial state")."""
        tle = self.tle_lookup(sc["norad"])
        t0 = max(sc.get("time") or time.time(), time.time() - self.TIME_BACK_S)   # queue: not too old
        if speed is None:
            speed = self.sim_status.get("speed", 1.0) if self.sim_ok else 1.0
        st = self.sim.call("/scenario", dict(tle=tle, lat=sc["lat"], lon=sc["lon"], min_el=sc["min_el"], speed=speed,
                                             time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0))))
        self.bridge.clear()
        self.note(f"Scenario: {tle[0].strip()} over {sc['lat']:.2f}, {sc['lon']:.2f}")
        with self.lock:
            rec = (self.operator or {}).get("rec")
            if rec is not None:
                rec["sat"] = tle[0].strip()      # control log: last satellite loaded in this session
                self._save_log()
        st.pop("state", None)
        self.sim_status = st                  # show at once, not only after the next poll

    def _grant(self, entry: dict):
        now = time.time()
        cs = entry["callsign"]
        rec = dict(callsign=cs, sat=None, since=now, until=None, reason=None)
        self.control_log = (self.control_log + [rec])[-self.LOG_KEEP:]
        self.operator = dict(entry, since=now, last_action=now, asked=False, rec=rec)
        self.note(f"{cs} takes control")
        self.bridge.set_local({"mcc_operator": cs})
        self.bridge.event(f"Operator {cs} takes control")
        try:
            if entry.get("scenario"):             # without a satellite the running simulation stays as it is
                self._scenario(entry["scenario"])
        except Exception as e:
            self.note(f"Simulator not reachable: {e}")
        if rec["sat"] is None:
            rec["sat"] = (self.sim_status.get("satellite") or {}).get("name")
        self._save_log()

    def _release(self, reason: str, severity: str = "info"):
        op = self.operator
        op["rec"].update(until=time.time(), reason=reason)
        self._save_log()
        self.note(f"{op['callsign']} signed out ({reason})")
        self.bridge.event(f"Operator {op['callsign']} signed out: {reason}", severity)
        self.operator = None
        self.bridge.set_local({"mcc_operator": "free"})
        if self.queue:
            self._grant(self.queue.pop(0))
        # Otherwise the simulation keeps running (time, speed, orbit, on-board state) until someone in control resets it

    def _loop(self):
        """1 Hz: fetch the simulator status, check the session."""
        while True:
            try:
                st = self.sim.call("/status")
                st.pop("state", None)
                self.sim_status, self.sim_ok = st, True
                self._publish_pass(st)
                self._refresh_passes(st)
            except Exception:
                self.sim_ok = False
            self._check_session()
            time.sleep(1)

    def _check_session(self):
        """Browser gone? Sign of life due or overdue? Let waiting operators move up."""
        with self.lock:
            now = time.time()
            self.seen = {k: v for k, v in self.seen.items() if now - v < 3600}
            self.visitors = {k: v for k, v in self.visitors.items() if now - v["seen"] < self.GONE_S}
            self.queue = [q for q in self.queue if now - self.seen.get(q["token"], 0) < self.GONE_S]
            op = self.operator
            if op:
                idle = now - op["last_action"]
                if now - self.seen.get(op["token"], 0) > self.GONE_S:
                    self._release("connection lost (tab or control room closed)")
                elif idle > self.alive_after_s + self.alive_wait_s:
                    self._release("no sign of life", "warning")
                elif idle > self.alive_after_s and not op["asked"]:
                    op["asked"] = True
                    self.note(f"Sign of life? {op['callsign']}, please confirm")
            elif self.queue:
                self._grant(self.queue.pop(0))

    def _publish_pass(self, st: dict):
        """Next pass of the simulated satellite as ground parameters, only when it changes."""
        if not st.get("satellite"):
            vals = {"next_aos": "-", "next_los": "-"}
        else:
            vals = {"next_aos": "IN PASS" if st.get("contact") else utc_time(st.get("next_aos")),
                    "next_los": utc_time(st.get("next_los"))}
        if vals != getattr(self, "_last_pass", None):
            self._last_pass = vals
            self.bridge.set_local(vals)

    def _refresh_passes(self, st: dict):
        """Fetch the pass list again when satellite, station, orbit (burn, reset) or the current pass change.
        next_los stays the same during a pass and changes with its end or a time jump.
        Computed in the background, so the 1 Hz loop does not wait."""
        sat = st.get("satellite")
        if not sat:
            self.pass_list, self._pass_key = [], None
            return
        key = (sat["norad"], json.dumps(st.get("station"), sort_keys=True), (st.get("orbit") or {}).get("version"),
               st.get("next_los"))
        if key == self._pass_key or self._pass_busy:
            return
        self._pass_key, self._pass_busy = key, True

        def work():
            try:
                self.pass_list = self.sim.call("/passes?n=5")["passes"]
            except Exception:
                self._pass_key = None             # try again on the next run
            finally:
                self._pass_busy = False
        threading.Thread(target=work, daemon=True).start()

    def publish_plan(self, plan: dict):
        """The first PASS_ROWS rows of the pass list to Yamcs (for the "PassList" display)."""
        passes = plan.get("passes") or []
        vals = {}
        for i in range(1, tmtc.PASS_ROWS + 1):
            p = passes[i - 1] if i <= len(passes) else None
            extra = f" (+{len(p['co_orbiting'])})" if p and p.get("co_orbiting") else ""
            vals.update({
                f"pass{i:02d}_sat": f"{p['sat_name']}{extra}" if p else "",
                f"pass{i:02d}_aos": utc_time(p["aos"]) if p else "",
                f"pass{i:02d}_dur": f"{p['duration_s'] // 60}:{p['duration_s'] % 60:02d}" if p else "",
                f"pass{i:02d}_maxel": f"{p['max_el_deg']:.1f}°" if p else "",
            })
        site = plan.get("site")
        where = f"Station {site['lat']:.2f}, {site['lon']:.2f}" if site else "without ground station"
        vals["plan_info"] = (f"{where} · min. el {plan.get('min_el_deg', 0):g}° · {len(passes)} passes · computed "
                             f"{time.strftime('%Y-%m-%d %H:%M', time.gmtime())} UTC")
        self.bridge.set_local(vals)

    def _require_operator(self, token: str):
        op = self.operator
        if not op or not token or not secrets.compare_digest(op["token"], token):
            raise PermissionError("Only the person in control may do this")
        now = time.time()
        if now - op.get("last_cmd", 0) < self.CMD_GAP_S:
            raise PermissionError("Slowly, please (one action per half second)")
        op["last_cmd"] = op["last_action"] = now     # every action counts as a sign of life
        if op["asked"]:
            op["asked"] = False
            self.note(f"{op['callsign']}: Don't Panic! Still here")

    # ---- API for the browser ---------------------------------------------------
    def enter(self, token: str | None, scenario: dict | None, callsign: str) -> str:
        cs = self.callsign(callsign)
        with self.lock:
            if not token or len(token) > 64:
                token = secrets.token_urlsafe(16)
            if self.operator and self.operator["token"] == token:
                return token
            if any(e["callsign"] == cs and e["token"] != token for e in [*self.queue, *filter(None, [self.operator])]):
                raise ValueError(f"Callsign {cs} is already signed in, please choose another one")
            self.seen[token] = time.time()
            entry = next((q for q in self.queue if q["token"] == token), None)
            if entry:
                entry.update(scenario=scenario, callsign=cs)
            elif self.operator is None:
                self._grant(dict(token=token, scenario=scenario, callsign=cs))
            else:
                self.queue.append(dict(token=token, scenario=scenario, callsign=cs))
                self.note(f"{cs} waiting (place {len(self.queue)})")
            return token

    def alive(self, token: str):
        """Answer to the sign-of-life check (button "Don't Panic!")."""
        with self.lock:
            self._require_operator(token)

    def leave(self, token: str):
        with self.lock:
            if self.operator and self.operator["token"] == token:
                self._release("handed over")
            self.queue = [q for q in self.queue if q["token"] != token]

    # ---- Visitor list ----------------------------------------------------------
    # Who has McSim Lab open: the map page says hello every 30 s, the control room polls every second.
    # Only a random id per browser tab and the callsign remembered in that browser, no IP addresses.
    def visit(self, visitor: str | None, callsign: str | None, where: str, token: str | None = None):
        if not visitor or not self.VISITOR_ID.fullmatch(visitor):
            return
        try:
            cs = self.callsign(callsign) if callsign else None
        except ValueError:
            cs = None
        now = time.time()
        with self.lock:
            v = self.visitors.get(visitor)
            if v is None:
                if len(self.visitors) >= self.VISITORS_MAX:
                    return
                used = {x["guest"] for x in self.visitors.values()}
                guest = next(n for n in range(1, len(used) + 2) if n not in used)   # smallest free number
                v = self.visitors[visitor] = dict(since=now, guest=guest, token=None)
            v.update(seen=now, callsign=cs, where=where)
            if token:
                v["token"] = token

    def bye(self, visitor: str | None):
        with self.lock:
            self.visitors.pop(visitor or "", None)

    def _visitor_list(self, me: str | None) -> list[dict]:
        """Operator first, then the queue, then everyone else by arrival. Name: callsign or "Guest N"."""
        op = self.operator
        queued = {q["token"]: (i + 1, q["callsign"]) for i, q in enumerate(self.queue)}
        out = []
        for vid, v in self.visitors.items():
            tok, name, pos = v["token"], v["callsign"], 0
            if op and tok and tok == op["token"]:
                role, name = "operator", op["callsign"]
            elif tok in queued:
                (pos, name), role = queued[tok], "queued"
            else:
                role = v["where"]                 # "mcc" (control room open) or "map"
            out.append(dict(name=name or f"Guest {v['guest']}", role=role, queue_pos=pos,
                            since=int(v["since"]), me=vid == me))
        rank = {"operator": 0, "queued": 1, "mcc": 2, "map": 3}
        return sorted(out, key=lambda d: (rank.get(d["role"], 4), d["queue_pos"], d["since"]))

    def state(self, token: str | None, since: int, visitor: str | None = None, callsign: str | None = None) -> dict:
        self.visit(visitor, callsign, "mcc", token)
        with self.lock:
            now = time.time()
            if token:
                self.seen[token] = now
            op = self.operator
            role, pos = "spectator", 0
            if op and token == op["token"]:
                role = "operator"
            else:
                for i, q in enumerate(self.queue):
                    if q["token"] == token:
                        role, pos = "queued", i + 1
            session = dict(role=role, queue_pos=pos, queue_len=len(self.queue), occupied=op is not None,
                           operator=op["callsign"] if op else None, callsign=None, alive_left_s=None,
                           alive_after_s=self.alive_after_s, alive_wait_s=self.alive_wait_s)
            if role == "operator":
                session["callsign"] = op["callsign"]
                if op["asked"]:
                    session["alive_left_s"] = max(0, int(self.alive_after_s + self.alive_wait_s
                                                         - (now - op["last_action"])))
            elif role == "queued":
                session["callsign"] = self.queue[pos - 1]["callsign"]
            log = [e for e in self.events if e[0] > since]
            ctlog = [dict(r) for r in self.control_log[-5:][::-1]]   # the last 5, newest first
            visitors = self._visitor_list(visitor)
        tm, alarms, gen = {}, {}, {}
        for k, (v, alarm, t) in self.bridge.snapshot().items():
            tm[k] = v
            gen[k] = t
            if alarm and alarm not in ("IN_LIMITS", "DISABLED"):
                alarms[k] = alarm
        return dict(yamcs=self.bridge.connected, yamcs_missing=len(getattr(self.bridge, "missing", [])),
                    sim_ok=self.sim_ok, sim=self.sim_status, tm=tm, alarms=alarms,
                    hk_time=gen.get("battery_soc"), session=session, log=log, last_id=self.event_id,
                    control_log=ctlog, passes=self.pass_list, visitors=visitors)

    PANEL_COMMENT = "McSim Lab · Operator "

    def command(self, token: str, name: str, args: dict):
        """Command from the panel. It shows up in the log via the Yamcs command history (_yamcs_command)."""
        args = check_args(name, args)
        with self.lock:
            self._require_operator(token)
            cs = self.operator["callsign"]
        self.bridge.issue(name, args, comment=self.PANEL_COMMENT + cs)

    def _yamcs_command(self, kind: str, rec):
        """Message from the Yamcs command history into the panel log: origin when sent, result on completion."""
        name = rec.name.rsplit("/", 1)[-1]
        if kind == "sent":
            c = rec.comment or ""
            src = f"Panel · {c[len(self.PANEL_COMMENT):]}" if c.startswith(self.PANEL_COMMENT) \
                else f"from Yamcs ({rec.username or 'unknown'})"
            args = {k: (v.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") if isinstance(v, datetime) else v)
                    for k, v in rec.assignments.items()}
            text = f"{name} {json.dumps(args, ensure_ascii=False)}" if args else name
            self.note(f"> TC {text} · {src}")
        elif rec.is_success():
            self.note(f"< {name}: executed")
        else:
            self.note(f"< {name}: {self.why(rec)}")

    @staticmethod
    def why(rec) -> str:
        """A command's failure in words: lock on the ground (Yamcs), rejection on board (reason from the acknowledgement)
        or no answer."""
        err = rec.error or ""
        if "Transmission constraint" in err:
            return "locked by Yamcs (precondition not met, command not sent)"
        reason = rec.return_value
        if reason not in (None, ""):
            return f"rejected on board ({reason})"
        if "timeout" in err.lower() or "time out" in err.lower():
            return "no acknowledgement from the satellite (timeout)"
        return f"failed: {err or 'unknown'}"

    def scenario(self, token: str, sc: dict):
        with self.lock:
            self._require_operator(token)
            self.operator["scenario"] = sc
        self._scenario(sc)

    def clock(self, token: str, body: dict):
        with self.lock:
            self._require_operator(token)
        iso = lambda u: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(u))   # noqa: E731, sat_sim expects ISO time
        if "time" in body:
            body = dict(body, time=iso(body["time"]))
        if body.get("jump"):                   # jumps in the same range as the free time input
            body = dict(body, not_before=iso(time.time() - self.TIME_BACK_S),
                        not_after=iso(time.time() + self.TIME_AHEAD_S))
        st = self.sim.call("/clock", body)
        st.pop("state", None)
        self.sim_status = st                  # show at once, not only after the next poll
        if body.get("jump"):
            self.note(f"Jump to the {'next' if body['jump'] == 'next_aos' else 'previous'} pass")
        elif "time" in body and body.get("speed") == 1:
            self.note("Real time: " + time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(st["sim_unix"])) + ", speed 1×")
        elif "time" in body:
            self.note("Time set: " + time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(st["sim_unix"])))
        else:
            self.note(f"Speed {body.get('speed'):g}×" if body.get("speed") else "Pause")

    def reset(self, token: str):
        with self.lock:
            self._require_operator(token)
        self.sim.call("/reset", {})
        self.note("Satellite and orbit reset")

    def initial(self, token: str):
        """Initial state = ground truth: the same satellite fresh from the catalog's current TLE, time now,
        speed 1×, fresh on-board state, no burns. Only for the person in control."""
        with self.lock:
            self._require_operator(token)
        sat, sta = self.sim_status.get("satellite"), self.sim_status.get("station")
        if not sat or not sta:
            raise ValueError("No satellite loaded")
        self._scenario(dict(norad=sat["norad"], lat=sta["lat"], lon=sta["lon"], min_el=sta["min_el"],
                            time=time.time()), speed=1.0)
        self.note("Initial state: now, speed 1×, orbit from the current TLE, fresh on-board state")

    def orbit(self, t0: int) -> dict:
        """Orbit points (simulated + TLE) for Cesium, 12 h from t0 (full hour). Readable for all visitors,
        therefore cached: computed only once per orbit version and start hour."""
        version = (self.sim_status.get("orbit") or {}).get("version")
        key = (version, t0)
        with self.lock:
            cache = self.__dict__.setdefault("_orbit_cache", {})
            if key in cache:
                return cache[key]
        d = self.sim.call(f"/orbit?t0={t0}&hours=12&step=30")
        with self.lock:
            if len(cache) > 8:
                cache.clear()
            cache[(d["version"], t0)] = d
        return d

    def elements(self) -> dict:
        """Orbital elements + one inertial revolution (simulated and TLE) for the orbit view and the ORBIT tab."""
        return self.sim.call("/elements")

    def anomalies(self, token: str, on: bool):
        with self.lock:
            self._require_operator(token)
        self.sim.call("/anomalies", {"on": bool(on)})
        self.note(f"Anomalies {'on' if on else 'off'} (no effect yet)")
