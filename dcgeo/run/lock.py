"""Pass 1..N — the lock loop. Physics referees; rDNS still names.

A hop LOCKS when its fused verdict clears three gates at once:

    CLASS   at least one candidate voting for the winning place belongs to
            a lock-eligible evidence class (config.LOCK_CLASSES), with two
            per-class tightenings:
              dns_city     only the FULL city word (`kassel`, `santaclara`)
                           — fragments were measured poison (`chi`);
              dns_airport  only with a country corroboration among the
                           hostname's own tokens (`fra` + `de`) or a second
                           independent city-granular token agreeing. The
                           0.62 prior alone would make p>=0.85 a chicken-
                           and-egg; the class gate is the fix, not a lower bar.
    DISK    the place lies INSIDE the hop's probe path disk (+ measured
            slack). No disk -> no lock, ever: anycast suspects and IPs the
            dump never RTT'd stay honest verdicts, not locks. This is the
            gate that kills `kas` -> Kas, SD at 11 ms from a German probe,
            and it applies to IXP too: 0.90 evidence, not a place fact.
    T       the fused probability floor for this pass (config.T_SCHEDULE).

A hop with NO name can still lock on physics alone: a sound disk
<= DISK_LOCK_KM names the nearest known city (v1's Phase R standalone
rule, metro granularity) — these "probe" locks are generation 0 and are
what lets a dialect be mined for an operator the gazetteer cannot read.

Generations: gen-0 = class+disk or physics. Gen-1 = inherited one hop
(G=1) from a gen-0 lock at v1's measured from_neighbor operating point
(single distinct adjacent anchor city, |delta_median| <= 1 ms, disk-
consistent). Gen-1 never anchors further inheritance and never teaches
dialects — v1 measured per-generation accuracy decaying x~0.83, and
self-confirmation is how a Sudan guess would infect a path.

Hop-to-hop |dRTT| as a DISTANCE veto stays deleted (25.4% false-fire on
true cities). The edge table's delta distribution gates only the neighbor
inheritance budget, exactly as v1 shipped it.
"""
from __future__ import annotations

import sys
import time

from collections import defaultdict

from ..core import config
from ..hostname import places, tokenize
from ..hostname import decode
from ..hostname.domains import registered_domain
from ..hostname.gazetteer import city_match, norm
from . import dialect
from ..core.text import haversine_km
from . import scoring, signals
from .geometry import city_coords, node_disk

# the reading policy for 2-letter codes lives in decode.py; the country
# set itself comes from the ISO 3166-1 reference table
_NETWORK_WORDS = decode.NETWORK_WORDS


def _log(msg):
    print(msg, file=sys.stderr, flush=True)


def _slim(v: dict) -> dict:
    """The verdict projection the run keeps per IP (decision table group F,
    the comparison)."""
    return {
        "city": v.get("city") or "",
        "country": v.get("country") or "",
        "lat": v.get("lat"),
        "lon": v.get("lon"),
        "p": v.get("probability", 0.0),
        "granularity": v.get("granularity", "city"),
        "sources": tuple(v.get("sources", ())),
        "located": v.get("located", False),
    }


def neighbor_pass(conn, anchors: dict, delta_ms: float | None = None,
                  dst_ips: set | None = None) -> dict:
    """Walk the edge table once; for every non-anchor IP adjacent to an
    anchor, accumulate (anchor city, |delta_median|, n). The edge table
    already holds each pair's SIGNED delta distribution, so the gate reads
    |delta_median| <= the budget at any n (a pair seen once has a median too:
    its single observation). An IP in `dst_ips` (a traced destination)
    gets config.NEIGHBOR_DST_DELTA_MS on its edges instead. Returns
    {ip: {"cities": {city_key: (city, cc, best_delta, n_obs)},
          "n_cities_any": int}}."""
    budget = config.NEIGHBOR_DELTA_MS if delta_ms is None else delta_ms
    dst_ips = dst_ips or set()
    dst_budget = max(budget, config.NEIGHBOR_DST_DELTA_MS)
    acc: dict = defaultdict(lambda: {"cities": {}, "any": set()})
    for r in conn.execute(
            "SELECT ip_a, ip_b, delta_median, delta_n, n_traces FROM edge"):
        for u, a in ((r["ip_b"], r["ip_a"]), (r["ip_a"], r["ip_b"])):
            an = anchors.get(a)
            if an is None or u in anchors:
                continue
            key, city, cc = an
            slot = acc[u]
            slot["any"].add(key)
            med = r["delta_median"]
            if med is None or abs(med) > (dst_budget if u in dst_ips
                                          else budget):
                continue
            cur = slot["cities"].get(key)
            n_obs = r["delta_n"] or r["n_traces"]
            if cur is None or abs(med) < cur[2]:
                slot["cities"][key] = (city, cc, abs(med),
                                       (cur[3] if cur else 0) + n_obs)
            else:
                slot["cities"][key] = (cur[0], cur[1], cur[2],
                                       cur[3] + n_obs)
    return {ip: {"cities": s["cities"], "n_cities_any": len(s["any"])}
            for ip, s in acc.items()}


