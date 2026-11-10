"""Fuse many candidates into one verdict.

1. Candidates outside the hop's probe disk get weight 0 (kept for the record).
2. Candidates are grouped into places: coordinates within GEOMETRY_MERGE_KM,
   the same normalized name, or a coordinate-less name contained in another.
3. Inside a place, readings of the same hostname token count once (the
   strongest), evidence without a token counts once per source.
4. Each place scores p = 1 - prod(1 - w) over its votes, plus up to two
   0.10 boosts for other sources naming the same country. The best place wins.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace

from .. import settings
from ..hostname.gazetteer import normalize_name
from .geometry import haversine_km

# The level of claim each source makes; Candidate.granularity overrides it.
GRANULARITY = {
    "ixp": "metro", "dns_city": "city", "dns_airport": "city",
    "dns_airport_other": "city", "dns_clli": "city", "dns_locode": "city",
    "dialect_rule": "city", "dns_metro": "metro", "dns_region": "region",
    "dns_country": "country", "neighbor": "metro", "disk": "region",
    "asn_facility": "city",
}
GRANULARITY_ORDER = {"city": 0, "metro": 1, "region": 2, "country": 3}
CLAIM_RADIUS_KM = {"city": 50, "metro": 50, "region": 300, "country": 1000}
COUNTRY_BOOST = 0.10


@dataclass
class Fusion:
    """The fused verdict for one hop."""
    located: bool
    city: str = ""
    country: str = ""
    lat: float | None = None
    lon: float | None = None
    probability: float = 0.0
    radius_km: float | None = None
    granularity: str = ""
    sources: list = field(default_factory=list)
    evidence_units: dict = field(default_factory=dict)   # vote -> weight
    country_boosters: int = 0
    formula: str = ""
    runner_ups: list = field(default_factory=list)       # [(city, cc, p)], up to 3


@dataclass(frozen=True)
class Verdict:
    """What the run keeps per IP from its latest fusion."""
    city: str
    country: str
    lat: float | None
    lon: float | None
    p: float
    granularity: str
    sources: tuple
    located: bool

    @classmethod
    def from_fusion(cls, f: Fusion) -> "Verdict":
        return cls(city=f.city or "", country=f.country or "", lat=f.lat,
                   lon=f.lon, p=f.probability,
                   granularity=f.granularity if f.located else "city",
                   sources=tuple(f.sources), located=f.located)

    def with_p(self, p: float) -> "Verdict":
        return replace(self, p=p)


def noisy_or(weights) -> float:
    p = 1.0
    for w in weights:
        p *= 1.0 - max(0.0, min(0.99, w))
    return 1.0 - p


def claim_granularity(candidates, has_city: bool) -> str:
    """The finest level any candidate of the winning place claims."""
    if not has_city:
        return "country"
    level = "country"
    for c in candidates:
        own = c.granularity or GRANULARITY.get(c.source, "city")
        if GRANULARITY_ORDER.get(own, 0) < GRANULARITY_ORDER.get(level, 3):
            level = own
    return level


def fuse(candidates, disk=None) -> Fusion:
    """Fuse candidates into one verdict. `disk` (lat, lon, radius_km), when
    given, vetoes candidates whose place cannot lie inside it."""
    if not candidates:
        return Fusion(located=False)
    cands = _apply_disk_veto(list(candidates), disk)
    places = _group_into_places(cands)

    # which sources mention each country (for the consistency boost)
    sources_by_country = defaultdict(set)
    for c in cands:
        if c.country:
            sources_by_country[c.country].add(c.source)

    scored = []
    for group in places:
        votes: dict[str, float] = {}           # evidence unit -> weight
        by_source: dict[str, float] = {}       # source -> strongest weight
        for c in group:
            unit = f"tok:{c.token}" if c.token else f"src:{c.source}"
            votes[unit] = max(votes.get(unit, 0.0), c.weight)
            by_source[c.source] = max(by_source.get(c.source, 0.0), c.weight)
        with_city = [c for c in group if c.city]
        representative = max(with_city or group,
                             key=lambda c: (c.weight, c.lat is not None,
                                            -len(normalize_name(c.city))))
        other_sources = (sources_by_country.get(representative.country, set())
                         - set(by_source))
        boosts = [COUNTRY_BOOST] * min(len(other_sources), 2)
        p = noisy_or(list(votes.values()) + boosts)
        scored.append((p, representative, votes, by_source, len(boosts), group))
    scored.sort(key=lambda s: (-s[0], -len(s[2]), -max(s[2].values()),
                               s[1].country or "~",
                               normalize_name(s[1].city) or "~"))

    p, best, votes, by_source, n_boosts, group = scored[0]
    granularity = claim_granularity(group, bool(best.city))
    radius = 25 if "ixp" in by_source else CLAIM_RADIUS_KM.get(granularity, 50)
    terms = [f"(1-{w:.2f})" for w in [*votes.values(), *[COUNTRY_BOOST] * n_boosts]]
    return Fusion(
        located=True,
        city=best.city,
        country=best.country,
        lat=best.lat,
        lon=best.lon,
        probability=round(p, 3),
        radius_km=radius,
        granularity=granularity,
        sources=sorted(by_source),
        evidence_units={u: round(w, 3) for u, w in sorted(votes.items())},
        country_boosters=n_boosts,
        formula="p = 1 - " + "*".join(terms) + f" = {p:.3f}",
        runner_ups=[(r.city, r.country, round(pp, 3))
                    for pp, r, _v, _s, _b, _g in scored[1:4]],
    )


def _apply_disk_veto(cands: list, disk) -> list:
    """Weight 0 for candidates whose coordinates lie outside the disk.
    The vetoed copy does not keep a granularity override."""
    if disk is None:
        return cands
    dlat, dlon, radius = disk
    out = []
    for c in cands:
        if c.lat is not None and c.source != "disk":
            if haversine_km((dlat, dlon), (c.lat, c.lon)) > radius + settings.DISK_SLACK_KM:
                c = replace(c, weight=0.0, detail=c.detail + " [disk-veto]",
                            granularity="")
        out.append(c)
    return out


def _group_into_places(cands: list) -> list[list]:
    """Union-find over the candidates; returns the groups in first-member order."""
    n = len(cands)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        parent[find(i)] = find(j)

    with_coords = [i for i in range(n)
                   if cands[i].lat is not None and cands[i].city]
    for a in range(len(with_coords)):
        for b in range(a + 1, len(with_coords)):
            i, j = with_coords[a], with_coords[b]
            if haversine_km((cands[i].lat, cands[i].lon),
                            (cands[j].lat, cands[j].lon)) <= settings.GEOMETRY_MERGE_KM:
                union(i, j)

    # the same normalized (city, country) is always one place
    first_by_name: dict[tuple, int] = {}
    for i in range(n):
        if not cands[i].city:
            continue
        key = (normalize_name(cands[i].city), cands[i].country)
        if key in first_by_name:
            union(i, first_by_name[key])
        else:
            first_by_name[key] = i

    # a city without coordinates joins the first located city whose name
    # contains it (or is contained in it), same country or unknown
    for i in range(n):
        c = cands[i]
        if c.city and c.lat is None:
            words = set(normalize_name(c.city).split())
            for j in with_coords:
                if cands[j].country and c.country and cands[j].country != c.country:
                    continue
                other = set(normalize_name(cands[j].city).split())
                if words <= other or other <= words:
                    union(i, j)
                    break

    # country-only candidates form one group per country
    first_by_country: dict[str, int] = {}
    for i in range(n):
        if not cands[i].city:
            key = cands[i].country
            if key in first_by_country:
                union(i, first_by_country[key])
            else:
                first_by_country[key] = i

    groups = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(cands[i])
    return list(groups.values())
