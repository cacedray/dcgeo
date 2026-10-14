"""Build the reference tables from published sources (`dcgeo reference`).

This is the ONLY place place-data enters the system. It downloads the
sources below into `dcgeo/input/reference_raw/` (gitignored), derives the
four small tables `prerun/read_place_tables.py` reads, and writes MANIFEST.json
recording each source's URL, sha256, size and download date next to them.

    GeoNames countryInfo.txt      ISO 3166-1 alpha-2/alpha-3, name,
                                  capital, continent            CC BY 4.0
    GeoNames allCountries.zip     the ADM1 (subdivision) and PCLI (country)
                                  feature rows, for coordinates and
                                  population                    CC BY 4.0
    UN/LOCODE subdivision codes   the ISO 3166-2 codes themselves. GeoNames'
                                  own admin1 codes are FIPS-style numbers
                                  for most countries (AU.02, not AU.NSW),
                                  so the codes come from here and only the
                                  coordinates from GeoNames.    ODC-PDDL
    OpenTravelData optd_por       every IATA code with its location type,
                                  so CITY codes (LON, NYC, PAR) can be told
                                  apart from airport codes.     CC BY-SA 3.0

CLLI is the exception and stays curated: the city dictionary is
proprietary to iconectiv, the FCC list is switch codes, and no open
equivalent exists. `_CLLI_SEED` below is hand-collected from observed
carrier hostnames; the build VERIFIES each row against GeoNames (does this
city exist in that country?) and records the result in the table. The
per-operator dialect miner is what supersedes it as the engine runs.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

from ..core import config
from . import read_place_tables
from ..hostname.gazetteer import norm

UA = {"User-Agent": "dcgeo/2.0 (research; +https://github.com/)"}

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
        "big": True,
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

# The 4-character CLLI city element. NO OPEN SOURCE EXISTS (iconectiv holds
# the dictionary; the FCC publishes switch codes, not city codes), so this
# list is hand-collected from carrier hostnames observed in the Atlas
# corpus. It is the one curated table in the system and is marked as such
# in every row it produces. Superseded per operator by mined dialects.
_CLLI_SEED = [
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


def _log(msg):
    print(msg, file=sys.stderr, flush=True)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# download
# ---------------------------------------------------------------------------
def download(dry: bool = False, force: bool = False) -> dict:
    """Fetch every source into RAW. Existing files are kept unless force."""
    read_place_tables.RAW.mkdir(parents=True, exist_ok=True)
    got = {}
    for name, s in SOURCES.items():
        dest = read_place_tables.RAW / s["file"]
        if dest.exists() and not force:
            _log(f"[{name}] already local: {dest.name} "
                 f"({dest.stat().st_size >> 20} MB)")
            got[name] = dest
            continue
        if dry:
            _log(f"[{name}] WOULD download {s['url']} -> {dest}")
            continue
        _log(f"[{name}] {s['url']}")
        tmp = dest.with_suffix(dest.suffix + ".part")
        with urllib.request.urlopen(
                urllib.request.Request(s["url"], headers=UA),
                timeout=120) as r, open(tmp, "wb") as out:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
        tmp.replace(dest)
        _log(f"    -> {dest} ({dest.stat().st_size >> 20} MB)")
        got[name] = dest
    return got


# ---------------------------------------------------------------------------
# derive
# ---------------------------------------------------------------------------
def _geonames_features() -> tuple[dict, dict]:
    """One pass over allCountries.zip -> the ADM1 and PCLI feature rows.

    Returns ({cc: [(norm_name, lat, lon, pop)]} for subdivisions,
             {cc: (lat, lon)} for countries). 1.7 GB of text, ~90 s.
    """
    src = read_place_tables.RAW / SOURCES["geonames_all"]["file"]
    if not src.exists():
        raise SystemExit(f"missing {src} — run `dcgeo reference --refresh`")
    from collections import defaultdict
    adm1: dict = defaultdict(list)
    pcli: dict = {}
    t0 = time.monotonic()
    with zipfile.ZipFile(src) as z, z.open("allCountries.txt") as fh:
        for raw in io.TextIOWrapper(fh, encoding="utf-8"):
            f = raw.rstrip("\n").split("\t")
            if len(f) < 15:
                continue
            fcode, cc = f[7], f[8]
            if not cc:
                continue
            if fcode == "ADM1":
                try:
                    lat, lon = float(f[4]), float(f[5])
                except ValueError:
                    continue
                pop = int(f[14]) if f[14].isdigit() else 0
                adm1[cc].append((norm(f[2] or f[1]), lat, lon, pop))
            elif fcode == "PCLI" and cc not in pcli:
                try:
                    pcli[cc] = (float(f[4]), float(f[5]))
                except ValueError:
                    pass
    _log(f"    geonames features: {sum(len(v) for v in adm1.values()):,} ADM1 "
         f"· {len(pcli):,} countries ({time.monotonic() - t0:.0f}s)")
    return dict(adm1), pcli


def _name_hit(want: str, rows: list) -> tuple | None:
    """The ADM1 row whose name matches `want` (exact normalized, else a
    word-subset either way — GeoNames writes "State of Western Australia"
    where UN/LOCODE writes "Western Australia"). Most populous wins ties."""
    nw = norm(want)
    if not nw:
        return None
    exact = [r for r in rows if r[0] == nw]
    if exact:
        return max(exact, key=lambda r: r[3])
    tw = set(nw.split())
    subset = [r for r in rows
              if (s := set(r[0].split())) and (tw <= s or s <= tw)]
    if subset:
        return max(subset, key=lambda r: r[3])
    return None


def build() -> dict:
    """Derive the four tables + MANIFEST.json from the raw sources."""
    read_place_tables.REFERENCE.mkdir(parents=True, exist_ok=True)
    stats: dict = {}
    adm1, pcli = _geonames_features()

    # ---- countries ----------------------------------------------------
    src = read_place_tables.RAW / SOURCES["geonames_countryinfo"]["file"]
    countries = []
    with open(src, encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("#") or not line.strip():
                continue
            f = line.rstrip("\n").split("\t")
            if len(f) < 9 or len(f[0]) != 2:
                continue
            lat, lon = pcli.get(f[0], (None, None))
            countries.append({
                "iso2": f[0], "iso3": f[1], "name": f[4], "capital": f[5],
                "continent": f[8],
                "lat": f"{lat:.5f}" if lat is not None else "",
                "lon": f"{lon:.5f}" if lon is not None else ""})
    countries.sort(key=lambda r: r["iso2"])
    _write(read_place_tables.COUNTRIES_CSV,
           ["iso2", "iso3", "name", "capital", "continent", "lat", "lon"],
           countries)
    stats["countries"] = {"rows": len(countries),
                          "with_coords": sum(1 for r in countries if r["lat"])}

    # ---- subdivisions (ISO 3166-2 codes + GeoNames coordinates) --------
    src = read_place_tables.RAW / SOURCES["unlocode_subdivisions"]["file"]
    subs = []
    matched = 0
    with open(src, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            cc = (r["SUCountry"] or "").strip().upper()
            code = (r["SUCode"] or "").strip().upper()
            name = (r["SUName"] or "").strip()
            if len(cc) != 2 or not code or not name:
                continue
            hit = _name_hit(name, adm1.get(cc, []))
            if hit:
                matched += 1
            subs.append({
                "cc": cc, "code": code, "name": name,
                "type": (r.get("SUType") or "").strip(),
                "lat": f"{hit[1]:.5f}" if hit else "",
                "lon": f"{hit[2]:.5f}" if hit else "",
                "population": hit[3] if hit else 0})
    subs.sort(key=lambda r: (r["cc"], r["code"]))
    _write(read_place_tables.SUBDIVISIONS_CSV,
           ["cc", "code", "name", "type", "lat", "lon", "population"], subs)
    usable = sum(1 for r in subs
                 if len(r["code"]) >= config.REGION_MIN_LEN
                 and r["code"].isalpha() and r["lat"])
    stats["subdivisions"] = {"rows": len(subs), "with_coords": matched,
                             "usable_as_token": usable}

    # ---- IATA city (metro) codes --------------------------------------
    src = read_place_tables.RAW / SOURCES["opentraveldata_por"]["file"]
    best: dict = {}
    with open(src, newline="", encoding="utf-8") as fh:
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
    _write(read_place_tables.METRO_CSV,
           ["iata", "name", "cc", "lat", "lon", "page_rank"], metro)
    stats["metro_codes"] = {"rows": len(metro)}

    # ---- CLLI city elements (curated, resolved + verified) -------------
    # The city's OWN coordinates come from GeoNames. The old table carried
    # none and the decoder substituted the STATE centroid, which placed
    # "Boston" in the middle of Massachusetts — a proxy the probe disk then
    # had to check. A row GeoNames cannot resolve is kept but flagged
    # unverified and contributes no coordinates.
    known = _known_cities()
    clli = []
    for code, city, cc in sorted(_CLLI_SEED):
        hit = _city_hit(city, cc, known)
        clli.append({"code": code, "city": city, "cc": cc,
                     "lat": f"{hit[0]:.5f}" if hit else "",
                     "lon": f"{hit[1]:.5f}" if hit else "",
                     "verified": "1" if hit else "0",
                     "source": "curated:observed-carrier-hostnames"})
    _write(read_place_tables.CLLI_CSV,
           ["code", "city", "cc", "lat", "lon", "verified", "source"], clli)
    stats["clli_cities"] = {"rows": len(clli),
                            "verified": sum(1 for r in clli
                                            if r["verified"] == "1")}

    # ---- manifest ------------------------------------------------------
    man = {
        "built": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "dcgeo": __import__("dcgeo").__version__,
        "note": "Derived by dcgeo/prerun/build_place_tables.py from the "
                "sources below. Do not hand-edit the CSVs; edit the "
                "builder and re-run `python -m dcgeo reference --refresh`.",
        "sources": {},
        "tables": stats,
        "policy": {
            "region_min_len": config.REGION_MIN_LEN,
            "metro_min_page_rank": config.METRO_MIN_RANK,
            "clli": "curated — no open source (iconectiv proprietary); "
                    "verified against GeoNames, superseded by mined dialects",
        },
    }
    for name, s in SOURCES.items():
        p = read_place_tables.RAW / s["file"]
        man["sources"][name] = {
            "url": s["url"], "license": s["license"], "gives": s["gives"],
            "file": s["file"],
            "bytes": p.stat().st_size if p.exists() else None,
            "sha256": _sha256(p) if p.exists() else None,
            "downloaded": (time.strftime("%Y-%m-%dT%H:%M:%S",
                                         time.localtime(p.stat().st_mtime))
                           if p.exists() else None),
        }
    read_place_tables.clear_cache()
    man["policy"]["metro_readable"] = len(read_place_tables.metro_codes())
    man["policy"]["region_readable"] = len(
        read_place_tables.subdivisions_by_code())
    read_place_tables.MANIFEST.write_text(json.dumps(man, indent=2) + "\n",
                                          encoding="utf-8")
    read_place_tables.clear_cache()
    for k, v in stats.items():
        _log(f"    {k}: {v}")
    _log(f"    manifest -> {read_place_tables.MANIFEST}")
    return man


def _known_cities() -> dict:
    """{cc: {normalized city: (lat, lon, population)}} from the GeoNames
    cities file we already ship — resolves and verifies the CLLI rows."""
    from collections import defaultdict
    out: dict = defaultdict(dict)
    if not config.GEONAMES.exists():
        return out
    with open(config.GEONAMES, encoding="utf-8") as fh:
        for line in fh:
            f = line.split("\t")
            if len(f) < 15:
                continue
            try:
                lat, lon, pop = float(f[4]), float(f[5]), int(f[14])
            except ValueError:
                continue
            key = norm(f[2] or f[1])
            cur = out[f[8]].get(key)
            if cur is None or pop > cur[2]:
                out[f[8]][key] = (lat, lon, pop)
    return out


def _city_hit(city: str, cc: str, known: dict):
    """(lat, lon) of `city` in `cc`, matching names the way the whole
    project compares them: exact, else one name's words a subset of the
    other's ("New York" resolves to GeoNames' "New York City")."""
    cities = known.get(cc) or {}
    n = norm(city)
    hit = cities.get(n)
    if hit:
        return hit[0], hit[1]
    words = set(n.split())
    best = None
    for name, v in cities.items():
        w = set(name.split())
        if words <= w or w <= words:
            if best is None or v[2] > best[2]:
                best = v
    return (best[0], best[1]) if best else None


def _write(path: Path, header: list[str], rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=header)
        w.writeheader()
        w.writerows(rows)


def refresh(dry: bool = False, force: bool = False) -> dict:
    _log("=== reference sources ===")
    download(dry=dry, force=force)
    if dry:
        return {}
    _log("=== deriving the reference tables ===")
    return build()
