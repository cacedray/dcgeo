"""The fusion scorer: many Candidates in, ONE scored verdict out.

The idea in one line: independent pieces of evidence that AGREE on a place
should compound into high confidence, and evidence that DISAGREES should stay
visible instead of being silently discarded.

`_fuse_v2` (the pre-2.0 scorer `_fuse_v1` lives under the git tag
v1.0-final). Three measured repairs (audit findings 9 + 7):

  1. PLACE GEOMETRY GROUPING. Candidates whose coordinates lie within
     ~25 km are ONE place — "Frankfurt" and "Frankfurt am Main" reinforce
     instead of competing. Coordless candidates attach by name subset.

  2. ONE VOTE PER TOKEN. Inside a group, candidates read out of the SAME
     hostname token collapse to the strongest reading. "fra" decoded as an
     airport code AND matched by an operator rule is one observation of
     one token — noisy-OR multiplying it as two independent 0.62/0.85
     signals was the measured triple-count (+43 pp overconfidence).
     Token-less evidence (ixp, neighbor, disk) still votes per source.

  3. GRANULARITY. Every verdict says what kind of claim it makes
     (city | metro | region | country), so the grader can grade it at its
     own level — region predictions stopped being graded as cities (0%
     correct by construction) and country-only verdicts stopped being
     dropped.

Mechanics: noisy-OR fusion
    p = 1 − ∏(1 − w_i)          (each w capped at 0.99)
plus up to two 0.10 country-consistency boosters, a deterministic
tiebreak, and the full evidence trail in the verdict.
"""
from __future__ import annotations

from collections import defaultdict

from ..core import config
from ..hostname.gazetteer import norm
from ..report.text import haversine_km

# what kind of place claim each source makes (Candidate.granularity
# overrides, e.g. an operator rule that captures a region code)
GRANULARITY = {
    "ixp": "metro", "dns_city": "city", "dns_airport": "city",
    "dns_airport_other": "city", "dns_clli": "city", "dns_locode": "city",
    "dialect_rule": "city", "dns_metro": "metro", "dns_region": "region",
    "dns_country": "country", "neighbor": "metro", "disk": "region",
    "probe_metro": "metro", "asn_facility": "city",
}
_GRAN_ORDER = {"city": 0, "metro": 1, "region": 2, "country": 3}
_RADIUS = {"city": 50, "metro": 50, "region": 300, "country": 1000}


def _noisy_or(weights) -> float:
    p = 1.0
    for w in weights:
        p *= (1.0 - max(0.0, min(0.99, w)))
    return 1.0 - p


def _granularity(cands, has_city: bool) -> str:
    if not has_city:
        return "country"
    g = "country"
    for c in cands:
        cg = getattr(c, "granularity", "") or GRANULARITY.get(c.source, "city")
        if _GRAN_ORDER.get(cg, 0) < _GRAN_ORDER.get(g, 3):
            g = cg
    return g


def fuse(candidates, disk=None) -> dict:
    """Fuse candidates into one verdict. disk: optional (lat, lon,
    radius_km) probe-disk constraint — candidates whose place physically
    cannot be inside it are vetoed (weight 0, still in the trail)."""
    return _fuse_v2(candidates, disk=disk)


