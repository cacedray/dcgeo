"""The whole-dump batch scorer: context files in, verdicts out (M3).

`locate_trace` grew up: instead of one live traceroute, this scores every
observed IP of a dump in two passes.

PASS 1 — anchors. Every unique public hop IP is scored independently
(ixp + dns + rules, disk-constrained when Phase R ran). Verdicts with a
city are ANCHOR-ELIGIBLE at a chosen probability threshold. Anchors are
always rDNS/IXP-grade — the first-generation rule: inherited verdicts are
output, never input, so a neighbor verdict can never anchor another
(per-generation accuracy decays ×~0.83 and would self-confirm).

PASS 2 — from_neighbor, off the ADJACENCY STORE. The findings falsified
triangulation and fixed the operating point: adjacent anchor, tight delta,
SINGLE distinct anchor city → 60.4% within 40 km. Consumers were promised
one-hop questions answered by GROUP BY over edges (§2b), and that is
literally what happens here: the edge table already holds each pair's
SIGNED delta distribution, so the gate reads |delta_median| ≤ 1 ms — for
n ≥ 5 that is the distribution gate the plan demands, for tiny n the
median degrades gracefully to the observed delta. No re-walk of 144M rows.

An IP adjacent to ≥ 2 DISTINCT anchor cities gets the AMBIGUITY flag
instead of a verdict candidate (weight 0): reachable-from-everywhere is
what backbone/anycast routers look like — a negative feature, and the
published suspect list. distinct_anchor_cities lands on the node row.

Output: verdicts kept in memory for grading + a verdicts file (one row per
IP; per-occurrence views come from joining the context file / node
appearances) + node-table verdict columns for the monitor.
"""
from __future__ import annotations

import gzip
import sys
import time
from collections import defaultdict
from pathlib import Path

from ..core import config
from ..hostname.gazetteer import norm
from ..learn import calibrate
from ..store import db as dbm
from . import scoring, signals
from .verdict import city_coords, node_disk

VERDICT_COLS = ("ip", "kind", "city", "country", "lat", "lon", "p", "p_cal",
                "granularity", "sources", "ambiguous", "n_anchor_cities")


def _slim(v: dict) -> dict:
    """The grading-relevant projection of a fused verdict."""
    return {
        "city": v.get("city") or "",
        "country": v.get("country") or "",
        "lat": v.get("lat"),
        "lon": v.get("lon"),
        "p": v.get("probability", 0.0),
        "granularity": v.get("granularity", "city"),
        "sources": tuple(v.get("sources", ())),
        "located": v.get("located", False),
    }


def pass1(conn, ips, host_by_ip, use_disks: bool = True,
          log_every: int = 200_000) -> dict:
    """{ip: slim verdict} for every IP with at least one signal."""
    out = {}
    t0 = time.monotonic()
    for i, ip in enumerate(ips):
        if log_every and i and i % log_every == 0:
            print(f"    pass1 {i:,}/{len(ips):,}", file=sys.stderr)
        cands = signals.from_ixp(conn, ip) \
            + signals.from_dns(conn, host_by_ip.get(ip))
        disk = node_disk(conn, ip) if use_disks else None
        if use_disks:
            cands += signals.from_disk(conn, ip)
        if not cands:
            continue
        v = scoring.fuse(cands, disk=disk)
        if v["located"]:
            out[ip] = _slim(v)
    print(f"    pass1: {len(out):,}/{len(ips):,} IPs located "
          f"({time.monotonic() - t0:,.0f}s)", file=sys.stderr)
    return out


ANCHOR_SOURCES = {"ixp", "dns_city", "dns_airport", "dns_airport_other",
                  "dns_clli", "dns_locode", "dns_metro", "dns_region",
                  "operator_rule"}


