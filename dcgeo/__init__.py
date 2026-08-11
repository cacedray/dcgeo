"""dcgeo — a learning datacenter-geolocation engine.

The question it answers: "WHERE is this IP / hostname?" — as a city/metro
verdict with a calibrated probability and an evidence trail, built by fusing
every available signal (IXP membership, reverse-DNS naming, known locations,
learned per-operator naming rules).

Two halves:
    learn   pour data in (PeeringDB, traceroute dumps, IPinfo) — it
            accumulates in one SQLite file and every later answer gets better.
    find    ask questions and read the evidence.

THE MAP — where things happen:

    core/         SHARED VOCABULARY   config.py: every path and tunable,
                                      env-overridable; candidate.py: the one
                                      data shape all signals emit
    interface/    ENTRY POINTS        cli.py: every command (parse args,
                                      dispatch — no logic); api.py: optional
                                      HTTP wrapper (FastAPI)

    store/        WHAT IT REMEMBERS   SQLite schema + connection + helpers;
                                      graph.py: the derived adjacency store
                                      (edge/node); truth.py: the SEPARATE
                                      truth DB (IPinfo grades, never scores)
    ingest/       GETTING DATA IN     dump discovery/picker, Atlas CONTEXT
                                      files (one row per hop occurrence),
                                      zdns reverse-DNS with status+retry,
                                      PeeringDB, IPinfo->truth, RIPE probe
                                      coordinates (Phase R), fetchers
    hostname/     READING A HOSTNAME  tokenizer (digits kept, ISO-aware),
                                      gazetteer (GeoNames+LOCODE, measured
                                      collision policy), code decoders,
                                      operator extraction, `explain`
    learn/        LEARNED KNOWLEDGE   per-operator rules (epoch-tagged,
                                      holdout-validated, anchors recorded),
                                      measured poison-token kill, isotonic
                                      calibration, naming templates
    locate/       EVIDENCE -> VERDICT signals.py -> scoring.py (v2: place
                                      geometry + per-token dedup +
                                      granularity) -> verdict.py; the
                                      whole-dump batch scorer with
                                      from_neighbor (trace_batch.py);
                                      facility.py: city -> BUILDING ranker
    report/       HUMAN OUTPUT        grading harness v2 (run + grade:
                                      funnel first, truth tiers, bulk-
                                      default detector, PR curves),
                                      destinations (M7), indrun, bench,
                                      info, stats, operator cards, live
                                      `traceroute`

Start with:  python -m dcgeo info        (what is configured / reachable?)
Then:        python -m dcgeo --help      (every command)
Docs:        README.md — commands, signals, fusion, grading, env vars
"""

__version__ = "1.0.0"
