"""Dialect rules: "on this operator, this token means this city".

Rules are mined from generation-0 locks: every teaching lock stored in the
database by earlier runs plus this run's (never from IPinfo, never from
inherited or rule-made locks). For each (operator, token) the supporting
locked IPs must

  * number at least DIALECT_MIN_N,
  * agree on one place for at least DIALECT_PURITY of them,
  * pass a holdout: rule mined on every other supporter (sorted by IP) has
    to predict at least DIALECT_MIN_ACC of the rest,
  * and the token must not be part of the operator's naming skeleton
    (present on DIALECT_STRUCT_SHARE of its hostnames).

Agreement is judged by distance (DIALECT_PLACE_KM) when every supporter has
coordinates, otherwise by city name. Mining always re-derives the whole
table from the lock ledger. SEED_RULES are applied on top of the mined
table every time the rules are loaded.
"""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict

from .. import settings
from ..hostname.gazetteer import normalize_name
from ..hostname.operator import registered_domain
from ..hostname.tokens import INTERFACE_PREFIXES, NOISE, geo_tokens
from ..storage import ledger
from .candidate import Candidate
from .geometry import facility_counts, haversine_km

NOT_TEACHABLE = NOISE | INTERFACE_PREFIXES

# Rules known before any mining: (operator, token, city, country, lat, lon).
# Vodafone / Unity Media names its Kassel routers "kas"; the gazetteer reads
# that as Kas, Sudan, and from the Kassel vantage the locks that could teach
# the rule sit behind the very hops that need it.
SEED_RULES = (
    ("unity-media.net", "kas", "Kassel", "DE", 51.3127, 9.4797),
)


def seed_rule_labels() -> list[str]:
    return [f"{op}:{tok} -> {city}, {cc}"
            for op, tok, city, cc, _lat, _lon in SEED_RULES]


def load_rules(conn) -> dict:
    """operator -> token -> rule (dict), with SEED_RULES applied last."""
    rules: dict = defaultdict(dict)
    for r in conn.execute(
            "SELECT operator, token, city, country, lat, lon, n, "
            "holdout_accuracy FROM dialect_rule"):
        rules[r["operator"]][r["token"]] = dict(r)
    rules = dict(rules)
    for op, tok, city, cc, lat, lon in SEED_RULES:
        rules.setdefault(op, {})[tok] = {
            "operator": op, "token": tok, "city": city, "country": cc,
            "lat": lat, "lon": lon, "n": 0, "holdout_accuracy": None,
            "frozen": True,
            "detail": f"{op}:{tok} (frozen seed, 17 Aug campaign)"}
    return rules


def rule_candidates(rules: dict, hostname: str | None) -> list[Candidate]:
    """One candidate per rule of the hostname's operator that it matches."""
    if not hostname or not rules:
        return []
    operator_rules = rules.get(registered_domain(hostname))
    if not operator_rules:
        return []
    out = []
    for token in sorted(geo_tokens(hostname).tokens & set(operator_rules)):
        r = operator_rules[token]
        detail = r.get("detail") or (
            f"{r['operator']}:{token} (n={r['n']}, "
            f"holdout {r['holdout_accuracy']:.0%})"
            if r["holdout_accuracy"] is not None
            else f"{r['operator']}:{token} (n={r['n']})")
        out.append(Candidate(
            r["city"], (r["country"] or "").upper(), r["lat"], r["lon"],
            "dialect_rule", settings.DIALECT_WEIGHT, detail,
            token=token, granularity="city"))
    return out


def matched_rules(rules: dict | None, hostname: str | None) -> set:
    """(operator, token, city) of every rule the hostname matches."""
    if not hostname or not rules:
        return set()
    operator = registered_domain(hostname)
    operator_rules = rules.get(operator)
    if not operator_rules:
        return set()
    hits = geo_tokens(hostname).tokens & set(operator_rules)
    return {(operator, t, normalize_name(operator_rules[t]["city"] or ""))
            for t in hits}


