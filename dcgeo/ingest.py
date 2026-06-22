"""Ingestion -- grow the corpus from already-analyzed CSVs or raw Atlas dumps.

This is the "learn" half: dump data in, it accumulates in the DB. Raw traceroute
dumps are reverse-resolved with the same zdns Docker resolver the old pipeline
uses (atlas_tokenize.resolve_ptr_zdns), so feeding raw dumps populates hostnames
-- the input the DNS geolocation signal needs. The corpus DB is the resolution
cache: re-feeding a dump only resolves IPs that don't already have a hostname.
"""
from __future__ import annotations

import bz2
import csv
import ipaddress
import json
import sys
import time
from pathlib import Path

from . import config, db as dbm

# reuse the old project's zdns resolver verbatim, so rDNS is identical to the old
# pipeline (Docker `zdns-bp` image; configurable via ZDNS_CMD / ZDNS_NAMESERVERS)
sys.path.insert(0, str(config.ROOT))
import atlas_tokenize as atlas  # noqa: E402


def _is_public(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def ingest_csv(conn, path: Path, source="csv") -> int:
    """Seed observations from an analyzed CSV. Auto-detects ip/hostname columns and
    seeds a /32 known-location from any ipinfo_* columns present."""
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
                _seed_prefix_loc(conn, ip, r.get(ii_city), r.get(ii_cc))
            if n % 50000 == 0:
                conn.commit()
                print(f"  ...{n:,} rows", file=sys.stderr)
    conn.commit()
    return n


def _seed_prefix_loc(conn, ip, city, cc):
    _, ver = dbm.ip_key(ip)
    if ver is None or not city:
        return
    conn.execute(
        "INSERT OR REPLACE INTO ip_location(ip,version,city,country,source,"
        "confidence) VALUES (?,?,?,?,?,?)",
        (ip, ver, city, (cc or "").upper(), "ipinfo-seed", 0.85))


def ingest_traceroutes(conn, path: Path, limit: int = 0,
                       resolve: bool = True, reresolve: bool = False) -> tuple[int, int, int]:
    """Parse an Atlas .bz2 dump; store every unique public hop IP as observation,
    then reverse-resolve the new IPs with zdns and store their hostnames.

    resolve=False stores bare IPs only (no DNS). reresolve=True re-resolves every
    hop IP in this dump even if it already has a hostname (PTRs can change);
    otherwise only IPs still missing a hostname are sent to zdns -- the corpus is
    the cache, so re-feeding a dump is cheap.
    """
    tr = seen = 0
    ips: set[str] = set()
    with bz2.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if limit and tr >= limit:
                break
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            tr += 1
            for hop in rec.get("result", []):
                for probe in hop.get("result", []):
                    ip = probe.get("from")
                    if ip and _is_public(ip):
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
    """Reverse-DNS the given hop IPs via the zdns Docker resolver and persist the
    hostnames onto their observation rows. Returns the count of IPs newly resolved.

    Only IPs without a stored hostname are sent to zdns (unless reresolve), so the
    persistent corpus doubles as the resolution cache across restarts/dumps."""
    if not ips:
        return 0
    # stage this dump's IPs in a temp table so "which still need a hostname?" is a
    # single indexed join instead of a giant in-memory Python set difference.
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

    print(f"  resolving {len(todo):,} hop IPs via zdns ({atlas.ZDNS_CMD}) ...",
          file=sys.stderr)
    host_by_ip = atlas.resolve_ptr_zdns(sorted(todo))
    if not host_by_ip:
        # zdns ran but returned nothing: almost always the Docker daemon is down
        # or the zdns-bp image isn't built (the docker binary exists, so Popen
        # succeeds and the gethostbyaddr fallback never triggers). Surface it
        # loudly -- a silent "0 resolved" looks like success but learns no DNS.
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
