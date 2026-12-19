"""Hostname-derived helpers of `buildings place`: the AS a hostname belongs
to, operators' own PoP codes, the owner-domain guard and table, and the
PoP-code sibling experiment.

rDNS AS
    (i)  explicit: the registered domain is "as<digits>.<tld>"
         (ae5.iar1.de-fra1.as14061.net -> AS14061). An "as<digits>" label
         elsewhere in the name is not used: "peer-as39835.pr02.fra4.tfbnw.net"
         names the peer, not the router's owner.
    (ii) learned: the registered domain -> the BGP origin that at least
         PLACE_DOMAIN_AS_MIN_SHARE of the run's hop IPs under that domain
         have (at least PLACE_DOMAIN_AS_MIN_N of them). Learned from the run
         itself and written to domain_as.csv; nothing is curated.
PoP code
    the first token of a hostname whose letters are an IATA metro / airport
    code followed by a number ("fra05" -> fra5, "fra-01" -> fra1): how
    operators number their own sites.
"""
from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict

from .. import settings
from ..hostname.operator import registered_domain
from . import lexicon

EXPLICIT_AS = re.compile(r"as(\d{1,10})")


def explicit_asn(hostname: str):
    """AS number of an "as<digits>.<tld>" registered domain, else None."""
    if not hostname or "." not in hostname:
        return None
    label = registered_domain(hostname).split(".")[0]
    m = EXPLICIT_AS.fullmatch(label)
    return int(m.group(1)) if m and int(m.group(1)) > 0 else None


def learn_domain_as(counts: dict, min_n: int, min_share: float) -> dict:
    """{domain: (asn, n, share)} for domains with a dominant origin."""
    out = {}
    for domain, c in counts.items():
        n = sum(c.values())
        if n < min_n or not domain:
            continue
        asn, k = c.most_common(1)[0]
        if k / n >= min_share:
            out[domain] = (asn, n, round(k / n, 4))
    return out


def write_domain_as(path, table: dict, counts: dict) -> int:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["domain", "asn", "hop_ips_with_origin", "share", "distinct_origins"])
        for domain, (asn, n, share) in sorted(table.items(), key=lambda kv: -kv[1][1]):
            w.writerow([domain, asn, n, share, len(counts[domain])])
    return len(table)


class PopCodes:
    """Which letter groups can be a PoP code near a claim: IATA metro and
    airport codes, and the 4-letter CLLI city heads of 6-letter tokens
    (tokyjp05), whose place lies within PLACE_POP_KM of the city claim.
    Router role words that happen to be airport codes elsewhere ("agr",
    "ccr", "cpe", "nas") are thereby not PoP codes."""

    def __init__(self):
        from ..hostname.gazetteer import _read_airports
        from ..ingest import place_tables
        self.three = defaultdict(list)
        for code, _, lat, lon in _read_airports()[2]:
            self.three[code].append((lat, lon))
        for code, m in place_tables.metro_codes().items():
            self.three[code].append((m["lat"], m["lon"]))
        self.clli = {k: (v["lat"], v["lon"]) for k, v in place_tables.clli_cities().items()}
        self.km = settings.PLACE_POP_KM

    def near(self, letters: str, lat, lon) -> bool:
        from ..pipeline.geometry import haversine_km
        if lat is None:
            return False
        if len(letters) == 3:
            pts = self.three.get(letters, ())
        elif len(letters) == 6:
            p = self.clli.get(letters[:4])
            pts = (p,) if p else ()
        else:
            return False
        return any(abs(a - lat) < 3 and haversine_km((lat, lon), (a, b)) <= self.km
                   for a, b in pts)


def pop_code(hostname: str, codes: "PopCodes", lat, lon) -> str:
    """The operator's own PoP code in a hostname ('' if none): the first
    letters+number token whose letters are a code of a place near the claim
    ("fra05" -> fra5, "fra-01" -> fra1, "tokyjp05" -> tokyjp5)."""
    for label in hostname.lower().split("."):
        parts = re.split(r"[-_]", label)
        for i, part in enumerate(parts):
            for m in lexicon.PIECE.finditer(part):
                letters, digits = m.group(1), m.group(2)
                if len(letters) not in (3, 6):
                    continue
                num = None
                if digits and len(digits) <= 3:
                    num = int(digits)
                elif (not digits and m.end() == len(part) and i + 1 < len(parts)
                        and parts[i + 1].isdigit() and len(parts[i + 1]) <= 3):
                    num = int(parts[i + 1])
                if num is not None and codes.near(letters, lat, lon):
                    return f"{letters}{num}"
    return ""


