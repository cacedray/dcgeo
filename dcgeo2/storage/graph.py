"""Load the path graph (edge and node tables) from the derived TSV files.

The heavy aggregation over all hop occurrences happens in the parser
(ingest/context_files.py); this module keeps the public IPs, writes the two
tables and adds what only the database knows: the current PTR name, whether
both ends of an edge share a BGP origin, and the skeleton flag.
"""
from __future__ import annotations

import time

from ..ingest.context_files import is_public, iter_tsv
from ..text import log
from .database import prefix_containing

BATCH = 20000

INSERT_NODE = ("INSERT INTO node(ip,appearances,n_probes,n_days,first_seen,"
               "last_seen) VALUES (?,?,?,?,?,?)")
INSERT_EDGE = ("INSERT INTO edge(ip_a,ip_b,n_traces,n_probes,n_days,delta_n,"
               "delta_p10,delta_median,delta_p90,min_hop_gap,mpls_share,"
               "spans_gap_run,same_origin_asn,first_seen,last_seen) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")


def load(conn, edges_tsv, nodes_tsv, days: list[str],
         occurrence_files=()) -> dict:
    """Replace the edge and node tables with the content of the TSVs.
    `days` maps the TSVs' input-file index to a date."""
    started = time.monotonic()
    conn.execute("DELETE FROM edge")
    conn.execute("DELETE FROM node")

    def day(index: str) -> str:
        try:
            return days[int(index)]
        except (ValueError, IndexError):
            return days[0] if days else ""

    # ip appearances n_probes n_files file_first file_last
    public_ips: set[str] = set()
    rows = []
    for f in iter_tsv(nodes_tsv):
        if not is_public(f[0]):
            continue
        public_ips.add(f[0])
        rows.append((f[0], int(f[1]), int(f[2]), int(f[3]), day(f[4]), day(f[5])))
    for i in range(0, len(rows), BATCH):
        conn.executemany(INSERT_NODE, rows[i:i + BATCH])
    n_nodes = len(rows)

    n_corrected = (_apply_occurrence_corrections(conn, occurrence_files)
                   if occurrence_files else 0)

    origin = _origin_asns(conn, sorted(public_ips))

    # ip_a ip_b n_traces n_probes n_files file_first file_last delta_n
    # delta_p10 delta_median delta_p90 min_hop_gap mpls_share gap_share
    n_edges = 0
    batch = []
    for f in iter_tsv(edges_tsv):
        if f[0] not in public_ips or f[1] not in public_ips:
            continue
        origin_a, origin_b = origin.get(f[0]), origin.get(f[1])
        same_origin = (int(origin_a == origin_b)
                       if origin_a and origin_b else None)
        batch.append((
            f[0], f[1], int(f[2]), int(f[3]), int(f[4]), int(f[7]),
            float(f[8]) if f[8] else None,
            float(f[9]) if f[9] else None,
            float(f[10]) if f[10] else None,
            int(f[11]), float(f[12]), float(f[13]), same_origin,
            day(f[5]), day(f[6])))
        if len(batch) >= BATCH:
            conn.executemany(INSERT_EDGE, batch)
            n_edges += len(batch)
            batch = []
    if batch:
        conn.executemany(INSERT_EDGE, batch)
        n_edges += len(batch)

    conn.execute("UPDATE node SET ptr_current = ("
                 "SELECT hostname FROM observation o WHERE o.ip = node.ip)")
    n_skeleton = _mark_skeleton(conn)
    conn.commit()
    stats = {"nodes": n_nodes, "edges": n_edges, "skeleton": n_skeleton,
             "occurrence_fixed_nodes": n_corrected,
             "seconds": round(time.monotonic() - started)}
    log(f"    path graph: {n_edges:,} edges · {n_nodes:,} nodes · "
        f"{n_skeleton:,} skeleton ({stats['seconds']}s)")
    return stats


def _origin_asns(conn, ips) -> dict:
    """ip -> BGP origin ASN (or None); empty when no BGP table is loaded."""
    if not conn.execute("SELECT COUNT(*) c FROM prefix_origin").fetchone()["c"]:
        return {}
    out = {}
    for ip in ips:
        row = prefix_containing(conn, "prefix_origin", ip)
        out[ip] = row["origin"] if row else None
    return out


def _apply_occurrence_corrections(conn, occurrence_files) -> int:
    """Make node.appearances count measurements for sources that write more
    than one context row per measurement (M-Lab writes one trace per link).
    Each file holds (ip, measurements - rows) per converter chunk."""
    conn.execute("DROP TABLE IF EXISTS _occ")
    conn.execute("CREATE TEMP TABLE _occ (ip TEXT, d INTEGER)")
    for path in occurrence_files:
        batch = []
        for f in iter_tsv(path):
            batch.append((f[0], int(f[1])))
            if len(batch) >= BATCH:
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
    bad = conn.execute(
        "SELECT COUNT(*) c FROM node WHERE appearances < 1").fetchone()["c"]
    conn.execute("DROP TABLE _occ")
    conn.execute("DROP TABLE _occ_sum")
    if bad:
        raise SystemExit(f"occurrence correction left {bad:,} nodes with "
                         f"appearances < 1: the occurrence file does not "
                         f"match its context file")
    return n


def _mark_skeleton(conn) -> int:
    """Flag nodes in the top decile of both appearances and degree."""
    row = conn.execute(
        "SELECT appearances FROM node ORDER BY appearances "
        "LIMIT 1 OFFSET (SELECT CAST(COUNT(*) * 0.9 AS INT) FROM node)"
    ).fetchone()
    appearances_p90 = row["appearances"] if row else 0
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
    degree_p90 = row["d"] if row else 0
    conn.execute(
        "UPDATE node SET is_skeleton = 1 WHERE appearances >= ? AND ip IN "
        "(SELECT ip FROM _degree WHERE d >= ?)", (appearances_p90, degree_p90))
    conn.execute("DROP TABLE IF EXISTS _degree")
    return conn.execute(
        "SELECT COUNT(*) c FROM node WHERE is_skeleton=1").fetchone()["c"]
