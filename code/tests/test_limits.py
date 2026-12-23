"""Test of the limits of the web server (flyby/server.py, flyby/mcc.py), without network.

Checks: the answer cache drops expired entries and keeps to its memory limit (least recently used goes first), only the
groups of the menu are computed, a computation has a limit and frees the slot again, places in the queue per address,
token length, hanging and trickling connections are closed while a long /api/plan runs through, cap on connections,
no locations in the log.
Usage: python tests/test_limits.py
"""
import contextlib
import io
import json
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flyby import mcc as M  # noqa: E402
from flyby import predict  # noqa: E402
from flyby import server as S  # noqa: E402

results = []


def check(label, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'OK ' if ok else 'FAIL'}] {label}{': ' + str(detail) if detail != '' else ''}")


def args(**kw):
    return dict(dict(lat=1.0, lon=2.0, alt=0.0, buildings=False, spot="ground", floor=0, hours=24, min_el=10,
                     max_sats=5, sat=None, sats=None, group="stations"), **kw)


def raises(exc, f, *a, **kw):
    try:
        f(*a, **kw)
    except exc as e:
        return str(e) or type(e).__name__
    return False


def test_cache():
    S._cache.clear()
    S._cache["old"] = (time.time() - S.CACHE_S - 1, b"x", {})
    check("Expired entry is no longer used", S.cache_get("old") is None)
    S.cache_put("a", b"x", {})
    check("A new computation removes expired entries", list(S._cache) == ["a"], list(S._cache))
    S._cache.clear()
    limit, S.CACHE_MAX_BYTES = S.CACHE_MAX_BYTES, 3 * 1000 * S.CACHE_OVERHEAD
    for k in "abc":
        S.cache_put(k, b"x" * 1000, {})
    S.cache_get("a")                               # a was just used, so b is now the oldest
    S.cache_put("d", b"x" * 1000, {})
    check("Cache full: the least recently used entry goes, the limit holds", sorted(S._cache) == ["a", "c", "d"], sorted(S._cache))
    S.cache_put("huge", b"x" * 9000, {})
    check("An answer larger than the whole cache is not kept", "huge" not in S._cache)
    S.CACHE_MAX_BYTES = limit
    S.cache_clear()


def test_groups():
    html = (S.WEB_DIR / "index.html").read_text()
    menu = re.findall(r'<option value="([^"]+)"', re.search(r'<select name="group">(.*?)</select>', html, re.S)[1])
    menu.remove("favorites")                       # computed by NORAD numbers (sats=…)
    check("Menu and server know the same groups", tuple(menu) == S.GROUPS, menu)
    check("Every group of the menu is accepted", all(S.parse_query(f"lat=1&lon=2&group={g}")["group"] == g for g in menu))
    bad = [raises(S.BadRequest, S.parse_query, f"lat=1&lon=2&group={g}") for g in ("active", "starlink", "../x")]
    check("Other groups are rejected", all(bad), bad[0])
    ok = S.parse_query("lat=1&lon=2&sats=25544,48274")["sats"], S.parse_query("lat=1&lon=2&sat=25544")["sat"]
    check("Favorites and single satellites work as before", ok == ("25544,48274", "25544"), ok)

    load, predict.tle.load_group = predict.tle.load_group, lambda g: [None] * 11
    msg = raises(RuntimeError, predict.build_plan, 1, 2, max_checked=10)
    predict.tle.load_group = load
    check("A group with too many satellites is refused", msg, msg)

    def slow(*a, progress, **kw):
        for i in range(100):
            progress("passes", i, 100, "")
            time.sleep(0.02)
    build, S.build_plan, limit, S.MAX_COMPUTE_S = S.build_plan, slow, S.MAX_COMPUTE_S, 0.2
    msg = raises(S.TooLong, S.compute, args(), lambda *a: None)
    S.build_plan, S.MAX_COMPUTE_S = build, limit
    check("A computation that takes too long is stopped", msg, msg)
    check("The compute slot is free again afterwards", S._lock.acquire(blocking=False))
    S._lock.release()


class Bridge:
    connected, missing = True, []

    def __getattr__(self, name):                   # everything the control room asks for: do nothing
        return lambda *a, **kw: {}


class Sim:
    def call(self, path, body=None):
        return {"satellite": {"name": "ISS (ZARYA)", "norad": 25544}}


def make_room():
    M.ControlRoom._loop = lambda self: None
    return M.ControlRoom(Bridge(), Sim(), lambda n: ["ISS (ZARYA)", "1", "2"], log=lambda s: None)


