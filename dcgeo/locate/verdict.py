"""The front doors of locate/ — evidence in, scored verdict out.

`locate()` answers for a single IP/hostname: gather Candidates from every
signal, fuse. The CLI `find`, the HTTP API and `explain` call it. IPinfo is
NOT among the signals (M2, scope rule 2) — callers that want the comparison
line read the truth DB separately and DISPLAY it, never fuse it.

`locate_trace()` is the trace-aware variant for LIVE traceroutes (the
`traceroute` command): hops stop being independent. What changed in v1.0:

  * the |ΔRTT| distance-veto IS DELETED. Measured on 893k truth-bearing
    hop pairs: it fired against the hop's TRUE city 25.4% of the time
    (54% beyond 5000 km) — ΔRTT between two probe-to-hop RTTs simply does
    not encode inter-hop distance. Weak evidence was applied as physics.
  * what remains of RTT is what measurement supports: the `city_rtt`
    corroboration (a candidate city whose measured pair-delta fits gains a
    0.60 booster — never a veto) and the probe DISK (Phase R): the sound
    circle is centered on the PROBE, whose location is known.
  * `from_neighbor` (M3): an unlocated hop directly adjacent to exactly
    ONE distinct anchor city within <=1 ms inherits it as a weak fused
    candidate (measured 60.4% within 40 km). Two or more distinct adjacent
    anchor cities are a NEGATIVE feature — the ambiguity/backbone flag —
    and produce nothing (accuracy falls with more anchors; triangulation
    is falsified).

The batch path over whole dumps lives in locate/trace_batch.py; this file
keeps the interactive single-trace shape.
"""
from __future__ import annotations

import ipaddress
from collections import defaultdict

from ..core import config
from ..hostname.gazetteer import norm
from ..report.text import haversine_km
from ..store import db as dbm
from . import scoring, signals

SLACK_MS = 3.0          # measurement-noise allowance for the CORROBORATION
                        # check only (nothing is vetoed by hop deltas anymore)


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


def _pair_prior(conn, city_a, cc_a, city_b, cc_b):
    """Measured RTT stats for a city pair (learn rtt), or None."""
    a, b = sorted([(norm(city_a), (cc_a or "").upper()),
                   (norm(city_b), (cc_b or "").upper())])
    return conn.execute(
        "SELECT n, dist_km, p10, median, p90 FROM city_rtt WHERE "
        "city_a=? AND cc_a=? AND city_b=? AND cc_b=?",
        (a[0], a[1], b[0], b[1])).fetchone()


def locate_trace(conn, hops, use=("ixp", "dns", "disk")) -> list[dict]:
    """Verdicts for a whole LIVE traceroute: hops = [{ip, hostname, rtt_ms}].

    Pass 1 locates every hop independently. Pass 2 adds the trace-level
    evidence per M3: `from_neighbor` inheritance from a single adjacent
    anchor city (<=1 ms), the ambiguity flag when several distinct anchor
    cities are adjacent, and the `city_rtt` corroboration against the
    nearest confident anchor. NOTHING is vetoed by hop deltas (measured
    harmful, deleted); the probe disk (when the corpus has one for the IP)
    constrains candidates inside fuse().
    """
    prelim = []
    for h in hops:
        ip, host = h.get("ip"), h.get("hostname")
        if ip and not host:
            _, host = _resolve_target(conn, ip)
        cands = _candidates(conn, ip, host, use)
        v = scoring.fuse(cands, disk=node_disk(conn, ip))
        v.update(ip=ip, hostname=host, rtt_ms=h.get("rtt_ms"))
        prelim.append((v, cands))

    anchors = [i for i, (v, _) in enumerate(prelim)
               if v["located"] and v.get("city") and v["probability"] >= 0.85
               and v["rtt_ms"] is not None
               and "neighbor" not in v.get("sources", ())]

    out = []
    for i, (v, cands) in enumerate(prelim):
        if v["rtt_ms"] is None or i in anchors:
            out.append(v)
            continue

        # ---- from_neighbor (M3, live-trace variant) -------------------
        adjacent = []
        for j in (i - 1, i + 1):
            if j in anchors:
                av = prelim[j][0]
                delta = abs(v["rtt_ms"] - av["rtt_ms"])
                adjacent.append((j, av, delta))
        cities = {(norm(prelim[j][0]["city"]), prelim[j][0]["country"])
                  for j, _, _ in adjacent}
        extra = list(cands)
        note = {}
        if len(cities) >= 2:
            note["ambiguous"] = sorted(f"{av['city']}, {av['country']}"
                                       for _, av, _ in adjacent)
        elif adjacent:
            j, av, delta = min(adjacent, key=lambda t: t[2])
            if delta <= config.NEIGHBOR_DELTA_MS:
                coord = ((av["lat"], av["lon"]) if av["lat"] is not None
                         else city_coords(conn, av["city"], av["country"]))
                extra.append(signals.neighbor_candidate(
                    av["city"], av["country"],
                    coord[0] if coord else None,
                    coord[1] if coord else None, delta, 1))
                note["neighbor"] = {"anchor_hop": j, "city": av["city"],
                                    "delta_ms": round(delta, 2)}

        # ---- city_rtt corroboration (kept at measured strength) -------
        near = min((j for j in anchors if j != i),
                   key=lambda j: (abs(j - i), j), default=None)
        if near is not None and extra:
            av = prelim[near][0]
            delta = abs(v["rtt_ms"] - av["rtt_ms"])
            seen_ok = set()
            for c in list(extra):
                if not c.city or c.source in ("neighbor", "rtt"):
                    continue
                key = (norm(c.city), c.country)
                if key in seen_ok:
                    continue
                prior = _pair_prior(conn, c.city, c.country,
                                    av["city"], av["country"])
                if (prior is not None and (prior["n"] or 0) >= 30
                        and delta <= (prior["p90"] or 0) + SLACK_MS):
                    seen_ok.add(key)
                    extra.append(type(c)(
                        c.city, c.country, c.lat, c.lon, "rtt",
                        config.PRIORS["rtt"],
                        f"Δ{delta:.1f} ms to {av['city']} fits measured "
                        f"pair (median {prior['median']:.1f} ms)"))
                    note.setdefault("rtt_fit", []).append(c.city)

        if len(extra) > len(cands) or note:
            nv = scoring.fuse(extra, disk=node_disk(conn, v["ip"]))
            nv.update(ip=v["ip"], hostname=v["hostname"], rtt_ms=v["rtt_ms"])
            if note:
                nv["rtt_check"] = note
            out.append(nv)
        else:
            out.append(v)
    return out
