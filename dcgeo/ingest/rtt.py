"""Import measured city-pair RTT statistics into the state DB.

The statistics come from experiment/rtt_cities.py (millions of hop-to-hop
RTT deltas between confidently-located cities, aggregated per pair). This
module just loads them where the runtime can reach them:

    city_rtt table      per-pair n / dist_km / p10 / median / p90 —
                        read by locate_trace's RTT consistency signal and
                        by `traceroute` ("expected vs seen")
    meta rtt_calibration  the distance-band envelope JSON, kept verbatim

Pairs are stored with gazetteer-normalized names and city_a <= city_b, so a
lookup never has to try both orders. Re-importing replaces everything.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from .. import config
from ..hostname.gazetteer import norm
from ..store import db as dbm

MIN_USED = 10                       # pairs with fewer usable deltas are noise
KM_PER_MS = 100.0                   # fiber floor, same constant as locate/

# Physical sanity: a pair whose MEDIAN delta is below its light-in-fiber
# floor carries a wrong city on one side (measured: 39% of >=200 km pairs,
# experiment/RTT_CITY_FINDINGS.md) — importing it would make the RTT signal
# corroborate the very mislocations it exists to catch. Absurdly slow
# medians (satellite/bufferbloat artifacts) are dropped too.
MAX_MEDIAN_MS = 1000.0


def build(conn, pairs_csv: Path | None = None,
          calib_json: Path | None = None) -> dict:
    pairs_csv = Path(pairs_csv or config.RTT_PAIRS)
    calib_json = Path(calib_json or config.RTT_CALIB)
    if not pairs_csv.exists():
        raise SystemExit(f"RTT pairs file not found: {pairs_csv} "
                         f"(run experiment/rtt_cities.py first, or set "
                         f"DCGEO_RTT_PAIRS)")

    rows, skipped = [], 0
    with open(pairs_csv, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if int(r["n_used"] or 0) < MIN_USED:
                continue
            dist = float(r["dist_km"]) if r["dist_km"] else None
            median = float(r["median"])
            if median > MAX_MEDIAN_MS or (
                    dist and dist >= 200 and median < dist / KM_PER_MS):
                skipped += 1
                continue
            a = (norm(r["cityA"]), (r["ccA"] or "").upper())
            b = (norm(r["cityB"]), (r["ccB"] or "").upper())
            a, b = sorted([a, b])
            rows.append((a[0], a[1], b[0], b[1], int(r["n_used"]), dist,
                         float(r["p10"]), median, float(r["p90"])))

    conn.execute("DELETE FROM city_rtt")
    conn.executemany(
        "INSERT OR REPLACE INTO city_rtt(city_a,cc_a,city_b,cc_b,n,dist_km,"
        "p10,median,p90) VALUES (?,?,?,?,?,?,?,?,?)", rows)

    calib = None
    if calib_json.exists():
        calib = calib_json.read_text(encoding="utf-8")
        dbm.set_meta(conn, "rtt_calibration", calib)
    dbm.set_meta(conn, "rtt_pairs_source", str(pairs_csv))
    conn.commit()
    return {"city_rtt": len(rows), "skipped_unphysical": skipped,
            "calibration": "stored" if calib else "not found"}
