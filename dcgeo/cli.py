"""Command-line interface -- how you speak to dcgeo.

    python -m dcgeo init                     build references + gazetteer
    python -m dcgeo learn csv                seed from the analyzed CSVs
    python -m dcgeo learn traceroutes D --limit 100000
    python -m dcgeo find 1.2.3.4             scored verdict for an IP
    python -m dcgeo find host.example.net    ... or a hostname
    python -m dcgeo stats
    python -m dcgeo serve                    HTTP API on :8080
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import sys
from pathlib import Path

from . import config, db as dbm, gazetteer, ingest, references, rules, scoring, signals


def _resolve_target(conn, target: str):
    """Return (ip, hostname). Accepts an IP or a hostname; consults the corpus."""
    try:
        ipaddress.ip_address(target)
    except ValueError:
        row = conn.execute("SELECT ip FROM observation WHERE hostname=? LIMIT 1",
                           (target,)).fetchone()
        return (row["ip"] if row else None), target
    row = conn.execute("SELECT hostname FROM observation WHERE ip=?",
                       (target,)).fetchone()
    return target, (row["hostname"] if row else None)


def locate(conn, target: str, use=("ixp", "ipinfo", "dns")) -> dict:
    ip, host = _resolve_target(conn, target)
    cands = []
    if ip and "ixp" in use:
        cands += signals.from_ixp(conn, ip)
    if ip and "ipinfo" in use:
        cands += signals.from_ipinfo(conn, ip)
    if "dns" in use:
        cands += signals.from_dns(conn, host)
    verdict = scoring.fuse(cands)
    verdict.update(query=target, ip=ip, hostname=host)
    return verdict


def cmd_init(conn, args):
    if config.PEERINGDB.exists():
        print(f"peeringdb: {references.build_peeringdb(conn)}", file=sys.stderr)
    else:
        print(f"! PeeringDB dump not found: {config.PEERINGDB}", file=sys.stderr)
    print(f"gazetteer: {gazetteer.build(conn)} rows", file=sys.stderr)
    dbm.set_meta(conn, "initialized", "1")
    conn.commit()


def cmd_learn(conn, args):
    if args.kind == "csv":
        paths = [Path(args.path)] if args.path else [p for p in config.SEED_CSVS if p.exists()]
        if not paths:
            print("no CSV given and no seed CSVs found", file=sys.stderr)
        for p in paths:
            print(f"ingesting {p} ...", file=sys.stderr)
            print(f"  {ingest.ingest_csv(conn, p):,} observations", file=sys.stderr)
    else:
        p = Path(args.path or config.ATLAS_DUMP)
        print(f"ingesting traceroutes {p} (limit {args.limit}) ...", file=sys.stderr)
        tr, seen, resolved = ingest.ingest_traceroutes(
            conn, p, args.limit, resolve=args.resolve, reresolve=args.reresolve)
        print(f"  {tr:,} traceroutes, {seen:,} hop observations, "
              f"{resolved:,} newly resolved", file=sys.stderr)
    dbm.set_meta(conn, "last_learn", args.kind)
    conn.commit()


def cmd_learn_rules(conn, args):
    """Mine + validate + store per-operator naming rules. --llm uses Claude to
    propose rules (needs `pip install anthropic` + ANTHROPIC_API_KEY); otherwise
    the algorithmic miner proposes them. Both are validated against the anchors."""
    propose = None
    if args.llm:
        from . import llm
        if not llm.available():
            raise SystemExit("--llm needs `pip install anthropic` and ANTHROPIC_API_KEY")
        propose = llm.propose_rules
        print(f"proposing rules with {llm.LLM_MODEL}", file=sys.stderr)
    else:
        print("mining rules algorithmically (no LLM)", file=sys.stderr)
    summary = rules.mine(conn, args.min_hosts, args.min_acc, propose=propose)
    print(json.dumps(summary, indent=2))


def cmd_run(conn, args):
    from . import pipeline
    pipeline.run(args)


def cmd_find(conn, args):
    print(json.dumps(locate(conn, args.target), ensure_ascii=False, indent=2))


def _city_match(a: str, b: str) -> bool:
    from .gazetteer import norm
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ta, tb = set(na.split()), set(nb.split())
    return ta <= tb or tb <= ta


def cmd_bench(conn, args):
    """Measure the DNS signal alone against the seeded IPinfo ground truth.

    DNS is evaluated in isolation (IPinfo excluded from the verdict) so the score
    is honest -- otherwise the truth would be one of the inputs.
    """
    import random
    rows = conn.execute(
        "SELECT ip, hostname FROM observation WHERE hostname IS NOT NULL").fetchall()
    random.seed(0)
    random.shuffle(rows)
    if args.sample:
        rows = rows[:args.sample]

    # Accuracy is reported at confidence thresholds -- the point of a scoring
    # system is that *confident* answers are accurate, not that everything fires.
    thresholds = [t for t in (0.0, 0.5, 0.7) if t >= args.min_p] or [args.min_p]
    bk = {t: {"city_loc": 0, "city_ok": 0, "cc_ok": 0} for t in thresholds}
    truth = 0
    for r in rows:
        t = conn.execute("SELECT city, country FROM ip_location WHERE ip=?",
                         (r["ip"],)).fetchone()
        if not t or not (t["city"] or t["country"]):
            continue
        truth += 1
        v = scoring.fuse(signals.from_dns(conn, r["hostname"], legacy=args.legacy))
        if not v["located"] or not v["city"]:
            continue
        for thr, b in bk.items():
            if v["probability"] >= thr:
                b["city_loc"] += 1
                if _city_match(v["city"], t["city"] or ""):
                    b["city_ok"] += 1
                if v["country"] and t["country"] and \
                        v["country"] == (t["country"] or "").upper():
                    b["cc_ok"] += 1

    def pct(n, d):
        return f"{100*n/d:.1f}%" if d else "n/a"

    print(json.dumps({
        "mode": "legacy" if args.legacy else "phase2",
        "with_ipinfo_truth": truth,
        "by_confidence": {
            f"p>={thr}": {
                "city_located": b["city_loc"],
                "coverage": pct(b["city_loc"], truth),
                "city_accuracy": pct(b["city_ok"], b["city_loc"]),
                "country_accuracy": pct(b["cc_ok"], b["city_loc"]),
            } for thr, b in bk.items()
        },
    }, indent=2))


def cmd_stats(conn, args):
    print(json.dumps(dbm.counts(conn), indent=2))


def cmd_serve(conn, args):
    from . import api
    api.run(args.host, args.port)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dcgeo", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=None, help="state DB path override")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="build reference tables + gazetteer")
    lp = sub.add_parser("learn", help="grow the corpus")
    lp.add_argument("kind", choices=["csv", "traceroutes"])
    lp.add_argument("path", nargs="?")
    lp.add_argument("--limit", type=int, default=0)
    lp.add_argument("--no-resolve", action="store_false", dest="resolve",
                    help="traceroutes: store bare hop IPs, skip zdns reverse-DNS")
    lp.add_argument("--reresolve", action="store_true",
                    help="traceroutes: re-resolve every hop IP even if already known")
    rp = sub.add_parser("learn-rules", help="mine per-operator naming rules")
    rp.add_argument("--llm", action="store_true", help="use Claude to propose rules")
    rp.add_argument("--min-hosts", type=int, default=20, dest="min_hosts",
                    help="min anchored hosts per operator to mine")
    rp.add_argument("--min-acc", type=float, default=0.7, dest="min_acc",
                    help="min validated accuracy to keep a rule")
    rn = sub.add_parser("run", help="end-to-end: ingest a raw Atlas dump, "
                                    "resolve PTRs, score vs IPinfo (like analyze.py)")
    rn.add_argument("limit", type=lambda s: int(float(s)), nargs="?", default=0,
                    help="max traceroutes (0 = whole dump)")
    rn.add_argument("--dump", type=Path, default=None, help="Atlas dump (.bz2)")
    rn.add_argument("--ipinfo", type=Path, default=config.IPINFO_DUMP)
    rn.add_argument("--ipinfo-limit", type=lambda s: int(float(s)), default=0,
                    dest="ipinfo_limit", help="stop IPinfo pass after N prefixes (smoke test)")
    rn.add_argument("--fresh", action="store_true", help="re-resolve, ignore cache")
    rn.add_argument("--allow-empty", action="store_true", dest="allow_empty",
                    help="don't abort if reverse-DNS yields 0 hostnames")
    rn.add_argument("--min-hosts", type=int, default=20, dest="min_hosts")
    rn.add_argument("--min-acc", type=float, default=0.7, dest="min_acc")

    fp = sub.add_parser("find", help="locate an IP or hostname")
    fp.add_argument("target")
    sub.add_parser("stats", help="corpus + reference counts")
    bp = sub.add_parser("bench", help="measure DNS signal vs IPinfo ground truth")
    bp.add_argument("--sample", type=int, default=20000)
    bp.add_argument("--legacy", action="store_true",
                    help="use the phase-1 DNS behaviour (for before/after comparison)")
    bp.add_argument("--min-p", type=float, default=0.0, dest="min_p",
                    help="lowest confidence threshold to report")
    sp = sub.add_parser("serve", help="run the HTTP API")
    sp.add_argument("--host", default="0.0.0.0")
    sp.add_argument("--port", type=int, default=8080)

    args = ap.parse_args(argv)
    conn = dbm.connect(args.db)
    {"init": cmd_init, "learn": cmd_learn, "learn-rules": cmd_learn_rules,
     "run": cmd_run, "find": cmd_find, "stats": cmd_stats, "bench": cmd_bench,
     "serve": cmd_serve}[args.cmd](conn, args)


if __name__ == "__main__":
    main()
