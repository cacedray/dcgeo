"""The pipeline: dump in, lock funnel + decision table out — IPinfo enters only to compare.

Stages (both protocols share them; indrun.py wraps this with the
fresh-world setup):

    1. pass 0     context parse + path-union graph + probe path disks
                  (instruments, no cities; no truth touches anything)
    2. reverse-DNS  zdns with status + cache (collect/ptr.py)
    3. passes 1..N  the lock loop (lock.py): class+disk locks, dialect
                  mining from gen-0, G=1 inheritance — then a final
                  re-mine so the persisted lexicon includes late locks
    4. facility   rank PeeringDB buildings for confident gen-0 city locks
                  (brand/IXP certainty gate)
    4b. datacenters  every city claim -> PeeringDB buildings, the plain
                  cascade (near buildings -> exchange LAN -> origin AS):
                  one / multiple / not-in-peeringdb / no-asn / none
    5. compare    comparator DB opened NOW, not earlier: IPinfo tiers
                  over all verdicts AND over locks only, the
                  IPinfo-independent IXP-LAN tier (dns side, no
                  self-grading), and the per-IP adjudication
    6. decision   the table: one row per hop IP (run/decision.py)

The `run` protocol targets an EXISTING DB: stored dialects apply as
pass-1 evidence, this run's gen-0 locks extend the ledger, and the re-mine
pools locks across every run in the DB — that is the flywheel.
"""
from __future__ import annotations

import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from .. import __version__
from ..core import config
from ..prerun import read_place_tables
from ..hostname.domains import registered_domain
from ..hostname.gazetteer import norm
from ..collect import dumps as dumpmod, preload
from . import dialect, dialect_frozen
from . import datacenter, facility, lock, scoring
from .lock import _slim
from ..compare import grade
from ..core import text as t
from ..store import db as dbm, ledger as store
from ..compare import truth as truthmod
from . import decision, pass0


def _log(msg):
    print(msg, file=sys.stderr, flush=True)


def _utf8_stdio():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


# ----------------------------------------------------------------------
# stage 4: facilities for confident gen-0 city locks
# ----------------------------------------------------------------------
def facility_stage(conn, locks: dict, host_by_ip: dict,
                   min_p: float = 0.7, table=None) -> dict:
    """Rank buildings for gen-0 locks at/above min_p. City rows come from a
    prebuilt exact-norm index (the census pattern) — a lock city PeeringDB
    spells differently counts as 'no listing' here; this is a summary
    statistic, not the certainty gate. `table` records every rank result
    (decision group G)."""
    t0 = time.monotonic()
    facs_by_city = defaultdict(list)
    for f in conn.execute("SELECT fac_id, name, city, country, lat, lon, "
                          "org_id, org_name FROM facility"):
        if f["city"]:
            facs_by_city[(norm(f["city"]), (f["country"] or "").upper())].append(f)
    asns_by_dom: dict = {}
    stats = Counter()
    tops: Counter = Counter()
    certain_examples = []
    for ip in sorted(locks):
        L = locks[ip]
        if L["generation"] != 0 or not L["city"] or (L["p"] or 0) < min_p:
            continue
        stats["eligible"] += 1
        facs = facs_by_city.get((norm(L["city"]), (L["country"] or "").upper()))
        if not facs:
            stats["no_listing"] += 1
            if table is not None:
                table.facility(ip, None)
            continue
        host = host_by_ip.get(ip)
        dom = registered_domain(host) if host else ""
        if dom not in asns_by_dom:
            asns_by_dom[dom] = facility.domain_asns(conn, host or "")
        r = facility.rank(conn, L["city"], L["country"], hostname=host,
                          ip=ip, asns=asns_by_dom[dom], facs=facs)
        if table is not None:
            table.facility(ip, r)
        if r["certain"]:
            stats["certain"] += 1
            if len(certain_examples) < 5:
                certain_examples.append({"ip": ip, "statement": r["statement"]})
        else:
            stats["guess"] += 1
        if r["facilities"]:
            tops[r["facilities"][0]["name"]] += 1
    out = {**stats, "top_buildings": tops.most_common(8),
           "certain_examples": certain_examples,
           "seconds": round(time.monotonic() - t0)}
    _log(f"    facilities: {stats['eligible']:,} eligible locks -> "
         f"{stats['certain']:,} certain · {stats['guess']:,} guess · "
         f"{stats['no_listing']:,} no listing ({out['seconds']}s)")
    return out


