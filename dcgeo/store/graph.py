"""The adjacency store: context files -> edge/node tables (REWRITE_PLAN §2b).

The graph is the DATA MODEL, explicitly not a graph database: every
consumer is a GROUP BY over edges plus relational joins, deep traversal is
banned by our own findings (first-generation-only inheritance; metro
triangulation falsified). Both tables are DERIVED — rebuildable from
context files, never the source of truth — and the daily upsert of exactly
these two tables is the future monitor's whole increment.

Division of labor: the compiled helper (dcgeo-parse `edges` mode) does the
143M-row aggregation and writes deterministic TSVs; this module filters to
public IPs, loads SQLite, and joins in what only the state DB knows:

    node.ptr_current       from the observation table (+ ptr_changed_at)
    edge.same_origin_asn   both endpoints' BGP origin (prefix_origin LPM)
    node.is_skeleton       high recurrence x degree (top-decile both)
    first/last_seen        the input files' dump dates

Disk columns (disk_*, anycast_suspect) are filled by
prerun/build_probe_disks.py, distinct_anchor_cities by the lock loop —
scoring output, not structure.

`merge_live` is what the batch path never had: a live trace from the house
enters the SAME store — nodes/edges upserted, and the house disk
(KM_PER_MS x rtt around the configured vantage) lands on the node row when
it is tighter than anything Atlas measured. Two mutually impossible disks
from distinct vantages flip anycast_suspect.
"""
from __future__ import annotations

import hashlib
import sys
import time

from ..core import config
from ..collect import atlas
from ..core.text import haversine_km
from . import db as dbm

_CHUNK = 20000


def _origin_map(conn, ips) -> dict:
    """{ip: origin asn or None} via prefix_origin LPM, one lookup per IP."""
    have_table = conn.execute(
        "SELECT COUNT(*) c FROM prefix_origin").fetchone()["c"]
    if not have_table:
        return {}
    out = {}
    for ip in ips:
        row = dbm.lpm_exact(conn, "prefix_origin", ip)
        out[ip] = row["origin"] if row else None
    return out


def _apply_occurrences(conn, occ_tsvs) -> int:
    """Make node.appearances count MEASUREMENTS for sources whose context
    rows are not one per occurrence. M-Lab writes one 2-hop trace per
    tracelb link, so a mid-path router gets 2+ rows from ONE test; its
    occurrence file carries (ip, tests - rows) per converter chunk, summed
    here and added to the row count the edges pass produced. Must run
    before the skeleton flag, which ranks by appearances."""
    conn.execute("DROP TABLE IF EXISTS _occ")
    conn.execute("CREATE TEMP TABLE _occ (ip TEXT, d INTEGER)")
    for occ in occ_tsvs:
        batch = []
        for f in atlas.iter_graph_tsv(occ):
            batch.append((f[0], int(f[1])))
            if len(batch) >= _CHUNK:
                conn.executemany("INSERT INTO _occ VALUES (?,?)", batch)
                batch = []
        if batch:
            conn.executemany("INSERT INTO _occ VALUES (?,?)", batch)
    conn.execute("DROP TABLE IF EXISTS _occ_sum")
    conn.execute("CREATE TEMP TABLE _occ_sum AS "
                 "SELECT ip, SUM(d) AS d FROM _occ GROUP BY ip")
    conn.execute("CREATE INDEX _occ_sum_ip ON _occ_sum(ip)")
    n = conn.execute(
        "UPDATE node SET appearances = appearances + "
        "(SELECT d FROM _occ_sum s WHERE s.ip = node.ip) "
        "WHERE ip IN (SELECT ip FROM _occ_sum)").rowcount
    bad = conn.execute("SELECT COUNT(*) c FROM node "
                       "WHERE appearances < 1").fetchone()["c"]
    conn.execute("DROP TABLE _occ")
    conn.execute("DROP TABLE _occ_sum")
    if bad:
        raise SystemExit(f"occurrence correction left {bad:,} nodes with "
                         f"appearances < 1 — occurrence file out of step "
                         f"with its context part")
    return n


