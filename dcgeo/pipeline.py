"""End-to-end standalone run -- the new system's analogue of analyze.py.

One command ingests a raw Atlas dump and reports geolocation quality against
IPinfo, so it can be run side-by-side with the old `analyze.py` on the same dump:

    python -m dcgeo run --dump traceroute_NEW.bz2          # new system
    python analyze.py 0 --dump traceroute_NEW.bz2          # old system

For a *fair* comparison it reuses the old project's exact parsing and zdns
reverse-DNS (so resolution is identical) and the same IPinfo dump; the only thing
that differs is the geolocation logic (decoders + per-operator rules + scoring).
IPinfo is held out as ground truth -- it is NOT used as a signal in the eval.
"""
from __future__ import annotations

import csv
import gzip
import ipaddress
import json
import math
import re
import sys
import time
from bisect import bisect_left, bisect_right
from collections import Counter

from . import config, db as dbm, gazetteer, references, rules, scoring, signals

# reuse the old project's parser + zdns resolver verbatim (identical inputs)
sys.path.insert(0, str(config.ROOT))
import atlas_tokenize as atlas  # noqa: E402

NET_RE = re.compile(rb'"network"\s*:\s*"([^"]+)"')
OUT = config.PKG / "out"


def _log(msg):
    print(msg, file=sys.stderr, flush=True)


def fmt_dur(s):
    m, sec = divmod(int(s), 60)
    return f"{m}m{sec:02d}s" if s >= 60 else f"{s:.1f}s"