# ----------------------------------------------------------------------
# stage 5: truth + grading
# ----------------------------------------------------------------------
def load_truth(db_path, scan_ips, args) -> tuple[dict, str, str]:
    """The answer key, AFTER prediction. Two ways in:
    --truth-db reuses an already-built truth DB (engineering shortcut,
    loudly stamped); default scans the chosen IPinfo dump into this DB's
    sibling truth file, exactly like v1."""
    if getattr(args, "truth_db", None):
        tconn = truthmod.connect(Path(args.truth_db))
        eps = truthmod.epochs(tconn)
        if not eps:
            raise SystemExit(f"--truth-db {args.truth_db}: no epochs inside")
        epoch = getattr(args, "epoch", None) or eps[-1]
        if epoch not in eps:
            raise SystemExit(f"--truth-db has epochs {eps}, not {epoch}")
        tmap = truthmod.load(tconn, epoch)
        note = (f"REUSED {Path(args.truth_db).name} epoch {epoch} "
                f"(engineering shortcut — NOT a paper run)")
        _log(f"    truth: {note} ({len(tmap):,} IPs)")
        return tmap, epoch, note
    from ..compare import ipinfo
    dump = getattr(args, "ipinfo", None)
    if not dump:
        found = dumpmod.discover("ipinfo")
        if not found:
            raise SystemExit("no IPinfo dump found — pass --ipinfo or "
                             "--truth-db")
        dump = found[0].path
        _log(f"    ipinfo      {Path(dump).name}  (newest of {len(found)})")
    tconn = truthmod.connect(truthmod.path_for(db_path))
    limit = getattr(args, "ipinfo_limit", 0)
    epoch, n = ipinfo.fill_truth(tconn, scan_ips, dump, limit)
    note = Path(dump).name + (f" PARTIAL:{limit}" if limit else "")
    _log(f"    truth: epoch {epoch}, {n:,} of {len(scan_ips):,} IPs")
    return truthmod.load(tconn, epoch), epoch, note


def ixp_dns_tier(conn, verdicts: dict, host_by_ip: dict,
                 dialects: dict) -> tuple[dict, dict] | None:
    """The IPinfo-independent tier: for IPs inside exchange LANs, re-score
    the NAMING side alone (dns + dialects, no ixp) and grade it against the
    LAN city — v1's no-self-grading construction, dialects included."""
    ixp_map = grade.ixp_truth(conn, verdicts)
    if not ixp_map:
        return None
    dns_only = {}
    for ip in ixp_map:
        cands = lock.dns_candidates(conn, host_by_ip.get(ip)) \
            + dialect.candidates(dialects, host_by_ip.get(ip))
        if not cands:
            continue
        v = scoring.fuse(cands)
        if v["located"]:
            dns_only[ip] = _slim(v)
    if not dns_only:
        return None
    return dns_only, ixp_map


