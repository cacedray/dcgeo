"""Live vantage + single-target lookups: the house is a probe.

The 17 Aug campaign ran the v1 brain read-only from this house and the
engine misread its own first hops (`kas` -> Kas, SD at 16 ms) because no
disk existed for IPs the Atlas census never saw. Here the live box IS a
G=1 probe at config.VANTAGE_LAT/LON: every hop gets a path disk
(100 km/ms x its RTT around the house), candidates that physically cannot
be inside it are vetoed, and the lock gates are exactly lock.py's — same
engine, different geometry. Hops the census DID see bring their stored
Atlas disk as one more candidate (lock.gather's from_disk), filtered
against the live geometry and never USED as live lock geometry: a tight
census disk may NAME a hop, only the house disk locks one.

Live traces feed the flywheel: hops enter the corpus and the path-union
graph (graph.merge_live), gen-0 locks land in the lock ledger under a
live-<stamp> run id, and stored dialects apply — a DB that already locked
Unity Media's `kas` reads this house's first hops correctly, and
dialect_frozen's seed makes that first reading true from run one.
"""
from __future__ import annotations

import json
import sys

from dcgeo.locate import facility, scoring, signals
from dcgeo.locate.verdict import _resolve_target, city_coords, nearest_city, node_disk
from dcgeo.core.candidate import Candidate
from dcgeo.hostname.domains import registered_domain
from dcgeo.hostname.gazetteer import city_match, norm
from dcgeo.report import text as t
from dcgeo.report.trace import _is_public, _parse_hop, _resolve_target as trace_target, _reverse_dns, _run_tracer
from dcgeo.store import db as dbm

from . import config, decision, dialect, graph, lock, pass0, store


def _log(msg):
    print(msg, file=sys.stderr, flush=True)


def house_disk(rtt_ms) -> tuple | None:
    if rtt_ms is None:
        return None
    return (config.VANTAGE_LAT, config.VANTAGE_LON,
            config.KM_PER_MS * max(rtt_ms, 0.1))


def _house_metro(conn):
    hit = nearest_city(conn, config.VANTAGE_LAT, config.VANTAGE_LON, 100)
    return hit                        # (city, cc, lat, lon, d) or None


def _physics_candidates(conn, disk, rtt_ms) -> list[Candidate]:
    """The live counterparts of from_disk + the shared-prefix prior. Both
    carry token='physics' so fusion treats RTT-derived evidence as ONE
    unit (the measured stacking bug v1 fixed)."""
    out = []
    if disk is None:
        return out
    if disk[2] <= config.DISK_LOCK_KM:
        hit = nearest_city(conn, disk[0], disk[1], disk[2])
        if hit:
            city, cc, lat, lon, d = hit
            out.append(Candidate(city, cc, lat, lon, "disk",
                                 config.PRIORS["disk"],
                                 f"house disk r={disk[2]:.0f} km, nearest "
                                 f"city {d:.0f} km", token="physics",
                                 granularity="metro"))
    if rtt_ms is not None and rtt_ms <= config.PROBE_METRO_MS:
        hm = _house_metro(conn)
        if hm:
            city, cc, lat, lon, _d = hm
            out.append(Candidate(city, cc, lat, lon, "probe_metro",
                                 config.PROBE_METRO_WEIGHT,
                                 f"shared-prefix prior: {rtt_ms:.1f} ms "
                                 f"from the house", token="physics",
                                 granularity="metro"))
    return out


