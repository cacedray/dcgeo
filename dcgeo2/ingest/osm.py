"""OpenStreetMap datacenter sites, the second building source next to PeeringDB.

    fetch()          Overpass queries -> dumps/osm/ (raw JSON + sidecar)
    load_objects()   the raw responses of one date -> one dict per OSM object

Two pulls, kept apart by `osm_kind` on every object:

  tagged                 telecom=data_center or building=data_center. One
                         global query, else five longitude bands.
  operator-name-match    NOT tagged as a datacenter, but `name` / `operator` /
                         `brand` / `owner` matches a datacenter operator taken
                         from the PeeringDB dump (see buildings/operators.py).
                         Only objects with building=*, office=*, telecom=*,
                         man_made=* or landuse=industrial are asked for. Lower
                         precision: such an object can be an office.

Files (one date = one snapshot; nothing is fetched twice):

    osm_datacenters.<YYYY-MM-DD>.tagged.json               (or .tagged-<band>.json)
    osm_datacenters.<YYYY-MM-DD>.opname-<band>.json
    osm_datacenters.<YYYY-MM-DD>.<part>.meta.json          query, endpoint, fetch time,
                                                           timestamp_osm_base, attempts

The Overpass requests of dcgeo2 are here, not in download.py, because they
are queries with a time budget rather than file downloads.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

from .. import settings
from ..text import log

ENDPOINTS = [e for e in os.environ.get("DCGEO_OVERPASS", ",".join([
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
])).split(",") if e]
# A generic client string: no person, no project.
HEADERS = {"User-Agent": "osm-datacenter-extract/1.0 (python-urllib; research use)",
           "Accept": "application/json"}
PREFIX = "osm_datacenters"
TAGGED = "tagged"
OPNAME = "opname"
KIND_TAGGED = "tagged"
KIND_OPNAME = "operator-name-match"

TAGGED_QUERY = """[out:json][timeout:900][maxsize:1073741824]{bbox};
(
  nwr["telecom"="data_center"];
  nwr["building"="data_center"];
);
out tags geom;"""

# Object kinds that may house a datacenter without being tagged as one.
WIDEN_FILTERS = ('["building"]', '["office"]', '["telecom"]', '["man_made"]',
                 '["landuse"="industrial"]')
WIDEN_KEYS = ("name", "operator", "brand", "owner")
OPNAME_QUERY = """[out:json][timeout:{timeout}][maxsize:536870912]{bbox};
{lines}
out tags center;"""

# (south, west, north, east): five longitude bands covering the globe.
BANDS = {"americas": (-90, -180, 90, -30), "europe-africa-west": (-90, -30, 90, 25),
         "europe-africa-east": (-90, 25, 90, 60), "asia-west": (-90, 60, 90, 100),
         "asia-east-oceania": (-90, 100, 90, 180)}

LIFECYCLE = ("construction", "proposed", "disused", "abandoned", "demolished",
             "planned", "was", "razed")


def folder() -> Path:
    return settings.DUMPS / "osm"


def _path(day: str, part: str) -> Path:
    return folder() / f"{PREFIX}.{day}.{part}.json"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ----------------------------------------------------------------------
# Fetching
# ----------------------------------------------------------------------
def _post(endpoint: str, query: str, timeout: float) -> bytes:
    body = urllib.parse.urlencode({"data": query}).encode()
    request = urllib.request.Request(endpoint, data=body, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=timeout) as r:
        return r.read()


_last_good = [""]


def _endpoints() -> list[str]:
    """ENDPOINTS, the one that answered last first."""
    return sorted(ENDPOINTS, key=lambda e: e != _last_good[0])


def run_query(day: str, part: str, query: str, tries: int = 6,
              timeout: float = 1000, deadline: float | None = None) -> Path | None:
    """One Overpass query into dumps/osm/, cached by (day, part).

    Endpoints are tried in turn (the last one that answered first) with a
    doubling pause (30 s, 60 s, ... at most 5 min), as the public instances
    ask for; an answer whose `remark` reports a runtime error (timeout, out
    of memory) counts as a failure. Returns None when every attempt failed
    or the deadline passed.
    """
    target = _path(day, part)
    if target.exists():
        log(f"    cached: {target.name}")
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    attempts = []
    for attempt in range(tries):
        if deadline and time.monotonic() > deadline:
            break
        endpoint = _endpoints()[attempt % len(ENDPOINTS)]
        started = time.monotonic()
        try:
            raw = _post(endpoint, query, timeout)
            try:
                answer = json.loads(raw)
            except ValueError:
                text = re.sub(r"<[^>]+>|\s+", " ", raw[:2000].decode("utf-8", "replace"))
                raise RuntimeError(f"not JSON: {text.strip()[:200]}") from None
            remark = answer.get("remark", "")
            if "error" in remark.lower() or "timed out" in remark.lower():
                raise RuntimeError(f"remark: {remark[:200]}")
        except (urllib.error.URLError, OSError, ValueError, RuntimeError) as e:
            seconds = round(time.monotonic() - started)
            attempts.append({"endpoint": endpoint, "at": _now(), "seconds": seconds,
                             "error": repr(e)[:300]})
            log(f"    {part}: attempt {attempt + 1} on {endpoint} failed after "
                f"{seconds}s: {repr(e)[:120]}")
            time.sleep(min(30 * 2 ** attempt, 300))
            continue
        _last_good[0] = endpoint
        tmp = target.with_suffix(".json.part")
        tmp.write_bytes(raw)
        tmp.replace(target)
        stamp = answer.get("osm3s", {}).get("timestamp_osm_base", "")
        attempts.append({"endpoint": endpoint, "at": _now(),
                         "seconds": round(time.monotonic() - started), "error": ""})
        meta = {"part": part, "query": query, "endpoint": endpoint,
                "fetched_utc": _now(), "timestamp_osm_base": stamp,
                "elements": len(answer.get("elements", [])), "bytes": len(raw),
                "user_agent": HEADERS["User-Agent"], "attempts": attempts}
        target.with_suffix(".meta.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        target.with_suffix(".failed.json").unlink(missing_ok=True)
        log(f"    {part}: {meta['elements']:,} elements, {len(raw) >> 10:,} KB, "
            f"osm_base {stamp}")
        return target
    target.with_suffix(".failed.json").write_text(
        json.dumps({"part": part, "query": query, "attempts": attempts},
                   indent=2, ensure_ascii=False), encoding="utf-8")
    return None


def _bbox(band: str) -> str:
    s, w, n, e = BANDS[band]
    return f"[bbox:{s},{w},{n},{e}]"


def fetch_tagged(day: str) -> list[Path]:
    """All datacenter-tagged objects: one global query, else five bands."""
    whole = run_query(day, TAGGED, TAGGED_QUERY.format(bbox=""))
    if whole:
        return [whole]
    log("    global query failed; falling back to five longitude bands")
    paths = [run_query(day, f"{TAGGED}-{band}", TAGGED_QUERY.format(bbox=_bbox(band)))
             for band in BANDS]
    return [p for p in paths if p]


def opname_query(pattern: str, bbox: str = "", timeout: int = 600) -> str:
    """The widening query: objects whose name, operator, brand or owner
    matches `pattern` (case-insensitive), kept when they are of a
    WIDEN_FILTERS kind and not already tagged as a datacenter."""
    pattern = pattern.replace("\\", "\\\\").replace('"', '\\"')
    names = "\n".join(f'  nwr["{key}"~"{pattern}",i];' for key in WIDEN_KEYS)
    kinds = "\n".join(f"  nwr.hit{f};" for f in WIDEN_FILTERS)
    lines = (f"(\n{names}\n)->.hit;\n(\n{kinds}\n)->.hit;\n"
             '(.hit; - nwr.hit["telecom"="data_center"];)->.hit;\n'
             '(.hit; - nwr.hit["building"="data_center"];);')
    return OPNAME_QUERY.format(timeout=timeout, bbox=bbox, lines=lines)


def fetch_opname(day: str, pattern: str, budget_s: float = 2700) -> dict:
    """The widening pull, band by band, within a wall-clock budget.

    A band that fails is split into a south and a north half once. Returns
    {part: path or None}; what is missing when the budget runs out stays
    missing (reported, not retried)."""
    deadline = time.monotonic() + budget_s
    result = {}
    for band, (s, w, n, e) in BANDS.items():
        part = f"{OPNAME}-{band}"
        path = run_query(day, part, opname_query(pattern, _bbox(band)), tries=2,
                         timeout=700, deadline=deadline)
        result[part] = path
        if path is None and time.monotonic() < deadline:
            for half, (hs, hn) in (("south", (s, 0)), ("north", (0, n))):
                sub = f"{part}-{half}"
                result[sub] = run_query(
                    day, sub, opname_query(pattern, f"[bbox:{hs},{w},{hn},{e}]"),
                    tries=2, timeout=700, deadline=deadline)
    return result


def fetch(day: str | None = None, dry: bool = False) -> list[Path]:
    """The tagged extract of `day` (default: today)."""
    day = day or date.today().isoformat()
    if dry:
        log(f"    WOULD query Overpass ({ENDPOINTS[0]}) into {folder()} for {day}")
        return []
    log(f"[osm] tagged datacenters -> {folder()}")
    return fetch_tagged(day)


# ----------------------------------------------------------------------
# Parsing
# ----------------------------------------------------------------------
def extract_dates() -> list[str]:
    """Dates that have a tagged extract on disk, newest first."""
    days = {p.name.split(".")[1] for p in folder().glob(f"{PREFIX}.*.{TAGGED}*.json")
            if not p.name.endswith((".meta.json", ".failed.json"))}
    return sorted(days, reverse=True)


def extract_files(day: str) -> list[tuple[str, Path]]:
    """(osm_kind, path) of every raw response of one date, tagged first."""
    out = []
    for p in sorted(folder().glob(f"{PREFIX}.{day}.*.json")):
        if p.name.endswith((".meta.json", ".failed.json", ".part")):
            continue
        part = p.name[len(f"{PREFIX}.{day}."):-len(".json")]
        kind = KIND_TAGGED if part.startswith(TAGGED) else KIND_OPNAME
        out.append((kind, p))
    out.sort(key=lambda kp: kp[0] != KIND_TAGGED)
    return out


def extract_meta(day: str) -> list[dict]:
    """The sidecars of one date (query, endpoint, timestamp_osm_base, ...)."""
    return [json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(folder().glob(f"{PREFIX}.{day}.*.meta.json"))]


def _bounds(el: dict):
    """(minlat, minlon, maxlat, maxlon) of an element, or None."""
    if el["type"] == "node":
        return el["lat"], el["lon"], el["lat"], el["lon"]
    if "bounds" in el:
        b = el["bounds"]
        return b["minlat"], b["minlon"], b["maxlat"], b["maxlon"]
    points = [(q["lat"], q["lon"]) for q in el.get("geometry") or [] if q]
    for m in el.get("members", []):
        points += [(q["lat"], q["lon"]) for q in m.get("geometry") or [] if q]
        if "lat" in m:
            points.append((m["lat"], m["lon"]))
    if not points:
        return None
    lats, lons = [p[0] for p in points], [p[1] for p in points]
    return min(lats), min(lons), max(lats), max(lons)


def _distance_m(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371008.8 * 2 * math.asin(min(1.0, math.sqrt(a)))


def parse_element(el: dict, kind: str) -> dict | None:
    """One Overpass element -> one OSM object, or None without position.

    Centre = the bbox centre for outlines (as in the 2026-12 comparison),
    the Overpass `center` when only that was asked for, the point for nodes.
    `bbox_diag_m` tells a hall (tens of metres) from a campus polygon."""
    tags = el.get("tags", {})
    bounds = _bounds(el)
    if bounds:
        lat, lon = (bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2
        diag = round(_distance_m(*bounds))
    elif "center" in el:
        lat, lon, diag = el["center"]["lat"], el["center"]["lon"], None
    else:
        return None
    life = sorted([k for k in tags if k.split(":")[0] in LIFECYCLE]
                  + [f"{k}={tags[k]}" for k in ("building", "telecom", "landuse")
                     if tags.get(k) in ("construction", "proposed")])
    return {"osm_id": f"{el['type'][0]}{el['id']}", "osm_type": el["type"],
            "osm_kind": kind, "lat": round(lat, 7), "lon": round(lon, 7),
            "bbox_diag_m": diag, "tags": tags, "lifecycle": ";".join(life)}


def load_objects(day: str) -> list[dict]:
    """Every OSM object of one date. An object in both pulls is kept once,
    as `tagged`."""
    seen, objects = set(), []
    for kind, path in extract_files(day):
        with open(path, encoding="utf-8") as fh:
            elements = json.load(fh).get("elements", [])
        for el in elements:
            key = (el["type"], el["id"])
            if key in seen:
                continue
            obj = parse_element(el, kind)
            if obj:
                seen.add(key)
                objects.append(obj)
    return objects
