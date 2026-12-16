"""Web server of mc-sim (Python standard library only): serves McSim Lab (web/) and computes passes on request.

  GET /                      -> web/index.html (CesiumJS interface)
  GET /api/plan?lat=48.14&lon=11.58&group=stations&hours=24&min_el=10
  GET /api/plan?lat=48.14&lon=11.58&sat=25544
  GET /api/plan?sat=25544    -> satellite only, without a site
  GET /api/plan?lat=48.14&lon=11.58&sats=25544,48274   -> several satellites (the favorites)
      &max_sats=25  -> only the 25 satellites with the earliest passes (1-100)
      Response: NDJSON stream, one JSON line per event:
        {"type":"progress","phase":"tle|passes|czml|queue","done":i,"total":n,"text":"..."}
        {"type":"result","plan":{...},"czml":[...]}   or   {"type":"error","error":"..."}

  Control room (phase 2), token in the X-MCC-Token header:
  GET  /api/mcc/state?since=N          telemetry, simulator, role (in control/queue/spectator), new log lines,
                                       control log (last take-overs), sign-of-life check,
                                       for visitors on this computer also yamcs_web (address of the Yamcs interface),
                                       visitor list (X-MCC-Visitor: random id per tab, X-MCC-Callsign: remembered callsign)
  GET  /api/mcc/hello                  visitor list: the map page is open (every 30 s, same headers)
  GET  /api/mcc/orbit?t0=T             orbit points for Cesium: simulated and TLE orbit, 12 h from T (Unix s, full hour)
  GET  /api/mcc/elements               orbital elements (osculating) + one inertial revolution, for the orbit view and the ORBIT tab
  POST /api/mcc/enter     {callsign, scenario?}  sign in with a callsign, request control (otherwise queue),
                                       the response contains the token
  POST /api/mcc/alive                  sign of life ("Don't Panic!"), asked after 20 min without an action
  POST /api/mcc/leave | reset | initial   hand over | satellite + orbit back (time stays) | initial state (now, 1×, TLE)
  POST /api/mcc/command   {name, args}
  POST /api/mcc/scenario  {norad, lat, lon, min_el, time?}   load a satellite, start at time (Unix s) or now
  POST /api/mcc/clock     {speed} | {time} (Unix s, 1 day back to 7 days ahead) | {jump: "next_aos"|"prev_aos"|"now"}
                                       "now" = real time: time now and speed 1×. Nothing else resets by itself.
  POST /api/mcc/anomalies {on}
  POST /api/mcc/bye       {visitor}    tab closed: off the visitor list

Usage: python -m flyby.server [--host 0.0.0.0] [--port 8000] [--tc-bind 0.0.0.0] [--no-mcc]
                              [--alive-after 20] [--alive-wait 5]   (minutes)
"""
from __future__ import annotations

import argparse
import json
import re
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .czml import plan_to_czml
from .predict import build_plan
from .tle import DATA_DIR, load_satellite

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
CACHE_S = 600                      # answer the same request from memory for 10 min
MAX_SATS = 100                     # upper limit for max_sats: more orbits make the browser (and the Pi) slow
RE_GROUP = re.compile(r"^[a-z0-9-]{1,32}$")
RE_SAT = re.compile(r"^[A-Za-z0-9 ()\-.]{1,40}$")
MAX_FAVS = 25                      # favorites: at most this many NORAD numbers per request (one CelesTrak query each)
RE_SATS = re.compile(rf"^\d{{1,9}}(,\d{{1,9}}){{0,{MAX_FAVS - 1}}}$")

_cache: dict[tuple, tuple[float, bytes, dict]] = {}
_tles: dict[int, list[str]] = {}    # NORAD → [name, line 1, line 2] from the computed plans
mcc = None                          # ControlRoom when the control room is active
yamcs_web = None                    # address of the Yamcs web interface, only for visitors on this computer
_lock = threading.Lock()           # Skyfield computations one after the other, spares the CPU and CelesTrak


class BadRequest(ValueError):
    pass


def _num(q: dict, key: str, lo: float, hi: float, default: float | None) -> float | None:
    if key not in q:
        return default
    try:
        v = float(q[key][0])
    except ValueError:
        raise BadRequest(f"{key} is not a number")
    if not lo <= v <= hi:
        raise BadRequest(f"{key} must be between {lo} and {hi}")
    return v


