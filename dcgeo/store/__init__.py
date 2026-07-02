"""store/ — WHAT DCGEO REMEMBERS between runs.

One SQLite file (data/dcgeo.db) holds everything: the observation corpus, the
reference tables built from PeeringDB, the gazetteer, learned rules, and run
history. Open it with `store.connect()`; the schema (schema.sql) is applied on
every connect and is safe to re-apply, so there is no separate migration step.
"""
from .db import (connect, counts, get_meta, ip_key, lpm, net_bounds, set_meta,
                 upsert_observation)

__all__ = ["connect", "counts", "get_meta", "ip_key", "lpm", "net_bounds",
           "set_meta", "upsert_observation"]
