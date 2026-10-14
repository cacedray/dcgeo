"""Phase R: probe-anchored disks — the SOUND use of RTT.

The physics: light in fiber covers ~100 km per RTT-millisecond (round
trip). A hop that answered a probe in `r` ms lies within 100·r km OF THAT
PROBE — whose location RIPE publishes. That circle is the constraint the
deleted hop-delta veto pretended to be: measured 93.9% valid raw on 1.17M
(probe, truth-IP) pairs, ~98–99% net of anycast, vs the delta veto's 25.4%
false-fire against true cities (PIPELINE_AUDIT §1).

Inputs: the RIPE probe archive (`fetch probes` — one static file, the one
sanctioned exception to the signal freeze) and the per-dump disks TSV
(dcgeo-parse `edges --out-disks`: each IP's 8 tightest per-probe min-RTT
observations).

Steps, in order:

  1. SANITIZE the instrument (Trust-But-Verify): a probe whose disks
     systematically contradict truth (violation share > PROBE_BAD_SHARE on
     >= PROBE_MIN_N truth-bearing observations) is not where it claims —
     every one of its observations is dropped. Truth is used here to
     validate PROBES, never to place IPs.
  2. per IP, the TIGHTEST sound disk (center = probe, radius = 100·rtt km)
     lands in node.disk_radius_km/lat/lon.
  3. IPs whose two tightest disks from distinct probes CANNOT intersect
     are flagged anycast_suspect — mutually inconsistent physics is the
     free anycast detector; suspects never constrain anything and become
     the published suspect list (replaces any external census).
"""
from __future__ import annotations

import bz2
import json
import sys
from pathlib import Path

from ..core import config
from ..core.text import haversine_km
from ..collect import atlas


def load_probes(path: Path | None = None) -> dict:
    """{probe_id: (lat, lon)} from a RIPE probe archive (json or json.bz2;
    both the archive layout {"objects": [...]} and a bare list work)."""
    from ..collect import dumps as dumpmod
    path = Path(path) if path else config.PROBES
    if path is None or not path.exists():
        path = dumpmod.newest("probes")
        if path is None:
            return {}
    opener = bz2.open if path.suffix == ".bz2" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        data = data.get("objects") or data.get("results") or []
    out = {}
    for p in data:
        pid = p.get("id")
        lat, lon = p.get("latitude"), p.get("longitude")
        if lat is None or lon is None:
            geo = p.get("geometry") or {}
            coords = geo.get("coordinates") or []
            if len(coords) == 2:
                lon, lat = coords
        if pid is None or lat is None or lon is None:
            continue
        try:
            out[int(pid)] = (float(lat), float(lon))
        except (TypeError, ValueError):
            continue
    print(f"    probes: {len(out):,} with coordinates from {path.name}",
          file=sys.stderr)
    return out


def iter_disk_obs(disks_tsv: Path):
    """Yield (ip, [(probe_id, min_rtt_ms), ...]) from a disks TSV."""
    for f in atlas.iter_graph_tsv(disks_tsv):
        if len(f) < 2 or not f[1]:
            continue
        obs = []
        for pair in f[1].split(","):
            try:
                p, r = pair.split(":")
                obs.append((int(p), float(r)))
            except ValueError:
                continue
        if obs:
            yield f[0], obs


def anycast_suspects(disks_tsv: Path, probes: dict) -> set:
    """IPs whose two tightest disks from distinct probes CANNOT intersect —
    computed BEFORE the probe screen, because a good probe measuring an
    anycast IP is not a bad probe (screening against anycast observations
    dropped 58% of probes and read 85.8% validity on the first full run;
    the audit's numbers are explicitly net of anycast)."""
    out = set()
    for ip, obs in iter_disk_obs(disks_tsv):
        cand = []
        for prb, rtt in obs:
            coord = probes.get(prb)
            if coord is not None:
                cand.append((config.KM_PER_MS * rtt, coord[0], coord[1], prb))
        if len(cand) < 2:
            continue
        cand.sort()
        r1, lat1, lon1, p1 = cand[0]
        for r2, lat2, lon2, p2 in cand[1:]:
            if p2 == p1:
                continue
            if haversine_km((lat1, lon1), (lat2, lon2)) > \
                    r1 + r2 + 2 * config.DISK_SLACK_KM:
                out.add(ip)
            break
    return out


