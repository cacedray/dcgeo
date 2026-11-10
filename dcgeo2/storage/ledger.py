"""Run identity and the lock ledger: what one run leaves for the next."""
from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path

RUN_ID_PATTERN = re.compile(r"^(\d{2})-(\d{2})-(\d{4})-.+-(\d{2})-(\d{2})-(\d{2})$")
OLD_RUN_ID_PATTERN = re.compile(r"-(\d{8})-(\d{6})$")   # indrun-20260907-181653


def new_run_id(kind: str) -> str:
    """A run's name, e.g. 15-09-2026-indrun-16-42-07. It is the run id in
    every table, the run folder's name and the prefix of every run file."""
    now = time.localtime()
    return (f"{time.strftime('%d-%m-%Y', now)}-{kind}-"
            f"{time.strftime('%H-%M-%S', now)}")


def run_sort_key(run_id: str) -> str:
    """Chronological sort key for run ids (day-first ids do not sort as text)."""
    m = RUN_ID_PATTERN.match(run_id)
    if m:
        day, month, year, hh, mm, ss = m.groups()
        return f"{year}{month}{day}{hh}{mm}{ss}|{run_id}"
    m = OLD_RUN_ID_PATTERN.search(run_id)
    if m:
        return f"{m.group(1)}{m.group(2)}|{run_id}"
    return f"|{run_id}"


def is_fresh(conn) -> bool:
    """True when the database has no hostnames, references or rules yet."""
    return conn.execute(
        "SELECT (SELECT COUNT(*) FROM observation) + "
        "(SELECT COUNT(*) FROM gazetteer) + "
        "(SELECT COUNT(*) FROM dialect_rule) c").fetchone()["c"] == 0


def write_locks(conn, run_id: str, locks: dict) -> None:
    """Store one run's locks (ip -> Lock)."""
    conn.executemany(
        "INSERT OR REPLACE INTO lock(run_id,ip,pass,generation,class,city,"
        "country,lat,lon,p,sources,token,detail) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(run_id, ip, lock.pass_no, lock.generation, lock.lock_class,
          lock.city, lock.country, lock.lat, lock.lon, lock.p,
          "+".join(lock.sources), lock.token or None, lock.detail or None)
         for ip, lock in locks.items()])
    conn.commit()


def teaching_locks(conn) -> dict:
    """ip -> (city, country, lat, lon) of every stored lock that may teach
    dialect rules: generation 0 and not itself made by a rule. Runs are read
    oldest first, so the newest lock of an IP wins."""
    out = {}
    run_ids = sorted((r[0] for r in conn.execute(
        "SELECT DISTINCT run_id FROM lock")), key=run_sort_key)
    for run_id in run_ids:
        for r in conn.execute(
                "SELECT ip, city, country, lat, lon FROM lock "
                "WHERE run_id=? AND generation=0 "
                "AND class != 'dialect_rule'", (run_id,)):
            out[r["ip"]] = (r["city"], r["country"], r["lat"], r["lon"])
    return out


def prior_state(conn, run_id: str, ips) -> dict | None:
    """What the database knew before this run started, or None for a fresh
    database. Returns {meta, seen, locks}: counts at start, which of `ips`
    were already observed, and the newest earlier lock per IP as
    (run_id, class, city, country, lat, lon)."""
    def count(sql: str) -> int:
        return conn.execute(sql).fetchone()[0]

    n_observations = count("SELECT COUNT(*) FROM observation")
    n_rules = count("SELECT COUNT(*) FROM dialect_rule")
    locks_per_run = {r[0]: r[1] for r in conn.execute(
        "SELECT run_id, COUNT(*) FROM lock WHERE run_id != ? GROUP BY run_id",
        (run_id,))}
    if not (n_observations or n_rules or locks_per_run):
        return None

    conn.execute("DROP TABLE IF EXISTS _prior_ips")
    conn.execute("CREATE TEMP TABLE _prior_ips (ip TEXT PRIMARY KEY)")
    conn.executemany("INSERT OR IGNORE INTO _prior_ips VALUES (?)",
                     ((ip,) for ip in ips))
    seen = {r[0] for r in conn.execute(
        "SELECT o.ip FROM observation o JOIN _prior_ips p ON p.ip = o.ip")}
    rows = conn.execute(
        "SELECT l.run_id, l.ip, l.class, l.city, l.country, l.lat, l.lon "
        "FROM lock l JOIN _prior_ips p ON p.ip = l.ip WHERE l.run_id != ?",
        (run_id,)).fetchall()
    locks: dict = {}
    for r in sorted(rows, key=lambda r: run_sort_key(r[0])):   # newest wins
        locks[r[1]] = (r[0], r[2], r[3], r[4], r[5], r[6])
    conn.execute("DROP TABLE _prior_ips")

    meta = {"observations": n_observations,
            "naming_rules_at_start": n_rules,
            "ledger_locks_at_start": sum(locks_per_run.values()),
            "ledger_runs": dict(sorted(locks_per_run.items(),
                                       key=lambda kv: run_sort_key(kv[0])))}
    return {"meta": meta, "seen": seen, "locks": locks}


def copy_database(source: Path, target: Path) -> None:
    """A consistent copy of a run database (SQLite backup API; safe while a
    WAL file exists next to the source)."""
    src = sqlite3.connect(f"file:{Path(source).as_posix()}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst, pages=65536)
    finally:
        dst.close()
        src.close()
