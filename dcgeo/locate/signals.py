"""Signal extractors: turn the data we hold into located Candidates.

Three signals exist today; each is one small function returning a list of
Candidates, and the scorer treats them all the same. Adding a signal (BGP
origin -> facility, neighbouring /24, RTT bounds) means writing one more
`from_*` function and calling it in locate() — nothing else changes.

    from_ixp     the IP sits inside an exchange's peering LAN (PeeringDB).
                 Strongest signal, and works on hops with NO hostname at all.
    from_ipinfo  a known location for exactly this IP (or its prefix) is in
                 the store. In production a normal signal; in evaluations it
                 is HELD OUT as the ground truth.
    from_dns     the reverse-DNS name contains geo hints: tokenize the name,
                 read each token via gazetteer + decoders, and apply the
                 operator's learned naming rule if we have one.
"""
from __future__ import annotations

from .. import config
from ..candidate import Candidate
from ..hostname import gazetteer, places, tokenize
from ..learn import rules
from ..store import db as dbm


def from_ixp(conn, ip) -> list[Candidate]:
    row = dbm.lpm(conn, "ixp_prefix", ip)
    if not row:
        return []
    return [Candidate(row["city"] or "", (row["country"] or "").upper(),
                      None, None, "ixp", config.PRIORS["ixp"],
                      detail=row["ix_name"] or "")]


def from_ipinfo(conn, ip) -> list[Candidate]:
    # exact point first (primary-key lookup), then the best covering prefix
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


# what the conservative first-generation DNS signal accepted (the benchmark's
# `--legacy` mode reproduces exactly this)
_LEGACY_TYPES = ("dns_city", "dns_airport")


def from_dns(conn, hostname, legacy=False) -> list[Candidate]:
    """Geo candidates read out of the reverse-DNS name.

    Default path: over-generate tokens (two tiers), read whole labels via
    gazetteer + decoders, read window fragments via the decoders only, then
    let the operator's learned rule fire at high weight. legacy=True keeps
    the old conservative behaviour for before/after comparisons.

    Result is deduplicated to one candidate per (source, city, country),
    keeping the highest weight — two "fra" tokens are one piece of evidence,
    not two.
    """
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

    # sorted() so candidate order (and with it any tie in the scorer) never
    # depends on set iteration order / the process hash seed
    full, windows = tokenize.geo_tokens(hostname)
    for tok in sorted(full):               # whole labels: gazetteer + decoders
        for c in places.token_candidates(conn, tok, use_gazetteer=True):
            add(c.city, c.country, c.lat, c.lon, c.source, c.weight, c.detail)
    for tok in sorted(windows):            # fragments: decoders only (CLLI)
        for c in places.token_candidates(conn, tok, use_gazetteer=False):
            add(c.city, c.country, c.lat, c.lon, c.source, c.weight, c.detail)
    for c in rules.apply(conn, hostname):  # learned operator rule, high weight
        add(c.city, c.country, c.lat, c.lon, c.source, c.weight, c.detail)
    return list(best.values())
