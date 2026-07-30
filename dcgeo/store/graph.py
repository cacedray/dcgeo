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

Verdict columns (verdict_city/p/sources, distinct_anchor_cities, disk_*)
are filled later by locate/trace_batch.py and ingest/probes.py — they are
scoring output, not structure.
"""
from __future__ import annotations

import hashlib
import sys
import time

from ..ingest import atlas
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


def load(conn, edges_tsv, nodes_tsv, day_tags: list[str]) -> dict:
    """(Re)build the edge/node tables from derived TSVs. day_tags maps the
    TSVs' file indices to dump dates (one per context file, in order).
    Only globally-routable IPs enter the store. Returns counts."""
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

    from ..ingest.dumps import name_date
    tag = name_date(Path(dump)) or meta.get("dump", "")
    return load(conn, edges_tsv, nodes_tsv, [tag])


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