def haversine_km(a, b):
    (la1, lo1), (la2, lo2) = a, b
    r = 6371.0
    p1, p2 = math.radians(la1), math.radians(la2)
    dp, dl = math.radians(la2 - la1), math.radians(lo2 - lo1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _net_bounds(network):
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


# ----------------------------------------------------------------------
def _parse_and_resolve(conn, dump, limit, fresh):
    ips = set()
    n = 0
    t0 = time.monotonic()
    for rec in atlas.iter_traceroutes(dump, limit):
        ips |= atlas.hop_ips(rec)
        n += 1
    ips = sorted(ips)
    _log(f"    {n:,} traceroutes -> {len(ips):,} unique public hop IPs "
         f"({fmt_dur(time.monotonic() - t0)})")

    cache = OUT / f"run_resolved.{limit}.csv"
    # reuse our own cache, or the OLD pipeline's (out/analyze_resolved.N.csv) so
    # both systems can share one fresh resolution -> identical inputs, no 2x zdns
    old_cache = config.ROOT / "out" / f"analyze_resolved.{limit}.csv"
    src = cache if cache.exists() else (old_cache if old_cache.exists() else None)
    if not fresh and src is not None:
        with open(src, newline="", encoding="utf-8") as fh:
            host_by_ip = {r["ip"]: r["hostname"] for r in csv.DictReader(fh)
                          if r["hostname"]}
        _log(f"    using cached resolution ({src}); --fresh to redo")
    else:
        t0 = time.monotonic()
        host_by_ip = atlas.resolve_ptr_zdns(ips)
        _log(f"    {len(host_by_ip):,}/{len(ips):,} hop IPs have a PTR "
             f"({fmt_dur(time.monotonic() - t0)})")
        if host_by_ip:                  # never cache an empty (failed) resolution
            OUT.mkdir(exist_ok=True)
            with open(cache, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["ip", "hostname"])
                w.writerows([ip, host_by_ip.get(ip, "")] for ip in ips)

    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    conn.executemany(
        "INSERT INTO observation(ip,version,hostname,seen_count,sources,first_seen,"
        "last_seen) VALUES (?,?,?,1,'run',?,?) ON CONFLICT(ip) DO UPDATE SET "
        "hostname=COALESCE(excluded.hostname,observation.hostname),last_seen=excluded.last_seen",
        [(ip, ipaddress.ip_address(ip).version, host_by_ip.get(ip) or None, now, now)
         for ip in ips])
    conn.commit()
    resolved = sum(1 for ip in ips if host_by_ip.get(ip))
    return ips, resolved, host_by_ip


# ----------------------------------------------------------------------
def _fill_ipinfo(conn, ips, dump, limit):
    """Stream the IPinfo dump once; write each hop's location to ip_location."""
    fam = {4: [], 6: []}
    for ip in ips:
        v = ipaddress.ip_address(ip)
        fam[v.version].append((int(v), ip))
    srt = {v: sorted(fam[v]) for v in (4, 6)}
    ints = {v: [t[0] for t in srt[v]] for v in (4, 6)}
    ipof = {v: [t[1] for t in srt[v]] for v in (4, 6)}

    best = {ip: -1 for ip in ips}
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
                continue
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
                if plen > best[ip]:
                    best[ip] = plen
                    loc[ip] = (city, cc, coord[0], coord[1])
            if lines % 10_000_000 == 0:
                _log(f"    {lines:,} prefixes scanned · {len(loc):,} hops located "
                     f"({fmt_dur(time.monotonic() - t0)})")

    conn.execute("DELETE FROM ip_location")
    conn.executemany(
        "INSERT OR REPLACE INTO ip_location(ip,version,city,country,lat,lon,source,"
        "confidence) VALUES (?,?,?,?,?,?,'ipinfo',0.85)",
        [(ip, ipaddress.ip_address(ip).version, c, cc, la, lo_, )
         for ip, (c, cc, la, lo_) in loc.items()])
    conn.commit()
    return len(loc)


# ----------------------------------------------------------------------
def _city_match(a, b):
    from .gazetteer import norm
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ta, tb = set(na.split()), set(nb.split())
    return ta <= tb or tb <= ta


def _evaluate(conn, ips, host_by_ip):
    """Score every hop with ixp+dns+rules (IPinfo excluded) vs the IPinfo truth.

    Hostnames come from THIS run's resolution (host_by_ip), not the DB corpus, so
    the eval is self-contained and never scores off stale hostnames left over from
    a previous dump."""
    truth = conn.execute("SELECT ip,city,country,lat,lon FROM ip_location").fetchall()
    truth = {r["ip"]: r for r in truth}
    host = host_by_ip

    thr = (0.0, 0.5, 0.7)
    bk = {t: {"loc": 0, "city": 0, "cc": 0, "d": []} for t in thr}
    n_truth = located_any = 0
    for ip in ips:
        t = truth.get(ip)
        if not t or not (t["city"] or t["country"]):
            continue
        n_truth += 1
        cands = signals.from_ixp(conn, ip) + signals.from_dns(conn, host.get(ip))
        v = scoring.fuse(cands)
        if not v["located"]:
            continue
        located_any += 1
        if not v["city"]:
            continue
        for th, b in bk.items():
            if v["probability"] >= th:
                b["loc"] += 1
                if _city_match(v["city"], t["city"] or ""):
                    b["city"] += 1
                if v["country"] and t["country"] and v["country"] == t["country"].upper():
                    b["cc"] += 1
                if v["lat"] is not None and t["lat"] is not None:
                    b["d"].append(haversine_km((v["lat"], v["lon"]), (t["lat"], t["lon"])))
    return n_truth, located_any, bk


# ----------------------------------------------------------------------
def run(args):
    conn = dbm.connect(args.db)
    OUT.mkdir(exist_ok=True)
    if getattr(args, "dump", None) is None:
        args.dump = atlas.IN

    if conn.execute("SELECT COUNT(*) c FROM gazetteer").fetchone()["c"] == 0:
        _log("=== building references (PeeringDB + gazetteer) ===")
        references.build_peeringdb(conn)
        gazetteer.build(conn)

    _log("=== 1. parse + reverse-DNS ===")
    ips, resolved, host_by_ip = _parse_and_resolve(conn, args.dump, args.limit, args.fresh)
    if resolved == 0 and not args.allow_empty:
        raise SystemExit(
            "\n  ABORT: reverse-DNS produced 0 hostnames -- zdns isn't working.\n"
            "  Check that Docker + the zdns-bp image are up, or set ZDNS_CMD /\n"
            "  ZDNS_NAMESERVERS. A DNS-blind run only measures the IXP signal and\n"
            "  is not comparable to the old pipeline. (Use --allow-empty to force.)")

    _log("=== 2. IPinfo ground truth ===")
    got = _fill_ipinfo(conn, ips, args.ipinfo, args.ipinfo_limit)
    _log(f"    {got:,} hops located in IPinfo")

    _log("=== 3. mine per-operator rules ===")
    summ = rules.mine(conn, args.min_hosts, args.min_acc, verbose=False)
    _log(f"    {summ['rules_stored']} rules from {summ['domains_considered']} operators")

    _log("=== 4. evaluate (ixp+dns+rules vs IPinfo) ===")
    t0 = time.monotonic()
    n_truth, located, bk = _evaluate(conn, ips, host_by_ip)
    _log(f"    scored {len(ips):,} hops ({fmt_dur(time.monotonic() - t0)})")

    def pct(n, d):
        return f"{100*n/d:.1f}%" if d else "n/a"

    lines = []

    def out(s=""):
        print(s)
        lines.append(s)

    out("=" * 64)
    out(" dcgeo RUN  (new system)")
    out("=" * 64)
    out(f" traceroute dump : {args.dump.name if hasattr(args.dump,'name') else args.dump}")
    out(f" unique hop IPs  : {len(ips):,}")
    out(f" with rDNS       : {resolved:,}  ({pct(resolved, len(ips))})")
    out(f" in IPinfo (truth): {n_truth:,}")
    out(f" located (ixp+dns+rules, any conf): {located:,}  ({pct(located, n_truth)} of truth)")
    out("")
    out(" geolocation accuracy vs IPinfo, by confidence")
    out(f"   {'conf':<8}{'coverage':>10}{'city ok':>10}{'country ok':>12}{'median km':>11}")
    for th in (0.0, 0.5, 0.7):
        b = bk[th]
        b["d"].sort()
        med = f"{b['d'][len(b['d'])//2]:,.0f}" if b["d"] else "-"
        out(f"   p>={th:<5}{pct(b['loc'], n_truth):>10}{pct(b['city'], b['loc']):>10}"
            f"{pct(b['cc'], b['loc']):>12}{med:>11}")
    out("=" * 64)

    (OUT / "run_report.txt").write_text("\n".join(lines), encoding="utf-8")
    _log(f"\nsaved {OUT / 'run_report.txt'}")
