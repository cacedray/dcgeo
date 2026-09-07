"""The reference tables: authoritative place data, read from files.

Nothing in this module invents a place. Every row of every table below was
derived from a published source by `ingest/reference.py build`, which also
writes `MANIFEST.json` next to the tables recording each source's URL,
sha256, byte size and download date. This module only READS them.

    countries.csv     ISO 3166-1 alpha-2 + alpha-3, name, capital,
                      continent, coordinates   <- GeoNames countryInfo.txt
    subdivisions.csv  ISO 3166-2 subdivision codes with names, type,
                      coordinates and population  <- UN/LOCODE subdivision
                      code list (the codes) joined to GeoNames ADM1 (the
                      coordinates)
    metro_codes.csv   IATA CITY codes (LON, NYC, PAR — the codes that name
                      a whole city area, not one airport), with the city's
                      coordinates and OpenTravelData's travel page rank
                      <- OpenTravelData optd_por_public.csv
    clli_cities.csv   the 4-character city element of CLLI codes. THE ONE
                      CURATED TABLE: the CLLI dictionary is proprietary to
                      iconectiv and no open list exists (the FCC publishes
                      switch codes, not the city dictionary), so these rows
                      are hand-collected from observed carrier hostnames.
                      Every row carries a `verified` flag saying whether the
                      city resolves in GeoNames for that country, and the
                      per-operator dialect miner supersedes this table as
                      the engine learns.

The tables are small (a few hundred KB), tracked in git under
`data/reference/`, and regenerated with:

    python -m dcgeo reference --refresh     # download + derive + manifest

The raw downloads (GeoNames allCountries.zip is 421 MB) land in
`dcgeo/data/reference_raw/` and are gitignored — only the derived tables
and the manifest are versioned.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from . import config

# ---------------------------------------------------------------------------
# where the derived tables live (tracked) and the raw downloads land (not)
# ---------------------------------------------------------------------------
REFERENCE = Path(__import__("os").environ.get(
    "DCGEO_REFERENCE", config.REFDATA / "reference"))
RAW = Path(__import__("os").environ.get(
    "DCGEO_REFERENCE_RAW", config.DATA / "reference_raw"))

COUNTRIES_CSV = REFERENCE / "countries.csv"
SUBDIVISIONS_CSV = REFERENCE / "subdivisions.csv"
METRO_CSV = REFERENCE / "metro_codes.csv"
CLLI_CSV = REFERENCE / "clli_cities.csv"
MANIFEST = REFERENCE / "MANIFEST.json"

_cache: dict = {}


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _f(v):
    """CSV cell -> float or None."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _i(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def missing() -> list[str]:
    """Which reference tables are absent (the `info` panel reports these;
    a run aborts rather than scoring with half a lexicon)."""
    return [p.name for p in (COUNTRIES_CSV, SUBDIVISIONS_CSV, METRO_CSV,
                             CLLI_CSV) if not p.exists()]


def manifest() -> dict:
    if not MANIFEST.exists():
        return {}
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# countries — ISO 3166-1
# ---------------------------------------------------------------------------
def countries() -> dict:
    """{alpha2 (lower): {"iso2","iso3","name","capital","continent",
    "lat","lon"}} — every ISO 3166-1 country GeoNames publishes."""
    if "countries" not in _cache:
        out = {}
        for r in _rows(COUNTRIES_CSV):
            out[r["iso2"].lower()] = {
                "iso2": r["iso2"], "iso3": r["iso3"], "name": r["name"],
                "capital": r["capital"], "continent": r["continent"],
                "lat": _f(r["lat"]), "lon": _f(r["lon"])}
        _cache["countries"] = out
    return _cache["countries"]


def country_codes() -> frozenset:
    """Every ISO 3166-1 alpha-2 code, lower-case — the set the 2-letter
    country hint validates against."""
    if "cc" not in _cache:
        _cache["cc"] = frozenset(countries())
    return _cache["cc"]


def country_codes_alpha3() -> dict:
    """{alpha3 (lower): alpha2 (upper)} — ISO 3166-1 three-letter codes."""
    if "cc3" not in _cache:
        _cache["cc3"] = {c["iso3"].lower(): c["iso2"]
                         for c in countries().values() if c["iso3"]}
    return _cache["cc3"]