def parse_query(query: str) -> dict:
    """Checks the URL parameters and returns the arguments for build_plan."""
    q = parse_qs(query)
    lat = _num(q, "lat", -90, 90, None)
    lon = _num(q, "lon", -180, 180, None)
    hours = _num(q, "hours", 1, 72, 24)
    min_el = _num(q, "min_el", 0, 80, 10)
    max_sats = int(_num(q, "max_sats", 1, MAX_SATS, 25))
    sat = q.get("sat", [None])[0] or None
    sats = q.get("sats", [None])[0] or None
    group = q.get("group", ["stations"])[0]
    if (lat is None) != (lon is None):
        raise BadRequest("give lat and lon only together")
    if lat is None and not sat and not sats:
        raise BadRequest("give a site (lat/lon) or a satellite (sat)")
    if sat and not RE_SAT.match(sat):
        raise BadRequest("invalid satellite name")
    if sats and not RE_SATS.match(sats):
        raise BadRequest(f"sats: up to {MAX_FAVS} NORAD numbers, separated by commas")
    if not sat and not sats and not RE_GROUP.match(group):
        raise BadRequest("invalid group")
    if sats:
        sats = ",".join(dict.fromkeys(sats.split(",")))   # without duplicates, order kept
    return dict(lat=lat, lon=lon, hours=hours, min_el=min_el, max_sats=max_sats,
                sat=sat, sats=None if sat else sats, group=None if sat or sats else group)


def compute(args: dict, progress) -> bytes:
    """Computes (or takes from the cache) and returns the finished result line."""
    key = tuple(sorted(args.items()))
    progress("queue", 0, 0, "waiting for a free compute slot")
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_S:
            if mcc:
                mcc.publish_plan(hit[2])      # Yamcs always shows the last requested list
            return hit[1]
        plan = build_plan(args["lat"], args["lon"], 0.0, args["sat"], args["group"] or "stations",
                          args["hours"], args["min_el"], max_sats=args["max_sats"], progress=progress,
                          sat_list=args["sats"].split(",") if args["sats"] else None)
        for sat in plan["satellites"]:
            _tles[int(sat["norad_id"])] = [sat["name"], *sat["tle"]]
        progress("czml", 0, 0, f"{len(plan['satellites'])} orbits for Cesium")
        line = json.dumps({"type": "result", "plan": plan, "czml": plan_to_czml(plan)},
                          separators=(",", ":")).encode() + b"\n"
        _cache[key] = (time.time(), line, plan)
        if mcc:
            mcc.publish_plan(plan)
        return line


def tle_lookup(norad: int) -> list[str]:
    """TLE from an already computed plan, otherwise from CelesTrak (with cache)."""
    if norad in _tles:
        return _tles[norad]
    s = load_satellite(str(norad))
    return [s.name, *s.tle_lines]


TIME_BACK_S, TIME_AHEAD_S = 86400, 7 * 86400     # allowed range around the real time (as in ControlRoom)


def _scenario_args(d: dict) -> dict:
    try:
        sc = dict(norad=int(d["norad"]), lat=float(d["lat"]), lon=float(d["lon"]), min_el=float(d.get("min_el", 10)))
    except (KeyError, TypeError, ValueError):
        raise BadRequest("give norad, lat and lon")
    if not (0 < sc["norad"] < 10**6 and -90 <= sc["lat"] <= 90 and -180 <= sc["lon"] <= 180
            and 0 <= sc["min_el"] <= 80):
        raise BadRequest("values outside the allowed range")
    if d.get("time") is not None:                    # start time, in the browser the time of the Cesium clock
        sc["time"] = _unix_time(d["time"])
    return sc


def _unix_time(v) -> float:
    """Check Unix seconds: 1 day back to 7 days ahead (like the time field in the panel)."""
    try:
        t = float(v)
    except (TypeError, ValueError):
        raise BadRequest("time must be a Unix time in seconds")
    if not time.time() - TIME_BACK_S <= t <= time.time() + TIME_AHEAD_S:
        raise BadRequest("time may be at most 1 day back and 7 days ahead")
    return t