def locate_live(conn, hops: list[dict], dialects: dict) -> list[dict]:
    """Verdicts + locks for one live trace. hops: [{ip, hostname, rtt_ms}]
    in TTL order (ip None for silent hops). Pass 1 per hop, then ONE
    inheritance round (G=1) from adjacent gen-0 locks — single distinct
    anchor city, |dRTT| <= the measured budget, disk-consistent."""
    T = lock.t_for(1)
    out = []
    for h in hops:
        ip, host, rtt = h.get("ip"), h.get("hostname"), h.get("rtt_ms")
        if not ip or not _is_public(ip):
            out.append({"ip": ip, "hostname": host, "rtt_ms": rtt,
                        "located": False, "lock": None, "public": False})
            continue
        disk = house_disk(rtt) or node_disk(conn, ip)
        # dump candidate set (lock.gather: IXP + DNS + dialects + Atlas
        # census disk) — but fuse() never disk-vetoes source="disk" (on
        # dumps that candidate IS the disk), so a stored census disk that
        # contradicts the live geometry is dropped here, silently: a
        # stale US disk on a 15 ms DE hop must not even argue.
        cands = [c for c in lock.gather(conn, ip, host, dialects)
                 if c.source != "disk" or c.lat is None
                 or lock._in_disk((c.lat, c.lon), disk)]
        cands += _physics_candidates(conn, disk, rtt)
        v = scoring.fuse(cands, disk=disk)
        L = lock.lock_check(conn, v, cands, disk, host, T, pass_no=1)
        v.update(ip=ip, hostname=host, rtt_ms=rtt, public=True,
                 lock=L, _cands=cands, _disk=disk)
        out.append(v)

    # one G=1 round within the trace
    for i, v in enumerate(out):
        if not v.get("public") or v.get("lock") or v.get("rtt_ms") is None:
            continue
        adjacent = []
        for j in (i - 1, i + 1):
            if 0 <= j < len(out):
                a = out[j].get("lock")
                if a and a["generation"] == 0:
                    delta = abs(v["rtt_ms"] - (out[j].get("rtt_ms") or 0))
                    adjacent.append((a, delta))
        cities = {(norm(a["city"]), a["country"]) for a, _ in adjacent}
        if len(cities) != 1:
            if len(cities) >= 2:
                v["ambiguous"] = len(cities)
            continue
        a, delta = min(adjacent, key=lambda x: x[1])
        if delta > config.NEIGHBOR_DELTA_MS:
            continue
        ncand = signals.neighbor_candidate(a["city"], a["country"],
                                           a["lat"], a["lon"], delta, 1)
        disk = v.pop("_disk")
        nv = scoring.fuse(v.pop("_cands") + [ncand], disk=disk)
        if nv["located"] and nv.get("city") \
                and city_match(nv["city"], a["city"]) \
                and nv["probability"] >= lock.t_for(2) and disk is not None:
            coord = ((nv["lat"], nv["lon"]) if nv.get("lat") is not None
                     else city_coords(conn, nv["city"], nv["country"]))
            if coord and lock._in_disk(coord, disk):
                v.update(nv)
                v["lock"] = {"pass": 2, "generation": 1, "class": "neighbor",
                             "city": nv["city"], "country": nv["country"],
                             "lat": coord[0], "lon": coord[1],
                             "p": nv["probability"],
                             "sources": nv.get("sources", ()), "token": "",
                             "detail": f"G=1 from {a['city']} Δ{delta:.2f} ms"}
    for v in out:
        v.pop("_cands", None)
        v.pop("_disk", None)
    return out


# ----------------------------------------------------------------------
# commands
# ----------------------------------------------------------------------
def cmd_find(conn, args) -> None:
    """One target: instruments, candidates, fused verdict, lock decision,
    dialects for its operator — and IPinfo as a DISPLAY-ONLY line."""
    ip, host = _resolve_target(conn, args.target)
    dialects = dialect.load(conn)
    disk = node_disk(conn, ip) if ip else None
    cands = lock.gather(conn, ip, host, dialects)
    v = scoring.fuse(cands, disk=disk)
    L = lock.lock_check(conn, v, cands, disk, host, lock.t_for(1), 1)
    out = {
        "query": args.target, "ip": ip, "hostname": host,
        "instruments": pass0.instruments(conn, ip, host) if ip else None,
        "verdict": {k: v.get(k) for k in
                    ("located", "city", "country", "probability",
                     "granularity", "sources", "disk_vetoed")},
        "lock": L,
        "dialects_for_operator": (dialects.get(registered_domain(host))
                                  if host else None),
    }
    if ip:
        # the row the batch run wrote for this IP (decision.py) — the same
        # columns the CSV has, so live and batch cannot drift
        stored = decision.fetch(conn, ip)
        if stored:
            out["decision"] = stored
    try:
        from dcgeo.interface.api import ipinfo_comparison
        cmp_ = ipinfo_comparison(ip, db_path=args.db)
        if cmp_:
            out["ipinfo_says"] = cmp_       # display-only — never fused
    except Exception:
        pass
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))


