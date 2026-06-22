"""Fusion scorer -- combine Candidates into one calibrated verdict.

Candidates are grouped by city; within a group, independent sources combine with
noisy-OR (agreement compounds toward 1.0). The best group wins; the runners-up
are reported as conflicts so disagreements are surfaced, not hidden.
"""
from __future__ import annotations

from collections import defaultdict

from .gazetteer import norm


def _noisy_or(weights) -> float:
    p = 1.0
    for w in weights:
        p *= (1.0 - max(0.0, min(0.99, w)))
    return 1.0 - p


def fuse(candidates) -> dict:
    if not candidates:
        return {"located": False, "probability": 0.0, "evidence": []}

    groups = defaultdict(list)
    for c in candidates:
        groups[norm(c.city) or f"cc:{c.country}"].append(c)

    # which sources vouch for each country (for the consistency boost below)
    country_sources = defaultdict(set)
    for c in candidates:
        if c.country:
            country_sources[c.country].add(c.source)

    scored = []
    for cs in groups.values():
        by_src = {}
        for c in cs:                       # one weight per distinct source
            by_src[c.source] = max(by_src.get(c.source, 0.0), c.weight)
        rep = max(cs, key=lambda c: c.weight)
        # boost: independent sources that agree on the country but aren't already
        # counted in this city group (e.g. a bare 'de' code backing 'Frankfurt').
        extra = country_sources.get(rep.country, set()) - set(by_src)
        boosters = [0.10] * min(len(extra), 2)
        scored.append((_noisy_or(list(by_src.values()) + boosters), rep, by_src))
    scored.sort(reverse=True, key=lambda t: t[0])

    p, rep, by_src = scored[0]
    radius = 25 if ("ixp" in by_src or "ipinfo" in by_src) else 50
    return {
        "located": True,
        "city": rep.city,
        "country": rep.country,
        "lat": rep.lat,
        "lon": rep.lon,
        "probability": round(p, 3),
        "radius_km": radius,
        "sources": sorted(by_src),
        "conflicts": [{"city": r.city, "country": r.country,
                       "probability": round(pp, 3)}
                      for pp, r, _ in scored[1:4]],
        "evidence": [{"source": c.source, "city": c.city, "country": c.country,
                      "weight": c.weight, "detail": c.detail}
                     for c in candidates],
    }