def _clock_args(d: dict) -> dict:
    if d.get("jump") in ("next_aos", "prev_aos"):
        return {"jump": d["jump"]}
    if d.get("jump") == "now":                       # real time: now (server clock, not the browser's) and 1×
        return {"time": time.time(), "speed": 1.0}
    if d.get("time") is not None:                    # freely chosen time in Unix seconds
        return {"time": _unix_time(d["time"])}
    try:
        speed = float(d["speed"])
    except (KeyError, TypeError, ValueError):
        raise BadRequest("give speed, time or jump")
    if not 0 <= speed <= 1000:
        raise BadRequest("speed must be between 0 and 1000")
    return {"speed": speed}


class Handler(SimpleHTTPRequestHandler):
    def end_headers(self):
        # Static files: the browser should ask again on every load (response 304 if unchanged).
        # Without this line it often still takes old JS files from the cache after an update.
        if not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, fmt, *args):
        if "/api/mcc/state" not in self.path:   # do not write the poll every second to the terminal
            super().log_message(fmt, *args)

    def do_POST(self):
        url = urlparse(self.path)
        if mcc is None or not url.path.startswith("/api/mcc/"):
            return self._json(404, {"error": "unknown"})
        token = self.headers.get("X-MCC-Token") or ""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 4096:
                raise BadRequest("request too large")
            d = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(d, dict):
                raise BadRequest("JSON object expected")
            action = url.path[len("/api/mcc/"):]
            if action == "enter":
                sc = _scenario_args(d["scenario"]) if d.get("scenario") else None
                return self._json(200, {"token": mcc.enter(token, sc, d.get("callsign"))})
            elif action == "leave":
                mcc.leave(token)
            elif action == "alive":
                mcc.alive(token)
            elif action == "command":
                mcc.command(token, str(d.get("name", "")), d.get("args") or {})
            elif action == "scenario":
                mcc.scenario(token, _scenario_args(d))
            elif action == "clock":
                mcc.clock(token, _clock_args(d))
            elif action == "reset":
                mcc.reset(token)
            elif action == "initial":
                mcc.initial(token)
            elif action == "anomalies":
                mcc.anomalies(token, bool(d.get("on")))
            elif action == "bye":                          # tab closed (sendBeacon): off the visitor list
                mcc.bye(str(d.get("visitor", "")))
            else:
                return self._json(404, {"error": "unknown"})
            self._json(200, {"ok": True})
        except PermissionError as e:
            self._json(403, {"error": str(e)})
        except (ValueError, json.JSONDecodeError) as e:   # BadRequest is a ValueError
            self._json(400, {"error": str(e)})
        except RuntimeError as e:
            self._json(503, {"error": str(e)})
        except Exception as e:
            self._json(500, {"error": f"{type(e).__name__}"})

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/mcc/state":
            if mcc is None:
                return self._json(404, {"error": "control room is off"})
            q = parse_qs(url.query)
            since = int(q["since"][0]) if q.get("since", [""])[0].isdigit() else 0
            st = mcc.state(self.headers.get("X-MCC-Token"), since,
                           self.headers.get("X-MCC-Visitor"), self.headers.get("X-MCC-Callsign"))
            if yamcs_web and self._local():
                st["yamcs_web"] = yamcs_web
            return self._json(200, st)
        if url.path == "/api/mcc/hello":                # visitor list: the map page is open
            if mcc is None:
                return self._json(404, {"error": "control room is off"})
            mcc.visit(self.headers.get("X-MCC-Visitor"), self.headers.get("X-MCC-Callsign"), "map")
            return self._json(200, {"ok": True})
        if url.path == "/api/mcc/orbit":
            if mcc is None:
                return self._json(404, {"error": "control room is off"})
            try:
                t0 = int(parse_qs(url.query).get("t0", [""])[0])
                if t0 % 3600 or not time.time() - 2 * 86400 <= t0 <= time.time() + 8 * 86400:
                    raise ValueError
            except ValueError:
                return self._json(400, {"error": "t0: full hour, at most 2 days back to 8 days ahead"})
            try:
                return self._json(200, mcc.orbit(t0))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except Exception:
                return self._json(503, {"error": "simulator not reachable"})
        if url.path == "/api/mcc/elements":
            if mcc is None:
                return self._json(404, {"error": "control room is off"})
            try:
                return self._json(200, mcc.elements())
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except Exception:
                return self._json(503, {"error": "simulator not reachable"})
        if url.path != "/api/plan":
            return super().do_GET()     # static files from web/
        try:
            args = parse_query(url.query)
        except BadRequest as e:
            return self._json(400, {"error": str(e)})

        # Response as an NDJSON stream (one JSON line per event): progress first, the result at the end.
        # HTTP/1.0 without Content-Length: the connection ends with the last line.
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        last = [0.0]

        def progress(phase, done, total, text):
            now = time.monotonic()
            if phase == "passes" and 0 < done < total and now - last[0] < 0.1:
                return                  # at most ~10 progress lines per second
            last[0] = now
            self._line({"type": "progress", "phase": phase, "done": done, "total": total, "text": text})

        try:
            self.wfile.write(compute(args, progress))
        except (BrokenPipeError, ConnectionResetError):
            pass                        # the browser left the page
        except Exception as e:          # e.g. CelesTrak not reachable
            self._line({"type": "error", "error": f"{type(e).__name__}: {e}"})

    def _line(self, obj):
        self.wfile.write(json.dumps(obj).encode() + b"\n")

    def _local(self) -> bool:
        """The visitor sits at this computer: loopback address and no proxy in between (Funnel sets X-Forwarded-For).
        Only then is Yamcs (bound only to 127.0.0.1) reachable at all for their browser."""
        proxied = any(h in self.headers for h in ("X-Forwarded-For", "Forwarded", "X-Real-IP"))
        return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1") and not proxied

    def _json(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def start_mcc(a):
    """Start the control room: simulator (in the same process or external), Yamcs bridge, controls management."""
    global mcc, yamcs_web
    from .mcc import ControlRoom, SimClient, YamcsBridge
    sim_url = a.sim
    if a.sim == "inproc":
        from .sat_sim import SatSim, make_handler
        sim = SatSim(yamcs_host=a.yamcs.split(":")[0], tc_bind=a.tc_bind, yamcs_url=f"http://{a.yamcs}")
        ctl = ThreadingHTTPServer(("127.0.0.1", 8095), make_handler(sim))
        threading.Thread(target=ctl.serve_forever, daemon=True).start()
        threading.Thread(target=sim.run, daemon=True).start()
        sim_url = "http://127.0.0.1:8095"
    # getattr: deploy/public_server.py calls start_mcc without the sign-of-life options → defaults
    mcc = ControlRoom(YamcsBridge(a.yamcs), SimClient(sim_url), tle_lookup,
                      alive_after_s=60 * getattr(a, "alive_after", 20), alive_wait_s=60 * getattr(a, "alive_wait", 5),
                      log_file=DATA_DIR / "control_log.json")
    yamcs_web = f"http://{a.yamcs}/instance?c=flyby__realtime"     # start page of the flyby instance
    print(f"Control room: Yamcs {a.yamcs}, simulator {sim_url}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="mc-sim web server (McSim Lab)")
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 = reachable in the whole network")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-mcc", action="store_true", help="without control room (no Yamcs, no simulator)")
    ap.add_argument("--yamcs", default="127.0.0.1:8090", help="address of Yamcs")
    ap.add_argument("--sim", default="inproc", help="'inproc' = start the simulator here as well, otherwise URL of its control API")
    ap.add_argument("--tc-bind", default="127.0.0.1", help="0.0.0.0 if Yamcs runs in a container")
    ap.add_argument("--alive-after", type=float, default=20, metavar="MIN",
                    help="ask for a sign of life after this many minutes without an action (default 20)")
    ap.add_argument("--alive-wait", type=float, default=5, metavar="MIN",
                    help="wait this long for the answer, then sign out (default 5)")
    a = ap.parse_args(argv)
    if not a.no_mcc:
        start_mcc(a)
    srv = ThreadingHTTPServer((a.host, a.port), partial(Handler, directory=str(WEB_DIR)))
    print(f"McSim Lab running at http://{'localhost' if a.host == '127.0.0.1' else a.host}:{a.port}  (Ctrl+C stops)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
