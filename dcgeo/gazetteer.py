"""The geolocation gazetteer: maps a hostname token to a located place.

Phase 1 builds it from PeeringDB facility cities (with the facilities' own
coordinates) plus the IATA codes of those cities (OpenFlights). The city<->city
join is accent/punctuation-normalized, which already fixes some of the silent
misses in the old exact-string join. Phase 2 adds GeoNames (population-ranked),
UN/LOCODE, CLLI and IATA *metro* codes -- each is just more rows in this table.
"""
from __future__ import annotations

import csv
import re
import unicodedata

from . import config

# Words inside city names with no geolocation power on their own.
GENERIC = {
    "city", "saint", "san", "santa", "los", "las", "new", "old", "north",
    "south", "east", "west", "fort", "port", "lake", "park", "valley", "beach",
    "village", "town", "heights", "grand", "great", "big", "de", "la", "le",
    "el", "du", "des", "upper", "lower", "central",
}


def norm(s: str) -> str:
    """Lowercase, strip accents/punctuation, collapse spaces (for name compare)."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s.lower()).split())


def _name_tokens(name: str):
    return [w for w in re.split(r"[^a-z0-9]+", name.lower())
            if w.isalpha() and len(w) > 1]


def build(conn) -> int:
    """(Re)build the gazetteer from facilities + airports (+ optional GeoNames /
    UN-LOCODE if their datasets are present). Returns total row count."""
    global _CACHE
    _CACHE = None                       # invalidate the in-memory cache
    conn.execute("DELETE FROM gazetteer")

    # one pass over airports.dat: city->coords, city->{iata}, and every airport row
    city_coord: dict[str, tuple[float, float]] = {}
    city_iata: dict[str, set[str]] = {}
    airports = []                       # (iata, city, lat, lon)
    if config.AIRPORTS.exists():
        with open(config.AIRPORTS, newline="", encoding="utf-8") as fh:
            for r in csv.reader(fh):
                if len(r) < 8:
                    continue
                ncity, iata = norm(r[2]), r[4]
                try:
                    lat, lon = float(r[6]), float(r[7])
                except ValueError:
                    continue
                city_coord.setdefault(ncity, (lat, lon))
                if len(iata) == 3 and iata.isalpha():
                    city_iata.setdefault(ncity, set()).add(iata.lower())
                    airports.append((iata.lower(), r[2], lat, lon))

    rows = []
    fac_airport_codes: set[str] = set()
    for f in conn.execute("SELECT city, country, lat, lon FROM facility"):
        city = (f["city"] or "").strip()
        if not city:
            continue
        ncity = norm(city)
        lat = f["lat"] if f["lat"] is not None else city_coord.get(ncity, (None, None))[0]
        lon = f["lon"] if f["lon"] is not None else city_coord.get(ncity, (None, None))[1]
        for tok in _name_tokens(city):
            if len(tok) >= 3 and tok not in GENERIC:
                rows.append((tok, "dns_city", city, f["country"], lat, lon, 0,
                             config.PRIORS["dns_city"]))
        for iata in city_iata.get(ncity, ()):       # facility-city airport (trusted)
            rows.append((iata, "dns_airport", city, f["country"], lat, lon, 0,
                         config.PRIORS["dns_airport"]))
            fac_airport_codes.add(iata)

    # every *other* airport, lower weight (broad recall; recovers e.g. DFW whose
    # OpenFlights city "Dallas-Fort Worth" never string-matched the facility city).
    # Off by default -- the 3-letter collisions cost more precision than they buy.
    if config.INCLUDE_ALL_AIRPORTS:
        for iata, city, lat, lon in airports:
            if iata not in fac_airport_codes:
                rows.append((iata, "dns_airport_other", city, "", lat, lon, 0,
                             config.PRIORS["dns_airport_other"]))

    rows += _load_geonames()
    rows += _load_locode()

    conn.executemany(
        "INSERT INTO gazetteer(token,type,city,country,lat,lon,population,weight) "
        "VALUES (?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    return len(rows)


def _load_geonames() -> list:
    """GeoNames cities (tab-separated dump). Weight scales with log population so
    'Paris, FR' outranks 'Paris, TX'. No-op if the dataset isn't present."""
    import math
    if not config.GEONAMES.exists():
        return []
    rows = []
    with open(config.GEONAMES, encoding="utf-8") as fh:
        for line in fh:
            f = line.split("\t")
            if len(f) < 15:
                continue
            try:
                lat, lon, pop = float(f[4]), float(f[5]), int(f[14])
            except ValueError:
                continue
            if pop < config.GEONAMES_MIN_POP:
                continue
            name, cc = f[1], f[8]
            w = min(0.60, 0.45 + 0.03 * math.log10(max(pop, 10)))
            for tok in _name_tokens(name):
                if len(tok) >= 3 and tok not in GENERIC:
                    rows.append((tok, "dns_city", name, cc, lat, lon, pop, w))
    return rows


def _load_locode() -> list:
    """UN/LOCODE (csv: country,location,name,...,coordinates). 5-char codes are
    long enough to be low-collision. No-op if the dataset isn't present."""
    if not config.LOCODE.exists():
        return []
    rows = []
    with open(config.LOCODE, encoding="utf-8", errors="replace") as fh:
        for r in csv.reader(fh):
            if len(r) < 5:
                continue
            cc, loc, name = (r[1] or "").strip().lower(), (r[2] or "").strip().lower(), r[3]
            if len(cc) == 2 and len(loc) == 3:
                rows.append((cc + loc, "dns_locode", name, cc.upper(),
                             None, None, 0, config.PRIORS["dns_locode"]))
    return rows


_CACHE: dict | None = None


def lookup(conn, token: str):
    """Token -> gazetteer rows. Cached in memory after first call (the table is
    small and read-hot in the eval/bench loops). `build()` invalidates it."""
    global _CACHE
    if _CACHE is None:
        from collections import defaultdict
        d: dict = defaultdict(list)
        for r in conn.execute("SELECT token,type,city,country,lat,lon,weight "
                              "FROM gazetteer"):
            d[r["token"]].append(dict(r))
        _CACHE = d
    return _CACHE.get(token, [])