# ----------------------------------------------------------------------
# candidates: the hostname microscope + dialects + physics
# ----------------------------------------------------------------------
def dns_candidates(conn, hostname: str | None) -> list:
    """Geo candidates read out of the reverse-DNS name — the over-generate
    tokenizer + gazetteer + decoders + the frozen poison block. The learned
    layer (dialect_rule) is applied separately by gather()."""
    if not hostname:
        return []
    best: dict[tuple, object] = {}

    def add(c):
        key = (c.source, c.city, c.country, c.token)
        if key not in best or c.weight > best[key].weight:
            best[key] = c

    full, windows, whole_labels = tokenize.geo_tokens(hostname)
    for tok in sorted(full):
        for c in places.token_candidates(conn, tok, use_gazetteer=True,
                                         whole_label=tok in whole_labels):
            add(c)
    for tok in sorted(windows - full):
        for c in places.token_candidates(conn, tok, use_gazetteer=False,
                                         whole_label=False):
            add(c)
    return list(best.values())


def country_hints(hostname: str | None) -> set[str]:
    """Upper-case ISO codes present among the hostname's tokens — used ONLY
    to corroborate a city already suggested, never to place anything. Wider
    than the scorer's whole-label rule on purpose: in `de-fra01b-...` the
    `de` is a hyphen fragment, and it is exactly the corroboration the
    airport-code lock needs. Interface-colliding codes (`ge`, `be`, ...)
    were already dropped by the tokenizer unless they were whole labels."""
    if not hostname:
        return set()
    full, _w, _l = tokenize.geo_tokens(hostname)
    codes = decode.country_codes()
    return {t.upper() for t in full
            if len(t) == 2 and t in codes and t not in _NETWORK_WORDS}


def gather(conn, ip: str | None, hostname: str | None,
           dialects: dict | None) -> list:
    """All candidates for one hop: IXP LPM + DNS microscope + stored
    dialects + the disk-standalone reading (nearest city in a tight disk)."""
    cands = []
    if ip:
        cands += signals.from_ixp(conn, ip)
    cands += dns_candidates(conn, hostname)
    if dialects:
        cands += dialect.candidates(dialects, hostname)
    if ip:
        cands += signals.from_disk(conn, ip)
    return cands


# ----------------------------------------------------------------------
# the lock decision
# ----------------------------------------------------------------------
def _full_city(tok: str, city: str) -> bool:
    n = norm(city)
    return bool(n) and (tok == n or tok == n.replace(" ", ""))


def _coords(conn, c):
    if c.lat is not None:
        return (c.lat, c.lon)
    if c.city:
        return city_coords(conn, c.city, c.country)
    return None


def _in_disk(coord, disk) -> bool:
    return (coord is not None and disk is not None
            and haversine_km((disk[0], disk[1]), coord)
            <= disk[2] + config.DISK_SLACK_KM)


def _winning_group(conn, v: dict, cands: list) -> list:
    """The candidates that argued for the verdict's place (city_match on
    name, or coordinates within the geometry-merge radius)."""
    out = []
    vcoord = (v["lat"], v["lon"]) if v.get("lat") is not None else None
    for c in cands:
        if c.city and v.get("city") and city_match(c.city, v["city"]) \
                and (not c.country or not v["country"]
                     or c.country == v["country"]):
            out.append(c)
            continue
        if vcoord is not None:
            cc = _coords(conn, c)
            if cc is not None and haversine_km(vcoord, cc) \
                    <= config.GEOMETRY_MERGE_KM:
                out.append(c)
    return out


CITY_GRANULAR = {"dns_city", "dns_airport", "dns_clli", "dns_locode",
                 "dialect_rule", "ixp"}


