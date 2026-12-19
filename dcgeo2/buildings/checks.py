"""Partial accuracy checks of the building placement.

There is no general building-level truth. Three partial checks:

  hide-recover  IPs the PeeringDB step pins to ONE building through the AS
                (dc_via = asn): forget the AS, let the rDNS match alone pick
                among all near buildings (PeeringDB + OSM) and compare.
                Shows how often an rDNS hit names the building the AS
                listing names. Cannot show anything about IPs whose AS sits
                in several buildings; biased towards small ASes and AS-owned
                buildings. "circular" = the AS's org runs the building
                (owned link or same operator key) - there an own-domain
                hostname and the AS link are one fact seen twice.
  ports         route-server port tags (alice-ixp ports.csv): exchange member
                IPs with the building of their port. Independent of rDNS;
                the DE-CIX "learned" buildings were voted from PeeringDB
                netfac of the site's members, so they are not independent of
                PeeringDB.
  certain       the run's own building ranker (fac_certain = 1): agreement
                only, the ranker uses the same PeeringDB listings.

All rates are agreement rates between two imperfect sources, with a 95 %
Wilson interval.
"""
from __future__ import annotations

import csv
import math
from collections import Counter, defaultdict
from pathlib import Path

from .. import settings
from . import lexicon


def wilson(k: int, n: int, z: float = 1.96) -> tuple:
    """(rate, low, high) of k successes in n; (None, None, None) if n = 0."""
    if n == 0:
        return None, None, None
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(p, 4), round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)


def rate(k, n) -> dict:
    p, lo, hi = wilson(k, n)
    return {"k": k, "n": n, "rate": p, "lo": lo, "hi": hi}


class Tally:
    """k/n counters keyed by slice."""

    def __init__(self):
        self.k, self.n = Counter(), Counter()

    def add(self, key, ok: bool) -> None:
        self.n[key] += 1
        self.k[key] += bool(ok)

    def out(self) -> dict:
        return {"|".join(map(str, key)) if isinstance(key, tuple) else str(key):
                rate(self.k[key], n) for key, n in sorted(self.n.items(), key=str)}


def _chance(n_near: int, n_true: int, n_pick: int) -> float:
    """P(a random pick of n_pick of n_near groups meets n_true given ones)."""
    if n_pick <= 0 or n_near <= 0:
        return 0.0
    if n_pick >= n_near or n_true >= n_near:
        return 1.0
    miss = 1.0
    for i in range(n_pick):
        miss *= (n_near - n_true - i) / (n_near - i)
        if miss <= 0:
            return 1.0
    return 1 - miss


def _used_hits(placer, x):
    """(kind, hits) of the strongest kind used for placement, and
    (kind, hits) of the strongest unused kind (metro-code) or None."""
    used = [h for h in x["hits"] if h.kind in placer.kinds]
    kind, top = lexicon.strongest(used)
    rest = [h for h in x["hits"] if h.kind not in placer.kinds]
    extra = lexicon.strongest(rest) if rest else None
    return kind, top, (extra if extra and extra[1] else None)


