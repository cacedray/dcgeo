"""locate/ — FROM EVIDENCE TO A VERDICT.

    signals.py   each kind of evidence -> located Candidates
    scoring.py   many Candidates -> one scored verdict (noisy-OR fusion)
    facility.py  city verdict -> ranked PeeringDB facilities (the building)

`locate()` is the front door for a single IP/hostname: gather candidates
from every signal, fuse. The CLI `find`, the HTTP API and `explain` call it.

`locate_trace()` is the trace-aware variant: it sees a WHOLE traceroute
(ips + hostnames + RTTs), so hops stop being independent — a hop's RTT
delta to a confidently-located neighbour bounds how far away it can be
(light in fiber covers ~100 km per RTT-millisecond, round trip). Candidate
cities outside that reach are physically impossible and get vetoed;
candidates that fit tightly gain an `rtt` corroboration candidate, and the
fusion runs as usual. This is the pluggable-signal contract at work: RTT
arrives as one more Candidate source, BGP can do the same next week.
"""
from __future__ import annotations

import ipaddress
from collections import defaultdict

from .. import config
from ..hostname.gazetteer import norm
from ..report.text import haversine_km
from . import scoring, signals

# physics: RTT delta of D ms cannot bridge more than ~KM_PER_MS * D km
KM_PER_MS = 100.0
# Measurement-noise allowance before a veto fires. 3 ms ≈ 300 km of grace:
# min-RTT deltas on real 200 km backbone links routinely read ~0 ms
# (asymmetric return paths — 11.9% of measured deltas are even negative,
# experiment/RTT_CITY_FINDINGS.md), so anything tighter vetoes true links.
SLACK_MS = 3.0
VETO_FACTOR = 0.25      # impossible candidates keep this fraction of weight


def _resolve_target(conn, target: str):
    """Accept an IP or a hostname; fill in the other half from the corpus if
    we have seen it before. Returns (ip, hostname) — either may be None."""
    try:
        ipaddress.ip_address(target)
    except ValueError:                       # not an IP -> treat as hostname
        row = conn.execute("SELECT ip FROM observation WHERE hostname=? LIMIT 1",
                           (target,)).fetchone()
        return (row["ip"] if row else None), target
    row = conn.execute("SELECT hostname FROM observation WHERE ip=?",
                       (target,)).fetchone()
    return target, (row["hostname"] if row else None)


def _candidates(conn, ip, host, use):
    cands = []
    if ip and "ixp" in use:
        cands += signals.from_ixp(conn, ip)
    if ip and "ipinfo" in use:
        cands += signals.from_ipinfo(conn, ip)
    if "dns" in use:
        cands += signals.from_dns(conn, host)
    return cands


def locate(conn, target: str, use=("ixp", "ipinfo", "dns")) -> dict:
    """The scored verdict for an IP or hostname, fusing the selected signals.

    `use` exists so evaluations can hold a signal out — the benchmark passes
    only "dns" and keeps IPinfo as untouched ground truth.
    """
    ip, host = _resolve_target(conn, target)
    verdict = scoring.fuse(_candidates(conn, ip, host, use))
    verdict.update(query=target, ip=ip, hostname=host)
    return verdict


# ----------------------------------------------------------------------
# trace-aware location (RTT consistency)
# ----------------------------------------------------------------------
_COORD_CACHE: dict | None = None


