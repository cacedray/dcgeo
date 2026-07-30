"""Stream an IPinfo location dump and attach locations to given IPs.

The dump is huge (~800 MB gzipped, ~100M prefix lines), so it is processed in
ONE streaming pass with a trick: before paying for full JSON parsing, a cheap
regex pulls just the "network" CIDR out of the raw line, and the line is only
parsed when one of OUR IPs actually falls inside that prefix. The IPs are
kept as sorted integers per address family, so "any of mine inside?" is two
bisects. Longest prefix wins when several lines cover the same IP.

v1.0 (M2): results land in the separate TRUTH DATABASE (store/truth.py),
keyed by the dump's epoch — IPinfo is ground truth and display-only
comparison, never a scoring signal. The legacy `fill_ip_locations` (state-DB
ip_location table) remains ONLY for the frozen pre-v1.0 experiments; no
v1.0 code path calls it.

The scan itself has a fast path: the compiled helper (../dcgeo-parse,
`ipinfo` mode) does the same streaming pass with parallel line processing
(~10x). The helper replicates the scan bit-for-bit (verified by set-diff);
this file's pure-Python scan remains the fallback and the semantic
reference. Inserts always happen here.
"""
from __future__ import annotations

import gzip
import ipaddress
import json
import os
import re
import shlex
import subprocess
import sys
import time
from bisect import bisect_left, bisect_right
from pathlib import Path

from ..store import truth as truthmod

NET_RE = re.compile(rb'"network"\s*:\s*"([^"]+)"')


def _net_bounds(network: str):
    """CIDR -> (start_int, end_int, prefixlen, version). The IPv4 path is
    hand-rolled: ipaddress.ip_network costs too much 100 million times."""
    if ":" in network:
        try:
            net = ipaddress.ip_network(network, strict=False)
        except ValueError:
            return None
        return int(net.network_address), int(net.broadcast_address), net.prefixlen, 6
    try:
        addr, plen_s = network.split("/")
        a, b, c, d = (int(x) for x in addr.split("."))
        plen = int(plen_s)
        base = (a << 24) | (b << 16) | (c << 8) | d
        host = (1 << (32 - plen)) - 1
        return base & ~host, (base & ~host) | host, plen, 4
    except (ValueError, IndexError):
        return None


def _scan_helper(ips, dump, limit: int):
    """The compiled scan: hop IPs via stdin, JSON hit rows back. Returns
    {ip: (city, region, cc, lat, lon)} or None when the helper can't run."""
    dump = Path(dump).resolve()
    tmpl = os.environ.get("DCGEO_IPINFO_CMD")
    if tmpl:
        cmd = shlex.split(
            tmpl.format(dir=dump.parent, name=dump.name, path=dump,
                        limit=limit),
            posix=(os.name != "nt"))
    else:
        cmd = ["docker", "run", "--rm", "-i", "-v",
               f"{dump.parent}:/data:ro",
               "dcgeo-parse", "ipinfo", f"/data/{dump.name}",
               "--limit", str(limit)]
    try:
        r = subprocess.run(cmd, input="\n".join(ips), capture_output=True,
                           text=True, encoding="utf-8", errors="replace",
                           env={**os.environ, "MSYS_NO_PATHCONV": "1"})
    except OSError:
        return None
    if r.returncode != 0:
        return None
    loc = {}
    for line in r.stdout.splitlines():
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            return None                    # corrupt output: trust nothing
        loc[row["ip"]] = (row["city"], row.get("region") or "", row["cc"],
                          row["lat"], row["lon"])
    return loc


