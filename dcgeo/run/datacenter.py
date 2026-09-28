"""From a city claim to the datacenter(s) the hop sits in — the plain cascade.

Every hop IP with a city goes through the same three questions, in order:

    1. near      which PeeringDB buildings lie within DC_RADIUS_KM of the
                 city claim? (PeeringDB files buildings under suburbs —
                 Ashburn, Slough, Secaucus — so exact city names miss about
                 a quarter.) Buildings without coordinates join by name.
    2. exchange  is the IP on an exchange's peering LAN? The near buildings
                 that house that exchange (ixfac) answer.
    3. AS        the IP's BGP origin AS (prefix_origin) -> the near
                 buildings PeeringDB lists the AS in (netfac) plus the ones
                 its PeeringDB org owns.

Buckets (`dc_bucket`):
    one               exactly one building from step 2 or 3
    multiple          2+ buildings from step 2 or 3
    not-in-peeringdb  the AS is known, the city has buildings, but PeeringDB
                      lists the AS in none of them: the datacenter exists,
                      PeeringDB just does not record it. Counts as 0 placed
                      — not a failure of city or AS.
    no-asn            the city has buildings, but the IP is on no exchange
                      LAN and in no announced prefix
    none              no PeeringDB building near the city at all

No AS is dropped. Origins on DC_WATCH_ASNS (clouds whose own server
buildings PeeringDB mostly lacks, plus the ASNs measured wrong for fac_bgp)
get dc_watch_asn = 1, so a report can show every number with and without
them.

A component: `Datacenters(conn)` builds the indexes once, `.place()`
answers one IP, `stage()` is the one pipeline call, `from_decisions()`
replays it over a stored run's decision table. The ranked facility stage
(facility.py) is untouched and keeps its own columns.
"""
from __future__ import annotations

import csv
import json
import math
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from ..core import config
from ..core import text as t
from ..core.text import haversine_km
from ..hostname.gazetteer import norm
from ..store import db as dbm
from .geometry import city_coords

BUCKETS = ("one", "multiple", "not-in-peeringdb", "no-asn", "none")
PLACED = ("one", "multiple")
STATUSES = ("locked-gen0", "locked-gen1", "verdict")
MAX_IDS = 30          # dc_fac_ids keeps the 30 busiest buildings; dc_n counts all
MAX_NAMES = 5
# the decision columns this component fills (group I of decision.COLUMNS,
# in the same order — test_engine keeps the two in step). Named here, not
# imported from decision.py: that module reaches compare/, and nothing
# that decides may (README, "Nothing that DECIDES can reach compare/").
FIELDS = ("dc_bucket", "dc_via", "dc_as_links", "dc_n_near", "dc_n",
          "dc_fac_ids", "dc_names", "dc_as_in_peeringdb", "dc_watch_asn")