# ----------------------------------------------------------------------
# the pipeline
# ----------------------------------------------------------------------
def pipeline(conn, db_path: Path, args, mode: str,
             indrun_inputs: dict | None = None, run_id: str | None = None,
             run_dir: Path | None = None) -> dict:
    """`run_id` is the run's one name (indrun passes the name its folder
    got); every file the run writes lands in `run_dir` prefixed with it —
    default output/runs/<run_id>/ (the `run` protocol's DB lives elsewhere,
    its report and decisions still get a run folder)."""
    _utf8_stdio()
    started = time.strftime("%Y-%m-%dT%H:%M:%S")
    run_id = run_id or store.new_run_id(mode)
    run_dir = Path(run_dir) if run_dir else config.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    timings: dict[str, float] = {}

    # The reference place tables are not optional: without them the
    # hostname decoders read nothing and the run would quietly score with
    # half a lexicon. Abort loudly instead (the audit's F13 rule).
    missing = read_place_tables.missing()
    if missing:
        raise SystemExit(
            f"\n  ABORT: reference tables missing ({', '.join(missing)}).\n"
            f"  The decoders read countries, ISO 3166-2 subdivisions, IATA\n"
            f"  city codes and CLLI heads from {read_place_tables.REFERENCE}.\n"
            f"  Build them once with:  python -m dcgeo reference --refresh")

    limit = getattr(args, "limit", 0)
    traces = getattr(args, "traces", None)       # indrun: the preload stage
    if traces is None:
        # the `run` protocol still reads ONE Atlas dump: a one-part set
        if getattr(args, "dump", None) is None:
            found = dumpmod.discover("traceroute")
            if not found:
                raise SystemExit("no traceroute dump found — pass --dump")
            args.dump = found[0].path
            _log(f"    traceroute  {Path(args.dump).name}  "
                 f"(newest of {len(found)})")
        traces = preload.from_dump(args.dump, limit)
    stem = traces.label
    _log(f"    trace set -> {traces.write_files(run_dir / run_id)}")

    # ---------------- 1. pass 0: instruments ---------------------------
    _log("=== 1. pass 0 — instruments (graph + path disks, no cities) ===")
    t0 = time.monotonic()
    p0 = pass0.build(conn, traces,
                     probes_path=getattr(args, "probes", None))
    ips = sorted(traces.hop_ips())
    timings["pass0"] = time.monotonic() - t0
    # the decision table: one row per unique hop IP, every stage from here
    # on records what it did with the IP (decision.py)
    table = decision.DecisionTable(run_id, ips)
    # group J: each IP's role in this trace set, and what the DB knew about
    # it BEFORE this run (read now: reverse-DNS upserts the corpus and the
    # lock loop re-mines the dialects)
    roles = traces.roles()
    table.roles(roles)
    prior = store.prior_state(conn, run_id, ips)
    table.prior(prior)
    if prior:
        m = prior["meta"]
        _log(f"    prior: {m['naming_rules_at_start']:,} naming rules · "
             f"{m['ledger_locks_at_start']:,} ledger locks · "
             f"{len(prior['seen']):,} of these IPs already in the corpus")

    # ---------------- 2. reverse DNS -----------------------------------
    _log("=== 2. reverse-DNS (zdns, status recorded) ===")
    t0 = time.monotonic()
    host_by_ip, status_by_ip, resolver_stats, cache_note = pass0.resolve(
        conn, ips, stem, limit, getattr(args, "fresh", False))
    resolved = sum(1 for ip in ips if host_by_ip.get(ip))
    table.resolved(host_by_ip, status_by_ip, resolver_stats)
    timings["resolve"] = time.monotonic() - t0
    _log(f"    {resolved:,}/{len(ips):,} hop IPs have a PTR "
         f"({cache_note}, {t.fmt_dur(timings['resolve'])})")
    if resolved == 0 and not getattr(args, "allow_empty", False):
        raise SystemExit(
            "\n  ABORT: reverse-DNS produced 0 hostnames -- zdns isn't "
            "working.\n  A DNS-blind run only measures IXP + physics and is "
            "not comparable. (--allow-empty to force.)")

    # ---------------- 3. the lock loop ---------------------------------
    _log("=== 3. passes 1..N — lock loop + dialect write-back ===")
    t0 = time.monotonic()
    dst_ips = {ip for ip, r in roles.items() if r and r[0]}
    locks, verdicts, snapshots = lock.run_passes(conn, ips, host_by_ip,
                                                 run_id, table=table,
                                                 dst_ips=dst_ips)
    store.write_locks(conn, run_id, locks)
    remine = dialect.mine(conn, locks, host_by_ip, run_id)
    _log(f"    final re-mine over the full ledger: {remine['stored']:,} "
         f"dialect rules persisted ({remine['teach_locks']:,} teach locks)")
    table.dialects(conn, dialect.load(conn), locks)
    timings["lock"] = time.monotonic() - t0

    # ---------------- 4. facilities ------------------------------------
    fac_stats: dict = {}
    if not getattr(args, "no_facilities", False):
        _log("=== 4. facility rank on confident gen-0 city locks ===")
        t0 = time.monotonic()
        fac_stats = facility_stage(conn, locks, host_by_ip,
                                   min_p=getattr(args, "fac_min_p", 0.7),
                                   table=table)
        timings["facility"] = time.monotonic() - t0

    # ---------------- 4b. datacenters -----------------------------------
    dc_stats: dict = {}
    if not getattr(args, "no_datacenters", False):
        _log("=== 4b. datacenters — every city claim -> PeeringDB buildings ===")
        t0 = time.monotonic()
        dc_stats = datacenter.stage(conn, verdicts, locks, n_ips=len(ips),
                                    table=table)
        timings["datacenters"] = time.monotonic() - t0

    # ---------------- 5. grade -----------------------------------------
    _log("=== 5. grade — truth opened AFTER prediction ===")
    t0 = time.monotonic()
    truth_map, epoch, truth_note = load_truth(db_path, ips, args)
    appearances = {r["ip"]: r["appearances"] for r in conn.execute(
        "SELECT ip, appearances FROM node")}
    tiers = {}
    tiers[f"ipinfo {epoch} — all verdicts"] = grade.grade_tier(
        conn, verdicts, truth_map, host_by_ip, appearances=appearances)
    locks_slim = {ip: verdicts[ip] for ip in locks if ip in verdicts}
    tiers[f"ipinfo {epoch} — LOCKS only"] = grade.grade_tier(
        conn, locks_slim, truth_map, host_by_ip, appearances=appearances)
    dialects_now = dialect.load(conn)
    ixp_side = ixp_dns_tier(conn, verdicts, host_by_ip, dialects_now)
    if ixp_side:
        dns_only, ixp_map = ixp_side
        tiers["ixp-LAN (ipinfo-independent, dns side)"] = grade.grade_tier(
            conn, dns_only, ixp_map, host_by_ip, appearances=appearances)
    # the comparison columns of the decision table: IPinfo's claim next to
    # ours, agreement at the claim's level, and who fits the disk
    bulk_flagged, _cells = grade.bulk_default_ips(truth_map, host_by_ip,
                                                  verdicts)
    adjudication = table.compare(conn, epoch, truth_map, verdicts,
                                 bulk_flagged)
    _log("    adjudication: " + " · ".join(f"{k} {v:,}" for k, v in
                                           adjudication.most_common()))
    timings["grade"] = time.monotonic() - t0

    # ---------------- 6. the decision table ----------------------------
    _log("=== 6. decision table — one row per hop IP ===")
    t0 = time.monotonic()
    dec = table.write(conn, verdicts, locks, out_dir=run_dir, manifest={
        "mode": mode, "dump": traces.label, "limit": limit,
        "traces": traces.summary(), "resolution": cache_note, "truth_epoch": epoch,
        "truth_note": truth_note, "indrun_inputs": indrun_inputs})
    timings["decisions"] = time.monotonic() - t0
    _log(f"    {dec['rows']:,} rows × {dec['columns']} columns -> "
         f"{dec['csv']} ({dec['seconds']}s) · status: "
         + " · ".join(f"{k} {v:,}" for k, v in
                      sorted(dec["status"].items(), key=lambda kv: -kv[1])))

    # ---------------- report -------------------------------------------
    manifest = {
        "decisions": {k: v for k, v in dec.items() if k != "status"},
        "decision_status": dec["status"],
        "adjudication": dict(adjudication),
        "engine": "dcgeo", "version": __version__, "mode": mode,
        "run_id": run_id,
        "dump": traces.label, "limit": limit, "traces": traces.summary(),
        "context": p0.get("context"), "graph": p0.get("graph"),
        "probes": p0.get("probes"),
        "resolver": resolver_stats, "cache": cache_note,
        "truth": {"epoch": epoch, "note": truth_note},
        "passes": snapshots, "dialects": remine,
        "frozen_dialects": [f"{op}:{tok} -> {city}, {cc}"
                            for op, tok, city, cc, _lat, _lon
                            in dialect_frozen.RULES],
        "t_schedule": config.T_SCHEDULE,
        "lock_classes": sorted(config.LOCK_CLASSES),
        "indrun_inputs": indrun_inputs,
        "timings": {k: round(v, 1) for k, v in timings.items()},
    }
    write_run_json(run_dir / f"{run_id}.run.json", run_id, mode, epoch,
                   traces, prior, getattr(args, "from_run", None))
    summary = _report(conn, args, manifest, ips, resolved, host_by_ip,
                      verdicts, locks, snapshots, tiers, fac_stats,
                      appearances, started, stem, run_id, db_path,
                      run_dir, dc_stats=dc_stats)
    conn.execute(
        "INSERT INTO run_log(started,finished,dump,args,report_path,summary,"
        "manifest) VALUES (?,?,?,?,?,?,?)",
        (started, time.strftime("%Y-%m-%dT%H:%M:%S"), traces.label,
         json.dumps({"engine": "dcgeo", "mode": mode, "limit": limit}),
         summary["report_path"], json.dumps(summary["headline"], default=str),
         json.dumps(manifest, default=str)))
    conn.commit()
    return summary