def test_queue():
    room = make_room()
    room.enter(None, None, "FIRST", ip="1.1.1.1")
    toks = [room.enter(None, None, f"OPS-{i}", ip="1.1.1.1") for i in range(5)]
    msg = raises(ValueError, room.enter, None, None, "OPS-6", ip="1.1.1.1")
    check("Sixth place in the queue from one address is refused", msg and len(room.queue) == 5, msg)
    room.enter(toks[0], None, "OPS-NEW", ip="1.1.1.1")
    check("Whoever waits may still change callsign and satellite", room.queue[0]["callsign"] == "OPS-NEW")
    room.enter(None, None, "OTHER", ip="2.2.2.2")
    check("Another address still gets a place", room.queue[-1]["callsign"] == "OTHER")
    check("Addresses are never sent to browsers", "1.1.1.1" not in json.dumps(room.state(toks[0], 0)))
    room.state("x" * 65, 0)
    room.state("y" * 64, 0)
    check("Token longer than 64 characters is not remembered", "x" * 65 not in room.seen and "y" * 64 in room.seen)


def serve(handler):
    srv = S.LimitedServer(("127.0.0.1", 0), partial(handler, directory=str(S.WEB_DIR)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def closed_after(sock, limit, trickle=None):
    """Seconds until the server closes the connection, None if it is still open after limit."""
    t0 = time.monotonic()
    sock.settimeout(0.2)
    while time.monotonic() - t0 < limit:
        try:
            if trickle:
                sock.sendall(trickle)
            if not sock.recv(1000):
                return time.monotonic() - t0
        except TimeoutError:
            pass
        except OSError:
            return time.monotonic() - t0
    return None


def test_connections():
    check("Limits: 15 s without data, 30 s for a request", S.Handler.timeout == 15 and S.LimitedServer.REQUEST_S == 30)
    S.mcc = make_room()

    def slow(*a, progress, **kw):                  # longer than both limits below, without a word in between
        time.sleep(3)
        return {"satellites": [], "passes": []}
    build, czml, S.build_plan, S.czml_packets = S.build_plan, S.czml_packets, slow, lambda p: [{}]

    class Quick(S.Handler):
        timeout = 1
    srv = serve(Quick)
    srv.REQUEST_S = 2
    log = io.StringIO()
    with contextlib.redirect_stderr(log):
        base = f"http://127.0.0.1:{srv.server_port}"
        plan = {}

        def long_plan():
            with urllib.request.urlopen(base + "/api/plan?lat=48.1234&lon=11.5678&alt=519", timeout=20) as r:
                plan["last"] = r.read().splitlines()[-1]
        t = threading.Thread(target=long_plan)
        t.start()
        head = b"POST /api/mcc/enter HTTP/1.1\r\nContent-Length: 100\r\n\r\n"
        a = socket.create_connection(srv.server_address)
        a.sendall(head + b"{")
        took = closed_after(a, 5)
        check("A hanging POST is closed after the time without data", took and took < 2, f"{took:.1f} s")
        b = socket.create_connection(srv.server_address)
        b.sendall(head)
        took = closed_after(b, 6, trickle=b" ")
        check("A POST that trickles in byte by byte is closed as well", took and took < 4, f"{took:.1f} s")
        t.join()
        check("A long /api/plan runs through", b'"result"' in plan["last"])
        try:
            req = urllib.request.Request(base + "/api/mcc/enter", data=b"{}", headers={"Content-Length": "-1"})
            code = urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            code = e.code
        check("A negative length is rejected", code == 400, code)

        def post(content_type):                    # a web page of another site can only send the first two kinds
            req = urllib.request.Request(base + "/api/mcc/enter", data=b"{}", headers={"Content-Type": content_type})
            try:
                return urllib.request.urlopen(req, timeout=5).status
            except urllib.error.HTTPError as e:
                return e.code
        codes = [post(t) for t in ("text/plain", "application/x-www-form-urlencoded", "application/json")]
        check("Actions only as JSON, so other web pages cannot send them", codes[:2] == [415, 415] and codes[2] != 415, codes)
        with urllib.request.urlopen(base + "/api/version", timeout=5) as r:
            check("Security headers are set", r.headers["X-Content-Type-Options"] == "nosniff"
                  and "frame-ancestors" in r.headers["Content-Security-Policy"])

        srv.MAX_CONN = 3
        hold = [socket.create_connection(srv.server_address) for _ in range(3)]
        time.sleep(0.3)
        try:
            code = urllib.request.urlopen(base + "/api/version", timeout=5).status
        except urllib.error.HTTPError as e:
            code = e.code
        check("More connections than allowed get HTTP 503", code == 503, code)
        for h in hold:
            h.close()
        time.sleep(0.5)
        code = urllib.request.urlopen(base + "/api/version", timeout=5).status
        check("As soon as connections end, the next ones are served", code == 200 and len(srv._conns) <= 1, len(srv._conns))
    text = log.getvalue()
    check("The log contains the request but not the location", "/api/plan?lat=-" in text and "48.12" not in text
          and "11.56" not in text and "519" not in text, next(x for x in text.splitlines() if "/api/plan" in x))
    srv.shutdown()
    S.build_plan, S.czml_packets, S.mcc = build, czml, None


def main():
    test_cache()
    test_groups()
    test_queue()
    test_connections()
    print("Result:", "all OK" if all(results) else f"{results.count(False)} failures")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
