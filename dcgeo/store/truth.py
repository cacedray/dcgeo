"""The TRUTH database — a physically separate file, opened late.

Scope rule 2 of the rewrite plan, enforced by architecture: IPinfo never
scores. It enters only AFTER the system has predicted, as the ground-truth
comparison. Putting the truth in its own SQLite file (not a table next to
the signals) means no signal extractor can even accidentally join against
it — `locate/` has no import path to this module. The only readers are:

    report/grade.py      the grading stage of harness v2
    learn/rules.py       anchor sets for rule mining (epoch-tagged, so the
                         leakage rule "never grade the epoch you mined on"
                         is checkable in code)
    find / serve         a DISPLAY-ONLY "IPinfo says X" comparison line,
                         never fused into the verdict

Epochs: each IPinfo dump loads under its own epoch tag (the dump's date,
e.g. "2026-07-23"). Epochs are never blended — grading reports per tier.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from ..core import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS truth_ip (
    epoch   TEXT NOT NULL,          -- ipinfo dump date, e.g. 2026-07-23
    ip      TEXT NOT NULL,
    city    TEXT,
    region  TEXT,                   -- lets region verdicts grade as regions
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


def path_for(state_db: Path | None) -> Path:
    """Where the truth for a given state DB lives: a sibling file, so an
    indrun's frozen world keeps its own truth (default DB -> data/truth.db).
    """
    if state_db is None:
        return config.TRUTH_DB
    state_db = Path(state_db)
    return state_db.with_name(state_db.stem + ".truth.db")


def connect(path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or config.TRUTH_DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(_SCHEMA)
    return conn


def epoch_of(dump: Path | str) -> str:
    """The epoch tag of an IPinfo dump: the date in its filename
    (ipinfo_location.2026-07-23.json.gz -> "2026-07-23")."""
    m = re.search(r"(\d{4}-\d{2}-\d{2})", Path(dump).name)
    return m.group(1) if m else Path(dump).stem


def epochs(conn) -> list[str]:
    return [r["epoch"] for r in conn.execute(
        "SELECT DISTINCT epoch FROM truth_ip ORDER BY epoch")]


def import_rows(conn, epoch: str, rows, source: str) -> int:
    """rows: iterable of (ip, city, region, cc, lat, lon). Replaces the
    epoch wholesale — a truth epoch is a snapshot, not a history."""
    conn.execute("DELETE FROM truth_ip WHERE epoch=?", (epoch,))
    n = 0
    batch = []
    for ip, city, region, cc, lat, lon in rows:
        batch.append((epoch, ip, city or None, region or None,
                      (cc or "").upper() or None, lat, lon, source))
        if len(batch) >= 50000:
            conn.executemany(
                "INSERT OR REPLACE INTO truth_ip(epoch,ip,city,region,country,"
                "lat,lon,source) VALUES (?,?,?,?,?,?,?,?)", batch)
            n += len(batch)
            batch = []
    if batch:
        conn.executemany(
            "INSERT OR REPLACE INTO truth_ip(epoch,ip,city,region,country,"
            "lat,lon,source) VALUES (?,?,?,?,?,?,?,?)", batch)
        n += len(batch)
    conn.execute("INSERT OR REPLACE INTO truth_meta(key,value) VALUES (?,?)",
                 (f"epoch:{epoch}:source", source))
    conn.commit()
    return n


def load(conn, epoch: str) -> dict:
    """{ip: Row} for one epoch — the answer key the grader iterates."""
    return {r["ip"]: r for r in conn.execute(
        "SELECT ip, city, region, country, lat, lon FROM truth_ip "
        "WHERE epoch=?", (epoch,))}


def import_legacy(state_conn, truth_conn, epoch: str) -> int:
    """Migrate an old state DB's ip_location table (pre-v1.0 layout) into
    the truth DB, so archived eval DBs stay gradable by harness v2."""
    rows = ((r["ip"], r["city"], None, r["country"], r["lat"], r["lon"])
            for r in state_conn.execute(
                "SELECT ip, city, country, lat, lon FROM ip_location"))
    return import_rows(truth_conn, epoch, rows, source="legacy-ip_location")
