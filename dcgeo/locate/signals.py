"""Signal extractors: turn the data we hold into located Candidates.

Each signal is one small function returning a list of Candidates, and the
scorer treats them all the same. Adding a signal means writing one more
`from_*` function and calling it in locate() — nothing else changes.

    from_ixp       the IP sits inside an exchange's peering LAN (PeeringDB).
                   Strongest signal, and works on hops with NO hostname.
    from_dns       the reverse-DNS name contains geo hints: tokenize the
                   name, read each token via gazetteer + decoders, apply
                   the operator's learned naming rule if we have one.
    from_disk      Phase R: the tightest sound probe-anchored disk is small
                   enough to NAME a metro (IPmap single-radius style). The
                   disk itself comes from the node table (store/graph.py).
    neighbor_candidate
                   M3 helper: the single-city adjacent-anchor inheritance
                   candidate at its measured operating point. The batch
                   scorer (locate/trace_batch.py) drives it over context
                   files; the live traceroute command uses it per trace.

`from_ipinfo` IS GONE (M2, scope rule 2): IPinfo is ground truth and a
display-only comparison — it never scores. The truth DB has no import
path from this module.
"""
from __future__ import annotations

from ..core import config
from ..core.candidate import Candidate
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


# what the conservative first-generation DNS signal accepted (the benchmark's
# `--legacy` mode reproduces exactly this)
_LEGACY_TYPES = ("dns_city", "dns_airport")


def from_dns(conn, hostname, legacy=False) -> list[Candidate]:
    """Geo candidates read out of the reverse-DNS name.

    Default path: over-generate tokens (tokenize.geo_tokens), read whole
    labels via gazetteer + decoders, read window fragments via the decoders
    only, then let the operator's learned rule fire at high weight. Every
    candidate carries the TOKEN it came from, so fusion v2 can collapse
    same-token readings into one evidence unit. legacy=True keeps the old
    conservative behaviour for before/after comparisons.
    """
    if not hostname:
        return []
    best: dict[tuple, Candidate] = {}

    def add(c: Candidate):
        key = (c.source, c.city, c.country, c.token)
        if key not in best or c.weight > best[key].weight:
            best[key] = c

    if legacy:
        for tok in set(tokenize.tokenize(hostname)):
            for g in gazetteer.lookup(conn, tok):
                if g["type"] in _LEGACY_TYPES:
                    add(Candidate(g["city"] or "", (g["country"] or "").upper(),
                                  g["lat"], g["lon"], g["type"], g["weight"],
                                  tok, token=tok))
        return list(best.values())

    if config.FUSION == "v1":
        # the reproduction path: pre-M4 tokenizer + ungated country codes,
        # so DCGEO_FUSION=v1 re-creates the audited verdicts exactly
        full_v1, windows_v1 = tokenize.geo_tokens_v1(hostname)
        for tok in sorted(full_v1):
            for c in places.token_candidates(conn, tok, use_gazetteer=True,
                                             whole_label=True):
                add(c)
        for tok in sorted(windows_v1):
            for c in places.token_candidates(conn, tok, use_gazetteer=False,
                                             whole_label=True):
                add(c)
        for c in rules.apply(conn, hostname):
            add(c)
        return list(best.values())

    # sorted() so candidate order (and with it any tie in the scorer) never
    # depends on set iteration order / the process hash seed
    full, windows, whole_labels = tokenize.geo_tokens(hostname)
    for tok in sorted(full):               # whole tokens: gazetteer + decoders
        for c in places.token_candidates(conn, tok, use_gazetteer=True,
                                         whole_label=tok in whole_labels):
            add(c)
    for tok in sorted(windows - full):     # fragments: decoders only (CLLI)
        for c in places.token_candidates(conn, tok, use_gazetteer=False,
                                         whole_label=False):
            add(c)
    for c in rules.apply(conn, hostname):  # learned operator rule, high weight
        add(c)
    return list(best.values())


def from_disk(conn, ip) -> list[Candidate]:
    """Phase R standalone locator: when the node's tightest sound probe
    disk is <= DISK_STANDALONE_KM, name the nearest known city inside it.
    Never certainty-eligible; granularity is metro at best."""
    row = conn.execute(
        "SELECT disk_radius_km, disk_lat, disk_lon, anycast_suspect "
        "FROM node WHERE ip=?", (ip,)).fetchone()
    if (not row or row["anycast_suspect"]
            or row["disk_radius_km"] is None
            or row["disk_radius_km"] > config.DISK_STANDALONE_KM):
        return []
    from .verdict import nearest_city
    hit = nearest_city(conn, row["disk_lat"], row["disk_lon"],
                       row["disk_radius_km"])
    if hit is None:
        return []
    city, cc, lat, lon, d = hit
    # token="physics": disk and neighbor are BOTH derived from the same
    # RTT measurements, so fusion v2 must treat them as one evidence unit
    # when they agree — stacking them as independent claimed 0.73 and
    # delivered 44.6% (measured on the first harness smoke run)
    return [Candidate(city, cc, lat, lon, "disk", config.PRIORS["disk"],
                      detail=f"probe disk r={row['disk_radius_km']:.0f} km, "
                             f"nearest city {d:.0f} km from center",
                      token="physics", granularity="metro")]


def neighbor_candidate(city: str, cc: str, lat, lon, delta_ms: float,
                       n_obs: int) -> Candidate:
    """The from_neighbor candidate at the measured operating point
    (PATH_STRUCTURE_FINDINGS: adjacent anchor, <=1 ms, single anchor city
    -> 60.4% within 40 km). The CALLER enforces the gates — single distinct
    anchor city, delta budget, edge-distribution medians — this only shapes
    the evidence."""
    return Candidate(city, cc, lat, lon, "neighbor",
                     config.PRIORS["neighbor"],
                     detail=f"adjacent anchor Δ{delta_ms:.2f} ms × {n_obs}",
                     token="physics", granularity="metro")