def lock_decide(conn, v: dict, cands: list, disk, hostname: str | None,
                T: float, pass_no: int) -> tuple[dict | None, list[str]]:
    """Apply the three gates to one fused verdict. Returns (lock row or
    None, refusal codes) — the codes are what the decision table records
    (decision.REFUSAL_CODES), empty when the IP locked. The DISK gate is
    absolute: no disk, no lock."""
    if not v.get("located") or not v.get("city"):
        return None, ["no-verdict"]
    if disk is None:
        return None, ["no-disk"]
    coord = ((v["lat"], v["lon"]) if v.get("lat") is not None
             else city_coords(conn, v["city"], v["country"]))
    if not _in_disk(coord, disk):
        return None, ["outside-disk"]

    group = _winning_group(conn, v, cands)
    hints = country_hints(hostname)
    eligible = None
    why: list[str] = []
    for c in sorted(group, key=lambda c: -c.weight):
        if c.source not in config.LOCK_CLASSES or c.weight <= 0:
            continue
        if not _in_disk(_coords(conn, c), disk):
            why.append("class-outside-disk")
            continue
        if c.source == "dns_city" and not _full_city(c.token, c.city):
            why.append("city-fragment")
            continue
        if c.source == "dns_airport":
            corro = (c.country and c.country in hints) or any(
                o is not c and o.source in CITY_GRANULAR
                and o.token and o.token != c.token for o in group)
            if not corro:
                why.append("airport-no-corroboration")
                continue
        eligible = c
        break

    if eligible is not None and v["probability"] >= T:
        return {"pass": pass_no, "generation": 0, "class": eligible.source,
                "city": v["city"], "country": v["country"],
                "lat": coord[0], "lon": coord[1], "p": v["probability"],
                "sources": v.get("sources", ()), "token": eligible.token,
                "detail": eligible.detail}, []
    why.append("below-T" if eligible is not None else "no-class")
    # physics-only lock: a tight sound disk names the place by itself
    if disk[2] <= config.DISK_LOCK_KM \
            and any(c.source == "disk" and c.weight > 0 for c in group):
        return {"pass": pass_no, "generation": 0, "class": "disk",
                "city": v["city"], "country": v["country"],
                "lat": coord[0], "lon": coord[1], "p": v["probability"],
                "sources": v.get("sources", ()), "token": "",
                "detail": f"sound disk r={disk[2]:.0f} km"}, []
    return None, list(dict.fromkeys(why))


def lock_check(conn, v: dict, cands: list, disk, hostname: str | None,
               T: float, pass_no: int) -> dict | None:
    """The lock row (gen 0) or None — lock_decide without the reasons."""
    return lock_decide(conn, v, cands, disk, hostname, T, pass_no)[0]


# ----------------------------------------------------------------------
# batch passes over a dump
# ----------------------------------------------------------------------
def score_ips(conn, ips, host_by_ip: dict, dialects: dict | None,
              T: float, pass_no: int, verdicts: dict, locks: dict,
              log_every: int = 200_000, table=None) -> int:
    """Fuse + lock-check every IP in `ips` (skipping already-locked ones).
    Updates verdicts/locks in place; returns how many new locks. `table`
    (decision.DecisionTable) records every fusion and every refusal."""
    new = 0
    t0 = time.monotonic()
    for i, ip in enumerate(ips):
        if log_every and i and i % log_every == 0:
            _log(f"    pass {pass_no}: {i:,}/{len(ips):,}")
        if ip in locks:
            continue
        host = host_by_ip.get(ip)
        cands = gather(conn, ip, host, dialects)
        if not cands:
            continue
        disk = node_disk(conn, ip)
        v = scoring.fuse(cands, disk=disk)
        if v["located"]:
            verdicts[ip] = _slim(v)
        L, why = lock_decide(conn, v, cands, disk, host, T, pass_no)
        if table is not None:
            table.scored(ip, pass_no, T, cands, v, disk, L, why)
        if L:
            locks[ip] = L
            new += 1
    _log(f"    pass {pass_no}: +{new:,} locks "
         f"({time.monotonic() - t0:,.0f}s)")
    return new


def _rule_hits(dialects: dict | None, hostname: str | None) -> set:
    """(operator, token, city) of every stored dialect rule the hostname
    matches."""
    if not hostname or not dialects:
        return set()
    op = registered_domain(hostname)
    rules = dialects.get(op)
    if not rules:
        return set()
    full, _w, _l = tokenize.geo_tokens(hostname)
    return {(op, t, norm(rules[t]["city"] or "")) for t in full & set(rules)}


def rule_set(dialects: dict | None) -> set:
    """Every stored rule as (operator, token, city) — what upgrade_pass
    compares against to find the NEW ones."""
    return {(op, t, norm(r["city"] or ""))
            for op, rules in (dialects or {}).items() for t, r in rules.items()}


