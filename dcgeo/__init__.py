"""dcgeo — a datacenter-geolocation engine that locks what physics and
naming make undeniable, then teaches itself the rest.

The question it answers: "WHERE is this hop IP?" — a city lock with its
evidence on record, then a ranked guess at the BUILDING (PeeringDB
facility). One SQLite state file per run; IPinfo is a comparator that is
opened after prediction, never a signal.

THE PIPELINE (pipeline/run.py):

    pass 0    instruments, no cities: the path-union graph, probe PATH
              DISKS (100 km/ms x min RTT around the probe), reverse-DNS
              with status, IXP LAN + BGP origin per IP
    pass 1    LOCK = evidence class + probe disk + T floor (generation 0):
              ixp · dns_airport (needs a country token) · dns_clli ·
              dns_locode · full dns_city word · dialect_rule; plus
              physics-only locks (sound disk <= 100 km names the city)
    dialects  mine (operator, token) -> city from gen-0 locks ONLY,
              holdout-on-locks gated; persisted, so runs teach each other
    pass 2+   T drops per schedule, dialects fire, G=1 inheritance from
              gen-0 locks (single adjacent anchor city, |delta| <= 1 ms)
    facility  rank PeeringDB buildings for confident gen-0 city locks
    compare   IPinfo opened NOW: agreement at the claim's level and the
              physics adjudication (who lies inside the hop's disk)
    decision  ONE ROW PER HOP IP with every input and every intermediate
              decision — table `decision` + out/decisions/<run>.csv

THE MAP — where things happen:

    core/       config.py: every path and tunable, env-overridable;
                candidate.py: the one data shape all signals emit;
                reference.py: the published place tables (countries,
                ISO 3166-2 subdivisions, IATA city codes, CLLI)
    interface/  cli.py: every command; api.py: optional HTTP wrapper
    store/      db.py + schema.sql (state), graph.py (the adjacency store
                + live merge), ledger.py (locks, references),
                truth.py (the SEPARATE comparator DB)
    ingest/     dump discovery, Atlas CONTEXT files, zdns reverse-DNS
                with the status cache, PeeringDB, IPinfo -> comparator,
                RIPE probe coordinates, BGP origins, fetchers
    hostname/   tokenizer, gazetteer, code decoders, operator extraction,
                `explain`
    learn/      dialect.py (the mined lexicon) + frozen seed and poison
                lists, naming templates
    locate/     signals -> scoring (fusion) -> lock.py (the gates, the
                pass loop) -> facility.py; live.py: `find` + `traceroute`
    pipeline/   pass0, run (the stages), indrun (fresh world),
                decision (the per-IP table)
    report/     grade (comparison primitives), info, stats, operator
                card, text formatting, live-trace plumbing
    remote/     the vantage-point measurement script

Start with:  python -m dcgeo info        (what is configured / reachable?)
Then:        python -m dcgeo --help      (every command)
Docs:        README.md · DECISION_TABLE.md
"""

__version__ = "2.0.1"
