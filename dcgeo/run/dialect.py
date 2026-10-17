"""Dialects: how abbreviations enter the lexicon — from LOCKS, never IPinfo.

A dialect rule says: "on THIS operator, THIS token means THIS city"
(`kas` -> Kassel on unity-media.net). The pre-2.0 engine mined operator
rules from IPinfo anchors before scoring; that teacher is gone. The
teacher is the engine's own generation-0 locks: hops that physics + strong naming pinned
without inheritance. The mining pool spans every run in the DB — a second
Atlas hour, CAIDA, or the home campaign against a DB that already locked
Unity Media's `kas` is how runs teach each other.

Who may teach: gen-0 locks whose class is NOT 'dialect_rule' (a dialect-
taught lock minting support for dialects would be self-confirmation) and
NOT gen-1 (inherited verdicts are output, never input — v1's rule, now
actually enforced). The measured-poison block does NOT gate mining: poison
says the GAZETTEER reading of a token is systematically wrong; a dialect
maps the token to the LOCKED city instead, which is exactly the
abbreviation-relearning this table exists for. The gates below do the
protecting.

Gates (all in config): n >= DIALECT_MIN_N distinct supporting lock IPs,
top-city purity >= DIALECT_PURITY, and holdout-ON-LOCKS: supporters split
deterministically (sorted IPs, alternating), the rule is mined on one half
and must reproduce >= DIALECT_MIN_ACC of the other. No IPinfo anywhere.

Mining is a full deterministic re-derive from the pooled lock ledger
(idempotent — the ledger is the source of truth, the rule table a view).
One exception rides above the table: dialect_frozen's seed rules,
re-applied by every load() — frozen wins, and mine() cannot wipe them.
"""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict

from ..core import config
from ..core.candidate import Candidate
from ..core.text import haversine_km
from ..hostname import tokenize
from ..hostname.domains import registered_domain
from ..hostname.gazetteer import norm
from . import dialect_frozen

_SKIP = tokenize.NOISE | tokenize.INTERFACE_PREFIXES


def load(conn) -> dict:
    """{operator: {token: rule-row-as-dict}} — the whole table, small,
    with dialect_frozen's seed overlaid LAST (frozen wins): mine()'s
    DELETE + re-derive would wipe a seeded row, so the seed lives in code
    and every load() re-applies it."""
    out: dict = defaultdict(dict)
    for r in conn.execute(
            "SELECT operator, token, city, country, lat, lon, n, "
            "holdout_accuracy FROM dialect_rule"):
        out[r["operator"]][r["token"]] = dict(r)
    return dialect_frozen.overlay(dict(out))


def candidates(dialects: dict, hostname: str | None) -> list[Candidate]:
    """The dialect reading of one hostname: high-weight candidates for
    every stored (operator, token) hit. Locks still require the disk."""
    if not hostname or not dialects:
        return []
    rules = dialects.get(registered_domain(hostname))
    if not rules:
        return []
    full, _w, _l = tokenize.geo_tokens(hostname)
    out = []
    for tok in sorted(full & set(rules)):
        r = rules[tok]
        detail = r.get("detail") or (
            f"{r['operator']}:{tok} (n={r['n']}, "
            f"holdout {r['holdout_accuracy']:.0%})"
            if r["holdout_accuracy"] is not None
            else f"{r['operator']}:{tok} (n={r['n']})")
        out.append(Candidate(
            r["city"], (r["country"] or "").upper(), r["lat"], r["lon"],
            "dialect_rule", config.DIALECT_WEIGHT, detail,
            token=tok, granularity="city"))
    return out


def _teach_tokens(hostname: str, operator: str) -> set[str]:
    """Tokens of a locked hostname that may carry a dialect: alpha,
    >= the length floor, not internet noise, not the operator's own name."""
    dom_words = set(re.findall(r"[a-z]+", operator))
    full, _w, _l = tokenize.geo_tokens(hostname)
    return {t for t in full
            if t.isalpha() and len(t) >= config.DIALECT_TOKEN_MIN_LEN
            and t not in _SKIP and t not in dom_words}


