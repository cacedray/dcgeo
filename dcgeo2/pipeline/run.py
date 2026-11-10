"""Run the whole pipeline.

    0. trace set    every traceroute source -> context parts (ingest/trace_set.py)
    1. pass 0       path graph and probe disks, no cities yet
    2. reverse DNS  zdns, cached per trace set
    3. lock loop    locks, dialect mining, inheritance (pipeline/locking.py)
    4. buildings    ranked PeeringDB buildings for confident locks, then the
                    datacenter step for every city claim
    5. evaluation   IPinfo opened only now (evaluation/compare.py)
    6. export       decision table, report, run.json

Two ways to run it:
    indrun  a fresh database: references from the chosen dumps, no rules
    run     an existing database (the flywheel, or a copy of a finished run
            with --from): its rules apply, its locks teach the next mining
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import __version__, settings, text
from ..evaluation.compare import compare_with_ipinfo
from ..export import run_report
from ..export.decision_table import DecisionTable
from ..ingest import dump_files, place_tables, references, reverse_dns
from ..ingest.probe_disks import build_probe_disks
from ..ingest.trace_set import build_trace_set, parse_pins, single_atlas_dump
from ..storage import graph, ledger
from ..storage.database import connect
from ..text import log
from . import dialects
from .datacenters import place_in_datacenters
from .facilities import rank_locked_buildings
from .locking import run_lock_loop


@dataclass
class RunState:
    """What one run knows about itself while it runs."""
    run_id: str
    folder: Path
    db_path: Path
    mode: str
    started: str
    trace_set: object
    ips: list = field(default_factory=list)
    host_by_ip: dict = field(default_factory=dict)
    resolved: int = 0
    locks: dict = field(default_factory=dict)
    verdicts: dict = field(default_factory=dict)
    snapshots: list = field(default_factory=list)


def _choose(kind: str, explicit, pinned=None) -> Path | None:
    """An input file (flag > environment pin > newest local), logged when it
    was picked as the newest."""
    if explicit or pinned:
        return dump_files.choose_input(kind, explicit, pinned)
    found = dump_files.discover(kind)
    if not found:
        return None
    log(f"    {kind:<11} {found[0].path.name}  (newest of {len(found)} found)")
    return found[0].path


def _require_reference_tables() -> None:
    missing = place_tables.missing()
    if missing:
        raise SystemExit(
            f"\n  ABORT: reference tables missing ({', '.join(missing)}).\n"
            f"  The hostname readers need countries, ISO 3166-2 subdivisions,\n"
            f"  IATA city codes and CLLI cities from {place_tables.TABLES}.\n"
            f"  Build them once with:  python -m dcgeo2 reference --refresh")


def run_pipeline(conn, run: RunState, args, probes_path: Path | None,
                 fresh_resolution: bool, indrun_inputs: dict | None = None) -> dict:
    """Stages 1-6 on an open database."""
    _require_reference_tables()
    limit = getattr(args, "limit", 0)
    trace_set = run.trace_set
    run.folder.mkdir(parents=True, exist_ok=True)
    timings: dict[str, float] = {}
    log(f"    trace set -> {trace_set.write_files(run.folder / run.run_id)}")

    log("=== 1. pass 0 — instruments (graph + path disks, no cities) ===")
    started = time.monotonic()
    edges_tsv, nodes_tsv, disks_tsv = trace_set.derive_graph()
    graph_stats = graph.load(conn, edges_tsv, nodes_tsv, trace_set.days,
                             occurrence_files=trace_set.occurrence_files)
    probe_stats = build_probe_disks(conn, disks_tsv, probes_path,
                                    vantages=trace_set.vantages)
    run.ips = sorted(trace_set.hop_ips(nodes_tsv))
    timings["pass0"] = time.monotonic() - started

    table = DecisionTable(run.run_id, run.ips)
    roles = trace_set.roles()
    table.record_roles(roles)
    # read before reverse DNS updates the hostname corpus
    prior = ledger.prior_state(conn, run.run_id, run.ips)
    table.record_prior(prior)
    if prior:
        m = prior["meta"]
        log(f"    prior: {m['naming_rules_at_start']:,} naming rules · "
            f"{m['ledger_locks_at_start']:,} ledger locks · "
            f"{len(prior['seen']):,} of these IPs already in the corpus")

    log("=== 2. reverse-DNS (zdns, status recorded) ===")
    started = time.monotonic()
    host_by_ip, status_by_ip, resolver_stats, cache_note = reverse_dns.resolve_with_cache(
        conn, run.ips, trace_set.label, limit, fresh_resolution)
    run.host_by_ip = host_by_ip
    run.resolved = sum(1 for ip in run.ips if host_by_ip.get(ip))
    table.record_resolution(host_by_ip, status_by_ip, resolver_stats)
    timings["resolve"] = time.monotonic() - started
    log(f"    {run.resolved:,}/{len(run.ips):,} hop IPs have a PTR "
        f"({cache_note}, {text.duration(timings['resolve'])})")
    if run.resolved == 0 and not getattr(args, "allow_empty", False):
        raise SystemExit(
            "\n  ABORT: reverse-DNS produced 0 hostnames — zdns is not working.\n"
            "  A run without names only measures exchanges and physics and is\n"
            "  not comparable. (--allow-empty to run anyway.)")

    log("=== 3. passes 1..N — lock loop + dialect write-back ===")
    started = time.monotonic()
    destinations = {ip for ip, role in roles.items() if role and role[0]}
    run.locks, run.verdicts, run.snapshots = run_lock_loop(
        conn, run.ips, host_by_ip, run.run_id, table=table,
        destinations=destinations)
    ledger.write_locks(conn, run.run_id, run.locks)
    final_mining = dialects.mine_rules(conn, run.locks, host_by_ip, run.run_id)
    log(f"    final re-mine over the full ledger: {final_mining['stored']:,} "
        f"dialect rules persisted ({final_mining['teach_locks']:,} teach locks)")
    table.record_dialects(conn, dialects.load_rules(conn), run.locks)
    timings["lock"] = time.monotonic() - started

    fac_stats: dict = {}
    if not getattr(args, "no_facilities", False):
        log("=== 4. facility rank on confident gen-0 city locks ===")
        started = time.monotonic()
        fac_stats = rank_locked_buildings(conn, run.locks, host_by_ip,
                                          min_p=getattr(args, "fac_min_p", 0.7),
                                          table=table)
        timings["facility"] = time.monotonic() - started

    dc_stats: dict = {}
    if not getattr(args, "no_datacenters", False):
        log("=== 4b. datacenters — every city claim -> PeeringDB buildings ===")
        started = time.monotonic()
        dc_stats = place_in_datacenters(conn, run.verdicts, run.locks,
                                        n_ips=len(run.ips), table=table)
        timings["datacenters"] = time.monotonic() - started

    log("=== 5. grade — truth opened AFTER prediction ===")
    started = time.monotonic()
    comparison = compare_with_ipinfo(
        conn, run.db_path, run.ips, run.verdicts, run.locks, host_by_ip, table,
        ipinfo_dump=getattr(args, "ipinfo", None),
        ipinfo_limit=getattr(args, "ipinfo_limit", 0),
        truth_db_path=getattr(args, "truth_db", None),
        epoch=getattr(args, "epoch", None))
    timings["grade"] = time.monotonic() - started

    log("=== 6. decision table — one row per hop IP ===")
    started = time.monotonic()
    written = table.write(conn, run.verdicts, run.locks, out_dir=run.folder, manifest={
        "mode": run.mode, "dump": trace_set.label, "limit": limit,
        "traces": trace_set.summary(), "resolution": cache_note,
        "truth_epoch": comparison["epoch"], "truth_note": comparison["note"],
        "indrun_inputs": indrun_inputs})
    timings["decisions"] = time.monotonic() - started
    log(f"    {written['rows']:,} rows × {written['columns']} columns -> "
        f"{written['csv']} ({written['seconds']}s) · status: "
        + " · ".join(f"{k} {v:,}" for k, v in
                     sorted(written["status"].items(), key=lambda kv: -kv[1])))

    manifest = {
        "decisions": {k: v for k, v in written.items() if k != "status"},
        "decision_status": written["status"],
        "adjudication": dict(comparison["adjudication"]),
        "engine": "dcgeo", "version": __version__, "mode": run.mode,
        "run_id": run.run_id,
        "dump": trace_set.label, "limit": limit, "traces": trace_set.summary(),
        "context": trace_set.meta, "graph": graph_stats, "probes": probe_stats,
        "resolver": resolver_stats, "cache": cache_note,
        "truth": {"epoch": comparison["epoch"], "note": comparison["note"]},
        "passes": run.snapshots, "dialects": final_mining,
        "frozen_dialects": dialects.seed_rule_labels(),
        "t_schedule": settings.T_SCHEDULE,
        "lock_classes": sorted(settings.LOCK_CLASSES),
        "indrun_inputs": indrun_inputs,
        "timings": {k: round(v, 1) for k, v in timings.items()},
    }
    run_report.write_run_json(run.folder / f"{run.run_id}.run.json", run.run_id,
                              run.mode, comparison["epoch"], trace_set, prior,
                              getattr(args, "from_run", None))
    summary = run_report.write_report(conn, run, manifest, comparison,
                                      fac_stats, dc_stats)
    conn.execute(
        "INSERT INTO run_log(started,finished,dump,args,report_path,summary,"
        "manifest) VALUES (?,?,?,?,?,?,?)",
        (run.started, time.strftime("%Y-%m-%dT%H:%M:%S"), trace_set.label,
         json.dumps({"engine": "dcgeo", "mode": run.mode, "limit": limit}),
         summary["report_path"], json.dumps(summary["headline"], default=str),
         json.dumps(manifest, default=str)))
    conn.commit()
    return summary


def _source_names(args) -> list[str]:
    return [s.strip() for s in (args.sources or "").split(",") if s.strip()]


def independent_run(args) -> None:
    """`indrun`: a new database that starts with no rules and no locks."""
    run_id = ledger.new_run_id("indrun")
    sources = _source_names(args)
    log(f"=== 0. preload — traceroutes ({', '.join(sources)}) ===")
    trace_set = build_trace_set(sources, getattr(args, "limit", 0),
                                offline=args.offline, atlas_dump=args.dump,
                                pins=parse_pins(args.pin))

    log("=== independent run — static inputs (newest BY NAME wins) ===")
    peeringdb = _choose("peeringdb", args.peeringdb, settings.PEERINGDB)
    if peeringdb is None:
        raise SystemExit("indrun: no PeeringDB dump found — pass --peeringdb")
    bgp_table = _choose("bgp", args.bgp, settings.BGP_ORIGINS)
    probes = _choose("probes", args.probes, settings.PROBES)
    if probes is None:
        raise SystemExit("indrun: no probe archive found — locks need probe "
                         "disks (python -m dcgeo2 fetch probes)")

    db_path = Path(args.db) if args.db else settings.RUNS / run_id / f"{run_id}.db"
    conn = connect(db_path)
    if not ledger.is_fresh(conn):
        raise SystemExit(f"indrun: {db_path} already holds data; an independent "
                         f"run starts from nothing. Pass a new --db path, or none.")
    log(f"    fresh db    {db_path}")

    log("=== references from the chosen dumps + frozen poison list ===")
    references.build_references(conn, peeringdb, bgp_table)

    fresh_resolution = not getattr(args, "use_cache", False)
    if not fresh_resolution:
        log("    NOTE: --use-cache — reusing cached PTR resolution "
            "(engineering shortcut, stamped in the manifest)")
    inputs = {
        "traceroutes": " + ".join(f"{p['source']} {p['window']} ({p['obtained']})"
                                  for p in trace_set.summary()),
        "peeringdb": peeringdb.name,
        "bgp": bgp_table.name if bgp_table else "none — fac_bgp silent",
        "probes": probes.name,
        "resolution": "live zdns" if fresh_resolution else "cache (SHORTCUT)",
        "dialects_at_start": "EMPTY (fresh world)",
    }
    run = RunState(run_id, db_path.parent, db_path, "indrun",
                   time.strftime("%Y-%m-%dT%H:%M:%S"), trace_set)
    run_pipeline(conn, run, args, probes, fresh_resolution, indrun_inputs=inputs)
    log(f"\nthe run's database is kept: {db_path}")


def _base_database(reference: str) -> tuple[str, Path]:
    """--from: a run name under output/runs/, a run folder or a .db file."""
    path = Path(reference)
    if path.suffix == ".db" and path.exists():
        return path.stem, path
    folder = path if path.is_dir() else settings.RUNS / reference
    db = folder / f"{folder.name}.db"
    if not db.exists():
        raise SystemExit(f"--from {reference}: no run database at {db}")
    return folder.name, db


def flywheel_run(args) -> None:
    """`run`: continue on an existing database (or a copy of one with --from)."""
    if args.pin and not args.sources:
        raise SystemExit("--pin needs --sources; without --sources `run` reads "
                         "one Atlas dump (choose it with --dump)")
    run_id = folder = None
    if getattr(args, "from_run", None):
        if args.db:
            raise SystemExit("--from makes the run its own database copy; drop --db")
        base_name, base_db = _base_database(args.from_run)
        args.from_run = base_name
        run_id = ledger.new_run_id("run")
        folder = settings.RUNS / run_id
        folder.mkdir(parents=True, exist_ok=False)
        db_path = folder / f"{run_id}.db"
        started = time.monotonic()
        ledger.copy_database(base_db, db_path)
        log(f"=== 0. warm start — {base_name} copied -> {db_path.name} "
            f"({db_path.stat().st_size / 1e9:.2f} GB, "
            f"{time.monotonic() - started:,.0f}s) ===")
    else:
        db_path = Path(args.db) if args.db else settings.DB_PATH
    conn = connect(db_path)

    if conn.execute("SELECT COUNT(*) c FROM gazetteer").fetchone()["c"] == 0:
        log("=== 0. empty DB — building references (newest local dumps) ===")
        references.build_references(
            conn, dump_files.choose_input("peeringdb", None, settings.PEERINGDB),
            dump_files.choose_input("bgp", None, settings.BGP_ORIGINS))

    limit = getattr(args, "limit", 0)
    if getattr(args, "sources", None):
        sources = _source_names(args)
        log(f"=== 0. preload — traceroutes ({', '.join(sources)}) ===")
        trace_set = build_trace_set(sources, limit, offline=args.offline,
                                    atlas_dump=args.dump, pins=parse_pins(args.pin))
    else:
        dump = args.dump
        if dump is None:
            found = dump_files.discover("traceroute")
            if not found:
                raise SystemExit("no traceroute dump found — pass --dump")
            dump = found[0].path
            log(f"    traceroute  {Path(dump).name}  (newest of {len(found)})")
        trace_set = single_atlas_dump(dump, limit)

    run_id = run_id or ledger.new_run_id("run")
    folder = folder or settings.RUNS / run_id
    run = RunState(run_id, folder, db_path, "run",
                   time.strftime("%Y-%m-%dT%H:%M:%S"), trace_set)
    probes = dump_files.choose_input("probes", args.probes, settings.PROBES)
    run_pipeline(conn, run, args, probes, fresh_resolution=args.fresh)
