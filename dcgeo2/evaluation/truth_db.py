"""The comparison database: IPinfo locations, kept in a separate file.

Each run's database <run>.db has a sibling <run>.truth.db. Only the
evaluation step opens it, after the run has made its claims. Every IPinfo
dump is stored under its own epoch (the date in the file name).
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS truth_ip (
    epoch   TEXT NOT NULL,
    ip      TEXT NOT NULL,
    city    TEXT,
    region  TEXT,
    country TEXT,
    lat     REAL,
    lon     REAL,
    source  TEXT,
    PRIMARY KEY (epoch, ip)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS truth_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""
BATCH = 50000


def truth_path_for(state_db: Path) -> Path:
    """<name>.db -> <name>.truth.db next to it."""
    state_db = Path(state_db)
    return state_db.with_name(state_db.stem + ".truth.db")


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA_SQL)
    return conn


def epoch_of(dump) -> str:
    """ipinfo_location.2026-07-23.json.gz -> "2026-07-23"."""
    m = re.search(r"(\d{4}-\d{2}-\d{2})", Path(dump).name)
    return m.group(1) if m else Path(dump).stem


def epochs(conn) -> list[str]:
    return [r["epoch"] for r in conn.execute(
        "SELECT DISTINCT epoch FROM truth_ip ORDER BY epoch")]


def store_epoch(conn, epoch: str, rows, source: str) -> int:
    """Replace one epoch with rows of (ip, city, region, cc, lat, lon)."""
    conn.execute("DELETE FROM truth_ip WHERE epoch=?", (epoch,))
    insert = ("INSERT OR REPLACE INTO truth_ip(epoch,ip,city,region,country,"
              "lat,lon,source) VALUES (?,?,?,?,?,?,?,?)")
    n = 0
    batch = []
    for ip, city, region, cc, lat, lon in rows:
        batch.append((epoch, ip, city or None, region or None,
                      (cc or "").upper() or None, lat, lon, source))
        if len(batch) >= BATCH:
            conn.executemany(insert, batch)
            n += len(batch)
            batch = []
    if batch:
        conn.executemany(insert, batch)
        n += len(batch)
    conn.execute("INSERT OR REPLACE INTO truth_meta(key,value) VALUES (?,?)",
                 (f"epoch:{epoch}:source", source))
    conn.commit()
    return n


def load_epoch(conn, epoch: str) -> dict:
    """ip -> row (city, region, country, lat, lon) for one epoch."""
    return {r["ip"]: r for r in conn.execute(
        "SELECT ip, city, region, country, lat, lon FROM truth_ip "
        "WHERE epoch=?", (epoch,))}
