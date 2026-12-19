"""Command line of dcgeo2.

    fetch [kind]     download the newest input dumps
    dumps [kind]     list the dump files dcgeo2 can find
    reference        show (or --refresh) the place reference tables
    init             build the reference tables into the flywheel database
    indrun [limit]   independent run on a fresh database
    run [limit]      run on an existing database (--from: on a copy of a run)
    export           write a stored run's decision table as CSV (--doc: the
                     column reference)
    buildings fetch  OSM datacenter extract via Overpass (--widen: also the
                     operator-name pull)
    buildings build  the merged PeeringDB + OSM building list
    buildings place  replay a stored run's datacenter step with OSM + rDNS
                     (--base <run folder>)

--db PATH (before the command) selects another state database.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import __version__, settings, text


def _number(value: str) -> int:
    return int(float(value))


def cmd_fetch(args) -> None:
    from .ingest import download
    download.fetch(args.kind, dry=args.dry)


def cmd_dumps(args) -> None:
    from .ingest import dump_files
    dump_files.print_dumps(args.kind)


def cmd_reference(args) -> None:
    from .ingest import place_tables, place_tables_build
    if args.refresh or args.dry:
        place_tables_build.refresh(dry=args.dry, force=args.force)
        if args.dry:
            return
    manifest = place_tables.manifest()
    if not manifest:
        raise SystemExit("no reference tables yet — run "
                         "`python -m dcgeo2 reference --refresh`")
    if args.json:
        print(json.dumps(manifest, indent=2, ensure_ascii=False))
        return
    print(text.title("dcgeo2 REFERENCE TABLES"))
    print(text.kv("built", manifest.get("built", "?")))
    print(text.kv("directory", place_tables.TABLES))
    print(text.section("SOURCES"))
    for name, source in manifest.get("sources", {}).items():
        print(text.kv(name, source["gives"]))
        print(text.kv("", source["url"]))
        print(text.kv("", f"{source['license']} · {(source['bytes'] or 0) >> 20} MB · "
                          f"sha256 {(source['sha256'] or '')[:16]}… · "
                          f"{source['downloaded']}"))
    print(text.section("DERIVED TABLES"))
    for name, stats in manifest.get("tables", {}).items():
        print(text.kv(name, " · ".join(f"{k} {v:,}" for k, v in stats.items())))
    print(text.section("POLICY"))
    for key, value in manifest.get("policy", {}).items():
        print(text.kv(key, value))
    missing = place_tables.missing()
    if missing:
        print(text.kv("MISSING", ", ".join(missing)))
    print(text.rule())


def cmd_init(args) -> None:
    from .ingest import dump_files, references
    from .storage.database import connect, set_meta
    conn = connect(args.db)
    references.build_references(
        conn, dump_files.choose_input("peeringdb", args.peeringdb, settings.PEERINGDB),
        dump_files.choose_input("bgp", args.bgp, settings.BGP_ORIGINS))
    set_meta(conn, "initialized", "1")
    conn.commit()


def cmd_indrun(args) -> None:
    from .pipeline.run import independent_run
    independent_run(args)


def cmd_run(args) -> None:
    from .pipeline.run import flywheel_run
    flywheel_run(args)


def cmd_export(args) -> None:
    from .export import decision_table
    if args.doc:
        text.log(f"wrote {decision_table.write_column_reference()}")
        return
    from .storage.database import connect
    conn = connect(args.db)
    runs = decision_table.stored_runs(conn)
    if not runs:
        raise SystemExit("no decision table in this database yet")
    run_id = args.run or runs[-1]
    if run_id not in runs:
        raise SystemExit(f"run {run_id} not in this database; runs: {', '.join(runs)}")
    path = Path(args.out) if args.out else settings.RUNS / run_id / f"{run_id}.decisions.csv"
    n = decision_table.export_csv(conn, run_id, path)
    text.log(f"{n:,} rows -> {path}")


def cmd_buildings(args) -> None:
    from .ingest import dump_files
    pdb = dump_files.choose_input("peeringdb", args.peeringdb, settings.PEERINGDB)
    if args.action == "fetch":
        from .buildings import widen
        widen.fetch(pdb, args.date, args.widen, args.budget_min * 60, dry=args.dry)
        return
    if args.action == "place":
        cmd_buildings_place(args)
        return
    from .buildings import merge
    if pdb is None:
        raise SystemExit("no PeeringDB dump found (--peeringdb)")
    merge.build(pdb, args.date, args.out)


def cmd_buildings_place(args) -> None:
    from .buildings import place
    if not args.base:
        raise SystemExit("buildings place needs --base <run folder>")
    buildings_csv = args.buildings or settings.BUILDINGS / "buildings.csv"
    if not Path(buildings_csv).exists():
        raise SystemExit(f"{buildings_csv} not found — run `buildings build` first")
    placer = place.Placer(args.base, buildings_csv, pdb=args.peeringdb, bgp=args.bgp,
                          ports=args.ports or settings.IXP_PORTS or None)
    out = args.out or settings.BUILDINGS / placer.run_id
    placer.run(Path(out))


def _add_run_arguments(parser, independent: bool) -> None:
    parser.add_argument("limit", type=_number, nargs="?", default=0,
                        help="max traceroutes per source (0 = everything)")
    parser.add_argument("--sources", default="atlas,mlab" if independent else None,
                        help="traceroute sources, comma-separated (atlas, mlab, "
                             "scamper)" + ("" if independent else
                                          "; without it one Atlas dump is read"))
    parser.add_argument("--pin", action="append", default=[], metavar="SOURCE=PATH",
                        help="use this input for a source (repeatable), e.g. "
                             "--pin mlab=<window csv> --pin scamper=<warts dir>"
                             + ("" if independent else "; needs --sources"))
    parser.add_argument("--dump", type=Path, default=None,
                        help="the Atlas dump to read")
    parser.add_argument("--offline", action="store_true",
                        help="use local files only, never download")
    parser.add_argument("--probes", type=Path, default=None,
                        help="RIPE probe archive (default: newest found)")
    parser.add_argument("--ipinfo", type=Path, default=None,
                        help="IPinfo dump for the evaluation (default: newest)")
    parser.add_argument("--ipinfo-limit", type=_number, default=0, dest="ipinfo_limit",
                        help="stop the IPinfo scan after N lines (marked PARTIAL)")
    parser.add_argument("--truth-db", type=Path, default=None, dest="truth_db",
                        help="reuse an existing IPinfo truth database instead of "
                             "scanning a dump (marked in the report)")
    parser.add_argument("--epoch", default=None,
                        help="the epoch to compare against inside --truth-db")
    parser.add_argument("--allow-empty", action="store_true", dest="allow_empty",
                        help="continue even when reverse DNS found no names")
    parser.add_argument("--no-facilities", action="store_true", dest="no_facilities",
                        help="skip the building ranking of locked cities")
    parser.add_argument("--no-datacenters", action="store_true", dest="no_datacenters",
                        help="skip the datacenter step for city claims")
    parser.add_argument("--fac-min-p", type=float, default=0.7, dest="fac_min_p",
                        help="minimum lock p for the building ranking")
    if independent:
        parser.add_argument("--peeringdb", type=Path, default=None)
        parser.add_argument("--bgp", type=Path, default=None)
        parser.add_argument("--use-cache", action="store_true", dest="use_cache",
                            help="reuse a cached reverse-DNS resolution")
    else:
        parser.add_argument("--fresh", action="store_true",
                            help="resolve reverse DNS again, ignore the cache")
        parser.add_argument("--from", dest="from_run", default=None, metavar="BASE_RUN",
                            help="copy this run's database (a run name, run folder "
                                 "or .db) into a new run folder and run there")


def main(argv=None) -> None:
    text.use_utf8_console()
    parser = argparse.ArgumentParser(prog="dcgeo2", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=None,
                        help="state database (default: dcgeo2/output/dcgeo.db)")
    parser.add_argument("--version", action="version", version=f"dcgeo2 {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    fetch = commands.add_parser("fetch", help="download the newest input dumps")
    fetch.add_argument("kind", nargs="?", default="all",
                       choices=["all", "traceroute", "atlas", "mlab", "m-lab",
                                "peeringdb", "ipinfo", "bgp", "probes",
                                "gazetteer", "geonames", "locode"])
    fetch.add_argument("--dry", action="store_true",
                       help="show what would be downloaded")
    fetch.set_defaults(handler=cmd_fetch)

    dumps = commands.add_parser("dumps", help="list the dump files dcgeo2 can find")
    dumps.add_argument("kind", nargs="?",
                       choices=["bgp", "ipinfo", "peeringdb", "probes", "traceroute"])
    dumps.set_defaults(handler=cmd_dumps)

    reference = commands.add_parser("reference", help="the place reference tables")
    reference.add_argument("--refresh", action="store_true",
                           help="download the sources and derive the tables again")
    reference.add_argument("--force", action="store_true",
                           help="download again even when the raw file exists")
    reference.add_argument("--dry", action="store_true",
                           help="show what would be downloaded")
    reference.add_argument("--json", action="store_true")
    reference.set_defaults(handler=cmd_reference)

    init = commands.add_parser("init", help="build the reference tables into the "
                                            "flywheel database")
    init.add_argument("--peeringdb", type=Path, default=None)
    init.add_argument("--bgp", type=Path, default=None)
    init.set_defaults(handler=cmd_init)

    indrun = commands.add_parser("indrun", help="independent run on a fresh database")
    _add_run_arguments(indrun, independent=True)
    indrun.set_defaults(handler=cmd_indrun)

    run = commands.add_parser("run", help="run on an existing database")
    _add_run_arguments(run, independent=False)
    run.set_defaults(handler=cmd_run)

    export = commands.add_parser("export", help="write a stored decision table as CSV")
    export.add_argument("--run", default=None, help="run id (default: the newest)")
    export.add_argument("--out", default=None,
                        help="CSV path (default: the run folder)")
    export.add_argument("--doc", action="store_true",
                        help="regenerate DECISION_TABLE.md and exit")
    export.set_defaults(handler=cmd_export)

    buildings = commands.add_parser(
        "buildings", help="the merged PeeringDB + OpenStreetMap building list")
    buildings.add_argument("action", choices=["fetch", "build", "place"],
                           help="fetch: OSM extract into dumps/osm/; build: the merged "
                                "list into output/buildings/; place: building placement "
                                "over a stored run into output/buildings/<run>/")
    buildings.add_argument("--peeringdb", type=Path, default=None,
                           help="PeeringDB dump (default: DCGEO_PEERINGDB, else newest)")
    buildings.add_argument("--date", default=None,
                           help="OSM extract date YYYY-MM-DD (fetch: default today; "
                                "build: default newest on disk)")
    buildings.add_argument("--widen", action="store_true",
                           help="fetch: also pull untagged objects named after a "
                                "datacenter operator (marked operator-name-match)")
    buildings.add_argument("--budget-min", type=float, default=45, dest="budget_min",
                           help="fetch --widen: wall-clock budget in minutes")
    buildings.add_argument("--out", type=Path, default=None,
                           help="build: output folder (default: dcgeo2/output/buildings); "
                                "place: default dcgeo2/output/buildings/<run id>")
    buildings.add_argument("--base", type=Path, default=None,
                           help="place: the stored run folder (read only)")
    buildings.add_argument("--buildings", type=Path, default=None,
                           help="place: buildings.csv (default: DCGEO_BUILDINGS/buildings.csv)")
    buildings.add_argument("--bgp", type=Path, default=None,
                           help="place: BGP prefix->origin table (default: the run's)")
    buildings.add_argument("--ports", type=Path, default=None,
                           help="place: route-server port table for the accuracy check "
                                "(default: DCGEO_IXP_PORTS)")
    buildings.add_argument("--dry", action="store_true",
                           help="fetch: show what would be queried")
    buildings.set_defaults(handler=cmd_buildings)

    args = parser.parse_args(argv)
    args.handler(args)
