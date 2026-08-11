"""The one data shape every part of dcgeo speaks: a located Candidate.

A Candidate says: "this evidence suggests the IP/hostname is at THIS place,
and I trust that suggestion THIS much."

    city    the suggested city ("" if the evidence only knows a country)
    country ISO alpha-2 country code, upper-case ("" if unknown)
    lat/lon coordinates if the evidence has them (else None)
    source  which kind of evidence produced it, e.g. "ixp", "dns_airport",
            "dns_clli", "operator_rule", "neighbor" (see config.PRIORS)
    weight  how reliable this kind of evidence is on its own, 0..1
            (the prior from config.PRIORS, sometimes overridden per row)
    detail  human-readable note for the evidence trail, e.g. the matched
            token ("fra") or the IXP name ("DE-CIX Frankfurt")
    token   the HOSTNAME TOKEN this reading came from, "" when the evidence
            is not token-shaped (ixp, neighbor, disk). Fusion v2 collapses
            candidates sharing a token into ONE evidence unit — "fra" read
            as airport AND by a rule is one observation, not two
            independent ones (the measured triple-count, audit finding 9).

Every signal extractor (locate/signals.py) emits Candidates, the fusion scorer
(locate/scoring.py) merges them into one verdict, and the rule learner
(learn/rules.py) checks proposed rules by the Candidates they produce. Keeping
this one dataclass at the package root means none of those modules need to
import each other just to share the type.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Candidate:
    city: str
    country: str
    lat: float | None
    lon: float | None
    source: str
    weight: float
    detail: str = ""
    token: str = ""
    granularity: str = ""    # optional override of the per-source default
                             # (locate/scoring.GRANULARITY) — set by rule
                             # candidates whose hint type is metro/region
