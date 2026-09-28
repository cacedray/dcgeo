"""`stats` — what a state DB holds, in depth.

Corpus coverage, the operators that dominate, the references, the lock
ledger (per run, per generation, per class), the dialects the engine
taught itself, which decision tables exist, and the recent runs. `--json`
gives the machine-readable form.
"""
from __future__ import annotations

import json
from collections import Counter

from ..hostname.domains import registered_domain
from ..store import db as dbm
from ..core import text as t


def gather(conn, db_path, top: int = 15) -> dict:
    """All statistics as one JSON-able dict (the single source both output
    forms print from)."""
    c = dbm.counts(conn)
    obs_host = conn.execute("SELECT COUNT(*) c FROM observation "
                            "WHERE hostname IS NOT NULL").fetchone()["c"]
    by_ver = {r["version"]: r["c"] for r in conn.execute(
        "SELECT version, COUNT(*) c FROM observation GROUP BY version")}
    span = conn.execute("SELECT MIN(first_seen) a, MAX(last_seen) b "
                        "FROM observation").fetchone()
    rcodes = {r["rcode"] or "(none)": r["c"] for r in conn.execute(
        "SELECT rcode, COUNT(*) c FROM observation GROUP BY rcode "
        "ORDER BY c DESC")}

    ops = Counter()
    for r in conn.execute("SELECT hostname FROM observation "
                          "WHERE hostname IS NOT NULL"):
        ops[registered_domain(r["hostname"])] += 1

    gaz = {r["type"]: r["c"] for r in conn.execute(
        "SELECT type, COUNT(*) c FROM gazetteer GROUP BY type")}

    locks_by_run = [dict(r) for r in conn.execute(
        "SELECT run_id, COUNT(*) n, SUM(generation=0) gen0, "
        "SUM(generation=1) gen1 FROM lock GROUP BY run_id")]
    from ..store.ledger import run_sort_key
    locks_by_run.sort(key=lambda r: run_sort_key(r["run_id"]))
    locks_by_class = [dict(r) for r in conn.execute(
        "SELECT generation, class, COUNT(*) n FROM lock "
        "GROUP BY generation, class ORDER BY n DESC")]

    from ..run import dialect
    dialects = dialect.top(conn, limit=top)
    n_dialect_ops = conn.execute(
        "SELECT COUNT(DISTINCT operator) c FROM dialect_rule").fetchone()["c"]

    from ..run import decision
    decision_runs = decision.runs(conn)

    runs = [dict(r) for r in conn.execute(
        "SELECT started, dump, report_path, summary FROM run_log "
        "ORDER BY id DESC LIMIT 5")]

    from pathlib import Path
    db_path = Path(db_path)
    return {
        "db_path": str(db_path),
        "db_bytes": db_path.stat().st_size if db_path.exists() else 0,
        "tables": c,
        "corpus": {
            "observations": c["observation"],
            "with_hostname": obs_host,
            "hostname_pct": round(100 * obs_host / c["observation"], 1)
                            if c["observation"] else 0.0,
            "ipv4": by_ver.get(4, 0),
            "ipv6": by_ver.get(6, 0),
            "rcodes": rcodes,
            "first_seen": span["a"],
            "last_seen": span["b"],
        },
        "top_operators": ops.most_common(top),
        "gazetteer_by_type": gaz,
        "locks": {"total": c["lock"], "by_run": locks_by_run,
                  "by_class": locks_by_class},
        "dialects": {"rules": c["dialect_rule"], "operators": n_dialect_ops,
                     "top": dialects},
        "templates": {"rows": c["naming_template"]},
        "decision_runs": decision_runs,
        "recent_runs": runs,
    }