def hide_recover(placer, rows) -> dict:
    """rDNS alone vs the single AS-linked building."""
    g = placer.group
    cover, prec, exact = Tally(), Tally(), Tally()
    chance_sum = defaultdict(float)
    examples = defaultdict(list)
    for x in rows:
        c = x["c"]
        if c["bucket"] != "one" or c["via"] != "asn":
            continue
        truth_bid = f"pdb:{next(iter(c['buildings']))}"
        truth = g(truth_bid)
        near_groups = {g(f"pdb:{f}") for f in c["near"]} | {b.group for b in x["osm_near"]}
        kind, top, extra = _used_hits(placer, x)
        half = "calib" if x["calib"] else "holdout"
        ks = placer.as_keys(c["asn"])
        circular = c["links"] != "presence" or placer.by_id[truth_bid].op_key in ks
        circ = "circular" if circular else "independent"
        has_host = bool(x["r"]["hostname"])
        for key in (("all",), (half,), ("all", circ), (half, circ)):
            if has_host:
                cover.add(key + ("with-hostname",), bool(top))
            cover.add(key + ("all-ips",), bool(top))
        if not top and extra:
            # only a kind that is not used for placement (metro-code): its
            # own slices, kept out of the headline ones
            mk, mt = extra
            R = {g(h.bid) for h in mt}
            for s in (("kind", mk), (half, "kind", mk), ("kind+circ", mk, circ),
                      (half, "kind+circ", mk, circ)):
                prec.add(s, truth in R)
                exact.add(s, R == {truth})
                chance_sum[s] += _chance(len(near_groups), 1, len(R))
            continue
        if not top:
            continue
        R = {g(h.bid) for h in top}
        own = "own" if any(h.own for h in top) else "tenant"
        ok, ex = truth in R, R == {truth}
        slices = [("all",), (half,), ("kind", kind), (half, "kind", kind),
                  ("own", own), (half, "own", own), ("kind+own", kind, own),
                  (half, "kind+own", kind, own), ("circ", circ), (half, "circ", circ),
                  ("kind+circ", kind, circ), (half, "kind+circ", kind, circ)]
        if x["focus"]:
            slices += [("city", x["focus"]), ("city+kind", x["focus"], kind)]
        for s in slices:
            prec.add(s, ok)
            exact.add(s, ex)
            chance_sum[s] += _chance(len(near_groups), 1, len(R))
        if len(examples[(kind, ok)]) < 12:
            examples[(kind, ok)].append({
                "ip": x["r"]["ip"], "hostname": x["r"]["hostname"],
                "city": x["r"]["city"], "as_building": placer.by_id[truth_bid].name,
                "rdns": " ; ".join(f"{h.token} -> {placer.by_id[h.bid].name}"
                                   for h in top[:4]),
                "own": own, "circular": circular})
    chance = {"|".join(map(str, s)): round(v / prec.n[s], 4)
              for s, v in chance_sum.items() if prec.n[s]}
    return {"coverage": cover.out(), "contains": prec.out(), "exact": exact.out(),
            "chance_contains": chance,
            "examples": {f"{k}|{'agree' if ok else 'disagree'}": v
                         for (k, ok), v in examples.items()}}


def multiple_consistency(placer, rows) -> dict:
    """On IPs the PeeringDB step leaves with 2+ AS buildings: does the rDNS
    hit fall inside that set, against the chance a random pick would?"""
    g = placer.group
    t = Tally()
    chance_sum = defaultdict(float)
    for x in rows:
        c = x["c"]
        if c["bucket"] != "multiple":
            continue
        kind, top, extra = _used_hits(placer, x)
        slices_all = True
        if not top and extra:
            kind, top = extra
            slices_all = False
        if not top:
            continue
        S = {g(f"pdb:{f}") for f in c["buildings"]}
        R = {g(h.bid) for h in top}
        near = {g(f"pdb:{f}") for f in c["near"]} | {b.group for b in x["osm_near"]}
        half = "calib" if x["calib"] else "holdout"
        slices = (((half, "kind", kind), ("kind", kind)) if not slices_all else
                  (("all",), (half,), (half, "kind", kind), ("kind", kind),
                   ("via", c["via"])) + ((("city", x["focus"]),) if x["focus"] else ()))
        for s in slices:
            t.add(s, bool(S & R))
            chance_sum[s] += _chance(len(near), len(S), len(R))
    return {"inside_as_set": t.out(),
            "chance": {"|".join(map(str, s)): round(v / t.n[s], 4)
                       for s, v in chance_sum.items() if t.n[s]}}


