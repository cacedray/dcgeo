"""Grading harness v2 primitives (M2, REWRITE_PLAN §4).

Protocol: score everything blind → open truth.db → grade. This module is
the "grade" half: it never creates verdicts, it only compares them, and it
is the ONLY scoring-adjacent code allowed to import store/truth.

What it fixes about the old `_evaluate` (each a measured loss):

  * every verdict grades AT ITS OWN GRANULARITY — region predictions vs
    the truth region (they graded 0% as cities by construction), country
    verdicts vs the truth country (40,075 of them were silently dropped);
  * exact-string AND ≤40 km metro credit side by side (field standard);
  * truth TIERS, never blended — epoch T, epoch T+Δ on frozen predictions,
    and the IXP-LAN tier as the IPinfo-independent check (verdicts whose
    own sources include ixp are excluded there: no self-grading);
  * the BULK-DEFAULT detector: (operator × truth-city) cells holding more
    than BULK_SHARE of an operator's truth are flagged, accuracy reported
    with and without (the Ashburn/tfbnw artifact was 53.9% of confident
    wrongs; 76.0% reported became 85.4% controlled);
  * the LEAKAGE rule in code: rule-mining anchor IPs are excluded from
    rule-bearing combo accuracy (both numbers shown);
  * a PR CURVE over thresholds instead of three hardcoded buckets;
  * per-IP and PER-OCCURRENCE views side by side (occurrences weight by
    node appearances — 61.5% of occurrences have PTR vs 41.6% of IPs);
  * calibration table per evidence combo: claimed mean p vs delivered.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from ..core import config
from ..hostname.domains import registered_domain
from ..hostname.gazetteer import city_match, norm
from ..run.geometry import city_coords
from ..core.text import haversine_km

THRESHOLDS = [round(x * 0.05, 2) for x in range(20)]          # 0.00 .. 0.95


# ----------------------------------------------------------------------
# one verdict vs one truth row
# ----------------------------------------------------------------------
def grade_one(conn, v: dict, t) -> dict | None:
    """Compare a slim verdict with a truth row, at the verdict's own
    granularity. Returns None when the truth can't grade this verdict at
    all (no city/region/country on the needed side)."""
    gran = v.get("granularity") or ("city" if v["city"] else "country")
    cc_ok = bool(v["country"]) and bool(t["country"]) \
        and v["country"] == (t["country"] or "").upper()

    if gran in ("city", "metro"):
        if not t["city"]:
            return None
        exact = city_match(v["city"], t["city"] or "")
        dist = None
        coord = ((v["lat"], v["lon"]) if v.get("lat") is not None
                 else city_coords(conn, v["city"], v["country"]))
        if coord and t["lat"] is not None:
            dist = haversine_km(coord, (t["lat"], t["lon"]))
        metro = (exact or (dist is not None and dist <= config.METRO_KM))
        return {"level": "city", "exact": exact, "metro": metro,
                "cc_ok": cc_ok, "dist": dist}
    if gran == "region":
        region = t["region"] if "region" in t.keys() else None
        if not region:
            # region truth missing: fall back to country-level honesty
            if not t["country"]:
                return None
            return {"level": "country", "exact": cc_ok, "metro": cc_ok,
                    "cc_ok": cc_ok, "dist": None}
        ok = cc_ok and (norm(v["city"]) == norm(region)
                        or city_match(v["city"], region))
        return {"level": "region", "exact": ok, "metro": ok,
                "cc_ok": cc_ok, "dist": None}
    # country-only verdict
    if not t["country"]:
        return None
    return {"level": "country", "exact": cc_ok, "metro": cc_ok,
            "cc_ok": cc_ok, "dist": None}


# ----------------------------------------------------------------------
# the bulk-default truth detector (Ashburn/tfbnw class)
# ----------------------------------------------------------------------
def bulk_default_ips(truth_map: dict, host_by_ip: dict,
                     verdicts: dict | None = None) -> tuple[set, list]:
    """IPs whose truth row sits in a flagged (operator × truth-city) cell.

    Concentration alone is the WRONG detector — measured on the Jan
    artifacts twice: honest single-metro operators (hinet → Taipei, 88% of
    its truth, correct) clear any share threshold, while the tfbnw →
    Ashburn artifact does NOT (Meta's truth is spread; the artifact owned
    53.9% of confident WRONGS, not 50% of Meta's rows). A bulk-DEFAULT
    cell needs all three signatures:

      (a) MASS       the cell holds >= BULK_SHARE of the operator's truth
                     rows, or >= 200 rows outright;
      (b) DIVERSITY  the operator's own verdicts name >= 5 distinct cities
                     (multi-metro network — a backbone, not a campus);
      (c) CONTRADICTION  within the cell, >= 60% of the operator's
                     CONFIDENT verdicts (p >= 0.7) disagree with the cell
                     city — independent evidence contradicts en masse.

    (c) uses our own verdicts to question truth, which is exactly what a
    truth-artifact detector is; the report therefore always shows accuracy
    WITH and WITHOUT flagged rows, never only the controlled number.
    Without a verdict map the detector stays concentration-only (legacy).
    Returns (flagged_ips, cell_table)."""
    cells: dict[str, Counter] = defaultdict(Counter)
    members: dict[tuple, list] = defaultdict(list)
    op_pred_cities: dict[str, set] = defaultdict(set)
    for ip, t in truth_map.items():
        host = host_by_ip.get(ip)
        if not host or not t["city"]:
            continue
        op = registered_domain(host)
        key = (norm(t["city"]), (t["country"] or "").upper())
        cells[op][key] += 1
        members[(op, key)].append(ip)
        if verdicts is not None:
            v = verdicts.get(ip)
            if v and v.get("city") and v.get("p", 0) >= 0.5:
                op_pred_cities[op].add(norm(v["city"]))
    flagged: set = set()
    table = []
    for op, ctr in cells.items():
        n_op = sum(ctr.values())
        if n_op < config.BULK_MIN_N:
            continue
        for city, n in ctr.most_common(3):
            share = n / n_op
            if share < config.BULK_SHARE and n < 200:
                continue                                   # (a)
            row = {"operator": op, "city": city[0], "cc": city[1],
                   "share": round(share, 3), "n": n}
            if verdicts is None:
                flagged.update(members[(op, city)])
                table.append(row)
                continue
            spread = len(op_pred_cities.get(op, ()))
            if spread < 5:
                continue                                   # (b)
            conf = dis = 0
            for ip in members[(op, city)]:
                v = verdicts.get(ip)
                if not v or not v.get("city") or v.get("p", 0) < 0.7:
                    continue
                conf += 1
                if norm(v["city"]) != city[0] \
                        and not city_match(v["city"], city[0]):
                    dis += 1
            if conf < 30 or dis / conf < 0.6:
                continue                                   # (c)
            row.update(operator_names_n_cities=spread,
                       confident=conf,
                       disagree_rate=round(dis / conf, 3))
            flagged.update(members[(op, city)])
            table.append(row)
    table.sort(key=lambda r: -r["n"])
    return flagged, table


# ----------------------------------------------------------------------
# a full tier
# ----------------------------------------------------------------------
def grade_tier(conn, verdicts: dict, truth_map: dict, host_by_ip: dict,
               appearances: dict | None = None,
               rule_anchors: set | None = None,
               exclude_sources: frozenset = frozenset()) -> dict:
    """Grade every located verdict against one truth tier. Returns the §4
    report material as one dict of plain numbers."""
    rule_anchors = rule_anchors or set()
    flagged, bulk_table = bulk_default_ips(truth_map, host_by_ip, verdicts)

    rows = []                       # per graded verdict
    by_level = Counter()
    n_truth = sum(1 for ip in verdicts if ip in truth_map)
    for ip, v in verdicts.items():
        if not v.get("located"):
            continue
        t = truth_map.get(ip)
        if t is None:
            continue
        if exclude_sources and set(v["sources"]) & exclude_sources:
            continue
        g = grade_one(conn, v, t)
        if g is None:
            continue
        by_level[g["level"]] += 1
        rows.append({
            "ip": ip, "p": v["p"], "p_cal": v.get("p_cal"),
            "sources": "+".join(v["sources"]), "level": g["level"],
            "exact": g["exact"], "metro": g["metro"], "cc_ok": g["cc_ok"],
            "dist": g["dist"], "bulk": ip in flagged,
            "anchor": ip in rule_anchors,
            "w": (appearances or {}).get(ip, 1),
        })

    def bucket(rs, thr, key):
        sel = [r for r in rs if r["p"] >= thr]
        n = len(sel)
        ok = sum(1 for r in sel if r[key])
        return n, ok

    # PR curve on the city-graded population, exact + metro, with and
    # without bulk-flagged truth rows
    city_rows = [r for r in rows if r["level"] == "city"]
    curve = []
    for thr in THRESHOLDS:
        n, ex = bucket(city_rows, thr, "exact")
        _, me = bucket(city_rows, thr, "metro")
        clean = [r for r in city_rows if not r["bulk"]]
        nc, exc = bucket(clean, thr, "exact")
        _, mec = bucket(clean, thr, "metro")
        curve.append({"thr": thr, "n": n,
                      "exact": ex / n if n else None,
                      "metro": me / n if n else None,
                      "n_ctrl": nc,
                      "exact_ctrl": exc / nc if nc else None,
                      "metro_ctrl": mec / nc if nc else None})

    # evidence-combo calibration table (>= 200 verdicts per plan §4)
    combos: dict[str, dict] = {}
    for r in city_rows:
        c = combos.setdefault(r["sources"], {"n": 0, "exact": 0, "metro": 0,
                                             "sum_p": 0.0, "n_clean": 0,
                                             "exact_clean": 0})
        c["n"] += 1
        c["exact"] += r["exact"]
        c["metro"] += r["metro"]
        c["sum_p"] += r["p"]
        if not r["anchor"]:
            c["n_clean"] += 1
            c["exact_clean"] += r["exact"]
    combo_table = []
    for src, c in sorted(combos.items(), key=lambda kv: -kv[1]["n"]):
        mean_p = c["sum_p"] / c["n"]
        acc = c["exact"] / c["n"]
        row = {"combo": src, "n": c["n"], "mean_p": round(mean_p, 3),
               "exact": round(acc, 3), "metro": round(c["metro"] / c["n"], 3),
               "gap_pp": round(100 * (mean_p - acc), 1)}
        if "operator_rule" in src and c["n_clean"]:
            row["exact_no_anchors"] = round(
                c["exact_clean"] / c["n_clean"], 3)
            row["n_no_anchors"] = c["n_clean"]
        combo_table.append(row)

    # country accuracy over ALL located verdicts (country-only included)
    n_cc = sum(1 for r in rows if r["cc_ok"] is not None)
    ok_cc = sum(1 for r in rows if r["cc_ok"])

    # the headline buckets, all variants side by side (p >= 0.7)
    def headline(thr=0.7):
        sel = [r for r in city_rows if r["p"] >= thr]
        out = {"n": len(sel)}
        if sel:
            out["exact"] = round(sum(r["exact"] for r in sel) / len(sel), 4)
            out["metro"] = round(sum(r["metro"] for r in sel) / len(sel), 4)
            noanch = [r for r in sel if not r["anchor"]]
            if noanch:
                out["exact_no_anchors"] = round(
                    sum(r["exact"] for r in noanch) / len(noanch), 4)
                out["n_no_anchors"] = len(noanch)
            ctrl = [r for r in sel if not r["bulk"]]
            if ctrl:
                out["exact_bulk_controlled"] = round(
                    sum(r["exact"] for r in ctrl) / len(ctrl), 4)
                out["metro_bulk_controlled"] = round(
                    sum(r["metro"] for r in ctrl) / len(ctrl), 4)
                out["n_bulk_controlled"] = len(ctrl)
        return out

    # per-occurrence view: same rows weighted by appearances
    def weighted(rs, key):
        wsum = sum(r["w"] for r in rs)
        return (sum(r["w"] for r in rs if r[key]) / wsum) if wsum else None

    med = None
    dists = sorted(r["dist"] for r in city_rows if r["dist"] is not None)
    if dists:
        med = dists[len(dists) // 2]

    return {
        "n_truth": n_truth,
        "graded": len(rows),
        "graded_by_level": dict(by_level),
        "country_over_all_located": {
            "n": n_cc, "ok": ok_cc,
            "accuracy": round(ok_cc / n_cc, 4) if n_cc else None},
        "headline_p70": headline(0.7),
        "median_err_km": round(med, 1) if med is not None else None,
        "pr_curve": curve,
        "combos": combo_table[:20],
        "bulk_cells": bulk_table[:10],
        "bulk_flagged_ips": len(flagged),
        "per_occurrence": {
            "exact_all": weighted(city_rows, "exact"),
            "metro_all": weighted(city_rows, "metro"),
        },
        "city_rows": rows,          # callers may re-slice; dropped in JSON
    }


def ixp_truth(conn, verdicts: dict) -> dict:
    """The IPinfo-independent tier: IXP peering-LAN cities as truth for the
    IPs inside LANs. Verdicts that USED the ixp signal are excluded by the
    caller via exclude_sources={'ixp'} — no self-grading."""
    from ..store import db as dbm
    out = {}
    for ip in verdicts:
        row = dbm.lpm(conn, "ixp_prefix", ip)
        if row and row["city"]:
            out[ip] = {"city": row["city"], "region": None,
                       "country": (row["country"] or "").upper(),
                       "lat": None, "lon": None}
    return out


def strip_rows(tier: dict) -> dict:
    """The JSON-safe view (drops the per-row list)."""
    return {k: v for k, v in tier.items() if k != "city_rows"}
