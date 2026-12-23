"""Buildings around a place from Overture Maps (GeoParquet on S3), without any account or extra service.

Overture Buildings: worldwide footprints with height where known (OSM, Microsoft, Google and others merged).
Docs: https://docs.overturemaps.org/guides/buildings/   Licence: ODbL (attribution: © OpenStreetMap contributors,
Overture Maps Foundation), see https://docs.overturemaps.org/attribution/

Only a small piece around the observer is read, with plain HTTPS range requests (urllib, proxy settings apply):
  1. latest release from the bucket listing,
  2. which of the ~500 Parquet files cover the place: Overture's STAC index (stac.overturemaps.org), otherwise our
     own index of all files built once per release from their footers (bbox statistics per row group, ~1 min),
  3. footers of those files, then only the row groups whose bbox statistics touch the place, and only the
     columns bbox, geometry, height, num_floors (a few MB per row group).
Needs pyarrow (optional dependency; without it flyby/buildings.py falls back to Overpass).
"""
from __future__ import annotations

import io
import json
import re
import struct
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .tle import DATA_DIR

BUCKET = "https://overturemaps-us-west-2.s3.us-west-2.amazonaws.com"
STAC_INDEX = "https://stac.overturemaps.org/{release}/collections.parquet"
CACHE_DIR = DATA_DIR / "overture"
USER_AGENT = "McSim/0.1 (horizon mask)"
COLUMNS = ["bbox", "geometry", "height", "num_floors"]


def _get(url: str, rng: tuple[int, int] | None = None, timeout: float = 30) -> bytes:
    h = {"User-Agent": USER_AGENT}
    if rng:
        h["Range"] = f"bytes={rng[0]}-{rng[1]}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
        return r.read()


class RangeFile(io.RawIOBase):
    """Read-only file over HTTP range requests, so pyarrow reads only footer and chosen row groups."""

    def __init__(self, url: str, size: int):
        self.url, self.size, self.pos = url, size, 0

    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos

    def readinto(self, b):
        n = min(len(b), self.size - self.pos)
        if n <= 0:
            return 0
        d = _get(self.url, (self.pos, self.pos + n - 1))
        b[:len(d)] = d
        self.pos += len(d)
        return len(d)


def latest_release() -> str:
    """Newest release folder in the bucket (cached for a day)."""
    f = CACHE_DIR / "release.txt"
    if f.exists() and time.time() - f.stat().st_mtime < 86400:
        return f.read_text().strip()
    xml = _get(f"{BUCKET}/?list-type=2&prefix=release/&delimiter=/").decode()
    rel = sorted(re.findall(r"<Prefix>release/([^<]+)/</Prefix>", xml))[-1]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    f.write_text(rel)
    return rel


def _list_files(release: str) -> list[tuple[str, int]]:
    """All building files of a release: (key, size)."""
    prefix = f"release/{release}/theme=buildings/type=building/"
    out, token = [], ""
    while True:
        xml = _get(f"{BUCKET}/?list-type=2&prefix={prefix}" + (f"&continuation-token={token}" if token else "")).decode()
        out += [(k, int(s)) for k, s in re.findall(r"<Key>([^<]+)</Key>.*?<Size>(\d+)</Size>", xml)]
        m = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>", xml)
        if not m:
            return out
        token = urllib.request.quote(m.group(1), safe="")


def _rowgroup_boxes(pf) -> list[list[float]]:
    """[xmin, ymin, xmax, ymax] per row group from the bbox column statistics."""
    md = pf.metadata
    names = [md.row_group(0).column(i).path_in_schema for i in range(md.num_columns)]
    ix = [names.index(f"bbox.{k}") for k in ("xmin", "ymin", "xmax", "ymax")]
    boxes = []
    for r in range(md.num_row_groups):
        st = [md.row_group(r).column(i).statistics for i in ix]
        boxes.append([st[0].min, st[1].min, st[2].max, st[3].max])
    return boxes


def _hit(b, bbox) -> bool:
    return b[0] <= bbox[2] and b[2] >= bbox[0] and b[1] <= bbox[3] and b[3] >= bbox[1]


