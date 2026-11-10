"""The lock loop: decide which hops are placed with confidence.

A hop locks (generation 0) when its fused verdict passes three gates:

  class  a candidate for the winning place belongs to settings.LOCK_CLASSES.
         A dns_city reading must be the full city word; a dns_airport code
         needs a country token or a second city-level token next to it.
  disk   the place lies inside the hop's probe disk. No disk, no lock.
  floor  the fused probability reaches the pass floor (settings.T_SCHEDULE;
         called T in the outputs: lock_T, below-T).

A hop without such evidence still locks on physics alone when its disk is
at most DISK_LOCK_KM and the disk candidate argues for the winning place.

Pass 1 scores every hop. Then dialect rules are mined from the locks, and
passes 2+ rescore the hops a new rule or a lower floor can move, raise
existing locks a new rule confirms, and let unlocked hops inherit the city
of exactly one adjacent generation-0 lock (generation 1). Generation-1
locks never pass their city on and never teach rules.

The decision table records why a hop did not lock: REFUSAL_CODES for a
generation-0 attempt, INHERIT_RESULTS for an inheritance attempt.
"""
from __future__ import annotations

import time
from collections import Counter, defaultdict
from dataclasses import dataclass

from .. import settings
from ..hostname.gazetteer import names_match, normalize_name
from ..hostname.operator import registered_domain
from ..hostname.readings import country_hints
from ..text import log
from . import dialects
from .evidence import all_candidates, neighbor_candidate
from .fusion import Verdict, fuse
from .geometry import city_coords, haversine_km, inside_disk, node_disk

# Sources that make a city-level claim; used for the airport corroboration.
CITY_LEVEL_SOURCES = {"dns_city", "dns_airport", "dns_clli", "dns_locode",
                      "dialect_rule", "ixp"}

REFUSAL_CODES = ("no-verdict", "no-disk", "outside-disk", "class-outside-disk",
                 "city-fragment", "airport-no-corroboration", "below-T",
                 "no-class")
INHERIT_RESULTS = ("locked", "no-disk", "not-located", "disagrees", "below-T",
                   "outside-disk")


@dataclass
class Lock:
    pass_no: int
    generation: int        # 0 = own evidence, 1 = inherited from a neighbor
    lock_class: str        # the evidence class that qualified it
    city: str
    country: str
    lat: float
    lon: float
    p: float
    sources: tuple
    token: str = ""
    detail: str = ""


def pass_floor(pass_no: int) -> float:
    schedule = settings.T_SCHEDULE
    return schedule[min(pass_no - 1, len(schedule) - 1)]


# ----------------------------------------------------------------------
# one hop
# ----------------------------------------------------------------------
def _candidate_coords(conn, c):
    if c.lat is not None:
        return (c.lat, c.lon)
    if c.city:
        return city_coords(conn, c.city, c.country)
    return None


def _verdict_coords(conn, fusion):
    if fusion.lat is not None:
        return (fusion.lat, fusion.lon)
    return city_coords(conn, fusion.city, fusion.country)


def _is_full_city_word(token: str, city: str) -> bool:
    name = normalize_name(city)
    return bool(name) and (token == name or token == name.replace(" ", ""))


def _winning_group(conn, fusion, cands: list) -> list:
    """The candidates that argued for the verdict's place: same city name,
    or coordinates within GEOMETRY_MERGE_KM of it."""
    out = []
    verdict_point = (fusion.lat, fusion.lon) if fusion.lat is not None else None
    for c in cands:
        if c.city and fusion.city and names_match(c.city, fusion.city) \
                and (not c.country or not fusion.country
                     or c.country == fusion.country):
            out.append(c)
            continue
        if verdict_point is not None:
            point = _candidate_coords(conn, c)
            if point is not None and haversine_km(verdict_point, point) \
                    <= settings.GEOMETRY_MERGE_KM:
                out.append(c)
    return out


