"""The evidence for one hop: exchange LAN, hostname, dialect rules, probe disk.

IPinfo is not evidence; it is only opened after the run has decided.
"""
from __future__ import annotations

from .. import settings
from ..hostname.readings import hostname_candidates
from ..storage.database import range_containing
from . import dialects
from .candidate import Candidate
from .geometry import metro_of, nearest_city


def ixp_candidates(conn, ip) -> list[Candidate]:
    """The IP sits inside an exchange's peering LAN (PeeringDB)."""
    row = range_containing(conn, "ixp_prefix", ip)
    if not row:
        return []
    return [Candidate(row["city"] or "", (row["country"] or "").upper(),
                      None, None, "ixp", settings.PRIORS["ixp"],
                      detail=row["ix_name"] or "")]


def disk_candidates(conn, ip) -> list[Candidate]:
    """A probe disk of at most DISK_STANDALONE_KM names the metro around its
    nearest known city. Disk and neighbor evidence come from the same RTT
    measurements, so both use the token "physics" and count as one vote."""
    row = conn.execute(
        "SELECT disk_radius_km, disk_lat, disk_lon, anycast_suspect "
        "FROM node WHERE ip=?", (ip,)).fetchone()
    if (not row or row["anycast_suspect"]
            or row["disk_radius_km"] is None
            or row["disk_radius_km"] > settings.DISK_STANDALONE_KM):
        return []
    hit = metro_of(conn, nearest_city(conn, row["disk_lat"], row["disk_lon"],
                                      row["disk_radius_km"]))
    if hit is None:
        return []
    city, cc, lat, lon, distance = hit
    return [Candidate(city, cc, lat, lon, "disk", settings.PRIORS["disk"],
                      detail=f"probe disk r={row['disk_radius_km']:.0f} km, "
                             f"nearest city {distance:.0f} km from center",
                      token="physics", granularity="metro")]


def neighbor_candidate(city: str, cc: str, lat, lon, delta_ms: float,
                       n_obs: int) -> Candidate:
    """The city of an adjacent locked hop, offered as weak evidence."""
    return Candidate(city, cc, lat, lon, "neighbor", settings.PRIORS["neighbor"],
                     detail=f"adjacent anchor Δ{delta_ms:.2f} ms × {n_obs}",
                     token="physics", granularity="metro")


def all_candidates(conn, ip: str | None, hostname: str | None,
                   rules: dict | None) -> list[Candidate]:
    """Every candidate for one hop, in a fixed order: exchange LAN, hostname,
    dialect rules, probe disk."""
    cands = []
    if ip:
        cands += ixp_candidates(conn, ip)
    cands += hostname_candidates(conn, hostname)
    if rules:
        cands += dialects.rule_candidates(rules, hostname)
    if ip:
        cands += disk_candidates(conn, ip)
    return cands
