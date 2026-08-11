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

M4 changed the ACCOUNTING, not the mechanism (audit finding 5 — train==test:
92.1% on anchors vs 48.2% clean, and every small operator's stored accuracy
was 100% resubstitution):

  * anchors come from the TRUTH DB, epoch-tagged. Mining on epoch T and
    validating on epoch T+Δ gives every stored rule a real HOLDOUT accuracy
    (holdout_accuracy/holdout_samples columns; NULL when only one epoch
    exists — reports must then flag the accuracy as resubstitution).
  * every anchor IP a rule was mined on lands in `rule_anchor`, so grading
    can exclude them from rule-bearing combos (the leakage rule in code).
  * anchor iteration is ORDER BY ip — the mined rule set no longer depends
    on SQLite scan order (M6 determinism).
"""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict

from ..core import config
from ..core.candidate import Candidate
from ..hostname import places
from ..hostname.domains import registered_domain
from ..hostname.gazetteer import city_match
from ..store import db as dbm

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
HINT_GRANULARITY = {"metro": "metro", "region": "region", "country": "country"}


def _label_regex(idx: int) -> str:
    """A regex capturing dot-label number `idx` (0 = leftmost) as group `geo`."""
    return r"^(?:[^.]+\.){%d}(?P<geo>[^.]+)" % idx


# ----------------------------------------------------------------------
# anchored training data
# ----------------------------------------------------------------------
def anchored_by_domain(conn, truth_map: dict | None = None,
                       cap_per_domain: int = 400) -> dict:
    """{operator domain: [(ip, hostname, true_city, true_cc), ...]} for
    every host whose true location the given truth epoch knows. These
    anchors are the exam a proposed rule must pass. Capped per domain so
    one giant ISP can't dominate runtime; ORDER BY ip so the cap keeps the
    SAME hosts every run.

    truth_map: {ip: row-with-city/country} from store/truth.load(). The
    legacy ip_location join remains for pre-v1.0 databases (truth_map=None).
    """
    by_dom: dict[str, list] = defaultdict(list)
    if truth_map is None:
        cur = conn.execute(
            "SELECT o.ip AS ip, o.hostname AS h, l.city AS city, l.country AS cc "
            "FROM observation o JOIN ip_location l ON o.ip = l.ip "
            "WHERE o.hostname IS NOT NULL "
            "AND (l.city IS NOT NULL OR l.country IS NOT NULL) "
            "ORDER BY o.ip")
        rows = ((r["ip"], r["h"], r["city"] or "", (r["cc"] or "").upper())
                for r in cur)
    else:
        def _gen():
            cur = conn.execute(
                "SELECT ip, hostname FROM observation "
                "WHERE hostname IS NOT NULL ORDER BY ip")
            for r in cur:
                t = truth_map.get(r["ip"])
                if t is None or not (t["city"] or t["country"]):
                    continue
                yield (r["ip"], r["hostname"], t["city"] or "",
                       (t["country"] or "").upper())
        rows = _gen()
    for ip, host, city, cc in rows:
        lst = by_dom[registered_domain(host)]
        if len(lst) < cap_per_domain:
            lst.append((ip, host, city, cc))
    return by_dom


# ----------------------------------------------------------------------
# validation — the same exam for every proposer
# ----------------------------------------------------------------------
def validate(conn, hosts, regex: str, hint_type: str | None) -> tuple[int, int]:
    """Replay a proposed rule against anchored hosts [(ip, host, city, cc)].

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
    for _ip, host, city, cc in hosts:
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
    for _ip, host, city, cc in hosts:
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
    # deterministic winner among ties: highest score, then lowest label
    # index, then source name
    (idx, source), _ = min(score.items(),
                           key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))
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
def store(conn, domain: str, rule: dict, epoch: str = "",
          anchors=None) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO operator_rule(domain,regex,field,hint_type,"
        "accuracy,samples,created,mined_epoch,holdout_accuracy,"
        "holdout_samples) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (domain, rule["regex"], rule.get("field"), rule.get("hint_type"),
         rule.get("accuracy"), rule.get("samples"),
         time.strftime("%Y-%m-%dT%H:%M:%S"), epoch or None,
         rule.get("holdout_accuracy"), rule.get("holdout_samples")))
    if anchors:
        conn.executemany(
            "INSERT OR REPLACE INTO rule_anchor(domain, ip, epoch) "
            "VALUES (?,?,?)",
            [(domain, ip, epoch or None) for ip in anchors])


