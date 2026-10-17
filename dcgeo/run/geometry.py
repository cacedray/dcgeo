"""The run's geometry: probe disks and city coordinates.

Used by every stage that has to turn evidence into a place on the globe:

    node_disk     the IP's tightest SOUND probe disk from the node table
                  (100 km/ms x min RTT); anycast suspects constrain nothing
    city_coords   (lat, lon) for a named city — the median of its PeeringDB
                  buildings first, the gazetteer second
    nearest_city  the closest known city to a point, within a radius — the
                  standalone-disk locator (IPmap single-radius style)

Single-target lookup (`locate()` for one IP or hostname) is NOT here: it is
a question a person asks, and lives in ask/lookup.py.
"""
from __future__ import annotations

from collections import defaultdict

from ..hostname.gazetteer import norm
from ..core.text import haversine_km
from ..store import db as dbm


def node_disk(conn, ip):
    """(lat, lon, radius_km) of the IP's sound probe disk, or None. Anycast
    suspects never constrain anything."""
    if not ip:
        return None
    try:
        row = conn.execute(
            "SELECT disk_lat, disk_lon, disk_radius_km, anycast_suspect "
            "FROM node WHERE ip=?", (ip,)).fetchone()
    except Exception:
        return None
    if not row or row["anycast_suspect"] or row["disk_radius_km"] is None:
        return None
    return (row["disk_lat"], row["disk_lon"], row["disk_radius_km"])


# ----------------------------------------------------------------------
# coordinates for cities (facility table medians + gazetteer)
# ----------------------------------------------------------------------
def _coord_map(conn) -> dict:
    c = dbm.cache(conn, "city_coords")
    if "map" not in c:
        pts = defaultdict(list)
        for r in conn.execute("SELECT city, country, lat, lon FROM facility "
                              "WHERE lat IS NOT NULL AND lon IS NOT NULL "
                              "AND city IS NOT NULL"):
            pts[(norm(r["city"]), (r["country"] or "").upper())].append(
                (r["lat"], r["lon"]))
        for r in conn.execute("SELECT city, country, lat, lon FROM gazetteer "
                              "WHERE lat IS NOT NULL AND lon IS NOT NULL "
                              "AND type='dns_city'"):
            pts.setdefault((norm(r["city"]), (r["country"] or "").upper()),
                           []).append((r["lat"], r["lon"]))
        m = {}
        for key, ll in pts.items():
            lats = sorted(p[0] for p in ll)
            lons = sorted(p[1] for p in ll)
            m[key] = (lats[len(lats) // 2], lons[len(lons) // 2])
        c["map"] = m
    return c["map"]


def city_coords(conn, city: str, country: str = ""):
    """(lat, lon) for a city, from the facility table (median of buildings)
    then the gazetteer. None when nowhere recorded."""
    return _coord_map(conn).get((norm(city), (country or "").upper()))


def _fac_counts(conn) -> dict:
    """{(norm city, CC): number of PeeringDB buildings} — what makes a
    metro a metro."""
    c = dbm.cache(conn, "fac_counts")
    if "map" not in c:
        m: dict = defaultdict(int)
        for r in conn.execute("SELECT city, country FROM facility "
                              "WHERE city IS NOT NULL"):
            m[(norm(r["city"]), (r["country"] or "").upper())] += 1
        c["map"] = dict(m)
    return c["map"]


def metro_of(conn, hit, within_km: float):
    """The metro a nearest-city hit belongs to: among known cities within
    config.DISK_METRO_KM of it, the one with the most PeeringDB buildings
    (Frankfurt, not Offenbach; London, not West Drayton). Same tuple shape
    as nearest_city; the hit itself when nothing beats it."""
    from ..core import config
    if hit is None or not config.DISK_METRO_KM:
        return hit
    fc = _fac_counts(conn)
    base = (hit[2], hit[3])
    best = (fc.get((hit[0], hit[1]), 0), hit)
    for (ncity, cc), (clat, clon) in _coord_map(conn).items():
        n = fc.get((ncity, cc), 0)
        if n <= best[0] or abs(clat - base[0]) > config.DISK_METRO_KM / 100.0 + 0.2:
            continue
        if haversine_km(base, (clat, clon)) <= config.DISK_METRO_KM:
            best = (n, (ncity, cc, clat, clon, hit[4]))
    return best[1]


def nearest_city(conn, lat, lon, within_km: float):
    """The closest known city to a point, or None if nothing lies within
    `within_km`. Returns (city, cc, lat, lon, distance_km). Used by the
    Phase R standalone disk locator (IPmap single-radius style)."""
    if lat is None or lon is None:
        return None
    best = None
    for (ncity, cc), (clat, clon) in _coord_map(conn).items():
        if abs(clat - lat) > within_km / 100.0 + 1.5:   # cheap latitude cut
            continue
        d = haversine_km((lat, lon), (clat, clon))
        if d <= within_km and (best is None or d < best[4]):
            best = (ncity, cc, clat, clon, d)
    return best