def decide_lock(conn, fusion, cands: list, disk, hostname: str | None,
                floor: float, pass_no: int) -> tuple[Lock | None, list[str]]:
    """Apply the gates to one fused verdict. Returns (lock or None, refusal
    codes); the codes are empty when the hop locked."""
    if not fusion.located or not fusion.city:
        return None, ["no-verdict"]
    if disk is None:
        return None, ["no-disk"]
    point = _verdict_coords(conn, fusion)
    if not inside_disk(point, disk):
        return None, ["outside-disk"]

    group = _winning_group(conn, fusion, cands)
    hints = country_hints(hostname)
    eligible = None
    reasons: list[str] = []
    for c in sorted(group, key=lambda c: -c.weight):
        if c.source not in settings.LOCK_CLASSES or c.weight <= 0:
            continue
        if not inside_disk(_candidate_coords(conn, c), disk):
            reasons.append("class-outside-disk")
            continue
        if c.source == "dns_city" and not _is_full_city_word(c.token, c.city):
            reasons.append("city-fragment")
            continue
        if c.source == "dns_airport":
            corroborated = (c.country and c.country in hints) or any(
                other is not c and other.source in CITY_LEVEL_SOURCES
                and other.token and other.token != c.token for other in group)
            if not corroborated:
                reasons.append("airport-no-corroboration")
                continue
        eligible = c
        break

    if eligible is not None and fusion.probability >= floor:
        return Lock(pass_no, 0, eligible.source, fusion.city, fusion.country,
                    point[0], point[1], fusion.probability,
                    tuple(fusion.sources), eligible.token, eligible.detail), []
    reasons.append("below-T" if eligible is not None else "no-class")

    if disk.radius_km <= settings.DISK_LOCK_KM \
            and any(c.source == "disk" and c.weight > 0 for c in group):
        return Lock(pass_no, 0, "disk", fusion.city, fusion.country,
                    point[0], point[1], fusion.probability,
                    tuple(fusion.sources), "",
                    f"sound disk r={disk.radius_km:.0f} km"), []
    return None, list(dict.fromkeys(reasons))


# ----------------------------------------------------------------------
# passes over many hops
# ----------------------------------------------------------------------
def score_pass(conn, ips, host_by_ip: dict, rules: dict | None, floor: float,
               pass_no: int, verdicts: dict, locks: dict,
               progress_every: int = 200_000, table=None) -> int:
    """Fuse and lock-check every IP that is not locked yet. Updates
    `verdicts` and `locks` in place and returns the number of new locks."""
    new = 0
    started = time.monotonic()
    for i, ip in enumerate(ips):
        if progress_every and i and i % progress_every == 0:
            log(f"    pass {pass_no}: {i:,}/{len(ips):,}")
        if ip in locks:
            continue
        host = host_by_ip.get(ip)
        cands = all_candidates(conn, ip, host, rules)
        if not cands:
            continue
        disk = node_disk(conn, ip)
        fusion = fuse(cands, disk=disk)
        if fusion.located:
            verdicts[ip] = Verdict.from_fusion(fusion)
        lock, reasons = decide_lock(conn, fusion, cands, disk, host, floor, pass_no)
        if table is not None:
            table.record_fusion(ip, pass_no, floor, cands, fusion, disk, lock,
                                reasons)
        if lock:
            locks[ip] = lock
            new += 1
    log(f"    pass {pass_no}: +{new:,} locks ({time.monotonic() - started:,.0f}s)")
    return new


def raise_locks_with_new_rules(conn, host_by_ip: dict, rules: dict | None,
                               old_rule_keys: set, floor: float, pass_no: int,
                               verdicts: dict, locks: dict, table=None) -> int:
    """Rescore locked IPs that a rule new since `old_rule_keys` matches. When
    the rule itself now carries a stronger lock for the same place (within
    METRO_KM), the lock takes the higher p and keeps everything else."""
    new_rules = dialects.rule_keys(rules) - old_rule_keys
    if not settings.LOCK_UPGRADE or not new_rules:
        return 0
    operators = {op for op, _t, _c in new_rules}
    raised = 0
    for ip, old in locks.items():
        host = host_by_ip.get(ip)
        if not host or old.lock_class == "dialect_rule" \
                or registered_domain(host) not in operators \
                or not (dialects.matched_rules(rules, host) & new_rules):
            continue
        cands = all_candidates(conn, ip, host, rules)
        disk = node_disk(conn, ip)
        fusion = fuse(cands, disk=disk)
        new, _reasons = decide_lock(conn, fusion, cands, disk, host, floor, pass_no)
        if new is None or new.lock_class != "dialect_rule" or new.p <= old.p \
                or haversine_km((new.lat, new.lon),
                                (old.lat, old.lon)) > settings.METRO_KM:
            continue
        old.detail = (f"{old.detail} [p {old.p:.2f} -> {new.p:.2f}: "
                      f"{new.lock_class} {new.token}, pass {pass_no}]")
        old.p = new.p
        if ip in verdicts:
            verdicts[ip] = verdicts[ip].with_p(new.p)
        if table is not None:
            table.record_fusion(ip, pass_no, floor, cands, fusion, disk, old, [],
                                kind="upgrade")
        raised += 1
    log(f"    pass {pass_no}: {raised:,} locks raised by new dialect rules")
    return raised


