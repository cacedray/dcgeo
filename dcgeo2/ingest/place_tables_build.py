"""Build the place reference tables from published sources
(`python -m dcgeo2 reference --refresh`).

Downloads into dcgeo2/input/reference_raw/ (gitignored):

    GeoNames countryInfo.txt     ISO 3166-1 codes, names, continents   CC BY 4.0
    GeoNames allCountries.zip    ADM1 and country coordinates          CC BY 4.0
    UN/LOCODE subdivisions       the ISO 3166-2 codes themselves       ODC-PDDL
    OpenTravelData optd_por      IATA codes with location type, so
                                 city codes can be told from airports  CC BY-SA 3.0

and writes countries.csv, subdivisions.csv, metro_codes.csv,
clli_cities.csv and MANIFEST.json (URL, licence, size, sha256, date per
source) into data/reference/.

CLLI city codes have no open source (the dictionary belongs to iconectiv),
so CLLI_CITIES is hand-collected from carrier hostnames; each row is
checked against GeoNames and marked verified or not.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import time
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import Path

from .. import __version__, settings
from ..hostname.gazetteer import normalize_name
from ..text import log
from . import place_tables

HEADERS = {"User-Agent": "dcgeo2 (research)"}

SOURCES = {
    "geonames_countryinfo": {
        "url": "https://download.geonames.org/export/dump/countryInfo.txt",
        "file": "countryInfo.txt",
        "license": "CC BY 4.0 (geonames.org)",
        "gives": "ISO 3166-1 alpha-2/alpha-3, country name, capital, continent",
    },
    "geonames_all": {
        "url": "https://download.geonames.org/export/dump/allCountries.zip",
        "file": "allCountries.zip",
        "license": "CC BY 4.0 (geonames.org)",
        "gives": "ADM1 + PCLI feature rows: subdivision/country coordinates "
                 "and population",
    },
    "unlocode_subdivisions": {
        "url": "https://raw.githubusercontent.com/datasets/un-locode/main/"
               "data/subdivision-codes.csv",
        "file": "subdivision-codes.csv",
        "license": "ODC-PDDL (UNECE UN/LOCODE)",
        "gives": "ISO 3166-2 subdivision codes and names",
    },
    "opentraveldata_por": {
        "url": "https://raw.githubusercontent.com/opentraveldata/"
               "opentraveldata/master/opentraveldata/optd_por_public.csv",
        "file": "optd_por_public.csv",
        "license": "CC BY-SA 3.0 (opentraveldata)",
        "gives": "IATA codes with location type — city codes vs airport codes",
    },
}

# CLLI city elements seen in carrier hostnames: (code, city, country).
# Only 4-letter codes can match ("tor" is kept as collected but never matches).
CLLI_CITIES = [
    ("bstn", "Boston", "US"), ("nwrk", "Newark", "US"),
    ("nycm", "New York", "US"), ("phla", "Philadelphia", "US"),
    ("wash", "Washington", "US"), ("bltm", "Baltimore", "US"),
    ("pitb", "Pittsburgh", "US"), ("syrc", "Syracuse", "US"),
    ("albq", "Albuquerque", "US"), ("chcg", "Chicago", "US"),
    ("dlls", "Dallas", "US"), ("hstn", "Houston", "US"),
    ("atln", "Atlanta", "US"), ("miam", "Miami", "US"),
    ("denv", "Denver", "US"), ("sntc", "Santa Clara", "US"),
    ("snjs", "San Jose", "US"), ("sfca", "San Francisco", "US"),
    ("lsan", "Los Angeles", "US"), ("sttl", "Seattle", "US"),
    ("rcmd", "Richmond", "US"), ("asbn", "Ashburn", "US"),
    ("stls", "St Louis", "US"), ("cmbr", "Cambridge", "US"),
    ("mnht", "Manhattan", "US"), ("tcrl", "Tukwila", "US"),
    ("tor", "Toronto", "CA"), ("mtrl", "Montreal", "CA"),
    ("vanc", "Vancouver", "CA"),
]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_sources(dry: bool = False, force: bool = False) -> dict:
    """Fetch every source into reference_raw/; existing files are kept
    unless `force`."""
    place_tables.RAW.mkdir(parents=True, exist_ok=True)
    got = {}
    for name, source in SOURCES.items():
        target = place_tables.RAW / source["file"]
        if target.exists() and not force:
            log(f"[{name}] already local: {target.name} "
                f"({target.stat().st_size >> 20} MB)")
            got[name] = target
            continue
        if dry:
            log(f"[{name}] WOULD download {source['url']} -> {target}")
            continue
        log(f"[{name}] {source['url']}")
        tmp = target.with_suffix(target.suffix + ".part")
        with urllib.request.urlopen(urllib.request.Request(source["url"], headers=HEADERS),
                                    timeout=120) as r, open(tmp, "wb") as out:
            while chunk := r.read(1 << 20):
                out.write(chunk)
        tmp.replace(target)
        log(f"    -> {target} ({target.stat().st_size >> 20} MB)")
        got[name] = target
    return got


def _geonames_features() -> tuple[dict, dict]:
    """ADM1 rows {cc: [(normalized name, lat, lon, population)]} and
    country points {cc: (lat, lon)} from allCountries.zip (~90 s)."""
    source = place_tables.RAW / SOURCES["geonames_all"]["file"]
    if not source.exists():
        raise SystemExit(f"missing {source} — run `python -m dcgeo2 reference --refresh`")
    adm1: dict = defaultdict(list)
    countries: dict = {}
    started = time.monotonic()
    with zipfile.ZipFile(source) as z, z.open("allCountries.txt") as fh:
        for raw in io.TextIOWrapper(fh, encoding="utf-8"):
            f = raw.rstrip("\n").split("\t")
            if len(f) < 15:
                continue
            feature, cc = f[7], f[8]
            if not cc:
                continue
            if feature == "ADM1":
                try:
                    lat, lon = float(f[4]), float(f[5])
                except ValueError:
                    continue
                population = int(f[14]) if f[14].isdigit() else 0
                adm1[cc].append((normalize_name(f[2] or f[1]), lat, lon, population))
            elif feature == "PCLI" and cc not in countries:
                try:
                    countries[cc] = (float(f[4]), float(f[5]))
                except ValueError:
                    pass
    log(f"    geonames features: {sum(len(v) for v in adm1.values()):,} ADM1 "
        f"· {len(countries):,} countries ({time.monotonic() - started:.0f}s)")
    return dict(adm1), countries


def _matching_adm1(name: str, rows: list) -> tuple | None:
    """The ADM1 row named `name` (exact, else word subset either way; the
    most populous wins)."""
    wanted = normalize_name(name)
    if not wanted:
        return None
    exact = [r for r in rows if r[0] == wanted]
    if exact:
        return max(exact, key=lambda r: r[3])
    words = set(wanted.split())
    subset = [r for r in rows if (s := set(r[0].split())) and (words <= s or s <= words)]
    if subset:
        return max(subset, key=lambda r: r[3])
    return None


def _known_cities() -> dict:
    """{cc: {normalized city: (lat, lon, population)}} from cities15000.txt."""
    out: dict = defaultdict(dict)
    if not settings.GEONAMES.exists():
        return out
    with open(settings.GEONAMES, encoding="utf-8") as fh:
        for line in fh:
            f = line.split("\t")
            if len(f) < 15:
                continue
            try:
                lat, lon, population = float(f[4]), float(f[5]), int(f[14])
            except ValueError:
                continue
            key = normalize_name(f[2] or f[1])
            current = out[f[8]].get(key)
            if current is None or population > current[2]:
                out[f[8]][key] = (lat, lon, population)
    return out


def _city_point(city: str, cc: str, known: dict):
    """(lat, lon) of a city in a country: exact name, else word subset."""
    cities = known.get(cc) or {}
    name = normalize_name(city)
    hit = cities.get(name)
    if hit:
        return hit[0], hit[1]
    words = set(name.split())
    best = None
    for other, value in cities.items():
        other_words = set(other.split())
        if words <= other_words or other_words <= words:
            if best is None or value[2] > best[2]:
                best = value
    return (best[0], best[1]) if best else None


def _write_csv(path: Path, header: list[str], rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)


def build_tables() -> dict:
    """Derive the four tables and MANIFEST.json from the raw sources."""
    place_tables.TABLES.mkdir(parents=True, exist_ok=True)
    stats: dict = {}
    adm1, country_points = _geonames_features()

    countries = []
    with open(place_tables.RAW / SOURCES["geonames_countryinfo"]["file"],
              encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("#") or not line.strip():
                continue
            f = line.rstrip("\n").split("\t")
            if len(f) < 9 or len(f[0]) != 2:
                continue
            lat, lon = country_points.get(f[0], (None, None))
            countries.append({"iso2": f[0], "iso3": f[1], "name": f[4],
                              "capital": f[5], "continent": f[8],
                              "lat": f"{lat:.5f}" if lat is not None else "",
                              "lon": f"{lon:.5f}" if lon is not None else ""})
    countries.sort(key=lambda r: r["iso2"])
    _write_csv(place_tables.COUNTRIES_CSV,
               ["iso2", "iso3", "name", "capital", "continent", "lat", "lon"],
               countries)
    stats["countries"] = {"rows": len(countries),
                          "with_coords": sum(1 for r in countries if r["lat"])}

    subdivisions = []
    matched = 0
    with open(place_tables.RAW / SOURCES["unlocode_subdivisions"]["file"],
              newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            cc = (r["SUCountry"] or "").strip().upper()
            code = (r["SUCode"] or "").strip().upper()
            name = (r["SUName"] or "").strip()
            if len(cc) != 2 or not code or not name:
                continue
            hit = _matching_adm1(name, adm1.get(cc, []))
            if hit:
                matched += 1
            subdivisions.append({"cc": cc, "code": code, "name": name,
                                 "type": (r.get("SUType") or "").strip(),
                                 "lat": f"{hit[1]:.5f}" if hit else "",
                                 "lon": f"{hit[2]:.5f}" if hit else "",
                                 "population": hit[3] if hit else 0})
    subdivisions.sort(key=lambda r: (r["cc"], r["code"]))
    _write_csv(place_tables.SUBDIVISIONS_CSV,
               ["cc", "code", "name", "type", "lat", "lon", "population"],
               subdivisions)
    readable = sum(1 for r in subdivisions
                   if len(r["code"]) >= settings.REGION_MIN_LEN
                   and r["code"].isalpha() and r["lat"])
    stats["subdivisions"] = {"rows": len(subdivisions), "with_coords": matched,
                             "usable_as_token": readable}

    best: dict = {}
    with open(place_tables.RAW / SOURCES["opentraveldata_por"]["file"],
              newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh, delimiter="^"):
            if r.get("location_type") not in ("C", "CA"):
                continue
            code = (r.get("iata_code") or "").strip().upper()
            if len(code) != 3 or not code.isalpha():
                continue
            try:
                lat, lon = float(r["latitude"]), float(r["longitude"])
            except (TypeError, ValueError):
                continue
            try:
                rank = float(r.get("page_rank") or 0)
            except ValueError:
                rank = 0.0
            row = {"iata": code, "name": r.get("asciiname") or r.get("name"),
                   "cc": (r.get("country_code") or "").upper(),
                   "lat": f"{lat:.5f}", "lon": f"{lon:.5f}",
                   "page_rank": f"{rank:.6f}"}
            if code not in best or rank > float(best[code]["page_rank"]):
                best[code] = row
    metro = [best[k] for k in sorted(best)]
    _write_csv(place_tables.METRO_CSV,
               ["iata", "name", "cc", "lat", "lon", "page_rank"], metro)
    stats["metro_codes"] = {"rows": len(metro)}

    known = _known_cities()
    clli = []
    for code, city, cc in sorted(CLLI_CITIES):
        point = _city_point(city, cc, known)
        clli.append({"code": code, "city": city, "cc": cc,
                     "lat": f"{point[0]:.5f}" if point else "",
                     "lon": f"{point[1]:.5f}" if point else "",
                     "verified": "1" if point else "0",
                     "source": "curated:observed-carrier-hostnames"})
    _write_csv(place_tables.CLLI_CSV,
               ["code", "city", "cc", "lat", "lon", "verified", "source"], clli)
    stats["clli_cities"] = {"rows": len(clli),
                            "verified": sum(1 for r in clli if r["verified"] == "1")}

    manifest = {
        "built": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "dcgeo": __version__,
        "note": "Derived by dcgeo2/ingest/place_tables_build.py from the "
                "sources below. Do not edit the CSVs by hand; change the "
                "builder and run `python -m dcgeo2 reference --refresh`.",
        "sources": {},
        "tables": stats,
        "policy": {
            "region_min_len": settings.REGION_MIN_LEN,
            "metro_min_page_rank": settings.METRO_MIN_RANK,
            "clli": "curated — no open source (iconectiv proprietary); "
                    "verified against GeoNames, superseded by mined dialects",
        },
    }
    for name, source in SOURCES.items():
        path = place_tables.RAW / source["file"]
        manifest["sources"][name] = {
            "url": source["url"], "license": source["license"],
            "gives": source["gives"], "file": source["file"],
            "bytes": path.stat().st_size if path.exists() else None,
            "sha256": _sha256(path) if path.exists() else None,
            "downloaded": (time.strftime("%Y-%m-%dT%H:%M:%S",
                                         time.localtime(path.stat().st_mtime))
                           if path.exists() else None),
        }
    place_tables.forget_loaded_tables()
    manifest["policy"]["metro_readable"] = len(place_tables.metro_codes())
    manifest["policy"]["region_readable"] = len(place_tables.subdivisions_by_code())
    place_tables.MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n",
                                     encoding="utf-8")
    place_tables.forget_loaded_tables()
    for key, value in stats.items():
        log(f"    {key}: {value}")
    log(f"    manifest -> {place_tables.MANIFEST}")
    return manifest


def refresh(dry: bool = False, force: bool = False) -> dict:
    log("=== reference sources ===")
    download_sources(dry=dry, force=force)
    if dry:
        return {}
    log("=== deriving the reference tables ===")
    return build_tables()