def upgrade_pass(conn, host_by_ip: dict, dialects: dict | None,
                 old_rules: set, T: float, pass_no: int, verdicts: dict,
                 locks: dict, table=None) -> int:
    """Re-score locked IPs that a rule NEW since `old_rules` hits. When the
    re-scored lock is stronger and names the same place (within METRO_KM),
    the lock takes the higher p and keeps everything else: class,
    generation and place are the evidence that qualified it and what it
    teaches (an upgraded disk lock still supports the very rule that raised
    it). Otherwise the old lock stands. Returns how many locks were
    upgraded."""
    new_rules = rule_set(dialects) - old_rules
    if not config.LOCK_UPGRADE or not new_rules:
        return 0
    ops = {op for op, _t, _c in new_rules}
    up = 0
    for ip, old in locks.items():
        host = host_by_ip.get(ip)
        if not host or old["class"] == "dialect_rule" \
                or registered_domain(host) not in ops \
                or not (_rule_hits(dialects, host) & new_rules):
            continue
        cands = gather(conn, ip, host, dialects)
        disk = node_disk(conn, ip)
        v = scoring.fuse(cands, disk=disk)
        L, _why = lock_decide(conn, v, cands, disk, host, T, pass_no)
        # the rule itself must carry the new lock: a vetoed rule for another
        # place still lends its country booster to the old verdict
        if L is None or L["class"] != "dialect_rule" or L["p"] <= old["p"] \
                or haversine_km((L["lat"], L["lon"]),
                                (old["lat"], old["lon"])) > config.METRO_KM:
            continue
        old["detail"] = (f"{old['detail']} [p {old['p']:.2f} -> {L['p']:.2f}: "
                         f"{L['class']} {L['token']}, pass {pass_no}]")
        old["p"] = L["p"]
        if ip in verdicts:
            verdicts[ip] = {**verdicts[ip], "p": L["p"]}
        if table is not None:
            table.scored(ip, pass_no, T, cands, v, disk, old, [], kind="upgrade")
        up += 1
    _log(f"    pass {pass_no}: {up:,} locks raised by new dialect rules")
    return up


def anchor_map(locks: dict) -> dict:
    """Gen-0 locks in the shape v1's neighbor_pass expects
    {ip: (city_key, city, cc)}. Gen-1 rows never anchor."""
    return {ip: ((norm(L["city"]), L["country"]), L["city"], L["country"])
            for ip, L in locks.items() if L["generation"] == 0}


def inherit_pass(conn, host_by_ip: dict, dialects: dict | None,
                 verdicts: dict, locks: dict, T: float,
                 pass_no: int, table=None,
                 dst_ips: set | None = None) -> tuple[int, int]:
    """G=1: offer each unlocked IP adjacent to exactly ONE distinct gen-0
    anchor city (within the measured delta budget) that city as a weak
    candidate; lock as generation 1 only when the fused verdict AGREES with
    the inherited city, clears T, and sits inside the hop's own disk.
    Returns (new gen-1 locks, ambiguity flags). `table` records what the
    graph offered every adjacent IP and how each attempt ended."""
    anchors = anchor_map(locks)
    neigh = neighbor_pass(conn, anchors, dst_ips=dst_ips)
    new = ambiguous = 0
    flags = []
    for ip, info in neigh.items():
        if table is not None:
            table.neighbors(ip, info["n_cities_any"], len(info["cities"]))
        if ip in locks:
            continue
        if info["n_cities_any"] >= 2:
            ambiguous += 1
            flags.append((info["n_cities_any"], ip))
            continue
        if len(info["cities"]) != 1:
            continue
        (city, cc, delta, n_obs), = info["cities"].values()
        coord = city_coords(conn, city, cc)
        ncand = signals.neighbor_candidate(
            city, cc, coord[0] if coord else None,
            coord[1] if coord else None, delta, n_obs)
        host = host_by_ip.get(ip)
        cands = gather(conn, ip, host, dialects) + [ncand]
        disk = node_disk(conn, ip)
        v = scoring.fuse(cands, disk=disk)
        if v["located"]:
            verdicts[ip] = _slim(v)
        L = None
        why = None
        # a G=1 lock is as likely as its measured gate set, not as its 0.45
        # candidate (DEEP_ANALYSIS §3.1); unlocked IPs keep the fused p
        p_lock = max(v.get("probability", 0.0), config.NEIGHBOR_LOCK_P)
        if disk is None:
            why = "no-disk"
        elif not v["located"] or not v.get("city"):
            why = "not-located"
        elif not city_match(v["city"], city):
            why = "disagrees"
        elif p_lock < T:
            why = "below-T"
        else:
            vc = ((v["lat"], v["lon"]) if v.get("lat") is not None
                  else city_coords(conn, v["city"], v["country"]))
            if not _in_disk(vc, disk):
                why = "outside-disk"
            else:
                L = {"pass": pass_no, "generation": 1, "class": "neighbor",
                     "city": v["city"], "country": v["country"],
                     "lat": vc[0], "lon": vc[1], "p": p_lock,
                     "sources": v.get("sources", ()), "token": "",
                     "detail": f"G=1 from gen-0 anchor {city} "
                               f"Δ{delta:.2f} ms × {n_obs}"}
        if table is not None:
            table.inherited(ip, city, cc, delta, n_obs,
                            "locked" if L else why)
            table.scored(ip, pass_no, T, cands, v, disk, L,
                         [] if L else [why], kind="inherit")
        if L is None:
            continue
        verdicts[ip] = {**verdicts.get(ip, _slim(v)), "p": p_lock}
        locks[ip] = L
        new += 1
    if flags:
        conn.executemany(
            "UPDATE node SET distinct_anchor_cities=? WHERE ip=?", flags)
        conn.commit()
    _log(f"    pass {pass_no}: +{new:,} inherited (G=1), "
         f"{ambiguous:,} ambiguity flags")
    return new, ambiguous