def mine(conn, min_hosts: int, min_acc: float, propose=None, verbose=True,
         truth_map: dict | None = None, epoch: str = "",
         holdout_map: dict | None = None, holdout_epoch: str = "") -> dict:
    """Mine + validate + store rules for every operator with enough anchors.

    truth_map/epoch: the mining truth (epoch T). holdout_map/holdout_epoch:
    a SECOND truth epoch — when given, every candidate rule is re-validated
    against it and the stored/kept accuracy is the HOLDOUT number (the
    honest one). propose(domain, samples) — optional external proposer
    (the LLM path); its proposals are validated exactly like the miner's.
    """
    import sys
    by_dom = anchored_by_domain(conn, truth_map)
    hold_by_dom = (anchored_by_domain(conn, holdout_map)
                   if holdout_map is not None else None)
    conn.execute("DELETE FROM rule_anchor")
    domains_seen = stored = 0
    for domain, hosts in sorted(by_dom.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(hosts) < min_hosts:
            continue
        domains_seen += 1
        candidates = []
        if propose is not None:
            samples = [h for _i, h, _c, _cc in hosts[:120]]
            for pr in propose(domain, samples):
                ev, ok = validate(conn, hosts, pr.get("regex", ""), pr.get("hint_type"))
                if ev:
                    candidates.append({**pr, "accuracy": ok / ev, "samples": ev})
        else:
            r = mine_domain(conn, hosts)
            if r:
                candidates.append(r)
        if hold_by_dom is not None:
            for c in candidates:
                hev, hok = validate(conn, hold_by_dom.get(domain, []),
                                    c.get("regex", ""), c.get("hint_type"))
                if hev:
                    c["holdout_accuracy"] = hok / hev
                    c["holdout_samples"] = hev
            # the gate applies to the HOLDOUT accuracy when it exists —
            # resubstitution numbers stop deciding what ships
            candidates = [c for c in candidates
                          if c.get("holdout_samples")
                          and c["holdout_accuracy"] >= min_acc
                          and c["samples"] >= 5]
        else:
            candidates = [c for c in candidates
                          if c["accuracy"] >= min_acc and c["samples"] >= 5]
        if candidates:
            best = max(candidates,
                       key=lambda c: (c.get("holdout_accuracy",
                                            c["accuracy"]), c["samples"]))
            store(conn, domain, best, epoch=epoch,
                  anchors=[ip for ip, _h, _c, _cc in hosts])
            stored += 1
            if verbose:
                acc = best.get("holdout_accuracy")
                tag = (f"holdout={acc:.0%}/{best['holdout_samples']}"
                       if acc is not None else
                       f"resub={best['accuracy']:.0%}")
                print(f"  {domain:<28} {best['hint_type'] or '?':<7} "
                      f"{tag} n={best['samples']}", file=sys.stderr)
    conn.commit()
    dbm.cache(conn, "rules").clear()    # stored rules changed -> reload on use
    return {"domains_considered": domains_seen, "rules_stored": stored,
            "mined_epoch": epoch, "holdout_epoch": holdout_epoch or None}


# ----------------------------------------------------------------------
# application (called by the DNS signal for every hostname)
# ----------------------------------------------------------------------
def _rules_for(conn, domain: str):
    c = dbm.cache(conn, "rules")
    if "map" not in c:                  # load all rules once; mine() resets it
        d = defaultdict(list)
        for r in conn.execute("SELECT domain, regex, hint_type FROM operator_rule"):
            d[r["domain"]].append((r["regex"], r["hint_type"]))
        c["map"] = dict(d)
    return c["map"].get(domain, [])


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
        gran = HINT_GRANULARITY.get(hint_type or "", "")
        for sub in re.findall(r"[a-z]+", (m.group("geo") or "").lower()):
            for c in places.token_candidates(conn, sub):
                if sources and c.source not in sources:
                    continue
                out.append(Candidate(c.city, c.country, c.lat, c.lon,
                                     "operator_rule", w, f"{domain}:{sub}",
                                     token=sub, granularity=gran))
    return out
