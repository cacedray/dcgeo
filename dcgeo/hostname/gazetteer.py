"""The gazetteer: a lookup table from hostname token to a known, located place.

Where its rows come from (built by `init`, stored in the `gazetteer` table):

    dns_city     every word of every city that hosts a PeeringDB datacenter
                 ("frankfurt", "ashburn"), with the facility's coordinates
    dns_airport  the IATA codes of those same cities ("fra", "iad"), joined
                 via OpenFlights airports.dat
    dns_city     GeoNames cities (cities15000), weighted by population so
                 "paris" leans to Paris, FR rather than Paris, TX
    dns_locode   UN/LOCODE 5-char codes ("usnyc"), with coordinates parsed
                 from the official DDMM[N/S] DDDMM[E/W] notation

M4 made the two "optional" sources real (they were never downloaded before —
dns_locode had zero rows, so its 0.80 prior could literally never fire) and
added the measured collision policy: when one token names several places of
the same type, the most populous keeps its full weight and every other
reading is scaled down — it must win by corroboration, not by luck. Short
fragments of multi-word names ("chi" out of "Ho Chi Minh City") are no
longer indexed at all; they manufactured systematic wrongs (audit finding 7).

Pattern-shaped hints that cannot be pre-listed (CLLI codes, region codes,
metro codes, country codes) are NOT here — they live in decode.py. This
module also owns the text normalizer `norm()` and the `city_match()`
comparison every evaluation in the project uses (both unchanged: they
graded fine — the subset rule absorbs naming variants).
"""
from __future__ import annotations

import csv
import re
import unicodedata

from ..core import config
from ..store import db as dbm

# Words that appear inside many city names but pin down no place on their own.
GENERIC = {
    "city", "saint", "san", "santa", "los", "las", "new", "old", "north",
    "south", "east", "west", "fort", "port", "lake", "park", "valley", "beach",
    "village", "town", "heights", "grand", "great", "big", "de", "la", "le",
    "el", "du", "des", "upper", "lower", "central",
}

# collision policy: every reading after the most populous one is scaled by
# this factor — enough to keep it findable, never enough to outvote the
# populous reading without independent corroboration
COLLISION_SCALE = 0.6


def norm(s: str) -> str:
    """Normalize a place name for comparison: lowercase, drop accents and
    punctuation, collapse whitespace. "São Paulo" and "sao-paulo" both become
    "sao paulo"."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s.lower()).split())


def city_match(a: str, b: str) -> bool:
    """Are these the same place, allowing for naming variants?

    True when the normalized names are equal, or when one name's words are a
    subset of the other's ("frankfurt" vs "frankfurt am main"). Empty on
    either side is never a match. This is THE city comparison used by the
    benchmark, the run evaluation and rule validation — one definition, so
    all accuracy numbers mean the same thing.
    """
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ta, tb = set(na.split()), set(nb.split())
    return ta <= tb or tb <= ta


def _name_tokens(name: str):
    """Indexable words of a place name. Words of MULTI-word names must be
    >= 4 chars ("chi" from "Ho Chi Minh City" indexed as a city token beat
    Chicago — measured poison); single-word names keep the >= 3 floor."""
    words = [w for w in re.split(r"[^a-z0-9]+", name.lower())
             if w.isalpha() and len(w) > 1]
    floor = 3 if len(words) == 1 else 4
    return [w for w in words if len(w) >= floor and w not in GENERIC]


def build(conn) -> int:
    """(Re)build the gazetteer table. Returns the number of rows written."""
    dbm.cache(conn, "gazetteer").clear()   # in-memory copies are now stale
    conn.execute("DELETE FROM gazetteer")

    # One pass over airports.dat gives three things: city -> coordinates,
    # city -> its IATA codes, and the full airport list.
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

    # Facility cities: every word of the city name + the city's airport
    # codes. The city<->airport join is on normalized names, which catches
    # accent and punctuation variants an exact string join would miss.
    # A facility city's "population" surrogate is its facility count, so
    # the collision policy can rank Springfield-with-12-DCs over
    # Springfield-with-1.
    rows = []
    fac_airport_codes: set[str] = set()
    fac_city_count: dict[tuple, int] = {}
    for f in conn.execute("SELECT city, country FROM facility WHERE city IS NOT NULL"):
        key = (norm(f["city"]), (f["country"] or "").upper())
        fac_city_count[key] = fac_city_count.get(key, 0) + 1
    seen_fac_city = set()
    for f in conn.execute("SELECT city, country, lat, lon FROM facility"):
        city = (f["city"] or "").strip()
        if not city:
            continue
        ncity = norm(city)
        key = (ncity, (f["country"] or "").upper())
        if key in seen_fac_city:
            continue
        seen_fac_city.add(key)
        pop = fac_city_count.get(key, 1)
        lat = f["lat"] if f["lat"] is not None else city_coord.get(ncity, (None, None))[0]
        lon = f["lon"] if f["lon"] is not None else city_coord.get(ncity, (None, None))[1]
        for tok in _name_tokens(city):
            rows.append((tok, "dns_city", city, f["country"], lat, lon, pop,
                         config.PRIORS["dns_city"]))
        # multi-word cities also appear JOINED in hostnames ("santaclara",
        # "newyork") — index the joined form too (>=6 chars, so no tiny-word
        # collisions). Without this, po-...-santaclara.ca...comcast.net was
        # unreadable even though Santa Clara hosts dozens of facilities.
        joined = ncity.replace(" ", "")
        if " " in ncity and len(joined) >= 6 and joined.isalpha():
            rows.append((joined, "dns_city", city, f["country"], lat, lon,
                         pop, config.PRIORS["dns_city"]))
        for iata in city_iata.get(ncity, ()):       # airports of datacenter cities
            rows.append((iata, "dns_airport", city, f["country"], lat, lon,
                         pop, config.PRIORS["dns_airport"]))
            fac_airport_codes.add(iata)

    # Optionally every OTHER airport too, at low weight. Off by default: the
    # extra recall costs more precision than it buys (3-letter codes collide).
    if config.INCLUDE_ALL_AIRPORTS:
        for iata, city, lat, lon in airports:
            if iata not in fac_airport_codes:
                rows.append((iata, "dns_airport_other", city, "", lat, lon, 0,
                             config.PRIORS["dns_airport_other"]))

    rows += _load_geonames()
    rows += _load_locode()

    # ---- the collision policy (M4) -----------------------------------
    # Same token + same type + DIFFERENT places: sort by population, the
    # top reading keeps its weight, every other is scaled down. Duplicate
    # (token, type, place) rows collapse to the most populous one.
    by_key: dict[tuple, list] = {}
    for r in rows:
        by_key.setdefault((r[0], r[1]), []).append(list(r))
    final = []
    for (_tok, _typ), grp in sorted(by_key.items()):
        grp.sort(key=lambda r: (-(r[6] or 0), norm(r[2] or ""), r[3] or ""))
        seen_place = set()
        rank = 0
        for r in grp:
            place = (norm(r[2] or ""), (r[3] or "").upper())
            if place in seen_place:
                continue
            seen_place.add(place)
            if rank > 0:
                r[7] = round(r[7] * COLLISION_SCALE, 3)
            rank += 1
            final.append(tuple(r))

    conn.executemany(
        "INSERT INTO gazetteer(token,type,city,country,lat,lon,population,weight) "
        "VALUES (?,?,?,?,?,?,?,?)", final)
    conn.commit()
    return len(final)


def _load_geonames() -> list:
    """GeoNames cities (tab-separated dump). The weight grows with
    log(population) so big cities win name collisions. Skipped silently when
    the file isn't there."""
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
                rows.append((tok, "dns_city", name, cc, lat, lon, pop, w))
            nname = norm(name)
            joined = nname.replace(" ", "")
            if " " in nname and len(joined) >= 6 and joined.isalpha():
                rows.append((joined, "dns_city", name, cc, lat, lon, pop, w))
    return rows