class _Prefixes:
    """Longest-prefix match over a table whose `start` is the masked
    network address (prefix_origin, ixp_prefix): one dict probe per stored
    prefix length instead of an SQL range scan per IP."""

    def __init__(self, rows):
        self.by_ver: dict = {4: {}, 6: {}}
        plens: dict = {4: set(), 6: set()}
        for ver, plen, start, value in rows:
            self.by_ver[ver][(plen, bytes(start))] = value
            plens[ver].add(plen)
        self.plens = {v: sorted(s, reverse=True) for v, s in plens.items()}

    def lookup(self, ip: str):
        key, ver = dbm.ip_key(ip)
        if key is None:
            return None
        bits = len(key) * 8
        n = int.from_bytes(key, "big")
        table = self.by_ver.get(ver, {})
        for plen in self.plens.get(ver, ()):
            shift = bits - plen
            hit = table.get((plen, ((n >> shift) << shift)
                             .to_bytes(bits // 8, "big")))
            if hit is not None:
                return hit
        return None


class Datacenters:
    """The PeeringDB + BGP indexes of one DB, built once per run."""

    def __init__(self, conn, radius_km: float | None = None,
                 watch: frozenset | None = None):
        self.conn = conn
        self.radius_km = config.DC_RADIUS_KM if radius_km is None else radius_km
        self.watch = config.DC_WATCH_ASNS if watch is None else watch
        self.name: dict = {}
        self.tenants: Counter = Counter()
        self.grid: dict = defaultdict(list)       # (lat cell, lon cell) -> facs
        self.by_city: dict = defaultdict(set)     # no coordinates: (city, cc)
        org_facs: dict = defaultdict(set)
        for f in conn.execute("SELECT fac_id, name, city, country, lat, lon, "
                              "org_id FROM facility"):
            self.name[f["fac_id"]] = f["name"] or f"fac {f['fac_id']}"
            if f["org_id"] is not None:
                org_facs[f["org_id"]].add(f["fac_id"])
            if f["lat"] is not None and f["lon"] is not None:
                self.grid[(math.floor(f["lat"]), math.floor(f["lon"]))].append(
                    (f["fac_id"], f["lat"], f["lon"]))
            elif f["city"]:
                self.by_city[(norm(f["city"]),
                              (f["country"] or "").upper())].add(f["fac_id"])
        listed: dict = defaultdict(set)
        for r in conn.execute("SELECT asn, fac_id FROM netfac"):
            listed[r["asn"]].add(r["fac_id"])
            self.tenants[r["fac_id"]] += 1
        # an AS's buildings: listed presence and org ownership, kept apart
        # so every placement can say which one carried it
        self.listed = {a: frozenset(s) for a, s in listed.items()}
        self.owned = {}
        self.in_pdb = set()
        for r in conn.execute("SELECT asn, org_id FROM network"):
            self.in_pdb.add(r["asn"])
            if r["org_id"] in org_facs:
                self.owned[r["asn"]] = frozenset(org_facs[r["org_id"]])
        self.ix_facs: dict = defaultdict(set)
        for r in conn.execute("SELECT ix_id, fac_id FROM ixfac"):
            self.ix_facs[r["ix_id"]].add(r["fac_id"])
        self.ixp = _Prefixes(conn.execute(
            "SELECT version, prefixlen, start, ix_id FROM ixp_prefix "
            "WHERE ix_id IS NOT NULL"))
        self.bgp = _Prefixes(conn.execute(
            "SELECT version, prefixlen, start, origin FROM prefix_origin"))
        self._near: dict = {}

    def near(self, city: str, cc: str, lat, lon) -> frozenset:
        """fac_ids within the radius of the claim, plus coordinate-less
        buildings filed under the same city name."""
        if lat is None or lon is None:
            c = city_coords(self.conn, city, cc)
            lat, lon = c if c else (None, None)
        key = (norm(city), (cc or "").upper(),
               None if lat is None else round(lat, 4),
               None if lon is None else round(lon, 4))
        hit = self._near.get(key)
        if hit is not None:
            return hit
        out = set(self.by_city.get(key[:2], ()))
        if lat is not None:
            r = self.radius_km
            dlat = r / 111.0
            dlon = min(180.0, r / (111.32 * max(math.cos(math.radians(lat)),
                                                0.01)))
            for i in range(math.floor(lat - dlat), math.floor(lat + dlat) + 1):
                for j in range(math.floor(lon - dlon),
                               math.floor(lon + dlon) + 1):
                    for fid, flat, flon in self.grid.get(
                            (i, (j + 180) % 360 - 180), ()):
                        if haversine_km((lat, lon), (flat, flon)) <= r:
                            out.add(fid)
        hit = self._near[key] = frozenset(out)
        return hit

    def _answer(self, bucket, near, facs=(), via="", links="", asn=None):
        ids = sorted(facs, key=lambda f: (-self.tenants[f], f))
        return {
            "dc_bucket": bucket, "dc_via": via, "dc_as_links": links,
            "dc_n_near": len(near), "dc_n": len(ids),
            "dc_fac_ids": json.dumps(ids[:MAX_IDS]) if ids else "",
            "dc_names": " | ".join(self.name[f] for f in ids[:MAX_NAMES]),
            "dc_as_in_peeringdb": (None if asn is None
                                   else int(asn in self.in_pdb)),
            "dc_watch_asn": None if asn is None else int(asn in self.watch),
        }

    def place(self, ip: str, city: str, cc: str, lat=None, lon=None) -> dict:
        """One IP with a city claim -> the decision columns of group I."""
        near = self.near(city, cc, lat, lon)
        asn = self.bgp.lookup(ip)
        if not near:
            return self._answer("none", near, asn=asn)
        ix = self.ixp.lookup(ip)
        if ix is not None:
            facs = self.ix_facs.get(ix, set()) & near
            if facs:
                return self._answer("one" if len(facs) == 1 else "multiple",
                                    near, facs, via="ixp", asn=asn)
        if asn is None:
            return self._answer("no-asn", near)
        listed = self.listed.get(asn, frozenset()) & near
        owned = self.owned.get(asn, frozenset()) & near
        facs = listed | owned
        if not facs:
            return self._answer("not-in-peeringdb", near, asn=asn)
        links = ("presence+owned" if listed and owned - listed else
                 "presence" if listed else "owned")
        return self._answer("one" if len(facs) == 1 else "multiple", near,
                            facs, via="asn", links=links, asn=asn)


# ----------------------------------------------------------------------
# the counts every caller reports
# ----------------------------------------------------------------------
class _Tally:
    def __init__(self, n_ips: int):
        self.n_ips = n_ips
        self.by: dict = defaultdict(Counter)     # slice -> bucket -> n
        self.via: Counter = Counter()
        self.links: Counter = Counter()
        self.pdb: Counter = Counter()             # not-in-peeringdb split
        self.tops: Counter = Counter()

    def add(self, r: dict, status: str) -> None:
        b = r["dc_bucket"]
        self.by["all"][b] += 1
        self.by[status][b] += 1
        w = r["dc_watch_asn"]
        self.by["watch-asn" if w else "other"][b] += 1
        if b in PLACED:
            self.via[r["dc_via"]] += 1
            if r["dc_as_links"]:
                self.links[r["dc_as_links"]] += 1
        if b == "one":
            self.tops[r["dc_names"]] += 1
        if b == "not-in-peeringdb":
            self.pdb["as-in-peeringdb" if r["dc_as_in_peeringdb"]
                     else "as-unknown-to-peeringdb"] += 1

    def stats(self, seconds: float) -> dict:
        return {"hop_ips": self.n_ips,
                "with_city": sum(self.by["all"].values()),
                "buckets": {k: dict(v) for k, v in self.by.items()},
                "via": dict(self.via), "as_links": dict(self.links),
                "not_in_peeringdb": dict(self.pdb),
                "top_buildings": self.tops.most_common(8),
                "radius_km": config.DC_RADIUS_KM,
                "seconds": round(seconds)}


def _claims(verdicts: dict, locks: dict):
    """(ip, status, city, cc, lat, lon) for every IP whose verdict names a
    city — the same rows decision group F gives a city."""
    for ip, v in verdicts.items():
        if not v.get("located") or not v.get("city"):
            continue
        L = locks.get(ip)
        if not L and not (v.get("p") or 0) > 0:
            continue                               # vetoed
        status = f"locked-gen{L['generation']}" if L else "verdict"
        yield (ip, status, v["city"], v.get("country") or "",
               L["lat"] if L else v.get("lat"), L["lon"] if L else v.get("lon"))


def stage(conn, verdicts: dict, locks: dict, n_ips: int,
          table=None) -> dict:
    """The pipeline call: place every city claim, record group I."""
    t0 = time.monotonic()
    dc = Datacenters(conn)
    tally = _Tally(n_ips)
    for ip, status, city, cc, lat, lon in _claims(verdicts, locks):
        r = dc.place(ip, city, cc, lat, lon)
        tally.add(r, status)
        if table is not None:
            table.datacenter(ip, r)
    out = tally.stats(time.monotonic() - t0)
    a = out["buckets"].get("all", {})
    print(f"    datacenters: {out['with_city']:,} city claims -> "
          + " · ".join(f"{b} {a.get(b, 0):,}" for b in BUCKETS)
          + f" ({out['seconds']}s)", file=sys.stderr, flush=True)
    return out


def from_decisions(conn, run_id: str, csv_path: Path | None = None) -> dict:
    """Replay the cascade over a STORED run (its decision table), without
    re-running the pipeline. Writes <run>.datacenters.csv beside the run's
    other files; the run DB is only read."""
    t0 = time.monotonic()
    dc = Datacenters(conn)
    n_ips = conn.execute("SELECT COUNT(*) FROM decision WHERE run_id=?",
                         (run_id,)).fetchone()[0]
    tally = _Tally(n_ips)
    csv_path = csv_path or (config.RUNS / run_id / f"{run_id}.datacenters.csv")
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    cols = FIELDS
    ranker = Counter()
    q = ",".join("?" * len(STATUSES))
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["ip", "status", "city", "cc", "lat", "lon", *cols])
        for r in conn.execute(
                f"SELECT ip, status, city, cc, lat, lon, fac_certain, "
                f"fac_top1_id FROM decision WHERE run_id=? AND city!='' "
                f"AND status IN ({q}) ORDER BY ip", (run_id, *STATUSES)):
            d = dc.place(r["ip"], r["city"], r["cc"], r["lat"], r["lon"])
            tally.add(d, r["status"])
            w.writerow([r["ip"], r["status"], r["city"], r["cc"],
                        "" if r["lat"] is None else r["lat"],
                        "" if r["lon"] is None else r["lon"],
                        *("" if d[c] is None else d[c] for c in cols)])
            # cross-check against the ranked stage's CERTAIN pins (hostname
            # brand / exchange evidence): does the cascade reach them?
            if r["fac_certain"] == 1:
                ids = json.loads(d["dc_fac_ids"]) if d["dc_fac_ids"] else []
                ranker["certain"] += 1
                ranker[d["dc_bucket"]] += 1
                if d["dc_bucket"] == "one" and ids == [r["fac_top1_id"]]:
                    ranker["one-same"] += 1
                elif d["dc_bucket"] == "multiple" and r["fac_top1_id"] in ids:
                    ranker["multiple-contains"] += 1
    out = tally.stats(time.monotonic() - t0)
    out["run_id"] = run_id
    out["csv"] = str(csv_path)
    out["vs_ranker_certain"] = dict(ranker)
    return out


def render(s: dict) -> list[str]:
    """The report block: coverage first, then what the city claims became."""
    L = []
    n, wc = s["hop_ips"], s["with_city"]
    a = s["buckets"].get("all", {})
    placed = sum(a.get(b, 0) for b in PLACED)
    L.append(t.kv("hop IPs with a city", f"{wc:,} of {n:,}  ({t.pct(wc, n)})"))
    L.append(t.kv("in a building", f"{placed:,}  ({t.pct(placed, wc)} of city "
                  f"IPs · {t.pct(placed, n)} of all hop IPs)"))
    L.append("")
    slices = ["all", *(k for k in (*STATUSES, "other", "watch-asn")
                       if k in s["buckets"])]
    size = {k: sum(s["buckets"][k].values()) for k in slices}
    rows = [[b] + [t.pct(s["buckets"][k].get(b, 0), size[k]) for k in slices]
            for b in BUCKETS]
    rows.append(["(n)"] + [f"{size[k]:,}" for k in slices])
    L.append(t.table(rows, headers=("bucket", *slices)))
    L.append("")
    L.append(t.kv("placed via", " · ".join(f"{k} {v:,}" for k, v in
                                           sorted(s["via"].items(),
                                                  key=lambda kv: -kv[1]))))
    L.append(t.kv("  AS links", " · ".join(f"{k} {v:,}" for k, v in
                                           sorted(s["as_links"].items(),
                                                  key=lambda kv: -kv[1]))))
    L.append(t.kv("not-in-peeringdb", " · ".join(
        f"{k} {v:,}" for k, v in sorted(s["not_in_peeringdb"].items(),
                                        key=lambda kv: -kv[1]))))
    vr = s.get("vs_ranker_certain")
    if vr and vr.get("certain"):
        L.append(t.kv("vs ranker 'certain'",
                      f"{vr['certain']:,} pins -> one+same "
                      f"{vr.get('one-same', 0):,} · multiple incl. "
                      f"{vr.get('multiple-contains', 0):,} · "
                      + " · ".join(f"{b} {vr.get(b, 0):,}" for b in BUCKETS)))
    for name, k in s["top_buildings"][:5]:
        L.append(t.kv("  top (one)", f"{name}  ×{k:,}"))
    L.append(t.kv("radius", f"{s['radius_km']:.0f} km · {s['seconds']}s"))
    return L

