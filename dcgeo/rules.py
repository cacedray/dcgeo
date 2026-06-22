"""Per-operator naming-convention rules: mine, validate, store, apply.

A rule says: "for hostnames in domain D, the geographic hint lives in this
captured group and is of this type." Rules come from either the algorithmic
miner (here) or the LLM proposer (llm.py). **Both are validated the same way** --
applied to the operator's hosts that have a confident anchor (IPinfo/IXP) and
kept only if they reproduce the anchor often enough. The LLM proposes; the data
decides.

A learned rule fires at high confidence in the DNS signal and, crucially, can
*disambiguate*: a Telstra rule that knows field `tas` is an Australian state
suppresses the spurious IATA "Tashkent" reading the generic decoder produces.
"""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict

from . import config, db as dbm, domains, resolve
from .gazetteer import norm

# canonical hint type  <->  the candidate source(s) that realize it
HINT_TO_SOURCES = {
    "clli": {"dns_clli"},
    "iata": {"dns_airport", "dns_airport_other"},
    "metro": {"dns_metro"},
    "region": {"dns_region"},
    "city": {"dns_city"},
    "locode": {"dns_locode"},
    "country": {"dns_country"},
}
SOURCE_TO_HINT = {s: h for h, ss in HINT_TO_SOURCES.items() for s in ss}


def _city_match(a: str, b: str) -> bool:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ta, tb = set(na.split()), set(nb.split())
    return ta <= tb or tb <= ta


def _label_regex(idx: int) -> str:
    """Regex capturing label `idx` (0-based) as named group `geo`."""
    return r"^(?:[^.]+\.){%d}(?P<geo>[^.]+)" % idx


# ----------------------------------------------------------------------
# anchored training data
# ----------------------------------------------------------------------
def anchored_by_domain(conn, cap_per_domain: int = 400) -> dict:
    """{domain: [(hostname, truth_city, truth_cc)]} from hosts IPinfo knows."""
    by_dom: dict[str, list] = defaultdict(list)
    cur = conn.execute(
        "SELECT o.hostname AS h, l.city AS city, l.country AS cc "
        "FROM observation o JOIN ip_location l ON o.ip = l.ip "
        "WHERE o.hostname IS NOT NULL AND (l.city IS NOT NULL OR l.country IS NOT NULL)")
    for r in cur:
        d = domains.registered_domain(r["h"])
        lst = by_dom[d]
        if len(lst) < cap_per_domain:
            lst.append((r["h"], r["city"] or "", (r["cc"] or "").upper()))
    return by_dom


# ----------------------------------------------------------------------
# validation (shared by both proposers)
# ----------------------------------------------------------------------
def validate(conn, hosts, regex: str, hint_type: str | None) -> tuple[int, int]:
    """(evaluated, correct): apply regex, decode the captured field (restricted to
    hint_type if given), count hosts where it reproduces the anchor city/country."""
    try:
        rx = re.compile(regex)
    except re.error:
        return 0, 0
    sources = HINT_TO_SOURCES.get(hint_type) if hint_type else None
    ev = ok = 0
    for host, city, cc in hosts:
        m = rx.search(host)
        if not m or "geo" not in m.groupdict():
            continue
        ev += 1
        hit = False
        for sub in re.findall(r"[a-z]+", (m.group("geo") or "").lower()):
            for c in resolve.token_candidates(conn, sub):
                if sources and c.source not in sources:
                    continue
                if _city_match(c.city, city) or (c.country and cc and c.country == cc and not c.city):
                    hit = True
                    break
            if hit:
                break
        ok += hit
    return ev, ok


# ----------------------------------------------------------------------
# algorithmic miner (no LLM)
# ----------------------------------------------------------------------
def mine_domain(conn, hosts) -> dict | None:
    """Find the label index + hint type whose decoding most reliably reproduces
    the anchors for this operator. Returns a rule dict or None."""
    # tally (label_index, source) by how often it lands on the right place
    score: Counter = Counter()
    for host, city, cc in hosts:
        labels = host.lower().split(".")
        for idx, label in enumerate(labels[:-1]):     # skip the TLD label
            for sub in re.findall(r"[a-z]+", label):
                for c in resolve.token_candidates(conn, sub):
                    if _city_match(c.city, city):
                        score[(idx, c.source)] += 2
                    elif c.country and cc and c.country == cc and not c.city:
                        score[(idx, c.source)] += 1
    if not score:
        return None
    (idx, source), _ = score.most_common(1)[0]
    hint = SOURCE_TO_HINT.get(source)
    regex = _label_regex(idx)
    ev, ok = validate(conn, hosts, regex, hint)
    if ev == 0:
        return None
    return {"regex": regex, "hint_type": hint, "field": idx,
            "accuracy": ok / ev, "samples": ev}


