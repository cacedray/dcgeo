"""Import a prefix -> BGP origin-ASN table into the state DB.

The table comes from experiment/bgp_origin.py, which streams a RIPE RIS
bview (full routing-table snapshot, MRT format) and majority-votes the
origin ASN of every announced prefix across the collector's peers. This
module loads it where the runtime can reach it:

    prefix_origin table   (start, end, version, prefixlen, origin,
                          agreement) — read via dbm.lpm() by the fac_bgp
                          signal in locate/facility.py: a bare IP's origin
                          ASN -> netfac -> which buildings that network
                          occupies in the verdict city.

Rows are stored verbatim, contested prefixes included (agreement < 1.0);
trusting only unanimous ones is the SIGNAL's policy, not the importer's.
Re-importing replaces everything (a routing table is a snapshot, not a
history).
"""
from __future__ import annotations

import csv
import gzip
from pathlib import Path

from .. import config
from ..store import db as dbm

CHUNK = 50000


def build(conn, path: Path | None = None) -> dict:
    path = Path(path or config.BGP_ORIGINS)
    if not path.exists():
        raise SystemExit(f"prefix->origin table not found: {path} "
                         f"(run experiment/bgp_origin.py on a "
                         f"latest-bview.gz first, or set DCGEO_BGP_ORIGINS)")

    conn.execute("DELETE FROM prefix_origin")
    n, skipped = 0, 0
    batch = []
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            try:
                start, end, version, plen = dbm.net_bounds(r["prefix"])
                origin = int(r["origin"])
                agree = int(r["votes"]) / max(1, int(r["total"]))
            except (ValueError, KeyError):
                skipped += 1
                continue
            batch.append((start, end, version, plen, origin, round(agree, 3)))
            if len(batch) >= CHUNK:
                conn.executemany(
                    "INSERT INTO prefix_origin(start,end,version,prefixlen,"
                    "origin,agreement) VALUES (?,?,?,?,?,?)", batch)
                n += len(batch)
                batch = []
    if batch:
        conn.executemany(
            "INSERT INTO prefix_origin(start,end,version,prefixlen,"
            "origin,agreement) VALUES (?,?,?,?,?,?)", batch)
        n += len(batch)
    dbm.set_meta(conn, "bgp_origins_source", str(path))
    conn.commit()
    dbm._PLENS_CACHE.clear()          # lpm_exact caches stored prefix lengths
    return {"prefix_origin": n, "skipped": skipped}
