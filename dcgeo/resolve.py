"""Shared token -> located-candidate resolution.

Factored out of signals.py so both the DNS signal and the per-operator rule
learner/applier can turn a single token into located candidates without an
import cycle.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import decode, gazetteer


@dataclass
class Candidate:
    city: str
    country: str
    lat: float | None
    lon: float | None
    source: str            # ixp / ipinfo / dns_city / dns_clli / operator_rule / ...
    weight: float
    detail: str = ""


def token_candidates(conn, tok: str, use_gazetteer: bool = True) -> list[Candidate]:
    """Located candidates a single token yields via the gazetteer + decoders."""
    out: list[Candidate] = []
    if use_gazetteer:
        for g in gazetteer.lookup(conn, tok):
            out.append(Candidate(g["city"] or "", (g["country"] or "").upper(),
                                 g["lat"], g["lon"], g["type"], g["weight"], tok))
    for c in decode.decode_token(tok):
        out.append(Candidate(c.city, c.country, c.lat, c.lon, c.source, c.weight,
                             c.detail))
    return out
