"""SQLite state layer -- the database that survives restarts.

Prefix tables key IP ranges as fixed-width big-endian BLOBs so longest-prefix
match works uniformly for v4 and v6 (SQLite compares BLOBs bytewise; widths are
constant within a `version`, so the comparison is a correct numeric order).
"""
from __future__ import annotations

import ipaddress
import sqlite3
import time
from pathlib import Path

from . import config

_SCHEMA = (Path(__file__).resolve().parent / "schema.sql").read_text(encoding="utf-8")


def connect(path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")     # readers don't block the writer
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(_SCHEMA)
    return conn


def ip_key(ip: str):
    """(packed_bytes, version) for an IP string, or (None, None) if malformed."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None, None
    return a.packed, a.version


def net_bounds(prefix: str):
    """(start_bytes, end_bytes, version, prefixlen) for a CIDR string."""
    net = ipaddress.ip_network(prefix, strict=False)
    return (net.network_address.packed, net.broadcast_address.packed,
            net.version, net.prefixlen)


def lpm(conn, table: str, ip: str):
    """Longest-prefix-match a single IP in a prefix table. Returns Row or None."""
    key, ver = ip_key(ip)
    if key is None:
        return None
    return conn.execute(
        f"SELECT * FROM {table} WHERE version=? AND start<=? AND end>=? "
        f"ORDER BY prefixlen DESC LIMIT 1", (ver, key, key)).fetchone()


def upsert_observation(conn, ip, hostname=None, source="", version=None):
    if version is None:
        _, version = ip_key(ip)
        if version is None:
            return
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    conn.execute(
        "INSERT INTO observation (ip, version, hostname, seen_count, sources, "
        "first_seen, last_seen) VALUES (?,?,?,1,?,?,?) "
        "ON CONFLICT(ip) DO UPDATE SET "
        "  seen_count = seen_count + 1, "
        "  hostname   = COALESCE(excluded.hostname, observation.hostname), "
        "  sources    = excluded.sources, "
        "  last_seen  = excluded.last_seen",
        (ip, version, hostname or None, source, now, now))


def set_meta(conn, key, value):
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, str(value)))


def get_meta(conn, key, default=None):
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def counts(conn) -> dict:
    out = {}
    for t in ("observation", "ixp_prefix", "facility", "netfac",
              "gazetteer", "ip_location", "prefix_location", "operator_rule"):
        out[t] = conn.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
    return out