def run(conn, args) -> None:
    from ..core import config
    s = gather(conn, args.db or config.DB_PATH, top=args.top)
    if args.json:
        print(json.dumps(s, indent=2, ensure_ascii=False, default=str))
        return

    L: list[str] = []
    w = L.append
    w(t.title("dcgeo STATS"))
    w(t.kv("db", f"{s['db_path']}  ({t.fmt_size(s['db_bytes'])})"))

    co = s["corpus"]
    w(t.section("CORPUS (observation table)"))
    w(t.kv("IPs observed", f"{co['observations']:,}   "
           f"(IPv4 {co['ipv4']:,} · IPv6 {co['ipv6']:,})"))
    w(t.kv("with hostname", f"{co['with_hostname']:,}   ({co['hostname_pct']}% "
           f"have reverse DNS)"))
    w(t.kv("resolver status", " · ".join(f"{k} {v:,}"
                                         for k, v in co["rcodes"].items())))
    w(t.kv("first / last seen", f"{co['first_seen']}  ->  {co['last_seen']}"))

    w(t.section(f"TOP {len(s['top_operators'])} OPERATORS (by hostnames)"))
    w(t.table([[d, f"{n:,}"] for d, n in s["top_operators"]],
              headers=("registered domain", "hosts")))

    w(t.section("REFERENCES"))
    w(t.kv("IXP prefixes", f"{s['tables']['ixp_prefix']:,}"))
    w(t.kv("facilities", f"{s['tables']['facility']:,}"))
    w(t.kv("networks (ASNs)", f"{s['tables']['network']:,}"))
    w(t.kv("BGP prefixes", f"{s['tables']['prefix_origin']:,}"))
    w(t.kv("gazetteer", "  ".join(f"{k}={v:,}" for k, v in
                                  sorted(s["gazetteer_by_type"].items()))
           or "empty — run `init`"))
    w(t.kv("blocked tokens", f"{s['tables']['token_block']:,} (frozen poison)"))
    w(t.kv("adjacency store", f"{s['tables']['edge']:,} edges · "
                              f"{s['tables']['node']:,} nodes"))

    lk = s["locks"]
    w(t.section(f"LOCK LEDGER ({lk['total']:,} rows)"))
    if lk["by_run"]:
        w(t.table([[r["run_id"], f"{r['n']:,}", f"{r['gen0']:,}",
                    f"{r['gen1']:,}"] for r in lk["by_run"]],
                  headers=("run", "locks", "gen-0", "gen-1")))
        w("")
        w(t.table([[r["generation"], r["class"], f"{r['n']:,}"]
                   for r in lk["by_class"]],
                  headers=("gen", "class", "locks")))
    else:
        w("   none yet — `indrun` / `run` fills it")

    d = s["dialects"]
    w(t.section(f"DIALECTS ({d['rules']:,} rules across {d['operators']:,} "
                f"operators — mined from gen-0 locks)"))
    if d["top"]:
        w(t.table([[r["operator"][:28], r["token"], r["city"][:18],
                    r["country"] or "", f"{r['n']:,}",
                    (f"{r['holdout_accuracy']:.0%}/{r['holdout_n']}"
                     if r["holdout_accuracy"] is not None else "—")]
                   for r in d["top"]],
                  headers=("operator", "token", "city", "cc", "n",
                           "holdout")))
    else:
        w("   none yet")
    w("")
    w(t.kv("naming templates", f"{s['templates']['rows']:,}"))

    w(t.section("DECISION TABLES"))
    if s["decision_runs"]:
        for r in s["decision_runs"]:
            w(t.kv("run", f"{r}   (python -m dcgeo --db ... decisions "
                          f"--run {r})"))
    else:
        w("   none yet")

    if s["recent_runs"]:
        w(t.section("RECENT RUNS"))
        for x in s["recent_runs"]:
            summ = {}
            try:
                summ = json.loads(x["summary"] or "{}")
            except json.JSONDecodeError:
                pass
            head = (f"{summ['locked']:,} locked of {summ['hop_ips']:,} IPs"
                    if isinstance(summ.get("locked"), int) else "")
            w(t.kv(x["started"] or "?", f"{x['dump']}  {head}"))
            w(t.kv("", f"-> {x['report_path']}", width=22))
    w("")
    w(t.rule())
    print("\n".join(L))
