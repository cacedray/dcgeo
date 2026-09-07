"""Single-target lookups and the shared geometry helpers.

`locate()` answers for one IP/hostname: gather Candidates from the raw
signals (ixp / dns / disk), fuse. The `explain` command calls it; the
engine's own path is locate/lock.gather + lock_decide (adds dialects and
the lock gates), and `find` goes through locate/live.py.

Also here, used by every stage: `node_disk` (the IP's tightest sound probe
disk from the node table; anycast suspects constrain nothing),
`city_coords` (facility medians + gazetteer) and `nearest_city` (the
standalone-disk locator's lookup).

IPinfo is NOT among the signals — it is the comparator, opened after
prediction (pipeline/run.py compare stage), never fused.
"""
from __future__ import annotations

import ipaddress
from collections import defaultdict

from ..core import config
from ..hostname.gazetteer import norm
from ..report.text import haversine_km
from ..store import db as dbm
from . import scoring, signals

def _resolve_target(conn, target: str):
    """Accept an IP or a hostname; fill in the other half from the corpus if
    we have seen it before. Returns (ip, hostname) — either may be None."""
    try:
        ipaddress.ip_address(target)
    except ValueError:                       # not an IP -> treat as hostname
        row = conn.execute("SELECT ip FROM observation WHERE hostname=? LIMIT 1",
                           (target,)).fetchone()
        return (row["ip"] if row else None), target
    row = conn.execute("SELECT hostname FROM observation WHERE ip=?",
                       (target,)).fetchone()
    return target, (row["hostname"] if row else None)


def _candidates(conn, ip, host, use):
    cands = []
    if ip and "ixp" in use:
        cands += signals.from_ixp(conn, ip)
    if "dns" in use:
        cands += signals.from_dns(conn, host)
    if ip and "disk" in use:
        cands += signals.from_disk(conn, ip)
    return cands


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


def locate(conn, target: str, use=("ixp", "dns", "disk")) -> dict:
    """The scored verdict for an IP or hostname, fusing the selected signals.

    `use` exists so evaluations can hold a signal out. IPinfo is not a
    valid entry — it cannot score (see module docstring)."""
    ip, host = _resolve_target(conn, target)
    verdict = scoring.fuse(_candidates(conn, ip, host, use),
                           disk=node_disk(conn, ip))
    verdict.update(query=target, ip=ip, hostname=host)
    return verdict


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