def anchor_set(verdicts: dict, min_prob: float) -> dict:
    """{ip: (city_key, city, cc)} — the anchor tier at a threshold. Signal
    verdicts only (rDNS/IXP-grade), city-bearing, at/above min_prob."""
    out = {}
    for ip, v in verdicts.items():
        if not v["city"] or v["p"] < min_prob:
            continue
        if not (set(v["sources"]) & ANCHOR_SOURCES):
            continue
        out[ip] = ((norm(v["city"]), v["country"]), v["city"], v["country"])
    return out


def neighbor_pass(conn, anchors: dict, delta_ms: float | None = None) -> dict:
    """Walk the edge table once; for every non-anchor IP adjacent to an
    anchor, accumulate (anchor city, |delta_median|, n). Returns
    {ip: {"cities": {city_key: (city, cc, best_delta, n_obs)},
          "n_cities_any": int}}."""
    budget = config.NEIGHBOR_DELTA_MS if delta_ms is None else delta_ms
    acc: dict = defaultdict(lambda: {"cities": {}, "any": set()})
    n_edges = 0
    for r in conn.execute(
            "SELECT ip_a, ip_b, delta_median, delta_n, n_traces FROM edge"):
        n_edges += 1
        for u, a in ((r["ip_b"], r["ip_a"]), (r["ip_a"], r["ip_b"])):
            an = anchors.get(a)
            if an is None or u in anchors:
                continue
            key, city, cc = an
            slot = acc[u]
            slot["any"].add(key)
            med = r["delta_median"]
            if med is None or abs(med) > budget:
                continue
            cur = slot["cities"].get(key)
            n_obs = r["delta_n"] or r["n_traces"]
            if cur is None or abs(med) < cur[2]:
                slot["cities"][key] = (city, cc, abs(med),
                                       (cur[3] if cur else 0) + n_obs)
            else:
                slot["cities"][key] = (cur[0], cur[1], cur[2],
                                       cur[3] + n_obs)
    return {ip: {"cities": s["cities"], "n_cities_any": len(s["any"])}
            for ip, s in acc.items()}


def apply_neighbors(conn, verdicts: dict, neigh: dict, host_by_ip,
                    use_disks: bool = True) -> dict:
    """Fuse the neighbor tier into the verdict map (in place) per the M3
    gates. Returns stats. Ambiguous IPs (>= 2 distinct adjacent anchor
    cities) are flagged, never located by neighbors."""
    stats = {"neighbor_only": 0, "neighbor_fused": 0, "ambiguous": 0}
    t0 = time.monotonic()
    for ip, info in neigh.items():
        if info["n_cities_any"] >= 2:
            v = verdicts.get(ip)
            if v is not None:
                v["ambiguous"] = info["n_cities_any"]
            else:
                verdicts[ip] = {"city": "", "country": "", "lat": None,
                                "lon": None, "p": 0.0, "granularity": "",
                                "sources": (), "located": False,
                                "ambiguous": info["n_cities_any"]}
            stats["ambiguous"] += 1
            continue
        if len(info["cities"]) != 1:
            continue
        (city, cc, delta, n_obs), = info["cities"].values()
        coord = city_coords(conn, city, cc)
        ncand = signals.neighbor_candidate(
            city, cc, coord[0] if coord else None,
            coord[1] if coord else None, delta, n_obs)
        # Phase R consistency gate: the inherited city must fit the IP's
        # own probe disk (when one exists)
        disk = node_disk(conn, ip) if use_disks else None
        if disk is not None and coord is not None:
            from ..report.text import haversine_km
            if haversine_km((disk[0], disk[1]), coord) > \
                    disk[2] + config.DISK_SLACK_KM:
                continue
        old = verdicts.get(ip)
        if old is None:
            v = scoring.fuse([ncand], disk=disk)
            nv = _slim(v)
            nv["n_anchor_cities"] = 1
            verdicts[ip] = nv
            stats["neighbor_only"] += 1
        else:
            cands = signals.from_ixp(conn, ip) \
                + signals.from_dns(conn, host_by_ip.get(ip))
            if use_disks:
                cands += signals.from_disk(conn, ip)
            v = scoring.fuse(cands + [ncand], disk=disk)
            nv = _slim(v)
            nv["n_anchor_cities"] = 1
            verdicts[ip] = nv
            stats["neighbor_fused"] += 1
    print(f"    neighbor tier: +{stats['neighbor_only']:,} newly located, "
          f"{stats['neighbor_fused']:,} refused, {stats['ambiguous']:,} "
          f"ambiguous/backbone ({time.monotonic() - t0:,.0f}s)",
          file=sys.stderr)
    return stats


