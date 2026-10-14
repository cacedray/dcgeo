"""The command line — every way you can talk to dcgeo.

This file only PARSES arguments and dispatches; the work lives in the
package the command belongs to:

    setting up     info · init · fetch · dumps · reference
    running        indrun (fresh world) · run (flywheel on an existing DB)
    asking         find · explain · traceroute · operator · dialects ·
                   stats · decisions · datacenters
    serving        serve

Every command shares --db (an alternative state-DB path), given BEFORE the
command:  python -m dcgeo --db some_run.db decisions
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .. import __version__
from ..core import config
from ..store import db as dbm


# ----------------------------------------------------------------------
# command bodies (thin — they call into the real modules)
# ----------------------------------------------------------------------
def cmd_init(args) -> None:
    """Build the reference tables (PeeringDB, gazetteer, BGP origins) and
    load the frozen poison list into the flywheel DB."""
    from ..collect import dumps as dumpmod
    from ..store import ledger
    conn = dbm.connect(args.db)
    pdb = Path(args.peeringdb) if args.peeringdb else None
    if pdb is None:
        found = dumpmod.discover("peeringdb")
        pdb = found[0].path if found else None
    bgp = Path(args.bgp) if args.bgp else None
    if bgp is None:
        found = dumpmod.discover("bgp")
        bgp = found[0].path if found else None
    ledger.build_references(conn, pdb_dump=pdb,
                            bgp_tables=[bgp] if bgp else None,
                            log=lambda m: print(m, file=sys.stderr))
    dbm.set_meta(conn, "initialized", "1")
    conn.commit()


def cmd_info(args) -> None:
    from . import info
    info.run(args)


def cmd_stats(args) -> None:
    from . import stats
    stats.run(dbm.connect(args.db), args)


def cmd_dumps(args) -> None:
    from ..collect import dumps
    dumps.list_dumps(args.kind)


def cmd_fetch(args) -> None:
    """Download the newest dumps — all outgoing calls live in collect/fetch.py."""
    from ..collect import fetch
    fetch.fetch(args.kind, dry=args.dry)


def cmd_explain(args) -> None:
    from . import explain as ex
    result = ex.explain(dbm.connect(args.db), args.hostname, ip=args.ip)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(ex.render(result, None))


def cmd_operator(args) -> None:
    from . import operator
    operator.run(dbm.connect(args.db), args)


def cmd_dialects(args) -> None:
    from ..run import dialect
    from ..store import ledger
    conn = dbm.connect(args.db)
    if args.mine:
        stats = dialect.mine(conn, {}, {}, ledger.new_run_id("mine"))
        print(json.dumps(stats, indent=2))
    rows = dialect.top(conn, limit=args.top)
    print(json.dumps(rows, indent=2, ensure_ascii=False))


def cmd_decisions(args) -> None:
    """The per-IP decision table of a stored run: the funnel as group-bys
    over the table alone, the column reference, or a CSV re-export."""
    from ..run import decision
    if args.doc:
        print(f"wrote {decision.write_doc()}", file=sys.stderr)
        return
    if args.columns:
        for g, n, typ, meaning in decision.COLUMNS:
            print(f"{g}  {n:<24} {typ:<8} {meaning}")
        return
    conn = dbm.connect(args.db)
    run_id = args.run or decision.latest_run(conn)
    if not run_id:
        raise SystemExit("no decision table in this DB yet — indrun/run "
                         "writes one at the end of the pipeline")
    if args.run and args.run not in decision.runs(conn):
        raise SystemExit(f"run {args.run} not in this DB; runs: "
                         f"{', '.join(decision.runs(conn))}")
    if args.export is not None:
        path = (config.RUNS / run_id / f"{run_id}.decisions.csv"
                if args.export is True
                else Path(args.export))
        n = decision.export(conn, run_id, path)
        print(f"{n:,} rows -> {path}", file=sys.stderr)
        return
    s = decision.summary(conn, run_id)
    if args.json:
        print(json.dumps(s, indent=2, ensure_ascii=False))
    else:
        print(decision.render_summary(s))


def cmd_datacenters(args) -> None:
    """Replay the datacenter step over a stored run's decision table (no
    pipeline re-run): the bucket report + <run>.datacenters.csv."""
    from ..core import text as t
    from ..run import datacenter, decision
    conn = dbm.connect(args.db)
    run_id = args.run or decision.latest_run(conn)
    if not run_id:
        raise SystemExit("no decision table in this DB yet — indrun/run "
                         "writes one at the end of the pipeline")
    s = datacenter.from_decisions(conn, run_id,
                                  Path(args.csv) if args.csv else None)
    if args.json:
        print(json.dumps(s, indent=2, ensure_ascii=False))
        return
    print(t.title(f"DATACENTERS — {run_id}"))
    for line in datacenter.render(s):
        print(line)
    print(t.kv("csv", s["csv"]))


def cmd_reference(args) -> None:
    """The reference tables: what is pinned, or rebuild them from source."""
    from ..prerun import read_place_tables
    from ..prerun import build_place_tables
    if args.refresh or args.dry:
        build_place_tables.refresh(dry=args.dry, force=args.force)
        if args.dry:
            return
    man = read_place_tables.manifest()
    if not man:
        raise SystemExit("no reference tables yet — run "
                         "`python -m dcgeo reference --refresh`")
    if args.json:
        print(json.dumps(man, indent=2, ensure_ascii=False))
        return
    from ..core import text as t
    print(t.title("dcgeo REFERENCE TABLES"))
    print(t.kv("built", man.get("built", "?")))
    print(t.kv("directory", read_place_tables.REFERENCE))
    print(t.section("SOURCES (downloaded, hashed, never hand-edited)"))
    for name, s_ in man.get("sources", {}).items():
        print(t.kv(name, s_["gives"]))
        print(t.kv("", s_["url"], width=22))
        print(t.kv("", f"{s_['license']} · "
                       f"{(s_['bytes'] or 0) >> 20} MB · "
                       f"sha256 {(s_['sha256'] or '')[:16]}… · "
                       f"{s_['downloaded']}", width=22))
    print(t.section("DERIVED TABLES"))
    for name, st in man.get("tables", {}).items():
        print(t.kv(name, " · ".join(f"{k} {v:,}" for k, v in st.items())))
    print(t.section("POLICY"))
    for k, v in man.get("policy", {}).items():
        print(t.kv(k, v))
    missing = read_place_tables.missing()
    if missing:
        print(t.kv("MISSING", ", ".join(missing)))
    print(t.rule())


def cmd_serve(args) -> None:
    from . import api
    api.run(args.host, args.port)


# ----------------------------------------------------------------------
# the argument parser
# ----------------------------------------------------------------------
def main(argv=None) -> None:
    # Windows terminals default to cp1252 — reports use '·' and friends, and
    # hostnames/city names can carry any unicode. Never crash over encoding.
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(
        prog="dcgeo", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=None,
                    help="state DB path override")
    ap.add_argument("--version", action="version",
                    version=f"dcgeo {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info", help="engine panel: knobs, paths, tools, DB counts")

    ini = sub.add_parser("init", help="build reference tables into the "
                                      "flywheel DB (for `run`)")
    ini.add_argument("--peeringdb", type=Path, default=None)
    ini.add_argument("--bgp", type=Path, default=None)

    dp = sub.add_parser("dumps", help="list the dump files dcgeo can find")
    dp.add_argument("kind", nargs="?",
                    choices=sorted(("traceroute", "peeringdb", "ipinfo",
                                    "bgp", "probes")))

    fe = sub.add_parser("fetch", help="download the newest dumps (atlas, "
                                      "mlab, peeringdb, bgp, probes, "
                                      "gazetteer files; ipinfo once a token "
                                      "is configured)")
    fe.add_argument("kind", nargs="?", default="all",
                    choices=["all", "traceroute", "atlas", "mlab", "m-lab",
                             "peeringdb", "ipinfo", "bgp", "probes",
                             "gazetteer", "geonames", "locode"])
    fe.add_argument("--dry", action="store_true",
                    help="show what would be downloaded, download nothing")

    def common(p, indrun: bool):
        p.add_argument("limit", type=lambda s: int(float(s)), nargs="?",
                       default=0, help="max traceroutes (0 = whole dump)")
        p.add_argument("--dump", type=Path, default=None,
                       help="pin the Atlas dump (default: indrun fetches "
                            "the newest hour, run takes the newest local)")
        p.add_argument("--probes", type=Path, default=None,
                       help="RIPE probe archive (REQUIRED for locks; "
                            "default: newest discovered)")
        p.add_argument("--ipinfo", type=Path, default=None,
                       help="IPinfo dump for the COMPARE stage (default: "
                            "newest)")
        p.add_argument("--ipinfo-limit", type=lambda s: int(float(s)),
                       default=0, dest="ipinfo_limit",
                       help="stop the IPinfo scan after N prefixes "
                            "(smoke test; stamped PARTIAL)")
        p.add_argument("--truth-db", type=Path, default=None, dest="truth_db",
                       help="reuse an existing comparator DB instead of "
                            "scanning (engineering shortcut, stamped)")
        p.add_argument("--epoch", default=None,
                       help="epoch to compare against inside --truth-db")
        p.add_argument("--allow-empty", action="store_true",
                       dest="allow_empty")
        p.add_argument("--no-facilities", action="store_true",
                       dest="no_facilities")
        p.add_argument("--no-datacenters", action="store_true",
                       dest="no_datacenters")
        p.add_argument("--fac-min-p", type=float, default=0.7,
                       dest="fac_min_p")
        p.add_argument("--pin", action="append", default=[],
                       metavar="SOURCE=PATH",
                       help="pin a source to its input (repeatable), "
                            "e.g. --pin mlab=<window csv> "
                            "--pin scamper=<warts dir>")
        if indrun:
            p.add_argument("--sources", default="atlas,mlab",
                           help="traceroute sources the preload stage "
                                "gathers, comma-separated (collect/sources/)")
            p.add_argument("--offline", action="store_true",
                           help="preload from local files only, never fetch")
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
            p.add_argument("--sources", default=None,
                           help="build the trace set from these sources "
                                "(comma-separated, collect/sources/) instead "
                                "of one Atlas dump")
            p.add_argument("--offline", action="store_true",
                           help="with --sources: local files only, never "
                                "fetch")

    ir = sub.add_parser("indrun", help="independent run: fresh DB, dialects "
                                       "start EMPTY (the fair paper number)")
    common(ir, indrun=True)
    rn = sub.add_parser("run", help="flywheel run on an existing DB: stored "
                                    "dialects apply, gen-0 locks extend the "
                                    "ledger")
    common(rn, indrun=False)
    rn.add_argument("--from", dest="from_run", default=None, metavar="BASE_RUN",
                    help="warm start: copy this run's DB (a name under "
                         "output/runs/, a run folder or a .db) into a new "
                         "run folder and run there — the base stays untouched")

    fp = sub.add_parser("find", help="one IP/hostname: instruments, verdict, "
                                     "lock decision, operator dialects, the "
                                     "stored decision row")
    fp.add_argument("target")

    xp = sub.add_parser("explain", help="read one hostname label by label "
                                        "(the rDNS microscope)")
    xp.add_argument("hostname")
    xp.add_argument("--ip", default=None,
                    help="the hostname's IP (enables IXP/embedded-IP checks)")
    xp.add_argument("--json", action="store_true",
                    help="machine-readable output")

    tp = sub.add_parser("traceroute", help="live trace from the house "
                                           "vantage (G=1 probe)")
    tp.add_argument("target")
    tp.add_argument("--max-hops", type=int, default=30, dest="max_hops")
    tp.add_argument("--wait", type=int, default=1500)
    tp.add_argument("--json", action="store_true")
    tp.add_argument("--no-store", action="store_true", dest="no_store",
                    help="do not write locks/graph/corpus (read-only trace)")

    op = sub.add_parser("operator", help="everything known about one "
                                         "operator's naming")
    op.add_argument("domain", help="registered domain, e.g. level3.net")

    dl = sub.add_parser("dialects", help="list (and optionally re-mine) the "
                                         "dialect table")
    dl.add_argument("--mine", action="store_true",
                    help="re-derive from the pooled gen-0 lock ledger")
    dl.add_argument("--top", type=int, default=25)

    st = sub.add_parser("stats", help="corpus + lock ledger statistics")
    st.add_argument("--json", action="store_true",
                    help="machine-readable output")
    st.add_argument("--top", type=int, default=15)

    dc = sub.add_parser("decisions", help="the per-IP decision table of a "
                                          "run: funnel group-bys, column "
                                          "reference, CSV re-export")
    dc.add_argument("--run", default=None,
                    help="run_id inside the DB (default: newest)")
    dc.add_argument("--export", nargs="?", const=True, default=None,
                    help="re-export the CSV (optional path; default "
                         "dcgeo/output/runs/<run>/<run>.decisions.csv)")
    dc.add_argument("--columns", action="store_true",
                    help="print the column reference and exit")
    dc.add_argument("--doc", action="store_true",
                    help="regenerate dcgeo/DECISION_TABLE.md from the "
                         "column list and exit")
    dc.add_argument("--json", action="store_true",
                    help="summary as JSON instead of text")

    dcs = sub.add_parser("datacenters", help="replay the datacenter step "
                                             "(city -> PeeringDB buildings) "
                                             "over a stored run")
    dcs.add_argument("--run", default=None,
                     help="run_id inside the DB (default: newest)")
    dcs.add_argument("--csv", default=None,
                     help="output path (default dcgeo/output/runs/<run>/"
                          "<run>.datacenters.csv)")
    dcs.add_argument("--json", action="store_true",
                     help="the counts as JSON instead of text")

    rf = sub.add_parser("reference", help="the reference place tables: "
                                          "sources, hashes, row counts; "
                                          "--refresh rebuilds from source")
    rf.add_argument("--refresh", action="store_true",
                    help="download the sources and re-derive the tables")
    rf.add_argument("--force", action="store_true",
                    help="re-download even when the raw file is present")
    rf.add_argument("--dry", action="store_true",
                    help="show what would be downloaded, download nothing")
    rf.add_argument("--json", action="store_true")

    sp = sub.add_parser("serve", help="run the HTTP API")
    sp.add_argument("--host", default="0.0.0.0")
    sp.add_argument("--port", type=int, default=8080)

    args = ap.parse_args(argv)
    if args.cmd == "indrun":
        from ..run import indrun
        indrun.run(args)
    elif args.cmd == "run":
        from ..run import stages as runmod
        runmod.run(args)
    elif args.cmd == "find":
        from . import live
        live.cmd_find(dbm.connect(args.db), args)
    elif args.cmd == "traceroute":
        from . import live
        live.cmd_traceroute(dbm.connect(args.db), args)
    else:
        {"info": cmd_info, "init": cmd_init, "dumps": cmd_dumps,
         "fetch": cmd_fetch, "explain": cmd_explain,
         "operator": cmd_operator, "dialects": cmd_dialects,
         "stats": cmd_stats, "decisions": cmd_decisions,
         "datacenters": cmd_datacenters,
         "reference": cmd_reference, "serve": cmd_serve}[args.cmd](args)


if __name__ == "__main__":
    main()