def sanitize(disks_tsv: Path, probes: dict, truth_map: dict,
             suspects: set) -> tuple[set, dict]:
    """The Trust-But-Verify screen, NET OF ANYCAST. For every (probe,
    truth-IP) observation on a non-suspect IP: does
    d(probe, truth) <= 100·rtt + slack hold? Probes that violate too often
    are dropped wholesale. Returns (bad_probe_ids, stats)."""
    viol: dict[int, list] = {}
    for ip, obs in iter_disk_obs(disks_tsv):
        if ip in suspects:
            continue
        t = truth_map.get(ip)
        if not t or t["lat"] is None:
            continue
        tc = (t["lat"], t["lon"])
        for prb, rtt in obs:
            coord = probes.get(prb)
            if coord is None:
                continue
            s = viol.setdefault(prb, [0, 0])
            s[0] += 1
            if haversine_km(coord, tc) > \
                    config.KM_PER_MS * rtt + config.DISK_SLACK_KM:
                s[1] += 1
    bad = {p for p, (n, v) in viol.items()
           if n >= config.PROBE_MIN_N and v / n > config.PROBE_BAD_SHARE}
    checked = sum(n for n, _ in viol.values())
    violations = sum(v for _, v in viol.values())
    stats = {"probes_checked": len(viol), "probes_dropped": len(bad),
             "observations": checked, "violations": violations,
             "anycast_excluded": len(suspects),
             "validity": round(1 - violations / checked, 4) if checked else None}
    print(f"    probe screen (net of {len(suspects):,} anycast suspects): "
          f"{len(bad)}/{len(viol):,} probes dropped; disk validity "
          f"{stats['validity']:.1%}" if checked else
          "    probe screen: no truth-bearing observations", file=sys.stderr)
    return bad, stats


def compute_disks(conn, disks_tsv: Path, probes: dict, bad_probes: set,
                  suspects: set) -> dict:
    """Fill node.disk_* and anycast_suspect from the disks TSV. Returns
    coverage stats (how many IPs got a <=100 km / <=300 km region)."""
    n = le100 = le300 = n_sus = 0
    batch = []
    for ip, obs in iter_disk_obs(disks_tsv):
        cand = []
        for prb, rtt in obs:
            coord = probes.get(prb)
            if coord is None or prb in bad_probes:
                continue
            cand.append((config.KM_PER_MS * rtt, coord[0], coord[1], prb))
        if not cand:
            continue
        cand.sort()
        r1, lat1, lon1, p1 = cand[0]
        suspect = int(ip in suspects)
        n += 1
        n_sus += suspect
        if not suspect:
            le100 += r1 <= 100
            le300 += r1 <= 300
        batch.append((round(r1, 1), lat1, lon1, suspect, ip))
        if len(batch) >= 20000:
            conn.executemany(
                "UPDATE node SET disk_radius_km=?, disk_lat=?, disk_lon=?, "
                "anycast_suspect=? WHERE ip=?", batch)
            batch = []
    if batch:
        conn.executemany(
            "UPDATE node SET disk_radius_km=?, disk_lat=?, disk_lon=?, "
            "anycast_suspect=? WHERE ip=?", batch)
    conn.commit()
    stats = {"ips_with_disk": n, "anycast_suspects": n_sus,
             "le100km": le100, "le300km": le300}
    print(f"    disks: {n:,} IPs · ≤100 km {le100:,} · ≤300 km {le300:,} · "
          f"anycast suspects {n_sus:,}", file=sys.stderr)
    return stats


def build(conn, disks_tsv: Path, truth_map: dict | None = None,
          probes_path: Path | None = None,
          vantages: dict | None = None) -> dict:
    """The whole Phase R chain for one trace set's disks TSV, in the honest
    order: raw disks -> ANYCAST SUSPECTS -> probe screen net of them ->
    final disks. truth_map (optional) enables the probe screen; without it
    all probes with coordinates are trusted (and the report says so).
    `vantages` are the non-Atlas sources' own vantage coordinates
    (collect/sources/), numbered above the Atlas probe ids."""
    probes = load_probes(probes_path)
    if vantages:
        probes = {**probes, **vantages}
        print(f"    vantages: +{len(vantages):,} non-Atlas vantage points "
              f"with coordinates", file=sys.stderr)
    if not probes:
        print("    probes: no coordinates file — Phase R disks stay off "
              "(fetch probes)", file=sys.stderr)
        return {"probes": 0}
    suspects = anycast_suspects(disks_tsv, probes)
    bad: set = set()
    screen: dict = {"skipped": "no truth provided"}
    if truth_map:
        bad, screen = sanitize(disks_tsv, probes, truth_map, suspects)
    cov = compute_disks(conn, disks_tsv, probes, bad, suspects)
    return {"probes": len(probes), "vantages": len(vantages or {}),
            "screen": screen, **cov}