def mine(conn, run_locks: dict, host_by_ip: dict, run_id: str) -> dict:
    """Re-derive the dialect table from the pooled gen-0 lock ledger (all
    prior runs) + this run's in-memory gen-0 locks. Returns stats."""
    from ..store import ledger
    teach = ledger.mining_locks(conn)
    for ip, L in run_locks.items():
        if L["generation"] == 0 and L["class"] != "dialect_rule":
            teach[ip] = (L["city"], L["country"], L["lat"], L["lon"])

    # hostnames: this run's resolution first, the corpus for pooled IPs
    def host_of(ip):
        h = host_by_ip.get(ip)
        if h:
            return h
        r = conn.execute("SELECT hostname FROM observation WHERE ip=?",
                         (ip,)).fetchone()
        return r["hostname"] if r else None

    support: dict = defaultdict(dict)     # (op, tok) -> {ip: (city, cc, lat, lon)}
    for ip in sorted(teach):
        host = host_of(ip)
        if not host:
            continue
        op = registered_domain(host)
        for tok in _teach_tokens(host, op):
            support[(op, tok)][ip] = teach[ip]

    multi_probe = {r["ip"] for r in conn.execute(
        "SELECT ip FROM node WHERE n_probes >= 2")} if support else set()
    skeleton = _structural(conn, host_by_ip, support)
    fac = _fac_counts(conn)

    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    rows = []
    n_candidates = 0
    for (op, tok), sup in sorted(support.items()):
        if len(sup) < config.DIALECT_MIN_N:
            continue
        n_candidates += 1
        if (op, tok) in skeleton:
            continue
        ips = sorted(sup)
        if config.DIALECT_PLACE_KM and all(sup[ip][2] is not None
                                           for ip in ips):
            row = _place_rule(op, tok, sup, ips, multi_probe, fac, run_id, now)
            if row:
                rows.append(row)
            continue
        keys = Counter((norm(sup[ip][0]), (sup[ip][1] or "").upper())
                       for ip in ips)
        (top_key, top_n), = keys.most_common(1)
        purity = top_n / len(ips)
        if purity < config.DIALECT_PURITY:
            continue
        train, hold = ips[0::2], ips[1::2]
        tkeys = Counter((norm(sup[ip][0]), (sup[ip][1] or "").upper())
                        for ip in train)
        if not tkeys:
            continue
        (mined_key, _), = tkeys.most_common(1)
        ok = sum(1 for ip in hold
                 if (norm(sup[ip][0]), (sup[ip][1] or "").upper()) == mined_key)
        if len(hold) < config.DIALECT_MIN_HOLDOUT \
                or ok / len(hold) < config.DIALECT_MIN_ACC \
                or mined_key != top_key:
            continue
        members = [sup[ip] for ip in ips
                   if (norm(sup[ip][0]), (sup[ip][1] or "").upper()) == top_key]
        city = Counter(m[0] for m in members).most_common(1)[0][0]
        lats = sorted(m[2] for m in members if m[2] is not None)
        lons = sorted(m[3] for m in members if m[3] is not None)
        rows.append((
            op, tok, city, top_key[1] or None,
            lats[len(lats) // 2] if lats else None,
            lons[len(lons) // 2] if lons else None,
            len(ips), sum(1 for ip in ips if ip in multi_probe),
            round(purity, 4), round(ok / len(hold), 4), len(hold),
            run_id, now))

    conn.execute("DELETE FROM dialect_rule")
    conn.executemany(
        "INSERT INTO dialect_rule(operator,token,city,country,lat,lon,n,"
        "n_probes,purity,holdout_accuracy,holdout_n,mined_run,created) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    return {"teach_locks": len(teach), "candidates": n_candidates,
            "stored": len(rows)}


def _fac_counts(conn) -> dict:
    from ..run.geometry import _fac_counts as fc
    return fc(conn)


def _top_place(pts: Counter):
    """The coordinate with the most supporters within DIALECT_PLACE_KM, and
    that mass. pts = Counter of (lat, lon) — locks share city coordinates,
    so there are few distinct points per rule."""
    best, bc = -1, None
    for a in pts:
        m = sum(n for b, n in pts.items()
                if haversine_km(a, b) <= config.DIALECT_PLACE_KM)
        if m > best:
            best, bc = m, a
    return bc, best


def _place_rule(op, tok, sup, ips, multi_probe, fac, run_id, now):
    """The rule row for one (op, tok) judged by PLACE, or None. Same gates
    as the name path: n, purity, alternating holdout, holdout = top."""
    R = config.DIALECT_PLACE_KM
    pt = lambda ip: (sup[ip][2], sup[ip][3])      # noqa: E731
    c, mass = _top_place(Counter(pt(ip) for ip in ips))
    if mass / len(ips) < config.DIALECT_PURITY:
        return None
    train, hold = ips[0::2], ips[1::2]
    tc, _ = _top_place(Counter(pt(ip) for ip in train))
    if tc is None or len(hold) < config.DIALECT_MIN_HOLDOUT:
        return None
    ok = sum(1 for ip in hold if haversine_km(pt(ip), tc) <= R)
    if ok / len(hold) < config.DIALECT_MIN_ACC or haversine_km(tc, c) > R:
        return None
    members = [sup[ip] for ip in ips if haversine_km(pt(ip), c) <= R]
    names = Counter((m[0], (m[1] or "").upper()) for m in members)
    # the place is named after its metro: the member name PeeringDB lists
    # most buildings under, then the most common one
    (city, cc), _n = max(names.items(), key=lambda kv: (
        fac.get((norm(kv[0][0]), kv[0][1]), 0), kv[1]))
    lats = sorted(m[2] for m in members)
    lons = sorted(m[3] for m in members)
    return (op, tok, city, cc or None, lats[len(lats) // 2],
            lons[len(lons) // 2], len(ips),
            sum(1 for ip in ips if ip in multi_probe),
            round(mass / len(ips), 4), round(ok / len(hold), 4), len(hold),
            run_id, now)


def _structural(conn, host_by_ip: dict, support: dict) -> set:
    """(op, tok) keys whose token sits on >= DIALECT_STRUCT_SHARE of the
    operator's corpus hostnames — the naming skeleton, not a place."""
    if not config.DIALECT_STRUCT_SHARE:
        return set()
    keys = {k for k, s in support.items() if len(s) >= config.DIALECT_MIN_N}
    ops = {o for o, _t in keys}
    if not ops:
        return set()
    hosts = {r["hostname"] for r in conn.execute(
        "SELECT hostname FROM observation WHERE hostname IS NOT NULL")}
    hosts.update(h for h in host_by_ip.values() if h)
    n_op, n_tok = Counter(), Counter()
    for h in hosts:
        op = registered_domain(h)
        if op not in ops:
            continue
        n_op[op] += 1
        for t in tokenize.geo_tokens(h)[0]:
            if (op, t) in keys:
                n_tok[(op, t)] += 1
    return {(o, t) for (o, t) in keys
            if n_op[o] >= config.DIALECT_STRUCT_MIN_HOSTS
            and n_tok[(o, t)] / n_op[o] >= config.DIALECT_STRUCT_SHARE}


def top(conn, limit: int = 12) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT operator, token, city, country, n, purity, "
        "holdout_accuracy, holdout_n FROM dialect_rule "
        "ORDER BY n DESC LIMIT ?", (limit,))]
