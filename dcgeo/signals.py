"""Signal extractors: each turns the data we have into located Candidates.

Adding a new signal (BGP-origin->facility, neighbour borrow, RTT, learned
operator rule) means adding one `from_*` function and calling it in cli.find --
the fusion scorer treats them all uniformly.
"""
from __future__ import annotations

from . import config, db as dbm, gazetteer, resolve, rules, tokenize
from .resolve import Candidate  # shared dataclass


def from_ixp(conn, ip) -> list[Candidate]:
    row = dbm.lpm(conn, "ixp_prefix", ip)
    if not row:
        return []
    return [Candidate(row["city"] or "", (row["country"] or "").upper(),
                      None, None, "ixp", config.PRIORS["ixp"],
                      detail=row["ix_name"] or "")]


def from_ipinfo(conn, ip) -> list[Candidate]:
    # exact known point first (O(1)), then a CIDR range match if we have one
    row = conn.execute("SELECT * FROM ip_location WHERE ip=?", (ip,)).fetchone()
    if row is None:
        row = dbm.lpm(conn, "prefix_location", ip)
    if not row:
        return []
    return [Candidate(row["city"] or "", (row["country"] or "").upper(),
                      row["lat"] if "lat" in row.keys() else None,
                      row["lon"] if "lon" in row.keys() else None, "ipinfo",
                      row["confidence"] if row["confidence"] is not None
                      else config.PRIORS["ipinfo"], detail=row["source"] or "")]


# the conservative phase-1 gazetteer types (used by the legacy benchmark path)
_LEGACY_TYPES = ("dns_city", "dns_airport")


def from_dns(conn, hostname, legacy=False) -> list[Candidate]:
    """DNS signal. Phase-2 (default): over-generate tokens, resolve each via the
    gazetteer (lookup tables) and the pattern decoders (CLLI/region/metro/country).
    `legacy=True` reproduces the phase-1 behaviour (conservative tokenizer, only
    city/airport gazetteer hits, no decoders) for an apples-to-apples benchmark.
    Deduped to one candidate per (type, city, country), highest weight."""
    if not hostname:
        return []
    best: dict[tuple, Candidate] = {}

    def add(city, cc, lat, lon, source, weight, tok):
        key = (source, city, cc)
        if key not in best or weight > best[key].weight:
            best[key] = Candidate(city, cc, lat, lon, source, weight, detail=tok)

    if legacy:
        for tok in set(tokenize.tokenize(hostname)):
            for g in gazetteer.lookup(conn, tok):
                if g["type"] in _LEGACY_TYPES:
                    add(g["city"] or "", (g["country"] or "").upper(),
                        g["lat"], g["lon"], g["type"], g["weight"], tok)
        return list(best.values())

    full, windows = tokenize.geo_tokens(hostname)
    for tok in full:                       # gazetteer + decoders on whole labels
        for c in resolve.token_candidates(conn, tok, use_gazetteer=True):
            add(c.city, c.country, c.lat, c.lon, c.source, c.weight, c.detail)
    for tok in windows:                    # decoders only (CLLI on embedded codes)
        for c in resolve.token_candidates(conn, tok, use_gazetteer=False):
            add(c.city, c.country, c.lat, c.lon, c.source, c.weight, c.detail)
    for c in rules.apply(conn, hostname):  # learned per-operator rule (high weight)
        add(c.city, c.country, c.lat, c.lon, c.source, c.weight, c.detail)
    return list(best.values())