def write_run_json(path: Path, run_id: str, mode: str, epoch, traces,
                   prior: dict | None, base_run: str | None) -> Path:
    """<run>.run.json — the run's facts that are not per IP or per source:
    identity, the trace-set totals, and the prior knowledge it started from
    (null = fresh DB). Small and object-shaped on purpose; per-IP facts live
    in decisions.csv, per-source ones in preload.csv."""
    m = traces.meta
    pm = (prior or {}).get("meta")
    doc = {
        "run_id": run_id, "mode": mode, "dcgeo": __version__,
        "ipinfo_epoch": epoch,
        "traces": {"traces": int(m.get("traces") or 0),
                   "reached": int(m.get("reached_traces") or 0),
                   "hop_slots": int(m.get("hop_slots") or 0),
                   "no_reply": int(m.get("no_reply") or 0),
                   "sources": m.get("sources") or []},
        "prior": None if not pm else {
            "base_run": base_run or (list(pm["ledger_runs"])[-1]
                                     if pm["ledger_runs"] else None),
            "naming_rules_at_start": pm["naming_rules_at_start"],
            "ledger_locks_at_start": pm["ledger_locks_at_start"],
            "ledger_runs": pm["ledger_runs"],
            "corpus_ips_at_start": pm["observations"]},
    }
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return path