def _candidates_stac(release: str, bbox) -> list[str]:
    import pyarrow.parquet as pq
    f = CACHE_DIR / f"{release}-stac.parquet"
    if not f.exists():
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        f.write_bytes(_get(STAC_INDEX.format(release=release), timeout=60))
    t = [r for r in pq.read_table(f).to_pylist() if r.get("collection") == "building" and r.get("type") == "Feature"]
    if not t:                       # as Overture's own client: an index without building files is unusable, not "no houses"
        raise ValueError("the STAC index lists no building files")
    return [r["assets"]["aws"]["alternate"]["s3"]["href"].split("/", 3)[3] for r in t
            if r.get("collection") == "building" and r.get("type") == "Feature" and _hit(
                [r["bbox"]["xmin"], r["bbox"]["ymin"], r["bbox"]["xmax"], r["bbox"]["ymax"]], bbox)]


def _own_index(release: str, files: list[tuple[str, int]]) -> dict:
    """Bounding box of every file from its row-group statistics, built once per release."""
    import pyarrow.parquet as pq
    f = CACHE_DIR / f"{release}-index.json"
    if f.exists():
        return json.loads(f.read_text())

    def one(kf):
        boxes = _rowgroup_boxes(pq.ParquetFile(RangeFile(f"{BUCKET}/{kf[0]}", kf[1])))
        return kf[0], [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
    with ThreadPoolExecutor(8) as ex:
        idx = dict(ex.map(one, files))
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(idx))
    return idx


def _rings(wkb: bytes) -> list[list[tuple[float, float]]]:
    """Outer rings of a WKB Polygon / MultiPolygon as (lon, lat) lists (holes do not matter for the mask)."""
    out, pos = [], 0

    def geom():
        nonlocal pos
        bo = "<" if wkb[pos] == 1 else ">"
        typ = struct.unpack_from(bo + "I", wkb, pos + 1)[0] % 1000
        pos += 5
        if typ == 3:                                   # Polygon
            nr = struct.unpack_from(bo + "I", wkb, pos)[0]; pos += 4
            for r in range(nr):
                n = struct.unpack_from(bo + "I", wkb, pos)[0]; pos += 4
                pts = struct.unpack_from(bo + f"{2 * n}d", wkb, pos); pos += 16 * n
                if r == 0:
                    out.append(list(zip(pts[0::2], pts[1::2])))
        elif typ == 6:                                 # MultiPolygon
            k = struct.unpack_from(bo + "I", wkb, pos)[0]; pos += 4
            for _ in range(k):
                geom()
    geom()
    return out


def fetch(lat: float, lon: float, radius_m: float, height_of) -> list[dict]:
    """Buildings within radius_m as [{"h": metres, "pts": [[lat, lon], ...]}]. height_of(height, num_floors) → m."""
    import math

    import pyarrow.parquet as pq
    dlat = radius_m / 111_320.0
    dlon = dlat / max(0.05, math.cos(math.radians(lat)))
    bbox = (lon - dlon, lat - dlat, lon + dlon, lat + dlat)
    release = latest_release()
    files = dict(_list_files(release))
    try:
        keys = _candidates_stac(release, bbox)
    except Exception as e:                              # STAC not reachable: own index from the file footers
        print(f"[overture] STAC index not available ({type(e).__name__}), using the footer index")
        keys = [k for k, b in _own_index(release, list(files.items())).items() if _hit(b, bbox)]
    out = []
    for key in keys:
        pf = pq.ParquetFile(RangeFile(f"{BUCKET}/{key}", files[key]))
        rgs = [i for i, b in enumerate(_rowgroup_boxes(pf)) if _hit(b, bbox)]
        if not rgs:
            continue
        t = pf.read_row_groups(rgs, columns=COLUMNS).to_pylist()
        for row in t:
            b = row["bbox"]
            if not _hit([b["xmin"], b["ymin"], b["xmax"], b["ymax"]], bbox):
                continue
            for ring in _rings(row["geometry"]):
                out.append({"h": round(height_of(row["height"], row["num_floors"]), 1),
                            "pts": [[round(y, 7), round(x, 7)] for x, y in ring]})
    return out
