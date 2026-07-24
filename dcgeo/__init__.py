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

    cli.py        every command (parse args, dispatch — no logic)
    config.py     every path and tunable, env-overridable
    candidate.py  the one data shape all signals emit
    api.py        optional HTTP wrapper (FastAPI)

    store/        WHAT IT REMEMBERS   SQLite schema + connection + helpers
    ingest/       GETTING DATA IN     dump discovery/picker, Atlas parsing,
                                      zdns reverse-DNS, PeeringDB, IPinfo,
                                      measured city-pair RTTs
    hostname/     READING A HOSTNAME  tokenizer, gazetteer, code decoders,
                                      operator extraction, structural parts,
                                      the `explain` microscope
    learn/        LEARNED KNOWLEDGE   per-operator rules (miner + LLM
                                      proposers), naming templates
    locate/       EVIDENCE -> VERDICT signals.py -> scoring.py -> verdict.py
                                      (locate / RTT-checked locate_trace),
                                      facility.py: city -> BUILDING ranker
    report/       HUMAN OUTPUT        info, stats, bench, run + indrun,
                                      operator cards, live `traceroute`

Start with:  python -m dcgeo info        (what is configured / reachable?)
Then:        python -m dcgeo --help      (every command)
Docs:        README.md (start) · USAGE.md (commands) · HOW_IT_WORKS.md (design)
"""

__version__ = "0.6.0"
