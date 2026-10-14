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

import re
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
    from ..prerun import load_peeringdb
    from ..hostname import poison_frozen
    out = {}
    out["peeringdb"] = load_peeringdb.build(conn, pdb_dump)
    out["gazetteer"] = gazetteer.build(conn)
    if bgp_tables:
        from ..prerun import load_bgp_origins
        existing = [p for p in bgp_tables if Path(p).exists()]
        if existing:
            out["bgp"] = load_bgp_origins.build(conn, existing)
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
    run_ids = sorted((r[0] for r in conn.execute(
        "SELECT DISTINCT run_id FROM lock")), key=run_sort_key)
    for run_id in run_ids:                     # oldest run first: newest wins
        for r in conn.execute(
                "SELECT ip, city, country, lat, lon FROM lock "
                "WHERE run_id=? AND generation=0 "
                "AND class != 'dialect_rule'", (run_id,)):
            out[r["ip"]] = (r["city"], r["country"], r["lat"], r["lon"])
    return out


def new_run_id(kind: str) -> str:
    """The run's ONE name, e.g. 15-09-2026-indrun-16-42-07: the run id in
    every table, the folder under output/runs/, and the prefix of every file
    the run writes. Day-first as the user reads dates; the time (to the
    second) keeps two runs apart."""
    t = time.localtime()
    return (f"{time.strftime('%d-%m-%Y', t)}-{kind}-"
            f"{time.strftime('%H-%M-%S', t)}")


_ID_NEW = re.compile(r"^(\d{2})-(\d{2})-(\d{4})-.+-(\d{2})-(\d{2})-(\d{2})$")
_ID_OLD = re.compile(r"-(\d{8})-(\d{6})$")          # indrun-20260907-181653


def run_sort_key(run_id: str) -> str:
    """Chronological sort key for run ids of both spellings. Day-first names
    do not sort as text (01-10-2026 < 15-09-2026), so anything that means
    "oldest" / "latest" orders through this, never ORDER BY run_id."""
    m = _ID_NEW.match(run_id)
    if m:
        d, mo, y, hh, mm, ss = m.groups()
        return f"{y}{mo}{d}{hh}{mm}{ss}|{run_id}"
    m = _ID_OLD.search(run_id)
    if m:
        return f"{m.group(1)}{m.group(2)}|{run_id}"
    return f"|{run_id}"


def prior_state(conn, run_id: str, ips) -> dict | None:
    """What the DB knew BEFORE this run, read at its start (before reverse-
    DNS upserts the corpus and before the lock loop re-mines the dialects).
    None for a fresh world (indrun). Otherwise {meta, seen, locks}:
    meta = counts at start; seen = this run's IPs already in the hostname
    corpus (observation: every IP an earlier run held); locks = ip ->
    (run_id, class, city, country, lat, lon) of the newest earlier lock."""
    one = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    n_obs = one("SELECT COUNT(*) FROM observation")
    n_rules = one("SELECT COUNT(*) FROM dialect_rule")
    ledger = {r[0]: r[1] for r in conn.execute(
        "SELECT run_id, COUNT(*) FROM lock WHERE run_id != ? GROUP BY run_id",
        (run_id,))}
    if not (n_obs or n_rules or ledger):
        return None
    conn.execute("DROP TABLE IF EXISTS _prior_ips")
    conn.execute("CREATE TEMP TABLE _prior_ips (ip TEXT PRIMARY KEY)")
    conn.executemany("INSERT OR IGNORE INTO _prior_ips VALUES (?)",
                     ((ip,) for ip in ips))
    seen = {r[0] for r in conn.execute(
        "SELECT o.ip FROM observation o JOIN _prior_ips p ON p.ip = o.ip")}
    locks: dict = {}
    rows = conn.execute(
        "SELECT l.run_id, l.ip, l.class, l.city, l.country, l.lat, l.lon "
        "FROM lock l JOIN _prior_ips p ON p.ip = l.ip WHERE l.run_id != ?",
        (run_id,)).fetchall()
    for r in sorted(rows, key=lambda r: run_sort_key(r[0])):   # newest wins
        locks[r[1]] = (r[0], r[2], r[3], r[4], r[5], r[6])
    conn.execute("DROP TABLE _prior_ips")
    meta = {"observations": n_obs, "naming_rules_at_start": n_rules,
            "ledger_locks_at_start": sum(ledger.values()),
            "ledger_runs": dict(sorted(ledger.items(),
                                       key=lambda kv: run_sort_key(kv[0])))}
    return {"meta": meta, "seen": seen, "locks": locks}


def copy_db(src: Path, dst: Path) -> None:
    """A consistent copy of a run DB (SQLite's backup API — safe even with a
    live WAL beside the source). The source is opened read-only."""
    import sqlite3
    s = sqlite3.connect(f"file:{Path(src).as_posix()}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    try:
        s.backup(d, pages=65536)
    finally:
        d.close()
        s.close()