def city_coords(conn, city: str, country: str = ""):
    """(lat, lon) for a city, from the facility table (median of buildings)
    then the gazetteer. None when nowhere recorded."""
    global _COORD_CACHE
    if _COORD_CACHE is None:
        pts = defaultdict(list)
        for r in conn.execute("SELECT city, country, lat, lon FROM facility "
                              "WHERE lat IS NOT NULL AND lon IS NOT NULL "
                              "AND city IS NOT NULL"):
            pts[(norm(r["city"]), (r["country"] or "").upper())].append(
                (r["lat"], r["lon"]))
        for r in conn.execute("SELECT city, country, lat, lon FROM gazetteer "
                              "WHERE lat IS NOT NULL AND lon IS NOT NULL "
                              "AND type='dns_city'"):
            pts.setdefault((norm(r["city"]), (r["country"] or "").upper()),
                           []).append((r["lat"], r["lon"]))
        _COORD_CACHE = {}
        for key, ll in pts.items():
            lats = sorted(p[0] for p in ll)
            lons = sorted(p[1] for p in ll)
            _COORD_CACHE[key] = (lats[len(lats) // 2], lons[len(lons) // 2])
    return _COORD_CACHE.get((norm(city), (country or "").upper()))


def _pair_prior(conn, city_a, cc_a, city_b, cc_b):
    """Measured RTT stats for a city pair (learn rtt), or None."""
    a, b = sorted([(norm(city_a), (cc_a or "").upper()),
                   (norm(city_b), (cc_b or "").upper())])
    return conn.execute(
        "SELECT n, dist_km, p10, median, p90 FROM city_rtt WHERE "
        "city_a=? AND cc_a=? AND city_b=? AND cc_b=?",
        (a[0], a[1], b[0], b[1])).fetchone()


def locate_trace(conn, hops, use=("ixp", "ipinfo", "dns")) -> list[dict]:
    """Verdicts for a whole traceroute: hops = [{ip, hostname, rtt_ms}].

    Pass 1 locates every hop independently. Pass 2 re-fuses each hop with
    RTT knowledge against its nearest confident ANCHOR hop (p >= 0.85 with
    a city): candidate cities the RTT delta cannot physically reach are
    scaled down (veto), candidates the delta fits — or that the measured
    city-pair table confirms — gain an `rtt` corroboration.

    Every returned verdict carries hop bookkeeping (`rtt_ms`) plus, when
    pass 2 changed anything, an `rtt_check` note with the anchor and the
    numbers, so `traceroute` output can show its work.
    """
    prelim = []
    for h in hops:
        ip, host = h.get("ip"), h.get("hostname")
        if ip and not host:
            _, host = _resolve_target(conn, ip)
        cands = _candidates(conn, ip, host, use)
        v = scoring.fuse(cands)
        v.update(ip=ip, hostname=host, rtt_ms=h.get("rtt_ms"))
        prelim.append((v, cands))

    anchors = [i for i, (v, _) in enumerate(prelim)
               if v["located"] and v["city"] and v["probability"] >= 0.85
               and prelim[i][0]["rtt_ms"] is not None]

    out = []
    for i, (v, cands) in enumerate(prelim):
        others = [j for j in anchors if j != i]
        if not cands or v["rtt_ms"] is None or not others:
            out.append(v)
            continue
        # Anchors are checked too — against their nearest FELLOW anchor. An
        # anycast IP whose registered location says Brisbane while it sits
        # 1 ms from a Frankfurt hop is exactly the case this catches.
        near = min(others, key=lambda j: (abs(j - i), j))
        av = prelim[near][0]
        delta = abs(v["rtt_ms"] - av["rtt_ms"])
        reach_km = KM_PER_MS * (delta + SLACK_MS)
        a_coord = ((av["lat"], av["lon"])
                   if av["lat"] is not None else
                   city_coords(conn, av["city"], av["country"]))
        if a_coord is None:
            out.append(v)
            continue

        adjusted, notes = [], []
        seen_ok = set()
        for c in cands:
            coord = ((c.lat, c.lon) if c.lat is not None
                     else city_coords(conn, c.city, c.country))
            if not c.city or coord is None:
                adjusted.append(c)
                continue
            d = haversine_km(a_coord, coord)
            if d > reach_km:                      # physically impossible
                adjusted.append(type(c)(c.city, c.country, c.lat, c.lon,
                                        c.source, c.weight * VETO_FACTOR,
                                        c.detail + " [rtt-veto]"))
                notes.append(f"veto {c.city}: {d:,.0f} km from "
                             f"{av['city']} > reach {reach_km:,.0f} km")
                continue
            adjusted.append(c)
            key = (norm(c.city), c.country)
            if key in seen_ok:
                continue
            seen_ok.add(key)
            prior = _pair_prior(conn, c.city, c.country,
                                av["city"], av["country"])
            fits_pair = (prior is not None and (prior["n"] or 0) >= 30
                         and delta <= (prior["p90"] or 0) + SLACK_MS)
            # tiny delta = the hop is essentially AT the anchor's metro; only
            # then does bare reachability corroborate (a 10 ms delta reaches
            # a thousand km — corroborating every city in that circle would
            # inflate weak verdicts across the board)
            fits_tight = delta <= 2.5 and d <= KM_PER_MS * (delta + SLACK_MS)
            if fits_pair or fits_tight:
                detail = (f"Δ{delta:.1f} ms to {av['city']} fits "
                          + (f"measured pair (median {prior['median']:.1f} ms)"
                             if fits_pair else f"{d:,.0f} km"))
                adjusted.append(type(c)(c.city, c.country, c.lat, c.lon,
                                        "rtt", config.PRIORS["rtt"], detail))
        nv = scoring.fuse(adjusted)
        nv.update(ip=v["ip"], hostname=v["hostname"], rtt_ms=v["rtt_ms"])
        nv["rtt_check"] = {
            "anchor_hop": near, "anchor_city": av["city"],
            "delta_ms": round(delta, 2), "reach_km": round(reach_km),
            "notes": notes[:4],
        }
        out.append(nv)
    return out