# ----------------------------------------------------------------------
# storage
# ----------------------------------------------------------------------
def store(conn, domain: str, rule: dict) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO operator_rule(domain,regex,field,hint_type,"
        "accuracy,samples,created) VALUES (?,?,?,?,?,?,?)",
        (domain, rule["regex"], rule.get("field"), rule.get("hint_type"),
         rule.get("accuracy"), rule.get("samples"),
         time.strftime("%Y-%m-%dT%H:%M:%S")))


def mine(conn, min_hosts: int, min_acc: float, propose=None, verbose=True) -> dict:
    """Mine + validate + store rules for every qualifying operator.

    `propose(domain, samples)` (optional) returns candidate rule dicts (the LLM
    path); each is validated before storing. Without it, the algorithmic miner
    proposes one rule per domain. Returns summary counts.
    """
    import sys
    by_dom = anchored_by_domain(conn)
    domains_seen = stored = 0
    for domain, hosts in sorted(by_dom.items(), key=lambda kv: -len(kv[1])):
        if len(hosts) < min_hosts:
            continue
        domains_seen += 1
        candidates = []
        if propose is not None:
            samples = [h for h, _, _ in hosts[:120]]
            for pr in propose(domain, samples):
                ev, ok = validate(conn, hosts, pr.get("regex", ""), pr.get("hint_type"))
                if ev:
                    candidates.append({**pr, "accuracy": ok / ev, "samples": ev})
        else:
            r = mine_domain(conn, hosts)
            if r:
                candidates.append(r)
        candidates = [c for c in candidates
                      if c["accuracy"] >= min_acc and c["samples"] >= 5]
        if candidates:
            best = max(candidates, key=lambda c: (c["accuracy"], c["samples"]))
            store(conn, domain, best)
            stored += 1
            if verbose:
                print(f"  {domain:<28} {best['hint_type'] or '?':<7} "
                      f"acc={best['accuracy']:.0%} n={best['samples']}", file=sys.stderr)
    conn.commit()
    global _RULE_CACHE
    _RULE_CACHE = None                  # invalidate the in-memory rule cache
    return {"domains_considered": domains_seen, "rules_stored": stored}


# ----------------------------------------------------------------------
# application (used by the DNS signal)
# ----------------------------------------------------------------------
_RULE_CACHE: dict | None = None


def _rules_for(conn, domain: str):
    global _RULE_CACHE
    if _RULE_CACHE is None:
        d = defaultdict(list)
        for r in conn.execute("SELECT domain, regex, hint_type FROM operator_rule"):
            d[r["domain"]].append((r["regex"], r["hint_type"]))
        _RULE_CACHE = d
    return _RULE_CACHE.get(domain, [])


def apply(conn, hostname: str) -> list:
    """High-confidence candidates from this operator's learned rule(s)."""
    domain = domains.registered_domain(hostname)
    rules = _rules_for(conn, domain)
    if not rules:
        return []
    w = config.PRIORS["operator_rule"]
    out = []
    for regex, hint_type in rules:
        try:
            m = re.compile(regex).search(hostname)
        except re.error:
            continue
        if not m or "geo" not in (m.groupdict() or {}):
            continue
        sources = HINT_TO_SOURCES.get(hint_type) if hint_type else None
        for sub in re.findall(r"[a-z]+", (m.group("geo") or "").lower()):
            for c in resolve.token_candidates(conn, sub):
                if sources and c.source not in sources:
                    continue
                out.append(resolve.Candidate(c.city, c.country, c.lat, c.lon,
                                             "operator_rule", w, f"{domain}:{sub}"))
    return out