# ----------------------------------------------------------------------
# rendering
# ----------------------------------------------------------------------
def _report(conn, args, manifest, ips, resolved, host_by_ip, verdicts,
            locks, snapshots, tiers, fac_stats, appearances, started,
            stem, run_id, db_path, run_dir, dc_stats=None) -> dict:
    report_path = run_dir / f"{run_id}.report.txt"
    lines: list[str] = []

    def out(s=""):
        print(s)
        lines.append(s)

    ctx = manifest.get("context") or {}
    gen0 = sum(1 for L in locks.values() if L["generation"] == 0)
    gen1 = len(locks) - gen0
    by_class = Counter(L["class"] for L in locks.values())
    occ_total = sum(appearances.values()) or None
    occ_lock = sum(appearances.get(ip, 0) for ip in locks)

    out(t.title("dcgeo RUN REPORT — lock loop + dialects"))
    out(t.kv("run", f"{run_id} · started {started}"))
    out(t.kv("engine", f"dcgeo {manifest['version']}"))
    out(t.kv("mode", manifest["mode"] + (" — fresh world, mined dialects "
                                         "start EMPTY" if manifest["mode"] ==
                                         "indrun" else " — flywheel DB")))
    out(t.kv("traceroutes", manifest["dump"]))
    for p in manifest.get("traces") or []:
        out(t.kv(f"  {p['source']}", f"{p['window']} · {p['obtained']} · "
                 f"{p['traces']:,} traces"
                 + (f" · {p['vantages']:,} vantages" if p["vantages"] else "")))
    out(t.kv("truth", f"epoch {manifest['truth']['epoch']} — "
             f"{manifest['truth']['note']} — AFTER prediction only"))
    ind = manifest.get("indrun_inputs")
    if ind:
        for k, v in ind.items():
            out(t.kv(f"  {k}", v))
    out(t.kv("T schedule", ", ".join(f"{x:.2f}" for x in config.T_SCHEDULE)
             + f" · lock classes: {', '.join(manifest['lock_classes'])}"))
    out(t.kv("probe screen", "OFF by design — no IPinfo before grading; "
             "probes trusted net of anycast physics"))
    out(t.kv("timings", " · ".join(f"{k} {t.fmt_dur(v)}"
                                   for k, v in manifest["timings"].items())))

    out(t.section("1. THE FUNNEL"))
    if ctx:
        out(t.kv("traceroutes", f"{ctx.get('traces', 0):,}  (hop slots "
                 f"{ctx.get('hop_slots', 0):,}, no-reply "
                 f"{ctx.get('no_reply', 0):,})"))
    out(t.kv("unique hop IPs (public)", f"{len(ips):,}"))
    out(t.kv("has PTR", f"{resolved:,}  ({t.pct(resolved, len(ips))})"))
    out(t.kv("signal fired (verdicts)", f"{len(verdicts):,}  "
             f"({t.pct(len(verdicts), len(ips))})"))
    out(t.kv("LOCKED", f"{len(locks):,}  ({t.pct(len(locks), len(ips))} of "
             f"IPs" + (f" · {t.pct(occ_lock, occ_total)} of occurrences)"
                       if occ_total else ")")))
    out(t.kv("  generation 0 / 1", f"{gen0:,} / {gen1:,}"))
    out(t.kv("  by class", " · ".join(f"{c} {n:,}"
                                      for c, n in by_class.most_common())))

    out(t.section("2. PASSES (per-pass lock snapshot)"))
    out(t.table([[s["pass"], f"{s['T']:.2f}", f"{s['new_gen0']:,}",
                  f"{s['new_gen1']:,}", f"{s['locked_total']:,}"]
                 for s in snapshots],
                headers=("pass", "T", "new gen-0", "new gen-1", "locked")))

    out(t.section("3. DIALECTS (mined from gen-0 locks — never IPinfo)"))
    d = manifest["dialects"]
    out(t.kv("teach-eligible locks", f"{d['teach_locks']:,} "
             f"(gen-0, class != dialect_rule, pooled across runs)"))
    out(t.kv("rules stored", f"{d['stored']:,} of {d['candidates']:,} "
             f"candidates (n>={config.DIALECT_MIN_N}, purity>="
             f"{config.DIALECT_PURITY:.0%}, holdout-on-locks>="
             f"{config.DIALECT_MIN_ACC:.0%})"))
    out(t.kv("frozen seed", " · ".join(
        f"{op}:{tok} -> {city}, {cc}" for op, tok, city, cc, _lat, _lon
        in dialect_frozen.RULES) + " — code overlay at load(), never "
        "mined, never teaches"))
    tops = dialect.top(conn)
    if tops:
        out("")
        out(t.table([[r["operator"][:26], r["token"], r["city"][:18],
                      r["country"] or "", f"{r['n']:,}",
                      f"{r['purity']:.0%}",
                      (f"{r['holdout_accuracy']:.0%}/{r['holdout_n']}"
                       if r["holdout_accuracy"] is not None else "—")]
                     for r in tops],
                    headers=("operator", "token", "city", "cc", "n",
                             "purity", "holdout")))

    if fac_stats:
        out(t.section("4. FACILITIES (gen-0 city locks, p>=0.7)"))
        out(t.kv("ranked", f"{fac_stats.get('eligible', 0):,} locks -> "
                 f"certain {fac_stats.get('certain', 0):,} · guess "
                 f"{fac_stats.get('guess', 0):,} · no PeeringDB listing "
                 f"{fac_stats.get('no_listing', 0):,}"))
        for name, n in fac_stats.get("top_buildings", [])[:5]:
            out(t.kv("  top", f"{name}  ×{n:,}"))

    if dc_stats:
        out(t.section("4b. DATACENTERS (every city claim, run/datacenter.py)"))
        for line in datacenter.render(dc_stats):
            out(line)

    out(t.section("5. RESULTS BY TRUTH TIER (never blended)"))
    for name, tier in tiers.items():
        out("")
        out(f"   ── {name} " + "─" * max(0, 54 - len(name)))
        out(t.kv("graded", f"{tier['graded']:,} of {tier['n_truth']:,} "
                 f"truth-covered — by level: "
                 + ", ".join(f"{k} {v:,}" for k, v in
                             sorted(tier["graded_by_level"].items()))))
        hl = tier["headline_p70"]
        if hl.get("n"):
            s = (f"exact {hl['exact']:.1%} · metro {hl['metro']:.1%} "
                 f"(n={hl['n']:,})")
            if "exact_bulk_controlled" in hl:
                s += f" · bulk-controlled {hl['exact_bulk_controlled']:.1%}"
            out(t.kv("p>=0.7", s))
        if tier["median_err_km"] is not None:
            out(t.kv("median error", f"{tier['median_err_km']:,.0f} km"))
        pr = [r for r in tier["pr_curve"] if r["thr"] in (0.0, 0.5, 0.7, 0.9)]
        out("")
        out(t.table([[f"p>={r['thr']:.2f}", f"{r['n']:,}",
                      f"{r['exact']:.1%}" if r["exact"] is not None else "-",
                      f"{r['metro']:.1%}" if r["metro"] is not None else "-"]
                     for r in pr],
                    headers=("threshold", "graded", "exact", "metro")))
        combos = tier["combos"][:6]
        if combos:
            out("")
            out(t.table([[c["combo"][:40], f"{c['n']:,}",
                          f"{c['mean_p']:.2f}", f"{c['exact']:.1%}",
                          f"{c['gap_pp']:+.1f} pp"] for c in combos],
                        headers=("evidence combo", "n", "claimed", "exact",
                                 "gap")))

    dec = manifest.get("decisions") or {}
    if dec:
        out(t.section("6. DECISION TABLE (one row per hop IP)"))
        out(t.kv("rows × columns", f"{dec['rows']:,} × {dec['columns']}"))
        st = manifest.get("decision_status") or {}
        out(t.kv("status", " · ".join(f"{k} {v:,}" for k, v in
                                      sorted(st.items(), key=lambda kv: -kv[1]))))
        adj = manifest.get("adjudication") or {}
        out(t.kv("vs IPinfo", " · ".join(f"{k} {v:,}" for k, v in
                                         sorted(adj.items(),
                                                key=lambda kv: -kv[1]))))

    out(t.section("7. FILES"))
    out(t.kv("this report", report_path))
    out(t.kv("state db", db_path))
    if dec:
        out(t.kv("decisions", dec["csv"]))
        out(t.kv("  manifest", dec["manifest"]))
    out("")
    out(t.rule())

    report_path.write_text("\n".join(lines), encoding="utf-8")
    headline = {
        "run_id": run_id, "mode": manifest["mode"],
        "hop_ips": len(ips), "resolved": resolved,
        "verdicts": len(verdicts), "locked": len(locks),
        "gen0": gen0, "gen1": gen1, "by_class": dict(by_class),
        "passes": snapshots, "dialect_rules": d["stored"],
        "facilities": {k: v for k, v in (fac_stats or {}).items()
                       if k != "certain_examples"},
        "datacenters": dc_stats or {},
        "tiers": {name: grade.strip_rows(tier) for name, tier in tiers.items()},
        "decisions": manifest.get("decisions"),
        "decision_status": manifest.get("decision_status"),
        "adjudication": manifest.get("adjudication"),
    }
    report_path.with_suffix(".json").write_text(
        json.dumps({"manifest": manifest, "summary": headline}, indent=2,
                   default=str), encoding="utf-8")
    _log(f"\nsaved {report_path}")
    return {"report_path": str(report_path), "headline": headline}