def owner_pop_counts(rows) -> dict:
    """(domain, cc, city_key) -> Counter of PoP codes among its hostnames."""
    out = defaultdict(Counter)
    for x in rows:
        if x["r"]["hostname"]:
            out[x["dom_city"]][x["pop"] or ""] += 1
    return out


def owner_table(placer, rows, final, pops: dict, path) -> list[dict]:
    """Per (domain, city) where an owner-domain hit occurred: how many of the
    operator's hop IPs in the city it would put into one owned building."""
    g = placer.group
    agg = defaultdict(lambda: {"hits": 0, "applied": 0, "to_one": 0, "guarded": 0,
                               "buildings": Counter()})
    for x, f in zip(rows, final):
        if not x.get("owner_hit"):
            continue
        a = agg[x["dom_city"]]
        a["hits"] += 1
        if x.get("owner_guarded"):
            a["guarded"] += 1
        if f["kind"] == "owner-domain":
            a["applied"] += 1
            if len(f["groups"]) == 1:
                a["to_one"] += 1
                a["buildings"][placer.by_id[sorted(f["final"])[0]].name] += 1
    out = []
    for (domain, cc, city), a in agg.items():
        c = pops[(domain, cc, city)]
        n = sum(c.values())
        named = sorted(k for k in c if k)
        top = a["buildings"].most_common(1)
        out.append({"domain": domain, "cc": cc, "city_key": city, "hostnames_in_city": n,
                    "pop_codes": " ".join(named[:20]), "n_pop_codes": len(named),
                    "owner_domain_hits": a["hits"], "guarded_multi_pop": a["guarded"],
                    "applied": a["applied"], "collapsed_to_one_building": a["to_one"],
                    "share_of_city_hostnames_in_that_building":
                        round(top[0][1] / n, 4) if top and n else 0,
                    "building": top[0][0] if top else ""})
    out.sort(key=lambda r: -r["owner_domain_hits"])
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(out[0]) if out else ["domain"])
        w.writeheader()
        w.writerows(out)
    return out


def siblings(placer, rows, final) -> dict:
    """PoP-code sibling experiment. Labels: IPs placed in ONE building by a
    building token (code / code+op / site-num / name) or by a one-building
    exchange LAN. A (domain, city, PoP code) group agrees when it has at
    least PLACE_SIB_MIN_LABELS labels, all on one building. Leave-one-out:
    each label predicted from the others of its group when those agree."""
    g = placer.group
    labels = {}
    for i, (x, f) in enumerate(zip(rows, final)):
        if not x["pop"]:
            continue
        if f["kind"] in lexicon.TOKEN_KINDS and len(f["groups"]) == 1:
            labels[i] = next(iter(f["groups"]))
        elif x["c"]["via"] == "ixp" and len({g(f"pdb:{b}") for b in x["c"]["buildings"]}) == 1:
            labels[i] = g(f"pdb:{next(iter(x['c']['buildings']))}")
    groups = defaultdict(list)
    for i, x in enumerate(rows):
        if x["pop"]:
            groups[(x["dom_city"], x["pop"])].append(i)
    loo_k = loo_n = 0
    agree_groups = disagree_groups = labelled_groups = 0
    propagate = {}
    for key, members in groups.items():
        lab = [labels[i] for i in members if i in labels]
        if not lab:
            continue
        labelled_groups += 1
        for j, i in enumerate(m for m in members if m in labels):
            others = lab[:j] + lab[j + 1:]
            if others and len(set(others)) == 1:
                loo_n += 1
                loo_k += others[0] == labels[i]
        if len(lab) >= settings.PLACE_SIB_MIN_LABELS:
            if len(set(lab)) == 1:
                agree_groups += 1
                for i in members:
                    if i not in labels:
                        propagate[i] = lab[0]
            else:
                disagree_groups += 1
    from .checks import rate
    return {"groups_with_pop_code": len(groups),
            "ips_with_pop_code": sum(len(m) for m in groups.values()),
            "labelled_ips": len(labels), "labelled_groups": labelled_groups,
            "groups_min_labels_agree": agree_groups,
            "groups_min_labels_disagree": disagree_groups,
            "leave_one_out": rate(loo_k, loo_n),
            "ips_offered_a_sibling_building": len(propagate),
            "propagate": propagate}