def adjacent_anchor_cities(conn, anchors: dict,
                           destinations: set | None = None) -> dict:
    """For every unlocked IP next to an anchor in the path graph: the anchor
    cities within the delta budget and how many anchor cities are adjacent at
    all. Edges into a traced destination get NEIGHBOR_DST_DELTA_MS.

    anchors: ip -> (city key, city, country).
    Returns ip -> {"cities": {key: (city, cc, best |delta|, n_obs)},
                   "n_cities_any": int}.
    """
    budget = settings.NEIGHBOR_DELTA_MS
    destination_budget = max(budget, settings.NEIGHBOR_DST_DELTA_MS)
    destinations = destinations or set()
    found: dict = defaultdict(lambda: {"cities": {}, "any": set()})
    for r in conn.execute(
            "SELECT ip_a, ip_b, delta_median, delta_n, n_traces FROM edge"):
        for ip, other in ((r["ip_b"], r["ip_a"]), (r["ip_a"], r["ip_b"])):
            anchor = anchors.get(other)
            if anchor is None or ip in anchors:
                continue
            key, city, cc = anchor
            slot = found[ip]
            slot["any"].add(key)
            median = r["delta_median"]
            limit = destination_budget if ip in destinations else budget
            if median is None or abs(median) > limit:
                continue
            current = slot["cities"].get(key)
            n_obs = r["delta_n"] or r["n_traces"]
            if current is None or abs(median) < current[2]:
                slot["cities"][key] = (city, cc, abs(median),
                                       (current[3] if current else 0) + n_obs)
            else:
                slot["cities"][key] = (current[0], current[1], current[2],
                                       current[3] + n_obs)
    return {ip: {"cities": s["cities"], "n_cities_any": len(s["any"])}
            for ip, s in found.items()}


def inherit_pass(conn, host_by_ip: dict, rules: dict | None, verdicts: dict,
                 locks: dict, floor: float, pass_no: int, table=None,
                 destinations: set | None = None) -> int:
    """Generation-1 locks: an unlocked IP adjacent to exactly one anchor city
    gets that city as a weak candidate. It locks when the fused verdict agrees
    with the anchor city, reaches the floor and lies inside the IP's disk.
    Returns the number of new locks."""
    anchors = {ip: ((normalize_name(lock.city), lock.country), lock.city, lock.country)
               for ip, lock in locks.items() if lock.generation == 0}
    neighbors = adjacent_anchor_cities(conn, anchors, destinations)
    new = ambiguous = 0
    ambiguity_flags = []
    for ip, info in neighbors.items():
        if table is not None:
            table.record_neighbors(ip, info["n_cities_any"], len(info["cities"]))
        if ip in locks:
            continue
        if info["n_cities_any"] >= 2:
            ambiguous += 1
            ambiguity_flags.append((info["n_cities_any"], ip))
            continue
        if len(info["cities"]) != 1:
            continue
        (city, cc, delta, n_obs), = info["cities"].values()
        point = city_coords(conn, city, cc)
        offered = neighbor_candidate(city, cc, point[0] if point else None,
                                     point[1] if point else None, delta, n_obs)
        host = host_by_ip.get(ip)
        cands = all_candidates(conn, ip, host, rules) + [offered]
        disk = node_disk(conn, ip)
        fusion = fuse(cands, disk=disk)
        if fusion.located:
            verdicts[ip] = Verdict.from_fusion(fusion)

        # a lock that passed every inheritance gate is as likely as the gates
        p_lock = max(fusion.probability, settings.NEIGHBOR_LOCK_P)
        lock = None
        reason = None
        if disk is None:
            reason = "no-disk"
        elif not fusion.located or not fusion.city:
            reason = "not-located"
        elif not names_match(fusion.city, city):
            reason = "disagrees"
        elif p_lock < floor:
            reason = "below-T"
        else:
            verdict_point = _verdict_coords(conn, fusion)
            if not inside_disk(verdict_point, disk):
                reason = "outside-disk"
            else:
                lock = Lock(pass_no, 1, "neighbor", fusion.city, fusion.country,
                            verdict_point[0], verdict_point[1], p_lock,
                            tuple(fusion.sources), "",
                            f"G=1 from gen-0 anchor {city} "
                            f"Δ{delta:.2f} ms × {n_obs}")
        if table is not None:
            table.record_inheritance(ip, city, cc, delta, n_obs,
                                     "locked" if lock else reason)
            table.record_fusion(ip, pass_no, floor, cands, fusion, disk, lock,
                                [] if lock else [reason], kind="inherit")
        if lock is None:
            continue
        previous = verdicts.get(ip) or Verdict.from_fusion(fusion)
        verdicts[ip] = previous.with_p(p_lock)
        locks[ip] = lock
        new += 1
    if ambiguity_flags:
        conn.executemany("UPDATE node SET distinct_anchor_cities=? WHERE ip=?",
                         ambiguity_flags)
        conn.commit()
    log(f"    pass {pass_no}: +{new:,} inherited (G=1), "
        f"{ambiguous:,} ambiguity flags")
    return new


