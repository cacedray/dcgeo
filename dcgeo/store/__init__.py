"""store/ — WHAT DCGEO REMEMBERS between runs.

One SQLite file per world (data/dcgeo.db for the flywheel,
output/runs/<run>/<run>.db per independent run) holds the corpus, the references, the adjacency
store, the lock ledger, the dialects and the decision tables. Open it with
`store.db.connect()`; the schema (schema.sql) is applied on every connect
and is safe to re-apply. The comparator (IPinfo epochs) lives in a
SEPARATE file that only compare/ opens — no module under run/ can reach it.

    db.py       connect + the schema, cached lookups, prefix matching
    schema.sql  every table, applied on connect
    graph.py    the adjacency store: context files -> edge/node tables
    ledger.py   the lock ledger and the reference build — what a run leaves
"""
from .db import (connect, counts, get_meta, ip_key, lpm, net_bounds, set_meta,
                 upsert_observation)

__all__ = ["connect", "counts", "get_meta", "ip_key", "lpm", "net_bounds",
           "set_meta", "upsert_observation"]