def cmd_traceroute(conn, args) -> None:
    """Live traceroute from the house vantage, located by the v2 engine.
    Locks land in the ledger (run id live-<stamp>) and the trace merges
    into the path-union graph — live is part of the flywheel."""
    dst_ip, dst_name = trace_target(args.target)
    label = f"{dst_name} ({dst_ip})" if dst_name else dst_ip
    _log(f"tracing to {label} from the house vantage "
         f"({config.VANTAGE_LAT:.4f}, {config.VANTAGE_LON:.4f}) ...")
    hops_raw = []
    for line in _run_tracer(dst_ip, args.max_hops, args.wait):
        parsed = _parse_hop(line)
        if parsed:
            hops_raw.append(parsed)
            no, ip, rtt = parsed
            _log(f"  hop {no:>2}  {ip or '*':<39} "
                 f"{f'{rtt:.1f} ms' if rtt is not None else '':>10}")
    if not hops_raw:
        raise SystemExit("traceroute produced no hops")

    public = [ip for _, ip, _ in hops_raw if ip and _is_public(ip)]
    host_by_ip = _reverse_dns(conn, public)
    for ip in public:
        dbm.upsert_observation(conn, ip, host_by_ip.get(ip), source="v2trace")
    conn.commit()

    hops = [{"ip": ip, "hostname": host_by_ip.get(ip) if ip else None,
             "rtt_ms": rtt} for _no, ip, rtt in hops_raw]
    dialects = dialect.load(conn)
    verdicts = locate_live(conn, hops, dialects)

    if not getattr(args, "no_store", False):
        gstats = graph.merge_live(conn, [h for h in hops
                                         if h["ip"] and _is_public(h["ip"])])
        locks = {v["ip"]: v["lock"] for v in verdicts if v.get("lock")}
        if locks:
            store.write_locks(conn, store.new_run_id("live"), locks)
        _log(f"    stored: {len(locks)} locks · graph {gstats}")

    dest_reached = any(ip == dst_ip for _, ip, _ in hops_raw)
    last_locked = None
    for i, v in enumerate(verdicts):
        if v.get("lock") and (v["lock"]["p"] or 0) >= 0.5:
            last_locked = i

    if args.json:
        print(json.dumps({
            "target": args.target, "dst_ip": dst_ip,
            "destination_responded": dest_reached,
            "vantage": [config.VANTAGE_LAT, config.VANTAGE_LON],
            "hops": [{"hop": no, "ip": ip, "rtt_ms": rtt,
                      "hostname": host_by_ip.get(ip) if ip else None,
                      "verdict": {k: v.get(k) for k in
                                  ("located", "city", "country",
                                   "probability", "sources")},
                      "lock": v.get("lock")}
                     for (no, ip, rtt), v in zip(hops_raw, verdicts)],
        }, ensure_ascii=False, indent=2, default=str))
        return

    print(t.title(f"v2dcgeo TRACEROUTE  {label}"))
    print(t.kv("vantage", f"house probe at {config.VANTAGE_LAT:.4f}, "
               f"{config.VANTAGE_LON:.4f} (G=1 geometry)"))
    print()
    rows = []
    for (no, ip, rtt), v in zip(hops_raw, verdicts):
        if ip is None:
            rows.append([no, "*", "", "", "(no reply)"])
            continue
        if not v.get("public"):
            rows.append([no, ip, f"{rtt:.1f}" if rtt is not None else "",
                         "", "(private)"])
            continue
        host = (host_by_ip.get(ip) or "—")[:40]
        L = v.get("lock")
        if L:
            gen = "LOCK" if L["generation"] == 0 else "lock g1"
            place = (f"[{gen}:{L['class']}] {L['city']}, {L['country']} "
                     f"p={L['p']:.2f}")
        elif v.get("located") and v.get("city") and v["probability"] > 0:
            place = (f"verdict {v['city']}, {v['country']} "
                     f"p={v['probability']:.2f} (no lock)")
        elif v.get("disk_vetoed"):
            # every reading died at the physics: say which and by how far
            d0 = v["disk_vetoed"][0]
            place = (f"? — '{d0['city']}' died at the disk "
                     f"({d0['km_outside']:,} km outside)")
        else:
            place = "?"
        rows.append([no, ip, f"{rtt:.1f}" if rtt is not None else "",
                     host, place])
    print(t.table(rows, headers=("hop", "ip", "ms", "reverse dns",
                                 "v2 verdict")))

    print(t.section("DESTINATION DATACENTER"))
    if last_locked is None:
        print("   no hop LOCKED a city — no facility claim. (Unlocked "
              "verdicts do not pick buildings.)")
        print(t.rule())
        return
    lv = verdicts[last_locked]
    L = lv["lock"]
    fac = facility.rank(conn, L["city"], L["country"],
                        hostname=lv.get("hostname"), ip=lv.get("ip"))
    where = f"hop {hops_raw[last_locked][0]}"
    endpoint = (last_locked == len(hops_raw) - 1 and dest_reached)
    print(t.kv("anchor", f"{where}: {lv['ip']} -> {L['city']}, "
               f"{L['country']} (lock p={L['p']:.2f}, gen {L['generation']})"))
    if not endpoint:
        print("   NOTE: this building is where traffic was last LOCKED, "
              "not the endpoint —")
        print("   the destination itself stays unnamed (the known v1 hole, "
              "unchanged in v2).")
    print()
    print(t.table([[f"{f['score']:.2f}", (f["name"] or "?")[:44],
                    (f["org"] or "")[:20]]
                   for f in fac["facilities"][:6]],
                  headers=("score", "facility", "operator")))
    word = "CERTAIN" if fac["certain"] else "best guess"
    print(t.kv("verdict", f"[{word}] {fac['statement']}"))
    print(t.rule())
