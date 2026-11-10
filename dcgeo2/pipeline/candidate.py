"""Candidate: one piece of evidence pointing at one place."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Candidate:
    city: str              # "" when the evidence only knows a country
    country: str           # ISO alpha-2, upper-case, "" if unknown
    lat: float | None
    lon: float | None
    source: str            # kind of evidence: "ixp", "dns_airport", ... (settings.PRIORS)
    weight: float          # how far this evidence is trusted on its own, 0..1
    detail: str = ""       # human-readable note, e.g. the matched token
    token: str = ""        # hostname token it was read from ("" if none)
    granularity: str = ""  # overrides the source's default claim level
