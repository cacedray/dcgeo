"""Distances, probe disks and city coordinates."""
from __future__ import annotations

import math
from collections import defaultdict
from typing import NamedTuple

from .. import settings
from ..hostname.gazetteer import normalize_name
from ..storage.database import memo


class Disk(NamedTuple):
    """Where a hop can physically be: within radius_km of the probe."""
    lat: float
    lon: float
    radius_km: float


def haversine_km(a, b) -> float:
    """Great-circle distance between two (lat, lon) points."""
    (lat1, lon1), (lat2, lon2) = a, b
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def inside_disk(point, disk: Disk | None) -> bool:
    """True when the point lies in the disk (plus the coordinate slack)."""
    return (point is not None and disk is not None
            and haversine_km((disk.lat, disk.lon), point)
            <= disk.radius_km + settings.DISK_SLACK_KM)


def node_disk(conn, ip) -> Disk | None:
    """The IP's tightest probe disk, or None. Anycast suspects get none."""
    if not ip:
        return None
    row = conn.execute(
        "SELECT disk_lat, disk_lon, disk_radius_km, anycast_suspect "
        "FROM node WHERE ip=?", (ip,)).fetchone()
    if not row or row["anycast_suspect"] or row["disk_radius_km"] is None:
        return None
    return Disk(row["disk_lat"], row["disk_lon"], row["disk_radius_km"])


def _city_coordinate_table(conn) -> dict:
    """(normalized city, country) -> (lat, lon): the median of the city's
    PeeringDB buildings, plus the gazetteer's city rows."""
    table = memo(conn, "city_coords")
    if "by_city" not in table:
        points = defaultdict(list)
        for r in conn.execute("SELECT city, country, lat, lon FROM facility "
                              "WHERE lat IS NOT NULL AND lon IS NOT NULL "
                              "AND city IS NOT NULL"):
            points[(normalize_name(r["city"]), (r["country"] or "").upper())].append(
                (r["lat"], r["lon"]))
        for r in conn.execute("SELECT city, country, lat, lon FROM gazetteer "
                              "WHERE lat IS NOT NULL AND lon IS NOT NULL "
                              "AND type='dns_city'"):
            points.setdefault((normalize_name(r["city"]),
                               (r["country"] or "").upper()), []).append(
                (r["lat"], r["lon"]))
        by_city = {}
        for key, coords in points.items():
            lats = sorted(p[0] for p in coords)
            lons = sorted(p[1] for p in coords)
            by_city[key] = (lats[len(lats) // 2], lons[len(lons) // 2])
        table["by_city"] = by_city
    return table["by_city"]


def city_coords(conn, city: str, country: str = ""):
    """(lat, lon) of a named city, or None when it is not known."""
    return _city_coordinate_table(conn).get(
        (normalize_name(city), (country or "").upper()))


def facility_counts(conn) -> dict:
    """(normalized city, country) -> number of PeeringDB buildings."""
    table = memo(conn, "facility_counts")
    if "by_city" not in table:
        counts: dict = defaultdict(int)
        for r in conn.execute("SELECT city, country FROM facility "
                              "WHERE city IS NOT NULL"):
            counts[(normalize_name(r["city"]), (r["country"] or "").upper())] += 1
        table["by_city"] = dict(counts)
    return table["by_city"]


def nearest_city(conn, lat, lon, within_km: float):
    """The known city closest to a point, as (city, cc, lat, lon, distance),
    or None if nothing lies within `within_km`."""
    if lat is None or lon is None:
        return None
    best = None
    for (city, cc), (clat, clon) in _city_coordinate_table(conn).items():
        if abs(clat - lat) > within_km / 100.0 + 1.5:     # cheap latitude cut
            continue
        d = haversine_km((lat, lon), (clat, clon))
        if d <= within_km and (best is None or d < best[4]):
            best = (city, cc, clat, clon, d)
    return best


def metro_of(conn, hit):
    """The metro a nearest-city hit belongs to: the city with the most
    PeeringDB buildings within DISK_METRO_KM of it (Frankfurt rather than
    Offenbach). Same tuple shape as nearest_city()."""
    if hit is None or not settings.DISK_METRO_KM:
        return hit
    counts = facility_counts(conn)
    origin = (hit[2], hit[3])
    best = (counts.get((hit[0], hit[1]), 0), hit)
    for (city, cc), (clat, clon) in _city_coordinate_table(conn).items():
        n = counts.get((city, cc), 0)
        if n <= best[0] or abs(clat - origin[0]) > settings.DISK_METRO_KM / 100.0 + 0.2:
            continue
        if haversine_km(origin, (clat, clon)) <= settings.DISK_METRO_KM:
            best = (n, (city, cc, clat, clon, hit[4]))
    return best[1]
