"""From a city claim to the PeeringDB buildings the hop may sit in.

Every hop with a city claim goes through the same three questions:

  1. near      which buildings lie within DC_RADIUS_KM of the claim?
               (buildings without coordinates join by city name)
  2. exchange  is the IP on an exchange LAN? Then the near buildings that
               house the exchange answer.
  3. AS        else the near buildings the BGP origin AS is listed in,
               plus those its PeeringDB org owns.

Result buckets (dc_bucket):
  one / multiple    1 or 2+ buildings from step 2 or 3
  not-in-peeringdb  AS known and buildings near, but none linked to the AS
  no-asn            buildings near, but no exchange LAN and no BGP origin
  none              no PeeringDB building near the claim
Origins on DC_WATCH_ASNS are flagged (dc_watch_asn = 1), never dropped.
"""
from __future__ import annotations

import json
import math
import time
from collections import Counter, defaultdict

from .. import settings, text
from ..hostname.gazetteer import normalize_name
from ..storage.database import PrefixIndex
from ..text import log
from .geometry import city_coords, haversine_km

BUCKETS = ("one", "multiple", "not-in-peeringdb", "no-asn", "none")
PLACED = ("one", "multiple")
STATUSES = ("locked-gen0", "locked-gen1", "verdict")
MAX_IDS = 30      # dc_fac_ids keeps the 30 busiest buildings; dc_n counts all
MAX_NAMES = 5


class Datacenters:
    """The PeeringDB and BGP indexes of one database, built once per run."""

    def __init__(self, conn):
        self.conn = conn
        self.radius_km = settings.DC_RADIUS_KM
        self.watch = settings.DC_WATCH_ASNS
        self.name: dict = {}
        self.tenants: Counter = Counter()
        self.grid: dict = defaultdict(list)       # (lat cell, lon cell) -> buildings
        self.by_city: dict = defaultdict(set)     # buildings without coordinates
        org_buildings: dict = defaultdict(set)
        for f in conn.execute("SELECT fac_id, name, city, country, lat, lon, "
                              "org_id FROM facility"):
            self.name[f["fac_id"]] = f["name"] or f"fac {f['fac_id']}"
            if f["org_id"] is not None:
                org_buildings[f["org_id"]].add(f["fac_id"])
            if f["lat"] is not None and f["lon"] is not None:
                self.grid[(math.floor(f["lat"]), math.floor(f["lon"]))].append(
                    (f["fac_id"], f["lat"], f["lon"]))
            elif f["city"]:
                self.by_city[(normalize_name(f["city"]),
                              (f["country"] or "").upper())].add(f["fac_id"])
        listed: dict = defaultdict(set)
        for r in conn.execute("SELECT asn, fac_id FROM netfac"):
            listed[r["asn"]].add(r["fac_id"])
            self.tenants[r["fac_id"]] += 1
        self.listed = {asn: frozenset(s) for asn, s in listed.items()}
        self.owned = {}
        self.known_asns = set()
        for r in conn.execute("SELECT asn, org_id FROM network"):
            self.known_asns.add(r["asn"])
            if r["org_id"] in org_buildings:
                self.owned[r["asn"]] = frozenset(org_buildings[r["org_id"]])
        self.exchange_buildings: dict = defaultdict(set)
        for r in conn.execute("SELECT ix_id, fac_id FROM ixfac"):
            self.exchange_buildings[r["ix_id"]].add(r["fac_id"])
        self.exchanges = PrefixIndex(conn.execute(
            "SELECT version, prefixlen, start, ix_id FROM ixp_prefix "
            "WHERE ix_id IS NOT NULL"))
        self.origins = PrefixIndex(conn.execute(
            "SELECT version, prefixlen, start, origin FROM prefix_origin"))
        self._near_cache: dict = {}

    def near(self, city: str, cc: str, lat, lon) -> frozenset:
        """Buildings within the radius of the claim, plus coordinate-less
        buildings filed under the same city name."""
        if lat is None or lon is None:
            point = city_coords(self.conn, city, cc)
            lat, lon = point if point else (None, None)
        key = (normalize_name(city), (cc or "").upper(),
               None if lat is None else round(lat, 4),
               None if lon is None else round(lon, 4))
        cached = self._near_cache.get(key)
        if cached is not None:
            return cached
        out = set(self.by_city.get(key[:2], ()))
        if lat is not None:
            r = self.radius_km
            dlat = r / 111.0
            dlon = min(180.0, r / (111.32 * max(math.cos(math.radians(lat)), 0.01)))
            for i in range(math.floor(lat - dlat), math.floor(lat + dlat) + 1):
                for j in range(math.floor(lon - dlon), math.floor(lon + dlon) + 1):
                    for fac_id, flat, flon in self.grid.get(
                            (i, (j + 180) % 360 - 180), ()):
                        if haversine_km((lat, lon), (flat, flon)) <= r:
                            out.add(fac_id)
        result = self._near_cache[key] = frozenset(out)
        return result

    def _answer(self, bucket, near, buildings=(), via="", links="", asn=None) -> dict:
        ids = sorted(buildings, key=lambda f: (-self.tenants[f], f))
        return {
            "dc_bucket": bucket, "dc_via": via, "dc_as_links": links,
            "dc_n_near": len(near), "dc_n": len(ids),
            "dc_fac_ids": json.dumps(ids[:MAX_IDS]) if ids else "",
            "dc_names": " | ".join(self.name[f] for f in ids[:MAX_NAMES]),
            "dc_as_in_peeringdb": None if asn is None else int(asn in self.known_asns),
            "dc_watch_asn": None if asn is None else int(asn in self.watch),
        }

    def place(self, ip: str, city: str, cc: str, lat=None, lon=None) -> dict:
        """One IP with a city claim -> the dc_* columns of the decision table."""
        near = self.near(city, cc, lat, lon)
        asn = self.origins.lookup(ip)
        if not near:
            return self._answer("none", near, asn=asn)
        exchange = self.exchanges.lookup(ip)
        if exchange is not None:
            housing = self.exchange_buildings.get(exchange, set()) & near
            if housing:
                return self._answer("one" if len(housing) == 1 else "multiple",
                                    near, housing, via="ixp", asn=asn)
        if asn is None:
            return self._answer("no-asn", near)
        listed = self.listed.get(asn, frozenset()) & near
        owned = self.owned.get(asn, frozenset()) & near
        buildings = listed | owned
        if not buildings:
            return self._answer("not-in-peeringdb", near, asn=asn)
        links = ("presence+owned" if listed and owned - listed else
                 "presence" if listed else "owned")
        return self._answer("one" if len(buildings) == 1 else "multiple", near,
                            buildings, via="asn", links=links, asn=asn)


