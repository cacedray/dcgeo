"""Probe disks: where a hop can physically be.

A hop that answered a probe after r ms lies within KM_PER_MS * r km of that
probe. For every IP the tightest such disk is stored on its node row. IPs
whose two tightest disks from different probes cannot overlap are flagged
as anycast suspects; their disks constrain nothing.

Inputs: the RIPE Atlas probe archive (probe coordinates), the disks TSV of
the trace set (each IP's tightest RTTs per probe) and the vantage points of
the non-Atlas sources.
"""
from __future__ import annotations

import bz2
import json
from pathlib import Path

from .. import settings
from ..pipeline.geometry import haversine_km
from ..text import log
from .context_files import iter_tsv

BATCH = 20000


def load_probe_coordinates(path: Path) -> dict:
    """probe id -> (lat, lon) from a probe archive (json or json.bz2, either
    {"objects": [...]} or a bare list)."""
    path = Path(path)
    opener = bz2.open if path.suffix == ".bz2" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        data = data.get("objects") or data.get("results") or []
    out = {}
    for probe in data:
        probe_id = probe.get("id")
        lat, lon = probe.get("latitude"), probe.get("longitude")
        if lat is None or lon is None:
            coordinates = (probe.get("geometry") or {}).get("coordinates") or []
            if len(coordinates) == 2:
                lon, lat = coordinates
        if probe_id is None or lat is None or lon is None:
            continue
        try:
            out[int(probe_id)] = (float(lat), float(lon))
        except (TypeError, ValueError):
            continue
    log(f"    probes: {len(out):,} with coordinates from {path.name}")
    return out


def iter_disk_observations(disks_tsv: Path):
    """(ip, [(probe id, min rtt ms), ...]) per line of a disks TSV."""
    for f in iter_tsv(disks_tsv):
        if len(f) < 2 or not f[1]:
            continue
        observations = []
        for pair in f[1].split(","):
            try:
                probe, rtt = pair.split(":")
                observations.append((int(probe), float(rtt)))
            except ValueError:
                continue
        if observations:
            yield f[0], observations


def _disks_by_size(observations, probes: dict) -> list:
    """(radius km, lat, lon, probe) for observations from located probes,
    smallest first."""
    disks = []
    for probe, rtt in observations:
        point = probes.get(probe)
        if point is not None:
            disks.append((settings.KM_PER_MS * rtt, point[0], point[1], probe))
    disks.sort()
    return disks


def anycast_suspects(disks_tsv: Path, probes: dict) -> set:
    """IPs whose tightest disk cannot overlap the next tightest disk of a
    different probe."""
    suspects = set()
    for ip, observations in iter_disk_observations(disks_tsv):
        disks = _disks_by_size(observations, probes)
        if len(disks) < 2:
            continue
        r1, lat1, lon1, probe1 = disks[0]
        for r2, lat2, lon2, probe2 in disks[1:]:
            if probe2 == probe1:
                continue
            if haversine_km((lat1, lon1), (lat2, lon2)) > \
                    r1 + r2 + 2 * settings.DISK_SLACK_KM:
                suspects.add(ip)
            break
    return suspects


def store_disks(conn, disks_tsv: Path, probes: dict, suspects: set) -> dict:
    """Write each IP's tightest disk and the anycast flag to its node row."""
    n = within_100 = within_300 = n_suspects = 0
    batch = []
    update = ("UPDATE node SET disk_radius_km=?, disk_lat=?, disk_lon=?, "
              "anycast_suspect=? WHERE ip=?")
    for ip, observations in iter_disk_observations(disks_tsv):
        disks = _disks_by_size(observations, probes)
        if not disks:
            continue
        radius, lat, lon, _probe = disks[0]
        suspect = int(ip in suspects)
        n += 1
        n_suspects += suspect
        if not suspect:
            within_100 += radius <= 100
            within_300 += radius <= 300
        batch.append((round(radius, 1), lat, lon, suspect, ip))
        if len(batch) >= BATCH:
            conn.executemany(update, batch)
            batch = []
    if batch:
        conn.executemany(update, batch)
    conn.commit()
    log(f"    disks: {n:,} IPs · ≤100 km {within_100:,} · ≤300 km "
        f"{within_300:,} · anycast suspects {n_suspects:,}")
    return {"ips_with_disk": n, "anycast_suspects": n_suspects,
            "le100km": within_100, "le300km": within_300}


def build_probe_disks(conn, disks_tsv: Path, probes_path: Path | None,
                      vantages: dict | None = None) -> dict:
    """Probe coordinates + vantages -> anycast suspects -> stored disks."""
    probes = load_probe_coordinates(probes_path) if probes_path else {}
    if vantages:
        probes = {**probes, **vantages}
        log(f"    vantages: +{len(vantages):,} non-Atlas vantage points "
            f"with coordinates")
    if not probes:
        log("    probes: no coordinates — no disks, so nothing can lock "
            "(python -m dcgeo2 fetch probes)")
        return {"probes": 0}
    suspects = anycast_suspects(disks_tsv, probes)
    coverage = store_disks(conn, disks_tsv, probes, suspects)
    return {"probes": len(probes), "vantages": len(vantages or {}), **coverage}