def t_for(pass_no: int) -> float:
    sched = config.T_SCHEDULE
    return sched[min(pass_no - 1, len(sched) - 1)]


def run_passes(conn, ips, host_by_ip: dict, run_id: str,
               table=None, dst_ips: set | None = None
               ) -> tuple[dict, dict, list]:
    """The whole lock loop: pass 1 (class+disk, stored dialects active if
    the DB has any) -> mine dialects from gen-0 locks -> passes 2..N with
    the grown lexicon + G=1 inheritance, until new locks flatten. Returns
    (locks, verdicts, per-pass snapshots). `table` is the decision table
    recorder (decision.DecisionTable) or None."""
    ips = sorted(ips)
    locks: dict = {}
    verdicts: dict = {}
    snapshots: list[dict] = []
    dialects = dialect.load(conn)
    if dialects:
        n_rules = sum(len(v) for v in dialects.values())
        _log(f"    dialects loaded: {n_rules:,} rules / "
             f"{len(dialects):,} operators")

    new = score_ips(conn, ips, host_by_ip, dialects, t_for(1), 1,
                    verdicts, locks, table=table)
    snapshots.append(_snapshot(1, t_for(1), new, 0, locks))

    mined = dialect.mine(conn, locks, host_by_ip, run_id)
    _log(f"    dialects mined from gen-0 locks: {mined['stored']:,} rules "
         f"({mined['candidates']:,} candidates)")

    for pass_no in range(2, config.MAX_PASSES + 1):
        old_rules = rule_set(dialects)
        dialects = dialect.load(conn)
        T = t_for(pass_no)
        # only hops a new fact can move: operators that now have a dialect
        # rule, plus hops whose earlier verdict failed ONLY the old T floor
        prev_T = t_for(pass_no - 1)
        affected = [ip for ip in ips
                    if ip not in locks
                    and ((host_by_ip.get(ip)
                          and registered_domain(host_by_ip[ip]) in dialects)
                         or (T < prev_T and ip in verdicts
                             and T <= verdicts[ip]["p"] < prev_T))]
        new = score_ips(conn, affected, host_by_ip, dialects, T,
                        pass_no, verdicts, locks, log_every=0, table=table)
        # before inheritance, so an upgraded lock anchors in this pass
        upgrade_pass(conn, host_by_ip, dialects, old_rules, T, pass_no,
                     verdicts, locks, table=table)
        n1, _amb = inherit_pass(conn, host_by_ip, dialects, verdicts,
                                locks, T, pass_no, table=table,
                                dst_ips=dst_ips)
        snapshots.append(_snapshot(pass_no, T, new, n1, locks))
        if new + n1 < max(1, int(config.STOP_FRAC * len(locks))):
            break
    return locks, verdicts, snapshots


def _snapshot(pass_no: int, T: float, new0: int, new1: int, locks: dict) -> dict:
    from collections import Counter
    by_class = Counter(L["class"] for L in locks.values())
    return {"pass": pass_no, "T": T, "new_gen0": new0, "new_gen1": new1,
            "locked_total": len(locks),
            "gen0": sum(1 for L in locks.values() if L["generation"] == 0),
            "gen1": sum(1 for L in locks.values() if L["generation"] == 1),
            "by_class": dict(by_class)}
