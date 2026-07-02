"""The fusion scorer: many Candidates in, ONE scored verdict out.

The idea in one line: independent pieces of evidence that AGREE on a place
should compound into high confidence, and evidence that DISAGREES should stay
visible instead of being silently discarded.

How a verdict is computed, step by step:

  1. GROUP BY PLACE. Candidates naming the same normalized city land in one
     group (candidates with no city group by country).

  2. ONE VOTE PER SOURCE. Inside a group, several candidates from the same
     source collapse to the strongest one — two airport tokens for Frankfurt
     are one piece of evidence, not two.

  3. NOISY-OR. The group's sources combine as
         p = 1 − ∏(1 − w_i)          (each w capped at 0.99)
     Read it as: the group is wrong only if EVERY source is wrong at once.
     Example: an operator rule (0.85) and an airport code (0.62) agreeing:
         p = 1 − (1−0.85)·(1−0.62) = 1 − 0.15·0.38 = 0.943
     Neither hint alone is conclusive; together they are 94%.

  4. COUNTRY BOOST. Sources that only know the country but agree with the
     group's country (a bare "de" backing Frankfurt) add up to two small
     0.10 boosters. This is why coarse hints (metro/region/country, all
     weighted < 0.5) can support a verdict but never create one alone.

  5. WINNER + CONFLICTS. The best group becomes the verdict; the next groups
     are reported as `conflicts` so an Amsterdam-vs-Moscow split is something
     you SEE, not something the scorer hides.

The verdict also carries `fusion` (the exact weights and formula used — shown
by `explain`) and `evidence` (every raw candidate, for the full trail).
"""
from __future__ import annotations

from collections import defaultdict

from ..hostname.gazetteer import norm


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

    # which sources vouch for each country (feeds the consistency boost)
    country_sources = defaultdict(set)
    for c in candidates:
        if c.country:
            country_sources[c.country].add(c.source)

    scored = []
    for cs in groups.values():
        by_src: dict[str, float] = {}
        for c in cs:                       # step 2: one weight per source
            by_src[c.source] = max(by_src.get(c.source, 0.0), c.weight)
        rep = max(cs, key=lambda c: c.weight)
        # step 4: country-only agreement from sources not already in the group
        extra = country_sources.get(rep.country, set()) - set(by_src)
        boosters = [0.10] * min(len(extra), 2)
        p = _noisy_or(list(by_src.values()) + boosters)
        scored.append((p, rep, by_src, len(boosters)))
    # Deterministic order, including TIES: probability first, then more
    # agreeing sources, then the stronger single source, then name. Without
    # the explicit tiebreak the winner among equal-probability groups
    # depended on set iteration order — i.e. on the process's random hash
    # seed — and benchmark accuracy wobbled a few points between runs.
    scored.sort(key=lambda s: (-s[0], -len(s[2]), -max(s[2].values()),
                               s[1].country or "~", norm(s[1].city) or "~"))

    p, rep, by_src, n_boost = scored[0]
    radius = 25 if ("ixp" in by_src or "ipinfo" in by_src) else 50
    terms = [f"(1-{w:.2f})" for w in by_src.values()] + ["(1-0.10)"] * n_boost
    return {
        "located": True,
        "city": rep.city,
        "country": rep.country,
        "lat": rep.lat,
        "lon": rep.lon,
        "probability": round(p, 3),
        "radius_km": radius,
        "sources": sorted(by_src),
        "fusion": {                       # the arithmetic, for explain/debug
            "weights": {s: round(w, 3) for s, w in sorted(by_src.items())},
            "country_boosters": n_boost,
            "formula": "p = 1 - " + "*".join(terms) + f" = {p:.3f}",
        },
        "conflicts": [{"city": r.city, "country": r.country,
                       "probability": round(pp, 3)}
                      for pp, r, _, _ in scored[1:4]],
        "evidence": [{"source": c.source, "city": c.city, "country": c.country,
                      "weight": c.weight, "detail": c.detail}
                     for c in candidates],
    }
