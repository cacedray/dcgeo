"""The v2 command line — same names as v1, dispatching into the v2 engine.

v2-native commands (the rewrite): indrun, run, find, traceroute, dialects,
stats, info, init. Everything else a v1 user types (fetch, dumps, explain,
operator, bench, serve, learn, learn-rules) is FORWARDED verbatim to the
frozen dcgeo CLI — those are v1 capabilities v2 uses via import, and a
v2 state DB is schema-compatible (superset), so --db forwarding is safe.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, config

PASSTHROUGH = {"fetch", "dumps", "explain", "operator", "bench", "serve",
               "learn", "learn-rules"}


def _command_of(argv: list[str]) -> str | None:
    skip = False
    for a in argv:
        if skip:
            skip = False
            continue
        if a == "--db":
            skip = True
            continue
        if not a.startswith("-"):
            return a
    return None


def cmd_init(args) -> None:
    from dcgeo.ingest import dumps as dumpmod
    from . import store
    conn = store.connect(args.db)
    pdb = Path(args.peeringdb) if args.peeringdb else None
    if pdb is None:
        found = dumpmod.discover("peeringdb")
        pdb = found[0].path if found else None
    bgp = Path(args.bgp) if args.bgp else None
    if bgp is None:
        found = dumpmod.discover("bgp")
        bgp = found[0].path if found else None
    store.build_references(conn, pdb_dump=pdb,
                           bgp_tables=[bgp] if bgp else None,
                           log=lambda m: print(m, file=sys.stderr))


def cmd_info(args) -> None:
    from dcgeo.report import text as t
    print(t.title("v2dcgeo — bootstrap engine"))
    print(t.kv("v2 version", __version__))
    print(t.kv("state db", args.db or config.DB_PATH))
    print(t.kv("house vantage", f"{config.VANTAGE_LAT:.4f}, "
               f"{config.VANTAGE_LON:.4f}  (V2_VANTAGE_LAT/LON)"))
    print(t.kv("T schedule", ", ".join(f"{x:.2f}" for x in config.T_SCHEDULE)
               + f"  · max {config.MAX_PASSES} passes, stop at "
               f"<{config.STOP_FRAC:.1%} new"))
    print(t.kv("lock classes", ", ".join(sorted(config.LOCK_CLASSES))))
    print(t.kv("physics locks", f"disk <= {config.DISK_LOCK_KM:.0f} km · "
               f"shared-prefix prior <= {config.PROBE_METRO_MS:.1f} ms"))
    print(t.kv("dialect gates", f"n>={config.DIALECT_MIN_N} · purity>="
               f"{config.DIALECT_PURITY:.0%} · holdout-on-locks>="
               f"{config.DIALECT_MIN_ACC:.0%}"))
    from .poison_frozen import MINED_EPOCH, TOKENS
    print(t.kv("frozen poison", f"{len(TOKENS)} tokens (v1, epoch "
               f"{MINED_EPOCH})"))
    db = Path(args.db) if args.db else config.DB_PATH
    if db.exists():
        from . import store
        conn = store.connect(db)
        for table in ("observation", "gazetteer", "node", "edge", "lock",
                      "dialect_rule"):
            n = conn.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()["c"]
            print(t.kv(f"  {table}", f"{n:,}"))
    else:
        print(t.kv("  state", "no DB yet (indrun creates its own; run/init "
                   "create this one)"))


def cmd_stats(args) -> None:
    from dcgeo.report import text as t
    from . import store
    conn = store.connect(args.db)
    print(t.title("v2dcgeo STATS"))
    for table in ("observation", "node", "edge", "lock", "dialect_rule"):
        n = conn.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()["c"]
        print(t.kv(table, f"{n:,}"))
    rows = conn.execute(
        "SELECT generation, class, COUNT(*) c FROM lock "
        "GROUP BY generation, class ORDER BY c DESC").fetchall()
    if rows:
        print()
        print(t.table([[r["generation"], r["class"], f"{r['c']:,}"]
                       for r in rows], headers=("gen", "class", "locks")))
    from . import dialect
    tops = dialect.top(conn, limit=args.top)
    if tops:
        print()
        print(t.table([[r["operator"][:28], r["token"], r["city"][:18],
                        r["country"] or "", f"{r['n']:,}",
                        (f"{r['holdout_accuracy']:.0%}/{r['holdout_n']}"
                         if r["holdout_accuracy"] is not None else "—")]
                       for r in tops],
                      headers=("operator", "token", "city", "cc", "n",
                               "holdout")))
    runs = conn.execute("SELECT started, dump, report_path FROM run_log "
                        "ORDER BY id DESC LIMIT 5").fetchall()
    if runs:
        print()
        print(t.table([[r["started"], r["dump"],
                        (r["report_path"] or "")[-40:]] for r in runs],
                      headers=("started", "dump", "report")))


def cmd_dialects(args) -> None:
    from . import dialect, store
    conn = store.connect(args.db)
    if args.mine:
        stats = dialect.mine(conn, {}, {}, store.new_run_id("mine"))
        print(json.dumps(stats, indent=2))
    rows = dialect.top(conn, limit=args.top)
    print(json.dumps(rows, indent=2, ensure_ascii=False))


def cmd_decisions(args) -> None:
    """The per-IP decision table of a stored run: the funnel as group-bys
    over the table alone, the column reference, or a CSV re-export."""
    from . import decision, store
    if args.doc:
        print(f"wrote {decision.write_doc()}", file=sys.stderr)
        return
    if args.columns:
        for g, n, typ, meaning in decision.COLUMNS:
            print(f"{g}  {n:<24} {typ:<8} {meaning}")
        return
    conn = store.connect(args.db)
    run_id = args.run or decision.latest_run(conn)
    if not run_id:
        raise SystemExit("no decision table in this DB yet — indrun/run "
                         "writes one at the end of the pipeline")
    if args.run and args.run not in decision.runs(conn):
        raise SystemExit(f"run {args.run} not in this DB; runs: "
                         f"{', '.join(decision.runs(conn))}")
    if args.export is not None:
        path = (decision.OUT_DIR / f"{run_id}.csv" if args.export is True
                else Path(args.export))
        n = decision.export(conn, run_id, path)
        print(f"{n:,} rows -> {path}", file=sys.stderr)
        return
    s = decision.summary(conn, run_id)
    if args.json:
        print(json.dumps(s, indent=2, ensure_ascii=False))
    else:
        print(decision.render_summary(s))


def main(argv=None) -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    if _command_of(argv) in PASSTHROUGH:
        from dcgeo.interface.cli import main as v1main
        v1main(argv)
        return

    ap = argparse.ArgumentParser(
        prog="v2dcgeo", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=None,
                    help="v2 state DB path override")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info", help="engine panel: knobs, paths, DB counts")

    ini = sub.add_parser("init", help="build reference tables into the v2 DB "
                                      "(for the `run` flywheel)")
    ini.add_argument("--peeringdb", type=Path, default=None)
    ini.add_argument("--bgp", type=Path, default=None)

    def common(p, indrun: bool):
        p.add_argument("limit", type=lambda s: int(float(s)), nargs="?",
                       default=0, help="max traceroutes (0 = whole dump)")
        p.add_argument("--dump", type=Path, default=None,
                       help="Atlas dump (default: newest discovered)")
        p.add_argument("--probes", type=Path, default=None,
                       help="RIPE probe archive (REQUIRED for locks; "
                            "default: newest discovered)")
        p.add_argument("--ipinfo", type=Path, default=None,
                       help="IPinfo dump for GRADING (default: newest)")
        p.add_argument("--ipinfo-limit", type=lambda s: int(float(s)),
                       default=0, dest="ipinfo_limit",
                       help="stop the IPinfo scan after N prefixes "
                            "(smoke test; stamped PARTIAL)")
        p.add_argument("--truth-db", type=Path, default=None, dest="truth_db",
                       help="reuse an existing truth DB instead of scanning "
                            "(engineering shortcut, stamped)")
        p.add_argument("--epoch", default=None,
                       help="epoch to grade against inside --truth-db")
        p.add_argument("--allow-empty", action="store_true",
                       dest="allow_empty")
        p.add_argument("--no-facilities", action="store_true",
                       dest="no_facilities")
        p.add_argument("--fac-min-p", type=float, default=0.7,
                       dest="fac_min_p")
        if indrun:
            p.add_argument("--peeringdb", type=Path, default=None)
            p.add_argument("--bgp", type=Path, default=None)
            p.add_argument("--use-cache", action="store_true",
                           dest="use_cache",
                           help="reuse a cached PTR resolution (engineering "
                                "shortcut, stamped — a paper indrun "
                                "resolves live)")
        else:
            p.add_argument("--fresh", action="store_true",
                           help="re-resolve PTRs, ignore the cache")

    ir = sub.add_parser("indrun", help="independent run: fresh DB, dialects "
                                       "start EMPTY (the fair paper number)")
    common(ir, indrun=True)
    rn = sub.add_parser("run", help="flywheel run on an existing v2 DB: "
                                    "stored dialects apply, gen-0 locks "
                                    "extend the ledger")
    common(rn, indrun=False)

    fp = sub.add_parser("find", help="one IP/hostname: instruments, verdict, "
                                     "lock decision, operator dialects")
    fp.add_argument("target")

    tp = sub.add_parser("traceroute", help="live trace from the house "
                                           "vantage (G=1 probe), v2 engine")
    tp.add_argument("target")
    tp.add_argument("--max-hops", type=int, default=30, dest="max_hops")
    tp.add_argument("--wait", type=int, default=1500)
    tp.add_argument("--json", action="store_true")
    tp.add_argument("--no-store", action="store_true", dest="no_store",
                    help="do not write locks/graph/corpus (read-only trace)")

    dl = sub.add_parser("dialects", help="list (and optionally re-mine) the "
                                         "dialect table")
    dl.add_argument("--mine", action="store_true",
                    help="re-derive from the pooled gen-0 lock ledger")
    dl.add_argument("--top", type=int, default=25)

    st = sub.add_parser("stats", help="v2 corpus + lock ledger statistics")
    st.add_argument("--top", type=int, default=15)

    dc = sub.add_parser("decisions", help="the per-IP decision table of a "
                                          "run: funnel group-bys, column "
                                          "reference, CSV re-export")
    dc.add_argument("--run", default=None,
                    help="run_id inside the DB (default: newest)")
    dc.add_argument("--export", nargs="?", const=True, default=None,
                    help="re-export the CSV (optional path; default "
                         "dcgeo/out/decisions/<run_id>.csv)")
    dc.add_argument("--columns", action="store_true",
                    help="print the column reference and exit")
    dc.add_argument("--doc", action="store_true",
                    help="regenerate v2dcgeo/DECISION_TABLE.md from the "
                         "column list and exit")
    dc.add_argument("--json", action="store_true",
                    help="summary as JSON instead of text")

    args = ap.parse_args(argv)
    if args.cmd == "info":
        cmd_info(args)
    elif args.cmd == "init":
        cmd_init(args)
    elif args.cmd == "stats":
        cmd_stats(args)
    elif args.cmd == "dialects":
        cmd_dialects(args)
    elif args.cmd == "decisions":
        cmd_decisions(args)
    elif args.cmd == "indrun":
        from . import indrun
        indrun.run(args)
    elif args.cmd == "run":
        from . import run as runmod
        runmod.run(args)
    elif args.cmd == "find":
        from . import locate, store
        locate.cmd_find(store.connect(args.db), args)
    elif args.cmd == "traceroute":
        from . import locate, store
        locate.cmd_traceroute(store.connect(args.db), args)


if __name__ == "__main__":
    main()
