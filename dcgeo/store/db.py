"""SQLite connection + the handful of SQL helpers everything shares.

Why SQLite (and not a database server): the state is a few hundred MB of
mostly-read data, queried with point lookups and range scans. An embedded file
database opens in milliseconds — that is what makes "the container restarts
instantly" true — and needs zero extra processes. (We looked at ClickHouse: it
is built for scanning billions of rows per query, but it runs as a server, is
weak at single-row upserts, and would make startup slower, not faster. Wrong
tool for this shape of data — see docs/INTERNET_MEASUREMENT.md §storage.)

How IP ranges are stored: a prefix like 80.81.192.0/21 becomes two fixed-width
big-endian byte strings (start, end). SQLite compares BLOBs byte by byte, which
for fixed-width big-endian numbers is exactly numeric order — so "is this IP
inside this range?" works with plain <= / >= for BOTH IPv4 (4 bytes) and IPv6
(16 bytes). A 64-bit INTEGER column could not hold an IPv6 address.
"""
from __future__ import annotations

import ipaddress
import sqlite3
import time
from pathlib import Path

from ..core import config

_SCHEMA = (Path(__file__).resolve().parent / "schema.sql").read_text(encoding="utf-8")


class Connection(sqlite3.Connection):
    """sqlite3.Connection + a per-connection cache dict.

    Every in-memory cache in the package (gazetteer table, prefix-length
    lists, facility popularity, coordinate medians, rule table, ...) lives
    in `conn.caches[name]` instead of a module global. That is the fix for
    a measured hazard: indrun opens two DBs in one process, and module
    globals silently served the FIRST database's data against the second.
    Dropping the connection drops its caches — nothing to invalidate.
    """

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.caches: dict = {}


def cache(conn, name: str) -> dict:
    """The named per-connection cache dict (created on first use)."""
    try:
        return conn.caches.setdefault(name, {})
    except AttributeError:      # a plain sqlite3.Connection from outside
        return {}


def connect(path: Path | None = None) -> Connection:
    """Open (and if needed create) the state DB, apply the schema, tune it."""
    conn = sqlite3.connect(path or config.DB_PATH, factory=Connection)
    conn.row_factory = sqlite3.Row          # rows behave like dicts: row["ip"]
    # WAL: readers never block the writer (the API can answer during a learn).
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    # Speed: let SQLite memory-map up to 256 MB of the file and keep a 64 MB
    # page cache — repeated lookups hit RAM instead of disk.
    conn.execute("PRAGMA mmap_size=268435456")
    conn.execute("PRAGMA cache_size=-65536")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.executescript(_SCHEMA)             # idempotent CREATE IF NOT EXISTS
    _migrate(conn)
    return conn


# Columns added after a table already shipped: CREATE IF NOT EXISTS cannot
# add them to an existing DB, so patch with ALTER TABLE (idempotent via
# pragma check). New columns stay NULL until the next `init` refill.
_NEW_COLUMNS = {
    "facility": (("org_id", "INTEGER"), ("org_name", "TEXT")),
    "network": (("website", "TEXT"), ("org_id", "INTEGER")),
    # M6: zdns status is recorded, not collapsed into "no PTR"
    "observation": (("rcode", "TEXT"), ("resolved_at", "TEXT")),
    # M4: rules carry their mining epoch + true holdout accuracy
    "operator_rule": (("mined_epoch", "TEXT"), ("holdout_accuracy", "REAL"),
                      ("holdout_samples", "INTEGER")),
    "run_log": (("manifest", "TEXT"),),
}


def _migrate(conn):
    for table, cols in _NEW_COLUMNS.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, typ in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")


def ip_key(ip: str):
    """IP string -> (packed_bytes, version), or (None, None) if malformed."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None, None
    return a.packed, a.version


def net_bounds(prefix: str):
    """CIDR string -> (start_bytes, end_bytes, version, prefixlen)."""
    net = ipaddress.ip_network(prefix, strict=False)
    return (net.network_address.packed, net.broadcast_address.packed,
            net.version, net.prefixlen)


def lpm(conn, table: str, ip: str):
    """Longest-prefix match: the most specific stored range containing `ip`.

    Works on any table with (start, end, version, prefixlen) columns
    (ixp_prefix, prefix_location). Returns the Row or None.
    """
    key, ver = ip_key(ip)
    if key is None:
        return None
    return conn.execute(
        f"SELECT * FROM {table} WHERE version=? AND start<=? AND end>=? "
        f"ORDER BY prefixlen DESC LIMIT 1", (ver, key, key)).fetchone()


def lpm_exact(conn, table: str, ip: str):
    """Longest-prefix match for tables whose `start` IS the masked network
    address (true for prefix_origin: one row per announced prefix).

    Unlike lpm(), which must consider every range with start <= ip (fine for
    small tables, ruinous for a million-row routing table), this masks the IP
    to each stored prefix length, longest first, and does an indexed point
    lookup — ~10 sub-ms queries instead of a half-table scan."""
    key, ver = ip_key(ip)
    if key is None:
        return None
    bits = len(key) * 8
    n = int.from_bytes(key, "big")
    plens_cache = cache(conn, "plens")
    cache_key = (table, ver)
    plens = plens_cache.get(cache_key)
    if plens is None:
        plens = [r["prefixlen"] for r in conn.execute(
            f"SELECT DISTINCT prefixlen FROM {table} WHERE version=? "
            f"ORDER BY prefixlen DESC", (ver,))]
        plens_cache[cache_key] = plens
    for plen in plens:
        shift = bits - plen
        start = ((n >> shift) << shift).to_bytes(bits // 8, "big")
        row = conn.execute(
            f"SELECT * FROM {table} WHERE version=? AND start=? AND "
            f"prefixlen=?", (ver, start, plen)).fetchone()
        if row:
            return row
    return None


def upsert_observation(conn, ip, hostname=None, source="", version=None):
    """Record one sighting of an IP (and its hostname, if known).

    First sighting inserts the row; later sightings bump seen_count and update
    last_seen. A new hostname replaces nothing: COALESCE keeps the stored
    hostname when the new sighting has none (bare-IP ingests must not erase
    hostnames we already resolved).
    """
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
    """Tiny key/value store for bookkeeping ('initialized', 'last_learn', ...)."""
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, str(value)))


def get_meta(conn, key, default=None):
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def counts(conn) -> dict:
    """Row count of every table — the quick 'what does the corpus hold' view."""
    out = {}
    for t in ("observation", "ixp_prefix", "facility", "netfac", "network",
              "ixfac", "city_rtt", "gazetteer", "ip_location",
              "prefix_location", "prefix_origin", "operator_rule",
              "naming_template", "run_log", "edge", "node", "rule_anchor",
              "token_block"):
        out[t] = conn.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
    return out
