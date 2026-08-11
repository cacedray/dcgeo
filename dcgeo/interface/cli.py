"""The command line — every way you can talk to dcgeo.

This file only PARSES arguments and dispatches; the actual work lives in the
package the command belongs to (see the map in __init__.py):

    setting up      init, info, dumps
    growing         learn csv|traceroutes, learn-rules
    asking          find, explain, operator, stats
    evaluating      run, bench
    serving         serve

Every command shares --db (an alternative state-DB path).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..core import config
from ..store import db as dbm


# ----------------------------------------------------------------------
# command bodies (thin — they call into the real modules)
# ----------------------------------------------------------------------
def cmd_init(conn, args):
    """Build the reference tables (PeeringDB) + the gazetteer."""
    from ..hostname import gazetteer
    from ..ingest import peeringdb
    if config.PEERINGDB.exists():
        print(f"peeringdb: {peeringdb.build(conn)}", file=sys.stderr)
    else:
        print(f"! PeeringDB dump not found: {config.PEERINGDB}", file=sys.stderr)
    print(f"gazetteer: {gazetteer.build(conn)} rows", file=sys.stderr)
    dbm.set_meta(conn, "initialized", "1")
    conn.commit()


def cmd_learn(conn, args):
    from ..ingest import corpus, dumps
    if args.kind == "rtt":
        from ..ingest import rtt
        print(f"rtt: {rtt.build(conn, args.path)}", file=sys.stderr)
        dbm.set_meta(conn, "last_learn", args.kind)
        conn.commit()
        return
    if args.kind == "bgp":
        from ..ingest import bgp
        print(f"bgp: {bgp.build(conn, args.path)}", file=sys.stderr)
        dbm.set_meta(conn, "last_learn", args.kind)
        conn.commit()
        return
    if args.kind == "csv":
        paths = [Path(args.path)] if args.path else [p for p in config.SEED_CSVS
                                                     if p.exists()]
        if not paths:
            print("no CSV given and no seed CSVs found", file=sys.stderr)
        for p in paths:
            print(f"ingesting {p} ...", file=sys.stderr)
            print(f"  {corpus.ingest_csv(conn, p):,} observations", file=sys.stderr)
    else:
        # no path? offer the discovered dumps instead of demanding one
        p = Path(args.path) if args.path else dumps.pick("traceroute")
        print(f"ingesting traceroutes {p} (limit {args.limit}) ...", file=sys.stderr)
        tr, seen, resolved = corpus.ingest_traceroutes(
            conn, p, args.limit, resolve=args.resolve, reresolve=args.reresolve)
        print(f"  {tr:,} traceroutes, {seen:,} hop observations, "
              f"{resolved:,} newly resolved", file=sys.stderr)
    dbm.set_meta(conn, "last_learn", args.kind)
    conn.commit()


def cmd_learn_rules(conn, args):
    """Mine + validate + store per-operator naming rules (and templates).

    Proposers: the algorithmic miner (default, no dependencies), or an LLM
    with --llm [claude|ollama] — 'claude' uses the Anthropic API, 'ollama' a
    free local model; bare --llm picks whichever is available. Either way the
    proposals are validated against the anchors before storing.
    """
    from ..learn import llm, rules, templates
    propose = None
    if args.llm is not None:
        provider = llm.pick_provider(args.llm)
        model = config.LLM_MODEL if provider == "claude" else config.OLLAMA_MODEL
        print(f"proposing rules with {provider} ({model})", file=sys.stderr)
        propose = lambda domain, samples: llm.propose_rules(  # noqa: E731
            domain, samples, provider=provider, conn=conn)
    else:
        print("mining rules algorithmically (no LLM)", file=sys.stderr)
    summary = rules.mine(conn, args.min_hosts, args.min_acc, propose=propose)
    summary["templates"] = templates.mine(conn, verbose=True)
    print(json.dumps(summary, indent=2))


def cmd_find(conn, args):
    from .api import ipinfo_comparison
    from ..locate import locate
    v = locate(conn, args.target)
    cmp_ = ipinfo_comparison(v.get("ip"), db_path=args.db)
    if cmp_:                    # display-only — never fused (M2 rule 2)
        v["ipinfo_says"] = cmp_
    print(json.dumps(v, ensure_ascii=False, indent=2))


def cmd_explain(conn, args):
    from ..hostname import explain as ex
    result = ex.explain(conn, args.hostname, ip=args.ip)
    gloss = None
    if args.llm:
        from ..learn import llm
        gloss = llm.gloss_hostname(result["hostname"],
                                   [l["label"] for l in result["labels"]])
        if gloss is None:
            print("(--llm: Ollama not reachable — showing rule-based reading only)",
                  file=sys.stderr)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(ex.render(result, gloss))


def cmd_operator(conn, args):
    from ..report import operator
    operator.run(conn, args)


def cmd_run(conn, args):
    from ..report import run as runmod
    runmod.run(args)


def cmd_indrun(conn, args):
    """Independent run: fresh DB + the newest of every dump, zero prior state."""
    from ..report import indrun
    indrun.run(args)


def cmd_bench(conn, args):
    from ..report import bench
    bench.run(conn, args)


def cmd_stats(conn, args):
    from ..report import stats
    stats.run(conn, args)


def cmd_info(conn, args):
    from ..report import info
    info.run(conn, args)


def cmd_dumps(conn, args):
    from ..ingest import dumps
    dumps.list_dumps(args.kind)


def cmd_fetch(conn, args):
    """Download the newest dumps — all outgoing calls live in ingest/fetch.py."""
    from ..ingest import fetch
    fetch.fetch(args.kind, dry=args.dry)


def cmd_traceroute(conn, args):
    from ..report import trace
    trace.run(conn, args)


def cmd_serve(conn, args):
    from . import api
    api.run(args.host, args.port)


# ----------------------------------------------------------------------
# the argument parser
# ----------------------------------------------------------------------
def main(argv=None):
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
    ap.add_argument("--db", type=Path, default=None, help="state DB path override")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="build reference tables + gazetteer")
    sub.add_parser("info", help="system panel: config, DB, tools, priors")

    dp = sub.add_parser("dumps", help="list the dump files dcgeo can find")
    dp.add_argument("kind", nargs="?", choices=sorted(("traceroute", "peeringdb",
                                                       "ipinfo", "bgp")))

    fe = sub.add_parser("fetch", help="download the newest dumps (atlas, "
                                      "peeringdb, bgp, probes, gazetteer "
                                      "files; ipinfo once a token is "
                                      "configured)")
    fe.add_argument("kind", nargs="?", default="all",
                    choices=["all", "traceroute", "atlas", "peeringdb",
                             "ipinfo", "bgp", "probes", "gazetteer",
                             "geonames", "locode"])
    fe.add_argument("--dry", action="store_true",
                    help="show what would be downloaded, download nothing")

    lp = sub.add_parser("learn", help="grow the corpus")
    lp.add_argument("kind", choices=["csv", "traceroutes", "rtt", "bgp"])
    lp.add_argument("path", nargs="?",
                    help="input file (omit to pick from discovered dumps; "
                         "rtt: defaults to data/rtt_city_pairs.csv; "
                         "bgp: to data/bgp_prefix_origin.csv.gz)")
    lp.add_argument("--limit", type=int, default=0,
                    help="max traceroutes to read (0 = all)")
    lp.add_argument("--no-resolve", action="store_false", dest="resolve",
                    help="traceroutes: store bare hop IPs, skip reverse-DNS")
    lp.add_argument("--reresolve", action="store_true",
                    help="traceroutes: re-resolve every hop IP (PTRs change)")

    rp = sub.add_parser("learn-rules",
                        help="mine per-operator naming rules + templates")
    rp.add_argument("--llm", nargs="?", const="auto",
                    choices=["auto", "claude", "ollama"],
                    help="let an LLM propose rules (claude = API, "
                         "ollama = free local model; bare --llm = auto)")
    rp.add_argument("--min-hosts", type=int, default=20, dest="min_hosts",
                    help="min anchored hosts per operator to mine")
    rp.add_argument("--min-acc", type=float, default=0.7, dest="min_acc",
                    help="min validated accuracy to keep a rule")

    fp = sub.add_parser("find", help="locate an IP or hostname (JSON verdict)")
    fp.add_argument("target")

    tp = sub.add_parser("traceroute",
                        help="run a live traceroute and analyze it: per hop "
                             "rDNS?/RTT/city verdict, then the destination's "
                             "datacenter candidates, scored")
    tp.add_argument("target", help="IP address or domain")
    tp.add_argument("--max-hops", type=int, default=30, dest="max_hops")
    tp.add_argument("--wait", type=int, default=1500,
                    help="per-probe timeout in ms")
    tp.add_argument("--json", action="store_true", help="machine-readable output")

    xp = sub.add_parser("explain",
                        help="read one hostname label by label (the rDNS microscope)")
    xp.add_argument("hostname")
    xp.add_argument("--ip", default=None,
                    help="the hostname's IP (enables IXP/embedded-IP checks)")
    xp.add_argument("--llm", action="store_true",
                    help="add a local-model gloss per label (needs Ollama)")
    xp.add_argument("--json", action="store_true", help="machine-readable output")

    op = sub.add_parser("operator",
                        help="everything known about one operator's naming")
    op.add_argument("domain", help="registered domain, e.g. level3.net")

    rn = sub.add_parser("run", help="end-to-end: context-parse a raw Atlas "
                                    "dump, resolve, mine, score blind, grade "
                                    "vs held-out IPinfo tiers, report")
    rn.add_argument("limit", type=lambda s: int(float(s)), nargs="?", default=0,
                    help="max traceroutes (0 = whole dump)")
    rn.add_argument("--dump", type=Path, default=None,
                    help="Atlas dump (.bz2; omit to pick from discovered dumps)")
    rn.add_argument("--ipinfo", type=Path, default=config.IPINFO_DUMP,
                    help="PRIMARY truth epoch (graded against, held out)")
    rn.add_argument("--ipinfo-t", type=Path, default=None, dest="ipinfo_t",
                    help="OLDER truth epoch T: rules mined + probes screened "
                         "+ calibration fitted here, graded on --ipinfo "
                         "(without it, mining is same-epoch and flagged)")
    rn.add_argument("--ipinfo-limit", type=lambda s: int(float(s)), default=0,
                    dest="ipinfo_limit", help="stop IPinfo pass after N prefixes "
                                              "(smoke test; stamped PARTIAL)")
    rn.add_argument("--fresh", action="store_true", help="re-resolve, ignore cache")
    rn.add_argument("--allow-empty", action="store_true", dest="allow_empty",
                    help="don't abort if reverse-DNS yields 0 hostnames")
    rn.add_argument("--min-hosts", type=int, default=20, dest="min_hosts")
    rn.add_argument("--min-acc", type=float, default=0.7, dest="min_acc")
    rn.add_argument("--no-context", action="store_false", dest="context",
                    help="legacy unique-IP path: no adjacency store, no "
                         "neighbor tier, no destinations (comparison only)")
    rn.add_argument("--anchor-min-prob", type=float, default=0.0,
                    dest="anchor_min_prob",
                    help="pass-1 verdicts must reach this p to anchor the "
                         "neighbor tier (findings default 0.0)")
    rn.add_argument("--sweep", action="store_true",
                    help="publish the anchor-threshold sweep {0.0,0.5,0.7} "
                         "for the neighbor tier (M3 acceptance)")
    rn.add_argument("--no-neighbors", action="store_true", dest="no_neighbors",
                    help="skip the from_neighbor pass")
    rn.add_argument("--no-disks", action="store_true", dest="no_disks",
                    help="skip Phase R probe disks")
    rn.add_argument("--probes", type=Path, default=None,
                    help="RIPE probe archive (default: newest discovered)")

    ir = sub.add_parser("indrun",
                        help="independent run: fresh DB + newest dumps (atlas, "
                             "peeringdb, ipinfo, bgp), zero prior state")
    ir.add_argument("limit", type=lambda s: int(float(s)), nargs="?", default=0,
                    help="max traceroutes (0 = whole dump)")
    ir.add_argument("--dump", type=Path, default=None,
                    help="traceroute dump (default: newest discovered)")
    ir.add_argument("--peeringdb", type=Path, default=None,
                    help="PeeringDB dump (default: newest discovered)")
    ir.add_argument("--ipinfo", type=Path, default=None,
                    help="IPinfo dump (default: newest discovered)")
    ir.add_argument("--ipinfo-t", type=Path, default=None, dest="ipinfo_t",
                    help="older truth epoch for mining/holdout (default: "
                         "second-newest discovered ipinfo dump)")
    ir.add_argument("--probes", type=Path, default=None,
                    help="RIPE probe archive (default: newest discovered)")
    ir.add_argument("--bgp", type=Path, default=None,
                    help="prefix->origin table (default: data/"
                         "bgp_prefix_origin.csv.gz if present, else skipped)")
    ir.add_argument("--fetch", action="store_true", dest="do_fetch",
                    help="download the newest dumps first (ingest/fetch.py); "
                         "default is newest local files only")
    ir.add_argument("--rtt", action="store_true",
                    help="also import measured city-pair RTTs (prior "
                         "knowledge from an earlier dump — off by default)")
    ir.add_argument("--ipinfo-limit", type=lambda s: int(float(s)), default=0,
                    dest="ipinfo_limit",
                    help="stop the IPinfo pass after N prefixes (smoke test)")
    ir.add_argument("--allow-empty", action="store_true", dest="allow_empty")
    ir.add_argument("--min-hosts", type=int, default=20, dest="min_hosts")
    ir.add_argument("--min-acc", type=float, default=0.7, dest="min_acc")
    ir.add_argument("--sweep", action="store_true",
                    help="publish the anchor-threshold sweep (M3)")
    ir.add_argument("--anchor-min-prob", type=float, default=0.0,
                    dest="anchor_min_prob")

    st = sub.add_parser("stats", help="corpus statistics, in depth")
    st.add_argument("--json", action="store_true", help="machine-readable output")
    st.add_argument("--top", type=int, default=15,
                    help="rows in the top-N tables")

    bp = sub.add_parser("bench", help="DNS signal alone vs IPinfo ground truth")
    bp.add_argument("--sample", type=int, default=20000)
    bp.add_argument("--legacy", action="store_true",
                    help="first-generation DNS behaviour (before/after A-B)")
    bp.add_argument("--min-p", type=float, default=0.0, dest="min_p",
                    help="lowest confidence threshold to report")

    sp = sub.add_parser("serve", help="run the HTTP API")
    sp.add_argument("--host", default="0.0.0.0")
    sp.add_argument("--port", type=int, default=8080)

    args = ap.parse_args(argv)
    conn = dbm.connect(args.db)
    {"init": cmd_init, "info": cmd_info, "dumps": cmd_dumps, "fetch": cmd_fetch,
     "learn": cmd_learn,
     "learn-rules": cmd_learn_rules, "find": cmd_find, "explain": cmd_explain,
     "operator": cmd_operator, "run": cmd_run, "indrun": cmd_indrun,
     "stats": cmd_stats, "bench": cmd_bench, "traceroute": cmd_traceroute,
     "serve": cmd_serve}[args.cmd](conn, args)


if __name__ == "__main__":
    main()