def load_ports(path) -> dict:
    """ip -> (fac_id, fac_how) from the route-server port table."""
    out = {}
    if not path or not Path(path).exists():
        return out
    with open(path, encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if r.get("fac_id"):
                out[r["ip"]] = (int(r["fac_id"]), r.get("fac_how", ""))
    return out


def port_check(placer, rows, final, path) -> dict:
    ports = load_ports(path)
    g = placer.group
    base, new, rd, by_class = Tally(), Tally(), Tally(), Tally()
    examples = []
    n_join = 0
    for x, f in zip(rows, final):
        p = ports.get(x["r"]["ip"])
        if not p or f"pdb:{p[0]}" not in placer.by_id:
            continue
        n_join += 1
        truth = g(f"pdb:{p[0]}")
        how = "learned" if "learned" in p[1] else "label"
        c = x["c"]
        S = {g(f"pdb:{b}") for b in c["buildings"]}
        for key in (("all",), (how,), ("bucket", c["bucket"]), (how, "bucket", c["bucket"])):
            base.add(key + ("contains",), truth in S)
            base.add(key + ("exact",), S == {truth})
        for key in (("all",), (how,), ("class", f["cls"]), (how, "class", f["cls"])):
            new.add(key + ("contains",), truth in f["groups"])
            new.add(key + ("exact",), f["groups"] == {truth})
        by_class.add((f["cls"], f["kind"] or "-", c["via"] or "-"), truth in f["groups"])
        if f["top"]:
            R = {g(h.bid) for h in f["top"]}
            for key in (("all",), (how,), ("kind", f["kind"])):
                rd.add(key + ("contains",), truth in R)
                rd.add(key + ("exact",), R == {truth})
            if len(examples) < 25:
                examples.append({"ip": x["r"]["ip"], "hostname": x["r"]["hostname"],
                                 "port_building": placer.by_id[f"pdb:{p[0]}"].name,
                                 "how": p[1], "class": f["cls"],
                                 "rdns": " ; ".join(f"{h.token} -> {placer.by_id[h.bid].name}"
                                                    for h in f["top"][:3]),
                                 "agree": truth in R})
    return {"source": str(path or ""), "ports_with_building": len(ports),
            "joined_city_ips": n_join, "baseline": base.out(), "new": new.out(),
            "rdns": rd.out(), "by_class_kind_via": by_class.out(),
            "examples": examples}


def certain_check(placer, rows, final) -> dict:
    g = placer.group
    t = Tally()
    for x, f in zip(rows, final):
        r = x["r"]
        if r["fac_certain"] != "1" or not r["fac_top1_id"]:
            continue
        bid = f"pdb:{r['fac_top1_id']}"
        if bid not in placer.by_id:
            continue
        truth = g(bid)
        S = {g(f"pdb:{b}") for b in x["c"]["buildings"]}
        t.add(("baseline", "contains"), truth in S)
        t.add(("new", "contains"), truth in f["groups"])
        t.add(("new", "exact"), f["groups"] == {truth})
        t.add(("class", f["cls"]), truth in f["groups"])
        if f["top"]:
            t.add(("rdns", f["kind"]), truth in {g(h.bid) for h in f["top"]})
    return t.out()


def rdns_as_check(placer, rows, ports_path) -> dict:
    """The AS read from the hostname.

    hide-bgp   holdout IPs pinned to ONE building through the BGP origin:
               hide the origin, take the rDNS AS (explicit, else the domain
               table learned on the calibration half only) and run the AS
               step with it. 'same_asn' = it equals the BGP origin;
               'contains' = its building set holds the pinned building.
    differs    IPs whose rDNS AS (full table) differs from the BGP origin
               (not applied): how the candidate set would change, and which
               of the two sets holds the port-tag / fac_certain building."""
    g = placer.group
    ports = load_ports(ports_path)
    hide = Tally()
    change = Counter()
    vs = Tally()
    examples = []
    for x in rows:
        c = x["c"]
        if (c["bucket"] == "one" and c["via"] == "asn" and not x["calib"]
                and x["r"]["hostname"]):
            rd = x.get("rdns_as_cal")
            hide.add(("coverage",), rd is not None)
            if rd is not None:
                truth = g(f"pdb:{next(iter(c['buildings']))}")
                alt = {g(f"pdb:{b}") for b in placer.cascade.as_part(rd, c["near"])}
                hide.add(("same_asn",), rd == c["asn"])
                hide.add(("contains",), truth in alt)
                hide.add(("exact",), alt == {truth})
                src = "explicit" if rd == x.get("rdns_as") and x.get("rdns_as_src") == "explicit" \
                    else "domain"
                hide.add(("contains", src), truth in alt)
                if rd != c["asn"]:
                    hide.add(("contains", "asn-differs"), truth in alt)
        alt = x.get("alt_set")
        if alt is None:
            continue
        S = {g(f"pdb:{b}") for b in c["buildings"]}
        A = {g(f"pdb:{b}") for b in alt}
        kind = ("alt-empty" if not A else "same" if A == S else
                "base-empty" if not S else "narrower-subset" if A < S else
                "wider-superset" if A > S else "overlap" if A & S else "disjoint")
        change[kind] += 1
        change["total"] += 1
        p = ports.get(x["r"]["ip"])
        truths = []
        if p and f"pdb:{p[0]}" in placer.by_id:
            truths.append(("ports", g(f"pdb:{p[0]}")))
        if x["r"]["fac_certain"] == "1" and f"pdb:{x['r']['fac_top1_id']}" in placer.by_id:
            truths.append(("certain", g(f"pdb:{x['r']['fac_top1_id']}")))
        for name, t in truths:
            vs.add((name, "bgp_set_contains"), t in S)
            vs.add((name, "rdns_as_set_contains"), t in A)
        if len(examples) < 25 and A != S:
            examples.append({"ip": x["r"]["ip"], "hostname": x["r"]["hostname"],
                             "city": x["r"]["city"], "bgp_asn": c["asn"],
                             "rdns_asn": x["rdns_as"], "bgp_set": len(S),
                             "rdns_as_set": len(A), "change": kind})
    return {"hide_bgp": hide.out(), "differs_change": dict(change),
            "differs_vs_truth": vs.out(), "differs_examples": examples,
            "domains_learned": len(placer.domain_as),
            "domains_learned_calibration_half": len(placer.domain_as_cal)}


def run_checks(placer, rows, final, ports_path) -> dict:
    return {"hide_recover": hide_recover(placer, rows),
            "multiple_consistency": multiple_consistency(placer, rows),
            "ports": port_check(placer, rows, final, ports_path),
            "certain": certain_check(placer, rows, final),
            "rdns_as": rdns_as_check(placer, rows, ports_path),
            "siblings": {k: v for k, v in placer.sib.items() if k != "propagate"}}


def confidence_table(acc: dict) -> dict:
    """Measured confidence per evidence class (and rDNS kind):

    as+rdns / rdns   hide-recover 'contains' rate of the rDNS kind on the
                     holdout half (the rDNS set holds the AS-linked building),
                     on the non-circular cases (AS org does not run the
                     building); all cases only when those are too few
    as / as+osm, rdns-vs-as, osm-owner, near
                     port-tag 'contains' rate of the class (and via), when
                     PLACE_CONF_MIN_N tagged IPs exist; else unmeasured.
    The value is the point estimate; the interval is in the basis text."""
    out = {}
    hr = acc["hide_recover"]["contains"]
    rows_by_group = {"token": ("as+token", "token"), "tenant": ("as+tenant-op", "tenant-op"),
                     "metro": ("as+metro", "metro")}
    for kind in lexicon.KINDS:
        if kind == "owner-domain":
            continue
        for key, label in ((f"holdout|kind+circ|{kind}|independent", "independent"),
                           (f"holdout|kind|{kind}", "incl. circular")):
            m = hr.get(key)
            if m and m["n"] >= settings.PLACE_CONF_MIN_N:
                basis = (f"hide-recover holdout {kind} ({label}): {m['k']}/{m['n']} "
                         f"[{m['lo']:.2f}-{m['hi']:.2f}]")
                for cls in rows_by_group[lexicon.GROUP[kind]]:
                    out[(cls, kind)] = (m["rate"], basis)
                break
    m = acc["rdns_as"]["hide_bgp"].get("contains")
    if m and m["n"] >= settings.PLACE_CONF_MIN_N:
        out[("as-from-rdns", "via:")] = out[("as-from-rdns", "via:-")] = (
            m["rate"], f"hide-BGP holdout: rDNS-AS set contains the pinned building "
                       f"{m['k']}/{m['n']} [{m['lo']:.2f}-{m['hi']:.2f}]")
    m = acc["siblings"].get("leave_one_out")
    if m and m["n"] >= settings.PLACE_CONF_MIN_N:
        out[("as+sibling", "via:asn")] = out[("as+sibling", "via:ixp")] = (
            m["rate"], f"sibling leave-one-out {m['k']}/{m['n']} "
                       f"[{m['lo']:.2f}-{m['hi']:.2f}]")
    ports = acc["ports"]["by_class_kind_via"]
    agg = defaultdict(lambda: [0, 0])
    for key, m in ports.items():
        cls, kind, via = key.split("|")
        agg[(cls, via)][0] += m["k"]
        agg[(cls, via)][1] += m["n"]
    for (cls, via), (k, n) in agg.items():
        if cls not in ("as", "as+osm", "osm-owner") and not cls.endswith("-vs-as"):
            continue                      # rDNS classes above; near/none: no buildings
        if n >= settings.PLACE_CONF_MIN_N:
            p, lo, hi = wilson(k, n)
            out[(cls, "via:" + via)] = (p, f"port tags {cls} via {via}: {k}/{n} "
                                            f"[{lo:.2f}-{hi:.2f}]")
    return out


def lookup_confidence(conf: dict, f: dict, x: dict) -> tuple:
    if f["grp"] == "owner" and not f["cls"].endswith("-vs-as"):
        return None, "unmeasured (circular: owner-domain prior)"
    if f["kind"] and not f["cls"].endswith("-vs-as"):
        hit = conf.get((f["cls"], f["kind"]))
    else:
        hit = conf.get((f["cls"], "via:" + (x["c"]["via"] or "-")))
        if f["cls"] == "as-from-rdns":
            hit = conf.get(("as-from-rdns", "via:-"))
    if hit:
        return hit
    return None, "unmeasured"