_LOCODE_COORD = re.compile(r"^(\d{2})(\d{2})([NS])\s+(\d{3})(\d{2})([EW])$")


def _load_locode() -> list:
    """UN/LOCODE csv. The 5-char code (cc+loc, e.g. "usnyc") is long enough
    to rarely collide. Accepts both the official CodeList layout and the
    datahub export (identical column order: Change,Country,Location,Name,
    ...,Coordinates). Coordinates ("4230N 00131E") are parsed so LOCODE
    verdicts can take part in distance grading. Skipped silently when the
    file isn't there."""
    if not config.LOCODE.exists():
        return []
    rows = []
    with open(config.LOCODE, encoding="utf-8", errors="replace") as fh:
        for r in csv.reader(fh):
            if len(r) < 5:
                continue
            cc, loc = (r[1] or "").strip().lower(), (r[2] or "").strip().lower()
            name = (r[4] or r[3] or "").strip()      # NameWoDiacritics first
            if len(cc) != 2 or len(loc) != 3 or not name or name == "Name":
                continue
            lat = lon = None
            if len(r) > 10:
                m = _LOCODE_COORD.match((r[10] or "").strip())
                if m:
                    lat = int(m.group(1)) + int(m.group(2)) / 60
                    if m.group(3) == "S":
                        lat = -lat
                    lon = int(m.group(4)) + int(m.group(5)) / 60
                    if m.group(6) == "W":
                        lon = -lon
            rows.append((cc + loc, "dns_locode", name, cc.upper(),
                         lat, lon, 0, config.PRIORS["dns_locode"]))
    return rows


def lookup(conn, token: str):
    """token -> list of gazetteer rows (as dicts). The whole table is pulled
    into memory on first use — the benchmark hits it millions of times.
    Cached PER CONNECTION (M6): two DBs in one process no longer share a
    stale copy; build() clears the cache."""
    c = dbm.cache(conn, "gazetteer")
    if "map" not in c:
        from collections import defaultdict
        d: dict = defaultdict(list)
        for r in conn.execute("SELECT token,type,city,country,lat,lon,weight "
                              "FROM gazetteer"):
            d[r["token"]].append(dict(r))
        c["map"] = dict(d)
    return c["map"].get(token, [])
