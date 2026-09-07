"""The lock ledger and the reference build — the state a run leaves behind.

`lock` is the per-run lock ledger: which IP locked in which pass, at which
generation, on what class — the per-pass snapshot the paper funnel needs,
and the mining substrate (`generation=0` rows only). `dialect_rule` is the
learned per-operator lexicon — mined from generation-0 locks, never from
the comparator (run/dialect.py). Both tables live in schema.sql.

The comparator DB stays a separate file (compare/truth.py): no import path
from any scoring module, opened only by the compare stage.
"""
from __future__ import annotations

import time
from pathlib import Path


def is_fresh(conn) -> bool:
    """True when the DB holds no corpus and no references yet (indrun's
    zero-prior-state check)."""
    return conn.execute(
        "SELECT (SELECT COUNT(*) FROM observation) + "
        "(SELECT COUNT(*) FROM gazetteer) + "
        "(SELECT COUNT(*) FROM dialect_rule) c").fetchone()["c"] == 0


def build_references(conn, pdb_dump=None, bgp_tables=None, log=print) -> dict:
    """Fill the reference tables from the chosen dumps and load the frozen
    poison list. Used by init and indrun."""
    from ..hostname import gazetteer
    from ..prerun import peeringdb
    from ..hostname import poison_frozen
    out = {}
    out["peeringdb"] = peeringdb.build(conn, pdb_dump)
    out["gazetteer"] = gazetteer.build(conn)
    if bgp_tables:
        from ..prerun import bgp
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
    """Persist one run's lock map {ip: lock-dict} (see run/lock.py for
    the shape). INSERT OR REPLACE so a re-run under the same id is
    idempotent."""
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