def _scan_python(ips, dump, limit: int) -> dict:
    """The reference scan (see module docstring): one streaming pass,
    regex-before-parse, longest prefix wins."""
    fam = {4: [], 6: []}
    for ip in ips:
        v = ipaddress.ip_address(ip)
        fam[v.version].append((int(v), ip))
    srt = {v: sorted(fam[v]) for v in (4, 6)}
    ints = {v: [t[0] for t in srt[v]] for v in (4, 6)}
    ipof = {v: [t[1] for t in srt[v]] for v in (4, 6)}

    best = {ip: -1 for ip in ips}         # most specific prefixlen seen so far
    loc = {}                              # ip -> (city, region, cc, lat, lon)
    lines = 0
    t0 = time.monotonic()
    with gzip.open(dump, "rb") as fh:
        for raw in fh:
            lines += 1
            if limit and lines > limit:
                break
            m = NET_RE.search(raw)
            if not m:
                continue
            nb = _net_bounds(m.group(1).decode("ascii", "replace"))
            if nb is None:
                continue
            start, end, plen, ver = nb
            lo = bisect_left(ints[ver], start)
            hi = bisect_right(ints[ver], end)
            if lo >= hi:
                continue                  # none of our IPs in this prefix
            try:
                rec = json.loads(raw)
            except json.JSONDecodeError:
                continue
            try:
                coord = (float(rec["latitude"]), float(rec["longitude"]))
            except (TypeError, ValueError, KeyError):
                coord = (None, None)
            city = rec.get("city") or ""
            region = rec.get("region") or ""
            cc = (rec.get("country_code") or rec.get("country") or "").upper()
            for k in range(lo, hi):
                ip = ipof[ver][k]
                if plen > best[ip]:       # keep the most specific answer
                    best[ip] = plen
                    loc[ip] = (city, region, cc, coord[0], coord[1])
            if lines % 10_000_000 == 0:
                print(f"    {lines:,} prefixes scanned · {len(loc):,} hops "
                      f"located ({time.monotonic() - t0:,.0f}s)", file=sys.stderr)
    return loc


def scan(ips, dump, limit: int = 0) -> dict:
    """{ip: (city, region, cc, lat, lon)} for every given IP the dump
    covers. Helper first, reference scan as fallback."""
    ips = sorted(set(ips))
    loc = _scan_helper(ips, dump, limit)
    if loc is not None:
        print(f"    ipinfo scan: dcgeo-parse helper ({len(loc):,} located)",
              file=sys.stderr)
        return loc
    print("    ipinfo scan: pure Python (helper unavailable — build it "
          "with: docker build -t dcgeo-parse dcgeo-parse/)", file=sys.stderr)
    return _scan_python(ips, dump, limit)


def fill_truth(truth_conn, ips, dump, limit: int = 0,
               epoch: str | None = None) -> tuple[str, int]:
    """Scan the dump for `ips` and store the result as a truth EPOCH in the
    truth DB. Returns (epoch, rows). A partial scan (limit > 0) is recorded
    in truth_meta so no report can silently grade against partial truth."""
    epoch = epoch or truthmod.epoch_of(dump)
    loc = scan(ips, dump, limit)
    n = truthmod.import_rows(
        truth_conn, epoch,
        ((ip, c, rg, cc, la, lo) for ip, (c, rg, cc, la, lo) in loc.items()),
        source=Path(dump).name + (f" PARTIAL:{limit}" if limit else ""))
    return epoch, n


def fill_ip_locations(conn, ips, dump, limit: int = 0) -> int:
    """LEGACY (pre-v1.0): rewrite the state DB's ip_location table. Kept
    only so the frozen experiments (dc_census.py & co.) keep running —
    v1.0 code paths use fill_truth() instead."""
    loc = scan(ips, dump, limit)
    conn.execute("DELETE FROM ip_location")
    conn.executemany(
        "INSERT OR REPLACE INTO ip_location(ip,version,city,country,lat,lon,"
        "source,confidence) VALUES (?,?,?,?,?,?,'ipinfo',0.85)",
        [(ip, ipaddress.ip_address(ip).version, c, cc, la, lo_)
         for ip, (c, _rg, cc, la, lo_) in loc.items()])
    conn.commit()
    return len(loc)
