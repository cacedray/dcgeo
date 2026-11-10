"""The SQLite state database: opening it and looking up IP prefixes.

IP ranges are stored as fixed-width big-endian BLOBs (4 bytes for IPv4,
16 for IPv6). SQLite compares BLOBs byte by byte, which is numeric order for
such values, so range checks work for both address families.
"""
from __future__ import annotations

import ipaddress
import sqlite3
from pathlib import Path

from .. import settings

SCHEMA_SQL = (Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")

# Columns added after a table first shipped; older databases get them here.
LATE_COLUMNS = {
    "facility": (("org_id", "INTEGER"), ("org_name", "TEXT")),
    "network": (("website", "TEXT"), ("org_id", "INTEGER")),
    "observation": (("rcode", "TEXT"), ("resolved_at", "TEXT")),
    "run_log": (("manifest", "TEXT"),),
}


class Connection(sqlite3.Connection):
    """A connection that also carries in-memory lookup tables built from
    this database (see memo), so two open databases never share them."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.memo_tables: dict = {}


def memo(conn, name: str) -> dict:
    """The named in-memory table of this connection, created on first use."""
    return conn.memo_tables.setdefault(name, {})


def connect(path: Path | None = None) -> Connection:
    """Open (or create) a state database and make sure the schema exists."""
    path = Path(path or settings.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, factory=Connection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA mmap_size=268435456")
    conn.execute("PRAGMA cache_size=-65536")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.executescript(SCHEMA_SQL)
    _add_late_columns(conn)
    return conn


def _add_late_columns(conn) -> None:
    for table, columns in LATE_COLUMNS.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, sql_type in columns:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}")


def set_meta(conn, key: str, value) -> None:
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, str(value)))


def ip_key(ip: str):
    """IP string -> (packed bytes, version), or (None, None) if malformed."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return None, None
    return addr.packed, addr.version


def prefix_bounds(prefix: str):
    """CIDR string -> (start bytes, end bytes, version, prefix length)."""
    net = ipaddress.ip_network(prefix, strict=False)
    return (net.network_address.packed, net.broadcast_address.packed,
            net.version, net.prefixlen)


def range_containing(conn, table: str, ip: str):
    """The most specific stored range containing `ip`, by range scan.
    Fine for small tables such as ixp_prefix."""
    key, version = ip_key(ip)
    if key is None:
        return None
    return conn.execute(
        f"SELECT * FROM {table} WHERE version=? AND start<=? AND end>=? "
        f"ORDER BY prefixlen DESC LIMIT 1", (version, key, key)).fetchone()


def prefix_containing(conn, table: str, ip: str):
    """Longest-prefix match for tables whose `start` is the network address
    of the stored prefix (prefix_origin). The IP is masked to every stored
    prefix length, longest first, and looked up directly."""
    key, version = ip_key(ip)
    if key is None:
        return None
    bits = len(key) * 8
    number = int.from_bytes(key, "big")
    lengths_by_table = memo(conn, "prefix_lengths")
    lengths = lengths_by_table.get((table, version))
    if lengths is None:
        lengths = [r["prefixlen"] for r in conn.execute(
            f"SELECT DISTINCT prefixlen FROM {table} WHERE version=? "
            f"ORDER BY prefixlen DESC", (version,))]
        lengths_by_table[(table, version)] = lengths
    for plen in lengths:
        shift = bits - plen
        start = ((number >> shift) << shift).to_bytes(bits // 8, "big")
        row = conn.execute(
            f"SELECT * FROM {table} WHERE version=? AND start=? AND "
            f"prefixlen=?", (version, start, plen)).fetchone()
        if row:
            return row
    return None


class PrefixIndex:
    """Longest-prefix match in memory: one dict probe per stored prefix
    length. Built from (version, prefixlen, start, value) rows of a table
    whose `start` is the network address."""

    def __init__(self, rows):
        self.by_version: dict = {4: {}, 6: {}}
        lengths: dict = {4: set(), 6: set()}
        for version, plen, start, value in rows:
            self.by_version[version][(plen, bytes(start))] = value
            lengths[version].add(plen)
        self.lengths = {v: sorted(s, reverse=True) for v, s in lengths.items()}

    def __len__(self) -> int:
        return sum(len(d) for d in self.by_version.values())

    def lookup(self, ip: str):
        key, version = ip_key(ip)
        if key is None:
            return None
        bits = len(key) * 8
        number = int.from_bytes(key, "big")
        entries = self.by_version.get(version, {})
        for plen in self.lengths.get(version, ()):
            shift = bits - plen
            start = ((number >> shift) << shift).to_bytes(bits // 8, "big")
            value = entries.get((plen, start))
            if value is not None:
                return value
        return None
