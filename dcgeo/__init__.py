"""dcgeo — a datacenter-geolocation engine that locks what physics and
naming make undeniable, then teaches itself the rest.

The question it answers: "WHERE is this hop IP?" — a city lock with its
evidence on record, then a ranked guess at the BUILDING (PeeringDB
facility). One SQLite state file per run; IPinfo is a comparator that is
opened after prediction, never a signal.

THE PIPELINE (run/stages.py):

    pass 0    instruments, no cities: the path-union graph, probe PATH
              DISKS (100 km/ms x min RTT around the probe), reverse-DNS
              with status, IXP LAN + BGP origin per IP
    pass 1    LOCK = evidence class + probe disk + T floor (generation 0):
              ixp · dns_airport (needs a country token) · dns_clli ·
              full dns_city word · dialect_rule; plus physics-only
              locks (sound disk <= 100 km names the metro)
    dialects  mine (operator, token) -> city from gen-0 locks ONLY,
              holdout-on-locks gated; persisted, so runs teach each other
    pass 2+   T drops per schedule, dialects fire (raising locks a new
              rule agrees with), G=1 inheritance from gen-0 locks (single
              adjacent anchor city, |delta| <= 1 ms; 2 ms into a traced
              destination) at p >= 0.75
    facility  rank PeeringDB buildings for confident gen-0 city locks
    compare   IPinfo opened NOW: agreement at the claim's level and the
              physics adjudication (who lies inside the hop's disk)
    decision  ONE ROW PER HOP IP with every input and every intermediate
              decision — table `decision` + runs/<run>/<run>.decisions.csv

THE MAP — one folder per stage of that pipeline:

    prerun/     STAGE 1, before any traceroute: the STATIC truths the world
                publishes about itself. build_place_tables.py derives the
                place tables (GeoNames, UN/LOCODE, OpenTravelData) and
                read_place_tables.py reads them; load_peeringdb.py the
                buildings and exchange LANs, load_bgp_origins.py prefix ->
                origin ASN, build_probe_disks.py where the probes stand.
    collect/    STAGE 2: the measurements come in. preload.py gathers the
                run's traceroutes from every source in sources/ (Atlas,
                M-Lab) into one trace set of CONTEXT parts; dumps.py finds
                files, fetch.py downloads them, atlas.py parses a RIPE
                Atlas dump, ptr.py resolves the names (zdns).
    run/        STAGE 3, the engine: pass0 (instruments) -> signals ->
                scoring (fusion) -> lock.py (the gates, the pass loop) ->
                dialect.py (what it teaches itself) -> facility.py (the
                building) -> decision.py (the per-IP table). stages.py is
                the sequence; indrun.py runs it in a fresh world;
                geometry.py holds the disks and city coordinates.
    compare/    the comparator, opened only AFTER the run has predicted:
                ipinfo.py loads it, truth.py is its SEPARATE database,
                grade.py scores a claim against it. Nothing that DECIDES
                can reach it: signals, scoring, lock, dialect, facility,
                geometry and pass0 have no import path here, not even a
                transitive one. Only stages.py (which sequences the compare
                stage) and decision.py (which records its outcome) do.
    ask/        STAGE 4, questions: cli.py (every command) and api.py,
                lookup.py (one IP -> a verdict), live.py (`find`,
                `traceroute`), explain.py (a hostname, label by label),
                info / stats / operator.

    hostname/   the naming vocabulary the run applies: tokenizer,
                gazetteer, code decoders, operator extraction, templates
    core/       what everything shares: config.py (every path and tunable,
                env-overridable), candidate.py (the one data shape all
                signals emit), text.py (one output style)
    store/      what dcgeo remembers: db.py + schema.sql, graph.py (the
                adjacency store + live merge), ledger.py (locks, refs)

    input/      not code: what the world gave us (dated dumps, raw
                reference downloads) — re-downloadable, gitignored
    output/     not code: what dcgeo made (the flywheel DB, one folder per
                run, context files, decision tables, reports, caches) —
                re-derivable from input/, gitignored

Start with:  python -m dcgeo info        (what is configured / reachable?)
Then:        python -m dcgeo --help      (every command)
Docs:        README.md · DECISION_TABLE.md
"""

__version__ = "2.2.0"
