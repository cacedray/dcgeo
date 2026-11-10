"""Read place codes out of a single token.

Code systems handled here (the data comes from ingest/place_tables.py):

    IATA city code   "lon" -> London, "nyc" -> New York (whole metro areas)
    ISO 3166-2       "nsw" -> New South Wales
    CLLI             "bstnma" -> Boston (4-letter city + state/province)
    ISO 3166-1       "de" -> Germany (country only, never a city)
"""
from __future__ import annotations

from .. import settings
from ..ingest import place_tables
from ..pipeline.candidate import Candidate

# Two-letter codes that mean network gear far more often than a country:
# bb = backbone, gw = gateway, cr = core router.
NETWORK_WORDS = frozenset({"bb", "gw", "cr"})

# A subdivision code shared by several countries is read for the most
# populous few; every reading after the first is scaled down.
REGION_MAX_READINGS = 3
REGION_COLLISION_SCALE = 0.6


def code_readings(token: str, whole_label: bool = True) -> list[Candidate]:
    """Every coded place this token could stand for.

    `whole_label` says whether the token was a complete dot-label; only then
    is a two-letter token read as a country.
    """
    out: list[Candidate] = []
    t = token.lower()
    priors = settings.PRIORS

    metro = place_tables.metro_codes().get(t)
    if metro:
        out.append(Candidate(metro["name"], metro["cc"], metro["lat"],
                             metro["lon"], "dns_metro", priors["dns_metro"],
                             t, token=t, granularity="metro"))

    regions = place_tables.subdivisions_by_code().get(t, ())
    for rank, region in enumerate(regions[:REGION_MAX_READINGS]):
        weight = priors["dns_region"]
        if rank:
            weight = round(weight * REGION_COLLISION_SCALE ** rank, 3)
        detail = (f"{t} = {region['name']} "
                  f"({region['type'] or 'subdivision'}, {region['cc']})")
        out.append(Candidate(region["name"], region["cc"], region["lat"],
                             region["lon"], "dns_region", weight, detail,
                             token=t, granularity="region"))

    # CLLI: the 4-letter head must be a known city element and the 2-letter
    # tail a real subdivision of that city's country.
    if len(t) == 6 and t.isalpha():
        city = place_tables.clli_cities().get(t[:4])
        if city and place_tables.subdivisions().get((city["cc"], t[4:].upper())):
            out.append(Candidate(city["city"], city["cc"], city["lat"],
                                 city["lon"], "dns_clli", priors["dns_clli"],
                                 t, token=t))

    if whole_label and len(t) == 2 and t not in NETWORK_WORDS \
            and t in place_tables.country_codes():
        out.append(Candidate("", t.upper(), None, None, "dns_country",
                             priors["dns_country"], t, token=t,
                             granularity="country"))
    if settings.ALPHA3_COUNTRY and len(t) == 3:
        cc = place_tables.country_codes_alpha3().get(t)
        # a three-letter code that is also an IATA city code means the city
        if cc and t not in place_tables.metro_codes():
            out.append(Candidate("", cc, None, None, "dns_country",
                                 priors["dns_country"], t, token=t,
                                 granularity="country"))
    return out
