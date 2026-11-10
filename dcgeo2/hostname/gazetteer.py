"""The gazetteer: hostname token -> known place.

Built from the database's facility cities and their airport codes plus the
GeoNames and UN/LOCODE files in data/. When one token names several places
of the same kind, the most populous keeps its weight and the others are
scaled down, so they only win with extra evidence.

This module also holds the place-name comparison used everywhere:
normalize_name() and names_match().
"""
from __future__ import annotations

import csv
import math
import re
import unicodedata
from collections import defaultdict

from .. import settings
from ..storage.database import memo

# Words inside many city names that do not identify a place on their own.
GENERIC_WORDS = {
    "city", "saint", "san", "santa", "los", "las", "new", "old", "north",
    "south", "east", "west", "fort", "port", "lake", "park", "valley", "beach",
    "village", "town", "heights", "grand", "great", "big", "de", "la", "le",
    "el", "du", "des", "upper", "lower", "central",
}

COLLISION_SCALE = 0.6

LOCODE_COORDINATES = re.compile(r"^(\d{2})(\d{2})([NS])\s+(\d{3})(\d{2})([EW])$")


def normalize_name(name: str) -> str:
    """Lower-case, no accents, no punctuation: "São Paulo" -> "sao paulo"."""
    if not name:
        return ""
    name = unicodedata.normalize("NFKD", name)
    name = "".join(c for c in name if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", name.lower()).split())


def names_match(a: str, b: str) -> bool:
    """Same place, allowing for naming variants: equal after normalizing, or
    one name's words a subset of the other's ("frankfurt" and
    "frankfurt am main"). Empty never matches."""
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    words_a, words_b = set(na.split()), set(nb.split())
    return words_a <= words_b or words_b <= words_a


def name_tokens(name: str) -> list[str]:
    """Words of a place name worth indexing. Single-word names keep words of
    3+ letters, multi-word names only words of 4+ letters."""
    words = [w for w in re.split(r"[^a-z0-9]+", name.lower())
             if w.isalpha() and len(w) > 1]
    floor = 3 if len(words) == 1 else 4
    return [w for w in words if len(w) >= floor and w not in GENERIC_WORDS]


def build_gazetteer(conn) -> int:
    """Rebuild the gazetteer table. Returns the number of rows written."""
    memo(conn, "gazetteer").clear()
    conn.execute("DELETE FROM gazetteer")

    rows = _facility_city_rows(conn)
    rows += _geonames_rows()
    rows += _locode_rows()

    final_rows = _apply_collision_policy(rows)
    conn.executemany(
        "INSERT INTO gazetteer(token,type,city,country,lat,lon,population,"
        "weight) VALUES (?,?,?,?,?,?,?,?)", final_rows)
    conn.commit()
    return len(final_rows)


def _read_airports():
    """From airports.dat: city -> first coordinates, city -> IATA codes, and
    the list of all airports (iata, city, lat, lon)."""
    city_coords: dict[str, tuple[float, float]] = {}
    city_codes: dict[str, set[str]] = {}
    airports = []
    if not settings.AIRPORTS.exists():
        return city_coords, city_codes, airports
    with open(settings.AIRPORTS, newline="", encoding="utf-8") as fh:
        for r in csv.reader(fh):
            if len(r) < 8:
                continue
            city, iata = normalize_name(r[2]), r[4]
            try:
                lat, lon = float(r[6]), float(r[7])
            except ValueError:
                continue
            city_coords.setdefault(city, (lat, lon))
            if len(iata) == 3 and iata.isalpha():
                city_codes.setdefault(city, set()).add(iata.lower())
                airports.append((iata.lower(), r[2], lat, lon))
    return city_coords, city_codes, airports


def _facility_city_rows(conn) -> list:
    """Every word of every PeeringDB facility city, the joined form of
    multi-word names ("santaclara") and the city's airport codes. A city's
    "population" here is its number of facilities."""
    city_coords, city_codes, airports = _read_airports()
    facilities_per_city: dict[tuple, int] = {}
    for f in conn.execute("SELECT city, country FROM facility "
                          "WHERE city IS NOT NULL"):
        key = (normalize_name(f["city"]), (f["country"] or "").upper())
        facilities_per_city[key] = facilities_per_city.get(key, 0) + 1

    rows = []
    facility_airports: set[str] = set()
    seen = set()
    city_prior = settings.PRIORS["dns_city"]
    airport_prior = settings.PRIORS["dns_airport"]
    for f in conn.execute("SELECT city, country, lat, lon FROM facility"):
        city = (f["city"] or "").strip()
        if not city:
            continue
        ncity = normalize_name(city)
        key = (ncity, (f["country"] or "").upper())
        if key in seen:
            continue
        seen.add(key)
        population = facilities_per_city.get(key, 1)
        fallback = city_coords.get(ncity, (None, None))
        lat = f["lat"] if f["lat"] is not None else fallback[0]
        lon = f["lon"] if f["lon"] is not None else fallback[1]
        for token in name_tokens(city):
            rows.append((token, "dns_city", city, f["country"], lat, lon,
                         population, city_prior))
        joined = ncity.replace(" ", "")
        if " " in ncity and len(joined) >= 6 and joined.isalpha():
            rows.append((joined, "dns_city", city, f["country"], lat, lon,
                         population, city_prior))
        for iata in city_codes.get(ncity, ()):
            rows.append((iata, "dns_airport", city, f["country"], lat, lon,
                         population, airport_prior))
            facility_airports.add(iata)

    if settings.INCLUDE_ALL_AIRPORTS:
        other_prior = settings.PRIORS["dns_airport_other"]
        for iata, city, lat, lon in airports:
            if iata not in facility_airports:
                rows.append((iata, "dns_airport_other", city, "", lat, lon, 0,
                             other_prior))
    return rows


def _geonames_rows() -> list:
    """GeoNames cities; the weight grows with log(population)."""
    if not settings.GEONAMES.exists():
        return []
    rows = []
    with open(settings.GEONAMES, encoding="utf-8") as fh:
        for line in fh:
            f = line.split("\t")
            if len(f) < 15:
                continue
            try:
                lat, lon, population = float(f[4]), float(f[5]), int(f[14])
            except ValueError:
                continue
            if population < settings.GEONAMES_MIN_POP:
                continue
            name, cc = f[1], f[8]
            weight = min(0.60, 0.45 + 0.03 * math.log10(max(population, 10)))
            for token in name_tokens(name):
                rows.append((token, "dns_city", name, cc, lat, lon,
                             population, weight))
            nname = normalize_name(name)
            joined = nname.replace(" ", "")
            if " " in nname and len(joined) >= 6 and joined.isalpha():
                rows.append((joined, "dns_city", name, cc, lat, lon,
                             population, weight))
    return rows


def _locode_rows() -> list:
    """UN/LOCODE: the 5-letter code (country + location, "usnyc") with its
    coordinates parsed from the "4230N 00131E" notation."""
    if not settings.LOCODE.exists():
        return []
    rows = []
    prior = settings.PRIORS["dns_locode"]
    with open(settings.LOCODE, encoding="utf-8", errors="replace") as fh:
        for r in csv.reader(fh):
            if len(r) < 5:
                continue
            cc = (r[1] or "").strip().lower()
            location = (r[2] or "").strip().lower()
            name = (r[4] or r[3] or "").strip()      # name without diacritics first
            if len(cc) != 2 or len(location) != 3 or not name or name == "Name":
                continue
            lat = lon = None
            if len(r) > 10:
                m = LOCODE_COORDINATES.match((r[10] or "").strip())
                if m:
                    lat = int(m.group(1)) + int(m.group(2)) / 60
                    if m.group(3) == "S":
                        lat = -lat
                    lon = int(m.group(4)) + int(m.group(5)) / 60
                    if m.group(6) == "W":
                        lon = -lon
            rows.append((cc + location, "dns_locode", name, cc.upper(),
                         lat, lon, 0, prior))
    return rows


def _apply_collision_policy(rows: list) -> list:
    """Within one (token, type), keep each place once (most populous row)
    and scale every place after the most populous one down."""
    groups: dict[tuple, list] = {}
    for r in rows:
        groups.setdefault((r[0], r[1]), []).append(list(r))
    final = []
    for _key, group in sorted(groups.items()):
        group.sort(key=lambda r: (-(r[6] or 0), normalize_name(r[2] or ""),
                                  r[3] or ""))
        seen_places = set()
        rank = 0
        for r in group:
            place = (normalize_name(r[2] or ""), (r[3] or "").upper())
            if place in seen_places:
                continue
            seen_places.add(place)
            if rank > 0:
                r[7] = round(r[7] * COLLISION_SCALE, 3)
            rank += 1
            final.append(tuple(r))
    return final


def lookup(conn, token: str) -> list[dict]:
    """All gazetteer rows for a token. The table is loaded into memory on
    first use and kept on the connection."""
    table = memo(conn, "gazetteer")
    if "by_token" not in table:
        by_token: dict = defaultdict(list)
        for r in conn.execute("SELECT token,type,city,country,lat,lon,weight "
                              "FROM gazetteer"):
            by_token[r["token"]].append(dict(r))
        table["by_token"] = dict(by_token)
    return table["by_token"].get(token, [])