class _Tally:
    """The counts the run report shows for this step."""

    def __init__(self, n_ips: int):
        self.n_ips = n_ips
        self.by: dict = defaultdict(Counter)     # slice -> bucket -> n
        self.via: Counter = Counter()
        self.links: Counter = Counter()
        self.not_listed: Counter = Counter()
        self.tops: Counter = Counter()

    def add(self, r: dict, status: str) -> None:
        bucket = r["dc_bucket"]
        self.by["all"][bucket] += 1
        self.by[status][bucket] += 1
        self.by["watch-asn" if r["dc_watch_asn"] else "other"][bucket] += 1
        if bucket in PLACED:
            self.via[r["dc_via"]] += 1
            if r["dc_as_links"]:
                self.links[r["dc_as_links"]] += 1
        if bucket == "one":
            self.tops[r["dc_names"]] += 1
        if bucket == "not-in-peeringdb":
            self.not_listed["as-in-peeringdb" if r["dc_as_in_peeringdb"]
                            else "as-unknown-to-peeringdb"] += 1

    def stats(self, seconds: float) -> dict:
        return {"hop_ips": self.n_ips,
                "with_city": sum(self.by["all"].values()),
                "buckets": {k: dict(v) for k, v in self.by.items()},
                "via": dict(self.via), "as_links": dict(self.links),
                "not_in_peeringdb": dict(self.not_listed),
                "top_buildings": self.tops.most_common(8),
                "radius_km": settings.DC_RADIUS_KM,
                "seconds": round(seconds)}


def _city_claims(verdicts: dict, locks: dict):
    """(ip, status, city, cc, lat, lon) for every verdict that names a city
    and was not vetoed."""
    for ip, v in verdicts.items():
        if not v.located or not v.city:
            continue
        lock = locks.get(ip)
        if not lock and not (v.p or 0) > 0:
            continue
        status = f"locked-gen{lock.generation}" if lock else "verdict"
        yield (ip, status, v.city, v.country or "",
               lock.lat if lock else v.lat, lock.lon if lock else v.lon)


def place_in_datacenters(conn, verdicts: dict, locks: dict, n_ips: int,
                         table=None) -> dict:
    """Run the datacenter step for every city claim and record it."""
    started = time.monotonic()
    datacenters = Datacenters(conn)
    tally = _Tally(n_ips)
    for ip, status, city, cc, lat, lon in _city_claims(verdicts, locks):
        result = datacenters.place(ip, city, cc, lat, lon)
        tally.add(result, status)
        if table is not None:
            table.record_datacenter(ip, result)
    out = tally.stats(time.monotonic() - started)
    counts = out["buckets"].get("all", {})
    log(f"    datacenters: {out['with_city']:,} city claims -> "
        + " · ".join(f"{b} {counts.get(b, 0):,}" for b in BUCKETS)
        + f" ({out['seconds']}s)")
    return out


def report_lines(s: dict) -> list[str]:
    """The datacenter block of the run report."""
    lines = []
    n, with_city = s["hop_ips"], s["with_city"]
    counts = s["buckets"].get("all", {})
    placed = sum(counts.get(b, 0) for b in PLACED)
    lines.append(text.kv("hop IPs with a city",
                         f"{with_city:,} of {n:,}  ({text.pct(with_city, n)})"))
    lines.append(text.kv("in a building",
                         f"{placed:,}  ({text.pct(placed, with_city)} of city "
                         f"IPs · {text.pct(placed, n)} of all hop IPs)"))
    lines.append("")
    slices = ["all", *(k for k in (*STATUSES, "other", "watch-asn")
                       if k in s["buckets"])]
    size = {k: sum(s["buckets"][k].values()) for k in slices}
    rows = [[b] + [text.pct(s["buckets"][k].get(b, 0), size[k]) for k in slices]
            for b in BUCKETS]
    rows.append(["(n)"] + [f"{size[k]:,}" for k in slices])
    lines.append(text.table(rows, headers=("bucket", *slices)))
    lines.append("")

    def joined(counter: dict) -> str:
        return " · ".join(f"{k} {v:,}" for k, v in
                          sorted(counter.items(), key=lambda kv: -kv[1]))

    lines.append(text.kv("placed via", joined(s["via"])))
    lines.append(text.kv("  AS links", joined(s["as_links"])))
    lines.append(text.kv("not-in-peeringdb", joined(s["not_in_peeringdb"])))
    for name, k in s["top_buildings"][:5]:
        lines.append(text.kv("  top (one)", f"{name}  ×{k:,}"))
    lines.append(text.kv("radius", f"{s['radius_km']:.0f} km · {s['seconds']}s"))
    return lines
