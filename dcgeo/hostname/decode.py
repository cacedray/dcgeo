"""Pattern decoders: geo hints that follow a CODE SYSTEM instead of a name.

The gazetteer (gazetteer.py) answers "is this token a known place name or
airport code?" by table lookup. This module answers "does this token FOLLOW A
PATTERN that encodes a place?" — the code systems:

    CLLI-style codes   "bstnma" -> Boston + Massachusetts  (4-char city
                       abbreviation + 2-char US state / CA province; the
                       naming system US carriers like Verizon and AT&T use)
    subdivision codes  "nsw" -> New South Wales, "tas" -> Tasmania
                       (ISO 3166-2)
    IATA CITY codes    "lon" -> London, "nyc" -> New York. IATA gives a
                       whole metro area its own code, distinct from the
                       airport codes inside it, so these are invisible to
                       an airport table.
    country codes      "de" -> Germany (ISO 3166-1; used only to
                       corroborate, never to place a hop by itself)

THIS MODULE CONTAINS NO PLACE DATA. Every code, name and coordinate comes
from `prerun/read_place_tables.py`, which reads the tables
`prerun/build_place_tables.py` derives from GeoNames, UN/LOCODE and OpenTravelData with a MANIFEST
recording each source's URL, sha256 and download date. What lives here is
the READING POLICY — which shapes are decoded at all, and how the
ambiguous ones are held back:

  * a subdivision code must be >= config.REGION_MIN_LEN letters. 807 of
    the 876 three-letter ISO 3166-2 codes also exist as IATA codes
    (AF-FRA is Farah province, and "fra" in a hostname is Frankfurt
    ~always), so region readings ride at the corroboration-only
    dns_region weight, are ranked by subdivision population, and — like
    every other candidate — must survive the hop's probe disk.
  * a CLLI code is decoded only when its 4-char head is a KNOWN city
    element. Countless six-letter words end in "ma" or "ny" by chance.
  * a 2-letter country code is read only when it was an entire dot-label
    (interface fragments live inside hyphenated labels), and never for
    codes whose network meaning towers over the country one.
"""
from __future__ import annotations

from ..core import config
from ..prerun import read_place_tables
from ..core.candidate import Candidate

# 2-letter codes whose network meaning towers over the country reading in
# ROUTER names: bb = backbone (vs Barbados), gw = gateway (vs
# Guinea-Bissau), cr = core router (vs Costa Rica). Codes that double as
# common ccTLDs (br, pe, ar, mx) stay — the TLD label is a genuine hint.
NETWORK_WORDS = frozenset({"bb", "gw", "cr"})

# how far down the population ranking a shared subdivision code is read
# ("BAL" is a province of both Afghanistan and Pakistan)
REGION_MAX_READINGS = 3
# every reading after the most populous one is scaled by this, the same
# collision policy the gazetteer applies to name tokens
REGION_COLLISION_SCALE = 0.6


def country_codes() -> frozenset:
    """Every ISO 3166-1 alpha-2 code (lower-case). Re-exported here because
    the lock gates use it for the airport-code corroboration check."""
    return read_place_tables.country_codes()


# Backwards-compatible module attribute: `from ..hostname.decode import
# COUNTRY_CODES` still works, but it is now the reference table, not a
# literal. Resolved lazily so importing this module never touches disk.
def __getattr__(name):
    if name == "COUNTRY_CODES":
        return read_place_tables.country_codes()
    raise AttributeError(name)


def decode_token(token: str, whole_label: bool = True) -> list[Candidate]:
    """All the coded-place readings of one token (often empty, sometimes
    several — a token can be both a city code and a subdivision code; the
    fusion scorer and the probe disk sort out which reading wins).

    whole_label: whether the token was an entire dot-label of the hostname.
    The 2-letter COUNTRY reading is only allowed then: interface fragments
    ("be-2", "hu0-1") live inside hyphenated labels, while ccTLD-style
    country hints are their own label ("r1.be.example.net").
    """
    out: list[Candidate] = []
    t = token.lower()
    P = config.PRIORS

    # --- IATA CITY code ("lon", "nyc", "par") --------------------------
    m = read_place_tables.metro_codes().get(t)
    if m:
        out.append(Candidate(m["name"], m["cc"], m["lat"], m["lon"],
                             "dns_metro", P["dns_metro"], t, token=t,
                             granularity="metro"))

    # --- ISO 3166-2 subdivision code ("nsw", "tas") --------------------
    readings = read_place_tables.subdivisions_by_code().get(t, ())
    for rank, r in enumerate(readings[:REGION_MAX_READINGS]):
        w = P["dns_region"]
        if rank:
            w = round(w * REGION_COLLISION_SCALE ** rank, 3)
        detail = f"{t} = {r['name']} ({r['type'] or 'subdivision'}, {r['cc']})"
        out.append(Candidate(r["name"], r["cc"], r["lat"], r["lon"],
                             "dns_region", w, detail, token=t,
                             granularity="region"))

    # --- CLLI-style: 4-char KNOWN city element + 2-char state/province --
    # We refuse to decode an unknown head just because the tail looks like
    # a state: countless 6-letter words end in "ma" or "ny" by chance.
    if len(t) == 6 and t.isalpha():
        head, tail = t[:4], t[4:6]
        city = read_place_tables.clli_cities().get(head)
        # the tail must be a real subdivision of that city's country —
        # "bstnma" is Boston + Massachusetts, "bstnzz" is not a CLLI code.
        # The coordinates are the CITY's own (the old table had none and
        # substituted the state centroid, putting Boston in mid-state).
        if city and read_place_tables.subdivisions().get(
                (city["cc"], tail.upper())):
            out.append(Candidate(city["city"], city["cc"], city["lat"],
                                 city["lon"], "dns_clli", P["dns_clli"],
                                 t, token=t))

    # --- bare country code — corroboration only, no city ----------------
    if whole_label and len(t) == 2 and t not in NETWORK_WORDS \
            and t in read_place_tables.country_codes():
        out.append(Candidate("", t.upper(), None, None, "dns_country",
                             P["dns_country"], t, token=t,
                             granularity="country"))
    if config.ALPHA3_COUNTRY and len(t) == 3:
        cc = read_place_tables.country_codes_alpha3().get(t)
        # a code that is also an IATA city code means the city far more
        # often than the country ("fra" is Frankfurt, not France)
        if cc and t not in read_place_tables.metro_codes():
            out.append(Candidate("", cc, None, None, "dns_country",
                                 P["dns_country"], t, token=t,
                                 granularity="country"))
    return out