# ---------------------------------------------------------------------------
# subdivisions — ISO 3166-2
# ---------------------------------------------------------------------------
def subdivisions() -> dict:
    """{(cc upper, code upper): {"name","type","lat","lon","population"}}
    for every ISO 3166-2 subdivision."""
    if "sub" not in _cache:
        out = {}
        for r in _rows(SUBDIVISIONS_CSV):
            out[(r["cc"].upper(), r["code"].upper())] = {
                "name": r["name"], "type": r["type"], "lat": _f(r["lat"]),
                "lon": _f(r["lon"]), "population": _i(r["population"])}
        _cache["sub"] = out
    return _cache["sub"]


def subdivisions_by_code() -> dict:
    """{code (lower): [rows]} for codes long enough to read out of a
    hostname (config.REGION_MIN_LEN, default 3 — two-letter subdivision
    codes like AU "sa"/"wa" collide with far too much to be usable).

    Several countries share a code ("BAL" is a province of Afghanistan and
    of Pakistan), so the value is a LIST, ordered by population: the
    decoder emits the top few and the probe disk decides which is possible.

    A subdivision reading is deliberately WEAK. 807 of the 876 three-letter
    ISO 3166-2 codes are also IATA codes (AF-FRA is Farah province, and
    "fra" in a router name is Frankfurt ~always), so these candidates ride
    at the corroboration-only dns_region prior, are collision-scaled by
    population rank, can never lock a hop on their own, and must sit inside
    the hop's probe disk like every other candidate. Rows without
    coordinates are dropped: a candidate physics cannot check is not one.
    """
    if "sub_by_code" not in _cache:
        from collections import defaultdict
        d: dict = defaultdict(list)
        for (cc, code), v in subdivisions().items():
            if len(code) < config.REGION_MIN_LEN or not code.isalpha():
                continue
            if v["lat"] is None:            # unverifiable by the disk
                continue
            d[code.lower()].append({"cc": cc, "code": code, **v})
        for rows in d.values():
            rows.sort(key=lambda r: (-r["population"], r["cc"]))
        _cache["sub_by_code"] = dict(d)
    return _cache["sub_by_code"]


# ---------------------------------------------------------------------------
# IATA city (metropolitan) codes
# ---------------------------------------------------------------------------
def metro_codes() -> dict:
    """{iata (lower): {"name","cc","lat","lon","page_rank"}} — IATA codes
    whose location type is a CITY, i.e. the code names a whole metro area
    (LON, NYC, PAR) rather than one airport.

    Filtered to codes whose OpenTravelData travel page rank clears
    config.METRO_MIN_RANK. IATA has given a city code to thousands of
    villages, and in ROUTER hostnames those three-letter strings are far
    more often network vocabulary than places: NTT, GTT, MSW, RCR and FAB
    are all real city codes and all score exactly 0.0. The full table is
    on disk; this is the readable subset."""
    if "metro" not in _cache:
        out = {}
        for r in _rows(METRO_CSV):
            rank = _f(r["page_rank"]) or 0.0
            if rank < config.METRO_MIN_RANK:
                continue
            out[r["iata"].lower()] = {
                "name": r["name"], "cc": r["cc"], "lat": _f(r["lat"]),
                "lon": _f(r["lon"]), "page_rank": rank}
        _cache["metro"] = out
    return _cache["metro"]


# ---------------------------------------------------------------------------
# CLLI city elements (curated — no open source exists)
# ---------------------------------------------------------------------------
def clli_cities() -> dict:
    """{code (lower, 4 chars): {"city","cc","verified"}}."""
    if "clli" not in _cache:
        out = {}
        for r in _rows(CLLI_CSV):
            out[r["code"].lower()] = {
                "city": r["city"], "cc": r["cc"],
                "lat": _f(r.get("lat")), "lon": _f(r.get("lon")),
                "verified": r.get("verified") == "1"}
        _cache["clli"] = out
    return _cache["clli"]


def clear_cache() -> None:
    """Drop the in-memory copies (used after a rebuild and by tests)."""
    _cache.clear()
