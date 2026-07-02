"""Per-operator naming rules: mine -> validate -> store -> apply.

A rule is one line of learned knowledge about one operator:

    "In hostnames under level3.net, label 2 carries the geo hint,
     and the hint is a city name."   (regex + hint_type + accuracy)

Why bother, when the generic decoders already read tokens? Two reasons:
  * CONFIDENCE — a validated rule fires at weight 0.85, far above a bare
    city-word match (0.55). It promotes answers into the trusted tier.
  * DISAMBIGUATION — the rule pins the hint TYPE. Telstra's "tas" means the
    state Tasmania; without the rule, the IATA table also reads it as the
    Tashkent airport. The rule makes the right reading win.

Where rules come from — either proposer, SAME validation:
  * the algorithmic miner (mine_domain below): counts, per label position and
    hint type, how often decoding that label reproduces the operator's
    anchored hosts (hosts whose true location we know from IPinfo/IXP).
  * an LLM (learn/llm.py): reads a sample of the operator's hostnames and
    proposes regex+type directly.
Every proposal is then replayed against the anchored hosts, and only rules
whose accuracy clears the threshold are stored. The model proposes; the data
decides.
"""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict

from .. import config
from ..candidate import Candidate
from ..hostname import places
from ..hostname.domains import registered_domain
from ..hostname.gazetteer import city_match

# hint type (what the LLM/miner talks about) <-> candidate sources (what the
# decoders emit). A rule saying "iata" accepts dns_airport candidates, etc.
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


def _label_regex(idx: int) -> str:
    """A regex capturing dot-label number `idx` (0 = leftmost) as group `geo`."""
    return r"^(?:[^.]+\.){%d}(?P<geo>[^.]+)" % idx


# ----------------------------------------------------------------------
# anchored training data
# ----------------------------------------------------------------------
def anchored_by_domain(conn, cap_per_domain: int = 400) -> dict:
    """{operator domain: [(hostname, true_city, true_cc), ...]} for every host
    whose location IPinfo knows. These anchors are the exam a proposed rule
    must pass. Capped per domain so one giant ISP can't dominate runtime."""
    by_dom: dict[str, list] = defaultdict(list)
    cur = conn.execute(
        "SELECT o.hostname AS h, l.city AS city, l.country AS cc "
        "FROM observation o JOIN ip_location l ON o.ip = l.ip "
        "WHERE o.hostname IS NOT NULL AND (l.city IS NOT NULL OR l.country IS NOT NULL)")
    for r in cur:
        d = registered_domain(r["h"])
        lst = by_dom[d]
        if len(lst) < cap_per_domain:
            lst.append((r["h"], r["city"] or "", (r["cc"] or "").upper()))
    return by_dom


# ----------------------------------------------------------------------
# validation — the same exam for every proposer
# ----------------------------------------------------------------------
def validate(conn, hosts, regex: str, hint_type: str | None) -> tuple[int, int]:
    """Replay a proposed rule against the operator's anchored hosts.

    For each host: apply the regex, decode what the `geo` group captured
    (restricted to the claimed hint type, if any), and count it correct when
    the decoded place matches the anchor. Returns (evaluated, correct).
    """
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
            for c in places.token_candidates(conn, sub):
                if sources and c.source not in sources:
                    continue
                if city_match(c.city, city) or (c.country and cc and c.country == cc and not c.city):
                    hit = True
                    break
            if hit:
                break
        ok += hit
    return ev, ok


# ----------------------------------------------------------------------
# the algorithmic miner (no LLM needed)
# ----------------------------------------------------------------------
def mine_domain(conn, hosts) -> dict | None:
    """Try every (label position x hint type) and keep the one that best
    reproduces this operator's anchors. Score: matching the anchor's CITY is
    worth 2, matching only the country 1. Returns a rule dict or None."""
    score: Counter = Counter()
    for host, city, cc in hosts:
        labels = host.lower().split(".")
        for idx, label in enumerate(labels[:-1]):     # never the TLD label
            for sub in re.findall(r"[a-z]+", label):
                for c in places.token_candidates(conn, sub):
                    if city_match(c.city, city):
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
    """Mine + validate + store rules for every operator with enough anchors.

    propose(domain, samples) — optional external proposer (the LLM path); it
    returns candidate rule dicts which are validated exactly like the miner's
    own. min_hosts: anchored hosts an operator needs to be worth mining.
    min_acc: validated accuracy a rule needs to be stored.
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
    _RULE_CACHE = None                  # stored rules changed -> reload on use
    return {"domains_considered": domains_seen, "rules_stored": stored}


# ----------------------------------------------------------------------
# application (called by the DNS signal for every hostname)
# ----------------------------------------------------------------------
_RULE_CACHE: dict | None = None


def _rules_for(conn, domain: str):
    global _RULE_CACHE
    if _RULE_CACHE is None:             # load all rules once; mine() resets it
        d = defaultdict(list)
        for r in conn.execute("SELECT domain, regex, hint_type FROM operator_rule"):
            d[r["domain"]].append((r["regex"], r["hint_type"]))
        _RULE_CACHE = d
    return _RULE_CACHE.get(domain, [])


def apply(conn, hostname: str) -> list:
    """High-confidence candidates from this operator's learned rule(s) —
    empty when we have no rule for the hostname's domain."""
    domain = registered_domain(hostname)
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
            for c in places.token_candidates(conn, sub):
                if sources and c.source not in sources:
                    continue
                out.append(Candidate(c.city, c.country, c.lat, c.lon,
                                     "operator_rule", w, f"{domain}:{sub}"))
    return out