# ----------------------------------------------------------------------
# generation 2 (the default)
# ----------------------------------------------------------------------
def _fuse_v2(candidates, disk=None) -> dict:
    if not candidates:
        return {"located": False, "probability": 0.0, "evidence": []}

    # Phase R hard veto: a candidate place outside the tightest sound probe
    # disk is physically unreachable. Weight goes to 0 (stays visible in
    # the trail); the disk itself is ~98-99% sound net of anycast, unlike
    # the deleted hop-delta veto (25.4% false-fire).
    cands = list(candidates)
    vetoed = []
    if disk is not None:
        dlat, dlon, dr = disk
        checked = []
        for c in cands:
            if c.lat is not None and c.source != "disk":
                d = haversine_km((dlat, dlon), (c.lat, c.lon))
                if d > dr + config.DISK_SLACK_KM:
                    vetoed.append((c, round(d)))
                    c = type(c)(c.city, c.country, c.lat, c.lon, c.source,
                                0.0, c.detail + " [disk-veto]", c.token)
            checked.append(c)
        cands = checked

    # ---- 1. place-geometry grouping ----------------------------------
    # union-find over the candidates: coordinate pairs within the merge
    # radius are one place; coordless candidates attach by name subset.
    n = len(cands)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        parent[find(i)] = find(j)

    coordful = [i for i in range(n) if cands[i].lat is not None
                and cands[i].city]
    for ai in range(len(coordful)):
        for bi in range(ai + 1, len(coordful)):
            i, j = coordful[ai], coordful[bi]
            if haversine_km((cands[i].lat, cands[i].lon),
                            (cands[j].lat, cands[j].lon)) \
                    <= config.GEOMETRY_MERGE_KM:
                union(i, j)
    # same normalized (city, country) string is always one place, coords
    # or not; then coordless city candidates attach by name-subset match
    by_name: dict[tuple, int] = {}
    for i in range(n):
        if not cands[i].city:
            continue
        key = (norm(cands[i].city), cands[i].country)
        if key in by_name:
            union(i, by_name[key])
        else:
            by_name[key] = i
    for i in range(n):
        c = cands[i]
        if c.city and c.lat is None:
            na = set(norm(c.city).split())
            for j in coordful:
                if cands[j].country and c.country \
                        and cands[j].country != c.country:
                    continue
                nb = set(norm(cands[j].city).split())
                if na <= nb or nb <= na:
                    union(i, j)
                    break
    # country-only candidates group per country
    cc_root: dict[str, int] = {}
    for i in range(n):
        if not cands[i].city:
            key = cands[i].country
            if key in cc_root:
                union(i, cc_root[key])
            else:
                cc_root[key] = i

    groups = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(cands[i])

    # which sources vouch for each country (consistency boost, as in v1)
    country_sources = defaultdict(set)
    for c in cands:
        if c.country:
            country_sources[c.country].add(c.source)

    # ---- 2.+3. per-token dedup, noisy-OR ------------------------------
    scored = []
    for cs in groups.values():
        votes: dict[str, float] = {}       # evidence unit -> weight
        srcs: dict[str, float] = {}        # per-source max (for reporting)
        for c in cs:
            unit = f"tok:{c.token}" if c.token else f"src:{c.source}"
            votes[unit] = max(votes.get(unit, 0.0), c.weight)
            srcs[c.source] = max(srcs.get(c.source, 0.0), c.weight)
        city_cands = [c for c in cs if c.city]
        rep = max(city_cands or cs,
                  key=lambda c: (c.weight, c.lat is not None,
                                 -len(norm(c.city))))
        extra = country_sources.get(rep.country, set()) - set(srcs)
        boosters = [0.10] * min(len(extra), 2)
        p = _noisy_or(list(votes.values()) + boosters)
        scored.append((p, rep, votes, srcs, len(boosters), cs))
    scored.sort(key=lambda s: (-s[0], -len(s[2]), -max(s[2].values()),
                               s[1].country or "~", norm(s[1].city) or "~"))

    p, rep, votes, srcs, n_boost, cs = scored[0]
    gran = _granularity(cs, bool(rep.city))
    radius = 25 if "ixp" in srcs else _RADIUS.get(gran, 50)
    terms = [f"(1-{w:.2f})" for w in votes.values()] + ["(1-0.10)"] * n_boost
    out = {
        "located": True,
        "city": rep.city,
        "country": rep.country,
        "lat": rep.lat,
        "lon": rep.lon,
        "probability": round(p, 3),
        "radius_km": radius,
        "granularity": gran,
        "sources": sorted(srcs),
        "fusion": {
            "weights": {s: round(w, 3) for s, w in sorted(srcs.items())},
            "evidence_units": {u: round(w, 3)
                               for u, w in sorted(votes.items())},
            "country_boosters": n_boost,
            "formula": "p = 1 - " + "*".join(terms) + f" = {p:.3f}",
        },
        "conflicts": [{"city": r.city, "country": r.country,
                       "probability": round(pp, 3)}
                      for pp, r, _, _, _, _ in scored[1:4]],
        "evidence": [{"source": c.source, "city": c.city, "country": c.country,
                      "weight": c.weight, "detail": c.detail}
                     for c in cands],
    }
    if vetoed:
        out["disk_vetoed"] = [{"city": c.city, "km_outside": d}
                              for c, d in vetoed[:4]]
    return out
