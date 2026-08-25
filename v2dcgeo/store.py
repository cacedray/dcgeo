"""The v2 state DB: v1's schema (applied by dcgeo's connect) + two tables.

`dialect_rule` replaces v1's `operator_rule` as the learned per-operator
lexicon — mined from GENERATION-0 locks, never from IPinfo (v1 mined from
IPinfo anchors before scoring; that teacher is gone). `lock` is the per-run
lock ledger: which IP locked in which pass, at which generation, on what
class — the per-pass snapshot the paper funnel needs, and the mining
substrate (`generation=0` rows only).

The truth DB stays exactly v1's separate-file rule (dcgeo/store/truth.py):
no import path from any scoring module, opened only by the grading stage.
"""
from __future__ import annotations

import time
from pathlib import Path

from dcgeo.store import db as dbm

from . import config, poison_frozen

V2_SCHEMA = """
-- LEARNED: per-operator dialect — "on this operator, this token means this
-- city" (`kas` -> Kassel on unity-media.net). Mined from gen-0 locks only;
-- holdout_* is the holdout-ON-LOCKS accuracy (deterministic supporter
-- split), NOT an IPinfo number.
CREATE TABLE IF NOT EXISTS dialect_rule (
    operator   TEXT NOT NULL,          -- registered domain
    token      TEXT NOT NULL,
    city       TEXT NOT NULL,
    country    TEXT,
    lat        REAL,
    lon        REAL,
    n          INTEGER,                -- distinct gen-0 lock IPs supporting
    n_probes   INTEGER,                -- distinct probes among supporters
    purity     REAL,                   -- top-city share among supporters
    holdout_accuracy REAL,
    holdout_n  INTEGER,
    mined_run  TEXT,
    created    TEXT,
    PRIMARY KEY (operator, token)
);

-- The lock ledger. One row per (run, ip): the pass that locked it, the
-- generation (0 = class+disk or physics; 1 = inherited from a gen-0
-- neighbor), and the class that made it eligible. Gen-1 rows and rows
-- whose class is 'dialect_rule' NEVER feed dialect mining (no
-- self-confirmation; inherited verdicts are output, never input).
CREATE TABLE IF NOT EXISTS lock (
    run_id     TEXT NOT NULL,
    ip         TEXT NOT NULL,
    pass       INTEGER NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0,
    class      TEXT,                   -- ixp / dns_airport / ... / disk / neighbor
    city       TEXT,
    country    TEXT,
    lat        REAL,
    lon        REAL,
    p          REAL,
    sources    TEXT,
    token      TEXT,                   -- the class evidence's hostname token
    detail     TEXT,
    PRIMARY KEY (run_id, ip)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_lock_gen ON lock(generation);
"""


def connect(path: Path | None = None):
    """Open a v2 state DB: the full v1 schema + the v2 tables."""
    conn = dbm.connect(path or config.DB_PATH)
    conn.executescript(V2_SCHEMA)
    return conn


def is_fresh(conn) -> bool:
    """True when the DB holds no corpus and no references yet (indrun's
    zero-prior-state check, same probe as v1's)."""
    return conn.execute(
        "SELECT (SELECT COUNT(*) FROM observation) + "
        "(SELECT COUNT(*) FROM gazetteer) + "
        "(SELECT COUNT(*) FROM dialect_rule) c").fetchone()["c"] == 0


def build_references(conn, pdb_dump=None, bgp_tables=None, log=print) -> dict:
    """Fill the reference tables from the chosen dumps (v1 builders) and
    load the frozen v1 poison list. Used by v2 init and indrun."""
    from dcgeo.hostname import gazetteer
    from dcgeo.ingest import peeringdb
    out = {}
    out["peeringdb"] = peeringdb.build(conn, pdb_dump)
    out["gazetteer"] = gazetteer.build(conn)
    if bgp_tables:
        from dcgeo.ingest import bgp
        existing = [p for p in bgp_tables if Path(p).exists()]
        if existing:
            out["bgp"] = bgp.build(conn, existing)
        else:
            out["bgp"] = f"not found: {bgp_tables} — fac_bgp stays silent"
    out["poison_frozen"] = poison_frozen.load_into(conn)
    conn.commit()
    for k, v in out.items():
        log(f"    {k}: {v}")
    return out


def write_locks(conn, run_id: str, locks: dict) -> None:
    """Persist one run's lock map {ip: lock-dict} (see lock.py for the
    shape). INSERT OR REPLACE so a re-run under the same id is idempotent."""
    conn.executemany(
        "INSERT OR REPLACE INTO lock(run_id,ip,pass,generation,class,city,"
        "country,lat,lon,p,sources,token,detail) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(run_id, ip, L["pass"], L["generation"], L["class"], L["city"],
          L["country"], L["lat"], L["lon"], L["p"], "+".join(L["sources"]),
          L.get("token") or None, L.get("detail") or None)
         for ip, L in locks.items()])
    conn.commit()


def mining_locks(conn) -> dict:
    """{ip: (city, country, lat, lon)} of every lock ALLOWED to teach:
    generation 0, class not 'dialect_rule' (a dialect-taught lock never
    mints support for dialects — that would be self-confirmation), pooled
    across all runs in this DB (the flywheel). The newest row per IP wins."""
    out = {}
    for r in conn.execute(
            "SELECT ip, city, country, lat, lon FROM lock "
            "WHERE generation=0 AND class != 'dialect_rule' "
            "ORDER BY run_id"):
        out[r["ip"]] = (r["city"], r["country"], r["lat"], r["lon"])
    return out


def new_run_id(kind: str) -> str:
    return f"{kind}-{time.strftime('%Y%m%d-%H%M%S')}"
