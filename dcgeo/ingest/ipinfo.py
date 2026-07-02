"""Stream an IPinfo location dump and attach a location to given IPs.

The dump is huge (~800 MB gzipped, ~100M prefix lines), so it is processed in
ONE streaming pass with a trick: before paying for full JSON parsing, a cheap
regex pulls just the "network" CIDR out of the raw line, and the line is only
parsed when one of OUR IPs actually falls inside that prefix. The IPs are
kept as sorted integers per address family, so "any of mine inside?" is two
bisects. Longest prefix wins when several lines cover the same IP.

Results land in the ip_location table (source='ipinfo') — used as a normal
signal by `find`, and as the held-out ground truth by `run`/`bench`.
"""
from __future__ import annotations

import gzip
import ipaddress
import json
import re
import sys
import time
from bisect import bisect_left, bisect_right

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


def fill_ip_locations(conn, ips, dump, limit: int = 0) -> int:
    """Locate every IP in `ips` via the dump; rewrite ip_location. Returns how
    many of the IPs got a location. `limit` stops after N prefix lines (for
    smoke tests only — a partial pass means partial truth)."""
    fam = {4: [], 6: []}
    for ip in ips:
        v = ipaddress.ip_address(ip)
        fam[v.version].append((int(v), ip))
    srt = {v: sorted(fam[v]) for v in (4, 6)}
    ints = {v: [t[0] for t in srt[v]] for v in (4, 6)}
    ipof = {v: [t[1] for t in srt[v]] for v in (4, 6)}

    best = {ip: -1 for ip in ips}         # most specific prefixlen seen so far
    loc = {}                              # ip -> (city, cc, lat, lon)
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
            cc = (rec.get("country_code") or rec.get("country") or "").upper()
            for k in range(lo, hi):
                ip = ipof[ver][k]
                if plen > best[ip]:       # keep the most specific answer
                    best[ip] = plen
                    loc[ip] = (city, cc, coord[0], coord[1])
            if lines % 10_000_000 == 0:
                print(f"    {lines:,} prefixes scanned · {len(loc):,} hops "
                      f"located ({time.monotonic() - t0:,.0f}s)", file=sys.stderr)

    conn.execute("DELETE FROM ip_location")
    conn.executemany(
        "INSERT OR REPLACE INTO ip_location(ip,version,city,country,lat,lon,"
        "source,confidence) VALUES (?,?,?,?,?,?,'ipinfo',0.85)",
        [(ip, ipaddress.ip_address(ip).version, c, cc, la, lo_)
         for ip, (c, cc, la, lo_) in loc.items()])
    conn.commit()
    return len(loc)
