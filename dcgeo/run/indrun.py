"""v2 `indrun` — the independent run: zero prior state, dialects EMPTY.

"What does one dump teach from nothing?" — the fair paper number. A brand-
new state DB gets only measured inputs (newest local dump of each kind, or
explicit flags), the frozen v1 poison list, and NO dialect rules: whatever
the dialect table holds at the end, THIS dump taught it, via generation-0
locks alone. Reverse-DNS runs live by default — zero prior state includes
the resolution (--use-cache reuses a v1/v2 cache file and is stamped as an
engineering shortcut, like --truth-db).

The fresh DB is kept (output/runs/indrun_<stamp>/indrun_<stamp>.db) so the
run's world stays queryable — the folder also collects the -wal/-shm and the
sibling .truth.db, so one run is one directory:
    python -m dcgeo --db <file> decisions|find|stats|dialects ...
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from ..core import config
from ..collect import dumps as dumpmod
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
    stamp = time.strftime("%Y%m%d-%H%M%S")
    _log("=== independent run — inputs (newest BY NAME wins) ===")
    atlas_dump = _newest("traceroute", getattr(args, "dump", None))
    if atlas_dump is None:
        raise SystemExit("indrun: no traceroute dump found — pass --dump")
    pdb_dump = _newest("peeringdb", getattr(args, "peeringdb", None))
    if pdb_dump is None:
        raise SystemExit("indrun: no PeeringDB dump found — pass --peeringdb")
    bgp_table = _newest("bgp", getattr(args, "bgp", None))
    probes_file = _newest("probes", getattr(args, "probes", None))
    if probes_file is None:
        raise SystemExit("indrun: no probe archive found — locks REQUIRE "
                         "path disks (dcgeo fetch probes)")

    name = f"indrun_{stamp}"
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

    args.dump = atlas_dump
    args.probes = probes_file
    # zero prior state includes the resolution — unless explicitly waived
    args.fresh = not getattr(args, "use_cache", False)
    if not args.fresh:
        _log("    NOTE: --use-cache — reusing cached PTR resolution "
             "(engineering shortcut, stamped in the manifest)")
    inputs = {
        "peeringdb": pdb_dump.name,
        "bgp": bgp_table.name if bgp_table else "none — fac_bgp silent",
        "probes": probes_file.name,
        "resolution": "cache (SHORTCUT)" if not args.fresh else "live zdns",
        "dialects_at_start": "EMPTY (fresh world)",
    }
    runmod.pipeline(conn, db_path, args, mode="indrun", indrun_inputs=inputs)
    _log(f"\nthe independent world is kept: {db_path}")
    _log(f"query it:  python -m dcgeo --db {db_path} decisions | find ... | "
         f"dialects | stats")


if __name__ == "__main__":
    print("use: python -m dcgeo indrun", file=sys.stderr)