def score_dump(conn, ips, host_by_ip, anchor_min_prob: float = 0.0,
               use_disks: bool = True, with_neighbors: bool = True) -> tuple[dict, dict]:
    """The full two-pass batch score. Returns (verdicts, stats)."""
    verdicts = pass1(conn, ips, host_by_ip, use_disks=use_disks)
    stats = {"pass1_located": len(verdicts),
             "anchor_min_prob": anchor_min_prob}
    if with_neighbors:
        anchors = anchor_set(verdicts, anchor_min_prob)
        stats["anchors"] = len(anchors)
        neigh = neighbor_pass(conn, anchors)
        stats.update(apply_neighbors(conn, verdicts, neigh, host_by_ip,
                                     use_disks=use_disks))
    stats["located"] = sum(1 for v in verdicts.values() if v["located"])
    return verdicts, stats


def calibrated(conn, verdicts: dict) -> None:
    """Attach p_cal to every verdict from the stored isotonic map (no-op
    when none is fitted)."""
    curve = calibrate.load(conn)
    if not curve:
        return
    for v in verdicts.values():
        v["p_cal"] = round(calibrate.apply_map(curve, v["p"]), 3)


def update_nodes(conn, verdicts: dict, neigh_counts: dict | None = None) -> None:
    """Write verdict columns onto node rows (the monitor's substrate)."""
    batch = []
    for ip, v in verdicts.items():
        batch.append((v["city"] or None, v["country"] or None,
                      v["p"], "+".join(v["sources"]),
                      v.get("ambiguous") or (neigh_counts or {}).get(ip),
                      ip))
        if len(batch) >= 20000:
            conn.executemany(
                "UPDATE node SET verdict_city=?, verdict_cc=?, verdict_p=?, "
                "verdict_sources=?, distinct_anchor_cities=? WHERE ip=?",
                batch)
            batch = []
    if batch:
        conn.executemany(
            "UPDATE node SET verdict_city=?, verdict_cc=?, verdict_p=?, "
            "verdict_sources=?, distinct_anchor_cities=? WHERE ip=?", batch)
    conn.commit()


def write_verdicts(path: Path, verdicts: dict, dst_verdicts: dict | None = None) -> Path:
    """The verdicts file (§2): one row per IP, TSV.gz, sorted — plus
    destination rows when M7 ran."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", newline="\n") as w:
        w.write("#dcgeo-verdicts v1\t" + "\t".join(VERDICT_COLS) + "\n")
        def rows(vmap, kind):
            for ip in sorted(vmap):
                v = vmap[ip]
                yield (ip, kind, v["city"], v["country"],
                       "" if v["lat"] is None else f"{v['lat']:.4f}",
                       "" if v["lon"] is None else f"{v['lon']:.4f}",
                       f"{v['p']:.3f}",
                       "" if v.get("p_cal") is None else f"{v['p_cal']:.3f}",
                       v["granularity"], "+".join(v["sources"]),
                       str(v.get("ambiguous") or 0),
                       str(v.get("n_anchor_cities") or 0))
        for row in rows(verdicts, "hop"):
            w.write("\t".join(row) + "\n")
        if dst_verdicts:
            for row in rows(dst_verdicts, "dst"):
                w.write("\t".join(row) + "\n")
    return path