def load(conn, edges_tsv, nodes_tsv, day_tags: list[str],
         occ_tsvs=()) -> dict:
    """(Re)build the edge/node tables from derived TSVs. day_tags maps the
    TSVs' file indices to dump dates (one per context file, in order);
    occ_tsvs are the trace set's occurrence corrections. Only
    globally-routable IPs enter the store. Returns counts."""
    t0 = time.monotonic()
    conn.execute("DELETE FROM edge")
    conn.execute("DELETE FROM node")

    def day(idx: str) -> str:
        try:
            return day_tags[int(idx)]
        except (ValueError, IndexError):
            return day_tags[0] if day_tags else ""

    n_nodes = 0
    batch = []
    public_ips: set[str] = set()
    for f in atlas.iter_graph_tsv(nodes_tsv):
        # ip appearances n_probes n_files file_first file_last
        if not atlas.is_public(f[0]):
            continue
        public_ips.add(f[0])
        batch.append((f[0], int(f[1]), int(f[2]), int(f[3]),
                      day(f[4]), day(f[5])))
        if len(batch) >= _CHUNK:
            conn.executemany(
                "INSERT INTO node(ip,appearances,n_probes,n_days,"
                "first_seen,last_seen) VALUES (?,?,?,?,?,?)", batch)
            n_nodes += len(batch)
            batch = []
    if batch:
        conn.executemany(
            "INSERT INTO node(ip,appearances,n_probes,n_days,"
            "first_seen,last_seen) VALUES (?,?,?,?,?,?)", batch)
        n_nodes += len(batch)

    n_occ = _apply_occurrences(conn, occ_tsvs) if occ_tsvs else 0

    origin = _origin_map(conn, sorted(public_ips))

    n_edges = 0
    batch = []
    for f in atlas.iter_graph_tsv(edges_tsv):
        # ip_a ip_b n_traces n_probes n_files file_first file_last delta_n
        # delta_p10 delta_median delta_p90 min_hop_gap mpls_share gap_share
        if f[0] not in public_ips or f[1] not in public_ips:
            continue
        oa, ob = origin.get(f[0]), origin.get(f[1])
        same = (1 if oa == ob else 0) if (oa and ob) else None
        batch.append((
            f[0], f[1], int(f[2]), int(f[3]), int(f[4]),
            int(f[7]),
            float(f[8]) if f[8] else None,
            float(f[9]) if f[9] else None,
            float(f[10]) if f[10] else None,
            int(f[11]), float(f[12]), float(f[13]), same,
            day(f[5]), day(f[6])))
        if len(batch) >= _CHUNK:
            conn.executemany(
                "INSERT INTO edge(ip_a,ip_b,n_traces,n_probes,n_days,delta_n,"
                "delta_p10,delta_median,delta_p90,min_hop_gap,mpls_share,"
                "spans_gap_run,same_origin_asn,first_seen,last_seen) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
            n_edges += len(batch)
            batch = []
    if batch:
        conn.executemany(
            "INSERT INTO edge(ip_a,ip_b,n_traces,n_probes,n_days,delta_n,"
            "delta_p10,delta_median,delta_p90,min_hop_gap,mpls_share,"
            "spans_gap_run,same_origin_asn,first_seen,last_seen) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
        n_edges += len(batch)

    # PTR join: current hostname + change tracking (the monitor's churn
    # signal — rcode/resolved_at live on observation, M6)
    conn.execute(
        "UPDATE node SET ptr_current = ("
        "  SELECT hostname FROM observation o WHERE o.ip = node.ip)")

    # skeleton flag: top-decile appearances AND top-decile degree
    row = conn.execute(
        "SELECT appearances FROM node ORDER BY appearances "
        "LIMIT 1 OFFSET (SELECT CAST(COUNT(*) * 0.9 AS INT) FROM node)"
    ).fetchone()
    a90 = row["appearances"] if row else 0
    conn.execute("DROP TABLE IF EXISTS _degree")
    conn.execute(
        "CREATE TEMP TABLE _degree AS "
        "SELECT ip, SUM(n) AS d FROM ("
        "  SELECT ip_a AS ip, COUNT(*) AS n FROM edge GROUP BY ip_a "
        "  UNION ALL "
        "  SELECT ip_b AS ip, COUNT(*) AS n FROM edge GROUP BY ip_b"
        ") GROUP BY ip")
    row = conn.execute(
        "SELECT d FROM _degree ORDER BY d "
        "LIMIT 1 OFFSET (SELECT CAST(COUNT(*) * 0.9 AS INT) FROM _degree)"
    ).fetchone()
    d90 = row["d"] if row else 0
    conn.execute(
        "UPDATE node SET is_skeleton = 1 WHERE appearances >= ? AND ip IN "
        "(SELECT ip FROM _degree WHERE d >= ?)", (a90, d90))
    n_skel = conn.execute(
        "SELECT COUNT(*) c FROM node WHERE is_skeleton=1").fetchone()["c"]
    conn.execute("DROP TABLE IF EXISTS _degree")
    conn.commit()
    out = {"nodes": n_nodes, "edges": n_edges, "skeleton": n_skel,
           "occurrence_fixed_nodes": n_occ,
           "seconds": round(time.monotonic() - t0)}
    print(f"    adjacency store: {n_edges:,} edges · {n_nodes:,} nodes · "
          f"{n_skel:,} skeleton ({out['seconds']}s)", file=sys.stderr)
    return out


def derive(conn, dump, limit: int = 0, fresh: bool = False) -> dict:
    """context file -> TSVs -> tables, in one call (what `run` uses)."""
    ctx, meta = atlas.ensure_context(dump, limit)
    edges_tsv, nodes_tsv, _disks = atlas.ensure_graph(dump, limit,
                                                      fresh=fresh, ctx=ctx)
    from pathlib import Path

    from ..collect.dumps import name_date
    tag = name_date(Path(dump)) or meta.get("dump", "")
    return load(conn, edges_tsv, nodes_tsv, [tag])


def derive_set(conn, traces, fresh: bool = False) -> dict:
    """A trace set's parts (collect/preload.py) -> ONE adjacency store; the
    per-file columns map to each part's date."""
    edges_tsv, nodes_tsv, _disks = traces.ensure_graph(fresh=fresh)
    return load(conn, edges_tsv, nodes_tsv, traces.tags,
                occ_tsvs=traces.occ_files)


def checksum(conn) -> dict:
    """Deterministic content hash of both tables (ordered row walk) — the
    drop-and-re-derive acceptance check compares these."""
    out = {}
    for table, order in (("edge", "ip_a, ip_b"), ("node", "ip")):
        h = hashlib.sha256()
        for row in conn.execute(f"SELECT * FROM {table} ORDER BY {order}"):
            h.update(repr(tuple(row)).encode())
        out[table] = h.hexdigest()
    return out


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