def rule_keys(rules: dict | None) -> set:
    """Every rule as (operator, token, city)."""
    return {(op, t, normalize_name(r["city"] or ""))
            for op, by_token in (rules or {}).items()
            for t, r in by_token.items()}


def teaching_tokens(hostname: str, operator: str) -> set[str]:
    """Tokens of a locked hostname that may become a rule: alphabetic, long
    enough, not noise, not part of the operator's own domain name."""
    domain_words = set(re.findall(r"[a-z]+", operator))
    return {t for t in geo_tokens(hostname).tokens
            if t.isalpha() and len(t) >= settings.DIALECT_TOKEN_MIN_LEN
            and t not in NOT_TEACHABLE and t not in domain_words}


def mine_rules(conn, run_locks: dict, host_by_ip: dict, run_id: str) -> dict:
    """Re-derive the dialect_rule table from every stored teaching lock plus
    this run's generation-0 locks. Returns counts."""
    teachers = ledger.teaching_locks(conn)
    for ip, lock in run_locks.items():
        if lock.generation == 0 and lock.lock_class != "dialect_rule":
            teachers[ip] = (lock.city, lock.country, lock.lat, lock.lon)

    def hostname_of(ip):
        host = host_by_ip.get(ip)
        if host:
            return host
        row = conn.execute("SELECT hostname FROM observation WHERE ip=?",
                           (ip,)).fetchone()
        return row["hostname"] if row else None

    support: dict = defaultdict(dict)   # (operator, token) -> {ip: place}
    for ip in sorted(teachers):
        host = hostname_of(ip)
        if not host:
            continue
        operator = registered_domain(host)
        for token in teaching_tokens(host, operator):
            support[(operator, token)][ip] = teachers[ip]

    multi_probe = ({r["ip"] for r in conn.execute(
        "SELECT ip FROM node WHERE n_probes >= 2")} if support else set())
    skeleton = skeleton_tokens(conn, host_by_ip, support)
    buildings = facility_counts(conn)

    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    rows = []
    n_candidates = 0
    for (operator, token), supporters in sorted(support.items()):
        if len(supporters) < settings.DIALECT_MIN_N:
            continue
        n_candidates += 1
        if (operator, token) in skeleton:
            continue
        ips = sorted(supporters)
        by_place = (settings.DIALECT_PLACE_KM
                    and all(supporters[ip][2] is not None for ip in ips))
        build_rule = _rule_by_place if by_place else _rule_by_name
        row = build_rule(operator, token, supporters, ips, multi_probe, buildings)
        if row:
            rows.append((*row, run_id, now))

    conn.execute("DELETE FROM dialect_rule")
    conn.executemany(
        "INSERT INTO dialect_rule(operator,token,city,country,lat,lon,n,"
        "n_probes,purity,holdout_accuracy,holdout_n,mined_run,created) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    return {"teach_locks": len(teachers), "candidates": n_candidates,
            "stored": len(rows)}