# ----------------------------------------------------------------------
# the `run` protocol (flywheel on an existing v2 DB)
# ----------------------------------------------------------------------
def _base_db(ref: str) -> tuple[str, Path]:
    """--from: a run name under output/runs/, a run folder, or a .db file
    -> (base run name, its DB)."""
    p = Path(ref)
    if p.suffix == ".db" and p.exists():
        return p.stem, p
    folder = p if p.is_dir() else config.RUNS / ref
    db = folder / f"{folder.name}.db"
    if not db.exists():
        raise SystemExit(f"--from {ref}: no run DB at {db}")
    return folder.name, db


def run(args) -> None:
    run_id = run_dir = None
    if getattr(args, "from_run", None):
        # a warm start: the base run's DB is COPIED into this run's own
        # folder, so the base stays untouched and the folder holds the
        # whole world the run worked in
        if args.db:
            raise SystemExit("--from makes the run its own DB copy; drop --db")
        base_name, base_db = _base_db(args.from_run)
        args.from_run = base_name
        run_id = store.new_run_id("run")
        run_dir = config.RUNS / run_id
        run_dir.mkdir(parents=True, exist_ok=False)
        db_path = run_dir / f"{run_id}.db"
        t0 = time.monotonic()
        store.copy_db(base_db, db_path)
        _log(f"=== 0. warm start — {base_name} copied -> {db_path.name} "
             f"({db_path.stat().st_size / 1e9:.2f} GB, "
             f"{time.monotonic() - t0:,.0f}s) ===")
    else:
        db_path = Path(args.db) if args.db else config.DB_PATH
    conn = dbm.connect(db_path)
    if conn.execute("SELECT COUNT(*) c FROM gazetteer").fetchone()["c"] == 0:
        _log("=== 0. empty DB — building references (newest local dumps) ===")
        found_pdb = dumpmod.discover("peeringdb")
        found_bgp = dumpmod.discover("bgp")
        store.build_references(
            conn,
            pdb_dump=found_pdb[0].path if found_pdb else None,
            bgp_tables=[found_bgp[0].path] if found_bgp else None,
            log=_log)
    if getattr(args, "sources", None):
        # a multi-source trace set, each part pinned where asked — the same
        # preload stage indrun uses (collect/preload.py)
        pins = preload.parse_pins(args.pin)
        sources = [s.strip() for s in args.sources.split(",") if s.strip()]
        _log(f"=== 0. preload — traceroutes ({', '.join(sources)}) ===")
        args.traces = preload.build(sources, getattr(args, "limit", 0),
                                    offline=args.offline, dump=args.dump,
                                    pins=pins)
    pipeline(conn, db_path, args, mode="run", run_id=run_id, run_dir=run_dir)
