"""Read the place reference tables in data/reference/.

The tables are derived from published sources by place_tables_build.py,
which also writes MANIFEST.json with each source's URL and checksum:

    countries.csv     ISO 3166-1 codes, names, coordinates  (GeoNames)
    subdivisions.csv  ISO 3166-2 codes with coordinates      (UN/LOCODE + GeoNames)
    metro_codes.csv   IATA city codes with travel page rank  (OpenTravelData)
    clli_cities.csv   CLLI city elements (hand-collected; no open source exists)
"""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

from .. import settings

TABLES = settings.REFERENCE_TABLES
RAW = settings.REFERENCE_RAW
COUNTRIES_CSV = TABLES / "countries.csv"
SUBDIVISIONS_CSV = TABLES / "subdivisions.csv"
METRO_CSV = TABLES / "metro_codes.csv"
CLLI_CSV = TABLES / "clli_cities.csv"
MANIFEST = TABLES / "MANIFEST.json"

_loaded: dict = {}


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def missing() -> list[str]:
    """Names of the reference tables that are not on disk."""
    return [p.name for p in (COUNTRIES_CSV, SUBDIVISIONS_CSV, METRO_CSV,
                             CLLI_CSV) if not p.exists()]


def manifest() -> dict:
    if not MANIFEST.exists():
        return {}
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def countries() -> dict:
    """alpha-2 (lower) -> {iso2, iso3, name, capital, continent, lat, lon}."""
    if "countries" not in _loaded:
        _loaded["countries"] = {
            r["iso2"].lower(): {
                "iso2": r["iso2"], "iso3": r["iso3"], "name": r["name"],
                "capital": r["capital"], "continent": r["continent"],
                "lat": _float(r["lat"]), "lon": _float(r["lon"])}
            for r in _rows(COUNTRIES_CSV)}
    return _loaded["countries"]


def country_codes() -> frozenset:
    """Every ISO 3166-1 alpha-2 code, lower-case."""
    if "country_codes" not in _loaded:
        _loaded["country_codes"] = frozenset(countries())
    return _loaded["country_codes"]


def country_codes_alpha3() -> dict:
    """alpha-3 (lower) -> alpha-2 (upper)."""
    if "alpha3" not in _loaded:
        _loaded["alpha3"] = {c["iso3"].lower(): c["iso2"]
                             for c in countries().values() if c["iso3"]}
    return _loaded["alpha3"]


def subdivisions() -> dict:
    """(country, code), both upper-case -> {name, type, lat, lon, population}."""
    if "subdivisions" not in _loaded:
        _loaded["subdivisions"] = {
            (r["cc"].upper(), r["code"].upper()): {
                "name": r["name"], "type": r["type"], "lat": _float(r["lat"]),
                "lon": _float(r["lon"]), "population": _int(r["population"])}
            for r in _rows(SUBDIVISIONS_CSV)}
    return _loaded["subdivisions"]


def subdivisions_by_code() -> dict:
    """code (lower) -> subdivisions using that code, most populous first.

    Only alphabetic codes of at least REGION_MIN_LEN letters that have
    coordinates are readable from a hostname.
    """
    if "subdivisions_by_code" not in _loaded:
        by_code: dict = defaultdict(list)
        for (cc, code), row in subdivisions().items():
            if len(code) < settings.REGION_MIN_LEN or not code.isalpha():
                continue
            if row["lat"] is None:
                continue
            by_code[code.lower()].append({"cc": cc, "code": code, **row})
        for rows in by_code.values():
            rows.sort(key=lambda r: (-r["population"], r["cc"]))
        _loaded["subdivisions_by_code"] = dict(by_code)
    return _loaded["subdivisions_by_code"]


def metro_codes() -> dict:
    """IATA city code (lower) -> {name, cc, lat, lon, page_rank}, limited to
    codes whose travel page rank reaches METRO_MIN_RANK."""
    if "metro" not in _loaded:
        out = {}
        for r in _rows(METRO_CSV):
            rank = _float(r["page_rank"]) or 0.0
            if rank < settings.METRO_MIN_RANK:
                continue
            out[r["iata"].lower()] = {
                "name": r["name"], "cc": r["cc"], "lat": _float(r["lat"]),
                "lon": _float(r["lon"]), "page_rank": rank}
        _loaded["metro"] = out
    return _loaded["metro"]


def clli_cities() -> dict:
    """4-letter CLLI city element (lower) -> {city, cc, lat, lon, verified}."""
    if "clli" not in _loaded:
        _loaded["clli"] = {
            r["code"].lower(): {
                "city": r["city"], "cc": r["cc"],
                "lat": _float(r.get("lat")), "lon": _float(r.get("lon")),
                "verified": r.get("verified") == "1"}
            for r in _rows(CLLI_CSV)}
    return _loaded["clli"]


def forget_loaded_tables() -> None:
    """Drop the in-memory copies, e.g. after a rebuild."""
    _loaded.clear()