def _median(values: list):
    values = sorted(values)
    return values[len(values) // 2] if values else None


def _rule_by_name(operator, token, supporters, ips, multi_probe, _buildings):
    """The rule row when supporters agree by (city name, country), or None."""
    def place(ip):
        city, cc = supporters[ip][0], supporters[ip][1]
        return normalize_name(city), (cc or "").upper()

    (top_place, top_n), = Counter(place(ip) for ip in ips).most_common(1)
    purity = top_n / len(ips)
    if purity < settings.DIALECT_PURITY:
        return None
    train, holdout = ips[0::2], ips[1::2]
    train_places = Counter(place(ip) for ip in train)
    if not train_places:
        return None
    (mined_place, _n), = train_places.most_common(1)
    correct = sum(1 for ip in holdout if place(ip) == mined_place)
    if (len(holdout) < settings.DIALECT_MIN_HOLDOUT
            or correct / len(holdout) < settings.DIALECT_MIN_ACC
            or mined_place != top_place):
        return None
    members = [supporters[ip] for ip in ips if place(ip) == top_place]
    city = Counter(m[0] for m in members).most_common(1)[0][0]
    return (operator, token, city, top_place[1] or None,
            _median([m[2] for m in members if m[2] is not None]),
            _median([m[3] for m in members if m[3] is not None]),
            len(ips), sum(1 for ip in ips if ip in multi_probe),
            round(purity, 4), round(correct / len(holdout), 4), len(holdout))


def _densest_point(points: Counter):
    """The point with the most supporters within DIALECT_PLACE_KM of it,
    and that number. Locks share city coordinates, so points are few."""
    best_mass, best_point = -1, None
    for a in points:
        mass = sum(n for b, n in points.items()
                   if haversine_km(a, b) <= settings.DIALECT_PLACE_KM)
        if mass > best_mass:
            best_mass, best_point = mass, a
    return best_point, best_mass


def _rule_by_place(operator, token, supporters, ips, multi_probe, buildings):
    """The rule row when supporters agree by distance, or None."""
    radius = settings.DIALECT_PLACE_KM

    def point(ip):
        return supporters[ip][2], supporters[ip][3]

    center, mass = _densest_point(Counter(point(ip) for ip in ips))
    if mass / len(ips) < settings.DIALECT_PURITY:
        return None
    train, holdout = ips[0::2], ips[1::2]
    train_center, _mass = _densest_point(Counter(point(ip) for ip in train))
    if train_center is None or len(holdout) < settings.DIALECT_MIN_HOLDOUT:
        return None
    correct = sum(1 for ip in holdout
                  if haversine_km(point(ip), train_center) <= radius)
    if (correct / len(holdout) < settings.DIALECT_MIN_ACC
            or haversine_km(train_center, center) > radius):
        return None
    members = [supporters[ip] for ip in ips
               if haversine_km(point(ip), center) <= radius]
    names = Counter((m[0], (m[1] or "").upper()) for m in members)
    # name the place after the member city with the most PeeringDB buildings
    (city, cc), _n = max(names.items(), key=lambda kv: (
        buildings.get((normalize_name(kv[0][0]), kv[0][1]), 0), kv[1]))
    return (operator, token, city, cc or None,
            _median([m[2] for m in members]), _median([m[3] for m in members]),
            len(ips), sum(1 for ip in ips if ip in multi_probe),
            round(mass / len(ips), 4), round(correct / len(holdout), 4),
            len(holdout))


def skeleton_tokens(conn, host_by_ip: dict, support: dict) -> set:
    """(operator, token) pairs whose token sits on at least
    DIALECT_STRUCT_SHARE of the operator's known hostnames."""
    if not settings.DIALECT_STRUCT_SHARE:
        return set()
    keys = {k for k, s in support.items() if len(s) >= settings.DIALECT_MIN_N}
    operators = {op for op, _t in keys}
    if not operators:
        return set()
    hostnames = {r["hostname"] for r in conn.execute(
        "SELECT hostname FROM observation WHERE hostname IS NOT NULL")}
    hostnames.update(h for h in host_by_ip.values() if h)
    per_operator, per_token = Counter(), Counter()
    for host in hostnames:
        operator = registered_domain(host)
        if operator not in operators:
            continue
        per_operator[operator] += 1
        for token in geo_tokens(host).tokens:
            if (operator, token) in keys:
                per_token[(operator, token)] += 1
    return {(op, t) for (op, t) in keys
            if per_operator[op] >= settings.DIALECT_STRUCT_MIN_HOSTS
            and per_token[(op, t)] / per_operator[op] >= settings.DIALECT_STRUCT_SHARE}


def top_rules(conn, limit: int = 12) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT operator, token, city, country, n, purity, "
        "holdout_accuracy, holdout_n FROM dialect_rule "
        "ORDER BY n DESC LIMIT ?", (limit,))]
