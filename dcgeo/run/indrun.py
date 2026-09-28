"""v2 `indrun` — the independent run: zero prior state, dialects EMPTY.

"What does one day of traceroutes teach from nothing?" — the fair paper
number. A brand-new state DB gets only measured inputs: the traceroutes the
PRELOAD stage gathers first (collect/preload.py — by default the newest
Atlas hour and the newest M-Lab day, fetched when missing, one context part
per source), the newest local static dump of each other kind (or explicit
flags), the frozen v1 poison list, and NO dialect rules: whatever the
dialect table holds at the end, THIS trace set taught it, via generation-0
locks alone. Reverse-DNS runs live by default — zero prior state includes
the resolution (--use-cache reuses a v1/v2 cache file and is stamped as an
engineering shortcut, like --truth-db).

The run gets ONE name when it starts (15-09-2026-indrun-16-42-07) — its run
id, its folder output/runs/<name>/ and the prefix of every file in there:
<name>.db, <name>.truth.db, <name>.report.txt/.json,
<name>.decisions.csv, <name>.preload.csv. The fresh DB is kept so the
run's world stays queryable — the folder also collects the -wal/-shm and the
sibling .truth.db, so one run is one directory:
    python -m dcgeo --db <file> decisions|find|stats|dialects ...
"""
from __future__ import annotations

import sys
from pathlib import Path

from ..core import config
from ..collect import dumps as dumpmod, preload
from ..store import db as dbm, ledger as store
from . import stages as runmod


def _log(msg):
    print(msg, file=sys.stderr, flush=True)


def _newest(kind: str, override) -> Path | None:
    if override:
        return Path(override)
    found = dumpmod.discover(kind)
    if found:
        _log(f"    {kind:<11} {found[0].path.name}  "
             f"(newest of {len(found)} found)")
        return found[0].path
    return None


def run(args) -> None:
    name = store.new_run_id("indrun")
    sources = [s.strip() for s in (args.sources or "").split(",")
               if s.strip()]
    _log(f"=== 0. preload — traceroutes ({', '.join(sources)}) ===")
    traces = preload.build(sources, getattr(args, "limit", 0),
                           offline=args.offline,
                           dump=getattr(args, "dump", None),
                           pins=preload.parse_pins(getattr(args, "pin", None)))

    _log("=== independent run — static inputs (newest BY NAME wins) ===")
    pdb_dump = _newest("peeringdb", getattr(args, "peeringdb", None))
    if pdb_dump is None:
        raise SystemExit("indrun: no PeeringDB dump found — pass --peeringdb")
    bgp_table = _newest("bgp", getattr(args, "bgp", None))
    probes_file = _newest("probes", getattr(args, "probes", None))
    if probes_file is None:
        raise SystemExit("indrun: no probe archive found — locks REQUIRE "
                         "path disks (dcgeo fetch probes)")

    db_path = (Path(args.db) if args.db
               else config.RUNS / name / f"{name}.db")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = dbm.connect(db_path)
    if not store.is_fresh(conn):
        raise SystemExit(
            f"indrun: {db_path} already holds state — an independent run "
            f"means ZERO prior knowledge (dialects included). Pass a new "
            f"--db path, or none for an auto-stamped one.")
    _log(f"    fresh db    {db_path}")

    _log("=== references from the chosen dumps + frozen poison list ===")
    store.build_references(conn, pdb_dump=pdb_dump,
                           bgp_tables=[bgp_table] if bgp_table else None,
                           log=_log)

    args.traces = traces
    args.probes = probes_file
    # zero prior state includes the resolution — unless explicitly waived
    args.fresh = not getattr(args, "use_cache", False)
    if not args.fresh:
        _log("    NOTE: --use-cache — reusing cached PTR resolution "
             "(engineering shortcut, stamped in the manifest)")
    inputs = {
        "traceroutes": " + ".join(f"{p['source']} {p['window']} "
                                  f"({p['obtained']})"
                                  for p in traces.summary()),
        "peeringdb": pdb_dump.name,
        "bgp": bgp_table.name if bgp_table else "none — fac_bgp silent",
        "probes": probes_file.name,
        "resolution": "cache (SHORTCUT)" if not args.fresh else "live zdns",
        "dialects_at_start": "EMPTY (fresh world)",
    }
    runmod.pipeline(conn, db_path, args, mode="indrun", indrun_inputs=inputs,
                    run_id=name, run_dir=db_path.parent)
    _log(f"\nthe independent world is kept: {db_path}")
    _log(f"query it:  python -m dcgeo --db {db_path} decisions | find ... | "
         f"dialects | stats")


if __name__ == "__main__":
    print("use: python -m dcgeo indrun", file=sys.stderr)
