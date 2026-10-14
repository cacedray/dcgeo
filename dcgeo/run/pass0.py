"""Pass 0 — instruments on every hop, NO cities.

What exists after pass 0, per hop occurrence (grouped per probe — the
semantic unit is one probe's day, not one unique IP):

    * the probe's coordinates and the PATH DISK: 100 km/ms x this probe's
      min RTT around THIS probe — computed for every IP the dump RTT'd,
      whether or not any earlier census knew it (v1's Phase R only disked
      IPs already in the Atlas node table);
    * the PTR string, resolved with status (v1's zdns machinery + cache);
    * the IXP LPM hit as a CANDIDATE (ix_name, suggested city, prefix) —
      prior 0.90, not a place fact; pass 1 makes it survive the disk;
    * the BGP origin ASN — parked for the facility stage (facility.rank
      does its own LPM);
    * the path-union graph (graph.py): appearance counts, edge deltas.

What is deliberately NOT here: v1's truth-based probe screen. v2 lets no
IPinfo byte in before grading, so probes are trusted net of the ANYCAST
physics check (two tightest disks from distinct probes that cannot
intersect flag the IP, and suspects never constrain anything). The report
says so. The Trust-But-Verify screen can return as a post-grading audit.
"""
from __future__ import annotations

import sys

from ..hostname import tokenize
from ..prerun import build_probe_disks
from ..collect.ptr import resolve_cached
from .geometry import node_disk
from ..store import db as dbm, graph


def _log(msg):
    print(msg, file=sys.stderr, flush=True)


def build(conn, traces, probes_path=None) -> dict:
    """Instruments for a whole trace set (collect/preload.py): its context
    parts -> ONE path-union graph -> per-node disks (Atlas probes plus each
    source's own vantages, all trusted net of anycast).
    Returns {graph:…, probes:…, context:…}."""
    gstats = graph.derive_set(conn, traces)
    _e, _n, disks_tsv = traces.ensure_graph()
    pstats = build_probe_disks.build(conn, disks_tsv, truth_map=None,
                                     probes_path=probes_path,
                                     vantages=traces.vantages)
    if not pstats.get("probes"):
        _log("    WARNING: no probe coordinates — v2 locks REQUIRE the "
             "path disk; nothing will lock (fetch probes)")
    return {"context": traces.meta, "graph": gstats, "probes": pstats}


def resolve(conn, ips, stem: str, limit: int, fresh: bool):
    """Reverse-DNS with the status-carrying cache (collect/ptr.py).
    Returns (host_by_ip, status_by_ip, stats, note)."""
    return resolve_cached(conn, ips, stem, limit, fresh)


def instruments(conn, ip: str, hostname: str | None = None) -> dict:
    """The pass-0 view of one IP, for `find` and debugging: what the
    instruments say BEFORE any city is argued about."""
    out: dict = {"ip": ip, "hostname": hostname}
    row = conn.execute(
        "SELECT appearances, n_probes, disk_radius_km, disk_lat, disk_lon, "
        "anycast_suspect FROM node WHERE ip=?", (ip,)).fetchone()
    if row:
        out["appearances"] = row["appearances"]
        out["n_probes"] = row["n_probes"]
        out["anycast_suspect"] = bool(row["anycast_suspect"])
    out["disk"] = node_disk(conn, ip)
    ixp = dbm.lpm(conn, "ixp_prefix", ip)
    if ixp:
        out["ixp"] = {"ix_name": ixp["ix_name"], "city": ixp["city"],
                      "country": ixp["country"]}
    po = dbm.lpm_exact(conn, "prefix_origin", ip) \
        if conn.execute("SELECT COUNT(*) c FROM prefix_origin").fetchone()["c"] \
        else None
    if po:
        out["bgp_origin"] = {"asn": po["origin"], "agreement": po["agreement"]}
    if hostname:
        full, windows, whole = tokenize.geo_tokens(hostname)
        out["tokens"] = {"full": sorted(full), "whole_labels": sorted(whole),
                         "windows": len(windows)}
    return out
