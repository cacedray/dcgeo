"""Look up the run's hop IPs in an IPinfo location dump.

The dump has ~100M prefix lines. One streaming pass reads only the
"network" field of each line with a regex and parses the JSON only when one
of our IPs falls inside that prefix; the longest prefix wins (the earlier
line on a tie). The dcgeo-parse tool does the same scan in parallel; the
Python scan is the fallback.
"""
from __future__ import annotations

import gzip
import ipaddress
import json
import re
import time
from bisect import bisect_left, bisect_right
from pathlib import Path

from ..ingest import parser_tool
from ..text import log
from . import truth_db

NETWORK_FIELD = re.compile(rb'"network"\s*:\s*"([^"]+)"')


def _prefix_range(network: str):
    """CIDR -> (first int, last int, prefix length, version). IPv4 is parsed
    by hand because ipaddress is too slow for 100M lines."""
    if ":" in network:
        try:
            net = ipaddress.ip_network(network, strict=False)
        except ValueError:
            return None
        return int(net.network_address), int(net.broadcast_address), net.prefixlen, 6
    try:
        address, length = network.split("/")
        a, b, c, d = (int(x) for x in address.split("."))
        plen = int(length)
        base = (a << 24) | (b << 16) | (c << 8) | d
        host = (1 << (32 - plen)) - 1
        return base & ~host, (base & ~host) | host, plen, 4
    except (ValueError, IndexError):
        return None


def _scan_with_tool(ips: list[str], dump: Path, limit: int):
    """ip -> (city, region, cc, lat, lon) from dcgeo-parse, or None when the
    tool is not available."""
    dump = Path(dump).resolve()
    cmd = parser_tool.command(
        "DCGEO_IPINFO_CMD",
        ["docker", "run", "--rm", "-i", "-v", f"{dump.parent}:/data:ro",
         parser_tool.IMAGE, "ipinfo", f"/data/{dump.name}", "--limit", str(limit)],
        dir=dump.parent, name=dump.name, path=dump, limit=limit)
    result = parser_tool.run(cmd, stdin_text="\n".join(ips))
    if result is None or result.returncode != 0:
        return None
    located = {}
    for line in result.stdout.splitlines():
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            return None
        located[row["ip"]] = (row["city"], row.get("region") or "", row["cc"],
                              row["lat"], row["lon"])
    return located


def _scan_in_python(ips: list[str], dump: Path, limit: int) -> dict:
    """The same scan in pure Python."""
    by_version = {4: [], 6: []}
    for ip in ips:
        addr = ipaddress.ip_address(ip)
        by_version[addr.version].append((int(addr), ip))
    numbers, names = {}, {}
    for version in (4, 6):
        ordered = sorted(by_version[version])
        numbers[version] = [n for n, _ip in ordered]
        names[version] = [ip for _n, ip in ordered]

    best_length = {ip: -1 for ip in ips}
    located = {}
    lines = 0
    started = time.monotonic()
    with gzip.open(dump, "rb") as fh:
        for raw in fh:
            lines += 1
            if limit and lines > limit:
                break
            if lines % 10_000_000 == 0:
                log(f"    {lines:,} prefixes scanned · {len(located):,} hops "
                    f"located ({time.monotonic() - started:,.0f}s)")
            m = NETWORK_FIELD.search(raw)
            if not m:
                continue
            prefix = _prefix_range(m.group(1).decode("ascii", "replace"))
            if prefix is None:
                continue
            first, last, plen, version = prefix
            lo = bisect_left(numbers[version], first)
            hi = bisect_right(numbers[version], last)
            if lo >= hi:
                continue
            try:
                record = json.loads(raw)
            except json.JSONDecodeError:
                continue
            try:
                lat, lon = float(record["latitude"]), float(record["longitude"])
            except (TypeError, ValueError, KeyError):
                lat, lon = None, None
            city = record.get("city") or ""
            region = record.get("region") or ""
            cc = (record.get("country_code") or record.get("country") or "").upper()
            for k in range(lo, hi):
                ip = names[version][k]
                if plen > best_length[ip]:
                    best_length[ip] = plen
                    located[ip] = (city, region, cc, lat, lon)
    return located


def scan(ips, dump, limit: int = 0) -> dict:
    """ip -> (city, region, cc, lat, lon) for every IP the dump covers."""
    ips = sorted(set(ips))
    located = _scan_with_tool(ips, dump, limit)
    if located is not None:
        log(f"    ipinfo scan: dcgeo-parse ({len(located):,} located)")
        return located
    log("    ipinfo scan: pure Python (dcgeo-parse not available; build it "
        "with: docker build -t dcgeo-parse dcgeo2/docker/dcgeo-parse/)")
    return _scan_in_python(ips, dump, limit)


def store_ipinfo_epoch(truth_conn, ips, dump, limit: int = 0) -> tuple[str, int]:
    """Scan the dump for `ips` and store the result as one epoch.
    Returns (epoch, rows). A partial scan (limit > 0) is marked in the
    source name."""
    epoch = truth_db.epoch_of(dump)
    located = scan(ips, dump, limit)
    n = truth_db.store_epoch(
        truth_conn, epoch,
        ((ip, city, region, cc, lat, lon)
         for ip, (city, region, cc, lat, lon) in located.items()),
        source=Path(dump).name + (f" PARTIAL:{limit}" if limit else ""))
    return epoch, n