def run_lock_loop(conn, ips, host_by_ip: dict, run_id: str, table=None,
                  destinations: set | None = None):
    """Pass 1, rule mining, then passes 2..MAX_PASSES until few new locks
    appear. Returns (locks, verdicts, per-pass snapshots)."""
    ips = sorted(ips)
    locks: dict = {}
    verdicts: dict = {}
    snapshots: list[dict] = []
    rules = dialects.load_rules(conn)
    if rules:
        log(f"    dialects loaded: {sum(len(v) for v in rules.values()):,} "
            f"rules / {len(rules):,} operators")

    new = score_pass(conn, ips, host_by_ip, rules, pass_floor(1), 1,
                     verdicts, locks, table=table)
    snapshots.append(_snapshot(1, pass_floor(1), new, 0, locks))

    mined = dialects.mine_rules(conn, locks, host_by_ip, run_id)
    log(f"    dialects mined from gen-0 locks: {mined['stored']:,} rules "
        f"({mined['candidates']:,} candidates)")

    for pass_no in range(2, settings.MAX_PASSES + 1):
        old_rule_keys = dialects.rule_keys(rules)
        rules = dialects.load_rules(conn)
        floor = pass_floor(pass_no)
        previous_floor = pass_floor(pass_no - 1)
        # only hops a new fact can move: operators that now have rules, and
        # verdicts that missed only the previous, higher floor
        affected = [ip for ip in ips
                    if ip not in locks
                    and ((host_by_ip.get(ip)
                          and registered_domain(host_by_ip[ip]) in rules)
                         or (floor < previous_floor and ip in verdicts
                             and floor <= verdicts[ip].p < previous_floor))]
        new = score_pass(conn, affected, host_by_ip, rules, floor, pass_no,
                         verdicts, locks, progress_every=0, table=table)
        # before inheritance, so a raised lock already anchors in this pass
        raise_locks_with_new_rules(conn, host_by_ip, rules, old_rule_keys,
                                   floor, pass_no, verdicts, locks, table=table)
        inherited = inherit_pass(conn, host_by_ip, rules, verdicts, locks,
                                 floor, pass_no, table=table,
                                 destinations=destinations)
        snapshots.append(_snapshot(pass_no, floor, new, inherited, locks))
        if new + inherited < max(1, int(settings.STOP_FRAC * len(locks))):
            break
    return locks, verdicts, snapshots


def _snapshot(pass_no: int, floor: float, new_gen0: int, new_gen1: int,
              locks: dict) -> dict:
    return {"pass": pass_no, "T": floor, "new_gen0": new_gen0,
            "new_gen1": new_gen1, "locked_total": len(locks),
            "gen0": sum(1 for lock in locks.values() if lock.generation == 0),
            "gen1": sum(1 for lock in locks.values() if lock.generation == 1),
            "by_class": dict(Counter(lock.lock_class for lock in locks.values()))}
