"""The path-union graph: every trace overlaid on every other.

Node = hop IP; edge = consecutive answered hops of a traceroute. Two
disjoint traces are two path components; a shared IP identifies vertices
and the components merge. Node rows carry appearance counts and distinct-
probe counts, edge rows the RTT-delta DISTRIBUTION (p10/median/p90) —
stored per the plan, but NEVER used as a hop-to-hop distance veto (v1
measured that veto firing against true cities 25.4% of the time and
deleted it; the probe-centered disk is the sound physics).

The batch build is v1's machinery unchanged: dcgeo-parse `edges` derives
the TSVs, dcgeo/store/graph.py loads the node/edge tables. Lock rules
ignore graph DISTANCE entirely for now — a later worklist may prefer hops
adjacent to locks as an efficiency tactic, never as evidence (deep
traversal / triangulation stay falsified).

`merge_live` is what v1 never had: a live trace from the house enters the
SAME store — nodes/edges upserted, and the house disk (KM_PER_MS x rtt
around the configured vantage) lands on the node row when it is tighter
than anything Atlas measured. Two mutually impossible disks from distinct
vantages flip anycast_suspect, exactly like Phase R's detector.
"""
from __future__ import annotations

import time

from dcgeo.report.text import haversine_km
from dcgeo.store import graph as v1graph

from . import config

HOUSE_PROBE_ID = 0          # prb_id 0 never occurs in Atlas dumps


def build(conn, dump, limit: int = 0) -> dict:
    """Derive + load the dump's path-union graph (v1 tables). Returns the
    v1 stats dict {nodes, edges, skeleton, seconds}."""
    return v1graph.derive(conn, dump, limit)


def components(conn, cap: int = 2_000_000) -> dict:
    """Connected components of the edge table (union-find), the "overlapping
    traces merge" statistic for the report. Skipped (cap) on huge graphs —
    it is a descriptive number, not an input to any lock rule."""
    n_edges = conn.execute("SELECT COUNT(*) c FROM edge").fetchone()["c"]
    if n_edges == 0 or n_edges > cap:
        return {"components": None, "skipped": n_edges > cap}
    parent: dict[str, str] = {}

    def find(x):
        r = x
        while parent.get(r, r) != r:
            r = parent[r]
        while parent.get(x, x) != x:
            parent[x], x = r, parent[x]
        return r

    for r in conn.execute("SELECT ip_a, ip_b FROM edge"):
        a, b = find(r["ip_a"]), find(r["ip_b"])
        if a != b:
            parent[a] = b
    roots = set()
    for r in conn.execute("SELECT ip_a AS ip FROM edge UNION SELECT ip_b FROM edge"):
        roots.add(find(r["ip"]))
    return {"components": len(roots), "skipped": False}


def merge_live(conn, hops: list[dict]) -> dict:
    """Fold one live trace into the store. hops: [{ip, rtt_ms}] in TTL
    order, public IPs only (ip None for silent hops — they break edges,
    same as the batch derivation's responding-hops rule).

    Per node: appearances +1, and the HOUSE DISK if tighter than the stored
    one. A stored disk that cannot intersect the house disk flips
    anycast_suspect (mutually impossible physics from distinct vantages).
    Per edge: n_traces +1; a first-sighting edge stores the observed delta
    as its 1-sample distribution (the neighbor gate's graceful-degrade
    case). Running distributions across live traces are monitor-era work.
    """
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    stats = {"nodes_new": 0, "nodes_seen": 0, "edges_new": 0,
             "edges_seen": 0, "disks_tightened": 0, "anycast_flagged": 0}
    hlat, hlon = config.VANTAGE_LAT, config.VANTAGE_LON
    for h in hops:
        ip, rtt = h.get("ip"), h.get("rtt_ms")
        if not ip:
            continue
        row = conn.execute(
            "SELECT disk_radius_km, disk_lat, disk_lon, anycast_suspect "
            "FROM node WHERE ip=?", (ip,)).fetchone()
        radius = (config.KM_PER_MS * rtt) if rtt else None
        if row is None:
            stats["nodes_new"] += 1
            conn.execute(
                "INSERT INTO node(ip,appearances,n_probes,first_seen,last_seen,"
                "disk_radius_km,disk_lat,disk_lon) VALUES (?,1,1,?,?,?,?,?)",
                (ip, now, now, radius,
                 hlat if radius is not None else None,
                 hlon if radius is not None else None))
            continue
        stats["nodes_seen"] += 1
        sets = ["appearances=appearances+1", "last_seen=?"]
        args: list = [now]
        if radius is not None:
            old_r, old_lat = row["disk_radius_km"], row["disk_lat"]
            if (old_r is not None and old_lat is not None
                    and not row["anycast_suspect"]
                    and haversine_km((old_lat, row["disk_lon"]), (hlat, hlon))
                    > old_r + radius + 2 * config.DISK_SLACK_KM):
                sets.append("anycast_suspect=1")
                stats["anycast_flagged"] += 1
            elif old_r is None or radius < old_r:
                sets += ["disk_radius_km=?", "disk_lat=?", "disk_lon=?"]
                args += [radius, hlat, hlon]
                stats["disks_tightened"] += 1
        conn.execute(f"UPDATE node SET {', '.join(sets)} WHERE ip=?",
                     args + [ip])
    answered = [h["ip"] for h in hops if h.get("ip")]
    deltas = {}
    for h_a, h_b in zip(hops, hops[1:]):
        if h_a.get("ip") and h_b.get("ip") \
                and h_a.get("rtt_ms") is not None \
                and h_b.get("rtt_ms") is not None:
            deltas[(h_a["ip"], h_b["ip"])] = h_b["rtt_ms"] - h_a["rtt_ms"]
    for a, b in zip(answered, answered[1:]):
        if a == b:
            continue
        d = deltas.get((a, b))
        cur = conn.execute("SELECT n_traces FROM edge WHERE ip_a=? AND ip_b=?",
                           (a, b)).fetchone()
        if cur is None:
            stats["edges_new"] += 1
            conn.execute(
                "INSERT INTO edge(ip_a,ip_b,n_traces,n_probes,delta_n,"
                "delta_median,first_seen,last_seen) VALUES (?,?,1,1,?,?,?,?)",
                (a, b, 1 if d is not None else 0, d, now, now))
        else:
            stats["edges_seen"] += 1
            conn.execute(
                "UPDATE edge SET n_traces=n_traces+1, last_seen=? "
                "WHERE ip_a=? AND ip_b=?", (now, a, b))
    conn.commit()
    return stats
