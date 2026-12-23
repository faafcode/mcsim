"""Web server of mc-sim (Python standard library only): serves McSim Lab (web/) and computes passes on request.

  GET /                      -> web/index.html (CesiumJS interface)
  GET /api/plan?lat=48.14&lon=11.58&group=stations&hours=24&min_el=10
  GET /api/plan?lat=48.14&lon=11.58&sat=25544
  GET /api/plan?sat=25544    -> satellite only, without a site
      &alt=520      -> height of the site above sea level in m (-500 to 9000, default 0)
      &buildings=1  -> nearby buildings from OpenStreetMap block the view (horizon mask, flyby/buildings.py)
      &spot=window  -> where the observer stands: ground (default) | window | balcony | roof (own building)
      &floor=3      -> storey of the window or balcony, 0 = ground floor (0 to 200)
  GET /api/plan?lat=48.14&lon=11.58&sats=25544,48274   -> several satellites (the favorites)
      &max_sats=25  -> only the 25 satellites with the earliest passes (1-100)
      Response: NDJSON stream, one JSON line per event:
        {"type":"progress","phase":"tle|passes|czml|queue","done":i,"total":n,"text":"..."}
        {"type":"result","plan":{...},"czml":[...]}   or   {"type":"error","error":"..."}
  GET /api/sky?t=T  -> directions of the 7 other planets from the Earth's center (ICRF), T = Unix s

  Control room (phase 2), token in the X-MCC-Token header:
  GET  /api/mcc/state?since=N          telemetry, simulator, role (in control/queue/spectator), new log lines,
                                       control log (last take-overs), sign-of-life check. Only the operator gets the place
                                       of the ground station, all others a circle and values for that circle,
                                       for visitors on this computer also yamcs_web (address of the Yamcs interface),
                                       visitor list (X-MCC-Visitor: random id per tab, X-MCC-Callsign: remembered callsign)
  GET  /api/mcc/hello                  visitor list: the map page is open (every 30 s, same headers)
  GET  /api/mcc/orbit?t0=T             orbit points for Cesium: simulated and TLE orbit, 12 h from T (Unix s, full hour)
  GET  /api/mcc/elements               orbital elements (osculating) + one inertial revolution, for the orbit view and the ORBIT tab
  POST /api/mcc/enter     {callsign, scenario?, share?}  sign in with a callsign, request control (otherwise queue),
                                       the response contains the token
  POST /api/mcc/alive                  sign of life ("Don't Panic!"), asked after 20 min without an action
  POST /api/mcc/leave | reset | initial   hand over (resets and deletes the session) | satellite + orbit back (time stays) | initial state (now, 1×, TLE)
  POST /api/mcc/command   {name, args}
  POST /api/mcc/scenario  {norad, lat, lon, min_el, time?}   load a satellite, start at time (Unix s) or now
  POST /api/mcc/clock     {speed} | {time} (Unix s, 1 day back to 7 days ahead) | {jump: "next_aos"|"prev_aos"|"now"}
                                       "now" = real time: time now and speed 1×. Nothing else resets by itself.
  POST /api/mcc/share     {location, telemetry}   what spectators see: the circle around the station, the telemetry
  POST /api/mcc/anomalies {on}
  POST /api/mcc/bye       {visitor}    tab closed: off the visitor list

Usage: python -m flyby.server [--host 0.0.0.0] [--port 8000] [--tc-bind 0.0.0.0] [--no-mcc]
                              [--alive-after 20] [--alive-wait 5]   (minutes)
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import sys
import threading
import time
from collections import OrderedDict
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .czml import czml_packets
from .predict import build_plan
from .tle import DATA_DIR, load_satellite

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
CACHE_S = 600                      # answer the same request from memory for 10 min
CACHE_MAX_BYTES = 100_000_000      # memory for these answers, measured: about 4.3 MB per place (72 h, stations)
CACHE_OVERHEAD = 1.3               # an entry needs more memory than its answer: the plan object is kept as well
MAX_CHECKED = 500                  # satellites per computation (the largest menu group, visual, has about 150)
MAX_COMPUTE_S = 900                # longest computation; the largest one (visual, 72 h, 100 satellites) takes 15 s on a PC
MAX_SATS = 100                     # upper limit for max_sats: more orbits make the browser (and the Pi) slow
# CelesTrak groups of the menu in web/index.html (tests/test_limits.py compares both). No others: "active" has over 15,000
GROUPS = ("stations", "visual", "amateur", "weather", "cubesat")
RE_SAT = re.compile(r"^[A-Za-z0-9 ()\-.]{1,40}$")
SKY_T_MIN, SKY_T_MAX = -631152000, 2524608000   # /api/sky: 1950 to 2050, inside DE421
MAX_FAVS = 25                      # favorites: at most this many NORAD numbers per request (one CelesTrak query each)
RE_SATS = re.compile(rf"^\d{{1,9}}(,\d{{1,9}}){{0,{MAX_FAVS - 1}}}$")

_cache: OrderedDict[tuple, tuple[float, bytes, dict]] = OrderedDict()   # least recently used first
_cache_lock = threading.Lock()      # the control room clears the cache at a hand-over, from another thread
_tles: dict[int, list[str]] = {}    # NORAD → [name, line 1, line 2] from the computed plans
mcc = None                          # ControlRoom when the control room is active
BUILDINGS = True                    # allow &buildings=1 (OpenStreetMap via Overpass); the public demo switches it off
yamcs_web = None                    # address of the Yamcs web interface, only for visitors on this computer
_lock = threading.Lock()           # Skyfield computations one after the other, spares the CPU and CelesTrak
# Latest request per device wins: a new "Compute passes" from the same browser (header X-McSim-Device) cancels its
# older request, waiting or running. Only requests from different devices queue behind each other.
_device_gen: dict[str, int] = {}
_device_lock = threading.Lock()
RE_DEVICE = re.compile(r"^[A-Za-z0-9-]{8,64}$")


class Superseded(Exception):
    """A newer request from the same device replaced this one."""


class BadRequest(ValueError):
    pass


TOO_LONG = "the computation takes too long, please choose fewer hours or satellites"


class TooLong(RuntimeError):
    """The computation took longer than MAX_COMPUTE_S."""


def cache_get(key: tuple) -> tuple[bytes, dict] | None:
    with _cache_lock:
        hit = _cache.get(key)
        if not hit or time.time() - hit[0] >= CACHE_S:
            return None
        _cache.move_to_end(key)                     # just used: leaves the cache last
        return hit[1], hit[2]


def cache_put(key: tuple, line: bytes, plan: dict):
    """Stores an answer. Drops expired entries first, then the least recently used ones until the limit holds."""
    now = time.time()
    with _cache_lock:
        for k in [k for k, v in _cache.items() if now - v[0] >= CACHE_S]:
            del _cache[k]
        _cache[key] = (now, line, plan)
        _cache.move_to_end(key)
        size = sum(len(v[1]) for v in _cache.values()) * CACHE_OVERHEAD
        while size > CACHE_MAX_BYTES and _cache:
            size -= len(_cache.popitem(last=False)[1][1]) * CACHE_OVERHEAD


def cache_clear():
    with _cache_lock:
        _cache.clear()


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
    alt = _num(q, "alt", -500, 9000, 0.0)            # height of the site above sea level in m
    bld = q.get("buildings", ["0"])[0] == "1" and BUILDINGS
    spot = q.get("spot", ["ground"])[0]
    spot = spot if spot in ("ground", "window", "balcony", "roof") else "ground"
    floor = int(_num(q, "floor", 0, 200, 0))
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
    if not sat and not sats and group not in GROUPS:
        raise BadRequest(f"group must be one of {', '.join(GROUPS)}")
    if sats:
        sats = ",".join(dict.fromkeys(sats.split(",")))   # without duplicates, order kept
    return dict(lat=lat, lon=lon, alt=alt if lat is not None else 0.0, buildings=bld and lat is not None, spot=spot, floor=floor, hours=hours, min_el=min_el, max_sats=max_sats,
                sat=sat, sats=None if sat else sats, group=None if sat or sats else group)


def _newest_for(device: str | None):
    """Registers a new request of this device and returns a check that raises Superseded once a newer one came."""
    if not device:
        return lambda: None
    with _device_lock:
        if len(_device_gen) > 10_000:               # bound the memory
            _device_gen.clear()
        mine = _device_gen[device] = _device_gen.get(device, 0) + 1

    def check():
        newest = _device_gen.get(device)
        if newest is not None and newest != mine:
            raise Superseded
    return check


def compute(args: dict, progress, device: str | None = None) -> bytes:
    """Computes (or takes from the cache) and returns the finished result line.
    device: id of the browser; a newer request of the same device cancels this one (Superseded)."""
    check = _newest_for(device)
    deadline = None                                 # set once it is our turn, waiting does not count

    def prog(phase, done, total, text):
        check()
        if deadline and time.monotonic() > deadline:
            raise TooLong(TOO_LONG)
        progress(phase, done, total, text)

    key = tuple(sorted(args.items()))
    prog("queue", 0, 0, "waiting for a free compute slot")
    while not _lock.acquire(timeout=0.3):           # waiting in the queue: give up as soon as a newer request came
        check()
    try:
        check()
        deadline = time.monotonic() + MAX_COMPUTE_S
        hit = cache_get(key)
        if hit:
            if mcc:
                mcc.publish_plan(hit[1])      # Yamcs always shows the last requested list
            return hit[0]
        plan = build_plan(args["lat"], args["lon"], args["alt"], args["sat"], args["group"] or "stations",
                          args["hours"], args["min_el"], max_sats=args["max_sats"], progress=prog,
                          sat_list=args["sats"].split(",") if args["sats"] else None, buildings=args["buildings"],
                          spot=args["spot"], floor=args["floor"], max_checked=MAX_CHECKED)
        for sat in plan["satellites"]:
            _tles[int(sat["norad_id"])] = [sat["name"], *sat["tle"]]
        # Packet by packet to JSON: as one list of numbers, 100 satellites over 72 h would need about 500 MB
        dump = json.JSONEncoder(separators=(",", ":")).encode
        n = len(plan["satellites"])
        prog("czml", 0, n, f"{n} orbits for Cesium")
        line = bytearray(b'{"type":"result","plan":' + dump(plan).encode() + b',"czml":[')
        for p in czml_packets(plan):
            line += dump(p).encode() + b","
            check()                                  # a newer request or the time limit also stops it here
            if time.monotonic() > deadline:
                raise TooLong(TOO_LONG)
        line[-1:] = b"]}\n"                          # instead of the last comma (there is always a first packet)
        cache_put(key, line, plan)
        if mcc:
            mcc.publish_plan(plan)
        return line
    finally:
        _lock.release()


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


def _share_args(d) -> dict:
    if not isinstance(d, dict) or not all(isinstance(d.get(k), bool) for k in ("location", "telemetry")):
        raise BadRequest("share: give location and telemetry as true or false")
    return dict(location=d["location"], telemetry=d["telemetry"])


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


RE_PLACE = re.compile(r"([?&](?:lat|lon|alt)=)[^&\s\"]*")


class LimitedServer(ThreadingHTTPServer):
    """ThreadingHTTPServer (one thread per connection) with limits, so that hanging connections cannot pile up:
      * at most MAX_CONN connections at once, more get HTTP 503
      * a request must have arrived completely after REQUEST_S, also when it trickles in byte by byte
        (Handler.timeout only counts the time without any data)
    A long answer such as /api/plan is not limited: once the request is read, the deadline no longer applies."""
    daemon_threads = True
    MAX_CONN = 128            # a browser opens about 6 at once, a control room needs one per second for some ms
    REQUEST_S = 30.0

    def __init__(self, *a, **kw):
        self._conns: dict = {}                       # socket → deadline for the request, None once it is read
        self._conns_lock = threading.Lock()
        super().__init__(*a, **kw)

    def process_request(self, request, client_address):
        with self._conns_lock:
            full = len(self._conns) >= self.MAX_CONN
            if not full:
                self._conns[request] = time.monotonic() + self.REQUEST_S
        if full:
            try:
                request.settimeout(1)
                request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nRetry-After: 10\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            return self.shutdown_request(request)
        super().process_request(request, client_address)

    def request_read(self, request):
        with self._conns_lock:
            if request in self._conns:
                self._conns[request] = None

    def shutdown_request(self, request):
        with self._conns_lock:
            self._conns.pop(request, None)
        super().shutdown_request(request)

    def service_actions(self):
        """Called by serve_forever about twice a second."""
        super().service_actions()
        now = time.monotonic()
        with self._conns_lock:
            for s, end in self._conns.items():
                if end is not None and now > end:
                    try:
                        s.shutdown(socket.SHUT_RDWR)      # wakes its thread, which then closes the connection
                    except OSError:
                        pass

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):   # a visitor who left is no error
            super().handle_error(request, client_address)


class Handler(SimpleHTTPRequestHandler):
    timeout = 15              # s without any data from or to the browser → connection closed (a computation may take longer)

    def client_ip(self) -> str:
        """Address of the visitor, only for limits. Behind a proxy a subclass can return the real one."""
        return self.client_address[0]

    def _request_read(self):
        """The request is complete: from here on the answer may take as long as it needs."""
        done = getattr(self.server, "request_read", None)
        if done:
            done(self.connection)

    @staticmethod
    def without_place(text: str) -> str:
        """Locations of visitors do not belong into the log."""
        return RE_PLACE.sub(r"\1-", text)

    def end_headers(self):
        # Static files: the browser should ask again on every load (response 304 if unchanged).
        # Without this line it often still takes old JS files from the cache after an update.
        if not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")                       # do not guess file types
        self.send_header("Content-Security-Policy", "frame-ancestors 'self'")      # no other site may embed the panel
        super().end_headers()

    def log_message(self, fmt, *args):
        if "/api/mcc/state" not in self.path:   # do not write the poll every second to the terminal
            super().log_message("%s", self.without_place(fmt % args))

    def do_POST(self):
        url = urlparse(self.path)
        if mcc is None or not url.path.startswith("/api/mcc/"):
            return self._json(404, {"error": "unknown"})
        token = self.headers.get("X-MCC-Token") or ""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= 4096:                       # a negative length would read until the connection ends
                raise BadRequest("request too large")
            d = json.loads(self.rfile.read(n) or b"{}")
            self._request_read()
            if not isinstance(d, dict):
                raise BadRequest("JSON object expected")
            action = url.path[len("/api/mcc/"):]
            # A page of another site can send a POST to this server, but not as JSON (its browser asks first, CORS).
            # "bye" comes as plain text (sendBeacon) and only needs the random id of the tab.
            if action != "bye" and self.headers.get_content_type() != "application/json":
                return self._json(415, {"error": "Content-Type must be application/json"})
            if action == "enter":
                sc = _scenario_args(d["scenario"]) if d.get("scenario") else None
                return self._json(200, {"token": mcc.enter(token, sc, d.get("callsign"), ip=self.client_ip(),
                                                         share=_share_args(d["share"]) if d.get("share") else None)})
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
            elif action == "share":
                mcc.share(token, **_share_args(d))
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
        except (TimeoutError, ConnectionError):             # no data for 15 s, or the browser left
            self.close_connection = True
        except Exception as e:
            self._json(500, {"error": f"{type(e).__name__}"})

    def do_GET(self):
        self._request_read()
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
                return self._json(200, mcc.orbit(t0, self.headers.get("X-MCC-Token")))
            except PermissionError as e:
                return self._json(403, {"error": str(e)})
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except Exception:
                return self._json(503, {"error": "simulator not reachable"})
        if url.path == "/api/mcc/elements":
            if mcc is None:
                return self._json(404, {"error": "control room is off"})
            try:
                return self._json(200, mcc.elements(self.headers.get("X-MCC-Token")))
            except PermissionError as e:
                return self._json(403, {"error": str(e)})
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except Exception:
                return self._json(503, {"error": "simulator not reachable"})
        if url.path == "/api/version":
            from . import __version__
            return self._json(200, {"version": __version__})
        if url.path == "/api/sky":
            try:
                t = float(parse_qs(url.query).get("t", [""])[0])
                if not SKY_T_MIN <= t <= SKY_T_MAX:
                    raise ValueError
            except ValueError:
                return self._json(400, {"error": "t: Unix seconds between 1950 and 2050 (ephemeris DE421)"})
            try:
                from .sky import planets
                return self._json(200, planets(t))
            except Exception as e:      # e.g. no internet for the first download of the ephemeris
                return self._json(503, {"error": f"planets not available ({type(e).__name__})"})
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
            dev = self.headers.get("X-McSim-Device", "")
            self.wfile.write(compute(args, progress, dev if RE_DEVICE.match(dev) else None))
        except Superseded:
            try:
                self._line({"type": "error", "error": "replaced by a newer request", "superseded": True})
            except OSError:
                pass                    # the browser has already dropped the old request
        except (ConnectionError, TimeoutError):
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
    # getattr: other starters may call start_mcc without the sign-of-life options → defaults
    mcc = ControlRoom(YamcsBridge(a.yamcs), SimClient(sim_url), tle_lookup,
                      alive_after_s=60 * getattr(a, "alive_after", 20), alive_wait_s=60 * getattr(a, "alive_wait", 5),
                      log_file=DATA_DIR / "control_log.json", on_wipe=cache_clear)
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
    ap.add_argument("--no-buildings", action="store_true",
                    help="ignore &buildings=1 (no queries to the OpenStreetMap Overpass API)")
    ap.add_argument("--alive-wait", type=float, default=5, metavar="MIN",
                    help="wait this long for the answer, then sign out (default 5)")
    a = ap.parse_args(argv)
    global BUILDINGS
    BUILDINGS = not a.no_buildings
    if BUILDINGS:
        from . import buildings as _b
        if _b.pyarrow_missing():
            print("Note: pyarrow is not installed, so buildings come only from the Overpass API (slow, often busy). "
                  "Install it with: pip install -r requirements.txt")
    if not a.no_mcc:
        start_mcc(a)
    srv = LimitedServer((a.host, a.port), partial(Handler, directory=str(WEB_DIR)))
    from . import __version__
    print(f"McSim Lab v{__version__} running at http://{'localhost' if a.host == '127.0.0.1' else a.host}:{a.port}  (Ctrl+C stops)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
