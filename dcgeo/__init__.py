"""dcgeo -- a learning datacenter-geolocation engine.

A fresh, self-contained rebuild of the dcgeo pipeline as a *system* rather than
a batch of scripts. Two things it does:

    learn   ingest millions of traceroutes (or the already-analyzed CSVs) into a
            persistent SQLite corpus + reference tables. The more you feed it,
            the better it gets (cached prefixes, later: learned operator rules).
    find    answer "where is this IP / hostname?" with a *scored* verdict and an
            evidence trail, by fusing every available signal.

State lives in one SQLite file so the container restarts instantly. Run it as a
CLI (`python -m dcgeo find 1.2.3.4`) or as an HTTP API (`python -m dcgeo serve`).

Build order (each phase is additive, foundation first):
    1. foundation  -- corpus DB, references (PeeringDB/IXP/facilities), IXP +
                      basic DNS + IPinfo-seed signals, fusion scorer, CLI/API   <-- now
    2. dns upgrade -- expanded tokenizer + multi-gazetteer decoder (GeoNames,
                      UN/LOCODE, CLLI, IATA metro), calibrated weights
    3. learning    -- AI-learned per-operator naming conventions, validated
                      against the IXP/IPinfo anchors
    4. ip-side     -- BGP-origin->facility, neighbour /24 borrow, RTT
"""

__version__ = "0.1.0"
