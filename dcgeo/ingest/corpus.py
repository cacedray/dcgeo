"""The `learn` command bodies: pour data into the corpus.

Two ways in:
    ingest_csv          seed from the legacy pipeline's analyzed CSVs
    ingest_traceroutes  parse a raw Atlas dump, then reverse-resolve the new
                        hop IPs

The corpus doubles as the resolution cache: only IPs that still have no
hostname are sent to the resolver, so feeding the same dump twice is nearly
free, and every new dump only pays for the IPs it actually adds.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from ..store import db as dbm
from . import atlas, ptr


def ingest_csv(conn, path: Path, source="csv") -> int:
    """Seed observations from an analyzed CSV (auto-detects the ip/hostname
    columns). Rows with IPinfo columns also seed ip_location — those become
    anchors for rule mining."""
    import csv
    n = 0
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        cols = {c.lower(): c for c in (reader.fieldnames or [])}
        ip_c = cols.get("ip")
        host_c = cols.get("hostname")
        ii_city, ii_cc, ii_found = (cols.get("ipinfo_city"),
                                    cols.get("ipinfo_country"),
                                    cols.get("ipinfo_found"))
        if not ip_c:
            raise SystemExit(f"{path}: no 'ip' column")
        for r in reader:
            ip = (r[ip_c] or "").strip()
            if not ip:
                continue
            host = r[host_c].strip() if host_c and r.get(host_c) else None
            dbm.upsert_observation(conn, ip, host, source=source)
            n += 1
            if ii_city and ii_found and r.get(ii_found) in ("1", "True", "true"):
                _seed_ip_location(conn, ip, r.get(ii_city), r.get(ii_cc))
            if n % 50000 == 0:
                conn.commit()
                print(f"  ...{n:,} rows", file=sys.stderr)
    conn.commit()
    return n


def _seed_ip_location(conn, ip, city, cc):
    _, ver = dbm.ip_key(ip)
    if ver is None or not city:
        return
    conn.execute(
        "INSERT OR REPLACE INTO ip_location(ip,version,city,country,source,"
        "confidence) VALUES (?,?,?,?,?,?)",
        (ip, ver, city, (cc or "").upper(), "ipinfo-seed", 0.85))


def ingest_traceroutes(conn, path: Path, limit: int = 0,
                       resolve: bool = True, reresolve: bool = False) -> tuple[int, int, int]:
    """Parse an Atlas dump, store every unique public hop IP, then reverse-
    resolve the ones we don't know a hostname for yet.

    resolve=False    store bare IPs only (no DNS traffic at all)
    reresolve=True   re-resolve every hop IP in this dump even if it already
                     has a hostname — PTR records do change over time
    Returns (traceroutes, hop sightings, newly resolved hostnames).
    """
    tr = seen = 0
    ips: set[str] = set()
    for rec in atlas.iter_traceroutes(path, limit):
        tr += 1
        for ip in atlas.hop_ips(rec):
            dbm.upsert_observation(conn, ip, source="atlas")
            ips.add(ip)
            seen += 1
        if tr % 20000 == 0:
            conn.commit()
            print(f"  ...{tr:,} traceroutes", file=sys.stderr)
    conn.commit()
    print(f"  {tr:,} traceroutes -> {len(ips):,} unique public hop IPs",
          file=sys.stderr)

    resolved = _resolve_and_store(conn, ips, reresolve) if resolve else 0
    return tr, seen, resolved


def _resolve_and_store(conn, ips: set[str], reresolve: bool = False) -> int:
    """Reverse-resolve the given IPs (minus the already-known ones) and write
    the hostnames onto their observation rows. Returns how many resolved."""
    if not ips:
        return 0
    # Stage this dump's IPs in a temp table: "which still need a hostname?"
    # becomes one indexed join instead of a huge Python set difference.
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _dump_ips (ip TEXT PRIMARY KEY)")
    conn.execute("DELETE FROM _dump_ips")
    conn.executemany("INSERT OR IGNORE INTO _dump_ips(ip) VALUES (?)",
                     [(ip,) for ip in ips])
    if reresolve:
        todo = [r["ip"] for r in conn.execute("SELECT ip FROM _dump_ips")]
    else:
        todo = [r["ip"] for r in conn.execute(
            "SELECT d.ip FROM _dump_ips d JOIN observation o ON o.ip = d.ip "
            "WHERE o.hostname IS NULL")]
    if not todo:
        print("  all hop IPs already resolved (corpus cache hit)", file=sys.stderr)
        return 0

    print(f"  resolving {len(todo):,} hop IPs via zdns ({ptr.ZDNS_CMD}) ...",
          file=sys.stderr)
    host_by_ip = ptr.resolve_ptr_zdns(sorted(todo))
    if not host_by_ip:
        # zdns ran but answered nothing. Nearly always: Docker is down or the
        # zdns-bp image isn't built (the docker BINARY exists, so Popen
        # succeeded and the gethostbyaddr fallback never triggered). Say so
        # loudly — a silent "0 resolved" looks like success but learns no DNS.
        print("  ! WARNING: zdns returned 0 hostnames. Is Docker running and the\n"
              "    zdns-bp image built? (docker images zdns-bp). Bare IPs were\n"
              "    stored; re-run `learn` once zdns works to fill in hostnames,\n"
              "    or set ZDNS_CMD / ZDNS_NAMESERVERS for a different resolver.",
              file=sys.stderr)
        return 0
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    conn.executemany(
        "UPDATE observation SET hostname = ?, last_seen = ? WHERE ip = ?",
        [(host, now, ip) for ip, host in host_by_ip.items()])
    conn.commit()
    print(f"  {len(host_by_ip):,}/{len(todo):,} resolved to a hostname",
          file=sys.stderr)
    return len(host_by_ip)
